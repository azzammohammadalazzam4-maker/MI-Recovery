"""Deterministic failure detectors.

Every detection is derived from recorded events (commands, file modifications, test
results, errors). No model inference is involved and no detection is reported without
evidence event ids.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from .config import Settings
from .gitops import command_fingerprint, normalize_signature
from .models import Detection, Evidence, Session, SessionEvent

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
FAIL_SIGNALS = re.compile(
    r"(modulenotfounderror|importerror|no module named|cannot find module|unresolved import|"
    r"failed to resolve import)", re.IGNORECASE)


class Detector:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def detect(self, session: Session, events: list[SessionEvent],
               repo_path: str | None = None) -> list[Detection]:
        findings: list[Detection] = []
        findings += self._repeated_failure(session, events)
        findings += self._repeated_patch(session, events)
        findings += self._no_progress(session, events)
        findings += self._regression(session, events)
        findings += self._change_conflict(session, events)
        findings += self._error_recurrence(session, events)
        findings += self._excessive_modification(session, events)
        findings += self._dependency_failure(session, events, repo_path)
        return _dedupe(findings)

    # ------------------------------------------------------------------
    def _repeated_failure(self, session: Session,
                          events: list[SessionEvent]) -> list[Detection]:
        groups: dict[str, list[SessionEvent]] = defaultdict(list)
        for event in events:
            if event.kind.value != "command_executed":
                continue
            payload = event.payload
            if int(payload.get("exit_code", 0) or 0) == 0:
                continue
            output = str(payload.get("output") or payload.get("error") or payload.get("stderr") or "")
            groups[command_fingerprint(str(payload.get("command", "")), output)].append(event)
        out = []
        for fingerprint, group in groups.items():
            if len(group) < self.settings.repeat_threshold:
                continue
            command = str(group[0].payload.get("command", ""))
            out.append(Detection(
                session_id=session.id, kind="repeated_failure",
                severity="critical", confidence=0.95,
                message=(f"Command failed {len(group)} times with the same error signature: "
                         f"`{command[:160]}`"),
                evidence=[Evidence(
                    description=f"identical failure x{len(group)}",
                    event_ids=[e.id for e in group],
                    snippet=str(group[-1].payload.get("output", ""))[-600:],
                    verified=True)],
                recommendation=("Stop retrying this command. The error signature is identical; "
                                "record what was already tried and change strategy (read the "
                                "failing source, or restore the last working checkpoint)."),
            ))
        return out

    def _repeated_patch(self, session: Session,
                        events: list[SessionEvent]) -> list[Detection]:
        patches: dict[str, list[SessionEvent]] = defaultdict(list)
        for event in events:
            if event.kind.value != "file_modified":
                continue
            patch = str(event.payload.get("patch") or "")
            if not patch.strip():
                continue
            patches[hashlib.sha256(patch.encode()).hexdigest()[:16]].append(event)
        out = []
        for digest, group in patches.items():
            if len(group) < 2:
                continue
            out.append(Detection(
                session_id=session.id, kind="repeated_failure",
                severity="warning", confidence=0.85,
                message=(f"The same patch was applied {len(group)} times "
                         f"({', '.join(sorted({str(e.payload.get('path', '?')) for e in group}))})"),
                evidence=[Evidence(description=f"identical patch x{len(group)}",
                                   event_ids=[e.id for e in group],
                                   files=sorted({str(e.payload.get("path", "")) for e in group}),
                                   snippet=group[-1].payload.get("patch", "")[:400])],
                recommendation=("A previously applied patch that did not resolve the failure is "
                                "being reapplied. Inspect the failing test and produce a "
                                "different change."),
            ))
        return out

    # ------------------------------------------------------------------
    def _no_progress(self, session: Session,
                     events: list[SessionEvent]) -> list[Detection]:
        window = self.settings.no_progress_window
        if len(events) < window:
            return []
        recent = events[-window:]
        wrote_code = any(e.kind.value == "file_modified" and
                         (e.payload.get("patch") or e.payload.get("added") or e.payload.get("deleted"))
                         for e in recent)
        passed = [e for e in recent if e.kind.value == "test_passed"]
        completed = any(e.kind.value == "task_completed" for e in recent)
        commands = [e for e in recent if e.kind.value in {"command_executed", "test_run"}]
        if wrote_code or passed or completed:
            return []
        if len(commands) < 3:
            return []
        return [Detection(
            session_id=session.id, kind="no_progress", severity="critical", confidence=0.8,
            message=(f"{window} recent events include {len(commands)} command runs but no source "
                     "change and no passing test"),
            evidence=[Evidence(
                description="activity without source or test-state change",
                event_ids=[e.id for e in recent],
                snippet="; ".join(str(e.payload.get("command", e.kind.value))[:60] for e in recent[-5:]))],
            recommendation=("The agent is active but not making progress. Re-read the failing "
                            "code, list the attempts already made, and consider restoring the "
                            "last working checkpoint."),
        )]

    def _regression(self, session: Session,
                    events: list[SessionEvent]) -> list[Detection]:
        history: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for event in events:
            payload = event.payload
            if event.kind.value == "test_failed":
                name = str(payload.get("test") or payload.get("name") or "suite")
                history[name].append((event.seq, "failed"))
            elif event.kind.value == "test_passed":
                name = str(payload.get("test") or payload.get("name") or "suite")
                history[name].append((event.seq, "passed"))
            elif event.kind.value == "test_run":
                for name in payload.get("failed_tests", []) or []:
                    history[str(name)].append((event.seq, "failed"))
                for name in payload.get("passed_tests", []) or []:
                    history[str(name)].append((event.seq, "passed"))
        out = []
        for name, states in history.items():
            seen_pass = False
            fail_after_pass = None
            for seq, state in states:
                if state == "passed":
                    seen_pass = True
                elif seen_pass and state == "failed" and fail_after_pass is None:
                    fail_after_pass = seq
            if fail_after_pass is not None:
                out.append(Detection(
                    session_id=session.id, kind="regression", severity="critical",
                    confidence=0.9,
                    message=f"Test `{name}` passed earlier in this session and now fails",
                    evidence=[Evidence(
                        description="pass -> fail transition without a task completion",
                        event_ids=[seq for seq, _ in states],
                        snippet=f"{name}: " + " -> ".join(state for _, state in states))],
                    recommendation=("A regression was introduced after a green test. Diff the "
                                    "working tree against the last checkpoint and revert the "
                                    "offending hunk."),
                ))
        return out

    def _change_conflict(self, session: Session,
                         events: list[SessionEvent]) -> list[Detection]:
        by_file: dict[str, list[tuple[SessionEvent, set[int]]]] = defaultdict(list)
        for event in events:
            if event.kind.value != "file_modified":
                continue
            path = str(event.payload.get("path", ""))
            patch = str(event.payload.get("patch") or "")
            ranges = _patched_line_ranges(patch)
            if path and ranges:
                by_file[path].append((event, ranges))
        out = []
        for path, entries in by_file.items():
            for i in range(len(entries)):
                for j in range(i + 1, len(entries)):
                    (first, a), (second, b) = entries[i], entries[j]
                    overlap = a & b
                    if overlap and first.source != second.source and first.payload.get(
                            "patch") != second.payload.get("patch"):
                        out.append(Detection(
                            session_id=session.id, kind="change_conflict",
                            severity="warning", confidence=0.6,
                            message=(f"{len(overlap)} overlapping line(s) edited in `{path}` by "
                                     f"different sources ({first.source}, {second.source})"),
                            evidence=[Evidence(
                                description="overlapping hunks",
                                event_ids=[first.id, second.id], files=[path],
                                snippet=f"lines {sorted(overlap)[:12]}")],
                            recommendation=("Two writers touched the same lines. Review both "
                                            "patches; one edit likely overwrote the other."),
                        ))
        return out

    def _error_recurrence(self, session: Session,
                          events: list[SessionEvent]) -> list[Detection]:
        seen: dict[str, list[int]] = defaultdict(list)
        green_between: dict[str, list[int]] = defaultdict(list)
        last_green: int | None = None
        for event in events:
            if event.kind.value in {"test_run", "command_executed"}:
                code = int(event.payload.get("exit_code", 0) or 0)
                output = str(event.payload.get("output") or event.payload.get("error") or "")
                if code == 0 and ("passed" in output.lower() or event.kind.value == "test_run"):
                    last_green = event.seq
                if code != 0:
                    sig = normalize_signature(output)
                    if sig:
                        seen[sig].append(event.id)
                        if last_green is not None:
                            green_between[sig].append(last_green)
            elif event.kind.value == "error":
                sig = normalize_signature(str(event.payload.get("message", "")))
                if sig:
                    seen[sig].append(event.id)
        out = []
        for sig, ids in seen.items():
            if len(ids) > 1 and green_between.get(sig):
                out.append(Detection(
                    session_id=session.id, kind="error_recurrence", severity="warning",
                    confidence=0.75,
                    message=f"Error signature recurred after a passing run: {sig[:160]}",
                    evidence=[Evidence(description=f"signature seen {len(ids)} times",
                                       event_ids=ids, snippet=sig)],
                    recommendation=("This error was already reported once and the suite went "
                                    "green afterwards, so the fix regressed. Compare the current "
                                    "diff with the checkpoint taken around that fix."),
                ))
        return out

    def _excessive_modification(self, session: Session,
                                events: list[SessionEvent]) -> list[Detection]:
        files: set[str] = set()
        added = deleted = 0
        ids: list[int] = []
        for event in events:
            if event.kind.value != "file_modified":
                continue
            ids.append(event.id)
            path = str(event.payload.get("path", ""))
            if path:
                files.add(path)
            added += int(event.payload.get("added", 0) or 0)
            deleted += int(event.payload.get("deleted", 0) or 0)
        over_files = len(files) > self.settings.excessive_files
        over_lines = (added + deleted) > self.settings.excessive_lines
        if not (over_files or over_lines):
            return []
        return [Detection(
            session_id=session.id, kind="excessive_modification",
            severity="warning", confidence=0.7 if (over_files and over_lines) else 0.55,
            message=(f"Task touched {len(files)} files and {added + deleted} lines "
                     f"(thresholds: {self.settings.excessive_files} files / "
                     f"{self.settings.excessive_lines} lines)"),
            evidence=[Evidence(description="broad modification footprint", event_ids=ids,
                               files=sorted(files)[:20],
                               snippet=f"+{added}/-{deleted} lines across {len(files)} files")],
            recommendation=("The change footprint is much larger than the task description. "
                            "Review the diff for unrelated edits before merging."),
        )]

    def _dependency_failure(self, session: Session, events: list[SessionEvent],
                            repo_path: str | None) -> list[Detection]:
        out = []
        for event in events:
            if event.kind.value not in {"test_run", "command_executed", "error"}:
                continue
            text = str(event.payload.get("output") or event.payload.get("error")
                       or event.payload.get("message") or "")
            match = FAIL_SIGNALS.search(text)
            if not match:
                continue
            module = _module_from_error(text)
            label = module or match.group(0)
            out.append(Detection(
                session_id=session.id, kind="dependency_failure", severity="critical",
                confidence=0.9,
                message=f"Dependency/import failure detected: {label}",
                evidence=[Evidence(description="import error in command output",
                                   event_ids=[event.id],
                                   snippet=_line_with(text, match.start()))],
                recommendation=("An import cannot be resolved. Check that the package is "
                                "installed in this environment and that the module path is "
                                "correct; do not keep editing tests to hide the missing import."),
            ))
        # Static check: imports added by patches whose top-level package is not importable.
        if repo_path:
            missing = _unresolvable_imports(events, Path(repo_path))
            for module, ids in missing.items():
                out.append(Detection(
                    session_id=session.id, kind="dependency_failure", severity="warning",
                    confidence=0.65,
                    message=f"Modified code imports `{module}`, which is not installed",
                    evidence=[Evidence(description="import not resolvable",
                                       event_ids=ids, snippet=f"import {module}")],
                    recommendation=(f"Install `{module}` or remove the import. This is likely to "
                                    "break the build even if the change 'looks' correct."),
                ))
        return out


# ---------------------------------------------------------------------- helpers
def _patched_line_ranges(patch: str) -> set[int]:
    ranges: set[int] = set()
    for match in HUNK_RE.finditer(patch):
        start = int(match.group(3))
        length = int(match.group(4) or 1)
        ranges.update(range(start, start + max(1, length)))
    return ranges


MODULE_FROM_ERROR = re.compile(
    r"(?:No module named|Cannot find module|Module not found:?|Could not resolve|cannot import)"
    r"\s*['\"]?([\w.@/-]+)", re.IGNORECASE)


def _module_from_error(text: str) -> str:
    match = MODULE_FROM_ERROR.search(text)
    return match.group(1) if match else ""


def _line_with(text: str, index: int) -> str:
    start = text.rfind("\n", 0, index) + 1
    end = text.find("\n", index)
    return text[start:end if end != -1 else len(text)][:300]


def _unresolvable_imports(events: Iterable[SessionEvent], repo: Path) -> dict[str, list[int]]:
    imports: dict[str, list[int]] = defaultdict(list)
    for event in events:
        if event.kind.value != "file_modified":
            continue
        patch = str(event.payload.get("patch") or "")
        for module in _added_imports(patch):
            top = module.split(".")[0]
            if top in {"typing", "os", "sys", "json", "re", "pathlib", "dataclasses", "datetime",
                       "enum", "abc", "collections", "asyncio", "subprocess", "shutil", "uuid",
                       "hashlib", "time", "math", "itertools", "functools", "logging", "unittest",
                       "sqlite3", "tempfile", "threading", "contextlib", "textwrap", "socket",
                       "http", "urllib", "base64", "csv", "io", "random", "string", "types",
                       "argparse", "stat", "glob", "inspect", "traceback", "warnings"}:
                continue
            if (repo / top).exists() or (repo / f"{top}.py").exists():
                continue
            if importlib.util.find_spec(top) is not None:
                continue
            imports[top].append(event.id)
    return imports


def _added_imports(patch: str) -> list[str]:
    found: list[str] = []
    for line in patch.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        code = line[1:].strip()
        match = re.match(r"^(?:from\s+([\w.]+)\s+import|import\s+([\w.,\s]+))", code)
        if not match:
            continue
        if match.group(1):
            if not match.group(1).startswith("."):
                found.append(match.group(1))
        else:
            for part in match.group(2).split(","):
                name = part.strip().split(" as ")[0].strip()
                if name and not name.startswith("."):
                    found.append(name)
    return found


def _dedupe(findings: list[Detection]) -> list[Detection]:
    seen: set[tuple[str, str]] = set()
    out = []
    for finding in findings:
        key = (finding.kind, finding.message)
        if key in seen:
            continue
        seen.add(key)
        out.append(finding)
    return out


def apply_completed(events: Iterable[SessionEvent]) -> bool:
    """True when the session finished successfully after the last failure."""
    completed = False
    for event in events:
        if event.kind.value == "task_completed":
            completed = True
        elif event.kind.value in {"test_failed", "error"}:
            completed = False
    return completed


__all__ = ["Detector", "apply_completed"]

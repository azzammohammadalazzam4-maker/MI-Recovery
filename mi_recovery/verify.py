"""Isolated repair verification in a throwaway git worktree."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from .config import Settings
from .gitops import GitError, GitRepo, is_within

FORBIDDEN = [";", "&&", "||", "|", "`", "$(", ">", "<", "\n", "\r"]
PYTEST_RE = re.compile(r"(\d+) (passed|failed|error|errors|skipped)")
JS_TEST_RE = re.compile(r"Tests:\s+(?:(\d+) failed,\s*)?(?:(\d+) passed,\s*)?")
GENERIC_RE = re.compile(r"(\d+) failed[,\s]+(\d+) passed", re.IGNORECASE)


class UnsafeVerificationError(RuntimeError):
    pass


def validate_command(command: str) -> list[str]:
    """Verification commands come from operator configuration, never from agent events."""
    if not command or not command.strip():
        raise UnsafeVerificationError("verification command is empty")
    for token in FORBIDDEN:
        if token in command:
            raise UnsafeVerificationError(
                f"refusing command containing shell metacharacter {token!r}; "
                "use a single executable with plain arguments")
    # POSIX-style splitting; Windows interpreter paths are safe when quoted, as in
    # "C:\\Python312\\python.exe" -m pytest -q
    argv = shlex.split(command)
    if not argv:
        raise UnsafeVerificationError("verification command is empty")
    return argv


def parse_results(output: str, exit_code: int) -> dict[str, Any]:
    parsed: dict[str, Any] = {"exit_code": exit_code,
                              "passed": None, "failed": None, "status": "unknown"}
    if "no tests ran" in output.lower():
        parsed.update({"passed": 0, "failed": 0, "status": "no_tests"})
    matches = PYTEST_RE.findall(output)
    if matches:
        counts = {"passed": 0, "failed": 0}
        for number, word in matches:
            if word.startswith("passed"):
                counts["passed"] = max(counts["passed"], int(number))
            elif word.startswith("failed") or word.startswith("error"):
                counts["failed"] = max(counts["failed"], int(number))
        parsed.update(counts)
    else:
        js = JS_TEST_RE.search(output)
        if js:
            parsed.update({"failed": int(js.group(1) or 0), "passed": int(js.group(2) or 0)})
        else:
            generic = GENERIC_RE.search(output)
            if generic:
                parsed.update({"failed": int(generic.group(1)), "passed": int(generic.group(2))})
    if parsed["passed"] is None and parsed["failed"] is None:
        parsed["status"] = "passed" if exit_code == 0 else "failed"
    else:
        parsed["status"] = "passed" if (exit_code == 0 and (parsed["failed"] or 0) == 0) else "failed"
    return parsed


def run_command(command: str, cwd: Path, timeout: float = 300.0) -> dict[str, Any]:
    argv = validate_command(command)
    started = time.perf_counter()
    try:
        proc = subprocess.run(argv, cwd=str(cwd), shell=False, capture_output=True, text=True,
                              timeout=timeout, encoding="utf-8", errors="replace")
        output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        exit_code = proc.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        output = f"verification timed out after {timeout}s"
        exit_code = 124
        timed_out = True
    except FileNotFoundError as exc:
        raise UnsafeVerificationError(f"command not found: {argv[0]}") from exc
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    result = parse_results(output, exit_code)
    result.update({"output": output[-20000:], "duration_ms": duration_ms,
                   "timed_out": timed_out, "command": command})
    return result


class Verifier:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def default_command(self) -> str:
        return self.settings.test_command or "python -m pytest -q"

    def verify_patch(self, repo: GitRepo, patch: str, command: str | None = None,
                     timeout: float | None = None,
                     baseline_command: str | None = None) -> dict[str, Any]:
        command = command or self.default_command()
        validate_command(command)
        timeout = timeout or self.settings.command_timeout
        workroot = Path(self.settings.home) / "worktrees"
        workroot.mkdir(parents=True, exist_ok=True)
        patch_dir = Path(tempfile.mkdtemp(prefix="mi-verify-", dir=str(workroot)))
        patched_dir = patch_dir / "patched"
        created: list[Path] = []
        try:
            repo.worktree_add(patched_dir)
            created.append(patched_dir)
            baseline = run_command(baseline_command or command, patched_dir, timeout)
            applied = {"applied": False, "error": ""}
            if patch.strip():
                check = repo.patch_check(patch, cwd=patched_dir)
                if not check.ok:
                    applied["error"] = check.stderr.strip()[:600]
                    return {
                        "status": "patch_rejected", "command": command,
                        "baseline": baseline, "result": {},
                        "patch": applied, "worktree": str(patched_dir),
                        "duration_ms": baseline.get("duration_ms", 0),
                    }
                repo.apply_patch(patch, cwd=patched_dir)
                applied["applied"] = True
            result = run_command(command, patched_dir, timeout)
            diff = _worktree_diff(patched_dir)
            comparison = _compare(baseline, result)
            status = ("improved" if baseline["status"] == "failed" and result["status"] == "passed"
                      else "regressed" if baseline["status"] == "passed" and result["status"] == "failed"
                      else "unchanged")
            return {
                "status": status, "command": command, "baseline": baseline,
                "result": result, "patch": applied, "diff": diff,
                "comparison": comparison, "worktree": str(patched_dir),
                "duration_ms": round(baseline.get("duration_ms", 0)
                                     + result.get("duration_ms", 0), 2),
            }
        finally:
            # always remove the isolated worktree; the caller's workspace is untouched
            try:
                repo.worktree_remove(patched_dir)
            finally:
                shutil.rmtree(patch_dir, ignore_errors=True)
                repo.cleanup_stale_worktrees()


def _worktree_diff(path: Path) -> str:
    proc = subprocess.run(["git", "diff", "--stat"], cwd=str(path), capture_output=True,
                          text=True, shell=False, timeout=60)
    return proc.stdout.strip()


def _compare(baseline: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    return {
        "baseline_status": baseline.get("status"),
        "result_status": result.get("status"),
        "baseline_passed": baseline.get("passed"),
        "baseline_failed": baseline.get("failed"),
        "result_passed": result.get("passed"),
        "result_failed": result.get("failed"),
        "newly_passing": (baseline.get("passed") or 0) < (result.get("passed") or 0),
        "newly_failing": (result.get("failed") or 0) > (baseline.get("failed") or 0),
        "slower": (result.get("duration_ms") or 0) > (baseline.get("duration_ms") or 0) * 2,
    }

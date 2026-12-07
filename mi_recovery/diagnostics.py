"""Evidence-based diagnostics: verified findings vs hypotheses."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .gitops import normalize_signature
from .models import Detection, DiagnosticReport, Evidence, Session, SessionEvent, iso

FILE_RE = re.compile(r"\b([\w./\\-]+\.(?:py|ts|tsx|js|jsx|go|rs|java|rb|php|cs|cpp|c|h))\b")


def build_report(session: Session, events: list[SessionEvent],
                 detections: list[Detection]) -> DiagnosticReport:
    verified: list[Evidence] = []
    hypotheses: list[Evidence] = []
    signatures: list[str] = []
    files: Counter[str] = Counter()
    attempts: list[dict[str, Any]] = []

    for event in events:
        payload = event.payload
        if event.kind.value in {"test_run", "command_executed"}:
            code = int(payload.get("exit_code", 0) or 0)
            output = str(payload.get("output") or payload.get("error") or "")
            command = str(payload.get("command", ""))
            attempts.append({"seq": event.seq, "command": command, "exit_code": code})
            if code != 0:
                sig = normalize_signature(output)
                if sig and sig not in signatures:
                    signatures.append(sig)
                verified.append(Evidence(
                    description=f"`{command}` exited with code {code}",
                    event_ids=[event.id],
                    files=sorted(set(FILE_RE.findall(output)))[:8],
                    snippet=output.strip()[-700:] or sig,
                    verified=True))
                for path in FILE_RE.findall(output):
                    files[path] += 1
        elif event.kind.value == "test_failed":
            verified.append(Evidence(
                description=f"failing test: {payload.get('test', 'unknown')}",
                event_ids=[event.id],
                snippet=str(payload.get("error", ""))[:700], verified=True))
        elif event.kind.value == "file_modified":
            path = str(payload.get("path", ""))
            if path:
                files[path] += 1

    for detection in detections:
        for evidence in detection.evidence:
            for path in evidence.files:
                files[path] += 1
        if detection.kind in {"repeated_failure", "no_progress"}:
            hypotheses.append(Evidence(
                description=f"{detection.kind}: {detection.message}",
                event_ids=[eid for ev in detection.evidence for eid in ev.event_ids],
                files=[f for ev in detection.evidence for f in ev.files],
                snippet="interpretation of deterministic evidence",
                verified=False))

    if signatures:
        hypotheses.append(Evidence(
            description=("The same error signature keeps returning, which usually means the "
                         "underlying cause was never addressed"),
            event_ids=[e.id for e in events if e.kind.value in {"test_run", "command_executed"}][-5:],
            snippet=signatures[0], verified=False))

    diff_summary = {
        "files_touched": len(files),
        "top_files": files.most_common(10),
        "commands_run": len([a for a in attempts]),
        "failing_commands": len([a for a in attempts if a["exit_code"] != 0]),
    }

    steps: list[str] = []
    for detection in detections:
        if detection.recommendation and detection.recommendation not in steps:
            steps.append(detection.recommendation)
    if not steps:
        steps.append("No failure signature detected. Continue with normal verification.")
    if detections:
        steps.append("Create a checkpoint before the next risky change: "
                     "POST /api/sessions/{id}/checkpoints")

    return DiagnosticReport(
        session_id=session.id,
        generated_at=iso(),
        detections=detections,
        verified_findings=verified[-20:],
        hypotheses=hypotheses[-10:],
        related_files=[path for path, _ in files.most_common(20)],
        error_signatures=signatures[-10:],
        diff_summary=diff_summary,
        suggested_next_steps=steps[:10],
    )

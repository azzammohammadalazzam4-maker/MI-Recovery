"""End-to-end acceptance: real uvicorn server + real git repository.

Exercises: session creation, event ingestion, repeated-failure detection, loop status,
checkpoint creation, safe restore, diagnostics, isolated repair verification and the
dashboard - all over HTTP.

Usage: python scripts/acceptance.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORT = 8797
BASE = f"http://127.0.0.1:{PORT}"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True,
                          check=True).stdout.strip()


def make_repo(base: Path) -> Path:
    repo = base / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "accept@example.com")
    git(repo, "config", "user.name", "Acceptance")
    git(repo, "config", "core.autocrlf", "false")
    (repo / "calculator.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef divide(a, b):\n    return a / b\n",
        encoding="utf-8", newline="\n")
    (repo / "test_calculator.py").write_text(
        "from calculator import add, divide\n\n\n"
        "def test_add():\n    assert add(2, 3) == 5\n\n\n"
        "def test_divide():\n    assert divide(6, 3) == 2\n",
        encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "initial")
    return repo


def wait_ready(timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{BASE}/api/health", timeout=1) as resp:
                if resp.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    raise SystemExit("server did not become ready")


def call(method: str, path: str, payload: dict | None = None) -> tuple[int, object]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip().startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


BROKEN_PATCH = (
    "diff --git a/calculator.py b/calculator.py\n"
    "--- a/calculator.py\n"
    "+++ b/calculator.py\n"
    "@@ -1,3 +1,3 @@\n"
    " def add(a, b):\n"
    "-    return a + b\n"
    "+    return a - b\n"
    " \n"
)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mi-recovery-accept-"))
    repo = make_repo(tmp)
    env = dict(os.environ)
    env.update({"MI_RECOVERY_DB": str(tmp / "recovery.db"),
                "MI_RECOVERY_HOME": str(tmp / "state"),
                "MI_RECOVERY_PORT": str(PORT),
                "MI_RECOVERY_TEST_COMMAND": f'"{sys.executable}" -m pytest -q'})
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "mi_recovery.api:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    checks: list[tuple[str, bool, str]] = []
    try:
        wait_ready()
        status, health = call("GET", "/api/health")
        checks.append(("health", status == 200 and health["status"] == "ok", health.get("version", "")))

        status, session = call("POST", "/api/sessions", {
            "repo_path": str(repo), "task": "fix the broken add()", "agent": "acceptance-agent"})
        sid = (session or {}).get("id", "")
        checks.append(("session created on real repo", status == 201 and bool(sid),
                       str(repo.name)))

        output = ("FAILED test_calculator.py::test_add - AssertionError: assert 4 == 5\n"
                  "1 failed, 1 passed")
        for _ in range(3):
            call("POST", f"/api/sessions/{sid}/events", {
                "kind": "command_executed", "source": "agent",
                "payload": {"command": "python -m pytest -q", "exit_code": 1, "output": output}})
        status, detect = call("POST", f"/api/sessions/{sid}/detect")
        kinds = [d["kind"] for d in (detect or {}).get("detections", [])]
        checks.append(("repeated failure detected", status == 200 and "repeated_failure" in kinds,
                       ", ".join(sorted(set(kinds)))))

        status, loop = call("GET", f"/api/sessions/{sid}/loop-status")
        checks.append(("loop status for agents", bool(status == 200 and loop["looping"]
                       and loop["failed_attempts"]),
                       f"{len(loop.get('failed_attempts', []))} attempts"))

        status, diag = call("GET", f"/api/sessions/{sid}/diagnostics")
        checks.append(("diagnostics separate facts from hypotheses", bool(status == 200
                       and diag["verified_findings"] and diag["hypotheses"]),
                       f"{len(diag.get('verified_findings', []))} verified"))

        status, preview = call("POST", f"/api/sessions/{sid}/patches/preview",
                               {"patch": BROKEN_PATCH})
        checks.append(("patch preview against real repo", status == 200
                       and preview["applies"] is True, preview.get("sha256", "")))

        # real uncommitted work worth protecting
        good = "def add(a, b):\n    return a + b  # reviewed change\n\n\ndef divide(a, b):\n    return a / b\n"
        (repo / "calculator.py").write_text(good, encoding="utf-8", newline="\n")
        status, cp = call("POST", f"/api/sessions/{sid}/checkpoints",
                          {"label": "before risky edit", "note": "acceptance"})
        cp_id = (cp or {}).get("id", "")
        checks.append(("checkpoint captures uncommitted work", status == 201
                       and "calculator.py" in (cp or {}).get("files", []),
                       f"{len((cp or {}).get('files', []))} files"))

        (repo / "calculator.py").write_text("TOTALLY_BROKEN = True\n", encoding="utf-8",
                                            newline="\n")
        status, refused = call("POST", f"/api/sessions/{sid}/restore",
                               {"checkpoint_id": cp_id, "confirm": False})
        checks.append(("restore refused without confirmation", status == 409,
                       f"HTTP {status}"))
        status, restored = call("POST", f"/api/sessions/{sid}/restore",
                                {"checkpoint_id": cp_id, "confirm": True})
        content = (repo / "calculator.py").read_text(encoding="utf-8")
        checks.append(("restore recovers uncommitted work", status == 200
                       and "reviewed change" in content and "TOTALLY_BROKEN" not in content,
                       f"restored {restored.get('restored')}"))

        status, verification = call("POST", f"/api/sessions/{sid}/verify",
                                    {"patch": BROKEN_PATCH})
        checks.append(("repair verified in isolation", status == 200
                       and verification["status"] == "regressed",
                       f"baseline {verification.get('baseline', {}).get('status')} -> "
                       f"result {verification.get('result', {}).get('status')}"))
        checks.append(("workspace untouched by verification",
                       "reviewed change" in (repo / "calculator.py").read_text(encoding="utf-8"),
                       "uncommitted work intact"))

        status, stats = call("GET", "/api/stats")
        checks.append(("statistics from records", status == 200 and stats["sessions"] == 1
                       and stats["events"] >= 3 and stats["checkpoints"] == 1,
                       f"{stats.get('events')} events, {stats.get('checkpoints')} checkpoints"))

        status, dashboard = call("GET", "/")
        checks.append(("dashboard served", status == 200 and "MI-Recovery" in str(dashboard),
                       f"{len(str(dashboard))} bytes"))
    finally:
        proc.terminate()
        proc.wait(timeout=20)

    width = max(len(name) for name, _, _ in checks) + 2
    ok = True
    for name, passed, detail in checks:
        ok &= passed
        print(f"{'PASS' if passed else 'FAIL'}  {name.ljust(width)} {detail}")
    print(f"\n{sum(1 for _, p, _ in checks if p)}/{len(checks)} acceptance checks passed")
    print(f"repository: {repo}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

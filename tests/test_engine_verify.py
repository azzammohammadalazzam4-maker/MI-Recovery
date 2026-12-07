"""Recovery safety, verification isolation, diagnostics and API."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mi_recovery.api import create_app
from mi_recovery.config import Settings
from mi_recovery.engine import SafetyError
from mi_recovery.models import (
    CheckpointCreate,
    EventCreate,
    PatchRequest,
    RestoreRequest,
    SessionCreate,
    VerifyRequest,
)
from mi_recovery.verify import UnsafeVerificationError, run_command, validate_command

from conftest import broken_patch


def test_checkpoint_and_restore_require_confirmation(engine, session, repo):
    (repo / "calculator.py").write_text("BROKEN = 1\n", encoding="utf-8")
    checkpoint = engine.checkpoint(session.id, CheckpointCreate(label="green"))
    (repo / "calculator.py").write_text("DESTROYED = 1\n", encoding="utf-8")

    with pytest.raises(SafetyError):
        engine.restore(session.id, RestoreRequest(checkpoint_id=checkpoint.id, confirm=False))
    assert "DESTROYED" in (repo / "calculator.py").read_text(encoding="utf-8")

    result = engine.restore(session.id, RestoreRequest(checkpoint_id=checkpoint.id, confirm=True))
    assert result["restored"] == ["calculator.py"]
    assert "BROKEN = 1" in (repo / "calculator.py").read_text(encoding="utf-8")


def test_checkpoint_cannot_cross_sessions(engine, session, repo, tmp_path):
    other_repo = tmp_path / "other"
    other_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(other_repo), check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=str(other_repo), check=True)
    subprocess.run(["git", "config", "user.name", "a"], cwd=str(other_repo), check=True)
    (other_repo / "x.txt").write_text("x\n")
    subprocess.run(["git", "add", "-A"], cwd=str(other_repo), check=True)
    subprocess.run(["git", "commit", "-qm", "x"], cwd=str(other_repo), check=True)
    other_session = engine.create_session(SessionCreate(repo_path=str(other_repo)))
    checkpoint = engine.checkpoint(session.id, CheckpointCreate(label="mine"))
    with pytest.raises(SafetyError):
        engine.restore(other_session.id,
                       RestoreRequest(checkpoint_id=checkpoint.id, confirm=True))


def test_patch_apply_requires_confirmation(engine, session, repo):
    with pytest.raises(SafetyError):
        engine.apply_patch(session.id, PatchRequest(patch=broken_patch(), confirm=False))
    assert "return a + b" in (repo / "calculator.py").read_text(encoding="utf-8")


def test_patch_preview_reports_applicability(engine, session):
    preview = engine.preview_patch(session.id, broken_patch())
    assert preview["applies"] is True
    bad = engine.preview_patch(session.id, "not a patch at all\n")
    assert bad["applies"] is False


def test_verify_detects_regression_in_isolation(engine, session, repo):
    original = (repo / "calculator.py").read_text(encoding="utf-8")
    result = engine.verify(session.id, VerifyRequest(patch=broken_patch()))
    assert result.status == "regressed", result.baseline
    assert result.baseline["status"] == "passed"
    assert result.result["status"] == "failed"
    # the real workspace is untouched by verification
    assert (repo / "calculator.py").read_text(encoding="utf-8") == original


def test_verify_rejects_unusable_patch(engine, session):
    result = engine.verify(session.id, VerifyRequest(patch="garbage patch"))
    assert result.status == "patch_rejected"


def test_verify_rejects_shell_injection(engine, session):
    with pytest.raises(SafetyError):
        engine.verify(session.id, VerifyRequest(command="pytest; rm -rf ."))


def test_validate_command_rejects_metacharacters():
    for command in ["pytest; rm -rf /", "pytest && echo x", "pytest | tee out",
                    "pytest `whoami`", "pytest > file"]:
        with pytest.raises(UnsafeVerificationError):
            validate_command(command)
    argv = validate_command("python -m pytest -q")
    assert argv[:3] == ["python", "-m", "pytest"]


def test_run_command_times_out_without_hanging(tmp_path):
    script = tmp_path / "sleepy.py"
    script.write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
    result = run_command(f'"{sys.executable}" "{script}"', Path.cwd(), timeout=0.5)
    assert result["timed_out"] is True
    assert result["exit_code"] == 124


def test_diagnostics_separate_verified_from_hypotheses(engine, session):
    engine.add_event(session.id, EventCreate(kind="command_executed", payload={
        "command": "pytest -q", "exit_code": 1,
        "output": "FAILED test_calculator.py::test_add - AssertionError"}))
    for _ in range(2):
        engine.add_event(session.id, EventCreate(kind="command_executed", payload={
            "command": "pytest -q", "exit_code": 1,
            "output": "FAILED test_calculator.py::test_add - AssertionError"}))
    report = engine.diagnostics(session.id)
    assert report.verified_findings
    assert all(f.verified for f in report.verified_findings)
    assert report.hypotheses and all(not h.verified for h in report.hypotheses)
    assert report.error_signatures
    assert report.suggested_next_steps


def test_loop_status_lists_failed_attempts(engine, session):
    engine.add_event(session.id, EventCreate(kind="command_executed", payload={
        "command": "pytest -q", "exit_code": 1, "output": "ValueError: boom"}))
    status = engine.loop_status(session.id)
    assert status.failed_attempts
    assert status.failed_attempts[-1]["command"] == "pytest -q"


def test_recovery_actions_are_logged(engine, session, repo):
    engine.checkpoint(session.id, CheckpointCreate(label="logged"))
    actions = [r.action for r in engine.recoveries(session.id)]
    assert "checkpoint.created" in actions


def test_repo_outside_allowed_roots_is_refused(tmp_path, repo):
    settings = Settings(home=tmp_path / "s2", db_path=tmp_path / "s2" / "db.sqlite",
                        allowed_repo_roots=[tmp_path / "not-here"])
    from mi_recovery.engine import RecoveryEngine

    eng = RecoveryEngine(settings)
    try:
        with pytest.raises(SafetyError):
            eng.create_session(SessionCreate(repo_path=str(repo)))
    finally:
        eng.db.close()


def test_non_git_directory_is_refused(engine, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(SafetyError):
        engine.create_session(SessionCreate(repo_path=str(plain)))


# ---------------------------------------------------------------------- API
@pytest.fixture()
def api(tmp_path, repo):
    settings = Settings(home=tmp_path / "api", db_path=tmp_path / "api" / "db.sqlite",
                        test_command=f'"{sys.executable}" -m pytest -q')
    with TestClient(create_app(settings)) as client:
        yield client


def test_api_session_flow(api, repo):
    assert api.get("/api/health").json()["status"] == "ok"
    res = api.post("/api/sessions", json={"repo_path": str(repo), "task": "fix"})
    assert res.status_code == 201
    sid = res.json()["id"]
    event = api.post(f"/api/sessions/{sid}/events", json={
        "kind": "command_executed",
        "payload": {"command": "pytest", "exit_code": 1, "output": "ValueError: x"}})
    assert event.status_code == 201
    assert api.get(f"/api/sessions/{sid}/timeline").json()["events"]
    detect = api.post(f"/api/sessions/{sid}/detect")
    assert detect.status_code == 200
    diag = api.get(f"/api/sessions/{sid}/diagnostics")
    assert diag.status_code == 200
    assert api.get("/api/stats").json()["sessions"] == 1


def test_api_checkpoint_and_restore_confirmation(api, repo):
    sid = api.post("/api/sessions", json={"repo_path": str(repo)}).json()["id"]
    (repo / "calculator.py").write_text("CHANGED = 1\n", encoding="utf-8")
    cp = api.post(f"/api/sessions/{sid}/checkpoints", json={"label": "cp"})
    assert cp.status_code == 201
    cp_id = cp.json()["id"]
    refused = api.post(f"/api/sessions/{sid}/restore",
                       json={"checkpoint_id": cp_id, "confirm": False})
    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "safety_refusal"
    ok = api.post(f"/api/sessions/{sid}/restore",
                  json={"checkpoint_id": cp_id, "confirm": True})
    assert ok.status_code == 200
    assert "CHANGED = 1" in (repo / "calculator.py").read_text(encoding="utf-8")


def test_api_patch_apply_requires_confirmation(api, repo):
    sid = api.post("/api/sessions", json={"repo_path": str(repo)}).json()["id"]
    refused = api.post(f"/api/sessions/{sid}/patches/apply",
                       json={"patch": broken_patch(), "confirm": False})
    assert refused.status_code == 409


def test_api_verify_endpoint(api, repo):
    sid = api.post("/api/sessions", json={"repo_path": str(repo)}).json()["id"]
    res = api.post(f"/api/sessions/{sid}/verify", json={"patch": broken_patch()})
    assert res.status_code == 200
    assert res.json()["status"] == "regressed"


def test_api_auth_is_enforced(tmp_path, repo):
    settings = Settings(home=tmp_path / "sec", db_path=tmp_path / "sec" / "db.sqlite",
                        api_key="secret-key")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/sessions").status_code == 401
        assert client.get("/api/sessions",
                          headers={"Authorization": "Bearer secret-key"}).status_code == 200


def test_api_dashboard_served(api):
    res = api.get("/")
    assert res.status_code == 200
    assert "MI-Recovery" in res.text

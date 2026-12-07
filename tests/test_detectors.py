"""Deterministic failure detectors."""

from __future__ import annotations

from mi_recovery.models import EventCreate


def emit(engine, session, kind, payload, source="agent"):
    return engine.add_event(session.id, EventCreate(kind=kind, payload=payload, source=source))


def kinds(engine, session):
    return [d.kind for d in engine.detections(session.id, unresolved_only=True)]


def test_repeated_failure_detected(engine, session):
    for _ in range(3):
        emit(engine, session, "command_executed", {
            "command": "pytest -q", "exit_code": 1,
            "output": "FAILED test_calculator.py::test_add - AssertionError: assert 4 == 5"})
    detections = engine.detections(session.id, unresolved_only=True)
    repeated = [d for d in detections if d.kind == "repeated_failure"]
    assert repeated
    assert repeated[0].confidence >= 0.9
    assert repeated[0].evidence[0].event_ids
    assert "change strategy" in repeated[0].recommendation


def test_repeated_failure_needs_threshold(engine, session):
    for _ in range(2):
        emit(engine, session, "command_executed", {"command": "pytest -q", "exit_code": 1,
                                                    "output": "ValueError: same"})
    assert "repeated_failure" not in kinds(engine, session)


def test_repeated_patch_detected(engine, session):
    patch = ("--- a/calculator.py\n+++ b/calculator.py\n@@ -1,2 +1,2 @@\n"
             " def add(a, b):\n-    return a + b\n+    return a - b\n")
    for _ in range(2):
        emit(engine, session, "file_modified", {"path": "calculator.py", "patch": patch,
                                                "added": 1, "deleted": 1})
    assert "repeated_failure" in kinds(engine, session)


def test_no_progress_detected(engine, session):
    for i in range(8):
        emit(engine, session, "command_executed", {
            "command": f"python check_{i}.py", "exit_code": 1,
            "output": f"error number {i}: distinct"})
    assert "no_progress" in kinds(engine, session)


def test_no_progress_not_reported_when_code_changes(engine, session):
    for i in range(8):
        if i % 2 == 0:
            emit(engine, session, "file_modified", {"path": "calculator.py", "patch": f"@@ -{i},1 +{i},1 @@",
                                                    "added": 1, "deleted": 1})
        else:
            emit(engine, session, "command_executed", {"command": f"cmd {i}", "exit_code": 1,
                                                       "output": f"err {i}"})
    assert "no_progress" not in kinds(engine, session)


def test_regression_detected(engine, session):
    emit(engine, session, "test_passed", {"test": "test_calculator.py::test_add"})
    emit(engine, session, "file_modified", {"path": "calculator.py", "patch": "@@ -1 +1 @@",
                                            "added": 1, "deleted": 1})
    emit(engine, session, "test_failed", {"test": "test_calculator.py::test_add",
                                          "error": "assert 4 == 5"})
    regressions = [d for d in engine.detections(session.id) if d.kind == "regression"]
    assert regressions
    assert "test_add" in regressions[0].message
    assert regressions[0].severity == "critical"


def test_regression_from_test_run_lists(engine, session):
    emit(engine, session, "test_run", {"command": "pytest", "exit_code": 0,
                                       "passed_tests": ["test_add", "test_divide"]})
    emit(engine, session, "test_run", {"command": "pytest", "exit_code": 1,
                                       "failed_tests": ["test_divide"]})
    assert "regression" in kinds(engine, session)


def test_change_conflict_detected(engine, session):
    patch_a = ("--- a/calculator.py\n+++ b/calculator.py\n@@ -1,3 +1,3 @@\n"
               " def add(a, b):\n-    return a + b\n+    return a - b\n")
    patch_b = ("--- a/calculator.py\n+++ b/calculator.py\n@@ -1,2 +1,4 @@\n"
               " def add(a, b):\n+    # other agent edit\n")
    emit(engine, session, "file_modified", {"path": "calculator.py", "patch": patch_a}, source="agent-1")
    emit(engine, session, "file_modified", {"path": "calculator.py", "patch": patch_b}, source="agent-2")
    conflicts = [d for d in engine.detections(session.id) if d.kind == "change_conflict"]
    assert conflicts
    assert "calculator.py" in conflicts[0].message


def test_error_recurrence_after_green(engine, session):
    sig = "ModuleNotFoundError: No module named 'missing_lib'"
    emit(engine, session, "command_executed", {"command": "python app.py", "exit_code": 1,
                                               "output": sig})
    emit(engine, session, "test_run", {"command": "pytest", "exit_code": 0,
                                       "output": "1 passed"})
    emit(engine, session, "command_executed", {"command": "python app.py", "exit_code": 1,
                                               "output": sig})
    assert "error_recurrence" in kinds(engine, session)


def test_excessive_modification_detected(engine, session):
    for i in range(15):
        emit(engine, session, "file_modified", {"path": f"module_{i}.py", "patch": "@@ -1 +1 @@",
                                                "added": 40, "deleted": 30})
    findings = [d for d in engine.detections(session.id) if d.kind == "excessive_modification"]
    assert findings
    assert "15 files" in findings[0].message


def test_dependency_failure_from_output(engine, session):
    emit(engine, session, "test_run", {"command": "pytest", "exit_code": 2,
                                       "output": "ModuleNotFoundError: No module named 'pandas'"})
    findings = [d for d in engine.detections(session.id) if d.kind == "dependency_failure"]
    assert findings
    assert "pandas" in findings[0].message


def test_dependency_failure_from_added_import(engine, session, repo):
    patch = ("--- a/calculator.py\n+++ b/calculator.py\n@@ -1,1 +1,2 @@\n"
             " def add(a, b):\n+import definitely_not_installed_pkg_xyz\n")
    emit(engine, session, "file_modified", {"path": "calculator.py", "patch": patch})
    findings = [d for d in engine.detections(session.id) if d.kind == "dependency_failure"]
    assert any("definitely_not_installed_pkg_xyz" in d.message for d in findings)


def test_completion_suppresses_no_progress(engine, session):
    for i in range(8):
        emit(engine, session, "command_executed", {"command": f"cmd {i}", "exit_code": 1,
                                                   "output": f"e{i}"})
    emit(engine, session, "task_completed", {"summary": "done"})
    findings = engine.detect(session.id)
    assert not any(d.kind == "no_progress" for d in findings)


def test_detections_are_not_duplicated(engine, session):
    for _ in range(3):
        emit(engine, session, "command_executed", {"command": "pytest", "exit_code": 1,
                                                   "output": "ValueError: same"})
    first = len(engine.detections(session.id))
    engine.detect(session.id)
    engine.detect(session.id)
    assert len(engine.detections(session.id)) == first

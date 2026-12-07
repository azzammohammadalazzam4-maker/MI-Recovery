"""Git safety: checkpoints, restores, path validation, destructive-command refusal."""

from __future__ import annotations

from pathlib import Path

import pytest

from mi_recovery.gitops import GitRepo, UnsafeCommandError, command_fingerprint


def test_checkpoint_captures_modified_and_untracked(repo: Path, tmp_path):
    (repo / "calculator.py").write_text("def add(a, b):\n    return a + b  # edited\n", encoding="utf-8")
    (repo / "new_file.py").write_text("X = 1\n", encoding="utf-8")
    git = GitRepo(repo)
    result = git.create_checkpoint(tmp_path / "cp", label="before fix", note="agent mid-task")
    meta = result["meta"]
    assert "calculator.py" in meta["files"]
    assert "new_file.py" in meta["files"]
    assert meta["commit_sha"]
    assert Path(result["directory"], "worktree.patch").exists()
    assert "+    return a + b  # edited" in result["patch"] or "edited" in result["patch"]


def test_restore_only_touches_selected_files(repo: Path, tmp_path):
    (repo / "calculator.py").write_text("BROKEN = True\n", encoding="utf-8")
    (repo / "README.md").write_text("# changed readme\n", encoding="utf-8")
    git = GitRepo(repo)
    checkpoint = git.create_checkpoint(tmp_path / "cp")
    (repo / "calculator.py").write_text("EVEN_MORE_BROKEN = True\n", encoding="utf-8")
    (repo / "README.md").write_text("# another change\n", encoding="utf-8")

    git.restore_files(checkpoint["directory"], ["calculator.py"])
    assert "BROKEN = True" in (repo / "calculator.py").read_text(encoding="utf-8")
    # unselected file keeps the newer user edit - we never overwrite silently
    assert "another change" in (repo / "README.md").read_text(encoding="utf-8")


def test_uncommitted_work_survives_checkpoint_creation(repo: Path, tmp_path):
    (repo / "calculator.py").write_text("UNCOMMITTED = 1\n", encoding="utf-8")
    git = GitRepo(repo)
    head_before = git.head()
    git.create_checkpoint(tmp_path / "cp")
    assert "UNCOMMITTED = 1" in (repo / "calculator.py").read_text(encoding="utf-8")
    assert git.head() == head_before  # no commit, no reset


def test_path_traversal_is_rejected(repo: Path):
    git = GitRepo(repo)
    with pytest.raises(UnsafeCommandError):
        git.safe_path("../../etc/passwd")
    with pytest.raises(UnsafeCommandError):
        git.safe_path("../outside.txt")


def test_destructive_git_commands_are_refused(repo: Path):
    git = GitRepo(repo)
    for argv in (["reset", "--hard"], ["clean", "-fdx"], ["checkout", "--", "."],
                 ["push", "origin", "main"]):
        with pytest.raises(UnsafeCommandError):
            git._run(argv)


def test_revert_restores_tracked_file_without_deleting_untracked(repo: Path, tmp_path):
    git = GitRepo(repo)
    (repo / "calculator.py").write_text("BROKEN = 1\n", encoding="utf-8")
    checkpoint = git.create_checkpoint(tmp_path / "cp")
    (repo / "untracked.txt").write_text("keep me\n", encoding="utf-8")
    (repo / "calculator.py").write_text("VERY_BROKEN = 1\n", encoding="utf-8")

    git.restore_tracked_paths(checkpoint["meta"]["commit_sha"], ["calculator.py"])
    assert "def add" in (repo / "calculator.py").read_text(encoding="utf-8")
    assert (repo / "untracked.txt").exists()


def test_fingerprint_ignores_volatile_details():
    a = command_fingerprint("pytest -q", "ValueError: bad value at 0x1234 in /tmp/x.py")
    b = command_fingerprint("pytest   -q", "ValueError: bad value at 0xFFFF in /home/y.py")
    assert a == b
    assert command_fingerprint("pytest -q", "ValueError: bad") != a

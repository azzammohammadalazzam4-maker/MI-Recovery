from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mi_recovery.config import Settings  # noqa: E402
from mi_recovery.engine import RecoveryEngine  # noqa: E402
from mi_recovery.models import SessionCreate  # noqa: E402


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True,
                          shell=False, check=True)
    return proc.stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "sample-repo"
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Test")
    git(path, "config", "core.autocrlf", "false")
    git(path, "config", "core.eol", "lf")
    # newline="\n" keeps the working tree byte-identical to the patches used in tests
    (path / "calculator.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef divide(a, b):\n    return a / b\n",
        encoding="utf-8", newline="\n")
    (path / "test_calculator.py").write_text(
        "from calculator import add, divide\n\n\n"
        "def test_add():\n    assert add(2, 3) == 5\n\n\n"
        "def test_divide():\n    assert divide(6, 3) == 2\n",
        encoding="utf-8", newline="\n")
    (path / "README.md").write_text("# sample\n", encoding="utf-8", newline="\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "initial")
    return path


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(home=tmp_path / "state", db_path=tmp_path / "state" / "recovery.db",
                    test_command=f'"{sys.executable}" -m pytest -q', command_timeout=180)


@pytest.fixture()
def engine(settings: Settings) -> RecoveryEngine:
    eng = RecoveryEngine(settings)
    yield eng
    eng.db.close()


@pytest.fixture()
def session(engine: RecoveryEngine, repo: Path):
    return engine.create_session(SessionCreate(repo_path=str(repo), task="fix the calculator",
                                               agent="test-agent"))


def broken_patch() -> str:
    """A realistic git diff (trailing context included) that breaks test_add."""
    return (
        "diff --git a/calculator.py b/calculator.py\n"
        "--- a/calculator.py\n"
        "+++ b/calculator.py\n"
        "@@ -1,3 +1,3 @@\n"
        " def add(a, b):\n"
        "-    return a + b\n"
        "+    return a - b\n"
        " \n"
    )

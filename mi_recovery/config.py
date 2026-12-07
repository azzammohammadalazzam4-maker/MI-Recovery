from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def default_home() -> Path:
    override = os.environ.get("MI_RECOVERY_HOME")
    return Path(override).expanduser() if override else Path.home() / ".mi-recovery"


@dataclass
class Settings:
    home: Path
    db_path: Path
    host: str = "127.0.0.1"
    port: int = 8789
    api_key: str | None = None
    # Detection thresholds (deterministic, documented and configurable)
    repeat_threshold: int = 3
    no_progress_window: int = 8
    excessive_files: int = 12
    excessive_lines: int = 800
    command_timeout: float = 300.0
    test_command: str | None = None
    lint_command: str | None = None
    typecheck_command: str | None = None
    allowed_repo_roots: list[Path] = field(default_factory=list)
    allow_origin: str | None = None

    def __post_init__(self) -> None:
        self.home = Path(self.home)
        self.db_path = Path(self.db_path)
        self.allowed_repo_roots = [Path(p) for p in self.allowed_repo_roots]

    @classmethod
    def from_env(cls) -> "Settings":
        home = default_home()
        db = os.environ.get("MI_RECOVERY_DB")
        roots = [p for p in os.environ.get("MI_RECOVERY_ALLOWED_ROOTS", "").split(os.pathsep) if p]
        return cls(
            home=home,
            db_path=Path(db) if db else home / "recovery.db",
            host=os.environ.get("MI_RECOVERY_HOST", "127.0.0.1"),
            port=int(os.environ.get("MI_RECOVERY_PORT", "8789")),
            api_key=os.environ.get("MI_RECOVERY_API_KEY") or None,
            repeat_threshold=int(os.environ.get("MI_RECOVERY_REPEAT_THRESHOLD", "3")),
            no_progress_window=int(os.environ.get("MI_RECOVERY_NO_PROGRESS_WINDOW", "8")),
            excessive_files=int(os.environ.get("MI_RECOVERY_EXCESSIVE_FILES", "12")),
            excessive_lines=int(os.environ.get("MI_RECOVERY_EXCESSIVE_LINES", "800")),
            command_timeout=float(os.environ.get("MI_RECOVERY_COMMAND_TIMEOUT", "300")),
            test_command=os.environ.get("MI_RECOVERY_TEST_COMMAND") or None,
            lint_command=os.environ.get("MI_RECOVERY_LINT_COMMAND") or None,
            typecheck_command=os.environ.get("MI_RECOVERY_TYPECHECK_COMMAND") or None,
            allowed_repo_roots=[Path(p) for p in roots],
            allow_origin=os.environ.get("MI_RECOVERY_ALLOW_ORIGIN") or None,
        )


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings.from_env()
    return _settings


def reset_settings() -> None:
    global _settings
    _settings = None

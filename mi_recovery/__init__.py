"""MI-Recovery: failure detection and safe recovery for AI coding agents."""

from .config import Settings, get_settings
from .db import RecoveryStore
from .detector import Detector
from .engine import RecoveryEngine
from .gitops import GitError, GitRepo
from .models import EventKind, Session, SessionEvent
from .verify import Verifier

__version__ = "1.0.0"

__all__ = [
    "Settings",
    "get_settings",
    "RecoveryStore",
    "Detector",
    "RecoveryEngine",
    "GitError",
    "GitRepo",
    "EventKind",
    "Session",
    "SessionEvent",
    "Verifier",
    "__version__",
]

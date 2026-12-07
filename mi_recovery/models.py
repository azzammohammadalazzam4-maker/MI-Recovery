from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).isoformat(timespec="microseconds")


class EventKind(str, Enum):
    TASK_STARTED = "task_started"
    FILE_READ = "file_read"
    FILE_MODIFIED = "file_modified"
    COMMAND_EXECUTED = "command_executed"
    TEST_RUN = "test_run"
    TEST_FAILED = "test_failed"
    TEST_PASSED = "test_passed"
    AGENT_RESPONSE = "agent_response"
    TOOL_REPEATED = "tool_repeated"
    TASK_COMPLETED = "task_completed"
    ERROR = "error"


class SessionCreate(BaseModel):
    repo_path: str
    task: str = ""
    agent: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("repo_path")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("repo_path is required")
        return value.strip()


class Session(BaseModel):
    id: str
    repo_path: str
    task: str
    agent: str
    status: str
    head_commit: str | None = None
    created_at: str
    updated_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    event_count: int = 0


class EventCreate(BaseModel):
    kind: EventKind
    source: str = "agent"
    payload: dict[str, Any] = Field(default_factory=dict)


class SessionEvent(BaseModel):
    id: int
    session_id: str
    seq: int
    kind: EventKind
    source: str
    payload: dict[str, Any]
    created_at: str


class Evidence(BaseModel):
    description: str
    event_ids: list[int] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    snippet: str = ""
    verified: bool = True


class Detection(BaseModel):
    id: str | None = None
    session_id: str
    kind: Literal[
        "repeated_failure",
        "no_progress",
        "regression",
        "change_conflict",
        "error_recurrence",
        "excessive_modification",
        "dependency_failure",
    ]
    severity: Literal["info", "warning", "critical"]
    confidence: float = Field(ge=0.0, le=1.0)
    message: str
    evidence: list[Evidence] = Field(default_factory=list)
    recommendation: str = ""
    resolved: bool = False
    created_at: str = ""


class DiagnosticReport(BaseModel):
    session_id: str
    generated_at: str
    detections: list[Detection]
    verified_findings: list[Evidence]
    hypotheses: list[Evidence]
    related_files: list[str]
    error_signatures: list[str]
    diff_summary: dict[str, Any]
    suggested_next_steps: list[str]


class CheckpointCreate(BaseModel):
    label: str = ""
    note: str = ""
    include_untracked: bool = True


class Checkpoint(BaseModel):
    id: str
    session_id: str
    label: str
    commit_sha: str
    stash_sha: str | None = None
    directory: str
    files: list[str] = Field(default_factory=list)
    created_at: str
    note: str = ""


class RestoreRequest(BaseModel):
    checkpoint_id: str
    files: list[str] = Field(default_factory=list)
    confirm: bool = False


class PatchRequest(BaseModel):
    patch: str = ""
    checkpoint_id: str | None = None
    reverse: bool = False
    confirm: bool = False


class VerifyRequest(BaseModel):
    patch: str = ""
    command: str | None = None
    timeout: float | None = None
    checkpoint_id: str | None = None


class Verification(BaseModel):
    id: str | None = None
    session_id: str
    checkpoint_id: str | None = None
    command: str
    exit_code: int | None
    status: str
    output: str = ""
    baseline: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    duration_ms: float = 0.0
    created_at: str = ""


class RecoveryAction(BaseModel):
    id: int | None = None
    session_id: str
    checkpoint_id: str | None = None
    action: str
    detail: str = ""
    approved: bool = False
    created_at: str = ""


class LoopStatus(BaseModel):
    session_id: str
    looping: bool
    detections: list[Detection]
    failed_attempts: list[dict[str, Any]]
    recommendations: list[str]

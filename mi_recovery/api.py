"""FastAPI application for MI-Recovery."""

from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import __version__
from .config import Settings
from .engine import NotFound, RecoveryEngine, SafetyError
from .models import (
    CheckpointCreate,
    EventCreate,
    PatchRequest,
    RestoreRequest,
    SessionCreate,
    VerifyRequest,
)

DASHBOARD = Path(__file__).parent / "dashboard" / "index.html"


def create_app(settings: Settings | None = None,
               engine: RecoveryEngine | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state["engine"] = engine or RecoveryEngine(settings)
        yield
        state["engine"].db.close()

    app = FastAPI(title="MI-Recovery", version=__version__,
                  description="Failure detection and safe recovery for AI coding agents.",
                  lifespan=lifespan)
    if settings.allow_origin:
        app.add_middleware(CORSMiddleware, allow_origins=[settings.allow_origin],
                           allow_methods=["*"], allow_headers=["*"])

    def eng() -> RecoveryEngine:
        if "engine" not in state:
            state["engine"] = engine or RecoveryEngine(settings)
        return state["engine"]

    def auth(authorization: Optional[str] = Header(default=None),
             x_api_key: Optional[str] = Header(default=None)) -> None:
        if not settings.api_key:
            return
        provided = x_api_key or ""
        if authorization and authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
        if not provided or not secrets.compare_digest(provided, settings.api_key):
            raise HTTPException(status_code=401, detail="invalid or missing API key")

    guarded = [Depends(auth)]

    def _handle(exc: Exception) -> HTTPException:
        if isinstance(exc, NotFound):
            return HTTPException(status_code=404, detail=str(exc))
        if isinstance(exc, SafetyError):
            return HTTPException(status_code=409, detail={"error": "safety_refusal", "message": str(exc)})
        return HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "database": str(eng().settings.db_path),
                "auth_required": bool(settings.api_key),
                "test_command": settings.test_command or "python -m pytest -q"}

    # ------------------------------------------------------------- sessions
    @app.post("/api/sessions", status_code=201, dependencies=guarded)
    def create_session(payload: SessionCreate) -> dict[str, Any]:
        try:
            return eng().create_session(payload).model_dump()
        except SafetyError as exc:
            raise _handle(exc)

    @app.get("/api/sessions", dependencies=guarded)
    def list_sessions(active_only: bool = False) -> list[dict[str, Any]]:
        return [s.model_dump() for s in eng().list_sessions(active_only=active_only)]

    @app.get("/api/sessions/{session_id}", dependencies=guarded)
    def get_session(session_id: str) -> dict[str, Any]:
        session = eng().get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        return session.model_dump()

    @app.post("/api/sessions/{session_id}/events", status_code=201, dependencies=guarded)
    def add_event(session_id: str, payload: EventCreate) -> dict[str, Any]:
        try:
            return eng().add_event(session_id, payload).model_dump()
        except NotFound as exc:
            raise _handle(exc)

    @app.get("/api/sessions/{session_id}/timeline", dependencies=guarded)
    def timeline(session_id: str, limit: int = Query(default=500, ge=1, le=5000)) -> dict[str, Any]:
        try:
            engine = eng()
            return {"session": engine.get_session(session_id).model_dump(),
                    "events": engine.timeline(session_id)[:limit]}
        except (NotFound, AttributeError):
            raise HTTPException(status_code=404, detail="session not found")

    @app.post("/api/sessions/{session_id}/detect", dependencies=guarded)
    def detect(session_id: str) -> dict[str, Any]:
        try:
            findings = eng().detect(session_id)
        except NotFound as exc:
            raise _handle(exc)
        return {"detections": [d.model_dump() for d in findings],
                "count": len(findings)}

    @app.get("/api/detections", dependencies=guarded)
    def detections(session_id: Optional[str] = None, open_only: bool = False) -> list[dict[str, Any]]:
        return [d.model_dump() for d in eng().detections(session_id, unresolved_only=open_only)]

    @app.post("/api/detections/{detection_id}/resolve", dependencies=guarded)
    def resolve(detection_id: str) -> dict[str, Any]:
        return {"resolved": eng().resolve_detection(detection_id)}

    @app.get("/api/sessions/{session_id}/diagnostics", dependencies=guarded)
    def diagnostics(session_id: str) -> dict[str, Any]:
        try:
            return eng().diagnostics(session_id).model_dump()
        except NotFound as exc:
            raise _handle(exc)

    @app.get("/api/sessions/{session_id}/loop-status", dependencies=guarded)
    def loop_status(session_id: str) -> dict[str, Any]:
        try:
            return eng().loop_status(session_id).model_dump()
        except NotFound as exc:
            raise _handle(exc)

    # ------------------------------------------------------------- checkpoints
    @app.post("/api/sessions/{session_id}/checkpoints", status_code=201, dependencies=guarded)
    def checkpoint(session_id: str, payload: CheckpointCreate) -> dict[str, Any]:
        try:
            return eng().checkpoint(session_id, payload).model_dump()
        except (NotFound, SafetyError) as exc:
            raise _handle(exc)

    @app.get("/api/sessions/{session_id}/checkpoints", dependencies=guarded)
    def checkpoints(session_id: str) -> list[dict[str, Any]]:
        return [c.model_dump() for c in eng().checkpoints(session_id)]

    @app.get("/api/checkpoints/{checkpoint_id}/patch", dependencies=guarded)
    def checkpoint_patch(checkpoint_id: str) -> dict[str, Any]:
        try:
            return {"checkpoint_id": checkpoint_id,
                    "patch": eng().checkpoint_patch(checkpoint_id)}
        except (NotFound, FileNotFoundError) as exc:
            raise _handle(exc)

    @app.post("/api/sessions/{session_id}/restore", dependencies=guarded)
    def restore(session_id: str, payload: RestoreRequest) -> dict[str, Any]:
        try:
            return eng().restore(session_id, payload)
        except (NotFound, SafetyError, PermissionError, FileNotFoundError) as exc:
            raise _handle(exc)

    @app.post("/api/sessions/{session_id}/revert", dependencies=guarded)
    def revert(session_id: str, checkpoint_id: str = Query(...),
               confirm: bool = Query(default=False)) -> dict[str, Any]:
        try:
            return eng().revert_to_checkpoint(session_id, checkpoint_id, confirm=confirm)
        except (NotFound, SafetyError) as exc:
            raise _handle(exc)

    @app.post("/api/sessions/{session_id}/patches/preview", dependencies=guarded)
    def preview_patch(session_id: str, payload: PatchRequest) -> dict[str, Any]:
        try:
            return eng().preview_patch(session_id, payload.patch,
                                       payload.checkpoint_id, payload.reverse)
        except (NotFound, SafetyError, FileNotFoundError) as exc:
            raise _handle(exc)

    @app.post("/api/sessions/{session_id}/patches/apply", dependencies=guarded)
    def apply_patch(session_id: str, payload: PatchRequest) -> dict[str, Any]:
        try:
            return eng().apply_patch(session_id, payload)
        except (NotFound, SafetyError, FileNotFoundError) as exc:
            raise _handle(exc)

    @app.post("/api/sessions/{session_id}/verify", dependencies=guarded)
    def verify(session_id: str, payload: VerifyRequest) -> dict[str, Any]:
        try:
            return eng().verify(session_id, payload).model_dump()
        except (NotFound, SafetyError) as exc:
            raise _handle(exc)

    @app.get("/api/sessions/{session_id}/verifications", dependencies=guarded)
    def verifications(session_id: str) -> list[dict[str, Any]]:
        return [v.model_dump() for v in eng().verifications(session_id)]

    @app.get("/api/sessions/{session_id}/recoveries", dependencies=guarded)
    def recoveries(session_id: str) -> list[dict[str, Any]]:
        return [r.model_dump() for r in eng().recoveries(session_id)]

    # ------------------------------------------------------------- global views
    @app.get("/api/stats", dependencies=guarded)
    def stats() -> dict[str, Any]:
        return eng().stats()

    @app.get("/api/overview", dependencies=guarded)
    def overview() -> dict[str, Any]:
        engine = eng()
        sessions = engine.list_sessions()
        return {
            "stats": engine.stats(),
            "sessions": [s.model_dump() for s in sessions[:25]],
            "detections": [d.model_dump() for d in engine.detections(unresolved_only=True)[:20]],
            "recoveries": [r.model_dump() for r in engine.recoveries()[:20]],
            "verifications": [v.model_dump() for v in engine.verifications()[:10]],
        }

    @app.get("/api/settings", dependencies=guarded)
    def settings_view() -> dict[str, Any]:
        return {
            "version": __version__, "database": str(settings.db_path),
            "host": settings.host, "port": settings.port,
            "repeat_threshold": settings.repeat_threshold,
            "no_progress_window": settings.no_progress_window,
            "excessive_files": settings.excessive_files,
            "excessive_lines": settings.excessive_lines,
            "command_timeout": settings.command_timeout,
            "test_command": settings.test_command or "python -m pytest -q",
            "allowed_repo_roots": [str(p) for p in settings.allowed_repo_roots],
            "auth_required": bool(settings.api_key),
        }

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        if not DASHBOARD.exists():
            raise HTTPException(status_code=500, detail="dashboard not installed")
        return FileResponse(DASHBOARD, media_type="text/html")

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    return app


app = create_app()


def main() -> None:  # pragma: no cover
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run("mi_recovery.api:app", host=settings.host, port=settings.port)

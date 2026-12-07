"""CLI for MI-Recovery."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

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


def _engine(args: argparse.Namespace) -> RecoveryEngine:
    settings = Settings.from_env()
    if getattr(args, "db", None):
        settings.db_path = Path(args.db)
        settings.home = Path(args.db).parent
    if getattr(args, "test_command", None):
        settings.test_command = args.test_command
    return RecoveryEngine(settings)


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    settings = Settings.from_env()
    if args.db:
        settings.db_path = Path(args.db)
    uvicorn.run("mi_recovery.api:app", host=args.host, port=args.port)
    return 0


def cmd_session(args: argparse.Namespace) -> int:
    engine = _engine(args)
    if args.action == "create":
        _print(engine.create_session(SessionCreate(
            repo_path=args.repo, task=args.task or "", agent=args.agent or "")).model_dump())
    elif args.action == "show":
        session = engine.get_session(args.id)
        if session is None:
            _print({"error": "session not found"})
            return 1
        _print({"session": session.model_dump(), "detections": [
            d.model_dump() for d in engine.detections(args.id, unresolved_only=True)]})
    else:
        _print([s.model_dump() for s in engine.list_sessions(active_only=args.active)])
    return 0


def cmd_event(args: argparse.Namespace) -> int:
    engine = _engine(args)
    payload = json.loads(args.payload) if args.payload else {}
    payload.setdefault("command", args.command) if args.command else None
    if args.exit_code is not None:
        payload["exit_code"] = args.exit_code
    if args.output:
        payload["output"] = Path(args.output).read_text(encoding="utf-8") if Path(args.output).exists() else args.output
    event = engine.add_event(args.session, EventCreate(
        kind=args.kind, payload={k: v for k, v in payload.items() if v is not None},
        source=args.source))
    _print(event.model_dump())
    return 0


def cmd_detect(args: argparse.Namespace) -> int:
    engine = _engine(args)
    findings = engine.detect(args.session)
    _print([d.model_dump() for d in findings])
    return 0


def cmd_diagnose(args: argparse.Namespace) -> int:
    engine = _engine(args)
    _print(engine.diagnostics(args.session).model_dump())
    return 0


def cmd_checkpoint(args: argparse.Namespace) -> int:
    engine = _engine(args)
    if args.action == "create":
        _print(engine.checkpoint(args.session, CheckpointCreate(
            label=args.label or "", note=args.note or "")).model_dump())
    elif args.action == "patch":
        _print({"patch": engine.checkpoint_patch(args.id)})
    else:
        _print([c.model_dump() for c in engine.checkpoints(args.session)])
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        _print(engine.restore(args.session, RestoreRequest(
            checkpoint_id=args.checkpoint, files=args.file or [], confirm=args.confirm)))
    except SafetyError as exc:
        _print({"refused": str(exc)})
        return 1
    return 0


def cmd_revert(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        _print(engine.revert_to_checkpoint(args.session, args.checkpoint, confirm=args.confirm))
    except SafetyError as exc:
        _print({"refused": str(exc)})
        return 1
    return 0


def cmd_patch(args: argparse.Namespace) -> int:
    engine = _engine(args)
    patch = Path(args.file).read_text(encoding="utf-8") if args.file else ""
    try:
        if args.action == "preview":
            _print(engine.preview_patch(args.session, patch, args.checkpoint))
        else:
            _print(engine.apply_patch(args.session, PatchRequest(
                patch=patch, checkpoint_id=args.checkpoint, reverse=args.reverse,
                confirm=args.confirm)))
    except SafetyError as exc:
        _print({"refused": str(exc)})
        return 1
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    engine = _engine(args)
    patch = Path(args.file).read_text(encoding="utf-8") if args.file else ""
    try:
        result = engine.verify(args.session, VerifyRequest(
            patch=patch, checkpoint_id=args.checkpoint, command=args.command,
            timeout=args.timeout))
    except SafetyError as exc:
        _print({"refused": str(exc)})
        return 1
    _print({
        "status": result.status, "command": result.command,
        "baseline": result.baseline, "result": result.result,
        "duration_ms": result.duration_ms, "output_tail": result.output[-1500:],
    })
    return 0 if result.status != "regressed" else 2


def cmd_stats(args: argparse.Namespace) -> int:
    _print(_engine(args).stats())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mi-recovery",
                                     description="Failure detection and safe recovery for agents")
    parser.add_argument("--db")
    parser.add_argument("--test-command")
    parser.add_argument("--version", action="version", version=f"mi-recovery {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="run the API and dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8789)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("session", help="create, show or list monitored sessions")
    p.add_argument("action", choices=["create", "show", "list"], nargs="?", default="list")
    p.add_argument("id", nargs="?", default="")
    p.add_argument("--repo")
    p.add_argument("--task")
    p.add_argument("--agent")
    p.add_argument("--active", action="store_true")
    p.set_defaults(func=cmd_session)

    p = sub.add_parser("event", help="record an agent event")
    p.add_argument("session")
    p.add_argument("kind")
    p.add_argument("--payload", help="JSON payload")
    p.add_argument("--command")
    p.add_argument("--exit-code", type=int, dest="exit_code")
    p.add_argument("--output", help="text or a file path")
    p.add_argument("--source", default="cli")
    p.set_defaults(func=cmd_event)

    p = sub.add_parser("detect", help="run failure detection on a session")
    p.add_argument("session")
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser("diagnose", help="print the root-cause report")
    p.add_argument("session")
    p.set_defaults(func=cmd_diagnose)

    p = sub.add_parser("checkpoint", help="create, list or print checkpoints")
    p.add_argument("action", choices=["create", "list", "patch"], nargs="?", default="list")
    p.add_argument("session")
    p.add_argument("--id", help="checkpoint id for 'patch'")
    p.add_argument("--label")
    p.add_argument("--note")
    p.set_defaults(func=cmd_checkpoint)

    p = sub.add_parser("restore", help="restore files from a checkpoint")
    p.add_argument("session")
    p.add_argument("--checkpoint", required=True)
    p.add_argument("--file", action="append")
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("revert", help="revert tracked paths to a checkpoint")
    p.add_argument("session")
    p.add_argument("--checkpoint", required=True)
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=cmd_revert)

    p = sub.add_parser("patch", help="preview or apply a patch")
    p.add_argument("action", choices=["preview", "apply"], nargs="?", default="preview")
    p.add_argument("session")
    p.add_argument("--file")
    p.add_argument("--checkpoint")
    p.add_argument("--reverse", action="store_true")
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=cmd_patch)

    p = sub.add_parser("verify", help="verify a repair in an isolated worktree")
    p.add_argument("session")
    p.add_argument("--file")
    p.add_argument("--checkpoint")
    p.add_argument("--command")
    p.add_argument("--timeout", type=float)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("stats", help="aggregate statistics")
    p.set_defaults(func=cmd_stats)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (NotFound, SafetyError) as exc:
        print(json.dumps({"error": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

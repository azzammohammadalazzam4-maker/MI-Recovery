"""Recovery engine: sessions, events, detection, checkpoints, safe recovery, verification."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from .config import Settings
from .db import RecoveryStore
from .detector import Detector, apply_completed
from .diagnostics import build_report
from .gitops import GitError, GitRepo, UnsafeCommandError, is_within
from .models import (
    Checkpoint,
    CheckpointCreate,
    Detection,
    DiagnosticReport,
    EventCreate,
    Evidence,
    LoopStatus,
    PatchRequest,
    RecoveryAction,
    RestoreRequest,
    Session,
    SessionCreate,
    SessionEvent,
    Verification,
    VerifyRequest,
    iso,
)
from .verify import UnsafeVerificationError, Verifier


class NotFound(Exception):
    pass


class SafetyError(Exception):
    pass


class RecoveryEngine:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.db = RecoveryStore(self.settings.db_path)
        self.detector = Detector(self.settings)
        self.verifier = Verifier(self.settings)

    # ------------------------------------------------------------------
    # sessions
    # ------------------------------------------------------------------
    def create_session(self, payload: SessionCreate) -> Session:
        try:
            repo = GitRepo(payload.repo_path)
        except GitError as exc:
            raise SafetyError(str(exc))
        if self.settings.allowed_repo_roots and not any(
                is_within(repo.root, root) for root in self.settings.allowed_repo_roots):
            raise SafetyError(
                f"repository {repo.root} is outside MI_RECOVERY_ALLOWED_ROOTS")
        sid = str(uuid.uuid4())
        now = iso()
        try:
            head = repo.head()
        except GitError:
            head = None
        self.db.execute(
            "INSERT INTO sessions(id, repo_path, task, agent, status, head_commit, metadata,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (sid, str(repo.root), payload.task, payload.agent, "active", head,
             json.dumps(payload.metadata), now, now))
        session = self.get_session(sid)
        assert session is not None
        return session

    def get_session(self, session_id: str) -> Session | None:
        row = self.db.one("SELECT * FROM sessions WHERE id = ?", (session_id,))
        if row is None:
            return None
        count = self.db.one("SELECT COUNT(*) AS c FROM events WHERE session_id = ?", (session_id,))
        return Session(
            id=row["id"], repo_path=row["repo_path"], task=row["task"], agent=row["agent"],
            status=row["status"], head_commit=row["head_commit"], created_at=row["created_at"],
            updated_at=row["updated_at"], metadata=json.loads(row["metadata"] or "{}"),
            event_count=int(count["c"]) if count else 0)

    def list_sessions(self, active_only: bool = False) -> list[Session]:
        sql = "SELECT id FROM sessions"
        if active_only:
            sql += " WHERE status = 'active'"
        sql += " ORDER BY created_at DESC"
        sessions = []
        for row in self.db.query(sql):
            session = self.get_session(row["id"])
            if session:
                sessions.append(session)
        return sessions

    def repo_for(self, session: Session) -> GitRepo:
        return GitRepo(session.repo_path)

    def _require_session(self, session_id: str) -> Session:
        session = self.get_session(session_id)
        if session is None:
            raise NotFound(f"session {session_id} not found")
        return session

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------
    def add_event(self, session_id: str, event: EventCreate) -> SessionEvent:
        session = self._require_session(session_id)
        seq = self.db.next_seq(session_id)
        now = iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO events(session_id, seq, kind, source, payload, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (session_id, seq, event.kind.value, event.source,
                 json.dumps(event.payload, default=str), now))
            event_id = int(cur.lastrowid)
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        if event.kind.value == "task_completed":
            self.db.execute("UPDATE sessions SET status = 'completed' WHERE id = ?", (session_id,))
        self._auto_detect(session)
        return SessionEvent(
            id=event_id, session_id=session_id, seq=seq, kind=event.kind,
            source=event.source, payload=event.payload, created_at=now)

    def events(self, session_id: str, limit: int = 1000) -> list[SessionEvent]:
        self._require_session(session_id)
        return [
            SessionEvent(
                id=r["id"], session_id=r["session_id"], seq=r["seq"], kind=r["kind"],
                source=r["source"], payload=json.loads(r["payload"] or "{}"),
                created_at=r["created_at"])
            for r in self.db.events(session_id, limit)
        ]

    def timeline(self, session_id: str) -> list[dict[str, Any]]:
        return [
            {"id": e.id, "seq": e.seq, "kind": e.kind.value, "source": e.source,
             "payload": e.payload, "at": e.created_at}
            for e in self.events(session_id)
        ]

    # ------------------------------------------------------------------
    # detection
    # ------------------------------------------------------------------
    def detect(self, session_id: str) -> list[Detection]:
        session = self._require_session(session_id)
        events = self.events(session_id)
        findings = self.detector.detect(session, events, session.repo_path)
        if apply_completed(events):
            findings = [f for f in findings if f.kind not in {"no_progress"}]
        self._persist(findings)
        return findings

    def _auto_detect(self, session: Session) -> None:
        findings = self.detector.detect(session, self.events(session.id), session.repo_path)
        self._persist(findings)

    def _persist(self, findings: list[Detection]) -> None:
        for finding in findings:
            existing = self.db.one(
                "SELECT id FROM detections WHERE session_id = ? AND kind = ? AND message = ?"
                " AND resolved = 0", (finding.session_id, finding.kind, finding.message))
            if existing:
                finding.id = existing["id"]
                continue
            finding.id = str(uuid.uuid4())
            finding.created_at = iso()
            self.db.execute(
                "INSERT INTO detections(id, session_id, kind, severity, confidence, message,"
                " evidence, recommendation, resolved, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (finding.id, finding.session_id, finding.kind, finding.severity,
                 finding.confidence, finding.message,
                 json.dumps([e.model_dump() for e in finding.evidence]),
                 finding.recommendation, 0, finding.created_at))

    def detections(self, session_id: str | None = None,
                   unresolved_only: bool = False) -> list[Detection]:
        sql = "SELECT * FROM detections WHERE 1=1"
        params: list[Any] = []
        if session_id:
            sql += " AND session_id = ?"
            params.append(session_id)
        if unresolved_only:
            sql += " AND resolved = 0"
        sql += " ORDER BY created_at DESC"
        out = []
        for row in self.db.query(sql, params):
            out.append(Detection(
                id=row["id"], session_id=row["session_id"], kind=row["kind"],
                severity=row["severity"], confidence=row["confidence"],
                message=row["message"],
                evidence=[Evidence(**e) for e in json.loads(row["evidence"] or "[]")],
                recommendation=row["recommendation"], resolved=bool(row["resolved"]),
                created_at=row["created_at"]))
        return out

    def resolve_detection(self, detection_id: str) -> bool:
        cur = self.db.execute("UPDATE detections SET resolved = 1 WHERE id = ?", (detection_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # checkpoints
    # ------------------------------------------------------------------
    def checkpoint(self, session_id: str, payload: CheckpointCreate) -> Checkpoint:
        session = self._require_session(session_id)
        repo = self.repo_for(session)
        dest = Path(self.settings.home) / "checkpoints" / session_id
        result = repo.create_checkpoint(
            dest, label=payload.label, note=payload.note,
            include_untracked=payload.include_untracked)
        cid = result["id"]
        meta = result["meta"]
        now = iso()
        directory = result["directory"]
        self.db.execute(
            "INSERT INTO checkpoints(id, session_id, label, commit_sha, stash_sha, directory,"
            " files, note, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (cid, session_id, payload.label, meta["commit_sha"], meta.get("stash_sha"),
             directory, json.dumps(meta["files"]), payload.note, now))
        self._log_recovery(session_id, cid, "checkpoint.created",
                           f"{len(meta['files'])} files, commit {meta['commit_sha'][:8]}",
                           approved=True)
        return self.get_checkpoint(cid)

    def get_checkpoint(self, checkpoint_id: str) -> Checkpoint:
        row = self.db.one("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,))
        if row is None:
            raise NotFound(f"checkpoint {checkpoint_id} not found")
        return Checkpoint(
            id=row["id"], session_id=row["session_id"], label=row["label"],
            commit_sha=row["commit_sha"], stash_sha=row["stash_sha"],
            directory=row["directory"], files=json.loads(row["files"] or "[]"),
            created_at=row["created_at"], note=row["note"])

    def checkpoints(self, session_id: str | None = None) -> list[Checkpoint]:
        sql = "SELECT id FROM checkpoints"
        params: list[Any] = []
        if session_id:
            sql += " WHERE session_id = ?"
            params.append(session_id)
        sql += " ORDER BY created_at DESC"
        return [self.get_checkpoint(r["id"]) for r in self.db.query(sql, params)]

    # ------------------------------------------------------------------
    # recovery operations (all require explicit confirmation)
    # ------------------------------------------------------------------
    def restore(self, session_id: str, request: RestoreRequest) -> dict[str, Any]:
        if not request.confirm:
            raise SafetyError("restore requires confirm=true; no file was modified")
        session = self._require_session(session_id)
        checkpoint = self.get_checkpoint(request.checkpoint_id)
        if checkpoint.session_id != session_id:
            raise SafetyError("checkpoint belongs to a different session")
        repo = self.repo_for(session)
        files = request.files or checkpoint.files
        if not files:
            return {"restored": [], "message": "checkpoint contains no files"}
        restored = repo.restore_files(checkpoint.directory, files)
        self._log_recovery(session_id, checkpoint.id, "files.restored",
                           ", ".join(restored), approved=True)
        self.add_event(session_id, EventCreate(kind="file_modified", source="mi-recovery",
                                               payload={"path": f"(restored {len(restored)} files)"}))
        return {"restored": restored, "checkpoint": checkpoint.id,
                "commit_sha": checkpoint.commit_sha}

    def checkpoint_patch(self, checkpoint_id: str) -> str:
        checkpoint = self.get_checkpoint(checkpoint_id)
        path = Path(checkpoint.directory) / "worktree.patch"
        if not path.exists():
            raise NotFound("patch file missing from checkpoint")
        return path.read_text(encoding="utf-8", errors="replace")

    def preview_patch(self, session_id: str, patch: str = "",
                      checkpoint_id: str | None = None, reverse: bool = False) -> dict[str, Any]:
        session = self._require_session(session_id)
        repo = self.repo_for(session)
        if not patch and checkpoint_id:
            patch = self.checkpoint_patch(checkpoint_id)
            if reverse:
                # reverse of a checkpoint patch restores the checkpointed state
                patch = self.checkpoint_patch(checkpoint_id)
        if not patch.strip():
            raise SafetyError("no patch supplied")
        check = repo.patch_check(patch)
        return {"applies": check.ok, "error": check.stderr.strip()[:800],
                "patch": patch, "reverse": reverse, "sha256":
                    hashlib.sha256(patch.encode()).hexdigest()[:16]}

    def apply_patch(self, session_id: str, request: PatchRequest) -> dict[str, Any]:
        if not request.confirm:
            raise SafetyError("applying a patch requires confirm=true; nothing was modified")
        patch = request.patch
        if not patch and request.checkpoint_id:
            patch = self.checkpoint_patch(request.checkpoint_id)
        if not patch.strip():
            raise SafetyError("no patch supplied")
        session = self._require_session(session_id)
        repo = self.repo_for(session)
        repo.apply_patch(patch, reverse=request.reverse)
        self._log_recovery(session_id, request.checkpoint_id, "patch.applied",
                           f"sha256:{hashlib.sha256(patch.encode()).hexdigest()[:16]}",
                           approved=True)
        return {"applied": True, "reverse": request.reverse,
                "sha256": hashlib.sha256(patch.encode()).hexdigest()[:16]}

    def revert_to_checkpoint(self, session_id: str, checkpoint_id: str,
                             confirm: bool = False) -> dict[str, Any]:
        """Reset tracked files to the checkpoint commit and re-copy its files.

        Refuses to delete untracked files; everything it overwrites is logged.
        """
        if not confirm:
            raise SafetyError("revert requires confirm=true; nothing was modified")
        session = self._require_session(session_id)
        checkpoint = self.get_checkpoint(checkpoint_id)
        if checkpoint.session_id != session_id:
            raise SafetyError("checkpoint belongs to a different session")
        repo = self.repo_for(session)
        # Only tracked files at the checkpointed commit are restored, via `git checkout`
        # with explicit paths (never `git reset --hard`).
        try:
            restored = repo.restore_tracked_paths(checkpoint.commit_sha, repo.changed_paths())
        except (GitError, UnsafeCommandError) as exc:
            raise SafetyError(f"could not restore tracked files: {exc}")
        copied = repo.restore_files(checkpoint.directory, checkpoint.files)
        self._log_recovery(session_id, checkpoint_id, "reverted",
                           f"{len(restored)} tracked files, {len(copied)} checkpoint copies",
                           approved=True)
        return {"checkout_restored": restored, "file_copies": copied}

    # ------------------------------------------------------------------
    # verification
    # ------------------------------------------------------------------
    def verify(self, session_id: str, request: VerifyRequest) -> Verification:
        session = self._require_session(session_id)
        repo = self.repo_for(session)
        patch = request.patch
        if not patch and request.checkpoint_id:
            patch = self.checkpoint_patch(request.checkpoint_id)
        try:
            outcome = self.verifier.verify_patch(
                repo, patch, command=request.command, timeout=request.timeout)
        except (UnsafeVerificationError, UnsafeCommandError, GitError) as exc:
            raise SafetyError(str(exc))
        vid = str(uuid.uuid4())
        now = iso()
        verification = Verification(
            id=vid, session_id=session_id, checkpoint_id=request.checkpoint_id,
            command=outcome.get("command", request.command or self.verifier.default_command()),
            exit_code=(outcome.get("result") or {}).get("exit_code"),
            status=outcome.get("status", "unknown"),
            output=(outcome.get("result") or {}).get("output", "")[-8000:],
            baseline=outcome.get("baseline") or {},
            result={k: v for k, v in (outcome.get("result") or {}).items() if k != "output"},
            duration_ms=float(outcome.get("duration_ms") or 0), created_at=now)
        self.db.execute(
            "INSERT INTO verifications(id, session_id, checkpoint_id, command, exit_code,"
            " status, output, baseline, result, duration_ms, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (verification.id, session_id, request.checkpoint_id, verification.command,
             verification.exit_code, verification.status, verification.output,
             json.dumps(verification.baseline), json.dumps(verification.result),
             verification.duration_ms, now))
        self._log_recovery(session_id, request.checkpoint_id, "verification.run",
                           f"{verification.status} (baseline "
                           f"{verification.baseline.get('status', '?')})", approved=True)
        verification.baseline = {**verification.baseline, "patch": outcome.get("patch"),
                                 "worktree": outcome.get("worktree")}
        verification.result = {**verification.result, "diff": outcome.get("diff", ""),
                               "comparison": outcome.get("comparison", {})}
        return verification

    def verifications(self, session_id: str | None = None) -> list[Verification]:
        sql = "SELECT * FROM verifications"
        params: list[Any] = []
        if session_id:
            sql += " WHERE session_id = ?"
            params.append(session_id)
        sql += " ORDER BY created_at DESC"
        out = []
        for row in self.db.query(sql, params):
            out.append(Verification(
                id=row["id"], session_id=row["session_id"], checkpoint_id=row["checkpoint_id"],
                command=row["command"], exit_code=row["exit_code"], status=row["status"],
                output=row["output"], baseline=json.loads(row["baseline"] or "{}"),
                result=json.loads(row["result"] or "{}"), duration_ms=row["duration_ms"],
                created_at=row["created_at"]))
        return out

    # ------------------------------------------------------------------
    # diagnostics and agent control
    # ------------------------------------------------------------------
    def diagnostics(self, session_id: str) -> DiagnosticReport:
        session = self._require_session(session_id)
        events = self.events(session_id)
        findings = self.detections(session_id, unresolved_only=True)
        return build_report(session, events, findings)

    def loop_status(self, session_id: str) -> LoopStatus:
        session = self._require_session(session_id)
        findings = [d for d in self.detections(session_id, unresolved_only=True)
                    if d.kind in {"repeated_failure", "no_progress", "change_conflict",
                                  "error_recurrence"}]
        failed = []
        for event in self.events(session_id):
            if event.kind.value in {"command_executed", "test_run"} and int(
                    event.payload.get("exit_code", 0) or 0) != 0:
                failed.append({"seq": event.seq,
                               "command": str(event.payload.get("command", ""))[:300],
                               "exit_code": int(event.payload.get("exit_code", 0) or 0),
                               "output": str(event.payload.get("output", ""))[-400:]})
        return LoopStatus(
            session_id=session_id, looping=bool(findings), detections=findings,
            failed_attempts=failed[-20:],
            recommendations=[d.recommendation for d in findings if d.recommendation],
        )

    def recoveries(self, session_id: str | None = None) -> list[RecoveryAction]:
        sql = "SELECT * FROM recoveries"
        params: list[Any] = []
        if session_id:
            sql += " WHERE session_id = ?"
            params.append(session_id)
        sql += " ORDER BY id DESC LIMIT 200"
        return [RecoveryAction(id=r["id"], session_id=r["session_id"],
                               checkpoint_id=r["checkpoint_id"], action=r["action"],
                               detail=r["detail"], approved=bool(r["approved"]),
                               created_at=r["created_at"])
                for r in self.db.query(sql, params)]

    def _log_recovery(self, session_id: str, checkpoint_id: str | None, action: str,
                      detail: str, approved: bool) -> None:
        self.db.execute(
            "INSERT INTO recoveries(session_id, checkpoint_id, action, detail, approved,"
            " created_at) VALUES (?,?,?,?,?,?)",
            (session_id, checkpoint_id, action, detail[:2000], 1 if approved else 0, iso()))

    # ------------------------------------------------------------------
    def stats(self) -> dict[str, Any]:
        session_count = self.db.one("SELECT COUNT(*) AS c FROM sessions")
        active = self.db.one("SELECT COUNT(*) AS c FROM sessions WHERE status='active'")
        events = self.db.one("SELECT COUNT(*) AS c FROM events")
        detections = self.db.one(
            "SELECT COUNT(*) AS c, SUM(CASE WHEN resolved=1 THEN 1 ELSE 0 END) AS r"
            " FROM detections")
        checkpoints = self.db.one("SELECT COUNT(*) AS c FROM checkpoints")
        verifications = self.db.one(
            "SELECT COUNT(*) AS c, SUM(CASE WHEN status='improved' THEN 1 ELSE 0 END) AS improved,"
            " SUM(CASE WHEN status='regressed' THEN 1 ELSE 0 END) AS regressed FROM verifications")
        by_kind = {r["kind"]: r["c"] for r in self.db.query(
            "SELECT kind, COUNT(*) AS c FROM detections GROUP BY kind")}
        return {
            "sessions": int(session_count["c"]) if session_count else 0,
            "active_sessions": int(active["c"]) if active else 0,
            "events": int(events["c"]) if events else 0,
            "detections": int(detections["c"]) if detections else 0,
            "detections_open": (int(detections["c"] or 0) - int(detections["r"] or 0))
                               if detections else 0,
            "detections_by_kind": by_kind,
            "checkpoints": int(checkpoints["c"]) if checkpoints else 0,
            "verifications": int(verifications["c"]) if verifications else 0,
            "verifications_improved": int(verifications["improved"] or 0) if verifications else 0,
            "verifications_regressed": int(verifications["regressed"] or 0) if verifications else 0,
            "recoveries": int((self.db.one("SELECT COUNT(*) AS c FROM recoveries") or {"c": 0})["c"]),
        }

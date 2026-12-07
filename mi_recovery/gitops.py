"""Safe Git integration via subprocess (no shell, no untrusted arguments)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

GIT_TIMEOUT = 60.0
DESTRUCTIVE = {"reset", "clean", "checkout", "restore", "rebase", "push", "stash"}


class GitError(RuntimeError):
    pass


class UnsafeCommandError(RuntimeError):
    pass


@dataclass
class CommandResult:
    code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.code == 0


@dataclass
class RepoStatus:
    branch: str
    head: str
    dirty: bool
    staged: list[str]
    unstaged: list[str]
    untracked: list[str]


class GitRepo:
    """Thin, validated wrapper around the git CLI.

    All arguments are passed as a list with ``shell=False``; user-supplied paths are
    validated to stay inside the repository.
    """

    def __init__(self, path: str | Path) -> None:
        self.root = Path(path).resolve()
        if not self.root.is_dir():
            raise GitError(f"repository path is not a directory: {self.root}")
        result = self._run(["rev-parse", "--show-toplevel"], check=False)
        if not result.ok:
            raise GitError(f"not a git repository: {self.root}")
        self.root = Path(result.stdout.strip()).resolve()

    # ------------------------------------------------------------------
    def _run(self, args: Iterable[str], check: bool = True,
             timeout: float = GIT_TIMEOUT) -> CommandResult:
        argv = [a for a in args]
        if argv and argv[0].lower() in DESTRUCTIVE:
            raise UnsafeCommandError(
                f"refusing destructive git command '{argv[0]}' - use an explicit, reviewed "
                "recovery operation instead")
        try:
            proc = subprocess.run(
                ["git", *argv], cwd=str(self.root), shell=False, capture_output=True,
                text=True, timeout=timeout, encoding="utf-8", errors="replace")
        except FileNotFoundError as exc:
            raise GitError("git executable not found on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {argv[0]} timed out") from exc
        result = CommandResult(proc.returncode, proc.stdout, proc.stderr)
        if check and not result.ok:
            raise GitError(f"git {' '.join(argv)} failed: {result.stderr.strip()[:400]}")
        return result

    def is_git_repo(self) -> bool:
        return self._run(["rev-parse", "--is-inside-work-tree"], check=False).ok

    def head(self) -> str:
        return self._run(["rev-parse", "HEAD"]).stdout.strip()

    def branch(self) -> str:
        res = self._run(["rev-parse", "--abbrev-ref", "HEAD"], check=False)
        return res.stdout.strip() or "unknown"

    def status(self) -> RepoStatus:
        raw = self._run(["status", "--porcelain=v1", "-uall"]).stdout
        staged: list[str] = []
        unstaged: list[str] = []
        untracked: list[str] = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            code, path = line[:2], line[3:].strip()
            if path.startswith('"') and path.endswith('"'):
                try:
                    path = json.loads(path)
                except json.JSONDecodeError:
                    path = path.strip('"')
            if code == "??":
                untracked.append(path)
            else:
                if code[0] not in {" ", "?"}:
                    staged.append(path)
                if code[1] not in {" ", "?"}:
                    unstaged.append(path)
        return RepoStatus(branch=self.branch(), head=self.head(),
                          dirty=bool(raw.strip()), staged=staged, unstaged=unstaged,
                          untracked=untracked)

    def diff(self, staged: bool = False, context: int = 3) -> str:
        args = ["diff", f"-U{context}"]
        if staged:
            args.append("--cached")
        return self._run(args).stdout

    def diff_head(self, context: int = 3) -> str:
        return self._run(["diff", "HEAD", f"-U{context}"]).stdout

    def diff_stat(self) -> dict[str, Any]:
        raw = self._run(["diff", "HEAD", "--numstat"]).stdout.strip()
        files = []
        total_add = total_del = 0
        for line in raw.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            added, deleted, path = parts
            add = int(added) if added.isdigit() else 0
            delete = int(deleted) if deleted.isdigit() else 0
            total_add += add
            total_del += delete
            files.append({"path": path, "added": add, "deleted": delete})
        return {"files": files, "files_changed": len(files), "added": total_add,
                "deleted": total_del}

    def stash_create(self) -> str | None:
        """Create a stash commit without touching the working tree.

        ``git stash create`` records the working tree as a commit object and leaves the
        workspace untouched - an extra safety net alongside the file copies.
        """
        result = self._run_raw(["git", "stash", "create"])
        sha = result.stdout.strip()
        return sha or None

    def _run_raw(self, argv: list[str], timeout: float = GIT_TIMEOUT) -> CommandResult:
        proc = subprocess.run(argv, cwd=str(self.root), shell=False, capture_output=True,
                              text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return CommandResult(proc.returncode, proc.stdout, proc.stderr)

    def keep_object(self, sha: str) -> None:
        self._run(["update-ref", f"refs/mi-recovery/checkpoints/{sha}", sha])

    # ------------------------------------------------------------------
    def safe_path(self, relative: str) -> Path:
        if not relative or "\x00" in relative:
            raise UnsafeCommandError("empty or invalid path")
        candidate = (self.root / relative).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise UnsafeCommandError(f"path escapes the repository: {relative}") from exc
        return candidate

    def changed_paths(self) -> list[str]:
        status = self.status()
        return sorted(set(status.staged) | set(status.unstaged) | set(status.untracked))

    # ------------------------------------------------------------------
    def create_checkpoint(self, dest_root: str | Path, label: str = "",
                          note: str = "", include_untracked: bool = True) -> dict[str, Any]:
        status = self.status()
        head = status.head
        cid = uuid.uuid4().hex[:16]
        directory = Path(dest_root) / cid
        files_dir = directory / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        patch = self.diff_head()
        (directory / "worktree.patch").write_text(patch, encoding="utf-8")
        staged = self.diff(staged=True)
        (directory / "staged.patch").write_text(staged, encoding="utf-8")

        stash_sha = self.stash_create()
        if stash_sha:
            self.keep_object(stash_sha)

        saved: list[str] = []
        for rel in self.changed_paths():
            if rel.endswith("/"):
                continue
            target = self.safe_path(rel)
            if not target.is_file():
                continue
            if not include_untracked and rel in status.untracked:
                continue
            dest = files_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target, dest)
            saved.append(rel)

        meta = {
            "id": cid, "label": label, "note": note, "commit_sha": head,
            "branch": status.branch, "stash_sha": stash_sha,
            "staged": status.staged, "unstaged": status.unstaged,
            "untracked": status.untracked, "files": saved,
        }
        (directory / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return {"id": cid, "directory": str(directory), "meta": meta, "patch": patch}

    def restore_files(self, checkpoint_dir: str | Path, files: Iterable[str]) -> list[str]:
        base = Path(checkpoint_dir)
        files_dir = base / "files"
        restored: list[str] = []
        for rel in files:
            source = (files_dir / rel).resolve()
            if not str(source).startswith(str(files_dir.resolve())):
                raise UnsafeCommandError(f"checkpoint path escapes: {rel}")
            if not source.is_file():
                raise FileNotFoundError(f"file not present in checkpoint: {rel}")
            target = self.safe_path(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            restored.append(rel)
        return restored

    def apply_patch(self, patch: str, reverse: bool = False, check_only: bool = False,
                    cwd: str | Path | None = None) -> CommandResult:
        if not patch.strip():
            raise GitError("empty patch")
        workdir = Path(cwd).resolve() if cwd else self.root
        base = ["git", "apply", "--whitespace=nowarn"] + (["-R"] if reverse else [])

        def _apply(extra: list[str]) -> CommandResult:
            # Bytes, never text mode: on Windows text-mode stdin rewrites \n as \r\n and
            # the patch silently stops applying.
            proc = subprocess.run(base + extra, cwd=str(workdir), input=patch.encode("utf-8"),
                                  capture_output=True, shell=False, timeout=GIT_TIMEOUT)
            return CommandResult(proc.returncode, proc.stdout.decode(errors="replace"),
                                 proc.stderr.decode(errors="replace"))

        check = _apply(["--check"])
        if not check.ok:
            if check_only:
                return check
            raise GitError(f"git apply --check failed: {check.stderr.strip()[:400]}")
        if check_only:
            return check
        applied = _apply([])
        if not applied.ok:
            raise GitError(f"git apply failed: {applied.stderr.strip()[:400]}")
        return applied

    def patch_check(self, patch: str, cwd: str | Path | None = None) -> CommandResult:
        workdir = Path(cwd).resolve() if cwd else self.root
        proc = subprocess.run(["git", "apply", "--check"], cwd=str(workdir),
                              input=patch.encode("utf-8"), capture_output=True, shell=False,
                              timeout=GIT_TIMEOUT)
        return CommandResult(proc.returncode, proc.stdout.decode(errors="replace"),
                             proc.stderr.decode(errors="replace"))

    def tracked_at(self, commit: str, path: str) -> bool:
        return self._run(["cat-file", "-e", f"{commit}:{path}"], check=False).ok

    def restore_tracked_paths(self, commit: str, paths: Iterable[str]) -> list[str]:
        """Restore specific tracked paths from a commit.

        Only an explicit path list is checked out - never ``reset --hard``, never a bare
        ``checkout`` - so unrelated work and untracked files are preserved.
        """
        safe: list[str] = []
        for rel in paths:
            resolved = self.safe_path(rel)
            relative = str(resolved.relative_to(self.root)).replace("\\", "/")
            if self.tracked_at(commit, relative):
                safe.append(relative)
        if not safe:
            return []
        # This is the one reviewed restore path: an explicit commit plus validated relative
        # paths. It is deliberately not routed through the generic _run() guard, which exists
        # to block bare `checkout`/`reset` style calls from arbitrary code.
        proc = subprocess.run(
            ["git", "checkout", commit, "--", *safe], cwd=str(self.root), shell=False,
            capture_output=True, text=True, timeout=GIT_TIMEOUT, encoding="utf-8",
            errors="replace")
        if proc.returncode != 0:
            raise GitError(f"could not restore tracked paths: {proc.stderr.strip()[:300]}")
        return safe

    def worktree_add(self, destination: str | Path, ref: str = "HEAD") -> Path:
        dest = Path(destination).resolve()
        if dest.exists():
            raise GitError(f"worktree destination already exists: {dest}")
        self._run(["worktree", "add", "--detach", str(dest), ref])
        return dest

    def worktree_remove(self, destination: str | Path) -> None:
        dest = Path(destination).resolve()
        proc = subprocess.run(["git", "worktree", "remove", "--force", str(dest)],
                              cwd=str(self.root), shell=False, capture_output=True,
                              text=True, timeout=GIT_TIMEOUT)
        if proc.returncode != 0:
            shutil.rmtree(dest, ignore_errors=True)

    def cleanup_stale_worktrees(self) -> None:
        self._run(["worktree", "prune"], check=False)


def is_within(path: str | Path, parent: str | Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def normalize_command(command: str) -> str:
    """Normalise a command for repeated-failure comparison."""
    return " ".join(command.split()).strip()


def command_fingerprint(command: str, error: str = "") -> str:
    import hashlib

    payload = f"{normalize_command(command)}\n{normalize_signature(error)}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def normalize_signature(text: str) -> str:
    """Reduce an error/log text to a stable signature (paths, addresses, ids removed)."""
    import re

    if not text:
        return ""
    value = text.strip()
    # last non-empty line is usually the actual error
    lines = [l for l in value.splitlines() if l.strip()]
    tail = lines[-1] if lines else value
    tail = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", tail)
    tail = re.sub(r"(?:[A-Za-z]:)?(?:[/\\][\w.\\-]+)+", "/PATH/", tail)
    tail = re.sub(r"\b\d{4,}\b", "N", tail)
    tail = re.sub(r"'[^']{0,80}'", "'X'", tail)
    tail = re.sub(r'"[^"]{0,80}"', '"X"', tail)
    return tail[:240]

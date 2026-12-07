"""Python SDK for MI-Recovery."""

from __future__ import annotations

from typing import Any, Iterable

import httpx


class RecoveryClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8789",
                 api_key: str | None = None, timeout: float = 600.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        kwargs.setdefault("headers", self._headers())
        resp = self._client.request(method, path, **kwargs)
        resp.raise_for_status()
        return resp.json()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "RecoveryClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- sessions ----------------------------------------------------
    def start_session(self, repo_path: str, task: str = "", agent: str = "",
                      **metadata: Any) -> dict[str, Any]:
        return self._request("POST", "/api/sessions", json={
            "repo_path": repo_path, "task": task, "agent": agent, "metadata": metadata})

    def sessions(self, active_only: bool = False) -> list[dict[str, Any]]:
        return self._request("GET", "/api/sessions", params={"active_only": active_only})

    def session(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/sessions/{session_id}")

    def timeline(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/sessions/{session_id}/timeline")

    # -- events ------------------------------------------------------
    def event(self, session_id: str, kind: str, payload: dict[str, Any] | None = None,
              source: str = "agent") -> dict[str, Any]:
        return self._request("POST", f"/api/sessions/{session_id}/events",
                             json={"kind": kind, "payload": payload or {}, "source": source})

    def command(self, session_id: str, command: str, exit_code: int,
                output: str = "", source: str = "agent") -> dict[str, Any]:
        return self.event(session_id, "command_executed", {
            "command": command, "exit_code": exit_code, "output": output}, source)

    def file_modified(self, session_id: str, path: str, patch: str = "",
                      added: int = 0, deleted: int = 0,
                      source: str = "agent") -> dict[str, Any]:
        return self.event(session_id, "file_modified", {
            "path": path, "patch": patch, "added": added, "deleted": deleted}, source)

    def tests(self, session_id: str, *, exit_code: int, output: str = "",
              failed: Iterable[str] = (), passed: Iterable[str] = (),
              command: str = "pytest", source: str = "agent") -> dict[str, Any]:
        payload = {"command": command, "exit_code": exit_code, "output": output,
                   "failed_tests": list(failed), "passed_tests": list(passed)}
        return self.event(session_id, "test_run", payload, source)

    # -- intelligence -------------------------------------------------
    def detect(self, session_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/sessions/{session_id}/detect")

    def detections(self, session_id: str | None = None,
                   open_only: bool = False) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"open_only": open_only}
        if session_id:
            params["session_id"] = session_id
        return self._request("GET", "/api/detections", params=params)

    def diagnostics(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/sessions/{session_id}/diagnostics")

    def loop_status(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/sessions/{session_id}/loop-status")

    # -- recovery ------------------------------------------------------
    def checkpoint(self, session_id: str, label: str = "", note: str = "") -> dict[str, Any]:
        return self._request("POST", f"/api/sessions/{session_id}/checkpoints",
                             json={"label": label, "note": note})

    def checkpoints(self, session_id: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/api/sessions/{session_id}/checkpoints")

    def restore(self, session_id: str, checkpoint_id: str,
                files: list[str] | None = None, confirm: bool = False) -> dict[str, Any]:
        return self._request("POST", f"/api/sessions/{session_id}/restore",
                             json={"checkpoint_id": checkpoint_id, "files": files or [],
                                   "confirm": confirm})

    def preview_patch(self, session_id: str, checkpoint_id: str | None = None,
                      patch: str = "") -> dict[str, Any]:
        return self._request("POST", f"/api/sessions/{session_id}/patches/preview",
                             json={"checkpoint_id": checkpoint_id, "patch": patch})

    def apply_patch(self, session_id: str, patch: str = "", checkpoint_id: str | None = None,
                    confirm: bool = False) -> dict[str, Any]:
        return self._request("POST", f"/api/sessions/{session_id}/patches/apply",
                             json={"patch": patch, "checkpoint_id": checkpoint_id,
                                   "confirm": confirm})

    def verify(self, session_id: str, patch: str = "", checkpoint_id: str | None = None,
               command: str | None = None) -> dict[str, Any]:
        return self._request("POST", f"/api/sessions/{session_id}/verify",
                             json={"patch": patch, "checkpoint_id": checkpoint_id,
                                   "command": command})

    def stats(self) -> dict[str, Any]:
        return self._request("GET", "/api/stats")

"""Loopback-local API primitives for managed Paimon workers.

This module intentionally does not start a server. It provides a small
framework-free request router that a future loopback HTTP server can call.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import urlparse

from celestia.worker import ApprovalResume, WorkerRequest, WorkerResult
from core.worker_adapter import PaimonWorkerAdapter


@dataclass(frozen=True)
class ApiResponse:
    status: int
    body: dict

    def to_json(self) -> str:
        return json.dumps(self.body, ensure_ascii=False)


class LocalPaimonApi:
    """Token-auth API router for a supplied managed worker."""

    def __init__(self, worker: PaimonWorkerAdapter, token: str):
        token = str(token or "").strip()
        if not token:
            raise ValueError("local API token cannot be empty")
        self.worker = worker
        self.token = token

    def handle(self, method: str, path: str, headers: dict | None = None, body: str | bytes = "") -> ApiResponse:
        if not self._authorized(headers or {}):
            return ApiResponse(401, {"error": "unauthorized"})

        method = str(method or "").upper()
        parts = [part for part in urlparse(str(path or "")).path.split("/") if part]

        try:
            if method == "POST" and parts == ["tasks"]:
                return self._submit_task(self._json_body(body))
            if method == "GET" and len(parts) == 2 and parts[0] == "tasks":
                return ApiResponse(200, {"task": self._result_dict(self.worker.status(parts[1]))})
            if method == "GET" and len(parts) == 3 and parts[0] == "tasks" and parts[2] == "events":
                events = self.worker.events(parts[1])
                return ApiResponse(
                    200,
                    {
                        "events": [
                            {"task_id": event.task_id, "type": event.type, "payload": event.payload}
                            for event in events
                        ]
                    },
                )
            if method == "POST" and len(parts) == 2 and parts[0] == "approvals":
                return self._resume_approval(parts[1], self._json_body(body))
        except ValueError as exc:
            return ApiResponse(400, {"error": str(exc)})

        return ApiResponse(404, {"error": "not found"})

    def _authorized(self, headers: dict) -> bool:
        for key, value in headers.items():
            if str(key).lower() == "authorization":
                return str(value).strip() == f"Bearer {self.token}"
        return False

    @staticmethod
    def _json_body(body: str | bytes) -> dict:
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        if not str(body or "").strip():
            return {}
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        return data

    def _submit_task(self, data: dict) -> ApiResponse:
        prompt = str(data.get("prompt", "")).strip()
        if not prompt:
            raise ValueError("prompt is required")
        task_id = str(data.get("task_id", "")).strip()
        if not task_id:
            raise ValueError("task_id is required")
        allowed_tools = data.get("allowed_tools")
        if allowed_tools is not None:
            if not isinstance(allowed_tools, list) or not all(isinstance(tool, str) for tool in allowed_tools):
                raise ValueError("allowed_tools must be a list of strings")
            allowed_tools = tuple(allowed_tools)

        result = self.worker.submit(
            WorkerRequest(
                task_id=task_id,
                prompt=prompt,
                realm=str(data.get("realm", "personal")),
                idempotency_key=data.get("idempotency_key"),
                allowed_tools=allowed_tools,
                metadata=dict(data.get("metadata") or {}),
            )
        )
        return ApiResponse(200, {"task": self._result_dict(result)})

    def _resume_approval(self, approval_id: str, data: dict) -> ApiResponse:
        task_id = str(data.get("task_id", "")).strip()
        if not task_id:
            raise ValueError("task_id is required")
        approved = data.get("approved")
        if not isinstance(approved, bool):
            raise ValueError("approved must be a boolean")
        result = self.worker.resume_approval(ApprovalResume(task_id=task_id, approval_id=approval_id, approved=approved))
        return ApiResponse(200, {"task": self._result_dict(result)})

    @staticmethod
    def _result_dict(result: WorkerResult) -> dict:
        return {
            "task_id": result.task_id,
            "state": result.state,
            "message": result.message,
            "artifacts": list(result.artifacts),
        }

"""Loopback-local API primitives for managed Paimon workers.

This module intentionally does not start a server. It provides a small
framework-free request router that a future loopback HTTP server can call.
"""
from __future__ import annotations

import json
import hmac
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from celestia.approvals import _is_expired
from celestia.realm import validate_realm_config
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

    def __init__(self, worker: PaimonWorkerAdapter, token: str, realm_config=None):
        token = str(token or "").strip()
        if not token:
            raise ValueError("local API token cannot be empty")
        self.worker = worker
        self.token = token
        self.realm_config = validate_realm_config(realm_config) if realm_config is not None else None

    def handle(self, method: str, path: str, headers: dict | None = None, body: str | bytes = "") -> ApiResponse:
        if not self._authorized(headers or {}):
            return ApiResponse(401, {"error": "unauthorized"})

        method = str(method or "").upper()
        parsed = urlparse(str(path or ""))
        parts = [part for part in parsed.path.split("/") if part]
        query = parse_qs(parsed.query)

        try:
            if method == "GET" and parts == ["realm"]:
                realm = self.realm_config or getattr(getattr(self.worker, "config", None), "realm", None)
                realm_name = getattr(realm, "name", None) or getattr(self.worker, "default_realm", "personal")
                realm_name = str(realm_name)
                label = getattr(realm, "label", None) or realm_name
                defaults = {"office": "#b3261e", "personal": "#1f5fbf"}
                color = getattr(realm, "color", None) or defaults.get(realm_name.lower(), "#5b5f66")
                links = getattr(realm, "links", ()) or ()
                return ApiResponse(200, {
                    "realm": realm_name,
                    "label": str(label),
                    "color": str(color),
                    "links": [{"name": str(link.name), "url": str(link.url)} for link in links],
                    "notice": str(getattr(realm, "notice", "") or ""),
                })
            if method == "GET" and parts == ["state"]:
                session_id = self._query_session_id(query)
                sessions = self._sessions_list()
                active_session = session_id or (sessions[0]["id"] if sessions else None)
                return ApiResponse(200, {
                    "active_session": active_session,
                    "sessions": sessions,
                    "tasks": self._tasks_list(),
                    "approvals": self._pending_approvals_list(),
                    "proposals": self._fact_proposals_list("pending"),
                    "facts": self._facts_list(),
                    "messages": self._conversation_list(active_session),
                })
            if method == "GET" and parts == ["sessions"]:
                return ApiResponse(200, {"sessions": self._sessions_list()})
            if method == "POST" and parts == ["sessions"]:
                data = self._json_body(body)
                memory = self._memory()
                if memory is None:
                    return ApiResponse(503, {"error": "memory store is unavailable"})
                session = memory.create_session(
                    title=str(data.get("title") or "New chat"),
                    session_id=data.get("session_id"),
                )
                return ApiResponse(200, {"session": session})
            if method == "GET" and len(parts) == 2 and parts[0] == "sessions":
                memory = self._memory()
                if memory is None:
                    return ApiResponse(503, {"error": "memory store is unavailable"})
                session = memory.get_session(parts[1])
                if session is None:
                    return ApiResponse(404, {"error": f"Unknown session: {parts[1]}"})
                return ApiResponse(200, {"session": session})
            if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "rename":
                data = self._json_body(body)
                memory = self._memory()
                if memory is None:
                    return ApiResponse(503, {"error": "memory store is unavailable"})
                session = memory.rename_session(parts[1], str(data.get("title") or ""))
                if session is None:
                    return ApiResponse(404, {"error": f"Unknown session: {parts[1]}"})
                return ApiResponse(200, {"session": session})
            if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "delete":
                memory = self._memory()
                if memory is None:
                    return ApiResponse(503, {"error": "memory store is unavailable"})
                deleted = memory.delete_session(parts[1])
                if not deleted:
                    return ApiResponse(404, {"error": f"Unknown session: {parts[1]}"})
                return ApiResponse(200, {"ok": True, "deleted": parts[1]})
            if method == "GET" and parts == ["conversation"]:
                session_id = self._query_session_id(query)
                return ApiResponse(200, {"messages": self._conversation_list(session_id)})
            if method == "POST" and parts == ["conversation", "reset"]:
                data = self._json_body(body)
                session_id = str(data.get("session_id") or "").strip() or None
                memory = self._memory()
                if memory is not None:
                    memory.reset(session_id=session_id)
                return ApiResponse(200, {"messages": []})
            if method == "GET" and parts == ["facts"]:
                return ApiResponse(200, {"facts": self._facts_list()})
            if method == "GET" and parts == ["tasks"]:
                return ApiResponse(200, {"tasks": self._tasks_list()})
            if method == "GET" and parts == ["approvals"]:
                return ApiResponse(200, {"approvals": self._pending_approvals_list()})
            if method == "GET" and parts == ["facts", "proposals"]:
                return self._list_fact_proposals(query)
            if method == "POST" and len(parts) == 3 and parts[0] == "facts" and parts[1] == "proposals":
                return self._decide_fact_proposal(parts[2], self._json_body(body))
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
            if method == "POST" and len(parts) == 3 and parts[0] == "tasks" and parts[2] == "cancel":
                return ApiResponse(200, {"task": self._result_dict(self.worker.cancel(parts[1]))})
            if method == "POST" and len(parts) == 2 and parts[0] == "approvals":
                return self._resume_approval(parts[1], self._json_body(body))
        except ValueError as exc:
            return ApiResponse(400, {"error": str(exc)})

        return ApiResponse(404, {"error": "not found"})

    def _memory(self):
        memory = getattr(self.worker, "memory", None)
        if memory is None:
            memory = getattr(getattr(self.worker, "orchestrator", None), "memory", None)
        return memory

    @staticmethod
    def _query_session_id(query: dict[str, list[str]]) -> str | None:
        values = query.get("session_id")
        if not values:
            return None
        sid = str(values[0] or "").strip()
        return sid or None

    def _sessions_list(self) -> list[dict]:
        memory = self._memory()
        return memory.list_sessions() if memory is not None else []

    def _conversation_list(self, session_id: str | None = None) -> list[dict]:
        memory = self._memory()
        if memory is None:
            return []
        if session_id is None:
            messages = memory.messages()
            return [
                {"role": str(item.get("role", "")), "content": str(item.get("content", ""))}
                for item in messages
            ]
        session = memory.get_session(session_id)
        if session is None:
            return []
        return session["messages"]

    def _facts_list(self) -> list[str]:
        memory = self._memory()
        facts = memory.facts() if memory is not None else []
        return [str(fact) for fact in facts]

    def _task_session_ids(self) -> dict[str, str | None]:
        ledger = getattr(self.worker, "ledger", None)
        if ledger is None:
            ledger = getattr(getattr(self.worker, "orchestrator", None), "ledger", None)
        if ledger is None:
            return {}
        mapping: dict[str, str | None] = {}
        if hasattr(ledger, "list_events_by_type"):
            for event in ledger.list_events_by_type("worker.input"):
                tid = str(event.task_id or "").strip()
                if not tid or tid in mapping:
                    continue
                payload = event.payload or {}
                sid = str(payload.get("session_id") or "").strip() or None
                mapping[tid] = sid
            return mapping
        data = ledger._load()
        for event in data.get("events", []):
            if event.get("type") != "worker.input":
                continue
            tid = str(event.get("task_id") or "").strip()
            if not tid or tid in mapping:
                continue
            payload = event.get("payload") or {}
            sid = str(payload.get("session_id") or "").strip() or None
            mapping[tid] = sid
        return mapping

    def _tasks_list(self) -> list[dict]:
        ledger = getattr(self.worker, "ledger", None)
        if ledger is None:
            ledger = getattr(getattr(self.worker, "orchestrator", None), "ledger", None)
        tasks = ledger.list_tasks() if ledger is not None else []
        session_ids = self._task_session_ids()
        return [
            {
                "task_id": task.id,
                "title": task.title,
                "realm": task.realm,
                "state": task.state,
                "session_id": session_ids.get(task.id),
                "created_at": task.created_at,
                "updated_at": task.updated_at,
            }
            for task in tasks
        ]

    def _pending_approvals_list(self) -> list[dict]:
        store = getattr(self.worker, "approvals", None)
        if store is None:
            store = getattr(getattr(self.worker, "orchestrator", None), "approval_store", None)
        pending = store.list(status="pending") if store is not None else []
        session_ids = self._task_session_ids()
        return [
            {
                "approval_id": item.id,
                "task_id": item.task_id,
                "session_id": session_ids.get(item.task_id) if item.task_id else None,
                "tool": item.tool,
                "args": item.args,
                "summary": item.summary,
                "risk": item.risk,
                "created_at": item.created_at,
                "expires_at": item.expires_at,
                "expired": _is_expired(item),
            }
            for item in pending
        ]

    def _fact_proposals_list(self, status_filter: str | None) -> list[dict]:
        memory = self._memory()
        proposals = memory.fact_proposals(status=status_filter) if memory is not None else []
        return [
            {
                "id": str(item.get("id", "")),
                "action": str(item.get("action", "")),
                "text": str(item.get("text", "")),
                "status": str(item.get("status", "")),
                "source": str(item.get("source", "")),
                "proposed_at": item.get("proposed_at"),
                "decided_at": item.get("decided_at"),
            }
            for item in proposals
        ]

    def _authorized(self, headers: dict) -> bool:
        for key, value in headers.items():
            if str(key).lower() == "authorization":
                presented = str(value).strip().encode("utf-8")
                expected = f"Bearer {self.token}".encode("utf-8")
                return hmac.compare_digest(presented, expected)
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
        metadata = dict(data.get("metadata") or {})
        session_id = data.get("session_id") or metadata.get("session_id")
        if session_id is not None:
            sid = str(session_id).strip()
            memory = self._memory()
            if sid and memory is not None:
                memory.create_session(session_id=sid)
            if sid:
                metadata["session_id"] = sid

        result = self.worker.submit(
            WorkerRequest(
                task_id=task_id,
                prompt=prompt,
                realm=str(data.get("realm", "personal")),
                idempotency_key=data.get("idempotency_key"),
                allowed_tools=allowed_tools,
                metadata=metadata,
            )
        )
        return ApiResponse(200, {"task": self._result_dict(result)})

    def _list_fact_proposals(self, query: dict[str, list[str]]) -> ApiResponse:
        status_values = query.get("status")
        status_filter: str | None = "pending"
        if status_values:
            raw_status = str(status_values[0] or "").strip().lower()
            if raw_status == "all":
                status_filter = None
            elif raw_status in {"pending", "approved", "rejected"}:
                status_filter = raw_status
            else:
                raise ValueError("status must be one of: pending, approved, rejected, all")
        return ApiResponse(200, {"proposals": self._fact_proposals_list(status_filter)})

    def _decide_fact_proposal(self, proposal_id: str, data: dict) -> ApiResponse:
        approved = data.get("approved")
        if not isinstance(approved, bool):
            raise ValueError("approved must be a boolean")
        memory = self._memory()
        if memory is None:
            return ApiResponse(503, {"error": "memory store is unavailable"})
        existing = next(
            (item for item in memory.fact_proposals() if item.get("id") == proposal_id),
            None,
        )
        if existing is None:
            return ApiResponse(404, {"error": f"No pending fact proposal found for id: {proposal_id}"})
        if existing.get("status") != "pending":
            return ApiResponse(
                409,
                {"error": f"Proposal {proposal_id} is already {existing.get('status', 'closed')}."},
            )
        ok, message = memory.decide_fact_proposal(proposal_id, approve=approved)
        if not ok:
            return ApiResponse(400, {"error": message})
        updated = next(
            (item for item in memory.fact_proposals() if item.get("id") == proposal_id),
            None,
        )
        return ApiResponse(200, {"ok": True, "message": message, "proposal": updated})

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

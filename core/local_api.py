"""Loopback-local API primitives for managed Paimon workers.

This module intentionally does not start a server. It provides a small
framework-free request router that a future loopback HTTP server can call.
"""
from __future__ import annotations

import json
import hmac
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from celestia.approvals import _is_expired
from celestia.realm import validate_realm_config
from celestia.reminders import (
    PENDING as REMINDER_PENDING,
    TRIGGERED as REMINDER_TRIGGERED,
    VALID_STATUSES as REMINDER_STATUSES,
    ReminderStore,
    parse_due_at,
)
from celestia.tokens import FilePairingCodeStore, FileTokenStore
from celestia.worker import ApprovalResume, WorkerRequest, WorkerResult
from core import skills as core_skills
from core.skill_proposals import SkillProposalStore, VALID_PROPOSAL_STATUSES
from core.worker_adapter import PaimonWorkerAdapter


@dataclass(frozen=True)
class AuthPrincipal:
    kind: str
    token_id: str | None = None
    label: str = ""


@dataclass(frozen=True)
class ApiResponse:
    status: int
    body: dict
    auth_kind: str | None = field(default=None, repr=False, compare=False)
    token_id: str | None = field(default=None, repr=False, compare=False)

    def to_json(self) -> str:
        return json.dumps(self.body, ensure_ascii=False)


class LocalPaimonApi:
    """Token-auth API router for a supplied managed worker."""

    def __init__(
        self,
        worker: PaimonWorkerAdapter,
        token: str | None = None,
        realm_config=None,
        *,
        token_store: FileTokenStore | None = None,
        pairing_store: FilePairingCodeStore | None = None,
    ):
        clean_token = str(token or "").strip()
        if token_store is None and not clean_token:
            raise ValueError("local API token cannot be empty")
        self.worker = worker
        self.token = clean_token
        self.realm_config = validate_realm_config(realm_config) if realm_config is not None else None
        self.token_store = token_store if token_store is not None else self._default_token_store(worker, self.realm_config)
        self.pairing_store = (
            pairing_store if pairing_store is not None else self._default_pairing_store(worker, self.realm_config, self.token_store)
        )

    @staticmethod
    def _default_token_store(worker: PaimonWorkerAdapter, realm_config) -> FileTokenStore | None:
        ledger = getattr(worker, "ledger", None)
        if ledger is None:
            ledger = getattr(getattr(worker, "orchestrator", None), "ledger", None)
        if ledger is not None and getattr(ledger, "path", None) is not None:
            return FileTokenStore(Path(ledger.path).parent / "tokens.json")
        if realm_config is not None and getattr(realm_config, "data_dir", None) is not None:
            return FileTokenStore(Path(realm_config.data_dir) / "tokens.json")
        return None

    @staticmethod
    def _default_pairing_store(
        worker: PaimonWorkerAdapter,
        realm_config,
        token_store: FileTokenStore | None,
    ) -> FilePairingCodeStore | None:
        if token_store is not None:
            return FilePairingCodeStore(token_store.path.with_name("pairing_codes.json"))
        ledger = getattr(worker, "ledger", None)
        if ledger is None:
            ledger = getattr(getattr(worker, "orchestrator", None), "ledger", None)
        if ledger is not None and getattr(ledger, "path", None) is not None:
            return FilePairingCodeStore(Path(ledger.path).parent / "pairing_codes.json")
        if realm_config is not None and getattr(realm_config, "data_dir", None) is not None:
            return FilePairingCodeStore(Path(realm_config.data_dir) / "pairing_codes.json")
        return None

    def handle(self, method: str, path: str, headers: dict | None = None, body: str | bytes = "") -> ApiResponse:
        norm_method = str(method or "").upper()
        parsed = urlparse(str(path or ""))
        parts = [part for part in parsed.path.split("/") if part]

        if norm_method == "GET" and parts == ["info"]:
            return self._public_info()
        if norm_method == "POST" and parts == ["pair"]:
            try:
                return self._pair_request(headers or {}, body)
            except ValueError as exc:
                return ApiResponse(400, {"error": str(exc)})

        principal = self._authenticate(headers or {})
        if principal is None:
            return ApiResponse(401, {"error": "unauthorized"})

        response = self._route(norm_method, parsed, parts, body, principal)
        return ApiResponse(
            status=response.status,
            body=response.body,
            auth_kind=principal.kind,
            token_id=principal.token_id,
        )

    def _route(self, method: str, parsed, parts: list[str], body: str | bytes, principal: AuthPrincipal) -> ApiResponse:
        query = parse_qs(parsed.query)

        try:
            if method == "GET" and parts == ["realm"]:
                meta = self._realm_metadata()
                return ApiResponse(200, {
                    "realm": meta["realm"],
                    "label": meta["label"],
                    "color": meta["color"],
                    "links": meta["links"],
                    "notice": meta["notice"],
                })
            if method == "GET" and parts in (["tokens"], ["devices"]):
                return self._list_tokens(query, principal)
            if method == "POST" and parts == ["tokens"]:
                return self._issue_token(self._json_body(body))
            if method == "POST" and parts == ["pair-codes"]:
                return self._create_pair_code(self._json_body(body))
            if method == "POST" and len(parts) == 3 and parts[0] == "tokens" and parts[2] == "revoke":
                return self._revoke_token(parts[1])
            if method == "DELETE" and len(parts) == 2 and parts[0] in ("devices", "tokens"):
                return self._revoke_token(parts[1])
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
                    "skill_proposals": self._skill_proposals_list("pending"),
                    "skills": self._skills_list(),
                    "reminders": self._reminders_list((REMINDER_PENDING, REMINDER_TRIGGERED)),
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
            if method == "GET" and parts == ["skills"]:
                return ApiResponse(200, {"skills": self._skills_list()})
            if method == "GET" and parts == ["skills", "proposals"]:
                return self._list_skill_proposals(query)
            if method == "POST" and len(parts) == 3 and parts[0] == "skills" and parts[1] == "proposals":
                return self._decide_skill_proposal(parts[2], self._json_body(body))
            if method == "GET" and parts == ["reminders"]:
                return self._list_reminders(query)
            if method == "POST" and parts == ["reminders"]:
                return self._create_reminder(self._json_body(body))
            if method == "POST" and parts == ["reminders", "run-due"]:
                return self._run_due_reminders()
            if method == "POST" and len(parts) == 3 and parts[0] == "reminders" and parts[2] == "complete":
                return self._transition_reminder(parts[1], "complete")
            if method == "POST" and len(parts) == 3 and parts[0] == "reminders" and parts[2] == "dismiss":
                return self._transition_reminder(parts[1], "dismiss")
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

    def _realm_obj(self):
        return self.realm_config or getattr(getattr(self.worker, "config", None), "realm", None)

    def _realm_name(self) -> str:
        realm = self._realm_obj()
        return str(getattr(realm, "name", None) or getattr(self.worker, "default_realm", "personal") or "personal")

    def _skills_dir(self) -> Path:
        realm = self._realm_obj()
        raw = getattr(realm, "skills_dir", None) or getattr(self.worker, "skills_dir", None)
        if raw:
            return Path(raw)
        return core_skills.DEFAULT_SKILLS_DIR

    def _skill_proposal_store(self) -> SkillProposalStore | None:
        memory = self._memory()
        if memory is None:
            return None
        return SkillProposalStore(memory.dir / "skill_proposals.json", skills_dir=self._skills_dir())

    def _reminder_store(self) -> ReminderStore | None:
        memory = self._memory()
        if memory is None:
            return None
        return ReminderStore(memory.dir / "reminders.json")

    def _is_inprocess_worker(self) -> bool:
        return getattr(self.worker, "orchestrator", None) is not None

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

    def _skill_proposals_list(self, status_filter: str | None) -> list[dict]:
        store = self._skill_proposal_store()
        if store is None:
            return []
        return store.list(status=status_filter)

    def _skills_list(self) -> list[dict]:
        store = self._skill_proposal_store()
        skills_dir = self._skills_dir()
        active: list[core_skills.Skill] = []
        if self._is_inprocess_worker():
            active = core_skills.skills()
        elif skills_dir.is_dir():
            # Read-only metadata inspection for subprocess realms without importing untrusted code in host.
            managed_files = {
                str(r.get("installed_file"))
                for r in (store.list(status="installed") if store is not None else [])
                if r.get("installed_file")
            }
            for path in sorted(skills_dir.glob("*.py")):
                if path.stem == "__init__" or path.stem.startswith("_") or path.name in managed_files:
                    continue
                active.append(core_skills.Skill(name=path.stem, module=path.stem))
        if store is None:
            return [
                {
                    "name": s.name,
                    "description": s.description,
                    "instructions": s.instructions,
                    "tools": list(s.tools),
                    "managed_proposal_id": None,
                    "installed_file": None,
                }
                for s in active
            ]
        return store.list_installed_skills_metadata(active_skills=active)

    def _reminders_list(self, status_filter: str | tuple[str, ...] | None) -> list[dict]:
        store = self._reminder_store()
        if store is None:
            return []
        now = datetime.now(timezone.utc)
        rows: list[dict] = []
        for item in store.list(status=status_filter):
            is_due = False
            if item.status == REMINDER_PENDING:
                try:
                    is_due = parse_due_at(item.due_at, now=now) <= now
                except ValueError:
                    is_due = False
            row = asdict(item)
            row["due"] = is_due
            rows.append(row)
        return rows

    def _authenticate(self, headers: dict) -> AuthPrincipal | None:
        raw_header = None
        for key, value in headers.items():
            if str(key).lower() == "authorization":
                raw_header = str(value).strip()
                break
        if not raw_header or not raw_header.startswith("Bearer "):
            return None
        presented_bytes = raw_header.encode("utf-8")
        bootstrap_match = False
        if self.token:
            expected_bytes = f"Bearer {self.token}".encode("utf-8")
            bootstrap_match = hmac.compare_digest(presented_bytes, expected_bytes)
        if bootstrap_match:
            return AuthPrincipal(kind="bootstrap", token_id=None, label="bootstrap-admin")
        if self.token_store is not None:
            secret = raw_header[7:]
            record = self.token_store.verify(secret)
            if record is not None:
                return AuthPrincipal(kind="device", token_id=record.id, label=record.label)
        return None

    def _authorized(self, headers: dict) -> bool:
        return self._authenticate(headers) is not None

    def _realm_metadata(self) -> dict:
        realm = self.realm_config or getattr(getattr(self.worker, "config", None), "realm", None)
        realm_name = getattr(realm, "name", None) or getattr(self.worker, "default_realm", "personal")
        realm_name = str(realm_name)
        realm_id = str(getattr(realm, "realm_id", None) or realm_name)
        label = getattr(realm, "label", None) or realm_name
        defaults = {"office": "#b3261e", "personal": "#1f5fbf"}
        color = getattr(realm, "color", None) or defaults.get(realm_name.lower(), "#5b5f66")
        links = getattr(realm, "links", ()) or ()
        return {
            "realm_id": realm_id,
            "realm": realm_name,
            "label": str(label),
            "color": str(color),
            "links": [{"name": str(link.name), "url": str(link.url)} for link in links],
            "notice": str(getattr(realm, "notice", "") or ""),
        }

    def _public_info(self) -> ApiResponse:
        meta = self._realm_metadata()
        return ApiResponse(200, {
            "realm_id": meta["realm_id"],
            "realm": meta["realm"],
            "label": meta["label"],
            "color": meta["color"],
            "notice": meta["notice"],
            "pairing_modes": ["bootstrap", "code"],
            "version": 1,
        })

    def _pair_request(self, headers: dict, body: str | bytes) -> ApiResponse:
        if self.token_store is None:
            return ApiResponse(503, {"error": "token store is unavailable"})
        data = self._json_body(body)
        label = str(data.get("label") or data.get("device_name") or "Paired browser").strip()
        expiry_days = data.get("expiry_days")
        expiry_seconds = data.get("expiry_seconds")
        expires_at = data.get("expires_at")
        if expiry_seconds is not None and isinstance(expiry_seconds, bool):
            raise ValueError("expiry_seconds must be a number")
        if expiry_days is not None and isinstance(expiry_days, bool):
            raise ValueError("expiry_days must be a number")
        if expires_at is not None and not isinstance(expires_at, str):
            raise ValueError("expires_at must be an ISO-8601 timestamp string")

        principal = self._authenticate(headers)
        authorized_pair = False
        auth_kind = None
        if principal is not None:
            authorized_pair = True
            auth_kind = principal.kind
        else:
            raw_secret = str(
                data.get("bootstrap_token") or data.get("password") or data.get("token") or ""
            ).strip()
            raw_code = str(data.get("code") or data.get("pairing_code") or "").strip()
            if raw_secret and self.token and hmac.compare_digest(raw_secret.encode("utf-8"), self.token.encode("utf-8")):
                authorized_pair = True
                auth_kind = "bootstrap"
            elif raw_code and self.pairing_store is not None:
                consumed = self.pairing_store.consume(raw_code)
                if consumed is not None:
                    authorized_pair = True
                    auth_kind = "pair_code"
                    if not str(data.get("label") or data.get("device_name") or "").strip():
                        label = consumed.label
                    if expiry_days is None and expiry_seconds is None and expires_at is None:
                        expiry_days = consumed.expiry_days

        if not authorized_pair:
            return ApiResponse(401, {"error": "invalid pairing credential or code"})

        if expiry_days is None and expiry_seconds is None and expires_at is None:
            expiry_days = 90

        issued = self.token_store.issue(
            label,
            expiry_seconds=expiry_seconds,
            expiry_days=expiry_days,
            expires_at=expires_at,
        )
        meta = self._realm_metadata()
        return ApiResponse(
            200,
            {
                "ok": True,
                "token": issued.token,
                "device": issued.record.to_public_dict(),
                "realm_id": meta["realm_id"],
                "realm": meta["realm"],
                "label": meta["label"],
                "color": meta["color"],
                "notice": meta["notice"],
            },
            auth_kind=auth_kind,
            token_id=issued.record.id,
        )

    def _create_pair_code(self, data: dict) -> ApiResponse:
        if self.pairing_store is None:
            return ApiResponse(503, {"error": "pairing store is unavailable"})
        label = str(data.get("label") or "Paired device").strip()
        ttl_seconds = data.get("ttl_seconds", 300)
        expiry_days = data.get("expiry_days", 90)
        if isinstance(ttl_seconds, bool):
            raise ValueError("ttl_seconds must be a number")
        if expiry_days is not None and isinstance(expiry_days, bool):
            raise ValueError("expiry_days must be a number")
        issued = self.pairing_store.create(
            label,
            ttl_seconds=ttl_seconds,
            expiry_days=expiry_days,
        )
        return ApiResponse(200, {
            "code": issued.code,
            "pairing": issued.record.to_public_dict(),
        })

    def _list_tokens(self, query: dict[str, list[str]], principal: AuthPrincipal) -> ApiResponse:
        if self.token_store is None:
            return ApiResponse(503, {"error": "token store is unavailable"})
        status_values = query.get("status")
        status_filter = str(status_values[0]).strip().lower() if status_values else "all"
        records = self.token_store.list(status=status_filter)
        items = [record.to_public_dict() for record in records]
        return ApiResponse(200, {
            "tokens": items,
            "devices": items,
            "auth_kind": principal.kind,
            "current_token_id": principal.token_id,
        })

    def _issue_token(self, data: dict) -> ApiResponse:
        if self.token_store is None:
            return ApiResponse(503, {"error": "token store is unavailable"})
        label = str(data.get("label") or "")
        expiry_seconds = data.get("expiry_seconds")
        expiry_days = data.get("expiry_days")
        expires_at = data.get("expires_at")
        if expiry_seconds is not None and isinstance(expiry_seconds, bool):
            raise ValueError("expiry_seconds must be a number")
        if expiry_days is not None and isinstance(expiry_days, bool):
            raise ValueError("expiry_days must be a number")
        if expires_at is not None and not isinstance(expires_at, str):
            raise ValueError("expires_at must be an ISO-8601 timestamp string")
        issued = self.token_store.issue(
            label,
            expiry_seconds=expiry_seconds,
            expiry_days=expiry_days,
            expires_at=expires_at,
        )
        return ApiResponse(200, {
            "token": issued.token,
            "device": issued.record.to_public_dict(),
        })

    def _revoke_token(self, token_id: str) -> ApiResponse:
        if self.token_store is None:
            return ApiResponse(503, {"error": "token store is unavailable"})
        ok, record, message = self.token_store.revoke(token_id)
        if record is None:
            return ApiResponse(404, {"error": message})
        if not ok:
            return ApiResponse(409, {"error": message, "device": record.to_public_dict()})
        return ApiResponse(200, {"ok": True, "message": message, "device": record.to_public_dict()})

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

    def _list_skill_proposals(self, query: dict[str, list[str]]) -> ApiResponse:
        status_values = query.get("status")
        status_filter: str | None = "pending"
        if status_values:
            raw_status = str(status_values[0] or "").strip().lower()
            if raw_status == "all":
                status_filter = None
            elif raw_status in VALID_PROPOSAL_STATUSES:
                status_filter = raw_status
            else:
                raise ValueError(f"status must be one of: {', '.join(VALID_PROPOSAL_STATUSES)}, all")
        return ApiResponse(200, {"proposals": self._skill_proposals_list(status_filter)})

    def _decide_skill_proposal(self, proposal_id: str, data: dict) -> ApiResponse:
        store = self._skill_proposal_store()
        if store is None:
            return ApiResponse(503, {"error": "skill proposal store is unavailable"})
        existing = store.get(proposal_id)
        if existing is None:
            return ApiResponse(404, {"error": f"No skill proposal found for id: {proposal_id}"})

        reload_inprocess = self._is_inprocess_worker()
        action = str(data.get("action") or "").strip().lower()
        if action == "install":
            if existing.get("status") != "approved":
                return ApiResponse(409, {"error": f"Skill proposal {proposal_id} is {existing.get('status')}, not approved."})
            ok, message, updated = store.install_proposal(proposal_id, reload_skills=reload_inprocess)
            return ApiResponse(200 if ok else 400, {"ok": ok, "message": message, "proposal": updated} if ok else {"error": message})
        if action == "uninstall":
            if existing.get("status") != "installed":
                return ApiResponse(409, {"error": f"Skill proposal {proposal_id} is not installed."})
            ok, message, updated = store.uninstall_proposal(proposal_id, reload_skills=reload_inprocess)
            return ApiResponse(200 if ok else 400, {"ok": ok, "message": message, "proposal": updated} if ok else {"error": message})

        approved = data.get("approved")
        if not isinstance(approved, bool):
            raise ValueError("approved must be a boolean (or action must be 'install' or 'uninstall')")
        if existing.get("status") != "pending":
            return ApiResponse(
                409,
                {"error": f"Skill proposal {proposal_id} is already {existing.get('status', 'closed')}."},
            )
        install = data.get("install", True)
        if not isinstance(install, bool):
            raise ValueError("install must be a boolean")
        ok, message, updated = store.decide(
            proposal_id,
            approve=approved,
            install=install,
            reload_skills=reload_inprocess,
        )
        if not ok:
            return ApiResponse(400, {"error": message})
        return ApiResponse(200, {"ok": True, "message": message, "proposal": updated})

    def _list_reminders(self, query: dict[str, list[str]]) -> ApiResponse:
        status_values = query.get("status")
        status_filter: str | tuple[str, ...] | None = (REMINDER_PENDING, REMINDER_TRIGGERED)
        if status_values:
            raw_status = str(status_values[0] or "").strip().lower()
            if raw_status == "all":
                status_filter = None
            elif raw_status == "active":
                status_filter = (REMINDER_PENDING, REMINDER_TRIGGERED)
            elif raw_status in REMINDER_STATUSES:
                status_filter = raw_status
            else:
                raise ValueError(f"status must be one of: active, {', '.join(REMINDER_STATUSES)}, all")
        items = self._reminders_list(status_filter)
        due_count = sum(1 for item in items if item.get("due"))
        return ApiResponse(200, {"reminders": items, "due_count": due_count})

    def _create_reminder(self, data: dict) -> ApiResponse:
        store = self._reminder_store()
        if store is None:
            return ApiResponse(503, {"error": "reminder store is unavailable"})
        item = store.add(
            title=str(data.get("title") or ""),
            due_at=str(data.get("due_at") or ""),
            message=str(data.get("message") or ""),
            recurrence=str(data.get("recurrence") or "none"),
            realm=self._realm_name(),
            source="user",
        )
        row = asdict(item)
        row["due"] = parse_due_at(item.due_at) <= datetime.now(timezone.utc)
        return ApiResponse(200, {"ok": True, "reminder": row})

    def _transition_reminder(self, reminder_id: str, action: str) -> ApiResponse:
        store = self._reminder_store()
        if store is None:
            return ApiResponse(503, {"error": "reminder store is unavailable"})
        existing = store.get(reminder_id)
        if existing is None:
            return ApiResponse(404, {"error": f"No reminder found for id: {reminder_id}"})
        if action == "complete":
            ok, message, updated = store.complete(reminder_id)
        else:
            ok, message, updated = store.dismiss(reminder_id)
        if not ok:
            return ApiResponse(409, {"error": message})
        return ApiResponse(200, {"ok": True, "message": message, "reminder": asdict(updated) if updated else None})

    def _run_due_reminders(self) -> ApiResponse:
        store = self._reminder_store()
        if store is None:
            return ApiResponse(503, {"error": "reminder store is unavailable"})
        triggered = store.run_due()
        return ApiResponse(200, {
            "ok": True,
            "triggered_count": len(triggered),
            "triggered": [asdict(item) for item in triggered],
        })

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

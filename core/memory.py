"""Persistent memory: recent chat history + durable facts, file-backed under data/.

Phase 7. History is trimmed to HISTORY_MESSAGES; facts persist forever and are
injected into the system prompt. Facts are re-read from disk so tools and the
orchestrator always stay in sync.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import config

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MAX_SESSION_MESSAGES = 200


class Memory:
    def __init__(self, data_dir: Path | None = None, max_messages: int | None = None):
        self.dir = Path(data_dir or config.DATA_DIR)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.max_messages = max_messages or config.HISTORY_MESSAGES
        self._history_file = self.dir / "history.json"
        self._sessions_dir = self.dir / "sessions"
        self._facts_file = self.dir / "facts.json"
        self._fact_proposals_file = self.dir / "fact_proposals.json"
        self._history = self._load(self._history_file)

    @staticmethod
    def _load(path: Path) -> list:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []

    @staticmethod
    def _load_obj(path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None

    @staticmethod
    def _save(path: Path, data: list | dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _validate_session_id(session_id: str) -> str:
        sid = str(session_id or "").strip()
        if not _SESSION_ID_RE.fullmatch(sid):
            raise ValueError("invalid session_id")
        return sid

    def _session_path(self, session_id: str) -> Path:
        sid = self._validate_session_id(session_id)
        return self._sessions_dir / f"{sid}.json"

    @staticmethod
    def _clean_messages(items: list) -> list[dict]:
        cleaned = []
        for item in items:
            if not isinstance(item, dict) or item.get("role") not in {"user", "assistant", "system"}:
                continue
            entry = {"role": str(item["role"]), "content": str(item.get("content", ""))}
            if item.get("task_id"):
                entry["task_id"] = str(item["task_id"])
            if item.get("created_at"):
                entry["created_at"] = str(item["created_at"])
            cleaned.append(entry)
        return cleaned

    @staticmethod
    def _auto_title(text: str) -> str:
        first_line = str(text or "").strip().splitlines()[0] if str(text or "").strip() else ""
        if not first_line:
            return "New chat"
        return (first_line[:48] + "…") if len(first_line) > 48 else first_line

    def _migrate_legacy_history_if_needed(self) -> None:
        if self._sessions_dir.exists() and any(self._sessions_dir.glob("*.json")):
            return
        legacy = self._clean_messages(self._load(self._history_file))
        if not legacy:
            return
        first_user = next((m["content"] for m in legacy if m["role"] == "user"), "")
        now = self._now()
        session = {
            "id": "default",
            "title": self._auto_title(first_user) if first_user else "Previous chat",
            "created_at": now,
            "updated_at": now,
            "messages": legacy[-_MAX_SESSION_MESSAGES:],
        }
        self._save(self._session_path("default"), session)

    # ---------- chat history & sessions ----------
    def list_sessions(self) -> list[dict]:
        self._migrate_legacy_history_if_needed()
        if not self._sessions_dir.exists():
            return []
        items = []
        for path in self._sessions_dir.glob("*.json"):
            data = self._load_obj(path)
            if not data:
                continue
            sid = str(data.get("id") or path.stem)
            if not _SESSION_ID_RE.fullmatch(sid):
                continue
            msgs = self._clean_messages(data.get("messages") or [])
            items.append({
                "id": sid,
                "title": str(data.get("title") or "New chat"),
                "created_at": str(data.get("created_at") or ""),
                "updated_at": str(data.get("updated_at") or ""),
                "message_count": len(msgs),
            })
        items.sort(key=lambda s: (s.get("updated_at", ""), s.get("id", "")), reverse=True)
        return items

    def create_session(self, title: str = "New chat", session_id: str | None = None) -> dict:
        self._migrate_legacy_history_if_needed()
        sid = self._validate_session_id(session_id) if session_id else uuid4().hex[:12]
        existing = self._load_obj(self._session_path(sid))
        if existing is not None:
            existing["messages"] = self._clean_messages(existing.get("messages") or [])
            return existing
        now = self._now()
        clean_title = str(title or "").strip()[:80] or "New chat"
        session = {
            "id": sid,
            "title": clean_title,
            "created_at": now,
            "updated_at": now,
            "messages": [],
        }
        self._save(self._session_path(sid), session)
        return session

    def get_session(self, session_id: str) -> dict | None:
        self._migrate_legacy_history_if_needed()
        data = self._load_obj(self._session_path(session_id))
        if data is None:
            return None
        return {
            "id": str(data.get("id") or session_id),
            "title": str(data.get("title") or "New chat"),
            "created_at": str(data.get("created_at") or ""),
            "updated_at": str(data.get("updated_at") or ""),
            "messages": self._clean_messages(data.get("messages") or []),
        }

    def rename_session(self, session_id: str, title: str) -> dict | None:
        clean_title = str(title or "").strip()[:80]
        if not clean_title:
            raise ValueError("session title cannot be empty")
        session = self.get_session(session_id)
        if session is None:
            return None
        session["title"] = clean_title
        session["updated_at"] = self._now()
        self._save(self._session_path(session["id"]), session)
        return session

    def delete_session(self, session_id: str) -> bool:
        path = self._session_path(session_id)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def add(self, role: str, content: str, session_id: str | None = None, *, task_id: str | None = None) -> None:
        if session_id is None:
            history = self.messages()
            history.append({"role": role, "content": content})
            self._history = history[-self.max_messages:]
            self._save(self._history_file, self._history)
            return

        session = self.get_session(session_id) or self.create_session(session_id=session_id)
        msgs = session["messages"]
        entry: dict = {"role": str(role), "content": str(content), "created_at": self._now()}
        if task_id:
            entry["task_id"] = str(task_id)
        msgs.append(entry)
        session["messages"] = msgs[-_MAX_SESSION_MESSAGES:]
        if role == "user" and session.get("title") in {"New chat", "Previous chat", ""}:
            session["title"] = self._auto_title(content)
        session["updated_at"] = self._now()
        self._save(self._session_path(session["id"]), session)

    def messages(self, session_id: str | None = None) -> list[dict]:
        if session_id is None:
            loaded = self._load(self._history_file)
            self._history = [
                {"role": item["role"], "content": item["content"]}
                for item in self._clean_messages(loaded)
            ][-self.max_messages:]
            return list(self._history)

        session = self.get_session(session_id)
        if session is None:
            return []
        return [
            {"role": item["role"], "content": item["content"]}
            for item in session["messages"][-self.max_messages:]
        ]

    def reset(self, session_id: str | None = None) -> None:
        """Clear chat history. Durable facts are kept."""
        if session_id is None:
            self._history = []
            self._save(self._history_file, self._history)
            return
        session = self.get_session(session_id)
        if session is None:
            return
        session["messages"] = []
        session["updated_at"] = self._now()
        self._save(self._session_path(session["id"]), session)

    clear = reset

    # ---------- durable facts ----------
    def facts(self) -> list[str]:
        return self._load(self._facts_file)

    def add_fact(self, text: str) -> None:
        facts = self.facts()
        if text not in facts:
            facts.append(text)
            self._save(self._facts_file, facts)

    def forget_fact(self, text: str) -> bool:
        facts = self.facts()
        if text in facts:
            facts.remove(text)
            self._save(self._facts_file, facts)
            return True
        return False

    # ---------- reviewed durable fact proposals ----------
    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def fact_proposals(self, status: str | None = None) -> list[dict]:
        proposals = [p for p in self._load(self._fact_proposals_file) if isinstance(p, dict)]
        if status is None:
            return proposals
        return [p for p in proposals if p.get("status") == status]

    def propose_fact(self, text: str, action: str = "remember", source: str = "assistant") -> dict:
        text = str(text).strip()
        action = str(action).strip().lower()
        if action not in {"remember", "forget"}:
            raise ValueError("fact proposal action must be 'remember' or 'forget'")
        if not text:
            raise ValueError("fact proposal text cannot be empty")

        proposals = self.fact_proposals()
        for proposal in proposals:
            if (
                proposal.get("status") == "pending"
                and proposal.get("action") == action
                and proposal.get("text") == text
            ):
                return proposal

        proposal = {
            "id": uuid4().hex[:12],
            "action": action,
            "text": text,
            "status": "pending",
            "source": source,
            "proposed_at": self._now(),
            "decided_at": None,
        }
        proposals.append(proposal)
        self._save(self._fact_proposals_file, proposals)
        return proposal

    def decide_fact_proposal(self, proposal_id: str, approve: bool) -> tuple[bool, str]:
        proposal_id = str(proposal_id).strip()
        proposals = self.fact_proposals()
        for proposal in proposals:
            if proposal.get("id") != proposal_id:
                continue
            if proposal.get("status") != "pending":
                return False, f"Proposal {proposal_id} is already {proposal.get('status', 'closed')}."

            action = proposal.get("action")
            text = str(proposal.get("text", "")).strip()
            if approve:
                if action == "remember":
                    self.add_fact(text)
                elif action == "forget":
                    self.forget_fact(text)
                else:
                    return False, f"Proposal {proposal_id} has unknown action: {action}"
                proposal["status"] = "approved"
            else:
                proposal["status"] = "rejected"
            proposal["decided_at"] = self._now()
            self._save(self._fact_proposals_file, proposals)
            decision = "approved" if approve else "rejected"
            return True, f"Fact proposal {proposal_id} {decision}: {text}"
        return False, f"No pending fact proposal found for id: {proposal_id}"

"""Persistent memory: recent chat history + durable facts, file-backed under data/.

Phase 7. History is trimmed to HISTORY_MESSAGES; facts persist forever and are
injected into the system prompt. Facts are re-read from disk so tools and the
orchestrator always stay in sync.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import config


class Memory:
    def __init__(self, data_dir: Path | None = None, max_messages: int | None = None):
        self.dir = Path(data_dir or config.DATA_DIR)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.max_messages = max_messages or config.HISTORY_MESSAGES
        self._history_file = self.dir / "history.json"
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
    def _save(path: Path, data: list) -> None:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # ---------- chat history ----------
    def add(self, role: str, content: str) -> None:
        history = self.messages()
        history.append({"role": role, "content": content})
        self._history = history[-self.max_messages:]
        self._save(self._history_file, self._history)

    def messages(self) -> list[dict]:
        loaded = self._load(self._history_file)
        self._history = [
            {"role": str(item.get("role", "")), "content": str(item.get("content", ""))}
            for item in loaded
            if isinstance(item, dict) and item.get("role") in {"user", "assistant", "system"}
        ][-self.max_messages:]
        return list(self._history)

    def reset(self) -> None:
        """Clear chat history. Durable facts are kept."""
        self._history = []
        self._save(self._history_file, self._history)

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

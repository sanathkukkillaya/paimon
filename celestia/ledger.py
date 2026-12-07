"""Minimal local Celestia task/event ledger.

The ledger is deliberately independent of Paimon's registries and runtime. It
stores durable task state plus append-only events so later worker adapters can
recover, audit, and resume work.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


OPEN = "open"
WAITING_APPROVAL = "waiting_approval"
NEEDS_ATTENTION = "needs_attention"
COMPLETE = "complete"
CANCELED = "canceled"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Task:
    id: str
    title: str
    realm: str
    state: str
    created_at: str
    updated_at: str
    client_key: str | None = None


@dataclass
class Event:
    id: str
    task_id: str
    type: str
    payload: dict
    created_at: str
    sequence: int


class FileLedger:
    """JSON-backed task/event store for the local foundation stage."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _empty(self) -> dict:
        return {"tasks": [], "events": []}

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return self._empty()
        if not isinstance(data, dict):
            return self._empty()
        tasks = data.get("tasks") if isinstance(data.get("tasks"), list) else []
        events = data.get("events") if isinstance(data.get("events"), list) else []
        return {"tasks": tasks, "events": events}

    def _save(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def create_task(
        self,
        title: str,
        realm: str = "personal",
        client_key: str | None = None,
        task_id: str | None = None,
    ) -> Task:
        title = str(title).strip()
        realm = str(realm).strip() or "personal"
        task_id = str(task_id or "").strip() or None
        if not title:
            raise ValueError("task title cannot be empty")

        data = self._load()
        if task_id:
            for record in data["tasks"]:
                if record.get("id") == task_id:
                    return Task(**record)
        if client_key:
            for record in data["tasks"]:
                if record.get("realm") == realm and record.get("client_key") == client_key:
                    return Task(**record)

        now = _now()
        task = Task(
            id=task_id or uuid4().hex[:12],
            title=title,
            realm=realm,
            state=OPEN,
            created_at=now,
            updated_at=now,
            client_key=client_key,
        )
        data["tasks"].append(asdict(task))
        self._save(data)
        self.append_event(task.id, "task.created", {"title": title, "realm": realm})
        return task

    def get_task(self, task_id: str) -> Task | None:
        task_id = str(task_id).strip()
        for record in self._load()["tasks"]:
            if record.get("id") == task_id:
                return Task(**record)
        return None

    def list_tasks(self, realm: str | None = None) -> list[Task]:
        tasks = [Task(**record) for record in self._load()["tasks"]]
        if realm is None:
            return tasks
        return [task for task in tasks if task.realm == realm]

    def append_event(self, task_id: str, event_type: str, payload: dict | None = None) -> Event:
        task_id = str(task_id).strip()
        event_type = str(event_type).strip()
        if not task_id:
            raise ValueError("task id cannot be empty")
        if not event_type:
            raise ValueError("event type cannot be empty")
        if self.get_task(task_id) is None:
            raise ValueError(f"unknown task id: {task_id}")

        data = self._load()
        sequence = 1 + max(
            [int(e.get("sequence", 0)) for e in data["events"] if e.get("task_id") == task_id] or [0]
        )
        event = Event(
            id=uuid4().hex[:12],
            task_id=task_id,
            type=event_type,
            payload=dict(payload or {}),
            created_at=_now(),
            sequence=sequence,
        )
        data["events"].append(asdict(event))
        self._save(data)
        return event

    def list_events(self, task_id: str) -> list[Event]:
        task_id = str(task_id).strip()
        events = [Event(**record) for record in self._load()["events"] if record.get("task_id") == task_id]
        return sorted(events, key=lambda event: event.sequence)

    def set_task_state(self, task_id: str, state: str, payload: dict | None = None) -> Task:
        task_id = str(task_id).strip()
        state = str(state).strip()
        if not state:
            raise ValueError("task state cannot be empty")

        data = self._load()
        for record in data["tasks"]:
            if record.get("id") != task_id:
                continue
            record["state"] = state
            record["updated_at"] = _now()
            task = Task(**record)
            self._save(data)
            self.append_event(task_id, "task.state_changed", {"state": state, **dict(payload or {})})
            return task
        raise ValueError(f"unknown task id: {task_id}")

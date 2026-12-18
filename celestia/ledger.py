"""Durable local Celestia task/event ledger (SQLite WAL-backed).

The ledger is deliberately independent of Paimon's registries and runtime. It
stores durable task state plus append-only events so later worker adapters can
recover, audit, and resume work safely across concurrent threads and worker
subprocesses.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


OPEN = "open"
WAITING_APPROVAL = "waiting_approval"
NEEDS_ATTENTION = "needs_attention"
COMPLETE = "complete"
CANCELED = "canceled"

_SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_DEFAULT_BUSY_TIMEOUT_MS = 30000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _resolve_db_paths(path: str | Path) -> tuple[Path, Path, Path]:
    configured = Path(path)
    if configured.suffix.lower() in _SQLITE_SUFFIXES:
        db_path = configured
        legacy_json = configured.with_suffix(".json")
    else:
        db_path = configured.with_suffix(".db")
        legacy_json = configured
    return configured, db_path, legacy_json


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
    """SQLite WAL-backed task/event store with one-time JSON migration."""

    def __init__(self, path: str | Path, *, busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS):
        self.path, self.db_path, self.legacy_json_path = _resolve_db_paths(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._busy_timeout_ms = max(1000, int(busy_timeout_ms))
        self._busy_timeout_s = max(1.0, self._busy_timeout_ms / 1000.0)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self._busy_timeout_s,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            yield conn
        finally:
            conn.close()

    def _run_write(self, fn):
        deadline = time.monotonic() + self._busy_timeout_s
        delay = 0.005
        with self._lock:
            while True:
                try:
                    with self._connect() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            result = fn(conn)
                        except BaseException:
                            if conn.in_transaction:
                                conn.execute("ROLLBACK")
                            raise
                        if conn.in_transaction:
                            conn.execute("COMMIT")
                        return result
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and time.monotonic() < deadline:
                        time.sleep(delay)
                        delay = min(delay * 1.5, 0.05)
                        continue
                    raise

    def _init_db(self) -> None:
        deadline = time.monotonic() + self._busy_timeout_s
        delay = 0.005
        with self._lock:
            while True:
                try:
                    with self._connect() as conn:
                        mode_row = conn.execute("PRAGMA journal_mode").fetchone()
                        current_mode = str(mode_row[0]).lower() if mode_row else ""
                        if current_mode != "wal":
                            conn.execute("PRAGMA journal_mode = WAL")
                        conn.execute("PRAGMA synchronous = NORMAL")
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            conn.executescript(
                                """
                                CREATE TABLE IF NOT EXISTS ledger_meta (
                                    key TEXT PRIMARY KEY,
                                    value TEXT NOT NULL
                                );

                                CREATE TABLE IF NOT EXISTS tasks (
                                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                                    id TEXT NOT NULL UNIQUE,
                                    title TEXT NOT NULL,
                                    realm TEXT NOT NULL,
                                    state TEXT NOT NULL,
                                    created_at TEXT NOT NULL,
                                    updated_at TEXT NOT NULL,
                                    client_key TEXT
                                );

                                CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_realm_client_key
                                    ON tasks(realm, client_key)
                                    WHERE client_key IS NOT NULL AND client_key != '';

                                CREATE INDEX IF NOT EXISTS idx_tasks_realm
                                    ON tasks(realm, seq);

                                CREATE TABLE IF NOT EXISTS events (
                                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                                    id TEXT NOT NULL UNIQUE,
                                    task_id TEXT NOT NULL,
                                    type TEXT NOT NULL,
                                    payload_json TEXT NOT NULL,
                                    created_at TEXT NOT NULL,
                                    sequence INTEGER NOT NULL,
                                    UNIQUE(task_id, sequence)
                                );

                                CREATE INDEX IF NOT EXISTS idx_events_task_seq
                                    ON events(task_id, sequence);

                                CREATE INDEX IF NOT EXISTS idx_events_type
                                    ON events(type, seq);
                                """
                            )
                            self._migrate_legacy_json_locked(conn)
                        except BaseException:
                            if conn.in_transaction:
                                conn.execute("ROLLBACK")
                            raise
                        if conn.in_transaction:
                            conn.execute("COMMIT")
                        return
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and time.monotonic() < deadline:
                        time.sleep(delay)
                        delay = min(delay * 1.5, 0.05)
                        continue
                    raise

    def _migrate_legacy_json_locked(self, conn: sqlite3.Connection) -> None:
        migrated = conn.execute(
            "SELECT value FROM ledger_meta WHERE key = 'json_migrated'"
        ).fetchone()
        if migrated and migrated["value"] == "1":
            return

        has_tasks = conn.execute("SELECT 1 FROM tasks LIMIT 1").fetchone() is not None
        has_events = conn.execute("SELECT 1 FROM events LIMIT 1").fetchone() is not None
        if not has_tasks and not has_events and self.legacy_json_path.is_file():
            try:
                raw = json.loads(self.legacy_json_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                raw = None
            if isinstance(raw, dict):
                tasks = raw.get("tasks") if isinstance(raw.get("tasks"), list) else []
                events = raw.get("events") if isinstance(raw.get("events"), list) else []
                self._insert_records_locked(conn, tasks, events, ignore_conflicts=True)

        conn.execute(
            "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('json_migrated', '1')"
        )

    @staticmethod
    def _insert_records_locked(
        conn: sqlite3.Connection,
        tasks: list[dict],
        events: list[dict],
        *,
        ignore_conflicts: bool = False,
    ) -> None:
        verb = "INSERT OR IGNORE" if ignore_conflicts else "INSERT"
        for record in tasks:
            if not isinstance(record, dict):
                continue
            tid = str(record.get("id") or "").strip()
            if not tid:
                continue
            conn.execute(
                f"""
                {verb} INTO tasks (id, title, realm, state, created_at, updated_at, client_key)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    str(record.get("title", "")),
                    str(record.get("realm") or "personal"),
                    str(record.get("state") or OPEN),
                    str(record.get("created_at") or _now()),
                    str(record.get("updated_at") or _now()),
                    record.get("client_key"),
                ),
            )
        for record in events:
            if not isinstance(record, dict):
                continue
            eid = str(record.get("id") or "").strip()
            tid = str(record.get("task_id") or "").strip()
            etype = str(record.get("type") or "").strip()
            if not eid or not tid or not etype:
                continue
            payload = record.get("payload")
            if not isinstance(payload, dict):
                payload = {}
            conn.execute(
                f"""
                {verb} INTO events (id, task_id, type, payload_json, created_at, sequence)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    tid,
                    etype,
                    json.dumps(payload, ensure_ascii=False),
                    str(record.get("created_at") or _now()),
                    int(record.get("sequence", 0)),
                ),
            )

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        return Task(
            id=row["id"],
            title=row["title"],
            realm=row["realm"],
            state=row["state"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            client_key=row["client_key"],
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return Event(
            id=row["id"],
            task_id=row["task_id"],
            type=row["type"],
            payload=payload,
            created_at=row["created_at"],
            sequence=int(row["sequence"]),
        )

    def journal_mode(self) -> str:
        with self._connect() as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else ""

    def close(self) -> None:
        """No-op: connections are opened and closed per operation for Windows safety."""
        return None

    def _empty(self) -> dict:
        return {"tasks": [], "events": []}

    def _load(self) -> dict:
        with self._connect() as conn:
            task_rows = conn.execute(
                "SELECT id, title, realm, state, created_at, updated_at, client_key FROM tasks ORDER BY seq ASC"
            ).fetchall()
            event_rows = conn.execute(
                "SELECT id, task_id, type, payload_json, created_at, sequence FROM events ORDER BY seq ASC"
            ).fetchall()
        return {
            "tasks": [asdict(self._row_to_task(row)) for row in task_rows],
            "events": [asdict(self._row_to_event(row)) for row in event_rows],
        }

    def _save(self, data: dict) -> None:
        if not isinstance(data, dict):
            data = self._empty()
        tasks = data.get("tasks") if isinstance(data.get("tasks"), list) else []
        events = data.get("events") if isinstance(data.get("events"), list) else []

        def _op(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM events")
            conn.execute("DELETE FROM tasks")
            self._insert_records_locked(conn, tasks, events, ignore_conflicts=False)
            conn.execute(
                "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('json_migrated', '1')"
            )

        self._run_write(_op)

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

        def _op(conn: sqlite3.Connection) -> Task:
            if task_id:
                row = conn.execute(
                    "SELECT id, title, realm, state, created_at, updated_at, client_key FROM tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if row is not None:
                    return self._row_to_task(row)
            if client_key:
                row = conn.execute(
                    "SELECT id, title, realm, state, created_at, updated_at, client_key "
                    "FROM tasks WHERE realm = ? AND client_key = ?",
                    (realm, client_key),
                ).fetchone()
                if row is not None:
                    return self._row_to_task(row)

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
            conn.execute(
                """
                INSERT INTO tasks (id, title, realm, state, created_at, updated_at, client_key)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task.id, task.title, task.realm, task.state, task.created_at, task.updated_at, task.client_key),
            )
            conn.execute(
                """
                INSERT INTO events (id, task_id, type, payload_json, created_at, sequence)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid4().hex[:12],
                    task.id,
                    "task.created",
                    json.dumps({"title": title, "realm": realm}, ensure_ascii=False),
                    now,
                    1,
                ),
            )
            return task

        return self._run_write(_op)

    def get_task(self, task_id: str) -> Task | None:
        task_id = str(task_id).strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, title, realm, state, created_at, updated_at, client_key FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        return self._row_to_task(row) if row is not None else None

    def list_tasks(self, realm: str | None = None) -> list[Task]:
        with self._connect() as conn:
            if realm is None:
                rows = conn.execute(
                    "SELECT id, title, realm, state, created_at, updated_at, client_key FROM tasks ORDER BY seq ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, realm, state, created_at, updated_at, client_key "
                    "FROM tasks WHERE realm = ? ORDER BY seq ASC",
                    (realm,),
                ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def append_event(self, task_id: str, event_type: str, payload: dict | None = None) -> Event:
        task_id = str(task_id).strip()
        event_type = str(event_type).strip()
        if not task_id:
            raise ValueError("task id cannot be empty")
        if not event_type:
            raise ValueError("event type cannot be empty")

        def _op(conn: sqlite3.Connection) -> Event:
            exists = conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if exists is None:
                raise ValueError(f"unknown task id: {task_id}")
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_seq FROM events WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            sequence = int(seq_row["next_seq"])
            event = Event(
                id=uuid4().hex[:12],
                task_id=task_id,
                type=event_type,
                payload=dict(payload or {}),
                created_at=_now(),
                sequence=sequence,
            )
            conn.execute(
                """
                INSERT INTO events (id, task_id, type, payload_json, created_at, sequence)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    event.task_id,
                    event.type,
                    json.dumps(event.payload, ensure_ascii=False),
                    event.created_at,
                    event.sequence,
                ),
            )
            return event

        return self._run_write(_op)

    def list_events(self, task_id: str) -> list[Event]:
        task_id = str(task_id).strip()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, task_id, type, payload_json, created_at, sequence "
                "FROM events WHERE task_id = ? ORDER BY sequence ASC",
                (task_id,),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def list_events_by_type(self, event_type: str) -> list[Event]:
        event_type = str(event_type).strip()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, task_id, type, payload_json, created_at, sequence "
                "FROM events WHERE type = ? ORDER BY seq ASC",
                (event_type,),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def set_task_state(self, task_id: str, state: str, payload: dict | None = None) -> Task:
        task_id = str(task_id).strip()
        state = str(state).strip()
        if not state:
            raise ValueError("task state cannot be empty")

        def _op(conn: sqlite3.Connection) -> Task:
            row = conn.execute(
                "SELECT id, title, realm, state, created_at, updated_at, client_key FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown task id: {task_id}")
            now = _now()
            conn.execute(
                "UPDATE tasks SET state = ?, updated_at = ? WHERE id = ?",
                (state, now, task_id),
            )
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_seq FROM events WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            sequence = int(seq_row["next_seq"])
            event_payload = {"state": state, **dict(payload or {})}
            conn.execute(
                """
                INSERT INTO events (id, task_id, type, payload_json, created_at, sequence)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid4().hex[:12],
                    task_id,
                    "task.state_changed",
                    json.dumps(event_payload, ensure_ascii=False),
                    now,
                    sequence,
                ),
            )
            return Task(
                id=row["id"],
                title=row["title"],
                realm=row["realm"],
                state=state,
                created_at=row["created_at"],
                updated_at=now,
                client_key=row["client_key"],
            )

        return self._run_write(_op)


SqliteLedger = FileLedger

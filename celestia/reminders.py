"""Durable realm-local reminder store and safe non-shell runner.

Reminders are purely notification/schedule data stored as JSON in the active
realm's data directory. Running due reminders never executes shell commands or
arbitrary expressions.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

PENDING = "pending"
TRIGGERED = "triggered"
COMPLETED = "completed"
DISMISSED = "dismissed"

VALID_STATUSES = (PENDING, TRIGGERED, COMPLETED, DISMISSED)
RECURRENCES = ("none", "daily", "weekdays", "weekly")

_REL_SHORT_RE = re.compile(r"^\+\s*(\d+)\s*([mhdw])$", re.IGNORECASE)
_REL_WORDS_RE = re.compile(
    r"^in\s+(\d+)\s*(min|mins|minute|minutes|hr|hrs|hour|hours|day|days|week|weeks)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Reminder:
    id: str
    title: str
    message: str
    due_at: str
    recurrence: str
    status: str
    realm: str
    created_at: str
    updated_at: str
    last_triggered_at: str | None = None
    source: str = "user"


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc).replace(microsecond=0)
    if now.tzinfo is None:
        return now.astimezone().astimezone(timezone.utc).replace(microsecond=0)
    return now.astimezone(timezone.utc).replace(microsecond=0)


def _format_utc(dt: datetime) -> str:
    return _utc_now(dt).isoformat(timespec="seconds")


def parse_due_at(raw: str, *, now: datetime | None = None) -> datetime:
    """Parse ISO-8601 timestamp or relative offset (+30m, +2h, +1d, in 15 minutes) into UTC."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("due_at cannot be empty")
    current = _utc_now(now)

    match = _REL_SHORT_RE.fullmatch(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        if amount <= 0:
            raise ValueError("relative offset must be positive")
        delta_map = {
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
            "w": timedelta(weeks=amount),
        }
        return current + delta_map[unit]

    match_words = _REL_WORDS_RE.fullmatch(text)
    if match_words:
        amount = int(match_words.group(1))
        unit = match_words.group(2).lower()
        if amount <= 0:
            raise ValueError("relative offset must be positive")
        if unit.startswith("min"):
            return current + timedelta(minutes=amount)
        if unit.startswith("h"):
            return current + timedelta(hours=amount)
        if unit.startswith("d"):
            return current + timedelta(days=amount)
        return current + timedelta(weeks=amount)

    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(
            "due_at must be an ISO-8601 timestamp (e.g. 2026-12-20T09:00:00Z or 2026-12-20 09:00) "
            "or relative offset (e.g. +30m, +2h, +1d)"
        ) from exc

    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def next_recurrence(due: datetime, recurrence: str, *, after: datetime) -> datetime:
    due_utc = _utc_now(due)
    after_utc = _utc_now(after)
    if recurrence == "daily":
        candidate = due_utc + timedelta(days=1)
        while candidate <= after_utc:
            candidate += timedelta(days=1)
        return candidate
    if recurrence == "weekly":
        candidate = due_utc + timedelta(weeks=1)
        while candidate <= after_utc:
            candidate += timedelta(weeks=1)
        return candidate
    if recurrence == "weekdays":
        candidate = due_utc + timedelta(days=1)
        while candidate <= after_utc or candidate.weekday() >= 5:
            candidate += timedelta(days=1)
        return candidate
    raise ValueError(f"unsupported recurrence: {recurrence}")


class ReminderStore:
    """Durable JSON-backed reminder store scoped to one realm/data dir."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []

    def _save(self, records: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _to_reminder(row: dict) -> Reminder:
        return Reminder(
            id=str(row.get("id", "")),
            title=str(row.get("title", "")),
            message=str(row.get("message", "")),
            due_at=str(row.get("due_at", "")),
            recurrence=str(row.get("recurrence", "none")),
            status=str(row.get("status", PENDING)),
            realm=str(row.get("realm", "personal")),
            created_at=str(row.get("created_at", "")),
            updated_at=str(row.get("updated_at", "")),
            last_triggered_at=row.get("last_triggered_at"),
            source=str(row.get("source", "user")),
        )

    def list(self, status: str | tuple[str, ...] | list[str] | set[str] | None = None) -> list[Reminder]:
        with self._lock:
            records = self._load()
        items = [self._to_reminder(row) for row in records]
        if status is not None:
            allowed = {status} if isinstance(status, str) else set(status)
            items = [item for item in items if item.status in allowed]
        items.sort(key=lambda r: (r.due_at, r.created_at, r.id))
        return items

    def get(self, reminder_id: str) -> Reminder | None:
        rid = str(reminder_id or "").strip()
        with self._lock:
            for row in self._load():
                if row.get("id") == rid:
                    return self._to_reminder(row)
        return None

    def add(
        self,
        title: str,
        due_at: str,
        *,
        message: str = "",
        recurrence: str = "none",
        realm: str = "personal",
        source: str = "user",
        now: datetime | None = None,
    ) -> Reminder:
        clean_title = " ".join(str(title or "").strip().split())
        if not clean_title:
            raise ValueError("reminder title cannot be empty")
        if len(clean_title) > 200:
            raise ValueError("reminder title must be at most 200 characters")
        clean_message = str(message or "").strip()
        if len(clean_message) > 1000:
            raise ValueError("reminder message must be at most 1000 characters")
        clean_rec = str(recurrence or "none").strip().lower()
        if clean_rec not in RECURRENCES:
            raise ValueError(f"recurrence must be one of: {', '.join(RECURRENCES)}")
        clean_realm = str(realm or "personal").strip().lower() or "personal"

        current = _utc_now(now)
        due_dt = parse_due_at(due_at, now=current)
        now_iso = _format_utc(current)
        reminder = Reminder(
            id=uuid4().hex[:12],
            title=clean_title,
            message=clean_message,
            due_at=_format_utc(due_dt),
            recurrence=clean_rec,
            status=PENDING,
            realm=clean_realm,
            created_at=now_iso,
            updated_at=now_iso,
            last_triggered_at=None,
            source=str(source or "user"),
        )
        with self._lock:
            records = self._load()
            records.append(asdict(reminder))
            self._save(records)
        return reminder

    def _transition(self, reminder_id: str, target_status: str, *, now: datetime | None = None) -> tuple[bool, str, Reminder | None]:
        rid = str(reminder_id or "").strip()
        with self._lock:
            records = self._load()
            for idx, row in enumerate(records):
                if row.get("id") != rid:
                    continue
                current_status = row.get("status")
                if current_status not in {PENDING, TRIGGERED}:
                    return False, f"Reminder {rid} is already {current_status}.", self._to_reminder(row)
                now_iso = _format_utc(_utc_now(now))
                row["status"] = target_status
                row["updated_at"] = now_iso
                records[idx] = row
                self._save(records)
                updated = self._to_reminder(row)
                return True, f"Reminder {rid} marked {target_status}: {updated.title}", updated
        return False, f"No reminder found for id: {rid}", None

    def complete(self, reminder_id: str, *, now: datetime | None = None) -> tuple[bool, str, Reminder | None]:
        return self._transition(reminder_id, COMPLETED, now=now)

    def dismiss(self, reminder_id: str, *, now: datetime | None = None) -> tuple[bool, str, Reminder | None]:
        return self._transition(reminder_id, DISMISSED, now=now)

    def due(self, *, now: datetime | None = None) -> list[Reminder]:
        current = _utc_now(now)
        result: list[Reminder] = []
        for item in self.list(status=PENDING):
            try:
                due_dt = parse_due_at(item.due_at, now=current)
            except ValueError:
                continue
            if due_dt <= current:
                result.append(item)
        return result

    def run_due(
        self,
        *,
        now: datetime | None = None,
        notify_fn: Callable[[Reminder], None] | None = None,
    ) -> list[Reminder]:
        """Safely mark/advance due reminders and invoke optional notification callback."""
        current = _utc_now(now)
        now_iso = _format_utc(current)
        triggered: list[Reminder] = []

        with self._lock:
            records = self._load()
            changed = False
            for idx, row in enumerate(records):
                if row.get("status") != PENDING:
                    continue
                try:
                    due_dt = parse_due_at(str(row.get("due_at", "")), now=current)
                except ValueError:
                    continue
                if due_dt > current:
                    continue

                snapshot = self._to_reminder(row)
                triggered.append(snapshot)
                row["last_triggered_at"] = now_iso
                row["updated_at"] = now_iso
                rec = str(row.get("recurrence", "none")).lower()
                if rec in {"daily", "weekdays", "weekly"}:
                    row["due_at"] = _format_utc(next_recurrence(due_dt, rec, after=current))
                else:
                    row["status"] = TRIGGERED
                records[idx] = row
                changed = True
            if changed:
                self._save(records)

        if notify_fn is not None:
            for item in triggered:
                try:
                    notify_fn(item)
                except Exception:  # noqa: BLE001 - notification failure never reverts durable state
                    pass
        return triggered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe Paimon realm reminder runner")
    parser.add_argument("--data-dir", required=True, help="Realm data directory containing reminders.json")
    parser.add_argument("--run-due", action="store_true", help="Trigger/advance due reminders")
    args = parser.parse_args(argv)

    store = ReminderStore(Path(args.data_dir) / "reminders.json")
    if args.run_due:
        triggered = store.run_due()
        print(json.dumps({
            "triggered_count": len(triggered),
            "triggered": [asdict(item) for item in triggered],
        }, ensure_ascii=False))
        return 0

    pending = store.list(status=PENDING)
    print(json.dumps({"pending_count": len(pending), "pending": [asdict(item) for item in pending]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

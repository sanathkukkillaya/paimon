"""Policy-gated reminder tools backed by the realm-local ReminderStore."""
from __future__ import annotations

from datetime import datetime, timezone

from celestia.reminders import PENDING, TRIGGERED, VALID_STATUSES, ReminderStore, parse_due_at
from core import config
from core.memory import Memory
from tools import register

_memory: Memory | None = None
_reminder_store: ReminderStore | None = None


def set_memory(memory: Memory | None) -> None:
    global _memory
    _memory = memory


def set_reminder_store(store: ReminderStore | None) -> None:
    global _reminder_store
    _reminder_store = store


def get_reminder_store() -> ReminderStore:
    if _reminder_store is not None:
        return _reminder_store
    if _memory is not None:
        return ReminderStore(_memory.dir / "reminders.json")
    return ReminderStore(config.DATA_DIR / "reminders.json")


def _active_realm() -> str:
    if _memory is not None:
        # e.g. data/realms/personal/memory -> personal
        parts = _memory.dir.resolve(strict=False).parts
        for idx, part in enumerate(parts):
            if part.lower() == "realms" and idx + 1 < len(parts):
                return parts[idx + 1].lower()
    return "personal"


@register(
    "list_reminders",
    "List durable realm-local reminders (read-only).",
    "status: optional str ('active', 'pending', 'triggered', 'completed', 'dismissed', 'all')",
)
def list_reminders(status: str = "active") -> str:
    clean_status = str(status or "active").strip().lower()
    if clean_status == "all":
        status_filter = None
    elif clean_status == "active":
        status_filter = (PENDING, TRIGGERED)
    elif clean_status in VALID_STATUSES:
        status_filter = clean_status
    else:
        return f"Error: status must be one of: active, {', '.join(VALID_STATUSES)}, all."

    store = get_reminder_store()
    items = store.list(status=status_filter)
    if not items:
        return f"No {clean_status} reminders."

    now = datetime.now(timezone.utc)
    lines: list[str] = []
    for item in items:
        due_tag = ""
        if item.status == PENDING:
            try:
                if parse_due_at(item.due_at, now=now) <= now:
                    due_tag = " [DUE]"
            except ValueError:
                pass
        elif item.status == TRIGGERED:
            due_tag = " [TRIGGERED]"
        rec = f" (repeats {item.recurrence})" if item.recurrence != "none" else ""
        msg = f" — {item.message}" if item.message else ""
        lines.append(f"- [{item.id}] {item.title}{due_tag} | due {item.due_at}{rec} ({item.status}){msg}")
    return "\n".join(lines)


@register(
    "add_reminder",
    "Create a durable realm-local reminder (requires creator approval in managed mode).",
    "title: str, due_at: str (ISO-8601 or +30m/+2h/+1d), message: optional str, recurrence: optional str ('none'|'daily'|'weekdays'|'weekly')",
)
def add_reminder(title: str, due_at: str, message: str = "", recurrence: str = "none") -> str:
    store = get_reminder_store()
    try:
        item = store.add(
            title=title,
            due_at=due_at,
            message=message,
            recurrence=recurrence,
            realm=_active_realm(),
            source="assistant_tool",
        )
    except ValueError as exc:
        return f"Error: {exc}"
    rec = f" (repeats {item.recurrence})" if item.recurrence != "none" else ""
    return f"Reminder [{item.id}] scheduled for {item.due_at}{rec}: {item.title}"


@register(
    "complete_reminder",
    "Mark a pending or triggered reminder as completed (requires creator approval in managed mode).",
    "reminder_id: str",
)
def complete_reminder(reminder_id: str) -> str:
    ok, msg, _ = get_reminder_store().complete(reminder_id)
    return msg if ok else f"Error: {msg}"


@register(
    "dismiss_reminder",
    "Dismiss a pending or triggered reminder (requires creator approval in managed mode).",
    "reminder_id: str",
)
def dismiss_reminder(reminder_id: str) -> str:
    ok, msg, _ = get_reminder_store().dismiss(reminder_id)
    return msg if ok else f"Error: {msg}"

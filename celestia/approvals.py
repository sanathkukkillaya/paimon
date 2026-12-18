"""Durable approval request records for Celestia-managed tool calls (SQLite WAL)."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .ledger import WAITING_APPROVAL, FileLedger
from .policy import RiskTier


PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EXECUTED = "executed"

DEFAULT_APPROVAL_EXPIRY_SECONDS = 15 * 60
_SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_DEFAULT_BUSY_TIMEOUT_MS = 30000


def _configured_expiry_seconds() -> float:
    """Read an optional realm-local expiry override for lifecycle checks."""
    raw = os.getenv("PAIMON_APPROVAL_EXPIRY_SECONDS", "").strip()
    if not raw:
        return float(DEFAULT_APPROVAL_EXPIRY_SECONDS)
    try:
        seconds = float(raw)
    except ValueError:
        return float(DEFAULT_APPROVAL_EXPIRY_SECONDS)
    return seconds if math.isfinite(seconds) and seconds > 0 else float(DEFAULT_APPROVAL_EXPIRY_SECONDS)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _utcnow().isoformat(timespec="seconds")


def _is_expired(request: "ApprovalRequest", *, at: datetime | None = None) -> bool:
    """Return whether an approval's explicit expiry has passed.

    Records written before expiry was introduced have no `expires_at`; keep
    those legacy records readable. Every newly created request receives an
    expiry timestamp, and malformed expiry data fails closed.
    """
    if request.expires_at is None:
        return False
    try:
        expires_at = datetime.fromisoformat(str(request.expires_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return (at or _utcnow()) >= expires_at


def canonical_args_hash(args: dict) -> str:
    """Stable hash-like string for exact-argument approval matching.

    This avoids pulling in a crypto dependency; it is a deterministic approval
    identity, not a secret or tamper-proof signature.
    """
    import hashlib

    payload = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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
class ApprovalRequest:
    id: str
    tool: str
    args: dict
    args_hash: str
    risk: str
    status: str
    summary: str
    created_at: str
    task_id: str | None = None
    decided_at: str | None = None
    executed_at: str | None = None
    expires_at: str | None = None


class FileApprovalStore:
    """SQLite WAL-backed approval store with one-time JSON migration."""

    def __init__(
        self,
        path: str | Path,
        ledger: FileLedger | None = None,
        *,
        busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS,
    ):
        self.path, self.db_path, self.legacy_json_path = _resolve_db_paths(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.ledger = ledger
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
                                CREATE TABLE IF NOT EXISTS approvals_meta (
                                    key TEXT PRIMARY KEY,
                                    value TEXT NOT NULL
                                );

                                CREATE TABLE IF NOT EXISTS approvals (
                                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                                    id TEXT NOT NULL UNIQUE,
                                    tool TEXT NOT NULL,
                                    args_json TEXT NOT NULL,
                                    args_hash TEXT NOT NULL,
                                    risk TEXT NOT NULL,
                                    status TEXT NOT NULL,
                                    summary TEXT NOT NULL,
                                    created_at TEXT NOT NULL,
                                    task_id TEXT,
                                    decided_at TEXT,
                                    executed_at TEXT,
                                    expires_at TEXT
                                );

                                CREATE INDEX IF NOT EXISTS idx_approvals_status
                                    ON approvals(status, seq);

                                CREATE INDEX IF NOT EXISTS idx_approvals_pending_dedup
                                    ON approvals(status, tool, args_hash, task_id);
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
            "SELECT value FROM approvals_meta WHERE key = 'json_migrated'"
        ).fetchone()
        if migrated and migrated["value"] == "1":
            return

        has_rows = conn.execute("SELECT 1 FROM approvals LIMIT 1").fetchone() is not None
        if not has_rows and self.legacy_json_path.is_file():
            try:
                raw = json.loads(self.legacy_json_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                raw = None
            if isinstance(raw, list):
                self._insert_records_locked(conn, raw, ignore_conflicts=True)

        conn.execute(
            "INSERT OR REPLACE INTO approvals_meta (key, value) VALUES ('json_migrated', '1')"
        )

    @staticmethod
    def _insert_records_locked(
        conn: sqlite3.Connection,
        records: list[dict],
        *,
        ignore_conflicts: bool = False,
    ) -> None:
        verb = "INSERT OR IGNORE" if ignore_conflicts else "INSERT"
        for record in records:
            if not isinstance(record, dict):
                continue
            rid = str(record.get("id") or "").strip()
            if not rid:
                continue
            args = record.get("args")
            if not isinstance(args, dict):
                args = {}
            conn.execute(
                f"""
                {verb} INTO approvals (
                    id, tool, args_json, args_hash, risk, status, summary,
                    created_at, task_id, decided_at, executed_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    str(record.get("tool", "")),
                    json.dumps(args, ensure_ascii=False),
                    str(record.get("args_hash", "")),
                    str(record.get("risk", "")),
                    str(record.get("status", PENDING)),
                    str(record.get("summary", "")),
                    str(record.get("created_at") or _now()),
                    record.get("task_id"),
                    record.get("decided_at"),
                    record.get("executed_at"),
                    record.get("expires_at"),
                ),
            )

    @staticmethod
    def _row_to_request(row: sqlite3.Row) -> ApprovalRequest:
        try:
            args = json.loads(row["args_json"])
        except (TypeError, json.JSONDecodeError):
            args = {}
        if not isinstance(args, dict):
            args = {}
        return ApprovalRequest(
            id=row["id"],
            tool=row["tool"],
            args=args,
            args_hash=row["args_hash"],
            risk=row["risk"],
            status=row["status"],
            summary=row["summary"],
            created_at=row["created_at"],
            task_id=row["task_id"],
            decided_at=row["decided_at"],
            executed_at=row["executed_at"],
            expires_at=row["expires_at"],
        )

    def journal_mode(self) -> str:
        with self._connect() as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else ""

    def close(self) -> None:
        """No-op: connections are opened and closed per operation for Windows safety."""
        return None

    def _load(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, tool, args_json, args_hash, risk, status, summary,
                       created_at, task_id, decided_at, executed_at, expires_at
                  FROM approvals
                 ORDER BY seq ASC
                """
            ).fetchall()
        return [asdict(self._row_to_request(row)) for row in rows]

    def _save(self, records: list[dict]) -> None:
        if not isinstance(records, list):
            records = []

        def _op(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM approvals")
            self._insert_records_locked(conn, records, ignore_conflicts=False)
            conn.execute(
                "INSERT OR REPLACE INTO approvals_meta (key, value) VALUES ('json_migrated', '1')"
            )

        self._run_write(_op)

    def list(self, status: str | None = None) -> list[ApprovalRequest]:
        with self._connect() as conn:
            if status is None:
                rows = conn.execute(
                    """
                    SELECT id, tool, args_json, args_hash, risk, status, summary,
                           created_at, task_id, decided_at, executed_at, expires_at
                      FROM approvals
                     ORDER BY seq ASC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, tool, args_json, args_hash, risk, status, summary,
                           created_at, task_id, decided_at, executed_at, expires_at
                      FROM approvals
                     WHERE status = ?
                     ORDER BY seq ASC
                    """,
                    (status,),
                ).fetchall()
        return [self._row_to_request(row) for row in rows]

    def create_pending(
        self,
        tool: str,
        args: dict,
        risk: RiskTier,
        summary: str | None = None,
        task_id: str | None = None,
        expiry_seconds: float | None = None,
    ) -> ApprovalRequest:
        if self.ledger is not None and task_id and self.ledger.get_task(task_id) is None:
            raise ValueError(f"unknown task id: {task_id}")
        args_hash = canonical_args_hash(args)

        def _op(conn: sqlite3.Connection) -> tuple[ApprovalRequest, bool, list[ApprovalRequest]]:
            rows = conn.execute(
                """
                SELECT id, tool, args_json, args_hash, risk, status, summary,
                       created_at, task_id, decided_at, executed_at, expires_at
                  FROM approvals
                 WHERE status = ? AND tool = ? AND args_hash = ?
                   AND ((? IS NULL AND task_id IS NULL) OR task_id = ?)
                 ORDER BY seq ASC
                """,
                (PENDING, tool, args_hash, task_id, task_id),
            ).fetchall()

            expired_rejected: list[ApprovalRequest] = []
            for row in rows:
                existing = self._row_to_request(row)
                if not _is_expired(existing):
                    return existing, False, expired_rejected
                # An expired identical request must not block a fresh review.
                decided_at = _now()
                cur = conn.execute(
                    "UPDATE approvals SET status = ?, decided_at = ? WHERE id = ? AND status = ?",
                    (REJECTED, decided_at, existing.id, PENDING),
                )
                if cur.rowcount == 1:
                    expired_rejected.append(
                        ApprovalRequest(
                            id=existing.id,
                            tool=existing.tool,
                            args=existing.args,
                            args_hash=existing.args_hash,
                            risk=existing.risk,
                            status=REJECTED,
                            summary=existing.summary,
                            created_at=existing.created_at,
                            task_id=existing.task_id,
                            decided_at=decided_at,
                            executed_at=existing.executed_at,
                            expires_at=existing.expires_at,
                        )
                    )

            lifetime = _configured_expiry_seconds() if expiry_seconds is None else float(expiry_seconds)
            request = ApprovalRequest(
                id=uuid4().hex[:12],
                tool=tool,
                args=dict(args),
                args_hash=args_hash,
                risk=risk.value,
                status=PENDING,
                summary=summary or f"{tool}({args})",
                created_at=_now(),
                task_id=task_id,
                expires_at=(_utcnow() + timedelta(seconds=lifetime)).isoformat(timespec="seconds"),
            )
            conn.execute(
                """
                INSERT INTO approvals (
                    id, tool, args_json, args_hash, risk, status, summary,
                    created_at, task_id, decided_at, executed_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request.id,
                    request.tool,
                    json.dumps(request.args, ensure_ascii=False),
                    request.args_hash,
                    request.risk,
                    request.status,
                    request.summary,
                    request.created_at,
                    request.task_id,
                    request.decided_at,
                    request.executed_at,
                    request.expires_at,
                ),
            )
            return request, True, expired_rejected

        request, created, expired_rejected = self._run_write(_op)
        for expired_req in expired_rejected:
            self._record_event(expired_req, "approval.rejected")
        if created:
            self._record_event(request, "approval.requested")
        return request

    def get(self, request_id: str) -> ApprovalRequest | None:
        request_id = str(request_id).strip()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, tool, args_json, args_hash, risk, status, summary,
                       created_at, task_id, decided_at, executed_at, expires_at
                  FROM approvals
                 WHERE id = ?
                """,
                (request_id,),
            ).fetchone()
        return self._row_to_request(row) if row is not None else None

    def decide(self, request_id: str, approve: bool) -> tuple[bool, str]:
        request_id = str(request_id).strip()

        def _op(conn: sqlite3.Connection) -> tuple[bool, str, ApprovalRequest | None]:
            row = conn.execute(
                """
                SELECT id, tool, args_json, args_hash, risk, status, summary,
                       created_at, task_id, decided_at, executed_at, expires_at
                  FROM approvals
                 WHERE id = ?
                """,
                (request_id,),
            ).fetchone()
            if row is None:
                return False, f"No approval request found for id: {request_id}", None
            current = self._row_to_request(row)
            if current.status != PENDING:
                return False, f"Approval request {request_id} is already {current.status}.", None
            if approve and _is_expired(current):
                return False, f"Approval request {request_id} has expired.", None

            new_status = APPROVED if approve else REJECTED
            decided_at = _now()
            cur = conn.execute(
                "UPDATE approvals SET status = ?, decided_at = ? WHERE id = ? AND status = ?",
                (new_status, decided_at, request_id, PENDING),
            )
            if cur.rowcount != 1:
                latest_row = conn.execute("SELECT status FROM approvals WHERE id = ?", (request_id,)).fetchone()
                latest_status = latest_row["status"] if latest_row else "closed"
                return False, f"Approval request {request_id} is already {latest_status}.", None

            updated = ApprovalRequest(
                id=current.id,
                tool=current.tool,
                args=current.args,
                args_hash=current.args_hash,
                risk=current.risk,
                status=new_status,
                summary=current.summary,
                created_at=current.created_at,
                task_id=current.task_id,
                decided_at=decided_at,
                executed_at=current.executed_at,
                expires_at=current.expires_at,
            )
            decision = "approved" if approve else "rejected"
            return True, f"Approval request {request_id} {decision}.", updated

        ok, message, updated = self._run_write(_op)
        if ok and updated is not None:
            self._record_event(updated, "approval.approved" if approve else "approval.rejected")
        return ok, message

    def approve(self, request_id: str) -> tuple[bool, str]:
        return self.decide(request_id, approve=True)

    def reject(self, request_id: str) -> tuple[bool, str]:
        return self.decide(request_id, approve=False)

    def consume_approved(self, request_id: str, tool: str, args: dict) -> tuple[bool, ApprovalRequest | None, str]:
        """Mark an approved exact tool call as used before execution.

        Consuming atomically inside BEGIN IMMEDIATE with a status guard
        prevents double-consume races across concurrent threads or worker
        subprocesses.
        """
        request_id = str(request_id).strip()
        args_hash = canonical_args_hash(args)

        def _op(conn: sqlite3.Connection) -> tuple[bool, ApprovalRequest | None, str]:
            row = conn.execute(
                """
                SELECT id, tool, args_json, args_hash, risk, status, summary,
                       created_at, task_id, decided_at, executed_at, expires_at
                  FROM approvals
                 WHERE id = ?
                """,
                (request_id,),
            ).fetchone()
            if row is None:
                return False, None, f"No approval request found for id: {request_id}"

            request = self._row_to_request(row)
            if request.status != APPROVED:
                return False, request, f"Approval request {request_id} is {request.status}, not approved."
            if _is_expired(request):
                return False, request, f"Approval request {request_id} has expired."
            if request.tool != str(tool) or request.args_hash != args_hash:
                return False, request, f"Approval request {request_id} does not match this exact tool call."
            # Verify the persisted payload still matches its original hash;
            # a partially tampered record must never authorize a call.
            if request.args_hash != canonical_args_hash(request.args):
                return False, request, f"Approval request {request_id} does not match this exact tool call."

            executed_at = _now()
            cur = conn.execute(
                "UPDATE approvals SET status = ?, executed_at = ? WHERE id = ? AND status = ?",
                (EXECUTED, executed_at, request_id, APPROVED),
            )
            if cur.rowcount != 1:
                latest_row = conn.execute(
                    """
                    SELECT id, tool, args_json, args_hash, risk, status, summary,
                           created_at, task_id, decided_at, executed_at, expires_at
                      FROM approvals
                     WHERE id = ?
                    """,
                    (request_id,),
                ).fetchone()
                latest = self._row_to_request(latest_row) if latest_row else request
                return False, latest, f"Approval request {request_id} is {latest.status}, not approved."

            consumed = ApprovalRequest(
                id=request.id,
                tool=request.tool,
                args=request.args,
                args_hash=request.args_hash,
                risk=request.risk,
                status=EXECUTED,
                summary=request.summary,
                created_at=request.created_at,
                task_id=request.task_id,
                decided_at=request.decided_at,
                executed_at=executed_at,
                expires_at=request.expires_at,
            )
            return True, consumed, f"Approval request {request_id} consumed."

        ok, consumed, message = self._run_write(_op)
        if ok and consumed is not None:
            self._record_event(consumed, "approval.executed")
        return ok, consumed, message

    def _record_event(self, request: ApprovalRequest, event_type: str) -> None:
        if self.ledger is None or not request.task_id:
            return
        payload = {
            "approval_id": request.id,
            "tool": request.tool,
            "args_hash": request.args_hash,
            "risk": request.risk,
            "status": request.status,
            "expires_at": request.expires_at,
        }
        self.ledger.append_event(request.task_id, event_type, payload)
        if event_type == "approval.requested":
            self.ledger.set_task_state(request.task_id, WAITING_APPROVAL, {"approval_id": request.id})


SqliteApprovalStore = FileApprovalStore

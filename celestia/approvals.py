"""Durable approval request records for Celestia-managed tool calls."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .policy import RiskTier


PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EXECUTED = "executed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_args_hash(args: dict) -> str:
    """Stable hash-like string for exact-argument approval matching.

    This avoids pulling in a crypto dependency; it is a deterministic approval
    identity, not a secret or tamper-proof signature.
    """
    import hashlib

    payload = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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
    decided_at: str | None = None
    executed_at: str | None = None


class FileApprovalStore:
    """Append-friendly JSON approval store for the local foundation stage."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []
        return data if isinstance(data, list) else []

    def _save(self, records: list[dict]) -> None:
        self.path.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")

    def list(self, status: str | None = None) -> list[ApprovalRequest]:
        requests = [ApprovalRequest(**r) for r in self._load() if isinstance(r, dict)]
        if status is None:
            return requests
        return [r for r in requests if r.status == status]

    def create_pending(self, tool: str, args: dict, risk: RiskTier, summary: str | None = None) -> ApprovalRequest:
        args_hash = canonical_args_hash(args)
        records = self._load()
        for record in records:
            if (
                record.get("status") == PENDING
                and record.get("tool") == tool
                and record.get("args_hash") == args_hash
            ):
                return ApprovalRequest(**record)

        request = ApprovalRequest(
            id=uuid4().hex[:12],
            tool=tool,
            args=dict(args),
            args_hash=args_hash,
            risk=risk.value,
            status=PENDING,
            summary=summary or f"{tool}({args})",
            created_at=_now(),
        )
        records.append(asdict(request))
        self._save(records)
        return request

    def get(self, request_id: str) -> ApprovalRequest | None:
        request_id = str(request_id).strip()
        for record in self._load():
            if isinstance(record, dict) and record.get("id") == request_id:
                return ApprovalRequest(**record)
        return None

    def decide(self, request_id: str, approve: bool) -> tuple[bool, str]:
        request_id = str(request_id).strip()
        records = self._load()
        for record in records:
            if record.get("id") != request_id:
                continue
            if record.get("status") != PENDING:
                return False, f"Approval request {request_id} is already {record.get('status', 'closed')}."
            record["status"] = APPROVED if approve else REJECTED
            record["decided_at"] = _now()
            self._save(records)
            decision = "approved" if approve else "rejected"
            return True, f"Approval request {request_id} {decision}."
        return False, f"No approval request found for id: {request_id}"

    def approve(self, request_id: str) -> tuple[bool, str]:
        return self.decide(request_id, approve=True)

    def reject(self, request_id: str) -> tuple[bool, str]:
        return self.decide(request_id, approve=False)

    def consume_approved(self, request_id: str, tool: str, args: dict) -> tuple[bool, ApprovalRequest | None, str]:
        """Mark an approved exact tool call as used before execution.

        Consuming before execution prevents replay if the process dies after the
        tool call starts. A later ledger can distinguish executed/unknown states.
        """
        request_id = str(request_id).strip()
        args_hash = canonical_args_hash(args)
        records = self._load()
        for record in records:
            if record.get("id") != request_id:
                continue
            request = ApprovalRequest(**record)
            if request.status != APPROVED:
                return False, request, f"Approval request {request_id} is {request.status}, not approved."
            if request.tool != str(tool) or request.args_hash != args_hash:
                return False, request, f"Approval request {request_id} does not match this exact tool call."
            record["status"] = EXECUTED
            record["executed_at"] = _now()
            self._save(records)
            return True, ApprovalRequest(**record), f"Approval request {request_id} consumed."
        return False, None, f"No approval request found for id: {request_id}"

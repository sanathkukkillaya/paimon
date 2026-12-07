"""Celestia foundation package.

Celestia owns durable task state, policy, approvals, and worker adapters as
those pieces are introduced. Keep this package independent of Paimon's
process-global registries; Paimon may depend on Celestia policy primitives.
"""
from .approvals import APPROVED, EXECUTED, PENDING, REJECTED, ApprovalRequest, FileApprovalStore
from .ledger import CANCELED, COMPLETE, NEEDS_ATTENTION, OPEN, WAITING_APPROVAL, Event, FileLedger, Task
from .policy import RiskTier, ToolDecision, ToolPolicy
from .worker import (
    FAILED,
    RUNNING,
    SUBMITTED,
    ApprovalResume,
    WorkerAdapter,
    WorkerCapabilities,
    WorkerEvent,
    WorkerRequest,
    WorkerResult,
)

__all__ = [
    "APPROVED",
    "CANCELED",
    "COMPLETE",
    "EXECUTED",
    "Event",
    "FileLedger",
    "FAILED",
    "NEEDS_ATTENTION",
    "OPEN",
    "PENDING",
    "REJECTED",
    "Task",
    "WAITING_APPROVAL",
    "RUNNING",
    "SUBMITTED",
    "ApprovalRequest",
    "ApprovalResume",
    "FileApprovalStore",
    "RiskTier",
    "ToolDecision",
    "WorkerAdapter",
    "WorkerCapabilities",
    "WorkerEvent",
    "WorkerRequest",
    "WorkerResult",
    "ToolPolicy",
]

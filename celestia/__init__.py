"""Celestia foundation package.

Celestia owns durable task state, policy, approvals, and worker adapters as
those pieces are introduced. Keep this package independent of Paimon's
process-global registries; Paimon may depend on Celestia policy primitives.
"""
from .approvals import APPROVED, EXECUTED, PENDING, REJECTED, ApprovalRequest, FileApprovalStore, SqliteApprovalStore
from .ledger import CANCELED, COMPLETE, NEEDS_ATTENTION, OPEN, WAITING_APPROVAL, Event, FileLedger, SqliteLedger, Task
from .policy import RiskTier, ToolDecision, ToolPolicy
from .realm import OFFICE, PERSONAL, RealmConfig, RealmValidationError, validate_realm_config, validate_realm_configs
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
    "SqliteLedger",
    "FAILED",
    "NEEDS_ATTENTION",
    "OPEN",
    "OFFICE",
    "PENDING",
    "PERSONAL",
    "REJECTED",
    "Task",
    "WAITING_APPROVAL",
    "RUNNING",
    "SUBMITTED",
    "ApprovalRequest",
    "ApprovalResume",
    "FileApprovalStore",
    "SqliteApprovalStore",
    "RealmConfig",
    "RealmValidationError",
    "RiskTier",
    "ToolDecision",
    "WorkerAdapter",
    "WorkerCapabilities",
    "WorkerEvent",
    "WorkerRequest",
    "WorkerResult",
    "ToolPolicy",
    "validate_realm_config",
    "validate_realm_configs",
]

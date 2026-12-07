"""Protocol-neutral Celestia worker adapter contract.

Adapters implement this boundary for Paimon subprocesses or future workers.
The contract stays free of Paimon registries and runtime imports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


SUBMITTED = "submitted"
RUNNING = "running"
WAITING_APPROVAL = "waiting_approval"
COMPLETE = "complete"
CANCELED = "canceled"
FAILED = "failed"


@dataclass(frozen=True)
class WorkerCapabilities:
    name: str
    supports_cancel: bool = True
    supports_approval_resume: bool = True
    supports_artifacts: bool = False
    tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkerRequest:
    task_id: str
    prompt: str
    realm: str = "personal"
    idempotency_key: str | None = None
    allowed_tools: tuple[str, ...] | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class WorkerEvent:
    task_id: str
    type: str
    payload: dict = field(default_factory=dict)


@dataclass(frozen=True)
class WorkerResult:
    task_id: str
    state: str
    message: str = ""
    artifacts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ApprovalResume:
    task_id: str
    approval_id: str
    approved: bool


class WorkerAdapter(Protocol):
    def capabilities(self) -> WorkerCapabilities:
        """Return static worker capabilities."""

    def submit(self, request: WorkerRequest) -> WorkerResult:
        """Submit or resume a task identified by request.task_id."""

    def status(self, task_id: str) -> WorkerResult:
        """Return current worker-visible status."""

    def events(self, task_id: str) -> list[WorkerEvent]:
        """Return worker events in chronological order."""

    def cancel(self, task_id: str) -> WorkerResult:
        """Cancel a task if supported."""

    def resume_approval(self, resume: ApprovalResume) -> WorkerResult:
        """Resume from a trusted approval decision."""

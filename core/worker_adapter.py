"""Paimon implementation of the Celestia worker adapter contract.

This boundary may import Paimon runtime pieces. The lower-level `celestia`
package stays protocol/data oriented and does not import this module.
"""
from __future__ import annotations

from typing import Iterable

from celestia.ledger import CANCELED, COMPLETE, FileLedger
from celestia.worker import (
    CANCELED as WORKER_CANCELED,
    COMPLETE as WORKER_COMPLETE,
    FAILED,
    RUNNING,
    WAITING_APPROVAL,
    ApprovalResume,
    WorkerCapabilities,
    WorkerEvent,
    WorkerRequest,
    WorkerResult,
)
from core.orchestrator import Orchestrator
from tools import REGISTRY


class PaimonWorkerAdapter:
    """Minimal in-process worker adapter for managed Celestia tasks."""

    def __init__(
        self,
        orchestrator: Orchestrator,
        ledger: FileLedger,
        default_allowed_tools: Iterable[str] | None = None,
    ):
        self.orchestrator = orchestrator
        self.ledger = ledger
        self.default_allowed_tools = None if default_allowed_tools is None else tuple(default_allowed_tools)

    def capabilities(self) -> WorkerCapabilities:
        return WorkerCapabilities(
            name="paimon-inprocess",
            supports_cancel=True,
            supports_approval_resume=True,
            supports_artifacts=False,
            tools=tuple(sorted(REGISTRY)),
        )

    def submit(self, request: WorkerRequest) -> WorkerResult:
        task = self._ensure_task(request)
        allowed_tools = request.allowed_tools if request.allowed_tools is not None else self.default_allowed_tools
        self.ledger.append_event(task.id, "worker.submitted", {"realm": request.realm})
        self.ledger.set_task_state(task.id, RUNNING)

        try:
            answer = self.orchestrator.execute_turn(
                [{"role": "user", "content": request.prompt}],
                allowed_tools=allowed_tools,
                task_id=task.id,
            )
        except Exception as exc:  # noqa: BLE001 - worker failures become task state
            self.ledger.set_task_state(task.id, FAILED, {"error": str(exc)})
            return WorkerResult(task.id, FAILED, str(exc))

        current = self.ledger.get_task(task.id)
        if current and current.state == WAITING_APPROVAL:
            return WorkerResult(task.id, WAITING_APPROVAL, answer)

        self.ledger.append_event(task.id, "worker.completed", {"message": answer})
        self.ledger.set_task_state(task.id, COMPLETE)
        return WorkerResult(task.id, WORKER_COMPLETE, answer)

    def status(self, task_id: str) -> WorkerResult:
        task = self.ledger.get_task(task_id)
        if task is None:
            return WorkerResult(str(task_id), FAILED, "unknown task")
        return WorkerResult(task.id, task.state)

    def events(self, task_id: str) -> list[WorkerEvent]:
        return [
            WorkerEvent(event.task_id, event.type, event.payload)
            for event in self.ledger.list_events(task_id)
        ]

    def cancel(self, task_id: str) -> WorkerResult:
        task = self.ledger.set_task_state(task_id, CANCELED)
        self.ledger.append_event(task.id, "worker.canceled", {})
        return WorkerResult(task.id, WORKER_CANCELED, "canceled")

    def resume_approval(self, resume: ApprovalResume) -> WorkerResult:
        store = self.orchestrator.approval_store
        if store is None:
            return WorkerResult(resume.task_id, FAILED, "no approval store configured")

        if not resume.approved:
            ok, message = store.reject(resume.approval_id)
            if not ok:
                return WorkerResult(resume.task_id, FAILED, message)
            self.ledger.set_task_state(resume.task_id, CANCELED, {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, WORKER_CANCELED, message)

        result = self.orchestrator.execute_approved_tool(resume.approval_id)
        self.ledger.append_event(resume.task_id, "worker.approval_resumed", {"approval_id": resume.approval_id})
        self.ledger.set_task_state(resume.task_id, COMPLETE, {"approval_id": resume.approval_id})
        return WorkerResult(resume.task_id, WORKER_COMPLETE, result)

    def _ensure_task(self, request: WorkerRequest):
        task = self.ledger.get_task(request.task_id)
        if task is not None:
            return task
        title = request.prompt.strip().splitlines()[0][:80] or "Paimon task"
        return self.ledger.create_task(
            title,
            realm=request.realm,
            client_key=request.idempotency_key,
            task_id=request.task_id,
        )

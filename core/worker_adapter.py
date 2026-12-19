"""Paimon implementation of the Celestia worker adapter contract.

This boundary may import Paimon runtime pieces. The lower-level `celestia`
package stays protocol/data oriented and does not import this module.
"""
from __future__ import annotations

import json
from typing import Iterable

from celestia.approvals import APPROVED, EXECUTED, PENDING
from celestia.ledger import CANCELED, COMPLETE, NEEDS_ATTENTION, FileLedger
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
from core.workflows import is_daily_briefing_request, run_daily_briefing
from tools import REGISTRY


class PaimonWorkerAdapter:
    """Minimal in-process worker adapter for managed Celestia tasks."""

    def __init__(
        self,
        orchestrator: Orchestrator,
        ledger: FileLedger,
        default_allowed_tools: Iterable[str] | None = None,
        skills_dir: str | None = None,
        coordinator=None,
    ):
        self.orchestrator = orchestrator
        self.ledger = ledger
        self.default_allowed_tools = None if default_allowed_tools is None else tuple(default_allowed_tools)
        self.skills_dir = skills_dir
        self.coordinator = coordinator or getattr(orchestrator, "coordinator", None)
        if self.coordinator is not None and getattr(self.orchestrator, "coordinator", None) is None:
            self.orchestrator.coordinator = self.coordinator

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
        metadata = dict(request.metadata or {})
        target_realm = metadata.get("target_realm")
        auto_route = bool(metadata.get("auto_route"))
        if self.coordinator is not None and (target_realm is not None or auto_route):
            home_realm = self.coordinator.registry.home_realm
            if target_realm is None or str(target_realm).strip().lower() != home_realm:
                store = self.orchestrator.approval_store
                if store is None:
                    return WorkerResult(task.id, FAILED, "no approval store configured for cross-realm routing")
                return self.coordinator.handle_delegated_task(
                    request,
                    ledger=self.ledger,
                    approval_store=store,
                    target_realm=str(target_realm) if target_realm is not None else None,
                    allow_auto_detect=auto_route,
                )

        session_id = str(metadata.get("session_id") or "").strip() or None
        if not any(event.type == "worker.input" for event in self.ledger.list_events(task.id)):
            self.ledger.append_event(task.id, "worker.input", {
                "prompt": request.prompt,
                "allowed_tools": list(allowed_tools) if allowed_tools is not None else None,
                "session_id": session_id,
            })
        self.ledger.append_event(task.id, "worker.submitted", {"realm": request.realm})
        self.ledger.set_task_state(task.id, RUNNING)

        if is_daily_briefing_request(request.prompt) and (
            allowed_tools is None or "daily_briefing" in allowed_tools
        ):
            try:
                answer = run_daily_briefing()
                if self.orchestrator.memory is not None:
                    self.orchestrator.memory.add("user", request.prompt, session_id=session_id, task_id=task.id)
                    self.orchestrator.memory.add("assistant", answer, session_id=session_id, task_id=task.id)
            except Exception as exc:  # noqa: BLE001 - deterministic workflow errors become visible task failures
                self.ledger.append_event(task.id, "worker.failed", {"error": str(exc)})
                self.ledger.set_task_state(task.id, FAILED, {"error": str(exc)})
                return WorkerResult(task.id, FAILED, f"Error: daily briefing failed: {exc}")
            self.ledger.append_event(task.id, "worker.completed", {"message": answer})
            self.ledger.set_task_state(task.id, COMPLETE)
            return WorkerResult(task.id, WORKER_COMPLETE, answer)

        prior = self.orchestrator.memory.messages(session_id=session_id) if self.orchestrator.memory is not None else []
        try:
            answer = self.orchestrator.execute_turn(
                prior + [{"role": "user", "content": request.prompt}],
                allowed_tools=allowed_tools,
                task_id=task.id,
                stop_on_approval=True,
            )
        except Exception as exc:  # noqa: BLE001 - worker failures become task state
            self.ledger.set_task_state(task.id, FAILED, {"error": str(exc)})
            return WorkerResult(task.id, FAILED, str(exc))

        return self._finish_turn(task.id, answer, user_prompt=request.prompt, session_id=session_id)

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

        request = store.get(resume.approval_id)
        if request is None or request.task_id != resume.task_id:
            return WorkerResult(resume.task_id, FAILED, "approval does not belong to this task")

        if request.tool == "cross_realm_transfer":
            if self.coordinator is None:
                return WorkerResult(resume.task_id, FAILED, "no cross-realm coordinator configured")
            transfer_result = self.coordinator.resolve_transfer_decision(
                resume,
                ledger=self.ledger,
                approval_store=store,
                memory=self.orchestrator.memory,
            )
            if transfer_result.state != COMPLETE:
                return transfer_result
            # session_result already completed the delegated task; tool_result resumes the LLM turn.
            task_now = self.ledger.get_task(resume.task_id)
            if task_now is not None and task_now.state == COMPLETE:
                return transfer_result
            self.ledger.set_task_state(resume.task_id, RUNNING, {"approval_id": resume.approval_id})
            events_after = self.ledger.list_events(resume.task_id)
            inputs_after = [event.payload for event in events_after if event.type == "worker.input"]
            original_after = inputs_after[0] if inputs_after else {"prompt": task_now.title if task_now else "Continue."}
            session_id = str(original_after.get("session_id") or "").strip() or None
            allowed_after = original_after.get("allowed_tools")
            orig_allowed = tuple(str(t) for t in allowed_after) if allowed_after is not None else None
            const_allowed = self.orchestrator.tool_policy.allowed_tools
            if orig_allowed is None:
                resumed_tools = None if const_allowed is None else tuple(sorted(const_allowed))
            elif const_allowed is None:
                resumed_tools = orig_allowed
            else:
                const_set = set(const_allowed)
                resumed_tools = tuple(t for t in orig_allowed if t in const_set)
            prior = self.orchestrator.memory.messages(session_id=session_id) if self.orchestrator.memory is not None else []
            original_prompt = str(original_after.get("prompt", ""))
            working = prior + [{"role": "user", "content": original_prompt}]
            for event in events_after:
                if event.type != "worker.approved_tool_result":
                    continue
                payload = event.payload
                working.extend([
                    {"role": "assistant", "content": json.dumps({
                        "action": "tool", "tool": payload.get("tool"), "args": payload.get("args", {}),
                    }, ensure_ascii=False)},
                    {"role": "user", "content": f"TOOL_RESULT [{payload.get('tool')}]: {payload.get('result', '')}\nContinue. Reply with JSON only."},
                ])
            try:
                answer = self.orchestrator.execute_turn(
                    working,
                    allowed_tools=resumed_tools,
                    task_id=resume.task_id,
                    stop_on_approval=True,
                )
            except Exception as exc:  # noqa: BLE001
                self.ledger.append_event(resume.task_id, "worker.failed", {"error": str(exc)})
                self.ledger.set_task_state(resume.task_id, FAILED, {"error": str(exc)})
                return WorkerResult(resume.task_id, FAILED, str(exc))
            return self._finish_turn(
                resume.task_id,
                answer,
                {"approval_id": resume.approval_id},
                user_prompt=original_prompt,
                session_id=session_id,
            )

        if not resume.approved:
            ok, message = store.reject(resume.approval_id)
            if not ok:
                return WorkerResult(resume.task_id, FAILED, message)
            self.ledger.set_task_state(resume.task_id, CANCELED, {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, WORKER_CANCELED, message)

        if request.status == PENDING:
            ok, message = store.approve(resume.approval_id)
            if not ok:
                if "expired" in message.lower():
                    store.reject(resume.approval_id)
                    self.ledger.append_event(resume.task_id, "worker.approval_failed", {
                        "approval_id": resume.approval_id,
                        "message": message,
                    })
                    self.ledger.set_task_state(resume.task_id, FAILED, {
                        "approval_id": resume.approval_id,
                        "error": message,
                    })
                return WorkerResult(resume.task_id, FAILED, message)
            request = store.get(resume.approval_id)
        if request is None or request.status == EXECUTED:
            message = "The approved action already ran; the task needs attention before it can continue."
            self.ledger.set_task_state(resume.task_id, "needs_attention", {"approval_id": resume.approval_id})
            self.ledger.append_event(resume.task_id, "worker.needs_attention", {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, "needs_attention", message)
        if request.status != APPROVED:
            return WorkerResult(resume.task_id, FAILED, f"approval is {request.status}, not approved")

        self.ledger.set_task_state(resume.task_id, RUNNING, {"approval_id": resume.approval_id})

        # Re-check the *original per-task* allowlist on resume, not merely the
        # realm-wide allowlist with which this worker was constructed.
        events_before = self.ledger.list_events(resume.task_id)
        inputs = [event.payload for event in events_before if event.type == "worker.input"]
        task = self.ledger.get_task(resume.task_id)
        original = inputs[0] if inputs else {"prompt": task.title if task else "Continue the approved task."}
        allowed = original.get("allowed_tools")
        original_allowed = tuple(str(tool) for tool in allowed) if allowed is not None else None
        construction_allowed = self.orchestrator.tool_policy.allowed_tools
        if original_allowed is None:
            allowed_tools = None if construction_allowed is None else tuple(sorted(construction_allowed))
        elif construction_allowed is None:
            allowed_tools = original_allowed
        else:
            construction_set = set(construction_allowed)
            allowed_tools = tuple(tool for tool in original_allowed if tool in construction_set)

        result, consumed_by_this_call = self.orchestrator.execute_approved_tool_checked(
            resume.approval_id, allowed_tools=allowed_tools,
        )
        self.ledger.append_event(resume.task_id, "worker.approval_resumed", {"approval_id": resume.approval_id})
        consumed = store.get(resume.approval_id)
        if not consumed_by_this_call or consumed is None or consumed.status != EXECUTED:
            self.ledger.append_event(resume.task_id, "worker.approval_failed", {
                "approval_id": resume.approval_id, "message": result,
            })
            self.ledger.set_task_state(resume.task_id, FAILED, {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, FAILED, result)

        # If `ask_realm` ran and staged a cross-realm result from an untrusted/office
        # peer, gate that incoming payload behind a per-transfer creator approval
        # before feeding it back to the personal LLM or writing personal memory.
        if consumed.tool == "ask_realm" and self.coordinator is not None:
            try:
                staged = json.loads(result)
            except (TypeError, json.JSONDecodeError):
                staged = None
            if isinstance(staged, dict) and staged.get("cross_realm_staged"):
                source_realm = str(staged.get("source_realm") or "")
                source_label = str(staged.get("source_label") or source_realm)
                remote_task_id = str(staged.get("remote_task_id") or "")
                payload_text = str(staged.get("message") or "")
                session_id = str(original.get("session_id") or "").strip() or None
                transfer, transfer_approval_id = self.coordinator.stage_transfer_approval(
                    ledger=self.ledger,
                    approval_store=store,
                    task_id=resume.task_id,
                    source_realm=source_realm,
                    remote_task_id=remote_task_id,
                    payload=payload_text,
                    transfer_kind="tool_result",
                    summary=f"Import result from '{source_label}' ({source_realm}) into '{self.coordinator.registry.home_realm}' turn",
                    session_id=session_id,
                )
                waiting_msg = (
                    f"WAITING_APPROVAL [{transfer_approval_id}]: {source_label} ({source_realm}) "
                    f"completed remote task {remote_task_id}. Approve transfer [{transfer.id}] to import "
                    f"the result into '{self.coordinator.registry.home_realm}'."
                )
                return WorkerResult(resume.task_id, WAITING_APPROVAL, waiting_msg)

        self.ledger.append_event(resume.task_id, "worker.approved_tool_result", {
            "approval_id": resume.approval_id,
            "tool": consumed.tool,
            "args": consumed.args,
            "result": result,
        })
        events = self.ledger.list_events(resume.task_id)
        session_id = str(original.get("session_id") or "").strip() or None
        prior = self.orchestrator.memory.messages(session_id=session_id) if self.orchestrator.memory is not None else []
        original_prompt = str(original.get("prompt", ""))
        working = prior + [{"role": "user", "content": original_prompt}]
        for event in events:
            if event.type != "worker.approved_tool_result":
                continue
            payload = event.payload
            working.extend([
                {"role": "assistant", "content": json.dumps({
                    "action": "tool", "tool": payload.get("tool"), "args": payload.get("args", {}),
                }, ensure_ascii=False)},
                {"role": "user", "content": f"TOOL_RESULT [{payload.get('tool')}]: {payload.get('result', '')}\nContinue. Reply with JSON only."},
            ])
        try:
            answer = self.orchestrator.execute_turn(
                working,
                allowed_tools=allowed_tools,
                task_id=resume.task_id,
                stop_on_approval=True,
            )
        except Exception as exc:  # noqa: BLE001 - keep API failures visible in task state
            self.ledger.append_event(resume.task_id, "worker.failed", {"error": str(exc)})
            self.ledger.set_task_state(resume.task_id, FAILED, {"error": str(exc)})
            return WorkerResult(resume.task_id, FAILED, str(exc))
        return self._finish_turn(
            resume.task_id,
            answer,
            {"approval_id": resume.approval_id},
            user_prompt=original_prompt,
            session_id=session_id,
        )

    def _finish_turn(
        self,
        task_id: str,
        answer: str,
        state_payload: dict | None = None,
        *,
        user_prompt: str | None = None,
        session_id: str | None = None,
    ) -> WorkerResult:
        """Preserve waiting/terminal states set during the turn before completing."""
        current = self.ledger.get_task(task_id)
        if current and current.state == WAITING_APPROVAL:
            return WorkerResult(task_id, WAITING_APPROVAL, answer)
        if current and current.state in (CANCELED, FAILED, NEEDS_ATTENTION):
            return WorkerResult(task_id, current.state, answer)

        if self.orchestrator.memory is not None and user_prompt is not None:
            self.orchestrator.memory.add("user", user_prompt, session_id=session_id, task_id=task_id)
            self.orchestrator.memory.add("assistant", answer, session_id=session_id, task_id=task_id)
        self.ledger.append_event(task_id, "worker.completed", {"message": answer})
        self.ledger.set_task_state(task_id, COMPLETE, state_payload)
        return WorkerResult(task_id, WORKER_COMPLETE, answer)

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

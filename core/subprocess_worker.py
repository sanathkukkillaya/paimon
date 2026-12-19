"""Opt-in per-realm Paimon subprocess worker with hard cancellation."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from celestia.approvals import APPROVED, EXECUTED, PENDING, FileApprovalStore
from celestia.ledger import CANCELED, NEEDS_ATTENTION, FileLedger
from celestia.realm import validate_realm_config
from celestia.worker import (
    COMPLETE,
    FAILED,
    RUNNING,
    WAITING_APPROVAL,
    ApprovalResume,
    WorkerCapabilities,
    WorkerEvent,
    WorkerRequest,
    WorkerResult,
)
from core.cross_realm import CrossRealmCoordinator
from core.memory import Memory
from core.realm_launcher import RealmHostConfig, validate_realm_hosts
from core.realm_environment import clear_realm_settings


def build_realm_environment(config: RealmHostConfig, base: dict[str, str] | None = None) -> dict[str, str]:
    """Return the child environment; realm dotenv values load before runtime imports."""
    validate_realm_hosts([config])
    env = clear_realm_settings(dict(os.environ if base is None else base))
    env.update({
        "PAIMON_MANAGED_WORKER": "1",
        "PAIMON_ENV_FILE": str(Path(config.realm.env_file).resolve()),
        "PAIMON_DATA_DIR": str(Path(config.realm.data_dir).resolve()),
        "PAIMON_SKILLS_DIR": str(Path(config.realm.skills_dir).resolve()),
    })
    if config.peer_tokens:
        env["PAIMON_PEER_TOKENS"] = ";".join(f"{name}={tok}" for name, tok in config.peer_tokens)
    if config.cross_realm_enabled is not None:
        env["PAIMON_CROSS_REALM_ENABLED"] = "true" if config.cross_realm_enabled else "false"
    return env


def build_worker_command(config: RealmHostConfig, python: str | None = None) -> list[str]:
    validate_realm_config(config.realm)
    root = Path(config.root).resolve()
    script = root / "paimon.py"
    if not script.is_file():
        raise ValueError(f"Paimon entry point does not exist: {script}")
    return [str(Path(python or sys.executable).resolve()), str(script), "--celestia-worker"]


class SubprocessPaimonWorkerAdapter:
    """Runs each managed task in a dedicated process scoped to one realm."""

    def __init__(
        self,
        config: RealmHostConfig,
        *,
        python: str | None = None,
        popen_factory=subprocess.Popen,
        communicate_timeout: float | None = None,
        coordinator: CrossRealmCoordinator | None = None,
    ):
        validate_realm_hosts([config])
        self.config = config
        self.command = build_worker_command(config, python)
        self.environment = build_realm_environment(config)
        self.memory = Memory(config.memory_dir)
        self.ledger = FileLedger(config.ledger_path)
        self.approvals = FileApprovalStore(config.approvals_path, ledger=self.ledger)
        if coordinator is not None:
            self.coordinator = coordinator
        else:
            env_override: dict[str, str] = {}
            if config.cross_realm_enabled is not None:
                env_override["PAIMON_CROSS_REALM_ENABLED"] = "true" if config.cross_realm_enabled else "false"
            self.coordinator = CrossRealmCoordinator.from_realm_config(
                config.realm,
                data_dir=config.realm.data_dir,
                env=env_override if env_override else None,
                peer_tokens=dict(config.peer_tokens),
            )
        self._popen_factory = popen_factory
        self._timeout = communicate_timeout
        self._lock = threading.RLock()
        self._processes: dict[str, subprocess.Popen] = {}
        self._closed = False

    def capabilities(self) -> WorkerCapabilities:
        return WorkerCapabilities(name="paimon-subprocess", supports_cancel=True, supports_approval_resume=True)

    def submit(self, request: WorkerRequest) -> WorkerResult:
        if request.realm != self.config.realm.name:
            return WorkerResult(request.task_id, FAILED, "request realm does not match this worker")
        metadata = dict(request.metadata or {})
        target_realm = metadata.get("target_realm")
        auto_route = bool(metadata.get("auto_route"))
        if target_realm is not None or auto_route:
            home_realm = self.coordinator.registry.home_realm
            if target_realm is None or str(target_realm).strip().lower() != home_realm:
                with self._lock:
                    if self._closed:
                        return WorkerResult(request.task_id, FAILED, "worker is closed")
                return self.coordinator.handle_delegated_task(
                    request,
                    ledger=self.ledger,
                    approval_store=self.approvals,
                    target_realm=str(target_realm) if target_realm is not None else None,
                    allow_auto_detect=auto_route,
                )

        with self._lock:
            if self._closed:
                return WorkerResult(request.task_id, FAILED, "worker is closed")
            if request.task_id in self._processes and self._processes[request.task_id].poll() is None:
                return WorkerResult(request.task_id, RUNNING, "task is already running")
            task = self.ledger.get_task(request.task_id)
            if task is None:
                title = request.prompt.strip().splitlines()[0][:80] or "Paimon task"
                self.ledger.create_task(title, realm=request.realm, client_key=request.idempotency_key, task_id=request.task_id)
            self.ledger.set_task_state(request.task_id, RUNNING)
            requested_tools = request.allowed_tools
            configured_tools = self.config.allowed_tools
            if configured_tools is not None:
                allowed = set(configured_tools)
                requested_tools = tuple(configured_tools) if requested_tools is None else tuple(
                    tool for tool in requested_tools if tool in allowed
                )
            session_id = str((request.metadata or {}).get("session_id") or "").strip() or None
            if not any(event.type == "worker.input" for event in self.ledger.list_events(request.task_id)):
                self.ledger.append_event(request.task_id, "worker.input", {
                    "prompt": request.prompt,
                    "allowed_tools": list(requested_tools) if requested_tools is not None else None,
                    "session_id": session_id,
                })
            payload = {"operation": "submit", "realm_config": {
                "name": self.config.realm.name,
                "env_file": str(Path(self.config.realm.env_file).resolve()),
                "data_dir": str(Path(self.config.realm.data_dir).resolve()),
                "skills_dir": str(Path(self.config.realm.skills_dir).resolve()),
                "memory_dir": str(Path(self.config.memory_dir).resolve()),
                "ledger_path": str(Path(self.config.ledger_path).resolve()),
                "approvals_path": str(Path(self.config.approvals_path).resolve()),
                "allowed_apps_unrestricted": self.config.realm.allowed_apps_unrestricted,
                "api_bind_host": self.config.realm.api_bind_host,
                "pwa_enabled": self.config.realm.pwa_enabled,
                "token_auth_enabled": self.config.realm.token_auth_enabled,
                "private_transport_enabled": self.config.realm.private_transport_enabled,
                "label": self.config.realm.label,
                "color": self.config.realm.color,
                "links": [{"name": link.name, "url": link.url} for link in self.config.realm.links],
                "notice": self.config.realm.notice,
            }, "request": {
                "task_id": request.task_id,
                "prompt": request.prompt,
                "realm": request.realm,
                "idempotency_key": request.idempotency_key,
                "allowed_tools": requested_tools,
                "metadata": request.metadata,
            }}
        return self._run_child(request.task_id, payload)

    def status(self, task_id: str) -> WorkerResult:
        task = self.ledger.get_task(task_id)
        if task is None:
            return WorkerResult(str(task_id), FAILED, "unknown task")
        with self._lock:
            process = self._processes.get(task_id)
        if process is not None and process.poll() is None:
            return WorkerResult(task_id, RUNNING)
        return WorkerResult(task_id, task.state)

    def events(self, task_id: str) -> list[WorkerEvent]:
        return [WorkerEvent(e.task_id, e.type, e.payload) for e in self.ledger.list_events(task_id)]

    def cancel(self, task_id: str) -> WorkerResult:
        with self._lock:
            process = self._processes.get(task_id)
            if process is not None and process.poll() is None:
                self._kill_process_tree(process)
            task = self.ledger.get_task(task_id)
            if task is None:
                return WorkerResult(task_id, FAILED, "unknown task")
            self.ledger.set_task_state(task_id, CANCELED)
            self.ledger.append_event(task_id, "worker.canceled", {"hard_kill": True})
            return WorkerResult(task_id, CANCELED, "worker process tree terminated")

    def resume_approval(self, resume: ApprovalResume) -> WorkerResult:
        approval = self.approvals.get(resume.approval_id)
        if approval is None or approval.task_id != resume.task_id:
            return WorkerResult(resume.task_id, FAILED, "approval does not belong to this task")
        if approval.tool == "cross_realm_transfer":
            transfer_result = self.coordinator.resolve_transfer_decision(
                resume,
                ledger=self.ledger,
                approval_store=self.approvals,
                memory=self.memory,
            )
            if transfer_result.state != COMPLETE:
                return transfer_result
            task_now = self.ledger.get_task(resume.task_id)
            if task_now is not None and task_now.state == COMPLETE:
                return transfer_result
            # Tool-level cross-realm transfer approved: resume the child LLM turn
            # using the recorded `worker.approved_tool_result` event without touching
            # the approval record again.
            self.ledger.set_task_state(resume.task_id, RUNNING, {"approval_id": resume.approval_id})
            return self._run_child(resume.task_id, {
                "operation": "continue_after_transfer", "approval_id": resume.approval_id, "task_id": resume.task_id,
                "realm_config": {
                    "name": self.config.realm.name,
                    "env_file": str(Path(self.config.realm.env_file).resolve()),
                    "data_dir": str(Path(self.config.realm.data_dir).resolve()),
                    "skills_dir": str(Path(self.config.realm.skills_dir).resolve()),
                    "memory_dir": str(Path(self.config.memory_dir).resolve()),
                    "ledger_path": str(Path(self.config.ledger_path).resolve()),
                    "approvals_path": str(Path(self.config.approvals_path).resolve()),
                    "allowed_apps_unrestricted": self.config.realm.allowed_apps_unrestricted,
                    "api_bind_host": self.config.realm.api_bind_host,
                    "pwa_enabled": self.config.realm.pwa_enabled,
                    "token_auth_enabled": self.config.realm.token_auth_enabled,
                    "private_transport_enabled": self.config.realm.private_transport_enabled,
                    "label": self.config.realm.label,
                    "color": self.config.realm.color,
                    "links": [{"name": link.name, "url": link.url} for link in self.config.realm.links],
                    "notice": self.config.realm.notice,
                },
            }, approval_id=resume.approval_id)
        if not resume.approved:
            ok, message = self.approvals.reject(resume.approval_id)
            if not ok:
                return WorkerResult(resume.task_id, FAILED, message)
            self.ledger.set_task_state(resume.task_id, CANCELED, {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, CANCELED, message)
        if approval.status == PENDING:
            ok, message = self.approvals.approve(resume.approval_id)
            if not ok:
                if "expired" in message.lower():
                    self.approvals.reject(resume.approval_id)
                    self.ledger.append_event(resume.task_id, "worker.approval_failed", {
                        "approval_id": resume.approval_id,
                        "message": message,
                    })
                    self.ledger.set_task_state(resume.task_id, FAILED, {
                        "approval_id": resume.approval_id,
                        "error": message,
                    })
                return WorkerResult(resume.task_id, FAILED, message)
            approval = self.approvals.get(resume.approval_id)
        if approval.status == EXECUTED:
            message = "The approved action already ran; the task needs attention before it can continue."
            self.ledger.set_task_state(resume.task_id, NEEDS_ATTENTION, {"approval_id": resume.approval_id})
            self.ledger.append_event(resume.task_id, "worker.needs_attention", {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, NEEDS_ATTENTION, message)
        if approval.status != APPROVED:
            return WorkerResult(resume.task_id, FAILED, "approval must be approved by the trusted host first")

        # Re-apply current realm and original per-task policy immediately
        # before approval; approval never expands a run's tool allowlist.
        events = self.ledger.list_events(resume.task_id)
        original_input = next((event.payload for event in events if event.type == "worker.input"), {})
        original_allowed = original_input.get("allowed_tools")
        if original_allowed is not None and approval.tool not in original_allowed:
            message = f"Tool '{approval.tool}' is not allowed in this run."
            self.ledger.set_task_state(resume.task_id, FAILED, {"approval_id": resume.approval_id, "error": message})
            return WorkerResult(resume.task_id, FAILED, message)
        configured_tools = self.config.allowed_tools
        if configured_tools is not None and approval.tool not in configured_tools:
            message = f"Tool '{approval.tool}' is not allowed in this realm."
            self.ledger.set_task_state(resume.task_id, FAILED, {"approval_id": resume.approval_id, "error": message})
            return WorkerResult(resume.task_id, FAILED, message)

        self.ledger.set_task_state(resume.task_id, RUNNING, {"approval_id": resume.approval_id})
        return self._run_child(resume.task_id, {
            "operation": "resume", "approval_id": resume.approval_id, "task_id": resume.task_id,
            "realm_config": {
                "name": self.config.realm.name,
                "env_file": str(Path(self.config.realm.env_file).resolve()),
                "data_dir": str(Path(self.config.realm.data_dir).resolve()),
                "skills_dir": str(Path(self.config.realm.skills_dir).resolve()),
                "memory_dir": str(Path(self.config.memory_dir).resolve()),
                "ledger_path": str(Path(self.config.ledger_path).resolve()),
                "approvals_path": str(Path(self.config.approvals_path).resolve()),
                "allowed_apps_unrestricted": self.config.realm.allowed_apps_unrestricted,
                "api_bind_host": self.config.realm.api_bind_host,
                "pwa_enabled": self.config.realm.pwa_enabled,
                "token_auth_enabled": self.config.realm.token_auth_enabled,
                "private_transport_enabled": self.config.realm.private_transport_enabled,
                "label": self.config.realm.label,
                "color": self.config.realm.color,
                "links": [{"name": link.name, "url": link.url} for link in self.config.realm.links],
                "notice": self.config.realm.notice,
            },
        }, approval_id=resume.approval_id)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            running = list(self._processes.items())
        for task_id, process in running:
            if process.poll() is None:
                self.cancel(task_id)

    def _approval_already_consumed(self, approval_id: str | None) -> bool:
        if not approval_id:
            return False
        approval = self.approvals.get(approval_id)
        return approval is not None and approval.status == EXECUTED

    def _mark_needs_attention(self, task_id: str, approval_id: str | None, message: str) -> WorkerResult:
        detail = message or "worker stopped after an approved action; human review is required."
        self.ledger.set_task_state(task_id, NEEDS_ATTENTION, {"approval_id": approval_id, "error": detail})
        self.ledger.append_event(task_id, "worker.needs_attention", {"approval_id": approval_id, "error": detail})
        return WorkerResult(task_id, NEEDS_ATTENTION, detail)

    def _run_child(self, task_id: str, payload: dict, *, approval_id: str | None = None) -> WorkerResult:
        kwargs = {"cwd": str(Path(self.config.root).resolve()), "env": self.environment,
                  "stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                  "text": True, "encoding": "utf-8", "errors": "replace"}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with self._lock:
            current = self._processes.get(task_id)
            if current is not None and current.poll() is None:
                return WorkerResult(task_id, RUNNING, "task is already running")
            try:
                process = self._popen_factory(self.command, **kwargs)
            except (OSError, subprocess.SubprocessError) as exc:
                message = str(exc) or exc.__class__.__name__
                task = self.ledger.get_task(task_id)
                if self._approval_already_consumed(approval_id):
                    return self._mark_needs_attention(task_id, approval_id, message)
                if task:
                    self.ledger.set_task_state(task_id, FAILED, {"error": message})
                return WorkerResult(task_id, FAILED, message)
            self._processes[task_id] = process
        try:
            stdout, stderr = process.communicate(json.dumps(payload), timeout=self._timeout)
        except subprocess.TimeoutExpired:
            self._kill_process_tree(process)
            try:
                _stdout, _stderr = process.communicate()
            except (OSError, subprocess.SubprocessError):
                _stdout, _stderr = "", ""
            task = self.ledger.get_task(task_id)
            if task and task.state == CANCELED:
                return WorkerResult(task_id, CANCELED, "worker process tree terminated")
            if self._approval_already_consumed(approval_id):
                return self._mark_needs_attention(task_id, approval_id, "worker timed out after an approved action; check whether it ran.")
            self.ledger.set_task_state(task_id, FAILED, {"error": "worker timed out"})
            return WorkerResult(task_id, FAILED, "worker timed out")
        except (OSError, subprocess.SubprocessError) as exc:
            message = str(exc) or exc.__class__.__name__
            self._kill_process_tree(process)
            task = self.ledger.get_task(task_id)
            if task and task.state == CANCELED:
                return WorkerResult(task_id, CANCELED, "worker process tree terminated")
            if self._approval_already_consumed(approval_id):
                return self._mark_needs_attention(task_id, approval_id, message)
            if task:
                self.ledger.set_task_state(task_id, FAILED, {"error": message})
            return WorkerResult(task_id, FAILED, message)
        finally:
            with self._lock:
                self._processes.pop(task_id, None)
        result = None
        try:
            result = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else None
        except (json.JSONDecodeError, IndexError):
            pass
        if process.returncode != 0 or not isinstance(result, dict):
            message = (stderr or stdout or "worker process failed").strip()[-2000:]
            task = self.ledger.get_task(task_id)
            if task and task.state == CANCELED:
                return WorkerResult(task_id, CANCELED, "worker process tree terminated")
            if self._approval_already_consumed(approval_id):
                return self._mark_needs_attention(task_id, approval_id, message or "worker stopped after an approved action.")
            if task:
                self.ledger.set_task_state(task_id, FAILED, {"error": message})
            return WorkerResult(task_id, FAILED, message)
        state = result.get("state", FAILED)
        if state in (COMPLETE, WAITING_APPROVAL, CANCELED, FAILED, NEEDS_ATTENTION):
            self.ledger.set_task_state(task_id, state)
        return WorkerResult(task_id, state, result.get("message", ""))

    @staticmethod
    def _kill_process_tree(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            try:
                killed = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                        capture_output=True, check=False, timeout=10,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if killed.returncode != 0 and process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass
            except (OSError, subprocess.TimeoutExpired):
                if process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass
        else:
            try:
                process.kill()
            except OSError:
                pass

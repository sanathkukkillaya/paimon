"""Host-side cross-realm coordinator, HTTP peer transport, and transfer gating."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping
from urllib.parse import urlsplit
from uuid import uuid4

from celestia.approvals import APPROVED, EXECUTED, PENDING, FileApprovalStore
from celestia.cross_realm import (
    CrossRealmRegistry,
    CrossRealmTransfer,
    FileTransferStore,
    PeerRealm,
    RoutingDecision,
    parse_peer_tokens,
    redact_secrets,
    resolve_realm_route,
)
from celestia.ledger import COMPLETE, NEEDS_ATTENTION, WAITING_APPROVAL, FileLedger
from celestia.policy import RiskTier
from celestia.realm import PERSONAL, RealmConfig
from celestia.worker import CANCELED, FAILED, RUNNING, ApprovalResume, WorkerRequest, WorkerResult


PeerRequester = Callable[[str, str, dict, dict | None, float], tuple[int, dict]]


def _default_peer_requester(
    method: str,
    url: str,
    headers: dict,
    body: dict | None,
    timeout: float,
) -> tuple[int, dict]:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and host in {"127.0.0.1", "::1", "localhost"}
    ):
        raise ValueError("peer realm URL must use HTTPS (or loopback HTTP for local testing)")

    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req_headers = dict(headers)
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed_body = json.loads(raw) if raw.strip() else {}
            return int(resp.status), parsed_body if isinstance(parsed_body, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            parsed_body = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            parsed_body = {"error": raw.strip() or str(exc)}
        return int(exc.code), parsed_body if isinstance(parsed_body, dict) else {"error": str(exc)}


@dataclass(frozen=True)
class RemoteExecutionOutcome:
    ok: bool
    state: str
    target_realm: str
    remote_task_id: str
    message: str
    requires_transfer_approval: bool = False
    error: str = ""
    remote_approval_pending: bool = False


class CrossRealmCoordinator:
    """Trusted host coordinator for cross-realm routing and office->personal gating."""

    def __init__(
        self,
        registry: CrossRealmRegistry,
        *,
        transfer_store: FileTransferStore | None = None,
        peer_requester: PeerRequester | None = None,
        timeout_seconds: float = 120.0,
    ):
        self.registry = registry
        self.transfer_store = transfer_store
        self._request = peer_requester or _default_peer_requester
        self._timeout = float(timeout_seconds)

    @classmethod
    def from_realm_config(
        cls,
        realm_config: RealmConfig,
        *,
        data_dir: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        peer_tokens: Mapping[str, str] | None = None,
        peer_requester: PeerRequester | None = None,
        timeout_seconds: float = 120.0,
    ) -> "CrossRealmCoordinator":
        env_map = os.environ if env is None else env
        enabled_raw = str(env_map.get("PAIMON_CROSS_REALM_ENABLED") or "").strip().lower()
        coordinator_enabled: bool | None = None
        if enabled_raw in {"1", "true", "yes", "on"}:
            coordinator_enabled = True
        elif enabled_raw in {"0", "false", "no", "off"}:
            coordinator_enabled = False

        tokens = dict(parse_peer_tokens(env_map.get("PAIMON_PEER_TOKENS"), env=env_map))
        if peer_tokens:
            for k, v in peer_tokens.items():
                clean_k = str(k or "").strip().lower()
                clean_v = str(v or "").strip()
                if clean_k and clean_v:
                    tokens[clean_k] = clean_v

        registry = CrossRealmRegistry.from_realm_config(
            realm_config,
            peer_tokens=tokens,
            coordinator_enabled=coordinator_enabled,
        )
        resolved_data = Path(data_dir or realm_config.data_dir)
        transfer_store = FileTransferStore(resolved_data / "cross_realm_transfers.json")
        return cls(
            registry,
            transfer_store=transfer_store,
            peer_requester=peer_requester,
            timeout_seconds=timeout_seconds,
        )

    def secrets(self) -> tuple[str, ...]:
        return self.registry.all_secrets()

    def redact(self, text: str) -> str:
        return redact_secrets(text, self.secrets())

    def list_realms_payload(self, *, probe: bool = False) -> dict:
        peers_out: list[dict] = []
        for peer in self.registry.list_peers():
            entry = peer.to_public_dict()
            if probe:
                entry["reachable"], entry["status_detail"] = self._probe_peer(peer)
            peers_out.append(entry)
        return {
            "home_realm": self.registry.home_realm,
            "home_label": self.registry.home_label,
            "home_color": self.registry.home_color,
            "coordinator_enabled": self.registry.coordinator_enabled,
            "peers": peers_out,
        }

    def _probe_peer(self, peer: PeerRealm) -> tuple[bool, str]:
        if not peer.url:
            return False, "no URL configured"
        headers = {"Authorization": f"Bearer {peer.token}"} if peer.has_token else {}
        try:
            if peer.has_token:
                status, body = self._request("GET", f"{peer.url}/api/realm", headers, None, min(self._timeout, 10.0))
                if status == 200:
                    return True, "connected"
                if status == 401:
                    return False, "unauthorized (token rejected)"
                return False, self.redact(str(body.get("error") or f"HTTP {status}"))
            status, body = self._request("GET", f"{peer.url}/api/info", {}, None, min(self._timeout, 10.0))
            if status == 200:
                return True, "reachable (needs peer token)"
            return False, self.redact(str(body.get("error") or f"HTTP {status}"))
        except Exception as exc:  # noqa: BLE001
            return False, self.redact(str(exc) or exc.__class__.__name__)

    def resolve_route(
        self,
        *,
        target_realm: str | None = None,
        prompt: str = "",
        allow_auto_detect: bool = False,
    ) -> RoutingDecision:
        return resolve_realm_route(
            self.registry,
            target_realm=target_realm,
            prompt=prompt,
            allow_auto_detect=allow_auto_detect,
        )

    def requires_transfer_approval(self, source_realm: str) -> bool:
        """Office-sourced (or non-home peer) results moving into personal require explicit approval."""
        source = str(source_realm or "").strip().lower()
        if not source or source == self.registry.home_realm:
            return False
        peer = self.registry.get_peer(source)
        if peer is not None:
            return bool(peer.require_transfer_approval)
        return True

    def execute_on_peer(
        self,
        peer: PeerRealm,
        *,
        prompt: str,
        remote_task_id: str | None = None,
        allowed_tools: Iterable[str] | None = None,
    ) -> RemoteExecutionOutcome:
        """Submit a task to a peer realm over its authenticated API without sharing local memory."""
        clean_prompt = str(prompt or "").strip()
        if not clean_prompt:
            return RemoteExecutionOutcome(
                ok=False,
                state=FAILED,
                target_realm=peer.name,
                remote_task_id="",
                message="",
                error="prompt is required for peer delegation",
            )
        if not peer.url or not peer.has_token:
            return RemoteExecutionOutcome(
                ok=False,
                state=FAILED,
                target_realm=peer.name,
                remote_task_id="",
                message="",
                error=f"Peer realm '{peer.name}' is not connected with a URL and bearer token.",
            )

        rtid = str(remote_task_id or "").strip() or f"xrealm_{uuid4().hex[:12]}"
        payload: dict = {
            "task_id": rtid,
            "prompt": clean_prompt,
            "realm": peer.name,
            "metadata": {
                "delegated_from": self.registry.home_realm,
                "cross_realm": True,
            },
        }
        if allowed_tools is not None:
            payload["allowed_tools"] = [str(t) for t in allowed_tools]

        headers = {"Authorization": f"Bearer {peer.token}"}
        try:
            status, body = self._request(
                "POST",
                f"{peer.url}/api/tasks",
                headers,
                payload,
                self._timeout,
            )
        except Exception as exc:  # noqa: BLE001
            err = self.redact(str(exc) or exc.__class__.__name__)
            return RemoteExecutionOutcome(
                ok=False,
                state=FAILED,
                target_realm=peer.name,
                remote_task_id=rtid,
                message="",
                error=f"Could not reach '{peer.name}': {err}",
            )

        if status != 200:
            err = self.redact(str(body.get("error") or f"Peer '{peer.name}' returned HTTP {status}"))
            return RemoteExecutionOutcome(
                ok=False,
                state=FAILED,
                target_realm=peer.name,
                remote_task_id=rtid,
                message="",
                error=err,
            )

        task_info = body.get("task") if isinstance(body.get("task"), dict) else {}
        remote_state = str(task_info.get("state") or FAILED)
        raw_message = self.redact(str(task_info.get("message") or ""))
        if remote_state == WAITING_APPROVAL:
            return RemoteExecutionOutcome(
                ok=False,
                state=WAITING_APPROVAL,
                target_realm=peer.name,
                remote_task_id=rtid,
                message=raw_message,
                remote_approval_pending=True,
                error=(
                    f"Peer realm '{peer.name}' paused for tool approval on remote task {rtid}. "
                    f"Review and approve it inside the '{peer.name}' realm."
                ),
            )
        if remote_state != COMPLETE:
            return RemoteExecutionOutcome(
                ok=False,
                state=remote_state,
                target_realm=peer.name,
                remote_task_id=rtid,
                message=raw_message,
                error=raw_message or f"Peer realm '{peer.name}' ended with state '{remote_state}'.",
            )

        return RemoteExecutionOutcome(
            ok=True,
            state=COMPLETE,
            target_realm=peer.name,
            remote_task_id=rtid,
            message=raw_message,
            requires_transfer_approval=self.requires_transfer_approval(peer.name),
        )

    def stage_transfer_approval(
        self,
        *,
        ledger: FileLedger,
        approval_store: FileApprovalStore,
        task_id: str,
        source_realm: str,
        remote_task_id: str,
        payload: str,
        transfer_kind: str,
        summary: str,
        session_id: str | None = None,
    ) -> tuple[CrossRealmTransfer, str]:
        """Stage an office->personal transfer behind an explicit per-transfer ApprovalRequest."""
        if self.transfer_store is None:
            raise RuntimeError("transfer store is not configured")
        transfer = self.transfer_store.create(
            task_id=task_id,
            source_realm=source_realm,
            target_realm=self.registry.home_realm,
            remote_task_id=remote_task_id,
            transfer_kind=transfer_kind,
            summary=summary,
            payload=payload,
            session_id=session_id,
            secrets=self.secrets(),
        )
        approval = approval_store.create_pending(
            "cross_realm_transfer",
            {
                "transfer_id": transfer.id,
                "source_realm": transfer.source_realm,
                "target_realm": transfer.target_realm,
                "remote_task_id": transfer.remote_task_id,
                "transfer_kind": transfer.transfer_kind,
                "preview": transfer.preview,
            },
            RiskTier.APPROVAL_REQUIRED,
            summary=self.redact(summary),
            task_id=task_id,
        )
        self.transfer_store.attach_approval_id(transfer.id, approval.id)
        ledger.append_event(
            task_id,
            "cross_realm.transfer_staged",
            {
                "transfer_id": transfer.id,
                "approval_id": approval.id,
                "source_realm": transfer.source_realm,
                "target_realm": transfer.target_realm,
                "remote_task_id": transfer.remote_task_id,
                "transfer_kind": transfer.transfer_kind,
            },
        )
        updated = self.transfer_store.get(transfer.id) or transfer
        return updated, approval.id

    def handle_delegated_task(
        self,
        request: WorkerRequest,
        *,
        ledger: FileLedger,
        approval_store: FileApprovalStore,
        target_realm: str | None = None,
        allow_auto_detect: bool = False,
    ) -> WorkerResult:
        """Execute a delegated task on a peer realm without saving prompts/results in local memory."""
        session_id = str((request.metadata or {}).get("session_id") or "").strip() or None
        decision = self.resolve_route(
            target_realm=target_realm,
            prompt=request.prompt,
            allow_auto_detect=allow_auto_detect,
        )

        existing = ledger.get_task(request.task_id)
        if existing is None:
            title = self.redact(request.prompt).strip().splitlines()[0][:80] or "Cross-realm task"
            ledger.create_task(
                title,
                realm=self.registry.home_realm,
                client_key=request.idempotency_key,
                task_id=request.task_id,
            )

        if decision.status in {"ambiguous", "unpaired", "unknown", "forbidden"}:
            ledger.append_event(
                request.task_id,
                "cross_realm.routing_blocked",
                {
                    "status": decision.status,
                    "requested_realm": target_realm,
                    "candidates": list(decision.candidates),
                    "reason": decision.reason,
                },
            )
            ledger.set_task_state(request.task_id, COMPLETE, {"cross_realm_status": decision.status})
            return WorkerResult(request.task_id, COMPLETE, decision.question)

        if decision.status != "peer" or decision.peer is None:
            return WorkerResult(request.task_id, FAILED, "target realm resolved locally instead of peer")

        peer = decision.peer
        if not any(ev.type == "worker.input" for ev in ledger.list_events(request.task_id)):
            ledger.append_event(
                request.task_id,
                "worker.input",
                {
                    "session_id": session_id,
                    "target_realm": peer.name,
                    "cross_realm": True,
                },
            )
        ledger.append_event(
            request.task_id,
            "cross_realm.delegated",
            {
                "home_realm": self.registry.home_realm,
                "executing_realm": peer.name,
                "peer_label": peer.label,
            },
        )
        ledger.set_task_state(request.task_id, RUNNING, {"executing_realm": peer.name})

        outcome = self.execute_on_peer(
            peer,
            prompt=request.prompt,
            remote_task_id=f"{request.task_id}__{peer.name}",
            allowed_tools=request.allowed_tools,
        )
        ledger.append_event(
            request.task_id,
            "cross_realm.remote_outcome",
            {
                "executing_realm": peer.name,
                "remote_task_id": outcome.remote_task_id,
                "remote_state": outcome.state,
                "ok": outcome.ok,
            },
        )

        if not outcome.ok:
            ledger.append_event(
                request.task_id,
                "worker.failed",
                {
                    "error": outcome.error,
                    "executing_realm": peer.name,
                    "remote_task_id": outcome.remote_task_id,
                    "remote_state": outcome.state,
                },
            )
            ledger.set_task_state(request.task_id, FAILED, {"error": outcome.error, "executing_realm": peer.name})
            return WorkerResult(request.task_id, FAILED, outcome.error)

        if outcome.requires_transfer_approval:
            transfer, approval_id = self.stage_transfer_approval(
                ledger=ledger,
                approval_store=approval_store,
                task_id=request.task_id,
                source_realm=peer.name,
                remote_task_id=outcome.remote_task_id,
                payload=outcome.message,
                transfer_kind="session_result",
                summary=(
                    f"Import result from '{peer.label}' ({peer.name}) into "
                    f"'{self.registry.home_realm}' session"
                ),
                session_id=session_id,
            )
            waiting_msg = (
                f"WAITING_APPROVAL [{approval_id}]: {peer.label} ({peer.name}) finished "
                f"task {outcome.remote_task_id}. Approve transfer [{transfer.id}] to import the result "
                f"into your {self.registry.home_realm} realm."
            )
            return WorkerResult(request.task_id, WAITING_APPROVAL, waiting_msg)

        attributed = f"[{peer.label} ({peer.name})]\n{outcome.message}"
        ledger.append_event(
            request.task_id,
            "worker.completed",
            {
                "message": attributed,
                "executing_realm": peer.name,
                "remote_task_id": outcome.remote_task_id,
            },
        )
        ledger.set_task_state(request.task_id, COMPLETE, {"executing_realm": peer.name})
        return WorkerResult(request.task_id, COMPLETE, attributed)

    def resolve_transfer_decision(
        self,
        resume: ApprovalResume,
        *,
        ledger: FileLedger,
        approval_store: FileApprovalStore,
        memory=None,
    ) -> WorkerResult:
        """Trusted host handler for approving or rejecting an office->personal transfer."""
        request = approval_store.get(resume.approval_id)
        if request is None or request.task_id != resume.task_id:
            return WorkerResult(resume.task_id, FAILED, "approval does not belong to this task")

        transfer_id = str((request.args or {}).get("transfer_id") or "").strip()
        transfer = self.transfer_store.get(transfer_id) if (self.transfer_store and transfer_id) else None

        if not resume.approved:
            ok, message = approval_store.reject(resume.approval_id)
            if not ok:
                return WorkerResult(resume.task_id, FAILED, message)
            if transfer is not None and self.transfer_store is not None:
                self.transfer_store.mark_rejected(transfer.id)
            ledger.append_event(
                resume.task_id,
                "cross_realm.transfer_rejected",
                {
                    "approval_id": resume.approval_id,
                    "transfer_id": transfer_id,
                    "source_realm": transfer.source_realm if transfer else "",
                },
            )
            ledger.set_task_state(resume.task_id, CANCELED, {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, CANCELED, "Cross-realm transfer rejected and discarded.")

        if request.status == PENDING:
            ok, message = approval_store.approve(resume.approval_id)
            if not ok:
                if "expired" in message.lower():
                    approval_store.reject(resume.approval_id)
                    if transfer is not None and self.transfer_store is not None:
                        from celestia.cross_realm import TRANSFER_EXPIRED

                        self.transfer_store.mark_rejected(transfer.id, status=TRANSFER_EXPIRED)
                    ledger.append_event(
                        resume.task_id,
                        "worker.approval_failed",
                        {"approval_id": resume.approval_id, "message": message},
                    )
                    ledger.set_task_state(resume.task_id, FAILED, {"approval_id": resume.approval_id, "error": message})
                return WorkerResult(resume.task_id, FAILED, message)
            request = approval_store.get(resume.approval_id)

        if request is None or request.status == EXECUTED:
            detail = "The cross-realm transfer already ran; task needs attention."
            ledger.set_task_state(resume.task_id, NEEDS_ATTENTION, {"approval_id": resume.approval_id})
            ledger.append_event(resume.task_id, "worker.needs_attention", {"approval_id": resume.approval_id})
            return WorkerResult(resume.task_id, NEEDS_ATTENTION, detail)
        if request.status != APPROVED:
            return WorkerResult(resume.task_id, FAILED, f"approval is {request.status}, not approved")

        ok, _, consume_msg = approval_store.consume_approved(
            resume.approval_id,
            "cross_realm_transfer",
            dict(request.args),
        )
        if not ok:
            ledger.append_event(
                resume.task_id,
                "worker.approval_failed",
                {"approval_id": resume.approval_id, "message": consume_msg},
            )
            ledger.set_task_state(resume.task_id, FAILED, {"approval_id": resume.approval_id, "error": consume_msg})
            return WorkerResult(resume.task_id, FAILED, consume_msg)

        if transfer is None or self.transfer_store is None:
            detail = "Staged cross-realm transfer payload is missing; task needs attention."
            ledger.set_task_state(resume.task_id, NEEDS_ATTENTION, {"approval_id": resume.approval_id, "error": detail})
            ledger.append_event(resume.task_id, "worker.needs_attention", {"approval_id": resume.approval_id, "error": detail})
            return WorkerResult(resume.task_id, NEEDS_ATTENTION, detail)

        approved_transfer = self.transfer_store.mark_approved(transfer.id)
        if approved_transfer is None:
            detail = "Staged cross-realm transfer was already decided; task needs attention."
            ledger.set_task_state(resume.task_id, NEEDS_ATTENTION, {"approval_id": resume.approval_id, "error": detail})
            ledger.append_event(resume.task_id, "worker.needs_attention", {"approval_id": resume.approval_id, "error": detail})
            return WorkerResult(resume.task_id, NEEDS_ATTENTION, detail)

        source_label = approved_transfer.source_realm
        peer = self.registry.get_peer(approved_transfer.source_realm)
        if peer is not None:
            source_label = f"{peer.label} ({peer.name})"

        clean_payload = self.redact(approved_transfer.payload)
        attributed_answer = f"[{source_label}]\n{clean_payload}"
        ledger.append_event(
            resume.task_id,
            "cross_realm.transfer_approved",
            {
                "approval_id": resume.approval_id,
                "transfer_id": approved_transfer.id,
                "source_realm": approved_transfer.source_realm,
                "target_realm": approved_transfer.target_realm,
                "remote_task_id": approved_transfer.remote_task_id,
                "transfer_kind": approved_transfer.transfer_kind,
            },
        )

        # If this was a top-level delegated chat task (session_result), write the
        # explicitly approved transfer into the personal chat session once.
        if approved_transfer.transfer_kind == "session_result":
            events = ledger.list_events(resume.task_id)
            worker_input = next((ev.payload for ev in events if ev.type == "worker.input"), {})
            session_id = approved_transfer.session_id or (
                str(worker_input.get("session_id") or "").strip() or None
            )
            if memory is not None and session_id is not None:
                task_obj = ledger.get_task(resume.task_id)
                prompt_label = (
                    f"[Delegated to {source_label}] "
                    f"{task_obj.title if task_obj else 'Cross-realm request'}"
                )
                memory.add("user", prompt_label, session_id=session_id, task_id=resume.task_id)
                memory.add("assistant", attributed_answer, session_id=session_id, task_id=resume.task_id)
            ledger.append_event(
                resume.task_id,
                "worker.completed",
                {
                    "message": attributed_answer,
                    "executing_realm": approved_transfer.source_realm,
                    "remote_task_id": approved_transfer.remote_task_id,
                },
            )
            ledger.set_task_state(
                resume.task_id,
                COMPLETE,
                {
                    "approval_id": resume.approval_id,
                    "executing_realm": approved_transfer.source_realm,
                },
            )
            return WorkerResult(resume.task_id, COMPLETE, attributed_answer)

        # Tool-level transfer approval: record as worker.approved_tool_result so
        # the caller (PaimonWorkerAdapter) can feed it back to the LLM turn.
        ledger.append_event(
            resume.task_id,
            "worker.approved_tool_result",
            {
                "approval_id": resume.approval_id,
                "tool": "ask_realm",
                "args": {
                    "target_realm": approved_transfer.source_realm,
                    "transfer_id": approved_transfer.id,
                },
                "result": attributed_answer,
            },
        )
        return WorkerResult(resume.task_id, COMPLETE, attributed_answer)

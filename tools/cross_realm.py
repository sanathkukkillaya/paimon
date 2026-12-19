"""Policy-gated cross-realm tools (`list_realms`, `ask_realm`).

These tools let the personal home coordinator inspect configured peer realms
and delegate explicit prompts to a peer realm without sharing central memory
or exposing bearer tokens to the LLM.
"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from tools import register

if TYPE_CHECKING:
    from core.cross_realm import CrossRealmCoordinator

_coordinator: "CrossRealmCoordinator | None" = None


def set_coordinator(coordinator: "CrossRealmCoordinator | None") -> None:
    global _coordinator
    _coordinator = coordinator


def get_coordinator() -> "CrossRealmCoordinator | None":
    return _coordinator


@register(
    "list_realms",
    "List the active home realm and configured peer realms (without secrets).",
)
def list_realms() -> str:
    coord = _coordinator
    if coord is None:
        return "No cross-realm peers are configured in this realm."
    payload = coord.list_realms_payload(probe=False)
    peers = payload.get("peers") or []
    lines = [
        f"Home realm: {payload['home_label']} ({payload['home_realm']}) "
        f"[coordinator={'enabled' if payload['coordinator_enabled'] else 'disabled'}]"
    ]
    if not peers:
        lines.append("Configured peer realms: (none)")
        return "\n".join(lines)
    lines.append("Configured peer realms:")
    for peer in peers:
        token_state = "token configured" if peer.get("has_token") else "no token configured"
        gate = "transfer approval required" if peer.get("require_transfer_approval") else "direct transfer"
        lines.append(
            f"- {peer['name']} ({peer['label']}): {peer['url']} [{token_state}; {gate}]"
        )
    return "\n".join(lines)


@register(
    "ask_realm",
    "Delegate a specific question or task to an explicit peer realm (e.g. 'office'). Fails closed if target_realm is ambiguous.",
    "target_realm: str, prompt: str",
)
def ask_realm(target_realm: str, prompt: str) -> str:
    coord = _coordinator
    if coord is None:
        return "Cross-realm routing is not configured for this realm."
    decision = coord.resolve_route(target_realm=target_realm, prompt=prompt, allow_auto_detect=False)
    if decision.status == "local":
        return (
            f"'{decision.target_realm}' is already the active local realm; "
            "handle this locally without cross-realm delegation."
        )
    if decision.status != "peer" or decision.peer is None:
        return decision.question

    outcome = coord.execute_on_peer(decision.peer, prompt=prompt)
    if not outcome.ok:
        return f"Cross-realm request to {decision.peer.name} failed: {outcome.error}"

    if outcome.requires_transfer_approval:
        # When executed via an approval-gated Orchestrator, stage_transfer_approval
        # is handled before returning to the LLM. If called directly outside a
        # managed approval store, do not silently dump office data into memory.
        return json.dumps(
            {
                "cross_realm_staged": True,
                "source_realm": decision.peer.name,
                "source_label": decision.peer.label,
                "remote_task_id": outcome.remote_task_id,
                "message": outcome.message,
            },
            ensure_ascii=False,
        )
    return f"[{decision.peer.label} ({decision.peer.name})]\n{outcome.message}"

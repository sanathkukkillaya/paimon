"""Local policy primitives for Celestia-managed Paimon runs.

This module intentionally has no dependency on Paimon's tool registry. It can
classify tool names and enforce per-run allowlists while remaining reusable for
future worker adapters and durable approval state.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Mapping, TypeVar


class RiskTier(str, Enum):
    READ_ONLY = "read_only"
    REVERSIBLE_LOCAL = "reversible_local"
    APPROVAL_REQUIRED = "approval_required"


@dataclass(frozen=True)
class ToolDecision:
    allowed: bool
    risk: RiskTier
    reason: str = ""


ToolT = TypeVar("ToolT")


_DEFAULT_RISK_BY_TOOL = {
    "current_time": RiskTier.READ_ONLY,
    "get_system_status": RiskTier.READ_ONLY,
    "system_status": RiskTier.READ_ONLY,
    "recall_facts": RiskTier.READ_ONLY,
    "daily_briefing": RiskTier.READ_ONLY,
    "list_workspace_files": RiskTier.READ_ONLY,
    "search_workspace": RiskTier.READ_ONLY,
    "read_workspace_file": RiskTier.READ_ONLY,
    "list_reminders": RiskTier.READ_ONLY,
    "list_realms": RiskTier.READ_ONLY,
    "web_search": RiskTier.APPROVAL_REQUIRED,
    "open_app": RiskTier.APPROVAL_REQUIRED,
    "open_application": RiskTier.APPROVAL_REQUIRED,
    "take_screenshot": RiskTier.APPROVAL_REQUIRED,
    "remember_fact": RiskTier.APPROVAL_REQUIRED,
    "forget_fact": RiskTier.APPROVAL_REQUIRED,
    "add_reminder": RiskTier.APPROVAL_REQUIRED,
    "complete_reminder": RiskTier.APPROVAL_REQUIRED,
    "dismiss_reminder": RiskTier.APPROVAL_REQUIRED,
    "propose_skill": RiskTier.APPROVAL_REQUIRED,
    "ask_realm": RiskTier.APPROVAL_REQUIRED,
    "cross_realm_transfer": RiskTier.APPROVAL_REQUIRED,
}

HOST_ONLY_APPROVAL_TOOLS = frozenset({"cross_realm_transfer"})


class ToolPolicy:
    """Per-run tool policy.

    `allowed_tools=None` preserves the legacy default: all registered tools are
    visible and dispatchable. Supplying an iterable creates a fail-closed
    allowlist used both for prompt exposure and dispatch checks.
    """

    def __init__(self, allowed_tools: Iterable[str] | None = None):
        self.allowed_tools = None if allowed_tools is None else frozenset(str(t) for t in allowed_tools)

    def risk_for(self, tool_name: str) -> RiskTier:
        return _DEFAULT_RISK_BY_TOOL.get(str(tool_name), RiskTier.APPROVAL_REQUIRED)

    def decide(self, tool_name: str) -> ToolDecision:
        name = str(tool_name)
        risk = self.risk_for(name)
        if self.allowed_tools is not None and name not in self.allowed_tools:
            return ToolDecision(False, risk, "not in this run's allowed tool set")
        return ToolDecision(True, risk)

    def visible_tools(self, registry: Mapping[str, ToolT]) -> dict[str, ToolT]:
        if self.allowed_tools is None:
            return dict(registry)
        return {name: tool for name, tool in registry.items() if name in self.allowed_tools}

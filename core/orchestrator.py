"""The orchestrator: think -> act -> observe loop. No LangChain, no frameworks.

The LLM replies in JSON, either asking for a tool or giving a final answer.
We run the tool, feed the result back, and repeat until a final answer or
MAX_TOOL_STEPS. Plain-text replies are accepted as final answers, because
small local models don't always obey the format.

Accepted tool-call shapes (merged from all four PAIMON lineages):
    {"action": "tool", "tool": "<name>", "args": {...}}        (Claude style)
    {"tool": "<name>", "parameters": {...}}                    (Antigravity style)
    {"tool": "<name>", "args": {...}}                          (Codex style)
Final-answer shape:
    {"action": "final", "answer": "<reply>"}                   (Claude style)
"""
from __future__ import annotations

import json
from typing import Callable, Iterable

from celestia.approvals import FileApprovalStore
from celestia.ledger import FileLedger
from celestia.policy import HOST_ONLY_APPROVAL_TOOLS, RiskTier, ToolPolicy
from tools import REGISTRY

from . import config, persona, skills
from .llm import LLMManager
from .memory import Memory

SYSTEM_TEMPLATE = """<<PERSONA_INTRO>>
<<PERSONALITY>>
<<CREATOR_RULE>>

To use a tool, reply with ONLY this JSON:
{"action": "tool", "tool": "<tool name>", "args": {<arguments>}}

When you are ready to answer, reply with ONLY this JSON:
{"action": "final", "answer": "<your reply>"}

Rules:
- Use a tool only when it is genuinely needed (live info, PC actions, remembering facts). Otherwise just answer.
- Call one tool at a time, then wait for its TOOL_RESULT.
- Never invent tool results. If a tool fails, say so plainly.
- Only use the tools listed below. Plain-text replies are also accepted as final answers.

Tools:
<<TOOLS>>

<<SKILLS>>

Known facts about your creator:
<<FACTS>>
"""

OnTool = Callable[[str, dict, str], None]
Confirm = Callable[[str], bool]
StatusCallback = Callable[[str], None]
StreamCallback = Callable[[str], None]


def extract_json(text: str) -> dict | None:
    """Return the first valid JSON object found in text (handles code fences/chatter)."""
    start = text.find("{")
    while start != -1:
        depth, in_str, escaped = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(text[start:i + 1])
                        if isinstance(parsed, dict):
                            return parsed
                    except json.JSONDecodeError:
                        pass
                    break
        start = text.find("{", start + 1)
    return None


_KNOWN_ACTIONS = {"final", "tool", "call_tool", "use_tool", "answer", "respond"}
_ARG_KEYS = ("args", "parameters", "arguments")
_RESERVED_KEYS = {"action", "tool", "name", "tool_name", "answer", "response", *_ARG_KEYS}


def _tool_name(data: dict) -> str | None:
    name = data.get("tool") or data.get("name") or data.get("tool_name")
    if not name:
        # Some models put the tool name in "action": {"action": "remember_fact", ...}
        action = data.get("action")
        if isinstance(action, str) and action.lower() not in _KNOWN_ACTIONS and action in REGISTRY:
            name = action
    return str(name) if name else None


def _tool_args(data: dict) -> dict:
    for key in _ARG_KEYS:
        args = data.get(key)
        if isinstance(args, dict):
            return args
    # Fallback: treat unreserved top-level keys as arguments.
    return {k: v for k, v in data.items() if k not in _RESERVED_KEYS}


class Orchestrator:
    def __init__(
        self,
        llm: LLMManager | None = None,
        memory: Memory | None = None,
        tool_policy: ToolPolicy | None = None,
        allowed_tools: Iterable[str] | None = None,
        approval_store: FileApprovalStore | None = None,
        ledger: FileLedger | None = None,
        coordinator=None,
    ):
        # Claude-lineage compat: Orchestrator(memory) passes a Memory as first arg.
        if llm is not None and memory is None and isinstance(llm, Memory):
            llm, memory = None, llm
        self.llm = llm or LLMManager()
        self.memory = memory if memory is not None else Memory()
        self.tool_policy = tool_policy or ToolPolicy(allowed_tools)
        self.approval_store = approval_store
        self.ledger = ledger
        self.coordinator = coordinator
        # Phase 8: discover drop-in skills under skills/.
        try:
            skills.load_skills()
        except Exception:
            pass
        # Let tools (e.g. remember_fact, workspace, reminders, skill proposals, cross-realm) share runtime dependencies.
        try:
            from tools import cross_realm as cross_realm_tools, notes, reminders as reminder_tools, skills as skill_tools, workspace

            notes.set_memory(self.memory)
            workspace.set_memory(self.memory)
            reminder_tools.set_memory(self.memory)
            skill_tools.set_memory(self.memory)
            if self.coordinator is not None:
                cross_realm_tools.set_coordinator(self.coordinator)
        except Exception:
            pass

    # ---------- prompt ----------
    def _policy_for(self, allowed_tools: Iterable[str] | None = None) -> ToolPolicy:
        return self.tool_policy if allowed_tools is None else ToolPolicy(allowed_tools)

    def _system_prompt(self, allowed_tools: Iterable[str] | None = None) -> str:
        tool_policy = self._policy_for(allowed_tools)
        visible_tools = {
            name: tool
            for name, tool in tool_policy.visible_tools(REGISTRY).items()
            if name not in HOST_ONLY_APPROVAL_TOOLS
        }
        tools = "\n".join(
            f"- {t.name}({t.args}): {t.description}" for t in visible_tools.values()
        ) or "- (none)"
        facts = "\n".join(f"- {f}" for f in (self.memory.facts() if self.memory else [])) or "- (none yet)"
        skill_text = skills.skill_instructions()
        return (
            SYSTEM_TEMPLATE
            .replace("<<PERSONA_INTRO>>", persona.persona_intro())
            .replace("<<PERSONALITY>>", persona.personality())
            .replace("<<CREATOR_RULE>>", persona.creator_rule())
            .replace("<<CREATOR>>", persona.creator_name())
            .replace("<<TOOLS>>", tools)
            .replace("<<SKILLS>>", skill_text or "No additional skills.")
            .replace("<<FACTS>>", facts)
        )

    # ---------- tools ----------
    def _run_tool(
        self,
        name,
        args,
        confirm: Confirm | None,
        allowed_tools: Iterable[str] | None = None,
        task_id: str | None = None,
    ) -> str:
        if str(name) in HOST_ONLY_APPROVAL_TOOLS:
            return f"Tool '{name}' is host-managed and cannot be called directly."
        tool = REGISTRY.get(str(name))
        if tool is None:
            return f"Unknown tool '{name}'. Available: {', '.join(REGISTRY)}"
        decision = self._policy_for(allowed_tools).decide(str(name))
        if not decision.allowed:
            return f"Tool '{name}' is not allowed in this run: {decision.reason}."
        if not isinstance(args, dict):
            return "Tool args must be a JSON object."
        if str(name) == "ask_realm" and self.coordinator is not None:
            decision_route = self.coordinator.resolve_route(
                target_realm=args.get("target_realm"),
                prompt=str(args.get("prompt") or ""),
                allow_auto_detect=False,
            )
            if decision_route.status in {"ambiguous", "unpaired", "unknown", "forbidden"}:
                return decision_route.question
            if decision_route.status == "local":
                return (
                    f"'{decision_route.target_realm}' is already the active local realm; "
                    "answer locally without cross-realm delegation."
                )
        if self.approval_store is not None and decision.risk == RiskTier.APPROVAL_REQUIRED:
            request = self.approval_store.create_pending(
                str(name),
                args,
                decision.risk,
                summary=f"run {name}({args})",
                task_id=task_id,
            )
            return (
                f"WAITING_APPROVAL [{request.id}]: {request.summary}. "
                "The tool was not executed."
            )
        return self._execute_tool(tool, str(name), args, confirm)

    def _execute_tool(self, tool, name: str, args: dict, confirm: Confirm | None) -> str:
        if tool.confirm and not (confirm and confirm(f"run {name}({args})")):
            return "The user declined this action."
        try:
            return str(tool.fn(**args))
        except TypeError as exc:
            return f"Bad arguments for {name}: {exc}"
        except Exception as exc:  # noqa: BLE001 - tool failures are reported, not raised
            return f"{name} failed: {exc}"

    def execute_approved_tool(
        self,
        approval_id: str,
        tool_name: str | None = None,
        args: dict | None = None,
        confirm: Confirm | None = None,
        allowed_tools: Iterable[str] | None = None,
    ) -> str:
        """Trusted host-only execution of an approved exact tool call.

        This method is deliberately not part of `tools.REGISTRY`, so the model
        cannot approve or resume its own pending call.
        """
        return self.execute_approved_tool_checked(
            approval_id, tool_name=tool_name, args=args, confirm=confirm, allowed_tools=allowed_tools,
        )[0]

    def execute_approved_tool_checked(
        self,
        approval_id: str,
        tool_name: str | None = None,
        args: dict | None = None,
        confirm: Confirm | None = None,
        allowed_tools: Iterable[str] | None = None,
    ) -> tuple[str, bool]:
        """Return `(result, consumed_by_this_call)` for exactly-once callers."""
        if self.approval_store is None:
            return "No approval store is configured.", False
        request = self.approval_store.get(approval_id)
        if request is None:
            return f"No approval request found for id: {approval_id}", False

        name = str(tool_name or request.tool)
        call_args = dict(request.args if args is None else args)
        tool = REGISTRY.get(name)
        if tool is None:
            return f"Unknown tool '{name}'. Available: {', '.join(REGISTRY)}", False

        decision = self._policy_for(allowed_tools).decide(name)
        if not decision.allowed:
            return f"Tool '{name}' is not allowed in this run: {decision.reason}.", False
        if not isinstance(call_args, dict):
            return "Tool args must be a JSON object.", False

        ok, _, message = self.approval_store.consume_approved(approval_id, name, call_args)
        if not ok:
            return message, False
        return self._execute_tool(tool, name, call_args, confirm), True

    @staticmethod
    def _format_tool_status(tool_name: str, tool_params: dict) -> str:
        """Concise user-facing status string for an active tool call."""
        p = tool_params or {}
        status_map = {
            "web_search": f"searching the web for '{p.get('query', '')}'...",
            "get_system_status": "checking system status...",
            "system_status": "checking system status...",
            "take_screenshot": "capturing screenshot...",
            "open_app": f"opening '{p.get('name', p.get('app_name', ''))}'...",
            "open_application": f"opening '{p.get('name', p.get('app_name', ''))}'...",
            "remember_fact": "proposing a memory update...",
            "daily_briefing": "building your daily briefing...",
            "current_time": "checking the clock...",
            "list_workspace_files": "listing scoped workspace files...",
            "search_workspace": f"searching workspace for '{p.get('query', '')}'...",
            "read_workspace_file": f"reading '{p.get('path', '')}'...",
            "list_reminders": "checking reminders...",
            "add_reminder": f"scheduling reminder '{p.get('title', '')}'...",
            "complete_reminder": "completing reminder...",
            "dismiss_reminder": "dismissing reminder...",
            "propose_skill": f"proposing candidate skill '{p.get('name', '')}'...",
            "list_realms": "checking configured realms...",
            "ask_realm": f"asking '{p.get('target_realm', 'peer')}' realm...",
        }
        return status_map.get(tool_name, f"running tool '{tool_name}'...")

    # ---------- LLM plumbing ----------
    def _collect_response(self, messages, stream_callback: StreamCallback | None) -> tuple[str, bool]:
        """Call the LLM; optionally stream text via stream_callback.

        Buffers the start of the output; suppresses streaming while it looks
        like a tool-call JSON block or an error, so raw tool JSON isn't shown.
        """
        if stream_callback is None:
            return self.llm.get_response(messages), False

        full_chunks: list[str] = []
        prefix_buffer: list[str] = []
        streaming_started = False
        suppress_stream = False

        for chunk in self.llm.stream_response(messages):
            full_chunks.append(chunk)

            if streaming_started:
                stream_callback(chunk)
                continue
            if suppress_stream:
                continue

            prefix_buffer.append(chunk)
            joined = "".join(prefix_buffer)
            stripped = joined.lstrip()
            if not stripped:
                continue

            if stripped.startswith(("{", "`")) or joined.startswith("Error:"):
                suppress_stream = True
            else:
                streaming_started = True
                stream_callback(joined)

        return "".join(full_chunks).strip(), streaming_started

    # ---------- main loop ----------
    def _run_turn(
        self,
        working: list[dict],
        on_tool: OnTool | None,
        confirm: Confirm | None,
        status_callback: StatusCallback | None,
        stream_callback: StreamCallback | None,
        allowed_tools: Iterable[str] | None = None,
        task_id: str | None = None,
        stop_on_approval: bool = False,
    ) -> str:
        retried = False

        def report_progress(status: str, stage: str, tool_name: str | None = None) -> None:
            if status_callback:
                status_callback(status)
            if task_id and self.ledger is not None:
                payload = {"stage": stage}
                if tool_name:
                    payload["tool"] = tool_name
                try:
                    self.ledger.append_event(task_id, "worker.progress", payload)
                except (OSError, ValueError):
                    # Progress must never prevent the actual turn from running.
                    pass

        for _ in range(config.MAX_TOOL_STEPS + 1):
            report_progress("thinking...", "thinking")
            raw, streaming_started = self._collect_response(working, stream_callback)

            if raw.startswith("Error:"):
                return raw

            data = extract_json(raw)

            # Malformed JSON attempt: retry once with a corrective nudge.
            if data is None and ("\"action\"" in raw or "\"tool\"" in raw or raw.lstrip().startswith("{")) and not retried:
                retried = True
                working += [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": "That was not valid JSON. Reply with ONLY the JSON object."},
                ]
                continue

            # Final answer?
            if data is None:
                if stream_callback and not streaming_started and raw:
                    stream_callback(raw)
                return raw.strip()
            if data.get("action") == "final":
                answer = str(data.get("answer", data.get("response", ""))).strip()
                if stream_callback and not streaming_started and answer:
                    stream_callback(answer)
                return answer or raw.strip()

            # Tool call?
            action = data.get("action", "tool")
            name = _tool_name(data)
            if name and action != "final":
                args = _tool_args(data)
                report_progress(self._format_tool_status(name, args), "tool", name)
                result = self._run_tool(name, args, confirm, allowed_tools=allowed_tools, task_id=task_id)
                if on_tool:
                    on_tool(name, args, result)
                if stop_on_approval and result.startswith("WAITING_APPROVAL ["):
                    return result
                report_progress(f"{name} finished; summarizing result...", "summarizing", name)
                working += [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"TOOL_RESULT [{name}]: {result}\nContinue. Reply with JSON only."},
                ]
                continue

            # Unknown action value / JSON without tool -> treat as final text.
            if stream_callback and not streaming_started and raw:
                stream_callback(raw)
            return raw.strip()

        return "I ran out of steps before finishing that. Try a narrower request."

    # ---------- public API ----------
    def respond(
        self,
        user_input: str,
        on_tool: OnTool | None = None,
        confirm: Confirm | None = None,
        status_callback: StatusCallback | None = None,
        stream_callback: StreamCallback | None = None,
        allowed_tools: Iterable[str] | None = None,
        task_id: str | None = None,
        stop_on_approval: bool = False,
    ) -> str:
        """One conversation turn using persistent memory (Phase 7)."""
        if self.memory:
            self.memory.add("user", user_input)
        history = self.memory.messages() if self.memory else [{"role": "user", "content": user_input}]
        working = [{"role": "system", "content": self._system_prompt(allowed_tools=allowed_tools)}] + history

        answer = (
            self._run_turn(
                working,
                on_tool,
                confirm,
                status_callback,
                stream_callback,
                allowed_tools=allowed_tools,
                task_id=task_id,
                stop_on_approval=stop_on_approval,
            )
            or "(no response)"
        )
        if self.memory:
            self.memory.add("assistant", answer)
        return answer

    def execute_turn(
        self,
        conversation_history: list[dict],
        status_callback: StatusCallback | None = None,
        stream_callback: StreamCallback | None = None,
        confirm: Confirm | None = None,
        allowed_tools: Iterable[str] | None = None,
        task_id: str | None = None,
        stop_on_approval: bool = False,
    ) -> str:
        """Stateless turn on a caller-managed history (Antigravity-compatible).

        Does NOT read or write persistent memory; the caller owns `conversation_history`.
        """
        messages = list(conversation_history)
        system_prompt = self._system_prompt(allowed_tools=allowed_tools)

        system_msg_idx = next((i for i, m in enumerate(messages) if m.get("role") == "system"), -1)
        if system_msg_idx != -1:
            messages[system_msg_idx] = {
                "role": "system",
                "content": str(messages[system_msg_idx].get("content", "")) + "\n\n" + system_prompt,
            }
        else:
            messages.insert(0, {"role": "system", "content": system_prompt})

        return self._run_turn(
            messages,
            None,
            confirm,
            status_callback,
            stream_callback,
            allowed_tools=allowed_tools,
            task_id=task_id,
            stop_on_approval=stop_on_approval,
        )

    # Claude-repo compatibility: `handle` was Codex's entry; keep alias.
    def handle(
        self,
        user_input: str,
        history: list[dict] | None = None,
        allowed_tools: Iterable[str] | None = None,
        task_id: str | None = None,
    ) -> str:
        working = [{"role": "system", "content": self._system_prompt(allowed_tools=allowed_tools)}]
        if history:
            working.extend(history)
        working.append({"role": "user", "content": user_input})
        return self._run_turn(working, None, None, None, None, allowed_tools=allowed_tools, task_id=task_id)

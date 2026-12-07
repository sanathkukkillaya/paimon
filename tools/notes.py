"""Durable memory tools (Phase 7/8)."""
from core.memory import Memory
from tools import register

# Orchestrator points this at its Memory instance; default = shared data dir.
_memory: Memory | None = None


def set_memory(memory: Memory | None) -> None:
    global _memory
    _memory = memory


def _mem() -> Memory:
    return _memory or Memory()


@register("remember_fact", "Propose a durable fact about the user for human review before it is remembered.", "text: str")
def remember_fact(text: str) -> str:
    text = str(text).strip()
    if not text:
        return "Nothing to remember."
    proposal = _mem().propose_fact(text, action="remember", source="assistant_tool")
    return (
        f"Proposed memory fact [{proposal['id']}]: {text}\n"
        "It will not be remembered until the creator approves it."
    )


@register("recall_facts", "List durable facts remembered about the user.")
def recall_facts() -> str:
    facts = _mem().facts()
    if not facts:
        return "No facts remembered yet."
    return "\n".join(f"- {f}" for f in facts)


@register("forget_fact", "Propose removing a remembered fact for human review.", "text: str")
def forget_fact(text: str) -> str:
    text = str(text).strip()
    if not text:
        return "Nothing to forget."
    if text not in _mem().facts():
        return f"No such fact remembered: {text}"
    proposal = _mem().propose_fact(text, action="forget", source="assistant_tool")
    return (
        f"Proposed forgetting fact [{proposal['id']}]: {text}\n"
        "It will not be removed until the creator approves it."
    )

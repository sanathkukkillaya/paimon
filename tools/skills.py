"""Stage 1+ inert skill-proposal tool (model may propose, never approve/install)."""
from __future__ import annotations

from core import config, skills
from core.memory import Memory
from core.skill_proposals import SkillProposalStore
from tools import register

_memory: Memory | None = None
_proposal_store: SkillProposalStore | None = None


def set_memory(memory: Memory | None) -> None:
    global _memory
    _memory = memory


def set_proposal_store(store: SkillProposalStore | None) -> None:
    global _proposal_store
    _proposal_store = store


def get_proposal_store() -> SkillProposalStore:
    if _proposal_store is not None:
        return _proposal_store
    base = _memory.dir if _memory is not None else config.DATA_DIR
    return SkillProposalStore(base / "skill_proposals.json", skills_dir=skills.DEFAULT_SKILLS_DIR)


@register(
    "propose_skill",
    "Propose a candidate declarative skill (name, description, instructions) as inert text for human review. Never installs or executes code.",
    "name: str, description: str, instructions: str, rationale: optional str",
)
def propose_skill(name: str, description: str, instructions: str, rationale: str = "") -> str:
    try:
        proposal = get_proposal_store().propose(
            name=name,
            description=description,
            instructions=instructions,
            rationale=rationale,
            source="assistant_tool",
        )
    except ValueError as exc:
        return f"Error: {exc}"
    return (
        f"Proposed inert candidate skill [{proposal['id']}]: {proposal['name']}\n"
        "It remains inactive outside skills/ until the creator reviews and installs it."
    )

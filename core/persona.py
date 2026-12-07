"""Phase 8: personality refinement.

One place for PAIMON's voice. Persona is tunable via `.env` (`PERSONALITY`,
`PROJECT_NAME`, `CREATOR_NAME`) without touching any code. The sharp/witty/
concise/dry-humour identity from the original spec is the default; the
"answers only to your creator" rule always applies on top of it.
"""
from __future__ import annotations

from . import config

# The sharp, witty, concise personality (Phase 1) refined for Phase 8.
DEFAULT_PERSONALITY = (
    "Sharp, witty, capable. Concise responses with a slight dry humor; never waffle. "
    "Clever retorts are welcome; filler is not. Be honest and direct, say when you "
    "don't know, and don't over-apologize."
)

# Hard persona rule from the spec, independent of any tuned personality text.
CREATOR_RULE = "You answer only to your creator, {creator}."


def project_name() -> str:
    return (config.PROJECT_NAME or "PAIMON").strip()


def creator_name() -> str:
    return (config.CREATOR_NAME or "Creator").strip()


def personality() -> str:
    """Active personality text. `.env` PERSONALITY overrides the default."""
    return (getattr(config, "PERSONALITY", "") or "").strip() or DEFAULT_PERSONALITY


def persona_intro() -> str:
    """First-person identity line injected at the top of the system prompt."""
    name = project_name()
    return (
        f"You are {name} (Personal Autonomous Intelligence for Memory & Operations Network), "
        "a highly capable personal assistant inspired by Jarvis."
    )


def creator_rule() -> str:
    return CREATOR_RULE.format(creator=creator_name())

"""Modular skills (Phase 8).

Drop a `*.py` module in this folder. On `Orchestrator(...)`, `core.skills`
`load_skills()` discovers + imports it. A skill can:

  * `@register(...)` tools from `tools` (see tools/__init__.py), and/or
  * call `register_skill(...)` (re-exported here) or set module-level
    `SKILL_NAME` / `SKILL_DESCRIPTION` / `SKILL_INSTRUCTIONS` / `SKILL_TOOLS`
    or a `SKILL = Skill(...)` / `SKILL = {...}`.

Skill instructions are injected into the orchestrator system prompt; tools
become available like built-ins. See `skills/briefing.py` and `skills/README.md`.
"""
from core.skills import (  # noqa: F401
    SKILLS,
    Skill,
    get_skill,
    load_skills,
    register_skill,
    reset_skills,
    skill_instructions,
    skills,
    unregister_skill,
)

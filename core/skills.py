"""Phase 8: modular skill system.

A *skill* is a self-contained drop-in module under `skills/`. It can:
  * register tools with `@register(...)` from `tools` (extra capabilities), and/or
  * call `register_skill(...)` to advertise a name/description + extra
    system-prompt instructions injected into the orchestrator prompt.

`load_skills()` discovers and imports every `skills/*.py` module once.
The merged orchestrator calls it at construction; `skill_instructions()`
feeds the active skills into the system prompt. Tools registered by a skill
become available like any built-in tool.
"""
from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass, field
from pathlib import Path

from tools import REGISTRY

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_skills_override = os.getenv("PAIMON_SKILLS_DIR", "").strip()
DEFAULT_SKILLS_DIR = Path(_skills_override).expanduser() if _skills_override else PROJECT_ROOT / "skills"

# Modules in skills/ that are not skills.
_SKIP_MODULES = {"__init__"}


@dataclass
class Skill:
    name: str
    description: str = ""
    instructions: str = ""                 # extra system-prompt text when active
    tools: list[str] = field(default_factory=list)  # tool names this skill provides
    module: str = ""                       # origin module name


SKILLS: dict[str, Skill] = {}

_LOADED_DIRS: set[str] = set()


def register_skill(
    name: str,
    description: str = "",
    instructions: str = "",
    tools: list[str] | None = None,
    module: str = "",
) -> Skill:
    """Register/refresh a skill's metadata. Called by a skill module."""
    name = str(name).strip() or (module or "skill")
    skill = Skill(
        name=name,
        description=str(description or "").strip(),
        instructions=str(instructions or "").strip(),
        tools=list(tools or []),
        module=module or "",
    )
    SKILLS[name] = skill
    return skill


def unregister_skill(name: str) -> bool:
    return SKILLS.pop(name, None) is not None


def skills() -> list[Skill]:
    return sorted(SKILLS.values(), key=lambda s: s.name.lower())


def get_skill(name: str) -> Skill | None:
    return SKILLS.get(name)


def skill_instructions() -> str:
    """Combined per-skill prompt fragments for active skills."""
    blocks = []
    for s in skills():
        lines = [f"## Skill: {s.name}"]
        if s.description:
            lines.append(s.description)
        if s.instructions:
            lines.append(s.instructions)
        if s.tools:
            lines.append("Provides tools: " + ", ".join(s.tools))
        blocks.append("\n".join(lines))
    if not blocks:
        return ""
    return "Active skills:\n" + "\n\n".join(blocks)


def _skills_dir(skills_dir=None) -> Path:
    return Path(skills_dir) if skills_dir else DEFAULT_SKILLS_DIR


def load_skills(skills_dir=None, force: bool = False) -> list[Skill]:
    """Discover + import `skills/*.py`. Idempotent unless `force=True`."""
    root = _skills_dir(skills_dir)
    key = str(root.resolve())
    if not force and key in _LOADED_DIRS:
        return skills()
    if not root.is_dir():
        _LOADED_DIRS.add(key)
        return skills()

    for path in sorted(root.glob("*.py")):
        if path.stem in _SKIP_MODULES or path.stem.startswith("_"):
            continue
        module_name = f"paimon_skill_{path.stem}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001 - a broken skill must not kill PAIMON
            print(f"[skills] failed to load '{path.stem}': {exc}", flush=True)
            continue

        # Skill modules can expose SKILL metadata directly as module attrs...
        if hasattr(module, "SKILL"):
            meta = module.SKILL
            if isinstance(meta, Skill):
                SKILLS.setdefault(meta.name, meta)
            elif isinstance(meta, dict):
                register_skill(module=module_name, **meta)
        elif hasattr(module, "SKILL_NAME"):
            register_skill(
                name=getattr(module, "SKILL_NAME"),
                description=getattr(module, "SKILL_DESCRIPTION", ""),
                instructions=getattr(module, "SKILL_INSTRUCTIONS", ""),
                tools=getattr(module, "SKILL_TOOLS", []),
                module=module_name,
            )

    _LOADED_DIRS.add(key)
    return skills()


def reset_skills() -> None:
    """Clear registry + loaded cache (for tests / force reload)."""
    SKILLS.clear()
    _LOADED_DIRS.clear()

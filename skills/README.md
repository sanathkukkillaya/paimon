# Skills (Phase 8)

Drop-in modular skills. A skill is a self-contained `*.py` module in this folder; it is
discovered and imported once by `core.skills.load_skills()` (called from `Orchestrator`).
A broken skill is logged and skipped — it never takes PAIMON down.

## What a skill can do

1. **Add tools** — `@register("name", "desc", "args", confirm=...)` from `tools`
   (same registry as `tools/pc_control.py` etc.). Tools appear in the orchestrator
   prompt and can be called by the LLM.
2. **Add instructions** — teach the assistant when/how to use the skill. Either call
   `register_skill(...)`, or set module attributes. Injected under "Active skills:" in
   the system prompt.

```python
# skills/my_skill.py
from core.skills import register_skill
from tools import register

SKILL_NAME = "my_skill"
SKILL_DESCRIPTION = "Does X."
SKILL_INSTRUCTIONS = "Use my_action when the user asks for X."
SKILL_TOOLS = ["my_action"]

@register("my_action", "Do X.", "arg: str")
def my_action(arg: str) -> str:
    return f"did X with {arg}"

# optional explicit call (module attrs above also work):
register_skill(SKILL_NAME, SKILL_DESCRIPTION, SKILL_INSTRUCTIONS, SKILL_TOOLS, module=__name__)
```

- `SKILL = Skill(...)` or `SKILL = {"name": ..., "description": ..., "instructions": ..., "tools": [...]}` also works.
- See **`skills/briefing.py`** (example) — `daily_briefing` tool + instructions.
- `confirm=True` on `@register` requires user approval per call.
- `core.persona` (`PERSONALITY` / `CREATOR_NAME` / `PROJECT_NAME` in `.env`) refines the base personality; skills layer on top.

## Introspection

```python
from core import skills
skills.load_skills()                 # discover (idempotent; force=True to reload)
skills.skills()                      # list[Skill]
skills.get_skill("briefing")
skills.skill_instructions()          # combined prompt fragment
```

Console: `/skills`. CLI later. Keep skills small and single-purpose.

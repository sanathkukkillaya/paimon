"""Example Phase 8 skill: a one-shot 'daily briefing'.

Demonstrates both halves of a skill: registers a tool AND advertises extra
prompt instructions. `core.skills.load_skills()` picks this up automatically.
"""
from core.skills import register_skill
from tools import register

SKILL_NAME = "briefing"
SKILL_DESCRIPTION = "Produce a concise one-shot status briefing."
SKILL_TOOLS = ["daily_briefing"]
SKILL_INSTRUCTIONS = (
    "When the creator asks for a briefing, status update, or 'what's going on', "
    "call the `daily_briefing` tool once and summarize its result concisely."
)


@register("daily_briefing", "One-shot briefing: current time + PC status + remembered facts + reminders.")
def daily_briefing() -> str:
    from tools.pc_control import get_system_status
    from tools.reminders import list_reminders
    from tools.system import current_time
    from tools.notes import recall_facts

    return (
        "BRIEFING\n"
        f"- Time: {current_time()}\n"
        f"- System: {get_system_status()}\n"
        f"- Reminders:\n{list_reminders('pending')}\n"
        f"- Remembered facts:\n{recall_facts()}"
    )


# Explicit registration (module-attrs above would also work).
register_skill(
    name=SKILL_NAME,
    description=SKILL_DESCRIPTION,
    instructions=SKILL_INSTRUCTIONS,
    tools=SKILL_TOOLS,
    module=__name__,
)

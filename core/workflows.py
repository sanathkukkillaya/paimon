"""Small deterministic workflows shared by interactive and managed Paimon entry points."""
from __future__ import annotations


def is_daily_briefing_request(text: str) -> bool:
    normalized = " ".join(str(text or "").lower().strip().split())
    return bool(
        normalized
        and "briefing" in normalized
        and any(word in normalized for word in ("daily", "morning", "today", "status"))
    )


def run_daily_briefing() -> str:
    """Run the registered read-only briefing tool without an LLM tool-selection turn."""
    from skills.briefing import daily_briefing

    return daily_briefing()

"""Small system tools."""
from datetime import datetime

from tools import register


@register("current_time", "Get the current local date and time.")
def current_time() -> str:
    return datetime.now().strftime("%A, %d %B %Y, %I:%M %p")

"""Tool registry. Add a tool = write a function and decorate it with @register."""
from dataclasses import dataclass
from typing import Callable


@dataclass
class Tool:
    name: str
    description: str
    args: str
    fn: Callable[..., str]
    confirm: bool = False  # True => user must approve each call


REGISTRY: dict[str, Tool] = {}


def register(name: str, description: str, args: str = "", confirm: bool = False):
    def decorator(fn: Callable[..., str]):
        REGISTRY[name] = Tool(name, description, args, fn, confirm)
        return fn
    return decorator


# Importing the modules registers their tools.
from . import cross_realm, notes, pc_control, reminders, skills, system, web_search, workspace  # noqa: E402,F401

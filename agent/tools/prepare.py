# righthand: role=hub
"""What to know before a call, asked for in words. The card that comes by itself says the same (agent/before.py)."""
from __future__ import annotations

from core import tool


@tool(group="day", description=(
    "What to know before a call with someone: when they last spoke, what was decided then, what he promised them and what "
    "they promised him. Use it for 'prepare me for the call with Tom', 'what do I owe Priya', 'what's my next call about'. "
    "Then tell him in at most six short lines, first what he still owes them."),
      params={"who": {"type": "string", "description": "The person, or what the meeting is about. Leave it out for the next meeting in his calendar"}})
def call_prepare(who: str = "") -> str:
    import before
    return before.prepare(who)

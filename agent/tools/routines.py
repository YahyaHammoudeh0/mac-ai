# righthand: role=hub
"""Setting up reminders and routines by asking (agent/routines.py keeps them and watches the clock)."""
from __future__ import annotations

import routines
from core import owner, tool

AT = {"type": "string", "description": "Time of day, HH:MM on the 24-hour clock, e.g. 16:30"}
DATE = {"type": "string", "description": "For once: YYYY-MM-DD, today, tomorrow or a weekday's name. Leave out for the next time it is that time"}
REPEAT = {"type": "string", "description": "Only if it repeats: every day, weekdays, weekends, names of weekdays (mon, thu), or monthly on 15"}
MINUTES = {"type": "number", "description": "Instead of a time: so many minutes from now"}


def _ready() -> None:
    if not routines.running():  # an older copy of the service that has only loaded this file
        raise RuntimeError("Reminders and routines work once Righthand has been restarted. Nothing was set.")


@tool(group="routines", action=True, description=(
    "Remind him of something at a time: a card comes up in the notch. Use it for 'remind me ...'. Tell him the time it "
    "answers with. (skill_reminders_add is only for when he names Apple's Reminders app or one of its lists.)"),
    params={"text": {"type": "string", "description": "What to remind him of, in his words, e.g. 'Call the bank'"},
            "in_minutes": MINUTES, "at": AT, "date": DATE, "repeat": REPEAT}, required=["text"])
def reminder_add(text: str, in_minutes: float | None = None, at: str = "", date: str = "", repeat: str = "") -> str:
    _ready()
    it, new = routines.add("reminder", text, in_minutes=in_minutes, at=at, date=date, repeat=repeat)
    return f"{'Reminder set' if new else 'That reminder was already set'}: {it['text']}. Say when: {routines.words(it)}."


@tool(group="routines", action=True, description=(
    "Set up something you look up and write for him by yourself at a time: 'every weekday at 9 brief me', 'every Thursday at 4 "
    "write what I got done this week'. When it runs you can only look things up (calendar, notes, meetings, GitHub, the web) and write: "
    "nothing that should click, open, type, send or change something can be a routine; tell him so instead. Tell him the time it "
    "answers with and what it costs."),
    params={"ask": {"type": "string", "description": "The request as you should get it each time, complete in itself, e.g. 'Write what I got done this week, from my notes, meetings and GitHub'"},
            "name": {"type": "string", "description": "Two to four words for the list, e.g. 'Morning brief'"},
            "at": AT, "date": DATE, "repeat": REPEAT, "in_minutes": MINUTES,
            "paid_model": {"type": "boolean", "description": "true only if he asks for the paid or stronger model for it"}}, required=["ask", "name"])
def routine_add(ask: str, name: str = "", at: str = "", date: str = "", repeat: str = "", in_minutes: float | None = None, paid_model: bool = False) -> str:
    _ready()
    paid = paid_model is True and not routines.models()[0]["paid"]
    it, new = routines.add("routine", ask, name, "paid" if paid else "", in_minutes=in_minutes, at=at, date=date, repeat=repeat)
    return (f"{'Routine set' if new else 'That routine was already set'}: {it['name']}. Now say when it runs and what it costs, in one sentence: "
            f"{routines.words(it)}. {routines.cost_words(it)}")


@tool(group="routines", description=(
    "Righthand's own reminders and routines, with when each comes next and its id. (What is in Apple's Reminders app comes from skill_reminders_today.)"))
def routines_list() -> str:
    return routines.as_text() or f"{owner()} has no reminders or routines in Righthand."


@tool(group="routines", action=True, description="Change, pause, resume or remove one of his reminders or routines, or say that a reminder is done.",
      params={"which": {"type": "string", "description": "Its id from routines_list, or a few words of it"},
              "do": {"type": "string", "enum": ["change", "pause", "resume", "remove", "done"]},
              "at": AT, "date": DATE, "repeat": REPEAT, "in_minutes": MINUTES,
              "text": {"type": "string", "description": "Only to change the words of it"}}, required=["which", "do"])
def routine_change(which: str, do: str, at: str = "", date: str = "", repeat: str = "", in_minutes: float | None = None, text: str = "") -> str:
    _ready()
    it = routines.find(which)
    what = it.get("name") or it["text"]
    if do == "change":
        it = routines.change(it["id"], text, in_minutes=in_minutes, at=at, date=date, repeat=repeat)
        return f"Changed: {it.get('name') or it['text']}. Say when: {routines.words(it)}."
    now = routines.mark(it["id"], do)
    return f"{ {'pause': 'Paused', 'resume': 'On again', 'remove': 'Removed', 'done': 'Done'}.get(do, do)}: {what}." + (f" {routines.words(now)}." if now else "")

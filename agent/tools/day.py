# righthand: role=hub
"""His day in one call: calendar and reminders, to-dos from recent meetings, what waits on GitHub.

The parts are asked side by side and each has its own time limit, so one that is slow, off or broken costs a line in
the answer and never the rest of it.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable

import core

TODO_DAYS, TODO_MOST = 14, 10
_asked: dict[str, tuple[threading.Thread, list]] = {}  # part -> who is asking for it, and what came back
_lock = threading.Lock()


def _todos() -> str:
    import todos
    every = todos.items(days=TODO_DAYS)
    mine = [t for t in every if t["mine"]]
    out = [todos.as_text(mine[:TODO_MOST]) or f"None for {core.owner()}."]
    if len(mine) > TODO_MOST:
        out.append(f"(and {len(mine) - TODO_MOST} older ones: todos_list has them)")
    if len(every) > len(mine):
        out.append(f"({len(every) - len(mine)} more are other people's, or name nobody)")
    return "\n".join(out)


def _calendar() -> str:
    import before
    return before.calendar_text()


def _own_reminders() -> str:
    import routines
    return routines.today() or "None."


def _github_kept() -> str:
    """What was last read from GitHub, for when it cannot be asked in time (the first brief after a night's sleep)."""
    gh = sys.modules.get("righthand_tools_github")
    text = gh.digest_text() if gh else ""
    return f"(as it was on {time.strftime('%A at %H:%M', time.localtime(gh._store['at']))}; GitHub did not answer just now)\n{text}" if text else ""


# title, the tool that knows (or a function), seconds it gets, characters it gets (together under core.MAX_RESULT_CHARS).
# A script gives up by itself after 10 s and says why; a little longer here lets that reason through.
PARTS: list[tuple[str, str | Callable[[], str], float, int]] = [
    ("Calendar, today and tomorrow", _calendar, 11, 1400),
    ("Reminders due today or overdue", "skill_reminders_today", 11, 1000),
    ("Reminders set with Righthand, today", _own_reminders, 2, 300),
    ("Open to-dos from meetings of the last two weeks", _todos, 4, 1500),
    ("GitHub", "github_my_work", 8, 1500)]


def _ask(title: str, what: str | Callable[[], str]) -> tuple[threading.Thread, list]:
    """Start asking for one part, or join the last time it was asked if that has still not come back: a script that
    waits for his answer to a question of macOS's must not be started again and again behind it."""
    alone = getattr(core._run_state, "alone", False)

    def go(box: list) -> None:
        core._run_state.alone = alone  # that nobody waits for this is kept by thread
        try:
            box.append(core.call_tool(what, {}, limit=None) if isinstance(what, str) else what())
        except Exception as e:  # noqa: BLE001
            box.append(f"error: {e}")

    with _lock:
        if title not in _asked or not _asked[title][0].is_alive():
            box: list = []
            _asked[title] = (threading.Thread(target=go, args=(box,), daemon=True), box)
            _asked[title][0].start()
        return _asked[title]


def _clip(text: str, most: int) -> str:
    """Whole lines, as many as fit."""
    text = text.strip()
    if len(text) <= most:
        return text
    return text[:most].rsplit("\n", 1)[0] + f"\n(… cut short: {len(text.splitlines())} lines in all)"


@core.tool(group="day", description=(
    "His day in one call: calendar for today and tomorrow, reminders, open to-dos from recent meetings, and what waits "
    "on GitHub. Use it for 'what's my day', 'brief me', 'what should I do today'. Then tell him in three to six short "
    "lines: what has a time today first, then what is most pressing. Do not read out everything, and say what "
    "could not be read."))
def day_brief() -> str:
    t0, out, left_out = time.time(), [], []
    asked = []
    for title, what, limit, most in PARTS:
        if isinstance(what, str) and what not in core.TOOLS:
            left_out.append(f"{title} (not connected)")
        else:
            asked.append((title, limit, most, *_ask(title, what)))
    for title, limit, most, thread, box in asked:
        thread.join(max(0.0, t0 + limit - time.time()))
        got = box[0] if box else ""
        if title == "GitHub" and (not got or got.startswith("error")):
            got = _github_kept() or got
        if not got:
            left_out.append(f"{title} (no answer within {limit:g} seconds)")
        elif got.startswith("error"):
            left_out.append(f"{title} ({got.removeprefix('error: ').splitlines()[0][:160]})")
        else:
            out.append(f"{title}:\n{_clip(got, most)}")
    return "\n\n".join([f"It is {time.strftime('%A %d %B %Y, %H:%M')}.", *out] + (["Could not be read: " + "; ".join(left_out)] if left_out else []))

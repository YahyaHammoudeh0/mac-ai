"""Other agents use this Mac through Righthand: what they see and do, and the rules they do it by.

computer_mcp.py speaks MCP to them and passes each call on to `handle` (POST /guest, from this Mac only). Whether one may
is decided by the app, on a card that he answers (app/Guests.swift); it is asked before every look and every step, so
that Esc counts at once. The work itself is that of Righthand's own assistant (tools/gui.py): things are named, not
aimed at, and the answer to a step is what is in front afterwards.
"""
from __future__ import annotations

import base64
import json
import re
import threading

import core

SEE, WORK = 1, 2
MOST_STEPS = 12
MARKS = ("point", "circle", "box", "arrow", "note", "trace", "clear")  # drawn over the screen; they change nothing
_one_at_a_time = threading.Lock()


class No(Exception):
    """Not allowed or not possible, in words meant for the agent."""


def _app(do: str, who: dict, **more) -> None:
    """Ask the app; returns if the answer is yes. He may take most of a minute."""
    import sys
    gui = sys.modules.get("righthand_tools_gui")
    if gui is None:
        raise No("Righthand cannot work the screen on this computer.")
    try:
        said = json.loads(gui._hands("/guest", {"do": do, **who, **more}, timeout=60)[0])
    except gui.HandsDown as e:
        raise No("Righthand is not running on this Mac. Ask the person to start it (`righthand start` does not; opening the app does).") from e
    except RuntimeError as e:
        raise No(f"Righthand could not be asked: {e}") from e
    if said.get("ok") is not True:
        raise No(str(said.get("why") or "Not allowed."))


def _who(body: dict) -> dict:
    return {"id": str(body.get("id") or "")[:80], "name": str(body.get("name") or "")[:80], "from": str(body.get("from") or "")[:80]}


def _tool(name: str, **args) -> str:
    return core.call_tool(name, args, limit=None)


def _answer(text: str, error: bool = False) -> dict:
    """Words, and the pictures that the words speak of."""
    pictures = []
    for path in core.IMAGE_MARK.findall(text):
        picture = core.own_picture(path)  # of the text on a page only what Righthand put there itself counts
        if picture:
            pictures.append(base64.b64encode(picture).decode())
    return {"text": core.IMAGE_MARK.sub("", text).strip(), "images": pictures, "error": error}


def _steps(v) -> list[str]:
    steps = [v] if isinstance(v, str) else v if isinstance(v, list) else []
    return [re.sub(r"^>\s*", "", str(s).strip()) for s in steps if str(s).strip()]  # some write them as the island's action lines


def look(who: dict, body: dict) -> dict:
    _app("begin", who, level=SEE, why=str(body.get("why") or ""))
    how = body.get("how")
    out = _tool("gui_read") if how == "text" else _tool("gui_look") if how == "picture" else _tool("gui_observe")
    return _answer(out, out.startswith("error:"))


def act(who: dict, body: dict) -> dict:
    steps = _steps(body.get("steps"))
    if not steps:
        raise No("Give the steps to do, for example [\"open Notes\", \"key cmd+n\", \"type Hello\"].")
    if len(steps) > MOST_STEPS:
        raise No(f"At most {MOST_STEPS} steps at a time, so that you see what came of them. Nothing was done.")
    _app("begin", who, level=WORK, why=str(body.get("why") or ""))
    done: list[str] = []

    def so_far(why: str) -> dict:
        return _answer(f"{why} Done before that: {' '.join(done) or 'nothing'}", True)

    for n, step in enumerate(steps, 1):
        try:
            _app("check", who)
            risk = _tool("gui_risky", step=step)
            if risk:
                _app("review", who, step=step, why=risk)
        except No as e:
            return so_far(f"Stopped before step {n} ({step}). {e}")
        out = _tool("ui_step", step=step)
        if out.startswith("error:"):
            return so_far(f"Step {n} ({step}) did not work: {out[6:].strip()}.")
        done.append(out)
    return _answer(" ".join(done) + " " + _tool("ui_after"))


def show(who: dict, body: dict) -> dict:
    marks = _steps(body.get("marks"))[:MOST_STEPS]
    if not marks or any(m.split(" ", 1)[0].lower().rstrip(":") not in MARKS for m in marks):
        raise No(f"Marks begin with one of: {', '.join(MARKS)}. For example \"point Save: press this\".")
    _app("begin", who, level=SEE, why=str(body.get("why") or ""))
    out = [_tool("ui_step", step=m) for m in marks]
    return _answer(" ".join(out), any(o.startswith("error:") for o in out))


def done(who: dict, body: dict) -> dict:
    _app("end", who)
    return _answer("Righthand has told the person that you are finished with the Mac.")


def handle(body: dict) -> dict:
    who, do = _who(body), {"look": look, "act": act, "show": show, "done": done}.get(str(body.get("do")))
    if do is None:
        return _answer("unknown request", True)
    if do is done:  # also while a step still runs: the agent was told to stop
        try:
            return done(who, body)
        except No as e:
            return _answer(str(e), True)
    if not _one_at_a_time.acquire(timeout=0.5):
        return _answer("Another step is still being done on the Mac. Wait for it.", True)
    try:
        return do(who, body)
    except No as e:
        return _answer(str(e), True)
    finally:
        _one_at_a_time.release()


def tool(name: str, args: dict) -> str:
    """The same rules for a program that calls the screen's tools directly (POST /tool): it has not said who it is."""
    body = {"id": "tool", "name": "A program on this Mac", "from": "Righthand's tool interface"}
    if name == "ui":
        body.update(do="act", steps=args.get("do"))
    elif name == "gui_see":
        try:
            _app("begin", _who(body), level=SEE)
        except No as e:
            return f"error: {e}"
        return core.call_tool(name, args)
    else:
        body.update(do="look", how={"gui_read": "text", "gui_look": "picture"}.get(name))
    out = handle(body)
    return ("error: " if out["error"] else "") + out["text"]

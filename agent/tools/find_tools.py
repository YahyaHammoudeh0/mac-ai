# righthand: role=hub
"""One search over everything Righthand holds (agent/find.py), for the model: the same as the notch's ask field uses."""
from __future__ import annotations

import time

import core
import find
from core import tool

READ_ON = {"meeting": "meetings_read", "todo": "todos_list", "note": "notes_read", "doc": "github_file"}
NAMES = {"meeting": "Meeting", "todo": "To-do", "note": "Note", "conversation": "Earlier conversation with you", "memory": "Remembered", "doc": "Project documentation"}

find.start()


@tool(group="find", description=(
    "Search everything you hold about his work in one go: what was said in meetings, their to-dos, his notes, earlier "
    "conversations with you, what you remember, and his projects' documentation. Returns the places that fit best with "
    "their source and date. Use it first for 'where did we talk about X', 'where did I write X', 'what do I have on X' "
    "when he does not say where to look. Then answer with the source and the date of each place you use."),
    params={"query": {"type": "string", "description": "The few words that matter, e.g. 'export price list'"}}, required=["query"])
def find_anything(query: str) -> str:
    if getattr(core._run_state, "remote", False):
        raise RuntimeError("This search is for the Mac itself, not for another device.")
    got, all_words = find.answer_from(query)
    out = [] if all_words else ["Nothing has all of these words. What has most of them:"]
    for n, h in enumerate(got, 1):
        place = " · ".join(x for x in (h["title"] if h["kind"] != "memory" else "", h.get("in", ""), h["where"], "done" if h["done"] else "") if x)
        words = h["title"] if h["kind"] == "memory" else h["text"]
        if h.get("answer"):
            words = f"You answered there: {h['answer']}"
        out.append(f"{n}. {NAMES[h['kind']]}{': ' + place if place else ''} ({time.strftime('%A %d %B %Y', time.localtime(h['at']))})" + (f"\n   {words}" if words else ""))
    more = sorted({READ_ON[h["kind"]] for h in got if h["kind"] in READ_ON})
    return "\n".join(out) + (f"\n\n(To read on: {', '.join(more)}.)" if more else "") if got else "Nothing Righthand holds has those words. Try others, or fewer."

# righthand: role=hub
"""What there is between him and somebody he has calls with, for "what did I promise Tom?" (agent/people.py knows it)."""
from __future__ import annotations

import datetime
import difflib

import core
import people
import todos

MOST = 12  # lines of one kind


def _when(at: str) -> str:
    try:
        d = datetime.datetime.fromisoformat(at)
    except ValueError:  # a note named by hand after a day that does not exist
        return at
    ago = (datetime.date.today() - d.date()).days
    return (f"{d:%A} {d.day} {d:%B %Y}" + (f", {d:%H:%M}" if "T" in at else "")
            + f" ({'today' if ago == 0 else 'yesterday' if ago == 1 else f'{ago} days ago' if ago > 0 else 'still to come'})")


def _calls(n: int) -> str:
    return f"{n} call{'' if n == 1 else 's'}"


def _line(p: dict) -> str:
    owes, owed = (sum(1 for t in p[w] if t["state"] == "open") for w in ("mine", "theirs"))
    last = (p["calls"] or p["named"])[0]["at"][:10]
    seen = f"{_calls(len(p['calls']))}, the last on {last}" if p["calls"] else f"only named in to-dos, the last on {last}"
    return f"{p['name']}: {seen}" + (f"; {core.owner()} owes them {owes}" if owes else "") + (f"; they owe {core.owner()} {owed}" if owed else "")


def _open(those: list[dict], owner: bool = False) -> list[str]:
    left = [t for t in those if t["state"] == "open"]
    out = [f"- {t['who'] + ': ' if owner and t['who'] else ''}{t['text']}{' (due: ' + t['due'] + ')' if t['due'] else ''}"
           f" ({t['meeting']}, {t['day']}) [{t['id']}]" for t in left[:MOST]]
    return out + ([f"(and {len(left) - MOST} older ones)"] if len(left) > MOST else [])


@core.tool(group="meetings", description=(
    "What did I promise Tom? When did I last talk to Priya? What does Ingrid still owe me? What did we decide with Tom? For "
    "every such question about one person: what his meeting notes say about them. Without a name: everybody he has had calls with."),
           params={"name": {"type": "string", "description": "The person's name"}})
def people_about(name: str = "") -> str:
    he, every = core.owner(), people.everybody()
    if not every:
        return "No meeting note names anybody yet: in the calls so far the voices have no names."
    if not str(name).strip():
        return "\n".join(f"- {_line(p)}" for p in every[:60]) + (f"\n(and {len(every) - 60} more)" if len(every) > 60 else "")
    hit = people.find(name)
    if not hit:
        near = difflib.get_close_matches(people.key(name), [k for p in every for w in p["used"] for k in {w, w.split()[0]}], 3, 0.7)
        like = [p["name"] for p in every if any(n in (w, w.split()[0]) for n in near for w in p["used"])]
        return (f"The meeting notes name nobody called {name}. (Somebody whose voice got no name in the notes is not found.)"
                + (f" The nearest: {', '.join(like[:3])}." if like else "")
                + " Everybody they name: " + ", ".join(p["name"] for p in every[:60]) + ".")
    if len(hit) > 1:
        return f"Several people could be meant by {name}. Ask which, or use the full name:\n" + "\n".join(f"- {_line(p)}" for p in hit[:MOST])
    p = hit[0]
    who, calls = p["name"], p["calls"]
    last = (calls or p["named"])[0]
    on = f"{_when(last['at'])}: {last['title']}" + (f" ({last['app']})" if last["app"] else "")
    out = [who + (f" (also written {', '.join(p['also'])})" if p["also"] else "") + ". " + (
        f"{_calls(len(calls))}, the last on {on}." if calls else
        f"Never heard by name on a call, so when they last talked is not known. Named in the to-dos of {_calls(len(p['named']))}, the last on {on}.")]
    if p["maybe"]:
        out.append(f"(These notes say only {who}. That may be {' or '.join(p['maybe'])}, who are listed under their full names, or somebody else.)")
    for head, lines in ((f"{he} owes {who} (open; said to them on a call of two, or the to-do says it goes to them)", _open(p["mine"])),
                        (f"{who} owes {he} (open)", _open(p["theirs"]))):
        out.append(f"\n{head}:\n" + ("\n".join(lines) or "Nothing open that is clearly so."))
    rest = _open(p["rest"], owner=True)
    if rest:
        out.append(f"\nOther open to-dos that name {who}; no promise between the two of them:\n" + "\n".join(rest))
    decided = [f"- {d['text']} ({n['title']}, {n['at'][:10]})" for n in calls for d in n["decisions"]]
    if decided:
        out.append(f"\nDecided on calls with {who}, newest first:\n" + "\n".join(decided[:MOST]))
    if calls:
        out.append("\nCalls, newest first:\n" + "\n".join(f"- {n['at'].replace('T', ' ')} {n['title']}" + (f": {n['summary'][:240]}" if i < 3 and n["summary"] else "")
                                                          for i, n in enumerate(calls[:MOST])))
    return "\n".join(out) + (todos.HOW_TO_TICK if any(t["state"] == "open" for w in ("mine", "theirs", "rest") for t in p[w]) else "")

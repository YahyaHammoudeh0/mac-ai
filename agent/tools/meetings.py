# righthand: role=hub
"""Past meeting notes (~/Documents/Meetings/*.md written by the speech service)."""
from __future__ import annotations

import os
import re
import socket
import subprocess
from pathlib import Path

from core import tool

MEETINGS_DIR = Path(os.environ.get("RIGHTHAND_MEETINGS_DIR", str(Path.home() / "Documents" / "Meetings")))
POST = Path(__file__).resolve().parents[2] / "bin" / "righthand-post"


def _notes() -> list[Path]:
    return sorted(MEETINGS_DIR.glob("*.md"), key=lambda p: p.name, reverse=True)


@tool(group="meetings", description="List the most recent meeting notes (date, app and title), newest first.",
      params={"limit": {"type": "integer", "description": "How many, default 10"}})
def meetings_list(limit: int = 10) -> str:
    return "\n".join(f"- {p.stem}" for p in _notes()[:max(1, min(int(limit), 50))]) or "No meeting notes yet."


@tool(group="meetings", description=(
    "Search all past meeting notes and transcripts for words or a phrase. Returns the matching lines with the "
    "meeting they came from. Use for 'what did we decide about X', 'when did Y come up'."),
    params={"query": {"type": "string", "description": "Words or phrase to look for"}}, required=["query"])
def meetings_search(query: str) -> str:
    words = [w for w in re.split(r"\s+", query.lower()) if w]
    hits: list[str] = []
    for p in _notes():
        try:
            lines = p.read_text(errors="replace").splitlines()
        except OSError:
            continue
        found = [l.strip() for l in lines if l.strip() and all(w in l.lower() for w in words)]
        if not found and len(words) > 1:  # fall back to any-word match within this file
            found = [l.strip() for l in lines if l.strip() and sum(w in l.lower() for w in words) >= max(2, len(words) - 1)]
        if found:
            hits.append(f"{p.stem}:")
            hits += [f"  {l[:300]}" for l in found[:6]]
        if len(hits) > 60:
            break
    return "\n".join(hits) or "Nothing in past meetings matches."


@tool(group="meetings", description="Read one meeting's notes: summary, decisions, action items and transcript.",
      params={"name": {"type": "string", "description": "Meeting name from meetings_list or meetings_search (or part of it)"}},
      required=["name"])
def meetings_read(name: str) -> str:
    name = name.lower().removesuffix(".md")
    for p in _notes():
        if name in p.stem.lower():
            return p.read_text(errors="replace")
    return f"No meeting matches {name!r}."


@tool(group="meetings", description=(
    "The meeting being recorded right now, if any: which app and device, how long it has run, the last things said "
    "(\"Me\" is him, \"Others\" is somebody whose name the call window did not show) and the copilot's current suggestions. Use for 'what are they saying', 'what did I miss'."))
def meeting_live() -> str:
    import json
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:8752/live", timeout=5) as r:
            d = json.load(r)
    except OSError as e:
        return f"The speech service is not reachable: {e}"
    if not d.get("active"):
        return "No meeting is being recorded right now."
    out = [f"Recording {d.get('app', 'a meeting')} on {d.get('device', 'mac')}, {round(d.get('elapsed', 0) / 60)} min so far."]
    out += [f"{c['who']}: {c['text']}" for c in (d.get("captions") or [])[-12:]]
    if d.get("suggestions"):
        out.append("Copilot suggestions on screen: " + " | ".join(s["text"] for s in d["suggestions"][:3]))
    return "\n".join(out)


def _in_window(note: Path) -> bool:
    """Shows a note in Righthand's Meetings window. False when the app is not running: nobody would hear of it."""
    try:
        socket.create_connection(("127.0.0.1", 8756), timeout=1).close()  # app/Hands.swift
        subprocess.run([str(POST), "app.righthand.openMeetings", note.name], check=True, timeout=10)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


@tool(group="meetings", action=True, description=(
    "Open one meeting on screen, in Righthand's Meetings window: its notes, its transcript and its sound. "
    "Use when he asks to open or show a meeting or its notes."),
      params={"name": {"type": "string", "description": "Meeting name from meetings_list or meetings_search (or part of it)"},
              "file": {"type": "string", "enum": ["open", "reveal"], "description": "Only when he asks for the file itself: open it in the default app for Markdown files, or reveal it in Finder"}},
      required=["name"])
def meetings_open(name: str, file: str = "") -> str:
    want = name.lower().removesuffix(".md")
    for p in _notes():
        if want in p.stem.lower():
            if not file and _in_window(p):
                return f"Opened {p.stem} in Righthand's Meetings window."
            reveal = file == "reveal"
            subprocess.run(["/usr/bin/open", *(["-R"] if reveal else []), str(p)], check=True, timeout=15)
            return (f"{'Revealed' if reveal else 'Opened'} {p.name}. Meeting notes are plain files in {p.parent}, not in an "
                    "Obsidian vault, so it opened in this Mac's default app for Markdown files; say so if Obsidian was asked for.")
    return f"error: no meeting matches {name!r}."


@tool(group="meetings", description=(
    "Open to-dos from meetings: the action items in his meeting notes that are not ticked off, newest meeting first, "
    "with who they are for. Use for 'what did I promise', 'what do I have to do'. What is between him and one person: people_about."),
      params={"whose": {"type": "string", "enum": ["me", "others", "all"], "description": "me (default): his own; others: what other people owe"},
              "about": {"type": "string", "description": "Only those naming this person or thing"},
              "days": {"type": "integer", "description": "Only meetings of the last so many days (default 30; 0 for all)"}})
def todos_list(whose: str = "me", about: str = "", days: int = 30) -> str:
    import todos
    every = todos.items(days=max(0, int(days)))
    got = [t for t in every if (whose == "all" or t["mine"] == (whose == "me"))
           and (not about or about.lower() in f"{t['who']} {t['text']} {t['meeting']}".lower())]
    listed = todos.as_text(got[:60])
    return listed + todos.HOW_TO_TICK if listed else f"No open to-dos like that in the last {days} days ({len(every)} open in all, counting other people's)."


@tool(group="meetings", action=True, description=(
    "Tick off one meeting to-do in its note, when he says it is done (or drop it, when he says it is not a to-do)."),
      params={"todo": {"type": "string", "description": "Its id from todos_list, or a few words of it"},
              "state": {"type": "string", "enum": ["done", "dropped", "open"], "description": "done by default"}},
      required=["todo"])
def todos_mark(todo: str, state: str = "done") -> str:
    import todos
    hit = todos.find(todo) or [t for t in todos.items(states=("done", "dropped")) if t["id"] == todo.strip()]
    if not hit:
        close = todos.near(todo)
        raise RuntimeError(f"No open to-do is {todo!r}, so nothing was changed." + ("\nThe nearest; use the id if one of them is meant:\n" + todos.as_text(close) if close else ""))
    if len(hit) > 1:
        raise RuntimeError("Several to-dos fit, so none was changed:\n" + todos.as_text(hit[:8]))
    t = todos.mark(hit[0]["id"], state)
    return f"{ {'done': 'Ticked off', 'dropped': 'Dropped', 'open': 'Open again'}[t['state']]}: {t['text']} ({t['meeting']}, {t['day']})"

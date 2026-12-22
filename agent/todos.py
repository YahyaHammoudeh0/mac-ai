# righthand: role=hub
"""To-dos out of meetings: the "Action items" of every meeting note, as one list that can be ticked off.

The notes themselves are the only store. A to-do is a line "- [ ] <who>: <what>" under "## Action items" in
~/Documents/Meetings/*.md, and ticking it changes that one character in that one line ("x": done, "-": not a to-do
after all), so the list, the note and any editor the note is open in always agree.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from pathlib import Path

import core

MEETINGS_DIR = Path(os.environ.get("RIGHTHAND_MEETINGS_DIR", str(Path.home() / "Documents" / "Meetings")))
STATES = {"open": " ", "done": "x", "dropped": "-"}
LINE = re.compile(r"^(\s*[-*]\s+\[)([ xX-])(\]\s+)(.+?)\s*$")
OWNER = re.compile(r"^\**([^:*]{1,40}?)\**:\**\s+(.+)$")
NO_DUE = re.compile(r"\s*\((?:no|due) (?:due )?date(?: was)?(?: not)?(?: mentioned| given| specified| set)?\)\s*$", re.I)
DUE = re.compile(r"\s*\((?:due:?\s+|by\s+)?([^()]*\b(?:today|tonight|tomorrow|(?:mon|tues|wednes|thurs|fri|satur|sun)day|week|month|"
                 r"end of|eod|asap|(?:jan|febr)uary|march|april|june|july|august|(?:sept|nov|dec)ember|october|\d{1,2} \w{3,9}|\d{1,2}[/.]\d{1,2}[/.]\d{2,4}|\d{4}-\d\d-\d\d)[^()]*)\)\s*$", re.I)
_lock = threading.Lock()
_read: dict[str, tuple[tuple, list[dict]]] = {}  # note path -> ((mtime, size, owner), its to-dos)


def _whose(line: str) -> tuple[str, str]:
    """ "Ingrid: send the file" -> ("Ingrid", "send the file"). A line that names nobody gives ("", line)."""
    m = OWNER.match(line)
    if not m:
        return "", line
    who = m.group(1).strip()
    # "Check the settings: they changed" names nobody: an owner is a short name, or a word for one
    words = who.split()
    if len(words) > 5 or not (who[0].isupper() or who.lower() in ("me", "they", "others")):
        return "", line
    if len(words) > 1 and not all(w[0].isupper() or w.lower() in ("and", "or", "&", "/", "the", "team") for w in words):
        return "", line
    return who, m.group(2).strip()


def _mine(who: str, owner: str) -> bool:
    names = {n.strip().lower() for n in re.split(r"[,/&]|\band\b|\bor\b", who)}
    return bool(names & {"me", "i", owner.lower()}) or any(n.split()[:1] == [owner.lower()] for n in names if n)


def _of(note: Path, owner: str) -> list[dict]:
    st = note.stat()
    key = (st.st_mtime_ns, st.st_size, owner)
    if note.name in _read and _read[note.name][0] == key:
        return _read[note.name][1]
    out, inside, seen = [], False, {}
    m = re.match(r"(\d{4}-\d\d-\d\d)(?: (\d\d)(\d\d))? (.+?) - (.+)$", note.stem)
    day, title = (m.group(1), m.group(5)) if m else (time.strftime("%Y-%m-%d", time.localtime(st.st_mtime)), note.stem)
    for n, line in enumerate(note.read_text(errors="replace").splitlines()):
        if line.startswith("#"):
            if re.match(r"^#+\s+transcript\b", line, re.I):
                break
            inside = bool(re.match(r"^#+\s+action items\b", line, re.I))
            continue
        hit = LINE.match(line) if inside else None
        if not hit:
            continue
        text = NO_DUE.sub("", hit.group(4))
        who, what = _whose(text)
        due = DUE.search(what)
        # the same words twice in one note are two to-dos: the second gets another id
        seen[hit.group(4)] = seen.get(hit.group(4), 0) + 1
        tid = hashlib.sha1(f"{note.name}\n{hit.group(4)}\n{seen[hit.group(4)]}".encode()).hexdigest()[:12]
        out.append({"id": tid, "text": what[:due.start()].rstrip() if due else what, "who": who, "mine": _mine(who, owner),
                    "due": due.group(1).strip() if due else "", "state": {" ": "open", "-": "dropped"}.get(hit.group(2), "done"),
                    "day": day, "meeting": title, "note": str(note), "line": n})
    _read[note.name] = (key, out)
    return out


def items(days: int = 0, states: tuple = ("open",)) -> list[dict]:
    """Every to-do in one of these states, the newest meeting first. days: only meetings of the last so many days."""
    owner, out = core.owner(), []
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400)) if days else ""
    for note in sorted(MEETINGS_DIR.glob("*.md"), key=lambda p: p.name, reverse=True):
        try:
            out += [t for t in _of(note, owner) if t["state"] in states and t["day"] >= since]
        except OSError:
            continue
    return out


def mark(tid: str, state: str) -> dict:
    """Ticks one to-do in its note. Only that character of that line changes; the to-do as it is now comes back."""
    if state not in STATES:
        raise ValueError(f"a to-do is one of {', '.join(STATES)}")
    with _lock:
        found = next((t for t in items(states=tuple(STATES)) if t["id"] == tid), None)
        if not found:
            raise RuntimeError("That to-do is no longer in the notes.")
        note = Path(found["note"])
        raw = note.read_bytes().decode("utf-8", "surrogateescape")
        lines = raw.splitlines(keepends=True)
        body = lines[found["line"]].rstrip("\r\n")
        hit = LINE.match(body)
        if not hit:  # it was edited in the moment since it was read
            raise RuntimeError("That note has just changed. Try again.")
        lines[found["line"]] = body[:hit.end(1)] + STATES[state] + body[hit.end(2):] + lines[found["line"]][len(body):]
        tmp = note.with_name(f".{note.name}.righthand")
        tmp.write_bytes("".join(lines).encode("utf-8", "surrogateescape"))
        os.chmod(tmp, note.stat().st_mode & 0o777)
        os.replace(tmp, note)
        return {**found, "state": state}


def find(words: str) -> list[dict]:
    """Open to-dos matching a few words (or an id), the best match first."""
    want = [w for w in re.findall(r"\w+", words.lower()) if len(w) > 2]
    scored = []
    for t in items():
        if t["id"] == words.strip():
            return [t]
        have = f"{t['who']} {t['text']} {t['meeting']}".lower()
        n = sum(w in have for w in want)
        if want and n >= max(1, round(len(want) * 0.6)):
            scored.append((n, t))
    best = max((n for n, _ in scored), default=0)
    return [t for n, t in scored if n == best]


def as_text(todos: list[dict]) -> str:
    out, last = [], None
    for t in todos:
        if t["note"] != last:
            last = t["note"]
            out.append(f"{t['meeting']} ({t['day']}):")
        out.append(f"- {t['who'] + ': ' if t['who'] else ''}{t['text']}{' (due: ' + t['due'] + ')' if t['due'] else ''} [{t['id']}]")
    return "\n".join(out)

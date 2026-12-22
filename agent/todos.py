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
                 r"end of|eod|asap|(?:jan|febr)uary|march|april|june|july|august|(?:sept|nov|dec)ember|october|\d{1,2}(?:st|nd|rd|th)? (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*|\d{1,2}[/.]\d{1,2}[/.]\d{2,4}|\d{4}-\d\d-\d\d)[^()]*)\)\s*$", re.I)
_lock = threading.Lock()
_read: dict[str, tuple[tuple, list[dict]]] = {}  # note path -> ((mtime, size, owner), its to-dos)


def _whose(line: str) -> tuple[str, str]:
    """ "Ingrid: send the file" -> ("Ingrid", "send the file"). A line that names nobody gives ("", line)."""
    m = OWNER.match(line)
    if not m:
        return "", line
    who = m.group(1).strip()
    # "Check the settings: they changed" names nobody: an owner is a short name, or a word for one
    words = re.sub(r"\bSpeaker \d+\b", "Speaker", who).split()  # someone the notes tell apart by voice only is a name too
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
    for n, raw in enumerate(note.read_bytes().split(b"\n")):  # by bytes, so that mark() finds the same line again
        line = raw.decode("utf-8", "replace").rstrip("\r")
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
                    "day": day, "meeting": title, "note": str(note), "line": n, "raw": hit.group(4)})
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
        # One byte is written in place: the file keeps its dates, tags and links, and whatever has it open.
        with open(found["note"], "r+b") as f:
            lines = f.read().split(b"\n")
            line = lines[found["line"]] if found["line"] < len(lines) else b""
            hit = LINE.match(line.decode("utf-8", "replace").rstrip("\r"))
            box = line.find(b"[") + 1
            if not hit or hit.group(4) != found["raw"] or line[box + 1:box + 2] != b"]":  # edited in the moment since it was read
                raise RuntimeError("That note has just changed. Try again.")
            f.seek(sum(len(x) + 1 for x in lines[:found["line"]]) + box)
            f.write(STATES[state].encode())
        return {**found, "state": state}


def name_speaker(note: str, old: str, new: str) -> int:
    """Says who a voice in a note is: "Speaker 2" becomes a name (or one name another) wherever the note calls that
    voice by it: in the transcript, as the owner of an action item and, as nothing else is written "Speaker 2", in the
    text above. How many places were changed."""
    path, new = MEETINGS_DIR / Path(note).name, " ".join(new.split())
    if not re.fullmatch(r"[^\W_][\w .'\u2019-]{0,39}", new) or new.lower() in ("me", "others", "they", "i"):
        raise RuntimeError("Type the person's name: letters, up to 40 of them.")
    if old in ("", "Me") or new == old:
        raise RuntimeError("Nothing to change.")
    with _lock, open(path, "r+b", buffering=0) as f:
        before = f.read()
        text = before.decode("utf-8", "surrogateescape")
        head, mark, said = text.partition("\n## Transcript")
        said, n = re.subn(rf"(?m)^(\*\*\[[\d:]+\] ){re.escape(old)}(:\*\*)", lambda m: m[1] + new + m[2], said)
        if not n:
            raise RuntimeError(f"Nobody is called {old} in that transcript.")
        if re.fullmatch(r"Speaker \d+", old):
            head, more = re.subn(rf"\b{old}\b", lambda _: new, head)
        else:  # a name can also be somebody who is only spoken of: only where it says whose the action item is
            head, more = re.subn(rf"(?m)^(\s*[-*]\s+\[[ xX-]\]\s+\**){re.escape(old)}(\**:)", lambda m: m[1] + new + m[2], head)
        after = (head + mark + said).encode("utf-8", "surrogateescape")
        try:
            f.seek(0)
            if f.write(after) != len(after):
                raise OSError("the disk is full")
            f.truncate()
        except OSError as e:  # put back as it was, which takes no more room than it had
            f.seek(0)
            f.write(before)
            f.truncate()
            raise RuntimeError(f"The name could not be written: {e.strerror or e}. The note is as it was.") from None
    return n + more


SMALL = set("the and for with that this from into onto about have has had was were will would should could been done them they their "
            "his her its our your you she mine send sent".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.lower()) if len(w) > 2 and w not in SMALL}


def find(words: str) -> list[dict]:
    """The open to-dos that are meant: the one with that id, else those that hold every word of it that says something."""
    every = items()
    hit = [t for t in every if t["id"] == words.strip()]
    want = _words(words)
    return hit or [t for t in every if want and want <= _words(f"{t['who']} {t['text']} {t['meeting']}")]


def near(words: str, most: int = 6) -> list[dict]:
    """Open to-dos that share some words with it, the likeliest first: to choose from, never to act on."""
    want = _words(words)
    scored = [(len(want & _words(f"{t['who']} {t['text']} {t['meeting']}")), t) for t in items()]
    return [t for n, t in sorted(scored, key=lambda x: -x[0]) if n][:most]


HOW_TO_TICK = "\n\n(This only lists them; every one is still open. Ticking one off takes todos_mark with its id.)"


def as_text(todos: list[dict]) -> str:
    out, last = [], None
    for t in todos:
        if t["note"] != last:
            last = t["note"]
            out.append(f"{t['meeting']} ({t['day']}):")
        out.append(f"- {t['who'] + ': ' if t['who'] else ''}{t['text']}{' (due: ' + t['due'] + ')' if t['due'] else ''} [{t['id']}]")
    return "\n".join(out)

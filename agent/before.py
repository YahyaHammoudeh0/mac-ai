# righthand: role=hub
"""Before a call: who it is with, when they last spoke and what was decided then, and what each still owes the other.

The app (app/Before.swift) sees the calendar and the call; it sends the title of the meeting and the names, and gets
back what goes on the card, or nothing. "Prepare me for the call with Tom" (agent/tools/prepare.py) gives the same in
words. Everything comes out of the meeting notes, and no model is asked.

A card about the wrong meeting is worse than none, so a guess is never made: two people called Tom, a title that only
half fits, or a note in which somebody else was talking all give nothing.
"""
from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import core
import todos

HANDS_URL = "http://127.0.0.1:8756"  # the app, which has the calendar's permission
TODO_DAYS = 60                       # what was promised longer ago and never ticked off is not worth a line any more
SPOKEN = re.compile(r"^\*\*\[[\d:]+\] (.{1,60}?):\*\*")
NOBODY = re.compile(r"(?:me|i|you|they|others?|everyone|team|the team|speaker(?: \d+)?)", re.I)
# Words that say it is a meeting, not which one. A title of these alone fits every meeting.
GENERAL = set("a an and at by chat check checkin connect the for from in of on or our to w with x vs via re about call calls "
              "meeting meet sync up catch catchup weekly biweekly monthly daily quarterly yearly standup stand session review "
              "discussion discuss talk touch base touchpoint conversation follow followup next new quick short brief update "
              "updates status one 1on1 oneonone zoom teams google facetime whatsapp slack huddle webex phone video online "
              "lunch coffee dinner breakfast demo intro introduction kickoff kick off interview screening onboarding training "
              "workshop retro retrospective planning hold tentative tbd urgent important s".split())
# First names that are also words: alone they count only after "with"
ALSO_WORDS = set("will mark may april june august grace rose hope joy faith art rich chase grant frank bill drew max sunny summer autumn".split())
STRANGERS = {"interview", "screening", "intro", "introduction"}  # a Tom one meets there is probably another Tom
DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
MONTH = re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|\d[/.-]\d", re.I)  # in a due date: it is a date of its own
_kept: dict[str, tuple[tuple, dict]] = {}  # note -> ((mtime, size), what was read in it)
_lock = threading.Lock()


# ---------------------------------------------------------------------------------------------- names

def _fold(text: str) -> str:
    """Lower case and without accents: "José" is "jose"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _fold(text))


def _same(a: str, b: str) -> bool:
    """ "Tom" may be "Tom Berg"; "Tom Hale" is not."""
    short, long = sorted((_words(a), _words(b)), key=len)
    return bool(short) and long[:len(short)] == short


def person(name) -> str:
    """A name as a calendar or a call shows it, or "" when it is not one: "Berg, Tom (Guest)" and
    "tom.berg@example.com" are Tom Berg."""
    name = re.sub(r"\s*[(\[][^()\[\]]*[)\]]", "", str(name or "")).split("|")[0].strip()
    if "@" in name:
        parts = [p for p in re.split(r"[._-]+", name.split("@")[0]) if p]
        # "sales@" or "tberg@" says too little, and "meeting.room3@" is nobody
        return " ".join(p.capitalize() for p in parts) if 2 <= len(parts) <= 3 and all(p.isalpha() and len(p) > 1 for p in parts) else ""
    if name.count(",") == 1:
        name = " ".join(reversed([p.strip() for p in name.split(",")]))
    name = " ".join(name.split())
    return "" if len(name) > 60 or NOBODY.fullmatch(name) or not _words(name) else name


class Two(Exception):
    """A first name that several people have."""


def _spelled(name: str, known: list[str]) -> set[str]:
    """How the notes write this person: "Tom Berg", and "Tom" as long as there is no other Tom."""
    full = {k for k in known if len(_words(k)) > 1 and _words(k)[0] == _words(name)[0]}
    others = {tuple(_words(k)) for k in full if not _same(k, name)}
    if len(_words(name)) == 1:
        if len({tuple(_words(k)) for k in full}) > 1:
            raise Two(", ".join(sorted(full)))
        return {k for k in known if _same(k, name)}
    return {k for k in known if _same(k, name) and (len(_words(k)) > 1 or not others)}


# ---------------------------------------------------------------------------------------------- notes

def _bullets(lines: list[str]) -> list[str]:
    out = [re.sub(r"\*\*|__|`", "", m.group(1)).strip() for m in (re.match(r"\s*[-*]\s+(.+)", x) for x in lines) if m]
    return [b for b in out if not re.fullmatch(r"none(?: recorded)?\.?", b, re.I)]


def _read(note: Path) -> dict:
    """What one meeting note says about who and what: names, the summary, the decisions. ValueError for a file that is
    not named after a day, as every recorded call is: when a page written by hand was "last time" nobody knows."""
    st = note.stat()
    key = (st.st_mtime_ns, st.st_size)
    if note.name in _kept and _kept[note.name][0] == key:
        return _kept[note.name][1]
    m = re.match(r"(\d{4}-\d\d-\d\d)(?: (\d\d)(\d\d))? (.+?) - (.+)$", note.stem)
    if not m:
        raise ValueError(note.name)
    title, app = m.group(5), m.group(4)
    at = time.mktime(time.strptime(f"{m.group(1)} {m.group(2) or '12'}{m.group(3) or '00'}", "%Y-%m-%d %H%M"))
    parts: dict[str, list[str]] = {}
    here, who, unnamed = "", [], False
    for line in note.read_text(encoding="utf-8", errors="replace").splitlines():
        said = SPOKEN.match(line)
        if said:
            name = person(said.group(1))
            if name:
                who.append(name)
            elif said.group(1) != "Me":
                unnamed = True
        elif line.startswith("# ") and "" not in parts and not here:
            title = line[2:].strip() or title
        elif line.startswith("#"):
            here = line.strip("# ").casefold()
        elif here and not here.startswith("transcript"):
            parts.setdefault(here, []).append(line)
    summary = " ".join(x.strip() for x in parts.get("summary", []) if x.strip())
    got = {"note": note.name, "path": str(note), "title": title, "app": app, "at": at, "day": time.strftime("%Y-%m-%d", time.localtime(at)),
           "who": list(dict.fromkeys(who)), "unnamed": unnamed,
           "summary": re.sub(r"\*\*|__|`", "", summary), "decided": _bullets(parts.get("decisions", []))}
    _kept[note.name] = (key, got)
    return got


def notes() -> list[dict]:
    """Every meeting note, the newest first, without those that cannot be read just now."""
    owner, out = core.owner(), []
    with _lock:
        for f in todos.MEETINGS_DIR.glob("*.md"):
            try:
                n = _read(f)
            except (OSError, ValueError, OverflowError):
                continue
            out.append({**n, "who": [w for w in n["who"] if not _same(w, owner)]})
    return sorted(out, key=lambda n: -n["at"])


def _owners(who: str) -> list[str]:
    """Whose a to-do is: "Tom and Priya" is two people."""
    return [p for p in map(person, re.split(r"[,/&]|\band\b|\bor\b", who)) if p]


# ---------------------------------------------------------------------------------------------- which people, which meeting

def _in_title(title: str, known: list[str]) -> list[str]:
    """The people a title names: "Tom Berg: pricing", "Tom / Ingrid", "Printing, with Tom". A first name alone must stand
    after "with" or be all that the title says: a "Gift for Tom" is not a call with him."""
    words, owner = _words(title), _words(core.owner())
    whole = sorted((k for k in known if len(_words(k)) > 1), key=lambda k: -len(_words(k)))
    first = {_words(k)[0] for k in known}
    found, alone, rest, after_with, n = [], [], [], False, 0
    while n < len(words):
        w = words[n]
        full = next((k for k in whole if words[n:n + len(_words(k))] == _words(k)), None)
        if full:
            found.append(full)
            n += len(_words(full))
            continue
        n += 1
        if w in ("with", "w"):
            after_with = True
        elif w in owner:
            pass
        elif w in first and after_with:
            found.append(w)
        elif w in first and w not in ALSO_WORDS:
            alone.append(w)
        elif w != "and":
            after_with = False
            if w not in GENERAL and not w.isdigit():
                rest.append(w)
    if STRANGERS & set(words):
        found, alone = [f for f in found if len(_words(f)) > 1], []
    return list(dict.fromkeys(found + ([] if rest else alone)))


def _telling(title: str) -> set[str]:
    return {w for w in _words(title) if w not in GENERAL and not w.isdigit() and w not in _words(core.owner())}


def _by_title(title: str, people: list[str], every: list[dict]) -> dict | None:
    """The last meeting that was about the same: every telling word of this title is in its title, and there are at least
    two ("Review" fits anything). Not if the people talking in it are known and none of them is in this one."""
    want = _telling(title)
    if len(want) < 2:
        return None
    for n in every:
        if want <= _telling(n["title"]):
            if not (people and n["who"] and not n["unnamed"] and not any(_same(a, b) for a in people for b in n["who"])):
                return n
    return None


def _by_group(people: list[str], every: list[dict]) -> dict | None:
    """The last meeting of the same group: at least two of them talked in it, and they are half of both rounds."""
    for n in every:
        both = sum(1 for w in n["who"] if any(_same(w, p) for p in people))
        if both >= 2 and both * 2 >= len(people) and both * 2 >= len(n["who"]):
            return n
    return None


# ---------------------------------------------------------------------------------------------- the card

def _due(t: dict) -> str:
    """When a to-do is due, as it can be said today: "tomorrow" was tomorrow on the day of that meeting. Its date then, or
    nothing where none can be told ("next week")."""
    due = t["due"].lower()
    if not due or MONTH.search(due):
        return t["due"]
    try:
        day = date.fromisoformat(t["day"])
    except ValueError:
        return ""
    if due in DAYS:
        day += timedelta((DAYS.index(due) - day.weekday()) % 7 or 7)
    elif due == "tomorrow":
        day += timedelta(1)
    elif due not in ("today", "tonight"):
        return ""
    return f"{day:%A} {day.day} {day:%B}"


def _line(t: dict, whose: bool = False) -> str:
    due = _due(t)
    return (f"{t['who']}: " if whose and t["who"] else "") + _sentence(t["text"]) + (f" ({due})" if due else "")


def _sentence(text: str) -> str:
    text = re.sub(r"\*\*|__|`", "", text).rstrip(". ")
    return text[:1].upper() + text[1:]


def _from_people(name: str) -> tuple[bool, dict | None]:
    """Whether agent/people.py is there to be asked, and what it knows about someone. It tells people apart better than
    the few lines below: it is believed when it says that it does not know, or not which of several."""
    try:
        import people
    except ImportError:
        return False, None
    try:
        return True, people.about(name)
    except Exception as e:  # noqa: BLE001
        core.log(f"before a call: people.about failed ({type(e).__name__}), looking in the notes instead")
        return False, None


def _person(name: str, every: list[dict], known: list[str]) -> dict | None:
    """One person's calls, the newest first, and what is open between them. Two (raised) when it could be several."""
    asked, got = _from_people(name)
    if asked:
        if not got:
            return None
        by_name = {n["note"]: n for n in every}
        calls = [by_name[c] for c in (Path(str(x["note"])).name for x in got["calls"]) if c in by_name]
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - TODO_DAYS * 86400))
        lines: dict[str, list] = {}  # the same words may be there twice, from two days: both lists begin with the newest
        for t in todos.items():
            lines.setdefault(t["text"] + (f" ({t['due']})" if t["due"] else ""), []).append(_line(t) if t["day"] >= since else "")
        return {"name": got["name"], "calls": calls,
                **{w: [s for s in (lines[x].pop(0) if lines.get(x) else _sentence(x) for x in got[w]) if s] for w in ("mine", "theirs")}}
    spelled = _spelled(name, known)
    if not spelled:
        return None
    calls, first = [n for n in every if spelled & set(n["who"])], _words(name)[0]
    # promised to them: what was taken on in a call with nobody else, and what names them
    alone = {n["path"] for n in calls if set(n["who"]) <= spelled and not n["unnamed"]}
    only = first not in ALSO_WORDS and all(_same(k, name) for k in known if len(_words(k)) > 1 and _words(k)[0] == first)
    ways = [f" {' '.join(_words(s))} " for s in {name, *spelled, *([first] if only else [])} if only or len(_words(s)) > 1]
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - TODO_DAYS * 86400))
    left = [t for t in todos.items() if t["day"] >= since]
    return {"name": max(spelled, key=lambda s: (len(_words(s)), s)), "calls": calls,
            "mine": [_line(t) for t in left if t["mine"] and (t["note"] in alone or any(w in f" {' '.join(_words(t['text']))} " for w in ways))],
            "theirs": [_line(t) for t in left if not t["mine"] and spelled & set(_owners(t["who"]))]}


def _of_person(p: dict, name: str, every: list[dict]) -> dict:
    full = name if len(_words(name)) > len(_words(p["name"])) else p["name"]  # the calendar may know the surname
    how, last = "Last spoke", p["calls"][0] if p["calls"] else None
    if not last:  # never heard under that name, but they took something on in this one: say no more than that
        took = {t["note"] for t in todos.items(states=("open", "done")) if any(_same(o, p["name"]) for o in _owners(t["who"]))}
        how, last = "Last came up", next((n for n in every if n["path"] in took), None)
    return {"who": full, "people": [full], "how": how, "last": last, "mine": p["mine"], "theirs": p["theirs"]}


def _of_meeting(last: dict, people: list[str]) -> dict:
    """What the last meeting of a group left open."""
    left = [t for t in todos.items() if t["note"] == last["path"]]
    who = "".join(people) if len(people) < 2 else f"{', '.join(people[:-1])} and {people[-1]}" if len(people) < 4 \
        else f"{people[0]}, {people[1]} and {len(people) - 2} others"
    return {"who": who, "people": people, "how": "Last time", "last": last, "mine": [_line(t) for t in left if t["mine"]],
            "theirs": [_line(t, whose=True) for t in left if not t["mine"] and t["who"]]}


def _first_sentences(text: str, most: int = 220) -> str:
    out = ""
    for s in re.split(r"(?<=[.!?])\s+", text):
        if out and len(out) + len(s) > most:
            break
        out = f"{out} {s}".strip()
    return out if len(out) <= most + 40 else out[:most].rsplit(" ", 1)[0] + "…"


def _known(every: list[dict]) -> list[str]:
    """Everybody the notes name: who talked, and who took something on."""
    names = [w for n in every for w in n["who"]] + [p for t in todos.items(states=("open", "done")) if not t["mine"] for p in _owners(t["who"])]
    return [k for k in dict.fromkeys(names) if not _same(k, core.owner()) and _words(k)[0] not in GENERAL]  # "The design team" is nobody


def find(title: str = "", people=()) -> dict | None:
    """What there is to know before a call with these people and this title; None when nothing surely belongs to it."""
    every = notes()
    names = [p for p in dict.fromkeys(map(person, people or ())) if p and not _same(p, core.owner())]
    known = _known(every)
    got = None
    try:
        # a first name in the title is somebody the notes know, or it would not have been found there
        names = names or [max(_spelled(p, known), key=lambda s: (len(_words(s)), s)) for p in _in_title(title, known)]
        if len(names) == 1:
            one = _person(names[0], every, known)
            if one and STRANGERS & set(_words(title)) and len(_words(one["name"])) < 2:
                one = None  # an interview: the Tom of the notes, who has no surname there, is probably another
            got = _of_person(one, names[0], every) if one else None
        elif names:
            last = _by_title(title, names, every) or _by_group(names, every)
            got = _of_meeting(last, names) if last else None
            if not got and len(names) <= 3:  # a small round in which one is known: what is open with that one is still true
                met = [(one, p) for one, p in ((_person(p, every, known), p) for p in names) if one]
                got = _of_person(*met[0], every) if len(met) == 1 else None
    except Two:
        return None
    if not got:
        last = _by_title(title, names, every)
        got = _of_meeting(last, names) if last else None
    if not got or not (got["last"] or got["mine"] or got["theirs"]):
        return None
    last = got.pop("last")
    return {**got, "title": title, "last": last and {k: last[k] for k in ("note", "title", "app", "at", "day")},
            "decided": last["decided"] if last else [], "summary": _first_sentences(last["summary"]) if last else ""}


def day_of(at: float) -> str:
    """ "today", "yesterday" or "Friday 18 December", with the year when it is another one."""
    then, now = time.localtime(at), time.localtime()
    if then[:3] == now[:3]:
        return "today"
    if then[:3] == time.localtime(time.time() - 86400)[:3]:
        return "yesterday"
    return time.strftime("%A ", then) + str(then.tm_mday) + time.strftime(" %B" if then.tm_year == now.tm_year else " %B %Y", then)


def in_words(card: dict) -> str:
    """The card as text, for the model to answer from."""
    owner, last = core.owner(), card["last"]
    out = [card["who"] or card["title"]]
    if last:
        out.append(f"{card['how']}: {day_of(last['at'])} at {time.strftime('%H:%M', time.localtime(last['at']))}, \"{last['title']}\" (its note: {last['note'][:-3]})")
    if card["decided"]:
        out += ["Decided then:"] + [f"- {d}" for d in card["decided"][:6]]
    elif card["summary"]:
        out.append(f"It was about: {card['summary']}")
    group = len(card["people"]) != 1
    out += [f"{owner} promised, and it is not ticked off:"] + ([f"- {x}" for x in card["mine"][:8]] or ["- nothing"])
    out += [f"{'Others' if group else card['who']} promised, and it is not ticked off:"] + ([f"- {x}" for x in card["theirs"][:8]] or ["- nothing"])
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------- the calendar

def events() -> list[dict] | None:
    """What is in his calendars today and tomorrow, from the app: [{"title", "start", "end", "people", "all_day",
    "calendar"}]. None when there is no app that could tell.

    macOS asks once whether that is allowed. The question may only come up while he is waiting for an answer: something
    that runs by itself (a routine at nine in the morning) has nobody to stream to, and is told that it is not allowed."""
    ask = core.NOTICE.get("emit") is not None and not getattr(core._run_state, "alone", False)
    try:
        token = (core.CONFIG_DIR / "hands-token").read_text().strip()
        req = urllib.request.Request(HANDS_URL + "/calendar", data=json.dumps({"ask": ask}).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=12) as r:
            got = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read()).get("error", "")
        except ValueError:
            why = ""
        if e.code == 409 and why:
            raise RuntimeError(why) from None
        return None
    except (OSError, ValueError):
        return None
    return sorted(got.get("events") or [], key=lambda e: (e["start"], e["title"]))


def as_list(every: list[dict]) -> str:
    """The calendar as text: one line for each meeting."""
    out = []
    for e in every:
        start, today = time.localtime(e["start"]), time.localtime()
        day = "Today" if start[:3] <= today[:3] else "Tomorrow"
        when = "all day" if e.get("all_day") else f"{time.strftime('%H:%M', start)}-{time.strftime('%H:%M', time.localtime(e['end']))}"
        people = [p for p in map(person, e.get("people") or []) if p and not _same(p, core.owner())]
        out.append(f"{day} {when}: {e['title']}" + (f", with {', '.join(people[:6])}" + (f" and {len(people) - 6} more" if len(people) > 6 else "") if people else "")
                   + (f" [{e['calendar']}]" if e.get("calendar") else ""))
    return "\n".join(out) or "Nothing in the calendar today or tomorrow."


def calendar_text() -> str:
    """For the day brief: the calendar through the app, which sees repeating meetings too; the older script where the
    app cannot tell."""
    got = events()
    if got is not None:
        return as_list(got)
    if getattr(core._run_state, "alone", False):  # the script may bring up a question of macOS's as well
        raise RuntimeError("The calendar could not be read: the Righthand app did not answer.")
    return core.call_tool("skill_calendar_today", {}, limit=None)


def prepare(who: str) -> str:
    """ "Prepare me for the call with Tom", and with nobody named: for the next call in the calendar."""
    who = " ".join(who.split())
    if who:
        got = find(who, [who]) or find(who)
        if got:
            return in_words({**got, "title": who})
        try:
            _spelled(person(who) or who, _known(notes()))
        except Two as two:
            raise RuntimeError(f"Several people are called {who}: {two}. Ask which one is meant.") from None
        return f"Nothing in the meeting notes is surely about {who}. (Nobody by that name has talked in a recorded call or taken something on, and no meeting has that title.)"
    coming = events()
    if coming is None:
        raise RuntimeError("The calendar cannot be read just now: the Righthand app is not answering. Say who the call is with.")
    coming = [e for e in coming if not e.get("all_day") and e["end"] > time.time()]
    if not coming:
        return "No more meetings in the calendar today or tomorrow."
    said = []
    for e in coming[:8]:
        got = find(e["title"], e.get("people") or [])
        if got:
            return "\n".join([*said, f"The next one with something in the notes: {as_list([e])}", in_words(got)])
        said = ["Earlier meetings, with nothing in the notes about them:"] if not said else said
        said.append(f"- {as_list([e])}")
    return "\n".join(said)

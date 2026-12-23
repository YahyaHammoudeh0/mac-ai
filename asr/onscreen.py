"""Who was talking, as the call window itself showed it.

Teams, Meet and Zoom mix everybody else into one sound track, but they show on screen who is speaking. While a call is
recorded, the recorder (the app on this Mac, recorder_linux.py on a laptop) looks at the call window and adds a line to
`who.jsonl` in the meeting's folder whenever that changes, and every few seconds while it does not:

    {"at": 12.4, "speaking": ["Priya Nair"], "here": ["Priya Nair", "Tom Berg"]}

`at` is in seconds of the recording. `here`, where the app tells it, is who else is in sight. `blind` means that the
window cannot be seen just now: that nobody is named then says nothing. `guess` means that a name was read off a picture
of the window, because the app does not tell it, and may be off by a letter. `others` means that the app lists only the
other people, so that somebody with the owner's name is somebody else.

A wrong name is worse than none, so whatever is not clear stays "Others" or is left to the voices (speakers.py).

Only names and times are kept, never a picture. The names are typed by strangers, so they are cleaned before they go
anywhere: into the transcript, the notes or a prompt. No model and no packages are needed here.
"""
from __future__ import annotations

import difflib
import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

import speakers

FILE = "who.jsonl"
OTHERS = "Others"
HOLDS_S = 5.0        # a line counts until the next one, but no longer than this: they come every three seconds
MOST = 100           # people in one line: as many as Teams for Linux tells of
MAX_LINES = 100_000  # a day of changes; more is not a meeting
SAME = 0.7           # this much of a voice's named speech must carry one name before the voice is taken to be that person
SAME_S = 5.0         # and at least this many seconds of it,
SAME_PART = 0.2      # and this much of all it said: two people may sound like one
UNSEEN = 0.15        # with one name in sight, this much speech while it was not lit means that somebody else is there
STILL_S = 60.0       # a frame without a break this long, whose name was only read off the picture, is a box on a slide
LAGS = [i / 10 for i in range(-5, 31)]  # the window shows a voice this much later than it is heard (or earlier)
USUAL_LAG = 0.3

# What call apps write where a name belongs when they do not know it, and words that sit where names sit.
_NOT_A_NAME = re.compile(
    r"(?:unknown|unbekannt\w*|guest|gast|user|participants?|teilnehmer\w*|someone|anonymous|you|me|others?|speaker|presenter|organi[sz]er|"
    r"meeting|call|mute|unmute|muted|unmuted|camera|microphone|mic|video|share|sharing|screen|chat|people|more options|options|"
    r"pin|unpin|spotlight|leave|join|recording|meeting room|conference room)(?: (?:user|guest|participant|caller|speaker|room|\d+))*", re.I)
# Characters that show nothing, though they count as letters or marks: "Me" with one of them would look like the owner.
_UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\U000e0000-\U000e01ef]")
_REMARK = re.compile(r"\s*[(\[][^()\[\]]{0,40}[)\]]")  # "(Guest)", "(External)", "(Unverified)"


def clean(name) -> str:
    """A person's name as a call app shows it, made fit for a transcript; "" for anything that is not one."""
    if not isinstance(name, str) or len(name) > 200:
        return ""
    name = unicodedata.normalize("NFKC", _UNSEEN.sub("", name)).replace("’", "'")
    name = _REMARK.sub("", name).split("|")[0]
    if name.count(",") == 1:  # "Nair, Priya"
        last, first = (p.strip() for p in name.split(","))
        name = f"{first} {last}" if first and last else first or last
    # letters, marks and digits of any script, and what joins them in names: no markup, no line ends, no hidden marks
    name = "".join(c if unicodedata.category(c)[0] in "LM" or unicodedata.category(c) == "Nd" or c in "'-. " else " " for c in name)
    name = " ".join(name.split()).strip("-. '")
    if len(name) > 40:
        name = name[:41].rsplit(" ", 1)[0] if " " in name[:41] else ""
    if len(name.split()) > 5 or sum(unicodedata.category(c)[0] == "L" for c in name) < 2 or _NOT_A_NAME.fullmatch(name):
        return ""
    return name


def is_owner(name: str, owner: str) -> bool:
    """His own tile lights up too when he talks. "Ingrid" and "Ingrid Moe" are the same person."""
    a, b = name.casefold().split(), owner.casefold().split()
    return bool(a and b) and (a[:len(b)] == b or b[:len(a)] == a)


def line(data) -> dict | None:
    """What a recorder wrote or sent, checked and cleaned; None if it is not usable."""
    if not isinstance(data, dict) or isinstance(data.get("at"), bool) or not isinstance(data.get("at"), (int, float)):
        return None
    if not math.isfinite(data["at"]) or not 0 <= data["at"] < 86400:
        return None

    def names(key: str) -> list[str]:
        v = data.get(key)
        return list(dict.fromkeys(n for n in map(clean, v[:MOST]) if n)) if isinstance(v, list) else []

    talking = data.get("speaking")
    entry = {"at": round(float(data["at"]), 2), "speaking": names("speaking"), "here": names("here"),
             **{k: data.get(k) is True for k in ("blind", "guess", "others")},
             "nameless": isinstance(talking, list) and any(not clean(n) for n in talking[:MOST])}
    if entry["guess"] and len(entry["speaking"]) > 3:  # so many at once are not people talking but boxes on a slide
        entry.update(speaking=[], nameless=True)
    return entry


def add(session: Path, data) -> bool:
    entry = line(data)
    if entry is None:
        return False
    with open(session / FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return True


def read(session: Path) -> list[dict]:
    """The lines of a meeting, in order of time. A line that is broken (the last one, perhaps) is left out."""
    out = []
    try:
        with open(session / FILE, encoding="utf-8", errors="replace") as f:
            for n, raw in enumerate(f):
                if n >= MAX_LINES:
                    break
                try:
                    entry = line(json.loads(raw))
                except ValueError:
                    continue
                if entry:
                    out.append(entry)
    except OSError:
        return []
    if not any(e["speaking"] for e in out):
        return []  # nobody was ever named: as if there had been no window
    return same_spelling(sorted(out, key=lambda e: e["at"]))


def same_spelling(lines: list[dict]) -> list[dict]:
    """"Priva Nair", read off a picture once, is the "Priya Nair" of all the other times. Names that the app told are
    never touched: Sara Ahmed and Sarah Ahmed may both be in the call."""
    told = {n for e in lines if not e["guess"] for n in e["speaking"] + e["here"]}
    often = Counter(n for e in lines for n in e["speaking"])
    is_really: dict[str, str] = {}
    for name in sorted((n for n in often if n not in told), key=lambda n: often[n]):
        like = [n for n in often if n != name and n not in is_really and often[name] <= 3 and often[n] >= 10 * often[name]
                and difflib.SequenceMatcher(None, n.casefold(), name.casefold()).ratio() >= 0.8]
        if like:
            is_really[name] = max(like, key=lambda n: often[n])
    if is_really:
        for e in lines:
            e["speaking"] = list(dict.fromkeys(is_really.get(n, n) for n in e["speaking"]))
    return lines


def spans(lines: list[dict], owner: str) -> list[list]:
    """[start, end, name] for every stretch in which the window showed somebody else speaking."""
    out: list[list] = []
    going: dict[str, list] = {}
    for e, after in zip(lines, lines[1:] + [None]):
        until = min(after["at"], e["at"] + HOLDS_S) if after else e["at"] + 1.0
        for name in e["speaking"]:
            if until <= e["at"] or is_owner(name, owner) and not e["others"]:
                continue
            last = going.get(name)
            if last and e["at"] - last[1] <= 0.05:
                last[1] = until
            else:
                going[name] = [e["at"], until, name]
                out.append(going[name])
    return sorted(out)


def newest(shown: list[list]) -> list[list]:
    """The same without two at a time: whoever lit up last has the word, until that frame goes out. Mostly that is who
    cut in. And a coloured box on a slide that is being shared looks like a frame that never goes out: it must not
    take the words of everybody who talks about it."""
    edges = sorted({t for a, b, _ in shown for t in (a, b)})
    out: list[list] = []
    going: list[list] = []
    waiting = sorted(shown)
    for a, b in zip(edges, edges[1:]):
        going = [s for s in going if s[1] > a]
        while waiting and waiting[0][0] <= a:
            going.append(waiting.pop(0))
        if going:
            name = max(going, key=lambda s: s[0])[2]
            if out and out[-1][2] == name and out[-1][1] == a:
                out[-1][1] = b
            else:
                out.append([a, b, name])
    return out


def alone(lines: list[dict], shown: list[list], heard: list[tuple], voices: list[list], late: float) -> bool:
    """Whether the one name that was ever shown is the only other person: no other name was in sight, the owner's
    included, most of what was heard was said while it was lit, hardly anything while the window was seen and it was not,
    and the voices do not speak against it. Then what was said while nobody could see the window is theirs too."""
    names = {n for e in lines for n in e["here"] + e["speaking"]}
    if len(names) != 1 or any(e["nameless"] for e in lines) or speakers.people(voices):
        return False
    said = _union(heard)
    every, lit = sum(b - a for a, b in said), _union((a, b) for a, b, _ in shown)
    watched = _union((e["at"] - late, min(after["at"], e["at"] + HOLDS_S) - late) for e, after in zip(lines, lines[1:]) if not e["blind"])
    dark = [(a, b) for s, e in watched for a, b in _without(s, e, lit)]
    return _shared(said, lit) >= 0.6 * every > 0 and _shared(said, _union(dark)) <= UNSEEN * every


def _shared(a: list[tuple], b: list[tuple]) -> float:
    """Seconds that two lists of [start, end], each in order and without overlaps, have in common."""
    i = j = 0
    total = 0.0
    while i < len(a) and j < len(b):
        total += max(0.0, min(a[i][1], b[j][1]) - max(a[i][0], b[j][0]))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _union(pairs) -> list[tuple]:
    out: list[list] = []
    for a, b in sorted(pairs):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        elif b > a:
            out.append([a, b])
    return [tuple(p) for p in out]


def lag(shown: list[list], heard: list[tuple]) -> float:
    """How much later the window shows a voice than the recording has it: the shift at which most of what was heard is
    covered by a name. A clear winner is needed; one long monologue says nothing about it."""
    lit, heard = _union((a, b) for a, b, _ in shown), _union(heard)
    if not lit or not heard:
        return 0.0
    score = {d: _shared([(a - d, b - d) for a, b in lit], heard) for d in LAGS}
    best = max(score.values())
    if best - min(score.values()) < 1.0:
        return USUAL_LAG
    good = [d for d in LAGS if score[d] >= best - 0.05]
    return min(good, key=lambda d: abs(d - USUAL_LAG))


def voices_to_names(voices: list[list], shown: list[list], watched: list[tuple] = ()) -> dict[int, str]:
    """Which person each voice is, for the times when the window showed nobody. Several voices may be one person (a
    headset, then the loudspeaker); one voice is never two people. watched: when the window was seen. A voice that was
    heard longer while the window was seen and did not show this person than while it did is not theirs alone."""
    out = {}
    for v in {s[2] for s in voices}:
        mine = _union((a, b) for a, b, w in voices if w == v)
        by = {n: _shared(mine, _union((a, b) for a, b, m in shown if m == n)) for n in {s[2] for s in shown}}
        best = max(by, key=lambda n: by[n], default="")
        theirs = _union((a, b) for a, b, m in shown if m == best)
        without = _shared(mine, [p for s, e in watched for p in _without(s, e, theirs)])
        if best and by[best] >= max(SAME_S, SAME * sum(by.values()), SAME_PART * sum(b - a for a, b in mine), without):
            out[v] = best
    return out


def label(segs: list[dict], lines: list[dict], voices: list[list], owner: str) -> list[dict] | None:
    """The others' part of the transcript with the names the window showed; None if it showed none, so that the voices
    alone decide. The same words come out as went in, in the same order (speakers.label promises the same)."""
    guessed = {n for e in lines if e["guess"] for n in e["speaking"]}
    shown = newest([s for s in spans(lines, owner) if s[2] not in guessed or s[1] - s[0] < STILL_S])
    if not shown:
        return None
    heard = [(w[0], w[1]) for s in segs for w in s.get("words") or [(s["start"], s["end"])]]
    late = lag(shown, heard)
    shown = [[a - late, b - late, n] for a, b, n in shown]
    if alone(lines, shown, heard, voices, late):
        return [{"who": shown[0][2], "start": s["start"], "end": s["end"], "text": s["text"]} for s in segs]
    known = voices_to_names(voices, shown, _union((e["at"] - late, min(after["at"], e["at"] + HOLDS_S) - late) for e, after in zip(lines, lines[1:]) if not e["blind"]))
    # Where the window showed nobody, a voice that was named elsewhere speaks for itself. A voice without a name stays
    # apart from the named people as "Speaker 1", if it is one of those that clearly took part.
    lit = _union((a, b) for a, b, _ in shown)
    real = set(speakers.people(voices))
    rest = [[a, b, known.get(v, v)] for s, e, v in voices if v in known or v in real for a, b in _without(s, e, lit)]
    pieces = [p for s in segs for p in speakers._split(s, sorted(shown + rest, key=lambda s: (s[0], s[1])))]
    numbers = list(dict.fromkeys(p["voice"] for p in pieces if isinstance(p["voice"], int)))
    enough = {v for v in numbers if sum(len(p["text"].split()) for p in pieces if p["voice"] == v) >= speakers.MIN_WORDS}
    numbers = [v for v in numbers if v in enough]

    def who(v) -> str:
        return v if isinstance(v, str) else f"Speaker {numbers.index(v) + 1}" if v in enough else OTHERS
    return [{"who": who(p["voice"]), "start": p["start"], "end": p["end"], "text": p["text"]} for p in pieces]


def _without(start: float, end: float, taken: list[tuple]) -> list[tuple]:
    out = []
    for a, b in taken:
        if b <= start or a >= end:
            continue
        if a > start:
            out.append((start, a))
        start = max(start, b)
    return out + ([(start, end)] if end > start else [])


class Now:
    """For the captions while the call is on: who the window shows talking, read as the lines come in."""

    def __init__(self, session: Path, owner: str) -> None:
        self.file, self.owner, self.at, self.lines = session / FILE, owner, 0, []

    def who(self, start: float, end: float) -> str:
        """The name to put on something said from start to end; "" if the window did not say."""
        try:
            with open(self.file, "rb") as f:
                f.seek(self.at)
                new = f.read()
        except OSError:
            return ""
        done = new.rfind(b"\n") + 1
        self.at += done
        for raw in new[:done].splitlines():
            try:
                entry = line(json.loads(raw))
            except ValueError:
                continue
            if entry:
                self.lines.append(entry)
        near = [e for e in self.lines if start - HOLDS_S - 3 <= e["at"] <= end + 3]
        lit: dict[str, float] = {}
        for a, b, n in spans(near, self.owner):
            lit[n] = lit.get(n, 0) + max(0.0, min(b - USUAL_LAG, end) - max(a - USUAL_LAG, start))
        best = max(lit, key=lambda n: lit[n], default="")
        return best if best and lit[best] >= 0.6 * sum(lit.values()) and lit[best] >= min(0.4, 0.3 * (end - start)) else ""

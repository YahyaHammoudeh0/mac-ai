# righthand: role=hub
"""The people he has calls with, out of the meeting notes: which calls, what was promised either way, what was decided.

The notes are the only store, and nothing here changes one. Somebody was on a call when its transcript has them speaking
under their name ("**[00:07] Tom Berg:** ..."). A name that only owns an action item may be somebody who was merely spoken
of: such people are known too, but no call is counted for them.

One person, several spellings. "Berg, Tom", "TOM BERG" and "Tom Berg (Guest)" are the same words. A shorter name is the
person with the longer one ("Tom", "Tom B." and "Tom Berg") as long as nobody else fits it and the two never spoke in the
same call; in one note, a short name is first of all whoever speaks there under it. Everything else stays apart, another
alphabet too, until he says otherwise in the window. What he says is kept in ~/.config/righthand/people.json.

Whose promise is it? A to-do says who does it and seldom for whom, so only what is clear counts:
  he owes them    his to-do, if only the two of them spoke on that call, or if it says that it goes to them ("send Tom the
                  price list", "share the numbers with Tom", "get back to Tom"), or if both are to do it
  they owe him    their to-do, unless it says that it goes to somebody else and there were more people on the call, or
                  every voice there is known and theirs is not among them: who was not there has promised nothing
  the rest        every other to-do that names them ("ask Priya about Tom's numbers"): shown as that, claimed as neither
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from collections import Counter
from pathlib import Path

import core
import todos

FILE = core.CONFIG_DIR / "people.json"   # {"same": [["Tom Berg", "توم"]], "apart": [["Tom", "Tom Berg"]]}
ME = "me"
NOBODY = re.compile(r"(?:i|you|others?|they|them|we|us|everyone|everybody|all|both|each|anyone|someone|somebody|nobody|none|no one|tbd|tba|"
                    r"n a|unknown|unassigned|speakers?|guest|user|participants?|attendees?|caller|host|owner|client|customer|"
                    r"the .+|(?:.+ )?(?:team|group|department|company|staff))(?: \d+)?")
THE_OTHER = {"they", "them", "other", "others"}  # on a call with one other person, that is them
_REMARK = re.compile(r"\s*[(\[][^()\[\]]*[)\]]")
_MARKS = re.compile("[̀-ͯـً-ٰٟ]")  # accents, and what Arabic is written with or without
_WORD = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
_TITLES = {"dr", "mr", "mrs", "ms", "prof"}
_AND = re.compile(r"\s*(?:[/&+]|\band\b|\bor\b|(?<=\s)و(?=\s))\s*")
_STEM = re.compile(r"(\d{4}-\d\d-\d\d)(?: (\d\d)(\d\d))?(?: (.+?) - (.+)| (.+))?$")
_SAID = re.compile(r"(\*\*)?\[\d+(?::\d\d){1,2}\]\s*([^:*]{1,60}?)\s*:")
_lock = threading.Lock()
_read: dict[str, tuple[tuple, dict]] = {}   # note -> ((mtime, size), what it says)
_built: list = [None, None]                 # what the book below was made from, and the book


# ------------------------------------------------------------------------------------------ the notes

def _note(path: Path) -> dict:
    st = path.stat()
    if path.name in _read and _read[path.name][0] == (st.st_mtime_ns, st.st_size):
        return _read[path.name][1]
    m = _STEM.match(path.stem)
    at = time.strftime("%Y-%m-%dT%H:%M", time.localtime(st.st_mtime)) if not m else f"{m[1]}T{m[2]}:{m[3]}" if m[2] else m[1]
    n = {"note": str(path), "title": "", "at": at, "app": (m and m[4]) or "", "minutes": 0, "summary": "", "decisions": [],
         "voices": Counter(), "nameless": False}
    part = None
    for i, raw in enumerate(path.read_bytes().split(b"\n")):  # counted as todos.py and the window count them
        line = raw.decode("utf-8", "replace").strip()
        head = re.match(r"#{1,6}\s+(.+)", line)
        said = _SAID.match(line)
        if head:
            if part is None and not n["title"] and line.startswith("# "):
                n["title"] = head[1]
            else:
                part = head[1].lower()
        elif said and (said[1] or (part or "").startswith("transcript")):
            who = " ".join(said[2].split())
            if NOBODY.fullmatch(key(who)) or not key(who):
                n["nameless"] = True
            else:
                n["voices"][who] += 1
        elif part is None:
            length = re.search(r" · (\d+) min\b", line)
            n["minutes"] = int(length[1]) if length else n["minutes"]
        elif part.startswith("summary") and line:
            n["summary"] = f"{n['summary']} {line}".strip()
        elif part.startswith("decisions"):
            told = re.match(r"(?:[-*]|\d+[.)])\s+(.+)", line)
            if told and not re.fullmatch(r"none\b.{0,20}", told[1], re.I):
                n["decisions"].append({"text": told[1], "line": i})
    n["title"] = n["title"] or (m and (m[5] or m[6])) or path.stem
    _read[path.name] = ((st.st_mtime_ns, st.st_size), n)
    return n


# ------------------------------------------------------------------------------------------ names

def key(name: str) -> str:
    """What two spellings of the same words have in common: "Berg, Tom", "Tom BERG (Guest)" -> "tom berg"."""
    name = _REMARK.sub("", str(name))
    if name.count(",") == 1:
        last, first = name.split(",")
        name = f"{first} {last}"
    words = _WORD.findall(_fold(name))
    while len(words) > 1 and words[0] in _TITLES:
        words.pop(0)
    return " ".join(words)


def _fold(s: str) -> str:
    return _MARKS.sub("", unicodedata.normalize("NFKD", s.replace("’", "'"))).casefold()


def _shown(name: str) -> str:
    name = " ".join(_REMARK.sub("", name).split())
    return " ".join(p.strip() for p in reversed(name.split(","))) if name.count(",") == 1 else name


def _fits(short: str, long: str) -> bool:
    """Whether a name is the beginning of a longer one: "Tom", and "Tom B.", of "Tom Berg"."""
    a, b = short.split(), long.split()
    if not a or a == b or len(a) > len(b) or a[:-1] != b[:len(a) - 1]:
        return False
    end = b[len(a) - 1]
    return a[-1] == end or (len(a) > 1 and len(a[-1]) == 1 and end.startswith(a[-1]))


# ------------------------------------------------------------------------------------------ what a to-do says of whom it is for
# The words it goes by. The notes are written in English (asr/service.py asks for that), so these are; an Arabic "to"
# is understood as well. A phrase that is not here is not guessed at: the to-do is then among the rest.

_GIVE = set("send give show tell email e-mail mail message text call ring phone write reply answer bring pass hand pay update brief "
            "inform notify help invite meet thank offer lend forward owe".split())            # send Tom ...
_SEND = set("send share give show forward email e-mail mail write reply respond bring pass hand deliver return pay report present "
            "explain submit provide offer confirm introduce".split())                         # send ... to Tom
_MAKE = _SEND | set("draft prepare make build create fix order book buy print record translate arrange finish export collect".split())  # ... for Tom
_ASKS = {"ask", "remind", "chase", "wait"}    # what comes after these is somebody else's to do
_NOT_FOR = {"wait", "waiting", "look", "looking", "ask", "asking", "cover", "replacement", "search"}
_THE = set("the a an his her their some all this that it".split())
_DATES = set("january february march april may june july august september october november december "
             "monday tuesday wednesday thursday friday saturday sunday".split())


class _Text:
    """The words of a to-do, and for a name in it whether the thing goes to that person."""

    def __init__(self, text: str) -> None:
        self.text = text.replace("’", "'")
        self.at = [(m.start(), m.end()) for m in _WORD.finditer(self.text)]
        raw = [self.text[a:b] for a, b in self.at]
        self.of = [w.lower().endswith("'s") for w in raw]                 # "Tom's"
        raw = [w[:-2] if of else w for w, of in zip(raw, self.of)]
        self.low = [_fold(w) for w in raw]
        self.name = [w[0].isupper() or w[0].lower() == w[0].upper() for w in raw]  # could be one; Arabic has no capitals
        self.latin = [w[0].isupper() for w in raw]
        self.capitals = [w.isupper() and len(w) <= 5 for w in raw]        # PDF, API

    def between(self, i: int) -> str:
        """What stands between word i and the one before it, but for spaces."""
        return self.text[self.at[i - 1][1]:self.at[i][0]].strip()

    def near(self, i: int) -> bool:
        return i > 0 and not self.between(i)

    def _does(self, v: int) -> bool:
        """Whether word v is what is to be done, not a word of what it is done to: "Find the file and send ..."."""
        if v and self.low[0] in _ASKS:
            return False
        return v == 0 or not self.near(v) or self.low[v - 1] in ("and", "then", "also", "please") or (v == 1 and self.low[0] in ("to", "will"))

    def goes_to(self, i: int, j: int, known: bool = True) -> bool:
        """Whether words i to j, a name, are who gets it. known: somebody of the notes, and not just a word with a capital."""
        if self.of[j - 1] or not self.near(i):
            return False
        before, low = self.low[i - 1], self.low
        after = low[j] if j < len(low) else ""
        did = {low[v] for v in range(i - 1) if self._does(v)}
        if before == "to":
            return bool(did & _SEND) or low[i - 2:i - 1] == ["back"]
        if before == "with":
            return "share" in did
        if before == "for":
            return known and bool(did & _MAKE) and low[i - 2] not in _NOT_FOR
        if before in ("الي", "الى", "ل"):
            return True
        if not self._does(i - 1):
            return False
        return (before in _GIVE and (known or after in _THE)) or (before == "let" and after == "know")


# ------------------------------------------------------------------------------------------ who is who

class _Book:
    """Everybody in the notes as they are now, and what there is between them and him."""

    def __init__(self, notes: list[dict], every: list[dict], kept: dict, owner: str) -> None:
        self.notes = {Path(n["note"]).name: n for n in notes}
        self.said: dict[str, Counter] = {}      # spelling -> how it is written, and how often
        self.heard: dict[str, set] = {}         # spelling -> the notes it speaks in
        for name, n in self.notes.items():
            n["keys"] = {key(v): v for v in n["voices"] if key(v) != ME}
            for k, v in n["keys"].items():
                self._saw(k, v, n["voices"][v])
                self.heard.setdefault(k, set()).add(name)
        self.whole = set(self.said) | {key(name) for t in every for name in _AND.split(t["who"]) if "," not in name}
        rows = [(t, *self._owners(t)) for t in every if Path(t["note"]).name in self.notes]
        for _, own, _ in rows:
            for k, name in own.items():
                if k != ME and not NOBODY.fullmatch(k):
                    self._saw(k, name)
        self._group(kept, "" if owner == "the user" else key(owner))
        self.firsts: dict[str, set] = {}
        for k in self.group:
            self.firsts.setdefault(k.split()[0], set()).add(k)
        self.people: dict[int, dict] = {}
        self._calls()
        for row in rows:
            self._put(*row)
        self._finish()

    def _saw(self, k: str, name: str, times: int = 1) -> None:
        self.said.setdefault(k, Counter())[_shown(name)] += times

    def _owners(self, t: dict) -> tuple[dict, str]:
        """{spelling: name} of those who are to do it, and what. todos.py knows an owner by the capital letter, which
        Arabic does not have: there it is one if somebody of that name has spoken."""
        who, text = t["who"], t["text"]
        if not who:
            m = re.match(r"\**([^:*]{2,40}?)\**:\**\s+(.+)", text)
            if not m or not any(key(m[1]) in (ME, k, k.split()[0]) for k in self.heard):
                return {}, text
            who, text = m[1], m[2]
        out = {}
        for part in _AND.split(who):
            # "Berg, Tom" is one person if there is a Tom Berg, and otherwise two
            for name in [part] if key(part) in self.whole else part.split(","):
                if key(name):
                    out[ME if key(name) == "i" else key(name)] = name.strip()
        return out, text

    def _group(self, kept: dict, own: str) -> None:
        self.group: dict[str, set] = {k: {k} for k in [*self.said, ME, *([own] if own else [])]}
        self.parted = {frozenset(map(key, pair)) for pair in kept["apart"]}
        for same in kept["same"]:
            there = [k for k in map(key, same) if k in self.group]
            for k in there[1:]:
                self._join(there[0], k)
        if own:  # "Ingrid" and "Ingrid Moe" are both him; but his own voice is "Me", so one who is heard as Ingrid Berg is not
            for k in list(self.group):
                if (k == own or (k not in self.heard and _fits(own, k))) and not self._parted(k, ME):
                    self._join(ME, k)
        for k in sorted(self.group, key=lambda k: (-len(k.split()), len(k.split()[-1]) == 1, k)):  # the longest first
            theirs = {id(self.group[j]): j for j in self.group if _fits(k, j)}
            j = next(iter(theirs.values())) if len(theirs) == 1 else k
            if ME not in self.group[k] and self.group[k] is not self.group[j] and not self._parted(k, j) and not self._met(k, j):
                self._join(j, k)

    def _join(self, a: str, b: str) -> None:
        if self.group[a] is not self.group[b]:
            self.group[a] |= self.group[b]
            for k in self.group[b]:
                self.group[k] = self.group[a]

    def _parted(self, a: str, b: str) -> bool:
        """He has said that these are two people."""
        return any(frozenset((x, y)) in self.parted for x in self.group.get(a, ()) for y in self.group.get(b, ()))

    def _met(self, a: str, b: str) -> bool:
        """Both spoke in one call: two people then, however alike the names."""
        return any(self.heard.get(x, set()) & self.heard.get(y, set()) for x in self.group[a] for y in self.group[b])

    def _means(self, k: str, n: dict) -> set | None:
        """The person a name means in a note: whoever speaks there under it, or else the one it is everywhere."""
        if k not in n["keys"]:
            here = {id(self.group[v]): self.group[v] for v in n["keys"] if _fits(k, v) and not self._parted(k, v)}
            if len(here) == 1:
                return next(iter(here.values()))
        return self.group.get(k)

    def _first(self, w: str, n: dict) -> set | None:
        """The person called by a first name; None when it could be more than one."""
        for those in ([v for v in n["keys"] if v.split()[0] == w], self.firsts.get(w, ())):
            by = {id(self.group[k]): self.group[k] for k in those if not self._parted(w, k)}
            if by:
                return next(iter(by.values())) if len(by) == 1 else None
        return None

    def _named(self, text: str, n: dict) -> tuple[list[set], list[set], bool]:
        """Who is named in a to-do, who of them gets it, and whether it goes to somebody who is not known here."""
        t, i = _Text(text), 0
        named: list[set] = []
        gets: list[set] = []
        other, last, took = False, -1, False     # last, took: where the name before this one ended, and whether they get it
        while i < len(t.low):
            who, size, lead = None, 1, ""
            for size in (4, 3, 2):
                k = " ".join(t.low[i:i + size])
                if i + size <= len(t.low) and t.name[i] and k in self.group and all(map(t.near, range(i + 1, i + size))):
                    who = self._means(k, n)
                    break
            else:
                size, w = 1, t.low[i]
                if w == ME:
                    who = self.group[ME]
                elif t.name[i] and w not in _DATES and (i or t.of[i]):  # a to-do begins with what to do: "Mark the ..."
                    who = self._first(w, n)
                if not who and len(w) > 3 and w[0] in "لو":             # "to Tom" and "and Tom" are one word in Arabic
                    who = self._first(w[1:], n)
                    lead = w[0] if who else ""
            j = i + size
            surname = (size == 1 and not t.of[i] and j < len(t.low) and t.latin[i] and t.latin[j] and t.near(j)
                       and not t.capitals[j] and t.low[j] not in self.firsts and t.low[j] not in _DATES)
            if who and not surname:
                # "send Tom, Priya and Ingrid the list"
                also = took and (last == i and (lead == "و" or t.between(i) in (",", "&", "/", "+"))
                                 or last == i - 1 and t.low[last] in ("and", "و"))
                it = not t.of[j - 1] and (also or lead == "ل" or t.goes_to(i, j))
                named.append(who)
                gets += [who] if it else []
                last, took = j, it
            elif i and t.latin[i] and t.low[i] not in _DATES and t.goes_to(i, i + 1 + surname, known=False):
                other = True                     # "send Sara the list", "to Tom Hansen", whom nobody has heard of
                j = i + 1 + surname
            i = j
        return named, gets, other

    # ---- what there is between them

    def _person(self, who: set) -> dict:
        return self.people.setdefault(id(who), {"group": who, "used": Counter(), "calls": [], "named": [], "mine": [], "theirs": [], "rest": []})

    def _calls(self) -> None:
        for n in self.notes.values():
            for k in n["keys"]:
                p = self._person(self.group[k])
                p["used"][k] += n["voices"][n["keys"][k]]
                if n not in p["calls"]:
                    p["calls"].append(n)

    def _put(self, t: dict, own: dict, text: str) -> None:
        n, me = self.notes[Path(t["note"]).name], self.group[ME]
        on = {id(self.group[k]): self.group[k] for k in n["keys"]}
        on.pop(id(me), None)
        two = next(iter(on.values())) if len(on) == 1 and not n["nameless"] else None  # the only other one who spoke
        do = []
        for k in own:
            who = two if k in THE_OTHER else None if NOBODY.fullmatch(k) else self._means(k, n)
            if who is None:
                continue
            do.append(who)
            if who is not me:
                p = self._person(who)
                p["used"][k] += k in self.said
                if t["state"] != "dropped" and n not in p["calls"] and n not in p["named"]:
                    p["named"].append(n)
        named, gets, other = self._named(text, n)
        t = {**t, "text": text}

        def among(who: set, those: list) -> bool:
            return any(x is who for x in those)
        seen: list = [me]
        for who in [*do, *named, *([two] if two and among(me, do) else [])]:
            if among(who, seen):
                continue
            seen.append(who)
            if among(me, do):
                side = "mine" if who is two or among(who, do) or among(who, gets) else "rest"
            elif among(who, do):
                away = other or any(x is not who and x is not me for x in gets)
                there = n["nameless"] or id(who) in on or not on
                side = "theirs" if who is two or there and (among(me, gets) or not away) else "rest"
            else:
                side = "rest"
            self._person(who)[side].append(t)

    def _finish(self) -> None:
        """Names for the people, and those out that are nobody: himself, and spellings that are used up elsewhere."""
        self.people = {i: p for i, p in self.people.items() if ME not in p["group"] and (p["calls"] or p["named"])}
        for p in self.people.values():
            def fullest(k: str) -> tuple:
                words = k.split()
                return len(words) - 0.5 * (len(words) > 1 and len(words[-1]) == 1), p["used"][k], k
            ways = sorted((k for k in p["used"] if p["used"][k]), key=fullest, reverse=True)
            p["key"] = ways[0]
            p["name"] = self.written(ways[0])
            p["also"] = [self.written(k) for k in ways[1:]]
        for p in self.people.values():
            k = p["key"]
            p["maybe"] = sorted({q["name"] for q in self.people.values() if q is not p for j in q["used"]
                                 if _fits(k, j) and not self._parted(k, j) and not self._met(k, j)})

    def written(self, k: str) -> str:
        """The way it is mostly written, "Tom Berg" before "TOM BERG" and "tom berg"."""
        return max(self.said[k], key=lambda s: (s != s.upper() and s != s.lower() or s.upper() == s.lower(), self.said[k][s], s))

    def find(self, name: str) -> list[dict]:
        """Who is meant by a name: one, none, or the several it could be. An e-mail address will do ("tom.berg@...")."""
        k = key(re.sub(r"[._+\d]+", " ", name.split("@")[0]) if "@" in name else name)
        if not k:
            return []
        there = self.people.get(id(self.group.get(k)))
        if there:
            return [there]
        longer = [p for p in self.people.values() if any(_fits(k, j) for j in p["group"])]
        # asked for Tom Berg, and the notes only ever say Tom: that is him, if they know no other
        others = [j for p in self.people.values() for j in p["group"] if j.split()[0] == k.split()[0] and not _fits(j, k)]
        return longer or ([] if others else [p for p in self.people.values() if any(_fits(j, k) for j in p["group"])])


# ------------------------------------------------------------------------------------------ what he has said about it

def _kept() -> dict:
    """Which names he has joined and taken apart. A file that cannot be read is not an empty one: it is not written over."""
    try:
        d = json.loads(FILE.read_text("utf-8"))
        return {w: [[str(name) for name in names] for names in d.get(w) or [] if len(names) > 1] for w in ("same", "apart")}
    except FileNotFoundError:
        return {"same": [], "apart": []}
    except (OSError, ValueError, AttributeError, TypeError):
        raise RuntimeError(f"Which names are one person ({FILE}) cannot be read. Nothing was changed.") from None


def _keep(same: list, apart: list) -> None:
    core.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    real = FILE.resolve()
    tmp = real.with_name(real.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps({"same": same, "apart": apart}, ensure_ascii=False, indent=1) + "\n")
    os.replace(tmp, real)


def join(a: str, b: str) -> str:
    """Two entries are one person from now on. b may be "Me": then the name is his own. The name they go by now."""
    with _lock:
        kept, book = _kept(), _book()
        two = [book.find(a), book.find(b)] if key(b) != ME else [book.find(a), [{"name": "Me", "group": book.group[ME]}]]
        if any(len(p) != 1 for p in two):
            raise RuntimeError(f"Nobody is called {a if len(two[0]) != 1 else b} in the notes.")
        x, y = two[0][0], two[1][0]
        if x is y:
            raise RuntimeError(f"{a} and {b} are one person already.")
        keys = {key(x["name"]), key(y["name"])}
        same, one = [], [x["name"], y["name"]]
        for s in kept["same"]:
            if keys & set(map(key, s)):
                one += [n for n in s if key(n) not in set(map(key, one))]
            else:
                same.append(s)
        apart = [p for p in kept["apart"] if not ({key(p[0]), key(p[-1])} <= x["group"] | y["group"])]
        _keep([*same, one], apart)
        now = _book()
        return next((p["name"] for p in now.people.values() if x["group"] <= p["group"]), "Me")


def part(spelling: str, of: str = "") -> str:
    """One of the ways an entry is written is somebody else after all. The entry it is no longer part of. of: whose entry,
    as two can be written "Tom" in different notes."""
    with _lock:
        kept, book = _kept(), _book()
        k = key(spelling)
        p = next((p for p in book.people.values() if p["used"][k] and (not of or p["name"] == of)), None)
        rest = [j for j in p["used"] if p["used"][j] and j != k] if p else [ME] if k in his_own(kept) else []
        if not rest:
            raise RuntimeError(f"{spelling} is not joined with anybody.")
        names = ["Me" if j == ME else book.written(j) for j in rest]
        same = [[n for n in s if key(n) != k] for s in kept["same"]]
        if same != kept["same"]:
            same.append(names)  # they may have been one person only through this name
        _keep([s for s in same if len(s) > 1], kept["apart"] + [[book.written(k), n] for n in names])
        return next((q["name"] for q in _book().people.values() if q["used"][rest[0]]), "Me")


def his_own(kept: dict) -> dict[str, str]:
    """{spelling: name} of the names he has said are himself."""
    return {key(n): n for s in kept["same"] if ME in map(key, s) for n in s if key(n) != ME}


def _book() -> _Book:
    """Made again only when a note, a to-do, his joins or his own name have changed."""
    notes, state = [], []
    for path in sorted(todos.MEETINGS_DIR.glob("*.md"), key=lambda p: p.name, reverse=True):
        try:
            notes.append(_note(path))
            state.append((path.name, _read[path.name][0]))
        except OSError:
            continue
    try:
        kept = _kept()
    except RuntimeError:
        kept = {"same": [], "apart": []}
    state = [state, kept, core.owner()]
    if _built[0] != state:
        notes.sort(key=lambda n: n["at"], reverse=True)
        _built[:] = [state, _Book(notes, todos.items(states=tuple(todos.STATES)), kept, core.owner())]
    return _built[1]


# ------------------------------------------------------------------------------------------ asked for

def find(name: str) -> list[dict]:
    """The people a name can mean, with all there is about them; see _Book."""
    return _book().find(str(name))


def everybody() -> list[dict]:
    """All of them, those with calls first, by the last time."""
    return sorted(_book().people.values(), key=lambda p: (bool(p["calls"]), (p["calls"] or p["named"])[0]["at"]), reverse=True)


def about(name: str) -> dict | None:
    """What to know before talking to somebody, or None if the notes do not know them (or know several by that name).

    {"name": "Tom Berg",
     "calls":  [{"note": path of the note, "title", "at": "2026-12-18T10:00" ("2026-12-18" if the hour is not known), "summary"}],
     "mine":   [the open to-dos he owes them, as text, "send the price list (Thursday)"],
     "theirs": [those they owe him]}

    The newest call comes first. There may be no call at all: when a name is only known from action items."""
    hit = find(name)
    if len(hit) != 1:
        return None

    def still(which: str) -> list[str]:
        return [t["text"] + (f" ({t['due']})" if t["due"] else "") for t in hit[0][which] if t["state"] == "open"]
    return {"name": hit[0]["name"], "calls": [{k: n[k] for k in ("note", "title", "at", "summary")} for n in hit[0]["calls"]],
            "mine": still("mine"), "theirs": still("theirs")}


def for_window(name: str = "") -> dict:
    """What the People list shows, or with a name what there is about that one person."""
    if name:
        hit = find(name)
        if len(hit) != 1:
            return {"error": f"Nobody is called {name} in the notes."}
        p = hit[0]

        def call(n: dict) -> dict:
            return {k: n[k] for k in ("note", "title", "at", "app", "minutes", "summary")}
        return {"name": p["name"], "also": p["also"], "maybe": p["maybe"], "calls": [call(n) for n in p["calls"]],
                "named": [call(n) for n in p["named"]], **{w: [_todo(t) for t in p[w]] for w in ("mine", "theirs", "rest")},
                "decisions": [{**d, "note": n["note"], "title": n["title"], "at": n["at"]} for n in p["calls"] for d in n["decisions"]]}
    wrong, me = "", []
    try:
        me = list(his_own(_kept()).values())
    except RuntimeError as e:
        wrong = str(e).replace("Nothing was changed.", "Names you have joined show apart until it can.")
    return {"error": wrong, "me": me, "people": [{"name": p["name"], "also": p["also"], "calls": len(p["calls"]), "named": len(p["named"]),
                                        "last": (p["calls"] or p["named"])[0]["at"]} for p in everybody()]}


def _todo(t: dict) -> dict:
    return {k: t[k] for k in ("id", "text", "who", "mine", "due", "state", "day", "meeting", "note", "line")}

# righthand: role=hub
"""Find anything: one search over what Righthand already holds. What was said in meetings, their titles and to-dos, his
notes, kept conversations with Righthand, its memory, and the documentation of his GitHub projects that is kept ready.
No model is asked: the notch's ask field shows what it finds under every key he types.

The words are in SQLite's own full-text index, in one file only his account can read. The notes and the meetings stay
where they are; what changed is read again when the island opens (looking at the dates of five thousand files takes some
40 ms), and while he types no file is opened at all: only the index is asked.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, NamedTuple, Optional
from urllib.parse import quote

import core
import memory
import todos

FILE = Path.home() / "Library" / "Caches" / "righthand" / "find.sqlite"  # it can be made again at any time: not for backups
CONVERSATIONS = Path.home() / "Library" / "Application Support" / "Righthand" / "conversations.json"  # app/Conversations.swift
MADE_FOR = 1          # goes up when what is kept below changes: an index made for another number is made anew
MOST = 6
LONGEST = 400_000     # characters read of one note
LOOK_EVERY = 600      # seconds, when nobody opens the island


class Doc(NamedTuple):
    kind: str         # meeting | todo | note | conversation | memory | doc (a project's documentation)
    title: str
    at: float
    text: str         # line by line as in its source, so that a place in it is a line number
    spot: dict        # what it takes to open it
    done: bool = False


# ------------------------------------------------------------------------------------------------------------- words
# Marks that sit on or between letters and are left out as often as written: accents, Arabic vowels, the stretching line.
MARKS = "\u0300-\u036f\u0591-\u05bd\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06dc\u06df-\u06e8\u06ea-\u06ed\u0640\u200b-\u200f"
_marks = re.compile(f"[{MARKS}]")
_same = str.maketrans({"\u0649": "\u064a", "\u06cc": "\u064a",   # alef maksura and the Persian yeh: yeh
                       "\u0629": "\u0647", "\u06a9": "\u0643", "\u0671": "\u0627",   # teh marbuta: heh; the Persian kaf; alef wasla
                       **{chr(z + n): str(n) for z in (0x660, 0x6F0) for n in range(10)}})
WORD = re.compile(r"[^\W_]+")
WRITTEN = re.compile(rf"(?:[^\W_]|[{MARKS}])+")                   # a word as it stands in the text, marks and all
# "the", "and the", "for the" ... are part of the word in Arabic. Such a word is kept with them and without.
JOINED = re.compile(r"(?:[\u0648\u0641\u0628\u0643]?\u0627\u0644|\u0648?\u0644\u0644|\u0648)(\w{3,})")


def fold(text: str) -> str:
    """The same letters however they were written: no capitals, no accents, no Arabic vowels, one alef, one yeh.
    Lines stay lines."""
    if text.isascii():
        return text.lower()
    return _marks.sub("", unicodedata.normalize("NFKD", text)).casefold().translate(_same)


def _bare(word: str) -> str:
    m = JOINED.fullmatch(word)
    return m.group(1) if m else word


def _line(folded: str) -> str:
    """The words of a line with one space before and after each, so that " expo" finds one by its beginning."""
    words = WORD.findall(folded)
    if not folded.isascii():
        words = [x for w in words for x in ((w, _bare(w)) if _bare(w) != w else (w,))]
    return f" {' '.join(words)} " if words else ""


# ------------------------------------------------------------------------------------------------------- what there is
Source = "tuple[str, float, Callable[[], list[Doc]]]"     # its version, its date, how to read it


def _files(folder: str) -> Iterator[tuple[os.DirEntry, Optional[os.stat_result]]]:
    """What is in a folder: the Markdown files with their dates, the folders without."""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    for e in entries:
        try:
            if e.name.startswith("."):
                continue
            if e.name.endswith(".md") and e.is_file():
                yield e, e.stat()
            elif e.is_dir():
                yield e, None
        except OSError:       # gone in the meantime
            continue


def _version(st: os.stat_result) -> str:
    return f"{st.st_mtime_ns} {st.st_size}"


def _text(path: str) -> str:
    with open(path, "rb") as f:   # by bytes, as todos.py and the Meetings window count lines
        return f.read(LONGEST * 4).decode("utf-8", "replace").replace("\r", "")[:LONGEST]


def _meeting(path: str, changed: float, owner: str) -> list[Doc]:
    name = os.path.basename(path)
    m = re.match(r"(\d{4}-\d\d-\d\d)(?: (\d\d)(\d\d))? (?:.+? - )?(.+)\.md$", name)
    title, at = name[:-3], changed
    if m:
        title = m.group(4)
        try:
            at = time.mktime(time.strptime(f"{m.group(1)} {m.group(2) or '12'}{m.group(3) or '00'}", "%Y-%m-%d %H%M"))
        except (ValueError, OverflowError):
            pass
    lines, out = _text(path).split("\n"), []
    for t in todos._of(Path(path), owner):
        lines[t["line"]] = ""     # a to-do is found as one, and not a second time as a line of its meeting
        if t["state"] != "dropped":
            out.append((t["text"], t["who"], t["due"], {"note": name, "line": t["line"]}, t["state"] == "done"))
    for n, line in enumerate(lines[:12]):
        if line.startswith("# "):
            title, lines[n] = line[2:].strip() or title, ""
        elif "audio: `" in line:
            lines[n] = line.split("audio: `")[0].rstrip(" ·")
    return [Doc("meeting", title, at, "\n".join(lines), {"note": name}),
            *(Doc("todo", text, at, f"{who}\n{title}\n{due}", spot, done) for text, who, due, spot, done in out)]


def _note(path: str, changed: float, folder: str) -> list[Doc]:
    title = os.path.basename(path)[:-3]
    where = "/".join(os.path.relpath(os.path.dirname(path), os.path.dirname(folder)).split("/")[-2:])   # the last two folders
    return [Doc("note", title, changed, _text(path), {"path": path, "in": where})]


def _conversations() -> list[Doc]:
    out = []
    for c in json.loads(CONVERSATIONS.read_text()):
        turns = [t for t in c.get("turns") or [] if t.get("content")]
        asked = next((t["content"] for t in turns if t.get("role") == "user"), "")
        if not asked:
            continue
        lines, starts = [], []    # starts: the lines at which each question and its answer begin
        for t in turns:
            if t.get("role") == "user" or not starts:
                starts.append([len(lines), len(lines)])
            said = t["content"].replace("\r", "").split("\n")
            if t.get("role") == "user":
                starts[-1][1] = len(lines) + len(said)
            lines += said
        out.append(Doc("conversation", " ".join(asked.split())[:200], c.get("at", 0) + 978307200,  # Swift counts from 2001
                       "\n".join(lines), {"conversation": c.get("id", ""), "starts": starts}))
    return out


def _remembered() -> list[Doc]:
    out = []
    for f in memory.facts():
        day = re.search(r"\s*\((\d{4}-\d\d-\d\d)\)$", f)
        at = time.mktime(time.strptime(day.group(1), "%Y-%m-%d")) if day else memory.FILE.stat().st_mtime
        out.append(Doc("memory", f[:day.start()] if day else f, at, "", {}))
    return out


def _slug(heading: str) -> str:
    """The name GitHub gives a heading in a page's address."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def _project(name: str, i: dict, docs: dict) -> list[Doc]:
    try:
        at = calendar.timegm(time.strptime(i.get("pushed") or "", "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        at = i.get("at") or 0
    short, home = name.split("/")[-1], "https://github.com/" + quote(name)
    about = i.get("about") or ""
    out = [Doc("doc", short, at, f"\n{about}\n{i.get('readme') or ''}", {"url": home, "in": "README"})]
    for path in i.get("docs") or []:
        if not re.fullmatch(r"readme[^/]*", path, re.I):
            out.append(Doc("doc", path, at, f"{short}\n{docs.get(path, '')}", {"url": f"{home}/blob/{quote(i.get('branch') or 'main')}/{quote(path)}", "in": short}))
    return out


def _sources(had: dict[str, str]) -> dict[str, Source]:
    """Everything there is to find, by where it comes from. had: the versions in the index. Only dates and sizes are
    looked at here."""
    out: dict[str, Source] = {}
    owner = core.owner()
    for e, st in _files(str(todos.MEETINGS_DIR)):
        if st:
            out["m/" + e.name] = (f"{_version(st)} {owner}", st.st_mtime, lambda p=e.path, t=st.st_mtime: _meeting(p, t, owner))
    notes = sys.modules.get("righthand_tools_notes")   # there only while there are folders of notes
    seen = {os.path.realpath(todos.MEETINGS_DIR)}
    for folder in map(str, notes.vaults()) if hasattr(notes, "vaults") else ():
        stack = [folder]
        while stack:
            d = stack.pop()
            if os.path.realpath(d) in seen:   # a folder inside another, or a link that leads round in a circle
                continue
            seen.add(os.path.realpath(d))
            for e, st in _files(d):
                if st is None:
                    stack += [e.path] if e.name not in notes.SKIP_DIRS else []
                elif "m/" + e.name not in out:  # the notes of a call on the laptop are copied into its folder of notes
                    out["n/" + e.path] = (_version(st), st.st_mtime, lambda p=e.path, t=st.st_mtime, f=folder: _note(p, t, f))
    for src, path, read in (("c", CONVERSATIONS, _conversations), ("r", memory.FILE, _remembered)):
        try:
            st = path.stat()
            out[src] = (_version(st), st.st_mtime, read)
        except OSError:
            pass
    gh = sys.modules.get("righthand_tools_github")     # there only while GitHub is connected
    if hasattr(gh, "_repos"):                          # (a tool file that found nothing set up stops half way)
        for name, i in dict(gh._repos["items"]).items():
            docs = dict(gh._docs_cache.get(name, ("", {}))[1])
            ver = f"{i.get('pushed')} {len(i.get('readme') or '')}"
            # its other pages are read only when they are asked about, and forgotten when the service starts again
            if not docs and had.get("g/" + name, "").startswith(ver + " "):
                ver = had["g/" + name]
            else:
                ver = f"{ver} {len(docs)}"
            out["g/" + name] = (ver, i.get("at") or 0, lambda n=name, i=i, d=docs: _project(n, i, d))
        if not gh._repos["order"]:                     # it has not read back what it keeps yet
            out.update({s: (v, 0, list) for s, v in had.items() if s.startswith("g/")})
    return out


# ----------------------------------------------------------------------------------------------------------- the index
TABLES = """
CREATE TABLE sources (src TEXT PRIMARY KEY, version TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE docs (id INTEGER PRIMARY KEY, src TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, head TEXT NOT NULL,
                   at REAL NOT NULL, done INTEGER NOT NULL, spot TEXT NOT NULL);
CREATE INDEX by_source ON docs (src);
CREATE TABLE texts (id INTEGER PRIMARY KEY, folded TEXT NOT NULL, raw TEXT NOT NULL);
CREATE VIRTUAL TABLE words USING fts5 (w, content='', detail=none, prefix='2 3', tokenize='ascii');
CREATE VIRTUAL TABLE vocabulary USING fts5vocab (words, row);
"""
_reading = threading.RLock()      # one search at a time: they take milliseconds, and the connection is shared
_reader: list[sqlite3.Connection] = []
_opening, _refreshing = threading.Lock(), threading.Lock()
_wake = threading.Event()


def _remove() -> None:
    for end in ("", "-wal", "-shm"):
        Path(f"{FILE}{end}").unlink(missing_ok=True)


def _afresh() -> None:
    """The next search opens the index again."""
    with _reading:
        while _reader:
            _reader.pop().close()


def _open() -> sqlite3.Connection:
    """A connection to the index, which is made if it is not there, or is not one this version can use."""
    with _opening:
        return _opened()


def _opened() -> sqlite3.Connection:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        os.close(os.open(FILE, os.O_RDWR | os.O_CREAT, 0o600))    # before SQLite makes it, with the rights it would have
        os.chmod(FILE, 0o600)
        db = sqlite3.connect(FILE, timeout=10, isolation_level=None, check_same_thread=False)
        try:
            db.execute("PRAGMA journal_mode=WAL")                 # so that a search never waits for the reading of notes
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA secure_delete=ON")                 # what is deleted leaves the file too
            db.execute("PRAGMA cache_size=-32768")
            if db.execute("PRAGMA user_version").fetchone()[0] == MADE_FOR:
                db.execute("SELECT count(*) FROM sources").fetchone()
                return db
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] == MADE_FOR:   # by another process, just now
                db.execute("COMMIT")
                return db
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0:
                for statement in TABLES.split(";\n"):
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={MADE_FOR}")
                db.execute("COMMIT")
                return db
        except sqlite3.DatabaseError as e:
            if type(e) is not sqlite3.DatabaseError:              # busy, or the disk is full: not a reason to throw it away
                db.close()
                raise
            core.log(f"find: the index is made again ({e})")
        db.close()
        _remove()
    raise RuntimeError("The search index could not be made.")


def _drop(db: sqlite3.Connection, src: str) -> None:
    ids = "(SELECT id FROM docs WHERE src=?)"
    db.execute(f"INSERT INTO words (words, rowid, w) SELECT 'delete', id, head || folded FROM docs JOIN texts USING (id) WHERE id IN {ids}", (src,))
    db.execute(f"DELETE FROM texts WHERE id IN {ids}", (src,))
    db.execute("DELETE FROM docs WHERE src=?", (src,))
    db.execute("DELETE FROM sources WHERE src=?", (src,))


def whole(text: str) -> str:
    return text.encode("utf-8", "replace").decode()


def _put(db: sqlite3.Connection, src: str, version: str, found: list[Doc]) -> None:
    _drop(db, src)
    for d in found:
        # half an emoji, as some programs leave behind, cannot be written to the index and would hold up all that comes after
        d = d._replace(title=whole(d.title), text=whole(d.text))
        head = _line(fold(d.title))
        folded = "\n".join(map(_line, fold(d.text).split("\n")))
        n = db.execute("INSERT INTO docs (src, kind, title, head, at, done, spot) VALUES (?,?,?,?,?,?,?)",
                       (src, d.kind, d.title, head, d.at, d.done, json.dumps(d.spot))).lastrowid
        db.execute("INSERT INTO texts (id, folded, raw) VALUES (?,?,?)", (n, folded, d.text))
        db.execute("INSERT INTO words (rowid, w) VALUES (?,?)", (n, head + folded))
    db.execute("INSERT INTO sources VALUES (?,?)", (src, version))


def _read(src: str, source: Source) -> Optional[list[Doc]]:
    try:
        return source[2]()
    except Exception as e:  # noqa: BLE001  one that cannot be read must not keep the rest out; it is tried again the next time
        core.log(f"find: a source of kind {src[:1]!r} could not be read: {type(e).__name__}")
        return None


def refresh() -> int:
    """Reads what is new or changed since the last time, the newest first, and drops what is gone. How many changed."""
    with _refreshing:
        db = _open()
        try:
            had = dict(db.execute("SELECT src, version FROM sources"))
            now = _sources(had)
            changed = sorted((s for s, (v, _, _) in now.items() if had.get(s) != v), key=lambda s: -now[s][1])
            work = [s for s in had if s not in now] + changed
            many = sum(s in had for s in work) > 100   # taking words out one text at a time is slow: then in one go at the end
            db.execute("INSERT INTO words (words, rank) VALUES ('secure-delete', ?)", (0 if many else 1,))
            for first in range(0, len(work), 40):      # in small steps: what is read can be found at once
                step = [(s, _read(s, now[s]) if s in now else []) for s in work[first:first + 40]]
                db.execute("BEGIN IMMEDIATE")
                try:
                    for src, found in step:
                        if src not in now:
                            _drop(db, src)
                        elif found is not None:
                            _put(db, src, now[src][0], found)
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                time.sleep(0.002)                      # whoever else is waiting in this service goes first
            if many:
                db.execute("INSERT INTO words (words) VALUES ('optimize')")
            if work:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if not had:
                _afresh()                              # this one is new: a search may still be reading the one before it
            return len(work)
        except sqlite3.DatabaseError as e:
            if type(e) is sqlite3.DatabaseError:       # damaged, and not only busy: the next time it is made again
                _afresh()
                _remove()
            raise
        finally:
            db.close()


def _background() -> None:
    time.sleep(1)                 # the tools that know the notes and GitHub load at the same time as this
    while True:
        try:
            t0, n = time.time(), refresh()
            if n:
                core.log(f"find: {n} sources read or dropped in {time.time() - t0:.1f} s")
        except Exception as e:  # noqa: BLE001
            core.log(f"find: the index could not be brought up to date: {type(e).__name__}: {e}")
        _wake.wait(LOOK_EVERY)
        _wake.clear()


_thread: list[threading.Thread] = []


def start() -> None:
    if not _thread:
        _thread.append(threading.Thread(target=_background, daemon=True))
        _thread[0].start()


def ready() -> dict:
    """The island has opened, or he has cleared something: see what changed, so that it is so by the time he types."""
    _wake.set()
    return {"hits": [], "wait": False}


def _ask(sql: str, *args) -> list[tuple]:
    if not _reader:
        _reader.append(_open())
    return _reader[0].execute(sql, args).fetchall()


@contextmanager
def _still() -> Iterator[None]:
    """The index as it is at this moment, until the search is done, whatever is being written meanwhile."""
    with _reading:
        try:
            _ask("BEGIN")
            yield
        except sqlite3.Error as e:
            core.log(f"find: {type(e).__name__}: {e}")
            _afresh()
            if type(e) is sqlite3.DatabaseError:
                _remove()                 # damaged: it is made again
            _wake.set()
            raise RuntimeError("The search index is being made again. Try once more in a moment.") from None
        finally:
            if _reader:
                _reader[0].execute("COMMIT")


# ------------------------------------------------------------------------------------------------ is it a search at all
def _set(words: str) -> set[str]:
    return set(fold(words).split())


SMALL = _set("a an the of in on at to for from by with about and or is are was were be been it its this that these those i me my we us our "
             "you your he his she her they their do does did has have had can could would should as s في من على الى عن مع و او ان هو هي هذا هذه ذلك التي الذي ما")
QUESTION = _set("what whats where wheres when whens who whos whom whose which why how hows هل ماذا متى اين كيف لماذا كم وين ليش ليه شو ايش وش فين امتى ازاي مين منو ما")
# Words that open a question, an order or a reply, and hardly ever a search
ORDER = _set("open close quit stop pause play resume show hide send write type create make add remove delete move paste "
             "translate summarize summarise explain describe fix correct rewrite rephrase shorten remind remember forget tell give let lets set "
             "turn go click scroll drag select reply put bring take get read please find search look i im id ive "
             "is are was were do does did has have had am can could would should shall hey hi hello thanks thank ok okay yes no sure again continue "
             "افتح اقفل اغلق سكر شغل اوقف وقف ابعث ابعت ارسل اكتب اعمل سوي ضيف اضف احذف امسح انسخ ترجم لخص اشرح صحح عدل اختصر ذكرني تذكر اخبرني اعطني "
             "اعطيني ساعدني روح اذهب خذ رد جاوب ابحث من ممكن نعم لا شكرا تمام")
# These are as often the name of a thing ("email template", "call notes"). They are orders when something like "the" follows.
EITHER = _set("call email mail message draft book schedule check list order post share update review plan test record report mark note print run save "
              "change compare cancel install will launch start switch press copy help answer")
FOLLOWS = _set("i me my the a an this that it him her his them us our you your he we she they there all every everyone some any no")
SEARCH = re.compile(r"^\s*(?:find|search(?:\s+for)?|look\s+for|ابحث عن|دور على)\s+(?=\S)", re.I)   # "find the export" is a search


def kind_of(typed: str) -> str:
    """What he is typing: "search"; "order" for a question or an order, which is for Righthand; or "maybe", while the
    next letters may still make an order of it."""
    if len(typed) > 90 or re.search(r"[?؟\n]", typed.strip()):
        return "order"
    words = WORD.findall(fold(re.sub(r"['’]", "", typed)))
    if not words or words[0] in QUESTION | ORDER or (len(words) > 1 and words[0] in EITHER and words[1] in FOLLOWS):
        return "order"
    if len(words) == 1 and any(w.startswith(words[0]) for w in QUESTION | ORDER | EITHER) or \
            len(words) == 2 and words[0] in EITHER and any(w.startswith(words[1]) for w in FOLLOWS):
        return "maybe"
    return "search"


# --------------------------------------------------------------------------------------------------------- the search
class Want(NamedTuple):
    """One word he looks for, and the words of the index it may be."""
    forms: tuple      # " export": a word that begins with it; " export ": that word
    near: bool        # it is not written like that anywhere: these are the words one letter away


def _telling(words: list[str]) -> list[str]:
    """The words that say something: not "the" or "with", and not the one letter he has just begun."""
    kept = [_bare(w) for w in words if w not in SMALL and (len(w) > 1 or w.isdigit())]
    return list(dict.fromkeys(kept))[:8]


def _near(word: str) -> tuple:
    """The words of the index that differ from this one by one letter: a wrong one, one too many, one missing, or two
    swapped. If there is none, the words that begin like that."""
    n = len(word)
    if not 5 <= n <= 24 or word.isdigit():
        return ()
    arabic = "\u0600" < word[0] < "\u0700"
    letters = "".join(map(chr, range(0x621, 0x64B))) if arabic else "abcdefghijklmnopqrstuvwxyz"
    keep = 1 if n < 6 else 0      # in a short word the first letter must be right, or "house" would find "mouse"
    tries = {word[:i] + c + word[i + 1:] for i in range(keep, n) for c in letters}
    tries |= {word[:i] + c + word[i:] for i in range(keep, n + 1) for c in letters}
    tries |= {word[:i] + word[i + 1] + word[i] + word[i + 2:] for i in range(keep, n - 1)}
    begins = set(tries)
    tries |= {word[:i] + word[i + 1:] for i in range(keep, n)}
    tries.discard(word)
    got = _ask("SELECT DISTINCT v.term, v.doc FROM json_each(?) t CROSS JOIN vocabulary v ON v.term = t.value ORDER BY v.doc DESC LIMIT 5", json.dumps(list(tries)))
    if got:
        return tuple(f" {t} " for t, _ in got)
    got = _ask("SELECT DISTINCT t.value FROM json_each(?) t CROSS JOIN vocabulary v ON v.term > t.value AND v.term < t.value || char(1114111) LIMIT 5",
               json.dumps(sorted(begins - {word})))
    return tuple(f" {t}" for t, in got)


def _match(wants: list[Want], whole: bool = False) -> str:
    def one(form: str) -> str:
        return f'"{form.strip()}"' + ("" if whole or form.endswith(" ") else " *")
    return " AND ".join(f"({' OR '.join(map(one, w.forms))})" for w in wants)


def _fit(line: str, want: Want) -> tuple[float, int]:
    """How well a line has a word, and where it is. 1: just so; 0.9: with an s after it; under half: it only begins like
    that; 0: not at all."""
    best, at = 0.0, -1
    for form in want.forms:
        p = line.find(form)
        if p < 0:
            continue
        q = 0.2 + 0.3 * (len(form) - 1) / (line.index(" ", p + 1) - p - 1)
        for end, much in ((" ", 1.0), ("s ", 0.9)):
            whole = p if form.endswith(end) else line.find(form + end)
            if whole >= 0:
                p, q = whole, much
                break
        if q > best:
            best, at = q, p
    return best * (0.6 if want.near else 1), at


WEIGHT = {"meeting": 1.0, "todo": 0.95, "note": 1.0, "memory": 1.0, "conversation": 0.55, "doc": 0.5}


def _fresh(at: float, now: float) -> float:
    """1 for today, less and less for older things, never under 0.45: an old thing that fits exactly still wins."""
    return 0.45 + 0.55 * 0.5 ** (max(0.0, now - at) / 86400 / 45)


def _place(head: str, text: str, wants: list[Want]) -> tuple[float, int, float]:
    """How well one document fits, its best line (-1: its title), and how close together the words are there."""
    in_head = [_fit(head, w)[0] for w in wants]
    if all(in_head):
        length = max(1, head.count(" ") - 1)
        return sum(in_head) / len(wants) * (1.6 + 1.4 * min(1.0, len(wants) / length)), -1, 1.0
    lines = text.split("\n")
    having = [[n for n, line in enumerate(lines) if any(f in line for f in w.forms)] for w in wants]
    many: dict[int, int] = {}
    for rows in having:
        for n in rows:
            many[n] = many.get(n, 0) + 1
    if not many:
        return 0.0, -1, 0.0
    top = max(many.values())
    best, at, close = 0.0, -1, 0.0
    for n in sorted(n for n, c in many.items() if c == top)[:60]:
        closeness, quality, spots = 0.0, 0.0, []
        for i, w in enumerate(wants):
            q, p = _fit(lines[n], w)
            if q:
                closeness += 1
                spots.append(p)
            elif in_head[i]:
                q, closeness = in_head[i], closeness + 0.75
            elif having[i]:
                next_to = min(abs(n - r) for r in having[i]) <= 4
                q, closeness = 0.5, closeness + (0.5 if next_to else 0.2)
            quality += q
        closeness /= len(wants)
        if closeness < 0.55:      # three words strewn over a long text say nothing about it
            continue
        score = closeness * quality / len(wants)
        if len(spots) == len(wants) > 1 and max(spots) - min(spots) < 40:
            score *= 1.25
        if score > best + 1e-9:
            best, at, close = score, n, closeness
    return best, at, close


def _look(wants: list[Want], now: float, most: int) -> list[tuple]:
    """(score, id, line, closeness) of what fits, the best first."""
    rows = _ask("SELECT id, kind, at, done, head FROM docs WHERE id IN (SELECT rowid FROM words WHERE words MATCH ?)", _match(wants))
    if not rows:
        return []
    exact = {i for i, in _ask("SELECT rowid FROM words WHERE words MATCH ?", _match(wants, whole=True))} if len(rows) > 40 else set()
    base, first = {}, []
    for i, kind, at, done, head in rows:
        base[i] = (WEIGHT[kind] * (0.6 if done else 1) * _fresh(at, now), head, kind)
        titled = sum(any(f in head for f in w.forms) for w in wants) / len(wants)
        first.append((base[i][0] * (1 + 2 * titled * titled) * (2.5 if i in exact else 1), i))
    first.sort(reverse=True)      # only the likeliest are read line by line
    ids = [i for _, i in first[:max(40, 2 * most)]]
    out = []
    for i, text in _ask(f"SELECT id, folded FROM texts WHERE id IN ({','.join(map(str, ids))})"):
        fits, line, close = _place(base[i][1], text, wants)
        # that its meeting, or its project, is called that says nothing about a to-do or a page
        if fits and not (line == {"todo": 1, "doc": 0}.get(base[i][2]) and not any(_fit(base[i][1], w)[0] for w in wants)):
            out.append((fits * base[i][0], i, line, close))
    near = any(x[3] >= 0.75 for x in out)     # beside places that have it all, words strewn over a long text are only noise
    return sorted((x for x in out if x[3] >= 0.75 or not near), reverse=True)


STAMP = re.compile(r"^\*{0,2}\[(\d+:[\d:]+)\]\s*([^:*]{0,60}):?\*{0,2}:?\s*")


def _said(raw: str) -> tuple[str, str]:
    """A line of Markdown as words: (when and who, if it was said in a meeting; the words)."""
    raw = raw[:5000]  # nobody writes such a line; what looks for links in it would need minutes for a very long one
    m = STAMP.match(raw)
    where = " ".join(x for x in m.groups() if x).strip() if m else ""
    text = raw[m.end():] if m else re.sub(r"^\s*(?:#+\s+|>\s*|[-*+]\s+(?:\[.\]\s+)?|\d+[.)]\s+)*", "", raw)
    text = re.sub(r"!?\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return where, re.sub(r"\*\*|__|`|<[^>]{1,80}>", "", text).strip()


def _marked(text: str, wants: list[Want]) -> list[tuple[int, str]]:
    """The words of a text that were looked for, as they are written there, and where."""
    out = []
    for m in WRITTEN.finditer(text):
        w = _line(fold(m.group()))
        if any(f in w for want in wants for f in want.forms):
            out.append((m.start(), m.group()))
    return out


def _around(text: str, wants: list[Want], room: int) -> str:
    """The part of a long line where the words are: near its beginning, as a row on screen shows no more than half of it."""
    hits = _marked(text, wants)
    start, before = hits[0][0] if hits else 0, room // 4
    cut = text.rfind(" ", 0, start - before * 2 // 3) + 1 if start > before else 0
    out = text[cut:cut + room]
    return ("…" if cut else "") + out + ("…" if cut + room < len(text) else "")


def _begins(kind: str, lines: list[str]) -> str:
    """The first thing a text says, after its title, its properties and the line with the date."""
    first = lines.index("---", 1) + 1 if lines[:1] == ["---"] and "---" in lines[1:] else 0
    for x in lines[first:first + 40]:
        said = _said(x)[1]
        if len(said) > 12 and not x.startswith(("#", "|", "---")) and not (kind == "meeting" and re.search(r"\d{4}, \d\d:\d\d · ", x)):
            return said
    return ""


def _shown(i: int, line: int, wants: list[Want], room: int) -> dict:
    src, kind, title, at, done, spot, raw = _ask("SELECT src, kind, title, at, done, spot, raw FROM docs JOIN texts USING (id) WHERE id=?", i)[0]
    spot, lines = json.loads(spot), raw.split("\n")
    out = {"id": f"{src}#{title if kind in ('todo', 'memory', 'conversation', 'doc') else ''}#{spot.get('line', spot.get('conversation', ''))}",
           "kind": kind, "title": title, "at": at, "done": bool(done), "where": "", "text": "", "line": spot.get("line", line)}
    above = ""
    if kind == "todo":
        out["text"] = " · ".join(x for x in lines if x)
    elif line >= 0:
        out["where"], text = _said(lines[line])
        out["text"] = _around(text, wants, room)
        if kind != "conversation" and not lines[line].startswith("#"):    # the heading it stands under
            above = next((_said(x)[1] for x in reversed(lines[:line]) if x.startswith("#")), "")
            out["where"] = out["where"] or ("" if above == title else above[:40])
    elif kind != "memory":        # its title says it: with the first thing it says, to know it by
        out["text"] = _around(_begins(kind, lines[spot["starts"][0][1]:] if kind == "conversation" else lines), wants, room)
    if kind == "note":
        out["path"], out["in"] = spot["path"], spot["in"]
    elif kind == "doc":
        head = _said(lines[line])[1] if line >= 0 and lines[line].startswith("#") else above
        out["url"], out["in"] = spot["url"] + (f"#{quote(_slug(head))}" if head else ""), spot["in"]
    elif kind == "conversation":
        out["conversation"], out["turn"] = spot["conversation"], sum(s <= max(0, line) for s, _ in spot["starts"]) - 1
        ends = [s for s, _ in spot["starts"][1:]] + [len(lines)]
        out["answer"] = " ".join(lines[spot["starts"][out["turn"]][1]:ends[out["turn"]]])[:500]
    elif kind in ("meeting", "todo"):
        out["note"] = spot["note"]
    out["marks"] = list(dict.fromkeys(m for _, m in _marked(f"{title} {out['where']} {out['text']}", wants)))
    return out


def _best(words: list[str], now: float, most: int, room: int) -> list[dict]:
    """What has every one of these words; if nothing does, what has them with one letter wrong in the longer ones."""
    wants = [Want((f" {w}",), False) for w in words]
    got = _look(wants, now, most)
    if not got:
        nowhere = [w for w in words if not _ask("SELECT 1 FROM words WHERE words MATCH ? LIMIT 1", f'"{w}" *')]
        wants = [Want(_near(w), True) if w in nowhere else Want((f" {w}",), False) for w in words]
        if not nowhere or not all(w.forms for w in wants):
            return []
        got = _look(wants, now, most)
    out, seen, per = [], set(), {}
    for _, i, line, _ in got:
        if len(out) == most:
            break
        hit = _shown(i, line, wants, room)
        key, src = fold(hit["title"] + hit["text"]), hit["id"].split("#")[0]
        if key in seen or hit["kind"] == "todo" and per.get(src, 0) == 2:   # a copy; or one meeting with a dozen of them
            continue
        seen.add(key)
        per[src] = per.get(src, 0) + (hit["kind"] == "todo")
        out.append(hit)
    return out


def _titled(typed: str, now: float, room: int) -> list[dict]:
    """For what begins like an order: only what is called just that. "open source licence" may be a note; "open Safari" is not."""
    words = WORD.findall(fold(typed))
    if len(words) < 2 or len(words[-1]) < 3:
        return []
    want = [Want((f" {w}",), False) for w in words]
    rows = _ask("SELECT id, at FROM docs WHERE kind IN ('meeting', 'note', 'doc') AND head >= ? AND head < ? ORDER BY at DESC LIMIT 3",
                f" {' '.join(words)}", f" {' '.join(words)}\U0010ffff")
    return [_shown(i, -1, want, room) for i, _ in rows]


def search(typed: str, most: int = MOST, room: int = 170) -> dict:
    """What to show under what he has typed so far: {"hits": at most six, the best first; "wait": they are only worth
    showing once he pauses, because the next letters may make an order of it}."""
    typed = SEARCH.sub("", typed)
    kind, now = kind_of(typed), time.time()
    if kind == "order":
        if re.search(r"[?؟\n]", typed):
            return {"hits": [], "wait": False}
        with _still():
            return {"hits": _titled(typed, now, room), "wait": True}
    words = _telling(WORD.findall(fold(typed)))
    if not words or max(map(len, words)) < 2 or len(words) > 6:
        return {"hits": [], "wait": False}
    with _still():
        return {"hits": _best(words, now, most, room), "wait": kind == "maybe"}


ASIDE = _set("talk talked talking discuss discussed discussing discussion say said mention mentioned speak spoke decide decided decision write wrote written "
             "come came up put noted any anything something about last time ever have has had been there find search look tell show meeting meetings note notes "
             "تكلمنا حكينا ناقشنا قلنا قال قررنا كتبت ذكرنا")


def answer_from(question: str, most: int = 8) -> tuple[list[dict], bool]:
    """The same search for a question in words: "Where did we talk about the export?" looks for "export". When nothing
    has all the words that say something, what has all but one of them; then the second value is False."""
    every = WORD.findall(fold(re.sub(r"['’]s?\b", " ", question)))
    words = _telling([w for w in every if w not in QUESTION | ASIDE]) or _telling([w for w in every if w not in QUESTION]) or _telling(every)
    if not words:
        return [], True
    with _still():
        now = time.time()
        got = _best(words, now, most, 420)
        if got or len(words) == 1:
            return got, True
        some: dict[str, dict] = {}
        for skip in reversed(range(len(words))):
            some.update({h["id"]: h for h in _best(words[:skip] + words[skip + 1:], now, most, 420) if h["id"] not in some})
        return list(some.values())[:most], False


def open_note(path: str) -> str:
    """Opens a note in its app: Obsidian if it is in one of its vaults, otherwise the one that opens Markdown files."""
    with _still():
        known = _ask("SELECT 1 FROM sources WHERE src=?", "n/" + path)
    if not known or not os.path.isfile(path):
        _wake.set()
        raise RuntimeError("That note is no longer there.")
    vault = any((p / ".obsidian").is_dir() for p in Path(path).parents)
    try:
        subprocess.run(["/usr/bin/open", f"obsidian://open?path={quote(path)}" if vault else path], check=True, timeout=15, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("Obsidian did not open that note." if vault else "No app opened that note.") from None
    return path

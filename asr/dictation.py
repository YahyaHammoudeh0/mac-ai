"""What happens to a dictation between the recogniser and the app it is typed into: his own words put right, spoken
commands carried out ("new line", "scratch that"), and the style of the app. Rules only, no model: a dictation must
never come out later, or worse, for passing through here. When in doubt the words stay as they were said.

His words are the lines of ~/.config/righthand/hotwords.txt, one name or term each, and what it is often heard as
in brackets behind it:

    Priya Nair (heard as: prior nayer, pria nair)

The names steer the recogniser (terms() goes into its instructions); what they are heard as is put right afterwards.
Nothing gets into the file by itself: Settings > Dictation, "Righthand, learn the word ..." and the offer after a
correction by hand (correction() below finds it) are the ways in.
"""
from __future__ import annotations

import difflib
import os
import re
import sys
import threading
import traceback
from pathlib import Path

FILE = Path.home() / ".config" / "righthand" / "hotwords.txt"
HEAD = "# One name or term per line; the recognizer is biased toward these.\n"
MAX_WORD, MAX_HEARD = 60, 12
STYLES = ("spoken", "tidy", "plain")

# Said so often that putting something else in their place would spoil every second sentence.
COMMON = set("""a an the and or but if so as at by for from in into of off on out over to up with about after before i me my
mine we us our you your he him his she her it its they them their this that these those here there where when what who how why
which is am are was were be been being do does did done have has had will would can could should may might must not no yes
ok okay all any some each every one two three first last next new old good more most much many very just only also now then
than too get got go going let make made take want need see say said know think like time day today tomorrow way thing
في من على الى إلى عن مع هذا هذه هذي هاد هاي ذلك هو هي هم انا أنا انت أنت نحن احنا إحنا لا نعم اي أي ما مش مو لم لن قد كان كانت
يكون كل بعض شي شيء بس يعني عشان لان لأن اذا إذا لو ثم و او أو اللي الذي التي كيف وين اين أين متى ليش لماذا شو ايش بعد قبل اليوم
بكرا غدا الان الآن هلا هلأ كمان ايضا أيضا جدا كثير شوي""".split())
CALENDAR = set("""monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december""".split())
# Ordinary words of today that the Mac's word list, from 1934, does not have.
MODERN = set("""app apps email emails online offline website websites laptop laptops internet phone video videos login wifi
blog okay ok ad ads info photo photos download upload smartphone podcast startup startups screenshot todo spreadsheet""".split())

ARABIC = re.compile(r"[؀-ۿ]")
MARKS = re.compile(r"[ً-ْٰـ]")
_lock = threading.Lock()


# ---------------------------------------------------------------------------------------------- his words

HEARD = re.compile(r"^(.*?\S)\s*\((?:often )?heard as:?\s+([^()]+)\)\s*$", re.I)


def _entry(line: str) -> tuple[str, list[str]] | None:
    """One line of the file: the word and what it is heard as. None for a comment or an empty line."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    m = HEARD.match(line)
    if not m:
        return line, []
    return m.group(1), [h for h in (" ".join(x.split()) for x in re.split(r"[,،;]", m.group(2))) if h]


def _lines() -> list[str]:
    """The file line by line. Only a missing file is an empty one: one that cannot be read is never written over."""
    try:
        return FILE.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except FileNotFoundError:
        return HEAD.splitlines()
    except OSError as e:
        raise RuntimeError(f"The list of words ({FILE}) cannot be read: {e.strerror}. Nothing was changed.") from None


def words() -> list[dict]:
    """His words in the order of the file: [{"word", "heard": [...]}]. A word written twice is one."""
    try:
        got = [e for e in map(_entry, _lines()) if e]
    except RuntimeError:
        return []
    out: dict[str, dict] = {}
    for word, heard in got:
        word = word.encode("utf-8", "replace").decode()
        mine = out.setdefault(word.lower(), {"word": word, "heard": []})
        mine["heard"] += [h for h in heard if h not in mine["heard"]]
    return list(out.values())


def terms() -> list[str]:
    """The names and terms alone, for the recogniser's instructions."""
    return [w["word"] for w in words()]


def _save(lines: list[str]) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    real = FILE.resolve()  # it may be a link into someone's own dotfiles
    tmp = real.with_name(real.name + ".tmp")
    mode = real.stat().st_mode & 0o777 if real.exists() else 0o600
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, real)


def _clean(word: object) -> str:
    return " ".join(str(word or "").split()).strip("\"“”'’.,،").strip()


def learn(word: object, heard: object = "", only: bool = False) -> str:
    """Adds a word, or what it is heard as to one that is there. only: `heard` is all of it (the row in Settings was
    edited), not one more. Says what was done, or raises RuntimeError with a sentence for him."""
    word = _clean(word)
    many = heard if isinstance(heard, list) else re.split(r"[,،;]", str(heard or ""))
    many = list(dict.fromkeys(h.lower() for h in map(_clean, many) if h))
    if not re.search(r"\w", word) or word.startswith("#"):
        raise RuntimeError("Type a name or a word.")
    if len(word) > MAX_WORD or re.search(r"[()]", word):
        raise RuntimeError(f"A name or a term, up to {MAX_WORD} characters and without brackets.")
    many = [h for h in many if h != word.lower()]
    # "prior" written as "Priya" every time would spoil other sentences: the name helps the recogniser, and that is all
    spoils = [h for h in many if " " not in h and h not in COMMON and len(h) > 2 and ordinary(h)]
    many = [h for h in many if h not in spoils]
    but = f" “{'”, “'.join(spoils)}” stays as it is: that is a word too." if spoils else ""
    with _lock:
        lines = _lines()
        others = {_fold(h): e[0] for e in map(_entry, lines) if e and e[0].lower() != word.lower() for h in [e[0], *e[1]]}
        for h in many:
            if h in COMMON or len(re.sub(r"\W", "", h)) < 3 or len(h) > MAX_WORD or re.search(r"[()]", h):
                raise RuntimeError(f"“{h}” is said too often, or too short, to be written as “{word}” every time.")
            if _fold(h) in others:
                raise RuntimeError(f"“{h}” already stands for “{others[_fold(h)]}”.")
        at = [i for i, line in enumerate(lines) if (_entry(line) or ("",))[0].lower() == word.lower()]
        before = [h for i in at for h in _entry(lines[i])[1]]
        heard_now = many if only else before + [h for h in many if h not in (b.lower() for b in before)]
        if len(heard_now) > MAX_HEARD:
            raise RuntimeError(f"That is more than {MAX_HEARD} ways to hear one word.")
        line = word + (f" (heard as: {', '.join(heard_now)})" if heard_now else "")
        if at:
            if [lines[i] for i in at] == [line]:
                return f"“{word}” is in the list already." + but
            lines[at[0]] = line
            lines = [x for i, x in enumerate(lines) if i not in at[1:]]
        else:
            lines.append(line)
        _save(lines)
    return f"Learned “{word}”" + (f", also when it is heard as “{'”, “'.join(many)}”." if many else ".") + but


def forget(word: object) -> str:
    word = _clean(word)
    with _lock:
        lines = _lines()
        left = [line for line in lines if (_entry(line) or ("",))[0].lower() != word.lower()]
        if not word or len(left) == len(lines):
            raise RuntimeError(f"“{word}” is not in the list.")
        _save(left)
    return f"“{word}” is out of the list."


# ---------------------------------------------------------------------------------------------- putting them right

FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "’": "'"})


def _fold(s: str) -> str:
    """The same word in the spellings the recogniser takes turns with: hamza or not, ة or ه."""
    return MARKS.sub("", " ".join(s.lower().split())).translate(FOLD)


def _key(s: str) -> str:
    return re.sub(r"[\s-]+", " ", _fold(s))


def _pattern(s: str) -> str:
    loose = {"ا": "[اأإآ]", "ه": "[هة]", "ي": "[يى]", "'": "['’]"}
    return r"[\s-]+".join("".join(loose.get(c, re.escape(c)) for c in part) for part in _key(s).split())


_made: tuple = (None, None, {})   # (what the file was, the pattern, what each finding becomes)


def _fixer() -> tuple:
    global _made
    try:
        st = FILE.stat()
        key = (str(FILE), st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key == _made[0]:
        return _made
    becomes: dict[str, str | None] = {}
    for w in words():
        # A word found as itself stays as it is, so that "priya" heard for "Priya Nair" leaves "Priya Nair" alone. Its
        # capitals are put right only where they cannot be ordinary ones (GitHub, T3): "linear" may just be linear.
        odd = re.search(r"[a-z][A-Z]|[A-Za-z]\d|\d[A-Za-z]", w["word"])
        becomes[_key(w["word"])] = w["word"] if odd else None
        for h in w["heard"]:
            if h.lower() not in COMMON and len(re.sub(r"\W", "", h)) >= 3:
                becomes.setdefault(_key(h), w["word"])
    becomes.pop("", None)
    if not becomes:
        _made = (key, None, {})
        return _made
    each = "|".join(_pattern(h) for h in sorted(becomes, key=len, reverse=True))
    # An Arabic word may carry "and", "to", "in", "the" in front, written as one with it: لبريا is ل + بريا
    _made = (key, re.compile(rf"(?<![\w@/\\.])((?:[وف]?[بلك]?(?:ال|لل)?)(?=[؀-ۿ]))?({each})(?![\w@/\\]|\.\w)", re.I), becomes)
    return _made


def put_right(text: str) -> str:
    _, found, becomes = _fixer()
    if not found:
        return text

    def one(m: re.Match) -> str:
        want = becomes.get(_key(m.group(2)))
        before = m.group(1) or ""
        if not want:
            return m.group(0)
        if before and len(m.group(2)) < 4:
            return m.group(0)  # two or three letters behind a prefix are too likely to be another word
        return before + (" " if before and not ARABIC.search(want) else "") + want
    return found.sub(one, text)


# ---------------------------------------------------------------------------------------------- spoken commands

STOPS = ".!?؟…"
PUNCT = ".,!?;:،؛؟…"
OPEN, CLOSE = "\ue000", "\ue001"   # quotation marks while the text is being put together

_line = r"new[\s-]?line|سطرا?ة? جديدا?ة?|نيو ?لا?ين"
_par = r"(?:باراجراف|باراغراف|بارغراف|براغراف|بارجراف)"
_para = rf"new paragraph|فقر[ةه] جديد[ةه]|paragraph جديد|نيو {_par}|{_par} جديد"
_stop = r"(?:full stop|period|نقط[ةه])[\s,.،]+"          # "نقطة سطر جديد", as at school
_no = r"(?:no|nope|wait|sorry|oops|oh|actually|لا|آسف|اسف|عفوا|لحظ[ةه]|استنى|استني)[\s,.،!]+"
_last = r"(?:(?:آخر|اخر) (?:جمل[ةه]|شي|شيء|كلم[ةه])|(?:اللي|الي) (?:قلته|حكيته)|هالجمل[ةه])"
_mark = r"(?:علام[ةه] |علامات )?(?:ال)?(?:تنصيص|تنسيس|تنصيس|اقتباس)"
# The alef makes it an order: "حذف آخر جملة" is "he deleted the last sentence".
KINDS = ("start", "para", "line", "down", "back", "open", "close")
COMMAND = re.compile(r"(?<![\w'’-])(?:" + "|".join((
    rf"(?P<start>{_stop}و?من [أا]ول (?:ال)?سطر)",      # without "من" it is a point, or a dot, in the first line
    rf"(?P<stop>{_stop})?(?:(?P<para>{_para})|(?P<line>{_line}))",
    r"(?P<down>[اإ]?نزل (?:سطر(?: جديد)?|(?:على|ع|ل) ?سطر جديد))",
    rf"(?P<back>(?:{_no}){{0,4}}(?:(?:scratch|strike) that|(?:[اأإ]مسح|[اأإ]حذف|شيل|[اأإ]لغي|[اأإ]نسى) {_last}|سكراتش ذات))",
    rf"(?P<open>open quotes?|(?:افتح|فتح) {_mark})",
    rf"(?P<close>(?:close|end) quotes?|(?:سكّ?ر|[أا]غلق|[أا]?قفل) {_mark})",
)) + r")(?![\w'’-])", re.I)

# "سطر جديد" comes back from the recogniser without a comma around it, so in Arabic its neighbours decide. Next to these
# it is something he is talking about ("add a new line", "a new line of products"). A word more here costs nothing: the
# two words are then typed as said, as they always were.
LEFT = set("""a an the this that another each every any no one per brand your our my their his her its some add insert start begin
type press use need want put on in at with without from to and or of for is
في فى ب على ع من كل اي أي هذا هذه هاد هاي هيدا مثل اضف أضف ضيف ضيفي زيد اكتب أكتب كتب حط حطي ابدأ ابدا بدأ بدا افتح فتح اعمل أعمل عمل سوي
سوى ادخل أدخل دخل عندي عندنا بدي بدنا بده اريد أريد ابغى أبغى ابي أبي محتاج احتاج أحتاج واحد ثاني تاني بعد قبل الى إلى مع بدون عن اول أول آخر اخر
هناك فيه فيها اضافة إضافة كتابة انزل إنزل او أو و هو هي كان صار ليس بين اسمه رقم خط لازم ممكن انه أنه إنه ان أن إن اهم أهم
طلب يطلب ضف ضاف عنا عنّا""".split())
RIGHT = set("""of for in on at with from to and or is was are has have will item items break breaks character characters
من في فى على ع تحت فوق بين قبل بعد مع او أو فيه فيها عن اسمه يحتوي يبدأ لكل كل هو هي كان يكون عشان للملف داخل غير واحد""".split())
SAID = re.compile(r"\b(?:said|says|say|saying|wrote|writes|asked|asks|replied|called|titled|named|told \w+|قال|قالت|قالوا|يقول|كتب|كتبت|لي|اسمه|بعنوان)[,،:]?$", re.I)
GREETING = re.compile(r"^(?:dear|hi|hello|hey|good (?:morning|afternoon|evening)|thanks|thank you|best|kind regards|regards|best regards|"
                      r"sincerely|cheers|yours|عزيزي|عزيزتي|مرحبا|اهلا|أهلا|السلام عليكم|صباح|مساء|شكرا|تحياتي)\b[^,،.!?]{0,40}[,،]$", re.I)


def _word(s: str, last: bool) -> str:
    found = re.findall(r"[\w'’]+", s[-40:] if last else s[:40])
    return MARKS.sub("", (found[-1] if last else found[0]).lower()) if found else ""


VERB = re.compile(r"(?:ب|ح|س|م)?[أاينت](?:ضيف|كتب|حتاج|حط|بد[أا]|عمل|سوي|دخل|فتح|ريد|بغ[ىي]|شوف|ترك|خلي|نزل|ستخدم|زيد|ضع|ر[ىي]|قر[أا]|حذف|مسح|طلب|طلع|"
                  r"ظهر|صير|لاقي|بين|كون|وجد|نقص|فصل|رسل|بعت|لزم|ختار|نشئ|قول|سمي)(?:وا?|ي|ون|ين|ه|ها)?$")


def _governs(word: str) -> bool:
    """A word that takes "سطر جديد" for its object: one of the above, or a verb (نضيف, كتبت). Going by the shape of a
    verb alone would take names for one: ياسر, نور."""
    did = word.endswith(("ت", "نا", "وا")) and not word.startswith("ال") and word not in ("هنا", "انا", "أنا", "احنا", "إحنا")   # "we added", "they wrote"
    return word in LEFT or did or bool(VERB.match(word))


def _meant(text: str, a: int, b: int, kind: str) -> bool:
    """Is what stands at text[a:b] a command, or something he is talking about? The recogniser sets a command off with
    a comma or a full stop on both sides, spoken with a pause or without one; that is the test."""
    before, after = text[max(a - 80, 0):a].rstrip(), text[b:b + 80].lstrip()
    left, right = not before or before[-1] in PUNCT + OPEN, not after or after[0] in PUNCT
    if left and right:
        return True
    if kind == "start":
        return True    # "نقطة من أول السطر": nobody says a full stop and then talks about lines
    if kind not in ("line", "para"):
        return False
    if not (ARABIC.search(text[a:b]) or ARABIC.search(" ".join(before.split()[-2:])) or ARABIC.search(" ".join(after.split()[:1]))):
        return False
    lw, rw = _word(before, True), _word(after, False)
    if not left and _governs(lw):
        return False
    return right or not (rw in RIGHT or re.match(r"(?:بال|لل|وال)(?!نسب)", rw))


def _taken_back(out: str) -> str:
    """`out` without its last phrase: the last sentence if that was finished, else back to the last comma. Never more
    than one, and never anything but what this dictation itself said: there is nothing else in `out`."""
    s = out.rstrip(" ")
    if s.endswith("\n"):
        return s.rstrip("\n")
    body = s.rstrip(PUNCT + " ")
    if body.endswith(CLOSE):
        return body[:max(body.rfind(OPEN), 0)]
    ends = STOPS if s[-1:] and s[-1] in STOPS else PUNCT
    cut = 0
    for m in re.finditer(rf"[{re.escape(ends)}]{CLOSE}?(?=\s)|[\n{OPEN}]", body):
        cut = m.end()
    return body[:cut]


def _capital(s: str) -> str:
    return s[:1].upper() + s[1:] if re.match(r"[a-z]+(?![\w@/]|\.\w)", s) else s


def commands(text: str, hold: bool = False) -> tuple[str, int, bool]:
    """The text with its spoken commands carried out, how many times something was taken back, and whether a command at
    the very end was held. hold: he is still speaking, so a command that ends the text may yet turn out to be the start
    of something else ("new line ... of products"); the text then ends just before it."""
    found = []
    for m in COMMAND.finditer(text):
        kind = next(k for k in KINDS if m.group(k))
        a, stop = m.start(), kind == "start"
        if m.group("stop"):
            # "…, period, new line" is a full stop; in "a trial period. New line." and "أهم نقطة. سطر جديد" it is a word
            before = text[max(a - 80, 0):a].rstrip()
            stop = not before or before[-1] in PUNCT or m.group("stop").endswith(" ") and m.group("stop").strip().lower() \
                in ("full stop", "نقطة", "نقطه") and not _governs(_word(before, True))
            a = a if stop else m.start(kind)
        found.append((a, m.end(), kind, stop))
    # Commands that follow each other are judged together: "new line new line", "scratch that. New line."
    groups: list[list] = []
    for c in found:
        if groups and not text[groups[-1][-1][1]:c[0]].strip(PUNCT + " "):
            groups[-1].append(c)
        else:
            groups.append([c])
    todo = []
    for g in groups:
        kinds = [c[2] for c in g]
        if "open" in kinds or "close" in kinds or _meant(text, g[0][0], g[-1][1], kinds[0] if len(set(kinds)) == 1 else "mixed"):
            todo += g
    todo = _quotes(text, todo)
    out, at, taken, fresh = "", 0, 0, False   # fresh: what comes next begins a line or a sentence

    def add(chunk: str) -> None:
        nonlocal out, fresh
        if not chunk.strip():
            return
        if out and out[-1] not in " \n" + OPEN and not chunk.startswith(tuple(PUNCT)):
            out += " "
        out += (_capital(chunk.lstrip()) if fresh or not out and at else chunk.lstrip())
        fresh = False

    for a, b, kind, stopped in todo:
        add(text[at:a].rstrip())
        rest = re.match(rf"[\s{re.escape(PUNCT)}]*", text[b:]).group(0)
        if hold and not text[b + len(rest):] and kind != "close":
            return _done(out), taken, True
        if kind == "back":
            if not out.strip() and not taken:   # nothing of this dictation to take back: then it is something he is saying
                add(text[a:b] + rest.rstrip())
                at = b + len(rest)
                continue
            out = _taken_back(out)
            taken += 1
            fresh = not out or out.rstrip(" ")[-1:] in STOPS + "\n"
        elif kind == "open":
            if not SAID.search(out.rstrip()):
                out = out.rstrip(" ,،")
            out += (" " if out and out[-1] not in " \n" else "") + OPEN
        elif kind == "close":
            out = out.rstrip(" ,،") + CLOSE
            stop = next((c for c in rest if c in STOPS), "")
            if stop and out[-2:-1] not in STOPS:
                out += stop
            fresh = bool(stop)
        else:
            line = out.rsplit("\n", 1)[-1].strip()
            out = out.rstrip(" ")
            if stopped:
                out = out.rstrip(PUNCT) + ("." if line else "")
            elif not GREETING.match(line):
                out = out.rstrip(",،;؛:" if not line.endswith(":") else ",،")
            out += "\n\n" if kind == "para" else "\n"
            fresh = True
        at = b + len(rest)
    ended = todo and at >= len(text) and todo[-1][2] == "back"
    add(text[at:])
    return _done(out.rstrip(" ,،") if ended else out), taken, False


def _quotes(text: str, todo: list) -> list:
    """Quotation marks: an opening one that is set off, or that has a closing one after it; a closing one only after an
    opening one. "We have an open quote from the supplier" is neither."""
    keep, opened = [], None
    for i, c in enumerate(todo):
        a, b, kind, _ = c
        if kind == "open":
            before, arabic = text[max(a - 80, 0):a].rstrip(), bool(ARABIC.search(text[a:b]))
            ready = arabic or not before or before[-1] in PUNCT or bool(SAID.search(before))
            paired = any(x[2] == "close" for x in todo[i + 1:])
            alone = _meant(text, a, b, kind) and not text[a:b].lower().endswith("s")
            if opened is None and ready and (paired or alone):
                opened = c
                keep.append(c)
        elif kind == "close":
            if opened is not None:
                opened = None
                keep.append(c)
        else:
            keep.append(c)
    return keep


def _done(out: str) -> str:
    return re.sub(r" +", " ", out).replace(OPEN, '"').replace(CLOSE, '"')


# ---------------------------------------------------------------------------------------------- the style of the app

_um = r"(?-i:[Uu]+h*m+|[Uu]+h+|[Ee]rm+)|[اأآ]*م{3,}|آ{2,}|ا{3,}"
_aside = rf"(?:{_um}|(?-i:er)|you know|يعني)"
BETWEEN = re.compile(rf"[,،](?:\s*{_aside}[,،])+\s*", re.I)                        # it was, you know, hard
FILLER = re.compile(rf"(^|[\s\"])(?:{_um})(?![\w'’-]|\s+oh\b)([,،.…]*)(?:\s+|$)", re.I)


def tidied(text: str) -> str:
    """Without the sounds people make while they think. Nothing else goes: "like" and "I mean" are also words."""
    def one(m: re.Match) -> str:
        at = m.string[:m.start()].rstrip()
        rest = m.string[m.end():]
        mark = m.group(2)
        if not rest:
            return ""
        if not mark and m.group(0).strip(' "')[:1].isupper() and re.match(r"[A-Z][a-z]", rest):
            return m.group(0)              # Um Khaled, Umm Al Quwain
        if at and at[-1] not in PUNCT and mark:
            return mark[0] + " "           # "went home um, and then" keeps its comma
        return m.group(1)
    lines = []
    for line in text.split("\n"):
        new = FILLER.sub(one, BETWEEN.sub(" ", line))
        if new != line:
            new = new.strip()
            if line[-1] in STOPS and new[-1:] not in STOPS:   # it stood at the end: the full stop belongs to what is left
                new = new.rstrip(" ,،") + line[-1] if new else ""
            if re.match(r"[A-Z]", line):
                new = _capital(new)
            new = re.sub(r"([.!?]\s+)([a-z]+)", lambda m: m.group(1) + _capital(m.group(2)), new) if re.search(r"[.!?]\s+U[hm]", line) else new
        lines.append(new)
    out = "\n".join(lines)
    return out if out.strip() else text     # it was all there was: better typed than lost


CODE_NAMES = set("""docker python react java javascript typescript kubernetes postgres redis linux windows chrome firefox safari brave claude github
gitlab terraform ansible django flask rails laravel swift kotlin""".split())


ORDERS = set("""list show open close run add fix make set get check test build install update remove delete create write read print move copy rename
change use start stop send call find look mark commit push pull merge deploy reset clear go keep put turn try wait help return import export""".split())


def _is_a_name(word: str) -> bool:
    """Written with a capital also in the middle of a sentence, by the Mac's own list: Tom, but not Send. What is said all
    the time (Will, The) is not taken for one."""
    ordinary("")
    return word.lower() not in COMMON | ORDERS and (word in (_proper or ()) or word.lower() in CODE_NAMES)


def plain(text: str, names: list[str]) -> str:
    """For code and terminals: no capital at the start and no full stop at the end, of every line."""
    keep = {n.split()[0].lower() for n in names if n[:1].isupper()} | CALENDAR | {"i", "i'm", "i'll", "i've", "i'd"}
    out = []
    for line in text.split("\n"):
        first = re.match(r"([A-Z][a-z'’]*)(?![\w@/]|\.\w)", line)
        if first and first.group(1).lower().replace("’", "'") not in keep and not _is_a_name(first.group(1)):
            line = line[0].lower() + line[1:]
        out.append(line[:-1] if line.endswith(".") and not line.endswith("..") else line)
    return "\n".join(out)


def finish(text: str, style: str = "", edits: bool = False, hold: bool = False, names: list[str] | None = None) -> dict:
    """What is typed for what was heard: {"text", "taken": how often something was taken back, "held"}. Without style
    and edits (another device, the assistant) only his words are put right."""
    text, taken, held = put_right(text), 0, False
    if edits:
        text, taken, held = commands(text, hold)
    return {"text": styled(text, style, names), "taken": taken, "held": held}


def styled(text: str, style: str, names: list[str] | None = None) -> str:
    if style in ("tidy", "plain"):
        text = tidied(text)
    if style == "plain":
        text = plain(text, [*terms(), *(names or [])])
    return text


def answer(heard: str, *args, **kw) -> dict:
    """As _answer below; whatever goes wrong in there, what was said is typed as it was heard."""
    try:
        return _answer(heard, *args, **kw)
    except Exception:  # noqa: BLE001
        print(f"dictation: left as heard\n{traceback.format_exc()}", file=sys.stderr, flush=True)
        return {"text": heard}


def _answer(heard: str, q: dict, final: bool = True, speaking=None, clean=None, names: list[str] | None = None) -> dict:
    """What the speech service answers for a dictation. q: the request's parameters: style (spoken, tidy, plain),
    edits=1 (carry out spoken commands) and clean=1 (let the language model go over the finished text). speaking: the
    dictation in progress, which remembers from one piece of sound to the next whether a command was at the end."""
    def asked(name: str) -> str:
        return (q.get(name) or [""])[0]
    style, edits = asked("style"), asked("edits") == "1"
    got = finish(heard, "", edits, hold=not final)
    if not final and speaking is not None:
        # A command at the end waits for one more look: if he has said nothing after it by then, it was one.
        waited, speaking.waits = getattr(speaking, "waits", False), got["held"]
        if got["held"] and waited:
            got = finish(heard, "", edits)
    text = got["text"]
    if final and clean and asked("clean") == "1" and text.strip():
        new = "\n".join(" ".join(line.split()) for line in MARKS.sub("", clean(text)).strip().split("\n"))
        if "\n" not in text:
            text = new.replace("\n", " ")
        elif new.count("\n") == text.strip().count("\n"):   # it kept his lines; otherwise the text stays as he said it
            text = new
    out = {"text": styled(text, style, names)}
    if got["taken"]:
        out.update(taken=got["taken"], heard=put_right(heard))   # all of it, for the menu: taken back is not lost
    return out


def change(data: dict) -> tuple[int, dict]:
    """POST /words: {"learn": word, "heard": "a, b", "only": true} or {"forget": word}."""
    try:
        said = forget(data["forget"]) if data.get("forget") else learn(data.get("learn"), data.get("heard") or "", bool(data.get("only")))
        return 200, {"said": said, "words": words()}
    except RuntimeError as e:
        return 409, {"error": str(e), "words": words()}
    except OSError as e:
        return 409, {"error": f"The list of words could not be written: {e.strerror or e}.", "words": words()}


# ---------------------------------------------------------------------------------------------- a correction by hand

_ordinary: set[str] | None = None
_proper: set[str] | None = None


def ordinary(word: str) -> bool:
    """A word of plain English, by the Mac's own list."""
    global _ordinary, _proper
    if _ordinary is None:
        try:
            with open("/usr/share/dict/words", encoding="utf-8", errors="replace") as f:
                every = f.read().split("\n")
        except OSError:
            every = []
        _proper = {w for w in every if w[:1].isupper()}
        _ordinary = {w for w in every if w[:1].islower()} | COMMON | MODERN
    w = re.sub(r"['’]s?$", "", word.lower())
    return any(x in _ordinary for x in (w, re.sub(r"(?:es|s|d|ed|ing|ly|er|r)$", "", w), re.sub(r"(?:ed|ing)$", "e", w),
                                        re.sub(r"s$", "", w), re.sub(r"ies$", "y", w), re.sub(r"(.)\1(?:ed|ing)$", r"\1", w)) if x)


LETTERS = dict(zip("ابتثجحخدذرزسشصضطظعغفقكلمنهوي", ["", "p", "t", "s", "k", "", "k", "t", "s", "r", "s", "s", "s", "s", "t", "t", "s", "",
                                                    "k", "f", "k", "k", "l", "m", "n", "", "", ""]))


def _sound(s: str) -> str:
    """Roughly what it sounds like, so that بريا is near Priya and "cooper netties" near Kubernetes."""
    s = _fold(s)
    if ARABIC.search(s):
        s = "".join(LETTERS.get(c, "") for c in s)
    else:
        for a, b in (("tion", "sn"), ("ph", "f"), ("sh", "s"), ("ch", "k"), ("th", "t"), ("ck", "k")):
            s = s.replace(a, b)
        s = re.sub(r"[^a-z0-9]", "", s).translate(str.maketrans("cqgjbvdzx", "kkkkpftss"))
        s = re.sub(r"[aeiouyhw]", "", s)
    return re.sub(r"(.)\1+", r"\1", s)


def _alike(a: str, b: str) -> bool:
    x, y = _sound(a), _sound(b)
    if min(len(x), len(y)) >= 2 and difflib.SequenceMatcher(None, x, y).ratio() >= 0.65:
        return True
    if ARABIC.search(a) or ARABIC.search(b):
        return bool(x) and x == y
    return difflib.SequenceMatcher(None, re.sub(r"\W", "", a.lower()), re.sub(r"\W", "", b.lower())).ratio() >= 0.6


def correction(said: str, now: str) -> dict:
    """What he corrected by hand in a dictation that looks worth learning: {"word", "heard"}, or {}. A name or a term
    that sounds like what was typed, never a change of mind ("Tuesday" to "Wednesday") or of wording. "heard" is
    empty when what was typed is a word of its own: replacing that every time would spoil other sentences."""
    trim = f"{PUNCT}\"“”'’()"
    a, b = [w for w in said.split() if w.strip(trim)], [w for w in now.split() if w.strip(trim)]
    if not a or not b or len(a) > 400 or len(b) > 440:
        return {}
    bare = [[w.strip(trim) for w in x] for x in (a, b)]
    ops = [o for o in difflib.SequenceMatcher(None, *bare, autojunk=False).get_opcodes() if o[0] != "equal"]
    if sum(max(o[2] - o[1], o[4] - o[3]) for o in ops) > max(3, len(a) // 3):
        return {}   # rewritten, not corrected
    known = {w["word"].lower(): [_fold(h) for h in w["heard"]] for w in words()}
    for tag, i, j, k, n in ops:
        if tag != "replace" or j - i > 3 or n - k > 3:
            continue
        old, new = " ".join(bare[0][i:j]), re.sub(r"['’]s$", "", " ".join(bare[1][k:n]))
        old = re.sub(r"['’]s$", "", old)
        if ARABIC.search(new) or not re.search(r"[A-Za-z]{2}|[A-Za-z]\d|\d[A-Za-z]", new) or len(new) > MAX_WORD:
            continue   # a name in Arabic letters cannot be told from an ordinary word here
        begins = k == 0 or b[k - 1][-1:] in STOPS
        parts = new.split()
        named = [w for n_, w in enumerate(parts) if re.search(r"[A-Z]", w[1:] if begins and not n_ else w) or re.search(r"\d", w) or not ordinary(w)]
        if not named or all(w.lower() in CALENDAR | COMMON for w in named):
            if not (ARABIC.search(old) and new.lower() not in COMMON | CALENDAR):
                continue
        if old.lower() == new.lower():
            if not re.search(r"[a-z][A-Z]|[A-Za-z]\d|\d[A-Za-z]", new):
                continue   # only a capital: his choice for this sentence
            heard = ""
        elif not _alike(old, new):
            continue
        elif ARABIC.search(old):
            heard = "" if old in COMMON or len(old) < 3 else old
        else:
            olds = old.lower().split()
            heard = "" if all(w in COMMON for w in olds) or len(olds) == 1 and (ordinary(olds[0]) or len(olds[0]) < 3) else old.lower()
        if new.lower() in known and (not heard or _fold(heard) in known[new.lower()]):
            continue
        return {"word": new, "heard": heard}
    return {}

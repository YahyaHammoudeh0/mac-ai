"""Subtitles for whatever this Mac plays: what was said, or that in English or in Arabic.

The app sends the Mac's own sound in small pieces while subtitles are on (app/Subtitles.swift) and gets finished lines
back. A line is written once, when its phrase is over, and never changed afterwards: a line that changes while it is
being read is worse than one that comes half a second later. So the work here is to find where a phrase ends, soon but
not in the middle of a word (Cutter), and to do the rest quickly.

Nothing is kept: sound is thrown away as soon as it has been written down, lines when a dozen newer ones have come or
subtitles are turned off, and neither is ever logged. Nothing leaves this Mac either. Translation asks only the model
that runs here; where Righthand's model is in the cloud there is none, and the words are shown as they were said.

Dictation and calls come first. While somebody dictates the sound waits here. While a call is recorded on this Mac its
captions are used, so that nothing is transcribed twice.

No packages are needed to load this file: only Ears touches the models.
"""
from __future__ import annotations

import difflib
import http.client
import json
import re
import threading
import time
from collections import deque

FRAME = 512                  # samples the speech detector takes at a time
BYTES = FRAME * 2            # 16-bit sound
SECOND = 16000 / FRAME       # frames in a second
LANGUAGES = {"en": "English", "ar": "Arabic"}

GONE_S = 10.0                # the app sends sound several times a second; this long without any and it has gone
WAITING_S = 30.0             # sound that may pile up while others use the model; older sound is skipped
PATIENCE_S = 12.0            # a translation waits this long for the meeting copilot, then goes ahead beside it
OVERLAP = round(1.6 * SECOND)  # frames of a line that was cut off that are heard again with the next
KEPT = 12                    # lines, in memory only
JOIN = 180                   # lines that wait together are translated together, up to so many letters

ARABIC = re.compile(r"[ؠ-يٮ-ۓۺ-ۿ]")
LATIN = re.compile(r"[A-Za-zÀ-ɏ]")
MARKS = re.compile(r"[ً-ْٰ]")  # vowel signs: the recognizer puts them in at random, and nobody writes them


def _frames(seconds: float) -> int:
    return round(seconds * SECOND)


class Cutter:
    """Finds the phrases in a stream of "how likely is this speech", one number for every 32 ms.

    A long pause always ends a phrase. The longer the phrase already is, the shorter the pause that will do; and one
    that goes on without any is cut where the voice is weakest, so that a line never takes more than FULL to come and
    fits on the strip."""

    PAUSES = [(4.0, 0.16), (2.2, 0.26), (0.0, 0.45)]  # once a phrase is this long, a pause of so much ends it
    FULL, FROM = 6.0, 3.0    # no phrase is longer; one without a pause is cut somewhere after FROM
    PAD = _frames(0.16)      # sound taken along on both sides: the detector hears a voice a little late
    LEAST = 5                # frames of voice: less is a click

    def __init__(self, at: int = 0) -> None:
        self.at = at                     # the next frame
        self.start: int | None = None    # the first frame of the phrase being said
        self._new()

    def _new(self) -> None:
        self.likely: list[float] = []    # of each frame since start
        self.loud: list[float] = []
        self.quiet = 0                   # frames since a voice was last heard
        self.before = self.PAD           # frames of the sound before start that belong to it

    def feed(self, likely: float, loud: float = 0.0) -> tuple[int, int, bool] | None:
        """The phrase that ends with this frame, as (first frame, one past the last, whether it was cut off), or None."""
        n, self.at = self.at, self.at + 1
        if self.start is None:
            if likely < 0.5:
                return None
            self.start = n
        self.likely.append(likely)
        self.loud.append(loud)
        self.quiet = self.quiet + 1 if likely < 0.35 else 0
        said = len(self.likely) - self.quiet
        if self.quiet >= next(_frames(pause) for long, pause in self.PAUSES if said >= _frames(long)):
            return self.end()
        if said < _frames(self.FULL):
            return None
        # nobody paused: the tenth of a second with the least voice in it is the likeliest gap between two words
        most = max(self.loud) or 1.0
        weak = min(range(_frames(self.FROM), len(self.likely) - 2 * self.LEAST),  # what is left is a phrase too
                   key=lambda i: sum(self.likely[i - 1:i + 2]) + sum(self.loud[i - 1:i + 2]) / most)
        first, cut = max(0, self.start - self.before), self.start + weak
        self.start, self.before, self.likely, self.loud = cut, 0, self.likely[weak:], self.loud[weak:]
        return first, cut, True

    def end(self) -> tuple[int, int, bool] | None:
        """Ends the phrase here, if one is being said."""
        if self.start is None:
            return None
        first, last = max(0, self.start - self.before), self.start + len(self.likely) - self.quiet + min(self.quiet, self.PAD)
        enough = sum(1 for p in self.likely if p >= 0.5) >= self.LEAST
        self.start = None
        self._new()
        return (first, last, False) if enough else None


class Ears:
    """The speech models, through the thread of the speech service that owns them (Worker)."""

    CONTEXT = ("People may mix Arabic and English in one sentence. Write Arabic words in Arabic letters and English words "
               "in English letters, as they are spoken.")
    SILENT = 60              # of 32768: nothing is playing

    def __init__(self, worker, priority: int, names, foreign) -> None:
        self.worker, self.priority, self.names, self.foreign = worker, priority, names, foreign
        self.state = None    # what the detector remembers of the sound so far

    def ready(self) -> bool:
        return self.worker.ready

    def voice(self, pcm: bytes) -> list[tuple[float, float]]:
        """How likely each frame is speech, and how loud it is. Silence costs nothing."""
        import numpy as np
        sound = np.frombuffer(pcm, dtype="<i2").astype(np.float32).reshape(-1, FRAME) / 32768
        if float(abs(sound).max(initial=0)) * 32768 < self.SILENT:
            self.state = None
            return [(0.0, 0.0)] * len(sound)
        loud = np.sqrt((sound ** 2).mean(axis=1))

        def listen() -> list[float]:
            import mlx.core as mx
            out = []
            for frame in sound:
                likely, self.state = self.worker.vad.feed(frame, self.state)
                out.append(likely)
            mx.eval(out, self.state.state, self.state.context)
            return [float(x[0, 0]) for x in out]
        return list(zip(self.worker.call(listen, self.priority), loud.tolist()))

    def words(self, pcm: bytes) -> tuple[str, str]:
        """What was said, and in which language as the recognizer heard it ("English", "Arabic", ...)."""
        import numpy as np
        sound = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        if len(sound) < 8000:
            sound = np.concatenate([sound, np.zeros(8000 - len(sound), dtype=np.float32)])
        names = self.names()
        context = self.CONTEXT + (f" Names: {', '.join(names[:60])}." if names else "")

        def write() -> tuple[str, str]:
            for hint in (context, None):  # with a hint in front, some very short phrases come back empty
                r = self.worker.asr.generate(sound, max_tokens=160, system_prompt=hint)
                text = " ".join(str(r.text).split())
                if text:
                    return text, (r.language or [None])[0] or ""
            return "", ""
        text, language = self.worker.call(write, self.priority)
        if not re.search(r"\w", text) or self.foreign.search(text):
            return "", ""    # nothing, or made up from noise
        return MARKS.sub("", text), language


class NotHere(Exception):
    """There is no model on this Mac that could translate now. Says why, for the strip."""


class Translator:
    """The language model on this Mac, asked directly and never through the assistant, which may be Claude or ChatGPT."""

    CLOUD = "Translating needs a model on this Mac, and Righthand's is in the cloud. Nothing was sent there: this is what was said."
    NONE = "There is no model on this Mac to translate with, so this is what was said."
    STARTS = "The model on this Mac is still starting, so this is what was said."
    SILENT = "The model on this Mac does not answer, so this is what was said."
    RULES = ("You write subtitles. Translate the next line into {language}. It comes from an automatic transcript: read past its "
             "mistakes, and it may be only a part of a sentence. Write plain, natural {language}, no longer than the line, with "
             "{names}. Answer with the translation alone.")
    # The model server keeps its reading of every prompt on disk to be quicker with the next: 68 MB for a line, and after
    # a quarter of an hour of subtitles nothing else would be left in there. With this it keeps nothing of it.
    HEADERS = {"Content-Type": "application/json", "X-oMLX-Cache-Store": "off", "X-Righthand-Wait": "0"}
    NAMES = {"en": "names in English letters", "ar": "names of people and places in Arabic letters, and of products as they are"}

    def __init__(self, port: int = 8750) -> None:
        self.port = port
        self.silent = -1e9   # when it last did not answer: it is left alone for a while, or every line would wait for it
        self.woken = -1e9    # when it was last asked to start
        self.none = False    # it was asked and there is none

    def _here(self, timeout: float) -> tuple[http.client.HTTPConnection, str]:
        """A connection to the model server and the name of the model it has loaded, if that model runs on this Mac.
        The question that follows goes through the same connection and so to the very program that said so: were it
        started again in between with a cloud service, the connection would be gone and nothing sent."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            c.request("GET", "/status")
            c.auto_open = 0
            said = json.loads(c.getresponse().read())
            if said.get("cloud") or said.get("engine") == "cloud":
                raise NotHere(self.CLOUD)
            if said.get("backend") != "running":
                self._wake(said.get("backend"))
                raise NotHere(self.NONE if self.none else self.STARTS)
            self.none = False
            return c, said.get("loaded") or "local"
        except (OSError, ValueError, http.client.HTTPException, AttributeError):
            c.close()
            raise NotHere(self.SILENT) from None
        except NotHere:
            c.close()
            raise

    def _wake(self, state: str = "") -> None:
        """The first question after a while takes seconds, or a minute where the model was put away for want of use. So one
        that holds nothing said is asked ahead."""
        if state == "starting" or time.monotonic() - self.woken < 60:
            return
        self.woken = time.monotonic()

        def ask() -> None:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=300)
            try:
                c.request("POST", "/v1/chat/completions", json.dumps(
                    {"model": "local", "messages": [{"role": "user", "content": "."}], "max_tokens": 1}), self.HEADERS)
                r = c.getresponse()
                self.none = r.status == 503 and b"no model to serve" in r.read()
            except (OSError, http.client.HTTPException):
                pass
            finally:
                c.close()
        threading.Thread(target=ask, daemon=True).start()

    def check(self) -> None:
        """Raises NotHere if there is no model to ask, before anything has been said."""
        self._here(3)[0].close()
        self._wake()

    def say(self, text: str, to: str, before: list[tuple[str, str]] = ()) -> str:
        """The line in the other language; "" if what came back cannot be one. NotHere if there is no model to ask."""
        if time.monotonic() - self.silent < 15:
            raise NotHere(self.SILENT)
        c, model = self._here(10)
        messages = [{"role": "system", "content": self.RULES.format(language=LANGUAGES[to], names=self.NAMES[to])}]
        for said, meant in before:
            messages += [{"role": "user", "content": said}, {"role": "assistant", "content": meant}]
        body = {"model": model, "messages": messages + [{"role": "user", "content": text}], "temperature": 0,
                "max_tokens": min(400, 40 + len(text)), "chat_template_kwargs": {"enable_thinking": False}}
        try:
            c.request("POST", "/v1/chat/completions", json.dumps(body).encode(), self.HEADERS)
            r = c.getresponse()
            answer = json.loads(r.read())
            out = answer["choices"][0]["message"]["content"] or ""
        except (OSError, ValueError, KeyError, IndexError, TypeError, http.client.HTTPException):
            self.silent = time.monotonic()
            raise NotHere(self.SILENT) from None
        finally:
            c.close()
        out = " ".join(re.sub(r"<think>.*?</think>", "", out, flags=re.S).split()).strip("\"“”«» ")
        right = is_arabic(out) if to == "ar" else not is_arabic(out)
        return MARKS.sub("", out) if out and right and len(out) <= 60 + 3 * len(text) else ""


def is_arabic(text: str) -> bool:
    return len(ARABIC.findall(text)) > len(LATIN.findall(text))


def needs(text: str, language: str, to: str) -> bool:
    """Whether a line has to be translated. Any Arabic in it has to for English; an English word or two in an Arabic
    sentence is how people talk, and stays."""
    if to == "en":
        return bool(ARABIC.search(text)) or language not in ("", "English")
    return to == "ar" and not is_arabic(text) and bool(LATIN.search(text))


def goes_on(shown: list[str], text: str) -> str:
    """What is new in a text whose sound begins a little before the last line ended. That line was cut off in the middle
    of a sentence, and these are its last words."""
    def like(a: str, b: str) -> float:
        a, b = (re.sub(r"\W", "", w).casefold() for w in (a, b))
        return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0
    words = text.split()
    best, at = 0.0, -1
    for i, word in enumerate(words[:8]):
        for back in (1, 2):              # its last word, or the one before if that was heard differently this time
            if len(shown) >= back and like(word, shown[-back]) >= 0.75:
                score = like(word, shown[-back]) - 0.3 * (back - 1) + (
                    0.5 * like(words[i - 1], shown[-back - 1]) if i and len(shown) > back else 0)
                if score > best:
                    best, at = score, i + back - 1
    return " ".join(words[at + 1:])


class Session:
    """Subtitles from when they are turned on until they are turned off."""

    def __init__(self, ears, translator, to: str, busy, thinking, call, log) -> None:
        self.ears, self.translator, self.to, self.log = ears, translator, to, log
        ears.state = None
        self.busy, self.thinking, self.call = busy, thinking, call
        self.cv = threading.Condition()
        self.over = False
        self.seen = time.monotonic()     # when the app was last here
        self.sound, self.base = bytearray(), 0   # what is still to be written down, and which frame it begins with
        self.cutter = Cutter()
        self.phrases: deque = deque()
        self.cut: list[str] = []         # the last words of a line that was cut off in mid-sentence
        self.said: deque = deque()       # (text, language, who, since when it waits): to be translated, or passed on
        self.lines: deque = deque(maxlen=KEPT)
        self.count = 0
        self.before: deque = deque(maxlen=2)     # (when, line, translation, into): a sentence often goes on in the next line
        self.note, self.checked = "", ""
        self.in_call, self.call_at = "", -1.0

    def start(self) -> "Session":
        for work in (self._listen, self._tell):
            threading.Thread(target=self._keep_doing, args=(work,), daemon=True).start()
        return self

    def end(self) -> None:
        with self.cv:
            self.over = True
            self.sound.clear()
            for kept in (self.phrases, self.said, self.lines, self.before):
                kept.clear()
            self.cv.notify_all()

    def _keep_doing(self, work) -> None:
        while not self.over:
            if time.monotonic() - self.seen > GONE_S:
                return self.end()
            try:
                more = work()
            except Exception as e:  # noqa: BLE001  one line is lost, not the rest; what was said is not for the log
                self.log(f"subtitles: a line was lost ({type(e).__name__})")
                more = False
            if not more:
                with self.cv:
                    self.cv.wait(0.1)

    # ---- the app

    def add(self, pcm: bytes) -> None:
        with self.cv:
            self.seen = time.monotonic()
            if pcm and not self.over:
                self.sound += pcm[:len(pcm) - len(pcm) % 2]
                self.cv.notify_all()

    def after(self, last: int) -> tuple[list[dict], int]:
        """The lines that came after this one, and the number of the newest."""
        with self.cv:
            return [line for line in self.lines if line["id"] > last], self.count

    # ---- what was said

    def _listen(self) -> bool:
        """One thing at a time, so that dictation, which begins at any moment, waits for one at most. False: nothing to do."""
        call = self.call()
        if call is not None:
            return self._from_call(*call)
        self.in_call = ""
        self._skip()
        if self.busy() or not self.ears.ready():
            return False
        if self.phrases:
            self._write(*self.phrases.popleft())
            self._tidy()
            return True
        with self.cv:
            at = (self.cutter.at - self.base) * BYTES
            new = bytes(self.sound[at:min(len(self.sound) // BYTES * BYTES, at + 96 * BYTES)])
        if not new:
            return False
        for likely, loud in self.ears.voice(new):
            phrase = self.cutter.feed(likely, loud)
            if phrase:
                self.phrases.append(phrase)
        self._tidy()
        return True

    def _tidy(self) -> None:
        """Between phrases there is nothing to keep, and of one that is being said only that."""
        if not self.phrases:
            if self.cutter.start is None:
                self.cut = []
                self._forget(self.cutter.at)
            else:
                self._forget(self.cutter.start)

    def _skip(self) -> None:
        """Too far behind: what was said longest ago is left out, and the strip is up to date again."""
        late = len(self.sound) // BYTES - _frames(WAITING_S)
        if late > 0:
            self._forget(self.base + late + self.cutter.PAD, exactly=True)
            self.phrases = deque(p for p in self.phrases if p[0] >= self.base)
            if self.cutter.at < self.base or (self.cutter.start or self.base) < self.base:
                self.cutter = Cutter(max(self.cutter.at, self.base))

    def _forget(self, frame: int, exactly: bool = False) -> None:
        """Sound before this frame is no longer needed (but for the little that a phrase begins with)."""
        with self.cv:
            n = min(max(0, frame - (0 if exactly else OVERLAP if self.cut else self.cutter.PAD) - self.base), len(self.sound) // BYTES)
            del self.sound[:n * BYTES]
            self.base += n

    def _write(self, first: int, last: int, cut: bool) -> None:
        """Writes one phrase down. Where the last one was cut off for its length, the cut may have gone through a word. So
        that line was shown without its last word, and this one is heard from a little earlier and goes on from there."""
        with self.cv:
            begin = max(0, first - (OVERLAP if self.cut else 0) - self.base)
            pcm = bytes(self.sound[begin * BYTES:(last - self.base) * BYTES])
        text, language = self.ears.words(pcm) if pcm else ("", "")
        if self.cut:
            text = goes_on(self.cut, text)
        self.cut = []
        if cut and len(text.split()) > 3:
            text = text.rsplit(None, 1)[0].rstrip(".,،")
            self.cut = text.split()[-3:]
        self._say(text, language, "")

    def _from_call(self, name: str, captions: list[tuple[float, str, str]]) -> bool:
        if name != self.in_call:
            for phrase in [*self.phrases, self.cutter.end()]:  # begun before the recording, so not in its captions in full
                if phrase and self.sound:
                    self._write(*phrase)
            with self.cv:                # from here on its captions, beginning with the next one
                self.sound.clear()
            self.phrases.clear()
            self.cutter, self.base, self.cut = Cutter(), 0, []
            self.in_call, self.call_at = name, captions[-1][0] if captions else -1.0
        new = [c for c in captions if c[0] > self.call_at]
        for at, who, text in new:
            self.call_at = at
            self._say(MARKS.sub("", text), "", who)
        with self.cv:
            self.sound.clear()
        return bool(new)

    def _say(self, text: str, language: str, who: str) -> None:
        if text:
            with self.cv:
                if not self.over:
                    self.said.append((text, language, who, time.monotonic()))
                    self.cv.notify_all()

    # ---- and in the other language

    def _tell(self) -> bool:
        if self.to != self.checked:      # said at once if it cannot be done, not when the first words have come
            self.checked, self.note = self.to, ""
            try:
                if self.to:
                    self.translator.check()
            except NotHere as e:
                self.note = str(e)
        with self.cv:
            if not self.said:
                return False
            text, language, who, since = self.said[0]
        to, out = self.to, text
        if needs(text, language, to):
            if self.busy() or (self.thinking() and time.monotonic() - since < PATIENCE_S):
                return False
            n = 1
            with self.cv:                # what has piled up goes together: one question instead of several
                for more in list(self.said)[1:]:
                    if more[2] != who or not needs(more[0], more[1], to) or len(text) + len(more[0]) > JOIN:
                        break
                    text, n = f"{text} {more[0]}", n + 1
            now = time.monotonic()
            try:
                out = self.translator.say(text, to, [(a, b) for at, a, b, into in self.before if into == to and now - at < 20])
                self.note = ""
                if out:
                    self.before.append((now, text, out, to))
                out = out or text
            except NotHere as e:
                self.note, out = str(e), text
        else:
            n = 1
        with self.cv:
            if self.over:
                return False
            for _ in range(min(n, len(self.said))):
                self.said.popleft()
            self.count += 1
            self.lines.append({"id": self.count, "text": out, "who": who})
        return True


class Subtitles:
    """What the speech service holds: the session, when there is one, and the answers to the app and the assistant."""

    def __init__(self, ears, translator, busy, thinking, call, log) -> None:
        """busy: somebody is dictating. thinking: the meeting copilot is at work. call: the call being recorded on this Mac,
        as (its name, [(when, who, what the others said)]), or None."""
        self.parts = dict(ears=ears, translator=translator, busy=busy, thinking=thinking, call=call, log=log)
        self.session: Session | None = None
        self.lock = threading.Lock()

    def get(self) -> dict:
        """Whether they are on, never what was said: the assistant asks this, and its model may be in the cloud."""
        s = self.session
        on = bool(s) and not s.over
        return {"on": on, "to": s.to if on else "", "note": s.note if on else ""}

    def post(self, path: str, query: dict, body: bytes) -> tuple[int, dict]:
        """/subtitles/sound?to=en|ar|&after=<last line had> with the Mac's sound (16 kHz, 16 bit, one channel; none during a
        recorded call) -> the lines that are new. &new=1 turns them on; without it sound that comes late, after they were
        turned off, would turn them on again. /subtitles/stop."""
        with self.lock:
            s = self.session
            if path == "/subtitles/stop":
                if s:
                    s.end()
                self.session = None
                return 200, {"on": False}
            if path != "/subtitles/sound":
                return 404, {"error": "not found"}
            to = query.get("to", [""])[0]
            if to and to not in LANGUAGES:
                return 400, {"error": "subtitles are in en or ar, or as it was said"}
            if query.get("new") == ["1"]:
                if s:
                    s.end()
                s = self.session = Session(to=to, **self.parts).start()
            elif s is None or s.over:
                return 200, {"on": False, "lines": [], "last": 0, "note": ""}
        s.to = to
        s.add(body)
        after = query.get("after", ["0"])[0]
        lines, last = s.after(int(after) if after.isdigit() else 0)
        return 200, {"on": True, "lines": lines, "last": last, "note": s.note}

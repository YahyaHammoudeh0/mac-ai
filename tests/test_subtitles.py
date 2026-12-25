#!/usr/bin/env python3
"""Tests of the subtitles: where a line ends, what is translated and by whom, that calls and dictation come first, and that
nothing is kept (asr/subtitles.py, its routes in asr/service.py, agent/tools/subtitles.py). No models, no sound, no
packages, nothing outside a temporary folder.

    python3 tests/test_subtitles.py
"""
import atexit
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(HOME / "Meetings"))
(HOME / ".config" / "righthand").mkdir(parents=True)
(HOME / ".config" / "righthand" / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
sys.path[:0] = [str(REPO / "asr"), str(REPO / "agent")]
import subtitles as subs  # noqa: E402

VOICE, QUIET = (0.98, 0.3), (0.02, 0.0)


def until(ready, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ready():
            return True
        time.sleep(0.01)
    return False


def frames(*parts):
    """("voice", 2.0), ("quiet", 0.5) -> what the detector would say, frame by frame."""
    return [f for kind, s in parts for f in [VOICE if kind == "voice" else QUIET] * round(s * subs.SECOND)]


def cut(*parts):
    c = subs.Cutter()
    return [p for p in (c.feed(*f) for f in frames(*parts)) if p] + [p for p in [c.end()] if p]


class WhereALineEnds(unittest.TestCase):
    def test_a_long_pause_ends_a_phrase_and_a_short_one_does_not(self):
        self.assertEqual(len(cut(("voice", 1), ("quiet", 0.3), ("voice", 1), ("quiet", 1), ("voice", 1), ("quiet", 1))), 2)

    def test_the_longer_it_is_the_shorter_the_pause_that_will_do(self):
        self.assertEqual(len(cut(("voice", 3), ("quiet", 0.3), ("voice", 1), ("quiet", 1))), 2)
        self.assertEqual(len(cut(("voice", 3), ("quiet", 0.2), ("voice", 0.8), ("quiet", 1))), 1)
        self.assertEqual(len(cut(("voice", 5), ("quiet", 0.2), ("voice", 1), ("quiet", 1))), 2)

    def test_it_is_told_soon(self):
        c, heard = subs.Cutter(), frames(("voice", 1), ("quiet", 1))
        at = next(i for i, f in enumerate(heard) if c.feed(*f))
        self.assertLess((at + 1) / subs.SECOND - 1, 0.5, "half a second after the last word at most")

    def test_somebody_who_never_pauses(self):
        got = cut(("voice", 20), ("quiet", 1))
        self.assertTrue(all(b - a <= subs._frames(subs.Cutter.FULL) + 2 * subs.Cutter.PAD for a, b, _ in got))
        self.assertTrue(all(was_cut for _, _, was_cut in got[:-1]) and not got[-1][2])
        for (_, last, _), (first, _, _) in zip(got, got[1:]):
            self.assertEqual(first, last, "nothing twice and nothing left out")

    def test_it_is_cut_where_the_voice_is_weakest(self):
        heard = frames(("voice", 7))
        weak = round(4.5 * subs.SECOND)
        for i in (weak - 1, weak, weak + 1):
            heard[i] = (0.7, 0.05)
        c = subs.Cutter()
        first = next(p for p in (c.feed(*f) for f in heard) if p)
        self.assertEqual(first, (0, weak, True))

    def test_a_click_is_not_a_phrase(self):
        self.assertEqual(cut(("quiet", 1), ("voice", 0.07), ("quiet", 1)), [])

    def test_going_on_after_a_cut(self):
        shown = "the snow melts in the hills and".split()
        for text, new in (("in the hills and the people who live there", "the people who live there"),
                          ("the hills, and the people", "the people"),
                          ("lls and the people", "the people"),
                          ("the hills end the people", "the people"),          # its last word heard differently
                          ("Nobody knows how high it will be", "Nobody knows how high it will be")):
            self.assertEqual(subs.goes_on(shown[-3:], text), new)
        self.assertEqual(subs.goes_on(["على", "الكراج", "فيها"], "الكراج فيها مشكلة والقطعة"), "مشكلة والقطعة")
        self.assertEqual(subs.goes_on(shown[-3:], ""), "")


class WhatIsTranslated(unittest.TestCase):
    def test_needs(self):
        for text, language, to, want in (
                ("Good morning.", "English", "en", False), ("صباح الخير", "Arabic", "en", True), ("بكرا عندنا meeting", "Arabic", "en", True),
                ("Guten Morgen", "German", "en", True), ("Good morning.", "", "en", False), ("Good morning.", "English", "ar", True),
                ("بكرا عندنا meeting مع Tom", "Arabic", "ar", False), ("12:30", "", "ar", False), ("صباح الخير", "Arabic", "", False)):
            self.assertEqual(subs.needs(text, language, to), want, (text, to))


class Model:
    """In place of the model server: says what it is and keeps what it was asked."""

    def __init__(self, status, answer="ترجمة", code=200, wait=0.0):
        self.status, self.answer, self.code, self.wait, self.asked, self.headers = status, answer, code, wait, [], []
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._json(200, me.status)

            def do_POST(self):
                me.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                me.headers.append(dict(self.headers))
                time.sleep(me.wait)
                self._json(me.code, {"choices": [{"message": {"content": me.answer}}]} if me.code == 200 else
                           {"error": {"message": "local LLM unavailable: no model to serve: nothing complete"}})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


RUNNING = {"backend": "running", "engine": "omlx", "model": "main", "loaded": "main"}


class Translating(unittest.TestCase):
    def model(self, *a, **k):
        m = Model(*a, **k)
        self.addCleanup(m.close)
        return m, subs.Translator(m.port)

    def why(self, t):
        with self.assertRaises(subs.NotHere) as e:
            t.say("Good morning.", "ar")
        return str(e.exception)

    def test_the_model_on_this_mac(self):
        m, t = self.model({**RUNNING, "loaded": "a second one"}, answer="«صباحُ الخير»\n")
        self.assertEqual(t.say("Good morning.", "ar", [("Hello.", "مرحبا.")]), "صباح الخير")
        asked = m.asked[0]
        self.assertEqual(asked["model"], "a second one", "the model that is loaded: asking for the other would swap them")
        self.assertIn("Arabic", asked["messages"][0]["content"])
        self.assertEqual([x["content"] for x in asked["messages"][1:]], ["Hello.", "مرحبا.", "Good morning."])
        self.assertEqual(m.headers[0].get("X-oMLX-Cache-Store"), "off", "or the model server keeps its reading of it on disk")

    def test_never_a_model_in_the_cloud(self):
        for status in ({**RUNNING, "engine": "cloud"}, {**RUNNING, "cloud": "http://127.0.0.1:8757/v1"}, {**RUNNING, "cloud": "https://example.com/v1"}):
            m, t = self.model(status)
            self.assertIn("cloud", self.why(t))
            with self.assertRaises(subs.NotHere):
                t.check()
            time.sleep(0.05)
            self.assertEqual(m.asked, [], "not a word was sent, nor a question without words")

    def test_the_program_that_answers_is_the_one_that_was_asked(self):
        """Started again with a cloud service between the two questions: the second does not find another way there."""
        m, t = self.model(RUNNING)
        real = subs.Translator._here

        def and_then_it_ends(self, timeout):
            c, name = real(self, timeout)
            c.sock.close()
            c.sock = None
            return c, name
        with mock.patch.object(subs.Translator, "_here", and_then_it_ends):
            self.assertIn("does not answer", self.why(t))
        self.assertEqual(m.asked, [])

    def test_no_model(self):
        m, t = self.model({"backend": "stopped", "engine": "mlx_lm"}, code=503)
        self.assertIn("still starting", self.why(t))
        self.assertTrue(until(lambda: t.none))
        self.assertIn("no model on this Mac", self.why(t))
        self.assertEqual([x["messages"][0]["content"] for x in m.asked], ["."], "asked to start with nothing that was said")

    def test_one_that_does_not_answer_is_left_alone_for_a_while(self):
        t = subs.Translator(1)
        self.assertIn("does not answer", self.why(t))
        m, t = self.model(RUNNING, code=500)
        self.assertIn("does not answer", self.why(t))
        self.assertIn("does not answer", self.why(t))
        self.assertEqual(len(m.asked), 1)

    def test_an_answer_that_is_no_translation(self):
        for answer in ("", "Good morning.", "كلام " * 100):
            _, t = self.model(RUNNING, answer=answer)
            self.assertEqual(t.say("Good morning.", "ar"), "")


class Ears:
    """Hears what the test says: every byte of "sound" is 1 for voice and 0 for quiet."""

    def __init__(self, *lines):
        self.lines, self.heard, self.state = list(lines), [], None

    def ready(self):
        return True

    def voice(self, pcm):
        return [VOICE if pcm[i] else QUIET for i in range(0, len(pcm), subs.BYTES)]

    def words(self, pcm):
        self.heard.append(len(pcm) / 32000)
        return self.lines.pop(0) if self.lines else ("", "")


def sound(*parts):
    return b"".join((b"\1" if kind == "voice" else b"\0") * (round(s * subs.SECOND) * subs.BYTES) for kind, s in parts)


class Translator:
    def __init__(self):
        self.asked, self.fails = [], ""

    def check(self):
        if self.fails:
            raise subs.NotHere(self.fails)

    def say(self, text, to, before):
        self.check()
        self.asked.append((text, to, before))
        return f"[{to}] {text}"


class OneSession(unittest.TestCase):
    def begin(self, to="", ears=None, **k):
        self.log = []
        self.busy, self.thinking, self.call, self.t = [False], [False], [None], Translator()
        parts = dict(busy=lambda: self.busy[0], thinking=lambda: self.thinking[0], call=lambda: self.call[0], log=self.log.append)
        s = subs.Session(ears or Ears(), k.get("translator", self.t), to, **parts).start()
        self.addCleanup(s.end)
        return s

    def texts(self, s, n):
        self.assertTrue(until(lambda: len(s.after(0)[0]) >= n), s.after(0))
        return [x["text"] for x in s.after(0)[0]]

    def test_lines_in_order_and_translated_where_they_have_to_be(self):
        ears = Ears(("Good morning.", "English"), ("كيفك؟", "Arabic"), ("Fine.", "English"))
        s = self.begin("en", ears)
        s.add(sound(*[("voice", 1), ("quiet", 0.7)] * 3))
        self.assertEqual(self.texts(s, 3), ["Good morning.", "[en] كيفك؟", "Fine."])
        self.assertEqual(s.after(2)[0], [{"id": 3, "text": "Fine.", "who": ""}])
        self.assertEqual(s.after(3), ([], 3))
        self.assertTrue(all(1 <= h <= 1.5 for h in ears.heard), ears.heard)

    def test_the_sound_is_gone_once_it_is_written_down(self):
        s = self.begin("", Ears(("Hello.", "English")))
        s.add(sound(("quiet", 5), ("voice", 1), ("quiet", 3)))
        self.texts(s, 1)
        self.assertTrue(until(lambda: len(s.sound) <= subs.Cutter.PAD * subs.BYTES), len(s.sound))
        s.end()
        self.assertEqual((len(s.sound), len(s.said), len(s.lines), len(s.before)), (0, 0, 0, 0))
        self.assertEqual(self.log, [])

    def test_a_sentence_that_was_cut(self):
        ears = Ears(("The river rises when the snow melts in the hi.", "English"), ("melts in the hills every spring.", "English"))
        s = self.begin("", ears)
        s.add(sound(("voice", 9), ("quiet", 1)))
        self.assertEqual(self.texts(s, 2), ["The river rises when the snow melts in the", "hills every spring."])

    def test_dictation_comes_first(self):
        ears = Ears(("Hello.", "English"), ("مرحبا", "Arabic"))
        s = self.begin("en", ears)
        self.busy[0] = True
        s.add(sound(("voice", 1), ("quiet", 1)))
        time.sleep(0.4)
        self.assertEqual((ears.heard, s.after(0)[0]), ([], []))
        self.busy[0] = False
        self.assertEqual(self.texts(s, 1), ["Hello."], "it lags, and nothing is lost")

    def test_the_copilot_comes_first(self):
        s = self.begin("en", Ears(("مرحبا", "Arabic"), ("كيفك", "Arabic"), ("Hi.", "English")))
        self.thinking[0] = True
        s.add(sound(*[("voice", 1), ("quiet", 0.7)] * 3))
        time.sleep(0.5)
        self.assertEqual(self.t.asked, [])
        self.thinking[0] = False
        self.assertEqual(self.texts(s, 2), ["[en] مرحبا كيفك", "Hi."], "what waited is asked about in one go")
        self.thinking[0] = True
        with mock.patch.object(subs, "PATIENCE_S", 0.2):
            s._say("نعم", "Arabic", "")
            self.assertEqual(self.texts(s, 3)[-1], "[en] نعم", "but not for ever")

    def test_a_recorded_call_is_not_heard_twice(self):
        ears = Ears(("Before.", "English"), ("After.", "English"))
        s = self.begin("en", ears)
        s.add(sound(("voice", 1)))
        self.assertTrue(until(lambda: s.cutter.start is not None))
        self.call[0] = ("20261222-101500", [])
        self.assertEqual(self.texts(s, 1), ["Before."], "what was being said as it began")
        s.add(sound(("voice", 1), ("quiet", 1)))
        self.call[0] = ("20261222-101500", [(1.0, "Priya Nair", "صباح الخير"), (3.0, "", "Morning.")])
        self.assertEqual(self.texts(s, 3)[1:], ["[en] صباح الخير", "Morning."])
        self.assertEqual([x["who"] for x in s.after(1)[0]], ["Priya Nair", ""])
        self.assertEqual(len(ears.heard), 1)
        self.call[0] = None
        time.sleep(0.25)
        s.add(sound(("voice", 1), ("quiet", 1)))
        self.assertEqual(self.texts(s, 4)[-1], "After.")

    def test_turned_on_in_the_middle_of_a_call(self):
        said = [(1.0, "", "Long ago."), (2.0, "", "A moment ago.")]
        with mock.patch.object(subs, "GONE_S", 60):
            s = self.begin("")
            s.end()
            s = subs.Session(Ears(), Translator(), "", busy=lambda: False, thinking=lambda: False, call=lambda: ("c", list(said)), log=print).start()
            self.addCleanup(s.end)
            self.assertTrue(until(lambda: s.in_call == "c"))
            said.append((3.0, "", "Now."))
            self.assertEqual(self.texts(s, 1), ["Now."])

    def test_without_a_model_the_words_are_shown_as_they_were_said(self):
        t = Translator()
        t.fails = "There is none."
        s = self.begin("en", Ears(("مرحبا", "Arabic")), translator=t)
        self.assertTrue(until(lambda: s.note == "There is none."), "said before anything has been heard")
        s.add(sound(("voice", 1), ("quiet", 1)))
        self.assertEqual(self.texts(s, 1), ["مرحبا"])
        t.fails = ""
        s._say("شكرا", "Arabic", "")
        self.assertEqual(self.texts(s, 2)[-1], "[en] شكرا")
        self.assertEqual(s.note, "")

    def test_far_behind_it_skips(self):
        s = self.begin("", Ears(*[(f"Line {n}.", "English") for n in range(40)]))
        self.busy[0] = True
        for _ in range(6):
            s.add(sound(*[("voice", 1.3), ("quiet", 0.7)] * 10))
        self.assertTrue(until(lambda: len(s.sound) <= subs.WAITING_S * 32000), len(s.sound) / 32000)
        self.busy[0] = False
        self.assertTrue(until(lambda: not s.phrases and len(s.sound) < 32000 and s.count >= 12), (s.count, len(s.sound)))
        self.assertLessEqual(s.count, 16)

    def test_a_model_that_breaks_costs_one_line(self):
        ears = Ears(("Second.", "English"))
        first = [True]
        words = ears.words

        def breaks(pcm):
            if first.pop() if first else False:
                raise ValueError("the secret words")
            return words(pcm)
        ears.words = breaks
        s = self.begin("", ears)
        s.add(sound(*[("voice", 1), ("quiet", 0.7)] * 2))
        self.assertEqual(self.texts(s, 1), ["Second."])
        self.assertEqual(self.log, ["subtitles: a line was lost (ValueError)"], "and what was said is not in the log")

    def test_the_app_is_gone(self):
        with mock.patch.object(subs, "GONE_S", 0.2):
            s = self.begin("")
            self.assertTrue(until(lambda: s.over, 2))


class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """asr/service.py without its models: the thread that loads them is not started."""
        spec = importlib.util.spec_from_file_location("speech_service", REPO / "asr" / "service.py")
        cls.s = importlib.util.module_from_spec(spec)
        sys.modules["speech_service"] = cls.s
        with mock.patch.dict(sys.modules, {"numpy": mock.MagicMock(), "soundfile": mock.MagicMock()}), mock.patch.object(threading.Thread, "start"):
            spec.loader.exec_module(cls.s)
        cls.s.log = lambda m: None
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), cls.s.Handler)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def ask(self, path, body=None, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_port}{path}", data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_routes(self):
        ears = Ears(("Hello.", "English"))
        with mock.patch.dict(self.s.subs.parts, ears=ears, translator=Translator()):
            self.assertEqual(self.ask("/subtitles"), (200, {"on": False, "to": "", "note": ""}))
            self.assertEqual(self.ask("/subtitles/sound?to=fr", b"")[0], 400)
            self.assertEqual(self.ask("/subtitles/other", b"")[0], 404)
            self.assertEqual(self.ask("/subtitles/sound?to=en&after=0&new=1", sound(("voice", 1), ("quiet", 1)))[0], 200)
            got = []
            self.assertTrue(until(lambda: got.extend(self.ask("/subtitles/sound?to=en&after=0", b"")[1]["lines"]) or got))
            self.assertEqual(got[0]["text"], "Hello.")
            on = self.ask("/subtitles")
            self.assertEqual(on, (200, {"on": True, "to": "en", "note": ""}), "it says that they are on, not what they say")
            self.assertEqual(self.ask("/subtitles/sound?to=en&after=1", b"")[1], {"on": True, "lines": [], "last": 1, "note": ""})
            self.assertEqual(self.ask("/subtitles/stop", b"{}"), (200, {"on": False}))
            self.assertEqual(self.ask("/subtitles/sound?to=en&after=1", b"")[1]["on"], False, "sound that was on its way does not turn them on again")
            self.assertFalse(self.ask("/subtitles")[1]["on"])
            for path, body in (("/subtitles", None), ("/subtitles/sound?to=en", b"")):
                self.assertEqual(self.ask(path, body, Origin="https://example.com")[0], 403)
                self.assertEqual(self.ask(path, body, Host="example.com")[0], 403)

    def test_which_call(self):
        S = self.s.Seg

        class Call:
            stop_evt, lock, session, meta = threading.Event(), threading.Lock(), HOME / "20261222-101500", {}
            segs = [S("Me", 0, 1, "mine"), S("Others", 1, 2, "hi", name="Tom Berg"), S("Others", 2, 3, "yes")]
        Call.session.mkdir()
        sound = Call.session / "system.pcm"
        sound.touch()
        with mock.patch.object(self.s, "live", Call()):
            os.utime(sound, (1, 1))  # the app ended in the middle of the call, and nobody said so
            self.assertIsNone(self.s.call_on_this_mac())
            sound.write_bytes(b"\0\0")
            self.assertEqual(self.s.call_on_this_mac(), ("20261222-101500", [(1, "Tom Berg", "hi"), (2, "", "yes")]))
            with mock.patch.dict(Call.meta, device="laptop"):  # its sound is not what this Mac plays
                self.assertIsNone(self.s.call_on_this_mac())
            Call.stop_evt.set()
            self.assertIsNone(self.s.call_on_this_mac())
        self.assertIsNone(self.s.call_on_this_mac())

    def test_a_calls_captions_come_in_shorter_pieces_while_he_reads_them(self):
        brisk = [(0, 3), (3.4, 5), (5.4, 9), (9.4, 12)]  # nobody is silent for long
        self.assertEqual(self.s.utterances(brisk), [(0, 12)])
        self.assertEqual(self.s.utterances(brisk, 6.0), [(0, 5), (5.4, 9), (9.4, 12)])

    def test_dictation_is_noticed(self):
        self.assertFalse(self.s.subs.parts["busy"]())
        d = mock.Mock(touched=time.time())
        with mock.patch.dict(self.s.dictations, {"one": d}):
            self.assertTrue(self.s.subs.parts["busy"]())
            d.touched -= 5
            self.assertFalse(self.s.subs.parts["busy"]())


class Asking(unittest.TestCase):
    """The assistant's tool, with stand-ins for the app and the speech service."""

    def setUp(self):
        import core
        self.core = core
        spec = importlib.util.spec_from_file_location("righthand_tools_subtitles", REPO / "agent" / "tools" / "subtitles.py")
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.addCleanup(core.TOOLS.pop, "subtitles", None)
        self.state = {"on": False, "to": "", "note": ""}
        self.posted, self.does = [], True

        def run(cmd, **k):
            self.posted.append(cmd[1:])
            if self.does:
                self.state.update({"on": False, "to": ""} if cmd[2] == "off" else {"on": True, "to": "" if cmd[2] == "original" else cmd[2]})
        for target, new in ((self.m.subprocess, {"run": run}), (self.m.socket, {"create_connection": mock.Mock()}), (self.m, {"_state": lambda: dict(self.state)})):
            p = mock.patch.multiple(target, **new)
            p.start()
            self.addCleanup(p.stop)

    def say(self, show):
        return self.core.call_tool("subtitles", {"show": show})

    def test_on_and_off(self):
        self.assertEqual(self.say("english"), "Subtitles are on, in English.")
        self.assertEqual(self.say("As said"), "Subtitles are on, as it is said.")
        self.state["note"] = "There is no model on this Mac to translate with, so this is what was said."
        self.assertIn("But: There is no model", self.say("arabic"))
        self.assertEqual(self.say("off"), "Subtitles are off.")
        self.assertEqual([p[1] for p in self.posted], ["en", "original", "ar", "off"])

    def test_it_says_so_when_it_did_not_work(self):
        self.assertTrue(self.say("french").startswith("error: subtitles are one of"))
        self.does = False
        ticks = iter(range(1000))
        with mock.patch.object(self.m.time, "sleep"), mock.patch.object(self.m.time, "monotonic", lambda: next(ticks)):
            self.assertIn("did not come on", self.say("english"))
        with mock.patch.object(self.m.socket, "create_connection", side_effect=ConnectionRefusedError):
            self.assertIn("app is not running", self.say("english"))
        with mock.patch.object(self.m, "_state", side_effect=urllib.error.URLError("no")):
            self.assertIn("Speech is not answering", self.say("english"))


if __name__ == "__main__":
    unittest.main()

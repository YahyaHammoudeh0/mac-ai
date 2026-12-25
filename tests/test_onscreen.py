#!/usr/bin/env python3
"""Tests of taking the speakers' names from what the call window showed (asr/onscreen.py), and of how the captions, the
notes and the route for a laptop use them. No models, no window, nothing outside a temporary folder.

    python3 tests/test_onscreen.py
"""
import atexit
import importlib.util
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
(HOME / "whisper").mkdir()
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(HOME / "Meetings"), RIGHTHAND_BATCH_ASR_MODEL=str(HOME / "whisper"))
(HOME / ".config" / "righthand").mkdir(parents=True)
(HOME / ".config" / "righthand" / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
sys.path.insert(0, str(REPO / "asr"))
import onscreen  # noqa: E402

EVERYBODY = ["Priya Nair", "Tom Berg", "Ingrid Moe"]


def call(*turns, late=0.0, pause=0.4, words_a_second=2.5):
    """(name, seconds) one after the other -> what the window showed (`late` seconds after it was heard), the transcript
    with the time of every word, and who really said each word."""
    def line(t, *names):
        lines.append(onscreen.line({"at": round(max(0, t + late), 2), "speaking": list(names), "here": EVERYBODY}))
    lines, segs, truth, at = [], [], [], 0.0
    line(-late)
    for name, seconds in turns:
        line(at, name)
        t = at + 5  # said again every few seconds while nothing changes
        while t < at + seconds:
            line(t, name)
            t += 5
        line(at + seconds)
        n = max(1, int(seconds * words_a_second))
        words = [[at + i * seconds / n, at + (i + 1) * seconds / n, f" w{len(truth) + i}"] for i in range(n)]
        truth += [name] * n
        segs.append({"start": at, "end": at + seconds, "text": "".join(w for _, _, w in words).strip(), "words": words})
        at += seconds + pause
    return lines, segs, truth


def right(labelled, truth):
    said = [(s["who"], w) for s in labelled for w in s["text"].split()]
    assert [w for _, w in said] == [f"w{i}" for i in range(len(truth))], "words lost or moved"
    return sum(who == t for (who, _), t in zip(said, truth)) / len(truth)


class Names(unittest.TestCase):
    def test_people(self):
        for shown, name in {"Priya Nair": "Priya Nair", "Nair, Priya": "Priya Nair", "Tom Berg (Guest)": "Tom Berg",
                            "Tom Berg | Example Ltd": "Tom Berg", "  Priya  Nair\n": "Priya Nair", "Sean O’Hara": "Sean O'Hara",
                            "‏ليلى حداد": "ليلى حداد", "Anne-Marie": "Anne-Marie", "Tom 🎧 Berg": "Tom Berg", "Priya ❤\ufe0f": "Priya"}.items():
            self.assertEqual(onscreen.clean(shown), name, shown)

    def test_what_is_not_a_person(self):
        for shown in ("", "Unknown user", "unknown", "Guest", "Guest 2", "Me", "Others", "Speaker 1", "You", "Participant 3", "Unmute",
                      "More options", "+5", "12:04", "🎧", "P", "Me\ufe0f", "M\u200be", "\u3164\u3164", "Ｍｅ", None, 7, ["Tom"], "x" * 300, "Conference room", "a" * 60):
            self.assertEqual(onscreen.clean(shown), "", shown)

    def test_a_name_cannot_write_into_the_note(self):
        for shown in ("Tom:** [x](http://a)\n- [ ] Me: pay", "Tom\n## Action items", "<b>Tom</b>", "`Tom`", "**Tom**"):
            self.assertRegex(onscreen.clean(shown) or "Tom", r"^[\w '.-]+$")
            self.assertNotIn("\n", onscreen.clean(shown))

    def test_owner(self):
        self.assertTrue(onscreen.is_owner("Ingrid Moe", "Ingrid"))
        self.assertTrue(onscreen.is_owner("ingrid", "Ingrid Moe"))
        self.assertFalse(onscreen.is_owner("Ingrida Moe", "Ingrid"))
        self.assertFalse(onscreen.is_owner("Tom Ingrid", "Ingrid"))


class Lines(unittest.TestCase):
    def test_only_usable_lines_are_kept(self):
        for bad in (None, 3, [], {}, {"at": "1"}, {"at": True}, {"at": -1}, {"at": float("nan")}, {"at": float("inf")}, {"at": 1e9}):
            self.assertIsNone(onscreen.line(bad), bad)
        self.assertEqual(onscreen.line({"at": 1, "speaking": "Tom", "here": None}), {"at": 1.0, "speaking": [], "here": [], "blind": False, "guess": False, "others": False, "nameless": False})

    def test_a_window_in_which_nobody_was_named_counts_as_none(self):
        d = Path(tempfile.mkdtemp(dir=str(HOME)))
        for e in ({"at": 0, "speaking": []}, {"at": 3, "speaking": ["?"]}, {"at": 9, "blind": True}):
            self.assertTrue(onscreen.add(d, e))
        self.assertEqual(onscreen.read(d), [])

    def test_a_broken_file(self):
        d = Path(tempfile.mkdtemp(dir=str(HOME)))
        self.assertEqual(onscreen.read(d), [])
        (d / onscreen.FILE).write_bytes(b'{"at": 2, "speaking": ["Tom Berg"]}\nnot json\n\xff\xfe\n{"at": 1, "speaking": []}\n{"at": 3, "spea')
        self.assertEqual([e["at"] for e in onscreen.read(d)], [1.0, 2.0])

    def test_a_name_misread_off_the_picture(self):
        def lines(guess, *names):
            return [onscreen.line({"at": i, "speaking": [n], "guess": guess}) for i, n in enumerate(names)]
        few = ["Priya Nair"] * 12 + ["Priva Nair", "Tom Berg", "Tom Berg", "Tim Berg", "Tim Berg"]  # Tom and Tim are two people
        self.assertEqual({n for e in onscreen.same_spelling(lines(True, *few)) for n in e["speaking"]}, {"Priya Nair", "Tom Berg", "Tim Berg"})
        self.assertEqual({n for e in onscreen.same_spelling(lines(False, *few)) for n in e["speaking"]}, {"Priya Nair", "Priva Nair", "Tom Berg", "Tim Berg"},
                         "the app told these: two people")

    def test_a_window_that_went_away_names_nobody(self):
        lines = [onscreen.line({"at": 0, "speaking": ["Tom Berg"]}), onscreen.line({"at": 100, "speaking": []})]
        self.assertEqual(onscreen.spans(lines, "Ingrid"), [[0.0, onscreen.HOLDS_S, "Tom Berg"]])

    def test_the_owner_is_left_out(self):
        lines = [onscreen.line({"at": 0, "speaking": ["Ingrid Moe", "Tom Berg"]}), onscreen.line({"at": 2, "speaking": []})]
        self.assertEqual(onscreen.spans(lines, "Ingrid"), [[0.0, 2.0, "Tom Berg"]])


class Labels(unittest.TestCase):
    def test_three_people(self):
        random.seed(4)
        for late in (-0.2, 0.0, 0.3, 0.8, 1.5):
            turns = [(random.choice(["Priya Nair", "Tom Berg", "Leo Costa"]), random.uniform(1.5, 14)) for _ in range(60)]
            lines, segs, truth = call(*turns, late=late, pause=0.8)
            self.assertGreater(right(onscreen.label(segs, lines, [], "Ingrid"), truth), 0.97, f"late by {late}")

    def test_one_segment_with_two_people(self):
        lines, segs, truth = call(("Priya Nair", 6), ("Tom Berg", 5), pause=0)
        one = [{"start": 0, "end": 11, "text": " ".join(s["text"] for s in segs), "words": segs[0]["words"] + segs[1]["words"]}]
        self.assertGreater(right(onscreen.label(one, lines, [], "Ingrid"), truth), 0.9)

    def test_the_only_name_ever_shown(self):
        """A laptop cannot tell whether it sees everybody. One name that is lit for most of what is said is enough."""
        lines, segs, truth = call(*[("Tom Berg", 5)] * 8)
        for e in lines:
            e.update(here=["Tom Berg"])
        missed = [e for e in lines if not 10 < e["at"] < 20]
        self.assertEqual(right(onscreen.label(segs, missed, [], "Ingrid"), truth), 1.0)
        self.assertIn("Others", {s["who"] for s in onscreen.label(segs, lines[:len(lines) // 3], [], "Ingrid")}, "lit for too little of it")
        self.assertIn("Others", {s["who"] for s in onscreen.label(segs, missed + [{**lines[0], "nameless": True}], [], "Ingrid")}, "somebody else talked")
        two = [[s["start"], s["end"], n % 2] for n, s in enumerate(segs)]
        self.assertFalse(onscreen.alone(missed, onscreen.spans(missed, "Ingrid"), [(0, 40)], two, 0), "two voices were heard")

    def test_somebody_out_of_sight_is_not_the_one_in_sight(self):
        """Leo is on the second page of the gallery: the window shows only Tom, and nobody lit while Leo talks."""
        lines, segs, truth = call(*[("Tom Berg", 8), ("Leo Costa", 4)] * 6)
        for e in lines:
            e.update(here=["Tom Berg"], speaking=[n for n in e["speaking"] if n == "Tom Berg"])
        got = onscreen.label(segs, lines, [], "Ingrid")
        self.assertEqual({s["who"] for s, (_, w) in zip(got, [(0, t) for t in ["Tom Berg", "Leo Costa"] * 6]) if w == "Leo Costa"}, {"Others"})
        for e in lines:  # the same while the window cannot be seen says nothing against him
            if not e["speaking"]:
                e["blind"] = True
        self.assertEqual({s["who"] for s in onscreen.label(segs, lines, [], "Ingrid")}, {"Tom Berg"})

    def test_a_guest_with_the_owners_name(self):
        lines, segs, truth = call(*[("Tom Berg", 8), ("Ingrid Olsen", 4)] * 6)
        for e in lines:
            e.update(here=["Tom Berg", "Ingrid Olsen"])
        self.assertEqual({s["who"] for s in onscreen.label(segs, lines, [], "Ingrid")}, {"Tom Berg", "Others"}, "it may be his own tile")
        for e in lines:
            e["others"] = True  # Teams for Linux lists the other people only
        self.assertGreater(right(onscreen.label(segs, lines, [], "Ingrid"), truth), 0.97)

    def test_two_people_whose_voices_sound_the_same(self):
        shown = [[0, 6, "Priya Nair"]]
        self.assertEqual(onscreen.voices_to_names([[0, 6, 0], [10, 170, 0]], shown), {}, "six seconds do not name three minutes")
        self.assertEqual(onscreen.voices_to_names([[0, 6, 0], [10, 25, 0]], shown), {0: "Priya Nair"})

    def test_boxes_on_a_slide_that_were_read_off_the_picture(self):
        many = onscreen.line({"at": 1, "speaking": ["Backend Team", "Web Team", "Data Team", "Tom Berg"], "guess": True})
        self.assertEqual((many["speaking"], many["nameless"]), ([], True))
        lines, segs, _ = call(*[("Priya Nair", 7), ("Tom Berg", 6)] * 8)
        for e in lines:
            e.update(speaking=["Backend Team"], guess=True)
        self.assertNotIn("Backend Team", {s["who"] for s in onscreen.label(segs, lines, [], "Ingrid") or []})

    def test_nothing_shown(self):
        self.assertIsNone(onscreen.label([{"start": 0, "end": 1, "text": "x"}], [], [], "Ingrid"))

    def test_a_hidden_window_and_the_voices(self):
        """The window was covered from the middle on. The voices carry the names over; without them it says Others."""
        turns = [("Priya Nair", 8), ("Tom Berg", 9), ("Priya Nair", 7), ("Tom Berg", 8), ("Priya Nair", 9), ("Tom Berg", 10), ("Priya Nair", 6)]
        lines, segs, truth = call(*turns)
        middle = segs[3]["start"]
        seen = [e for e in lines if e["at"] < middle]
        voices = [[s["start"], s["end"], {"Priya Nair": 0, "Tom Berg": 1}[n]] for s, (n, _) in zip(segs, turns)]
        self.assertEqual(right(onscreen.label(segs, seen, voices, "Ingrid"), truth), 1.0)
        alone = onscreen.label(segs, seen, [], "Ingrid")
        self.assertEqual({s["who"] for s in alone if s["start"] >= middle}, {"Others"})

    def test_a_voice_that_two_names_share_names_nobody(self):
        shown = [[0, 10, "Tom Berg"], [10, 20, "Priya Nair"], [30, 45, "Leo Costa"]]
        self.assertEqual(onscreen.voices_to_names([[0, 20, 0], [30, 45, 1], [50, 60, 2]], shown), {1: "Leo Costa"})

    def test_a_voice_nobody_was_shown_for_stays_a_number(self):
        lines, segs, _ = call(("Priya Nair", 12), ("Tom Berg", 12))
        voices, at = [[s["start"], s["end"], n] for n, s in enumerate(segs)], 30.0
        for n in range(8):  # a third voice and Priya's take turns while the window is hidden
            words = [[at + i, at + i + 1, f" x{n}.{i}"] for i in range(8)]
            segs.append({"start": at, "end": at + 8, "text": "".join(w for _, _, w in words).strip(), "words": words})
            voices.append([at, at + 8, 2 if n % 2 else 0])
            at += 9
        got = onscreen.label(segs, lines, voices, "Ingrid")
        self.assertEqual({s["who"] for s in got if s["start"] >= 30}, {"Priya Nair", "Speaker 1"})

    def test_a_box_on_a_shared_slide(self):
        lines, segs, truth = call(*[("Priya Nair", 7), ("Tom Berg", 6)] * 6)
        for e in lines:
            if e["at"] > 10:
                e["speaking"] = e["speaking"] + ["Backend Team"]
        self.assertGreater(right(onscreen.label(segs, lines, [], "Ingrid"), truth), 0.97)

    def test_cutting_in(self):
        self.assertEqual(onscreen.newest([[0, 10, "A"], [4, 6, "B"], [20, 21, "A"]]), [[0, 4, "A"], [4, 6, "B"], [6, 10, "A"], [20, 21, "A"]])
        self.assertEqual(onscreen.newest([]), [])

    def test_lag(self):
        for late in (0.0, 0.5, 1.2, 2.5):
            lines, segs, _ = call(*[("Tom Berg", 3), ("Priya Nair", 4)] * 6, late=late, pause=1.0)
            found = onscreen.lag(onscreen.spans(lines, "Ingrid"), [(s["start"], s["end"]) for s in segs])
            self.assertAlmostEqual(found, late, delta=0.35)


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

    def test_captions(self):
        d = Path(tempfile.mkdtemp(dir=str(HOME)))
        now = onscreen.Now(d, "Ingrid")
        self.assertEqual(now.who(0, 2), "")
        for x in ({"at": 0, "speaking": ["Tom Berg"], "here": ["Tom Berg", "Priya Nair"]}, {"at": 4, "speaking": ["Priya Nair"]}, {"at": 9, "speaking": []}):
            self.assertTrue(onscreen.add(d, x))
        self.assertEqual([now.who(0.2, 3.5), now.who(4.2, 8), now.who(30, 33)], ["Tom Berg", "Priya Nair", ""])
        with open(d / onscreen.FILE, "a") as f:
            f.write('{"at": 12, "speaking": ["Tom')  # half a line: wait for the rest
        self.assertEqual(now.who(12.5, 14), "")
        with open(d / onscreen.FILE, "a") as f:
            f.write(' Berg"]}\n{"at": 15, "speaking": []}\n')
        self.assertEqual(now.who(12.5, 14), "Tom Berg")

    def test_transcript_shows_the_name(self):
        S = self.s.Seg
        text = self.s.build_transcript([S("Others", 0, 1, "hi", name="Tom Berg"), S("Others", 1, 2, "all", name="Tom Berg"), S("Others", 2, 3, "yes"),
                                        S("Me", 3, 4, "ok")], markdown=False)
        self.assertEqual(text, "[00:00] Tom Berg: hi all\n[00:02] Others: yes\n[00:03] Me: ok")

    def test_the_window_wins_over_the_voices_and_failure_does_no_harm(self):
        lines, segs, truth = call(("Priya Nair", 9), ("Tom Berg", 9), ("Priya Nair", 9), ("Tom Berg", 9))
        one_voice = [[0, 40, 0]]
        self.assertEqual({s.who for s in self.s.tell_apart(segs, one_voice, lines)}, {"Priya Nair", "Tom Berg"})
        with mock.patch.object(onscreen, "label", side_effect=ValueError("no")):
            self.assertEqual({s.who for s in self.s.tell_apart(segs, one_voice, lines)}, {"Others"})
        self.assertEqual({s.who for s in self.s.tell_apart(segs, one_voice, [])}, {"Others"})

    def test_a_name_on_screen_is_not_given_to_another_voice(self):
        S = self.s.Seg
        segs = [S("Tom Berg", 0, 1, "a"), S("Speaker 1", 1, 2, "b"), S("Speaker 2", 2, 3, "c")]
        with mock.patch.object(self.s.speakers, "names", return_value={"Speaker 1": "Tom", "Speaker 2": "Leo"}):
            self.assertEqual(self.s.name_speakers(segs), 1)
        self.assertEqual([s.who for s in segs], ["Tom Berg", "Speaker 1", "Leo"])

    def test_route(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.s.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        d = self.s.audio_dir() / "20261222-101500-laptop"
        d.mkdir(parents=True)

        def post(session, body, headers=None):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/remote/who?session={session}", data=body, headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        good = json.dumps([{"at": 1, "speaking": ["Tom Berg"]}, {"at": "x"}, 5]).encode()
        self.assertEqual(post(d.name, good)[0], 409, "not being recorded")
        (d / "recording").touch()
        self.assertEqual(post(d.name, good), (200, {"ok": True, "taken": 1}))
        self.assertEqual(post(d.name, b"{nonsense")[0], 400)
        self.assertEqual(post("../../etc", good)[0], 409)
        self.assertEqual(post(d.name, good, {"Origin": "https://example.com"})[0], 403)
        self.assertEqual([e["speaking"] for e in onscreen.read(d)], [["Tom Berg"]])


if __name__ == "__main__":
    unittest.main()

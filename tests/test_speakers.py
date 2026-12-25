#!/usr/bin/env python3
"""Tests of telling the other people on a call apart (asr/voices.py, asr/speakers.py) and of how the notes use it. The
models are stood in for: no download, no GPU, nothing outside a temporary folder. Those of voices.py need numpy and
scipy, and are skipped where a Python has neither.

    .venv/bin/python tests/test_speakers.py
"""
import atexit
import importlib.util
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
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
import speakers  # noqa: E402

try:
    import numpy as np
    import scipy  # noqa: F401
    import voices
except ImportError:
    np = None


def talk(*turns, pause=0.5):
    """(voice, seconds) one after the other -> spans, as the model finds them."""
    out, at = [], 0.0
    for voice, seconds in turns:
        out.append([at, at + seconds, voice])
        at += seconds + pause
    return out


def said(start, text, per_word=0.4):
    """A segment of the transcript with the times of its words."""
    words = [[round(start + i * per_word, 2), round(start + (i + 1) * per_word, 2), " " + w] for i, w in enumerate(text.split())]
    return {"start": start, "end": words[-1][1], "text": text, "words": words}


def conversation(*lines):
    """(who, text) one after the other -> what names() reads."""
    out, at = [], 0.0
    for who, text in lines:
        out.append({"who": who, "start": at, "end": at + 2, "text": text})
        at += 2.5
    return out


class People(unittest.TestCase):
    def test_two_who_take_turns(self):
        self.assertEqual(speakers.people(talk((3, 5), (1, 4), (3, 6), (1, 3), (3, 4), (1, 5))), [3, 1])  # first heard first

    def test_one_voice(self):
        self.assertEqual(speakers.people([]), [])
        self.assertEqual(speakers.people(talk((0, 300))), [])
        self.assertEqual(speakers.people(talk((0, 60), (1, 1), (0, 60), (1, 2.5), (0, 60), (1, 1))), [])  # a cough, a ring

    def test_a_third(self):
        two = [(0, 9), (1, 9)] * 4
        self.assertEqual(speakers.people(talk(*two, (2, 40))), [0, 1, 2])
        self.assertEqual(speakers.people(talk(*two, (2, 4))), [0, 1])  # hardly spoke: stays "Others"


@unittest.skipIf(np is None, "needs numpy and scipy")
class Voices(unittest.TestCase):
    """voices.tell, given what the model would say of made-up speech: for every window a direction near its voice's."""

    def hear(self, turns, likeness=(), pause=0.4, seed=3):
        """(voice, seconds) one after the other. likeness: {(1, 0): 0.7}, how alike voice 1 is to voice 0."""
        rnd = np.random.default_rng(seed)
        middles = np.eye(192)[:8].copy()
        for (v, w), r in dict(likeness).items():
            middles[v] = r * middles[w] + (1 - r * r) ** 0.5 * middles[v]
        stretches, at = [], 0
        for _, seconds in turns:
            stretches.append((at, at + int(seconds * 100)))
            at += int((seconds + pause) * 100)
        _, windows = voices.windows(stretches)
        noise = rnd.normal(size=(len(windows), 192))
        noise /= np.linalg.norm(noise, axis=1, keepdims=True)
        # two windows of one voice are then alike by about 0.5, as real speech is
        found = 0.7 * middles[[turns[i][0] for i in windows[:, 0]]] + 0.7 * noise
        spans = voices.tell(stretches, windows, found / np.linalg.norm(found, axis=1, keepdims=True))
        right = {}  # voice said -> voices heard for it
        for a, b, v in spans:
            who = next(turns[i][0] for i, (s, e) in enumerate(stretches) if s / 100 <= (a + b) / 2 <= e / 100)
            right.setdefault(who, set()).add(v)
        return spans, right

    def test_two_people_in_strict_turns(self):
        for seconds in (3, 8):  # each turn one piece of speech: every other piece is the same person's
            _, right = self.hear([(0, seconds), (1, seconds)] * 8)
            self.assertEqual(sorted(map(len, right.values())), [1, 1])
            self.assertNotEqual(right[0], right[1])

    def test_four_people(self):
        rnd = random.Random(5)
        _, right = self.hear([(rnd.randrange(4), rnd.uniform(2, 9)) for _ in range(60)])
        self.assertEqual(len(set().union(*right.values())), 4)
        self.assertTrue(all(len(v) == 1 for v in right.values()))

    def test_one_voice_is_not_split(self):
        for seed in range(12):
            rnd = random.Random(seed)
            spans, _ = self.hear([(0, rnd.uniform(0.5, 12)) for _ in range(rnd.randint(4, 60))], seed=seed)
            self.assertLessEqual(len({v for _, _, v in spans}), 1, seed)

    def test_another_microphone_is_not_another_person(self):
        other = {(1, 0): 0.7}
        spans, _ = self.hear([(0, 6)] * 15 + [(1, 6)] * 15, other)
        self.assertEqual(speakers.people(spans), [])
        spans, _ = self.hear([(0, 6)] * 8 + [(1, 6)] * 8 + [(0, 6)] * 8, other)  # and back again
        self.assertEqual(speakers.people(spans), [])
        spans, right = self.hear([(2, 6), (0, 6)] * 9 + [(2, 6), (1, 6)] * 9, other)  # while talking to someone
        self.assertEqual(len(speakers.people(spans)), 2)
        self.assertEqual(right[0], right[1])

    def test_two_who_sound_alike_and_answer_each_other(self):
        spans, right = self.hear([(0, 6), (1, 5)] * 12, {(1, 0): 0.7})
        self.assertEqual(len(speakers.people(spans)), 2)
        self.assertNotEqual(right[0], right[1])

    def test_short_answers_go_to_the_nearest_voice(self):
        _, right = self.hear([(0, 6), (1, 0.6), (0, 5), (1, 7)] * 6)
        self.assertEqual((len(right[0]), len(right[1])), (1, 1))

    def test_who_never_speaks_long_enough_is_nobody(self):
        """Somebody whose every word comes in pieces shorter than a window has no group. It must not go to another voice."""
        spans, right = self.hear([(0, 6), (2, 1.0), (1, 6), (2, 1.2)] * 10)
        self.assertEqual(len(speakers.people(spans)), 2)
        self.assertNotIn(2, right)

    def test_the_same_recording_again_and_again(self):
        """A jingle: exactly the same sound is as alike as nothing said twice, and makes no person of its own."""
        rnd = np.random.default_rng(4)
        once = rnd.normal(size=(6, 192)) * 0.05 + np.eye(192)[0]
        stretches = [(i * 300, i * 300 + 200) for i in range(48)]
        _, at = voices.windows(stretches)
        found = np.concatenate([once[[i % 6] * int((at[:, 0] == i).sum())] for i in range(48)])
        self.assertEqual(speakers.people(voices.tell(stretches, at, found / np.linalg.norm(found, axis=1, keepdims=True))), [])

    def test_hardly_any_speech(self):
        for turns in ([], [(0, 0.5)], [(0, 1), (1, 1)] * 3, [(0, 3)]):
            self.assertEqual(self.hear(turns)[0], [], turns)

    def test_where_there_is_speech(self):
        """Tenths of a second of silence do not end it, longer ones do; a click is none; the last word is not lost."""
        loud = np.zeros(16000 * 70, dtype="<i2")
        for a, b in ((1.0, 3.0), (3.05, 5.0), (30.0, 30.1), (58.0, 63.0), (68.0, 70.0)):  # the third a click, the fourth over a minute's edge
            loud[int(a * 16000):int(b * 16000)] = 8000
        vad = mock.Mock(_predict_proba_array=lambda parts, rate: (parts.reshape(len(parts), -1, 512) != 0).mean(2))
        mx = mock.Mock(array=lambda x: x)
        with mock.patch.dict(sys.modules, {"mlx": mock.Mock(core=mx), "mlx.core": mx}):
            got = [(round(a / 100, 1), round(b / 100, 1)) for a, b in voices.speech(loud, vad)]
        self.assertEqual(len(got), 3, got)
        for (a, b), (c, d) in zip(got, ((1.0, 5.0), (58.0, 63.0), (68.0, 70.0))):
            self.assertAlmostEqual(a, c, delta=0.15)
            self.assertAlmostEqual(b, d, delta=0.15)


class Label(unittest.TestCase):
    spans = talk((0, 8), (1, 8), (0, 8), (1, 8), (0, 8), (1, 8))  # 0-8, 8.5-16.5, 17-25, ...
    ten = "one two three four five six seven eight nine ten"

    def test_who_said_what(self):
        segs = [said(1, self.ten), said(9, self.ten), said(18, self.ten), said(26, self.ten)]
        self.assertEqual([(p["who"], p["start"], p["end"], p["text"]) for p in speakers.label(segs, self.spans)],
                         [(f"Speaker {n}", s["start"], s["end"], s["text"]) for n, s in zip((1, 2, 1, 2), segs)])

    def test_a_question_and_its_answer_in_one_segment(self):
        q = said(4, "I looked at all of it yesterday and is it ready now? Yes it is all ready and sent to them.")
        got = speakers.label([q, said(18, self.ten), said(27, self.ten)], self.spans)
        self.assertEqual([(p["who"], p["text"]) for p in got[:2]],
                         [("Speaker 1", "I looked at all of it yesterday and is it ready now?"), ("Speaker 2", "Yes it is all ready and sent to them.")])
        self.assertLessEqual(got[0]["end"], got[1]["start"] + 0.01)

    def test_a_sound_inside_a_sentence_does_not_cut_it(self):
        spans = sorted(self.spans + [[3.0, 3.4, 1]])
        self.assertEqual([p["who"] for p in speakers.label([said(1, self.ten), said(9, self.ten), said(18, self.ten), said(27, self.ten)], spans)],
                         ["Speaker 1", "Speaker 2", "Speaker 1", "Speaker 2"])

    def test_words_are_never_changed(self):
        for spans in ([], self.spans, talk((0, 300)), [[a + 1.3, b, v] for a, b, v in self.spans]):
            segs = [said(0.4 + 5 * i, self.ten + ("." if i % 2 else "")) for i in range(8)]
            self.assertEqual(" ".join(p["text"] for p in speakers.label(segs, spans)), " ".join(s["text"] for s in segs))

    def test_nothing_said_changes_places(self):
        """The transcript is sorted by the pieces' times, and the words' own times lie a little beside the segments'."""
        rnd = random.Random(7)
        for _ in range(400):
            segs, at = [], 0.0
            for i in range(rnd.randint(2, 7)):
                s = said(round(at, 2), " ".join(f"w{i}x{j}{rnd.choice(['', '', '.'])}" for j in range(rnd.randint(1, 9))))
                shift = rnd.uniform(-0.6, 0.6)
                s["words"] = [[a + shift, b + shift + rnd.uniform(-0.2, 0.3), w] for a, b, w in s["words"]]
                segs.append(s)
                at = s["end"] + rnd.choice([0, 0, 0.1, 1.5])
            spans, t = [], 0.0
            while t < at:
                b = t + rnd.uniform(0.3, 5)
                spans.append([t, b, rnd.randint(0, 2)])
                t = b + rnd.uniform(-0.3, 0.5)
            with mock.patch.multiple(speakers, people=lambda s: [0, 1, 2], MIN_WORDS=0, MAX_UNSURE=1):
                got = speakers.label(segs, spans)
            self.assertEqual(" ".join(p["text"] for p in sorted(got, key=lambda p: p["start"])), " ".join(s["text"] for s in segs))

    def test_without_word_times_only_what_is_clear(self):
        plain = [{k: s[k] for k in ("start", "end", "text")} for s in (said(1, self.ten), said(6, self.ten), said(9, self.ten), said(18, self.ten), said(26, self.ten))]
        self.assertEqual([p["who"] for p in speakers.label(plain, self.spans)], ["Speaker 1", "Others", "Speaker 2", "Speaker 1", "Speaker 2"])

    def test_one_voice_or_unsure_is_as_before(self):
        segs = [said(1, self.ten), said(9, self.ten), said(18, self.ten)]
        as_before = [{"who": "Others", "start": s["start"], "end": s["end"], "text": s["text"]} for s in segs]
        self.assertEqual(speakers.label(segs, talk((0, 60))), as_before)
        far = [said(1000 + 9 * i, self.ten) for i in range(4)]  # most of what was said is in nobody's span
        self.assertEqual({p["who"] for p in speakers.label(segs + far, self.spans)}, {"Others"})
        self.assertEqual({p["who"] for p in speakers.label([said(1, self.ten), said(18, self.ten), said(9, "Yes.")], self.spans)}, {"Others"})


class Names(unittest.TestCase):
    def named(self, *lines, reply=None):
        self.asked = []

        def ask(rules, cases):
            self.asked.append(cases)
            return reply if reply is not None else json.dumps(list(range(1, cases.count("Case ") + 1)))
        return speakers.names(conversation(*lines), "Ingrid", ask)

    def test_says_who_they_are(self):
        self.assertEqual(self.named(("Me", "Shall we start?"), ("Speaker 1", "Hi, I'm Priya, from the design team."), ("Speaker 2", "Hello, my name is Tom.")),
                         {"Speaker 1": "Priya", "Speaker 2": "Tom"})

    def test_called_and_answers_twice(self):
        lines = [("Me", "Tom, can you show it?"), ("Speaker 2", "One second."), ("Speaker 1", "Nice."), ("Me", "And the price, Tom?"), ("Speaker 2", "Forty.")]
        self.assertEqual(self.named(*lines), {"Speaker 2": "Tom"})
        self.assertEqual(self.named(*lines[:3]), {})  # once may be chance
        self.assertEqual(self.asked, [])

    def test_evidence_against(self):
        base = [("Me", "Tom, can you show it?"), ("Speaker 2", "One second."), ("Me", "And the price, Tom?"), ("Speaker 2", "Forty.")]
        for more in ([("Speaker 2", "I will ask Tom about that.")],                      # speaks of Tom: is not Tom
                     [("Me", "Tom?"), ("Speaker 1", "Yes, here.")],                      # somebody else answers to it
                     [("Speaker 1", "Hello, I'm Tom.")],
                     [("Speaker 2", "Sorry, I'm Priya.")]):                              # two names for one voice
            self.assertNotIn("Tom", self.named(*base, *more).values(), more)

    def test_not_names(self):
        self.assertEqual(self.named(("Me", "Ingrit, are you there?"), ("Speaker 1", "Wait."), ("Speaker 2", "Ingrit?"), ("Speaker 1", "Hm.")), {})  # the owner's, misheard
        self.assertEqual(self.named(("Me", "Okay, go."), ("Speaker 1", "Done."), ("Me", "Okay, and now?"), ("Speaker 1", "Wait.")), {})
        self.assertEqual(self.named(("Speaker 1", "This is Tom, he is new here."), ("Speaker 2", "Hello.")), {})
        self.assertEqual(self.named(("Others", "I'm Tom."), ("Me", "I'm Priya."), ("Speaker 1", "Hello.")), {})
        self.assertEqual(self.named(("Me", "Hi Tom, hi Priya."), ("Speaker 1", "Hello."), ("Me", "Hi Tom, hi Priya."), ("Speaker 1", "Hello.")), {})  # which?

    def test_the_model_can_only_say_no(self):
        lines = [("Speaker 1", "I'm Egyptian, by the way."), ("Speaker 2", "Hello, I'm Tom.")]
        for reply, want in (("[]", {}), ("[2]", {"Speaker 2": "Tom"}), ("Case [1] is a nationality, so: [2]", {"Speaker 2": "Tom"}), ("", {}),
                            ("yes", {}), ("[7]", {}), ('[{"Speaker 1": "Priya"}]', {})):
            self.assertEqual(self.named(*lines, reply=reply), want, reply)

    def test_arabic(self):
        self.assertEqual(self.named(("Me", "يا سارة شو رأيك؟"), ("Speaker 1", "حلو كتير"), ("Speaker 2", "أنا موافق"), ("Me", "يا سارة ابعتيلي الملف"), ("Speaker 1", "تمام")),
                         {"Speaker 1": "سارة"})


def service():
    """asr/service.py without its models: the thread that loads them is not started."""
    spec = importlib.util.spec_from_file_location("speech_service", REPO / "asr" / "service.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["speech_service"] = mod
    with mock.patch.dict(sys.modules, {"numpy": mock.MagicMock(), "soundfile": mock.MagicMock()}), mock.patch.object(threading.Thread, "start"):
        spec.loader.exec_module(mod)
    mod.log = lambda m: None
    return mod


class Notes(unittest.TestCase):
    """A finished meeting from its sound to its note, with the two programs and the language model stood in for."""
    @classmethod
    def setUpClass(cls):
        cls.svc = service()

    text = ["Hi, I'm Priya, and I will send you the price list tomorrow.", "Good, then I can book the room for the demo on Monday.",
            "Is there anything else we need before that day comes?", "No, I think that is all of it for this week."]

    def write_up(self, spans, fails=None, words_fail=False):
        d = HOME / "Meetings" / ".audio" / "20261218-100000"
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(json.dumps({"app": "Zoom", "started": time.mktime((2026, 12, 18, 10, 0, 0, 0, 0, -1))}))
        for f in ("mic.pcm", "system.pcm"):
            (d / f).write_bytes(b"\0" * 32000 * 60)
        self.commands, self.prompts = [], []

        def run(cmd, **kw):
            self.commands.append(cmd)
            if cmd[2].endswith("speakers.py"):
                if isinstance(fails, Exception):
                    raise fails
                if fails:
                    return subprocess.CompletedProcess(cmd, *fails)
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"spans": spans}), "")
            if words_fail and "--system-word-times" in cmd:
                if isinstance(words_fail, Exception):
                    raise words_fail
                if words_fail == "cut short":
                    return subprocess.CompletedProcess(cmd, 0, '{"me": [{"start": 40, "en', "")
                return subprocess.CompletedProcess(cmd, -6, "", "Metal: out of memory")
            others = [said(9 * i + 0.5, t) for i, t in enumerate(self.text)]
            if "--system-word-times" not in cmd:
                others = [{k: s[k] for k in ("start", "end", "text")} for s in others]
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"me": [{"start": 40, "end": 42, "text": "Thank you, bye."}], "others": others}), "")

        def llm(messages, **kw):
            self.prompts.append(messages[0]["content"])
            return "[1]" if messages[0]["content"] == speakers.NAME_PROMPT else "TITLE: Demo\n## Action items\n- [ ] Priya: send the price list"
        with mock.patch.object(self.svc.subprocess, "run", run), mock.patch.object(self.svc, "llm", llm):
            return self.svc.process_meeting(d).read_text()

    def test_two_people(self):
        note = self.write_up(talk(*[(0, 8.5), (1, 8.5)] * 3))
        for line in ("**[00:00] Priya:** Hi, I'm Priya", "**[00:09] Speaker 2:** Good, then", "**[00:18] Priya:** Is there", "**[00:27] Speaker 2:** No, I", "**[00:40] Me:** Thank"):
            self.assertIn(line, note)
        self.assertNotIn("Others", note)
        self.assertIn("Speaker 1, Speaker 2 and so on", self.prompts[-1])
        self.assertNotIn("cannot tell remote speakers apart", self.prompts[-1])

    def test_everything_else_is_as_before(self):
        with mock.patch.object(self.svc, "SPEAKER_MODEL", ""):
            before, prompt = self.write_up([]), self.prompts
            self.assertEqual(len(self.commands), 1)  # turned off: not even tried
        self.assertEqual(before.count("Others:**"), 2)  # four sentences, in two paragraphs
        self.assertIn("cannot tell remote speakers apart", prompt[0])
        two = talk(*[(0, 8.5), (1, 8.5)] * 3)
        for how in (True, "cut short", subprocess.TimeoutExpired("batch_mlx.py", 3600), OSError("gone")):
            self.assertEqual(self.write_up(two, words_fail=how), before, how)  # the notes are written without the times of words
        for name, spans, fails in (("one voice", talk((0, 40)), None), ("nobody", [], None), ("no model", two, (1, "", "not found in the cache")),
                                   ("not JSON", two, (0, "Killed: 9", "")), ("hangs", two, subprocess.TimeoutExpired("speakers.py", 600)),
                                   ("no such program", two, OSError("gone")), ("odd spans", [[1, 2]], None)):
            with self.subTest(name):
                self.assertEqual(self.write_up(spans, fails), before)
                self.assertEqual(self.prompts, prompt)
                self.assertNotIn("--system-word-times", self.commands[-1])

    def test_owners_the_todo_list_can_read(self):
        reply = ("# Demo\n## Action items\n- [ ] Me (Ingrid): book a room (Monday)\n- [ ] **Tom (Speaker 2):** test it\n- [ ] Speaker 1 (design): draw it\n"
                 "- [ ] Priya: call (tomorrow): early\n- [ ] Look (again): it changed")
        with mock.patch.object(self.svc, "llm", lambda *a, **k: reply):
            title, notes = self.svc.summarize("", "Zoom", told_apart=True)
            as_before = self.svc.summarize("", "Zoom")[1]
        self.assertEqual(title, "Demo")
        self.assertEqual(notes.splitlines()[1:5], ["- [ ] Me: book a room (Monday)", "- [ ] **Speaker 2:** test it", "- [ ] Speaker 1: draw it", "- [ ] Priya: call (tomorrow): early"])
        self.assertIn("Me (Ingrid): book", as_before)

    def test_a_fault_in_the_matching(self):
        with mock.patch.object(speakers, "_split", side_effect=ValueError("bad")):
            note = self.write_up(talk(*[(0, 8.5), (1, 8.5)] * 3))
        self.assertIn("Others:**", note)
        self.assertNotIn("Speaker", note)

    def test_a_fault_in_the_naming(self):
        with mock.patch.object(speakers, "names", side_effect=OSError("model away")):
            note = self.write_up(talk(*[(0, 8.5), (1, 8.5)] * 3))
        self.assertIn("Speaker 1:**", note)
        self.assertNotIn("Priya:**", note)


if __name__ == "__main__":
    unittest.main(verbosity=1)

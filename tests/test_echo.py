#!/usr/bin/env python3
"""What the microphone picks up from the loudspeakers is left out of his lines, and nothing he says himself is. Until
2026-12-23 sentences were compared letter by letter, and more than half of his own in a call could be missing from the
notes. Made-up sound, no model; the parts that need numpy are left out where there is none.

    .venv/bin/python tests/test_echo.py
"""
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "asr"))
import echo  # noqa: E402

try:
    import numpy as np
    import batch_mlx
except ImportError:
    np = None

# (who, text): one after the other, as in a call with headphones
TALK = [("me", "Good morning Tom. Did you look at the new price list for the restaurant?"),
        ("tom", "Yes, I did. The delivery price is still wrong. It should be twelve dollars, not twenty."),
        ("me", "Okay. I will correct the delivery price today and send you the new list before five."),
        ("tom", "Great. I also think we should wait with the launch until the second of January."),
        ("me", "Agreed. We launch on the second of January. Can you tell the kitchen team?"),
        ("tom", "Sure, I will call the kitchen team tomorrow morning."),
        ("me", "Perfect. Then we talk again on Friday. Thank you Tom."),
        ("tom", "Thank you. Have a nice day.")]
ARABIC = ("لازم نحدّث قائمة الأسعار اليوم ونرسلها قبل الساعة خمسة", "لازم نحدث قائمه الاسعار اليوم ونرسلها قبل الساعه خمسه")


class Words(unittest.TestCase):
    def same(self, a, b):
        return echo.same_words(echo.normalize_text(a), echo.normalize_text(b))

    def test_two_sentences_are_not_the_same(self):
        for a in (t for w, t in TALK if w == "me"):
            for b in (t for w, t in TALK if w == "tom"):
                self.assertLess(self.same(a, b), 0.6, (a, b))

    def test_the_same_one_is(self):
        self.assertEqual(self.same(TALK[1][1], TALK[1][1]), 1)
        self.assertGreater(self.same("the delivery price is still wrong it should be 12 dollars", TALK[1][1]), 0.6)
        self.assertGreater(self.same(*ARABIC), 0.9, "written a little differently")
        self.assertEqual(self.same("", "x"), 0)


def live():
    """is_echo as it stands in the service, without the speech models."""
    src = (REPO / "asr" / "service.py").read_text()
    env = {"echo": echo, "Seg": object}
    exec("from __future__ import annotations\n" + re.search(r"^def is_echo\(.*?(?=^\S)", src, flags=re.S | re.M)[0], env)  # noqa: S102
    return env["is_echo"]


def seg(text, start, end, who="Others"):
    return SimpleNamespace(who=who, start=start, end=end, text=text)


class Captions(unittest.TestCase):
    def test_his_answers_stay(self):
        is_echo, at, segs = live(), 0.0, []
        for who, text in TALK:
            long = len(text) / 15
            segs.append(seg(text, at, at + long, who))
            at += long + 0.4
        theirs = [s for s in segs if s.who == "tom"]
        self.assertEqual([s.text for s in segs if s.who == "me" and is_echo(s, theirs)], [])

    def test_taking_up_their_words_is_not_an_echo(self):
        self.assertFalse(live()(seg("On the second of January.", 5.2, 6.5), [seg("On the second of January?", 3.0, 5.0)]))

    def test_an_echo_goes(self):
        is_echo = live()
        for mine, theirs in ((TALK[1][1], TALK[1][1]), ("The delivery price is still wrong, it should be 12 dollars not 20", TALK[1][1]), ARABIC):
            self.assertTrue(is_echo(seg(mine, 5.3, 10.4), [seg(theirs, 5.0, 10.2)]), mine)
        self.assertTrue(is_echo(seg("Great, I also think we should wait. Until the second of January.", 5.2, 12), [seg("Great, I also think we should wait", 5, 8), seg("until the second of January.", 8, 11.8)]))


@unittest.skipIf(np is None, "no numpy")
class Notes(unittest.TestCase):
    """filter_echo_segments, with sound: noise in place of voices, at the loudness of a voice."""
    def setUp(self):
        self.rng = np.random.default_rng(1)

    def voice(self, seconds, loud):
        n = int(seconds * 16000)
        swell = 0.6 + 0.4 * np.sin(np.arange(n) / 16000 * 2 * np.pi * 3)  # it comes and goes, as syllables do
        return (self.rng.normal(0, 1, n) * swell * loud).astype(np.float32)

    def call(self, turns, speakers=0.0, mine=0.05):
        """turns: (who, text, start, seconds). speakers: how loud the others come back into the microphone, and 0.15 s later."""
        length = int((max(s + d for _, _, s, d in turns) + 2) * 16000)
        mic, system = (self.rng.normal(0, 0.0005, length).astype(np.float32) for _ in range(2))
        me, others = [], []
        for who, text, start, seconds in turns:
            a = int(start * 16000)
            v = self.voice(seconds, mine if who == "me" else 0.1)
            (mic if who == "me" else system)[a:a + len(v)] += v
            (me if who == "me" else others).append({"start": start, "end": start + seconds, "text": text})
            if who != "me" and speakers:
                b = a + 2400
                mic[b:b + len(v)] += v * speakers
                me.append({"start": start + 0.15, "end": start + seconds + 0.15, "text": text})
        return sorted(me, key=lambda m: m["start"]), others, mic, system

    def kept(self, *call, ratio):
        return [m["text"] for m in batch_mlx.filter_echo_segments(*call, echo_ratio=ratio)[0]]

    def turns(self):
        at, out = 0.5, []
        for who, text in TALK:
            out.append((who, text, at, len(text) / 15))
            at += len(text) / 15 + 0.4
        return out

    def test_with_headphones_nothing_goes(self):
        self.assertEqual(self.kept(*self.call(self.turns()), ratio=0.0), [t for w, t in TALK if w == "me"])

    def test_with_loudspeakers_only_the_echo_goes(self):
        for how_loud in (0.2, 0.45):
            self.assertEqual(self.kept(*self.call(self.turns(), speakers=how_loud), ratio=how_loud), [t for w, t in TALK if w == "me"], how_loud)

    def test_a_quiet_voice_at_the_same_time_stays(self):
        turns = [("tom", TALK[3][1], 1.0, 5.0), ("tom", TALK[1][1], 8.0, 30.0), ("me", "Wait, the printer is still broken and nobody has called them.", 2.0, 3.5)]
        self.assertEqual(self.kept(*self.call(turns, mine=0.03), ratio=0.0), [turns[2][1]])
        mic, system = self.call(turns, mine=0.03)[2:]
        spans, info = batch_mlx.detect_speech_spans(mic, system)
        self.assertLess(info["echo_ratio"], batch_mlx.NO_ECHO)
        self.assertTrue(spans, "not even written down")

    def test_what_leaks_out_of_headphones_goes(self):
        """So faint that it was taken for silence, and the line for his; and still understood by the recogniser."""
        turns = [("tom", TALK[1][1], 1.0, 5.0), ("me", TALK[2][1], 7.0, 5.0), ("tom", TALK[3][1], 12.5, 5.0)]
        for leak in (0.012, 0.03):
            self.assertEqual(self.kept(*self.call(turns, speakers=leak), ratio=leak), [TALK[2][1]], leak)

    def test_short_words_over_the_others_stay(self):
        for mine in ("Yes.", "I agree.", "The delivery price is wrong.", "Until the second of January, yes."):
            turns = [("tom", TALK[1][1] + " " + TALK[3][1], 1.0, 10.0), ("me", mine, 4.0, 1.2)]
            self.assertEqual(self.kept(*self.call(turns, mine=0.03), ratio=0.01), [mine])

    def test_without_the_sound(self):
        me, others, _, _ = self.call(self.turns())
        self.assertEqual(self.kept(me, others, None, None, ratio=0.0), [t for w, t in TALK if w == "me"])


if __name__ == "__main__":
    unittest.main()

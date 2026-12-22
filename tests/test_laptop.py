#!/usr/bin/env python3
"""Tests of the laptop's recorder (agent/recorder_linux.py): what it takes from Teams for Linux about who is talking, and
what it sends to the Mac. No D-Bus, no sound, no network.

    python3 tests/test_laptop.py
"""
import importlib.util
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("recorder_linux", REPO / "agent" / "recorder_linux.py")
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)
R.log = lambda m: None


def teams():
    with mock.patch.dict(sys.modules, {"gi": None, "gi.repository": None}):  # as on a machine without python3-gobject
        return R.TeamsWindow()


def people(*who):
    return json.dumps([{"name": n, "speaking": t} for n, t in who])


class Teams(unittest.TestCase):
    def test_a_call_from_start_to_end(self):
        t = teams()
        self.assertIsNone(t.people)
        t.told("InCallChanged", True)
        self.assertIsNone(t.people, "in a call, but not yet told who is there")
        t.told("CallParticipantsChanged", people(("Priya Nair", True), ("Tom Berg", False)))
        self.assertEqual(t.people, [("Priya Nair", True), ("Tom Berg", False)])
        t.told("InCallChanged", False)
        self.assertIsNone(t.people)

    def test_starting_in_the_middle_of_a_call(self):
        t = teams()
        t.told("GetState", json.dumps({"inCall": True, "callParticipants": [{"name": "Tom Berg", "speaking": True}]}))
        self.assertEqual((t.in_call, t.people), (True, [("Tom Berg", True)]))
        t.told("GetState", json.dumps({"inCall": True, "callParticipants": None}))
        self.assertIsNone(t.people, "the option is off")

    def test_nonsense(self):
        t = teams()
        for what, value in (("CallParticipantsChanged", "{"), ("CallParticipantsChanged", "null"), ("CallParticipantsChanged", '[{"speaking": true}]'), ("CallParticipantsChanged", "[3]"),
                            ("CallParticipantsChanged", 7), ("GetState", "[]"), ("GetState", None)):
            t.people = [("Tom Berg", True)]
            t.told(what, value)
            self.assertIsNone(t.people, (what, value))
        t.told("CallParticipantsChanged", people(*[("x" * 500, True)] * 100))
        self.assertEqual((len(t.people), len(t.people[0][0])), (60, 200))

    def test_the_hint_comes_once_and_only_for_teams(self):
        t, said = teams(), []
        with mock.patch.object(R, "log", said.append):
            t.hint("Zoom")
            self.assertEqual(said, [])
            t.hint("Teams"), t.hint("Teams")
        self.assertEqual(said, [R.TEAMS_HINT])


class Sending(unittest.TestCase):
    def meeting(self, answers=()):
        """A meeting without sound programs, and what it sends. `answers` are the hub's, then always 200."""
        sent, answers = [], list(answers)

        class Hub:
            def request(self, method, path, body=None, ctype="", timeout=0):
                a = answers.pop(0) if answers else 200
                if a is None:
                    raise OSError("unreachable")
                sent.append((path, json.loads(body), a))
                return a, {}
        m = R.Meeting.__new__(R.Meeting)
        m.session, m.heard, m.stop_evt = "20261222-101500-laptop", 0, threading.Event()
        patch = mock.patch.object(R, "Hub", Hub)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(m.stop_evt.set)
        return m, sent

    @staticmethod
    def until(ready, seconds=4):
        end = time.time() + seconds
        while time.time() < end and not ready():
            time.sleep(0.02)

    def test_changes_are_sent_with_the_time_of_the_sound(self):
        m, sent = self.meeting()
        t = teams()
        threading.Thread(target=m._names, args=(t,), daemon=True).start()
        time.sleep(0.3)
        self.assertEqual(sent, [], "nothing is known: nothing is sent")
        t.people, m.heard = [("Priya Nair", True), ("Tom Berg", False)], 32000 * 10
        self.until(lambda: sent)
        t.people, m.heard = [("Priya Nair", False), ("Tom Berg", True)], 32000 * 12
        self.until(lambda: len(sent) > 1)
        self.assertEqual([x for _, body, _ in sent for x in body],
                         [{"at": 9.75, "here": ["Priya Nair", "Tom Berg"], "speaking": ["Priya Nair"], "others": True},
                          {"at": 11.75, "here": ["Priya Nair", "Tom Berg"], "speaking": ["Tom Berg"], "others": True}])
        self.assertEqual(sent[0][0], "/speech/remote/who?session=20261222-101500-laptop")

    def test_an_older_hub_is_left_alone(self):
        m, sent = self.meeting([404])
        t = teams()
        t.people = [("Tom Berg", True)]
        th = threading.Thread(target=m._names, args=(t,), daemon=True)
        th.start()
        th.join(3)
        self.assertFalse(th.is_alive())
        self.assertEqual(len(sent), 1)

    def test_what_could_not_be_sent_is_sent_later(self):
        m, sent = self.meeting([None])
        t = teams()
        t.people = [("Tom Berg", True)]
        wait = m.stop_evt.wait
        m.stop_evt = mock.Mock(wait=lambda s: wait(min(s, 0.05)), set=m.stop_evt.set)
        threading.Thread(target=m._names, args=(t,), daemon=True).start()
        self.until(lambda: sent)
        self.assertEqual(sent[0][1][0]["speaking"], ["Tom Berg"])


class Clock(unittest.TestCase):
    """The names carry the time of the sound on the Mac. After an outage in which sound was lost, that is not the time of
    the sound that was recorded here."""

    def run_with(self, answers, chunks):
        got = {"bytes": 0}
        answers = list(answers)

        class Hub:
            def request(self, method, path, body=None, ctype="", timeout=0):
                a = answers.pop(0) if answers else 200
                if a is None:
                    raise OSError("unreachable")
                if a == "words":
                    raise ValueError("not JSON")
                if a == 200:
                    got["bytes"] += len(body)
                return a, {}
        m = R.Meeting.__new__(R.Meeting)
        m.session, m.heard, m.stop_evt = "20261222-101500-laptop", 0, threading.Event()
        left = [b"\0" * R.CHUNK] * chunks
        proc = mock.Mock()
        proc.stdout.read = lambda n: left.pop() if left else b""
        with mock.patch.object(R, "Hub", Hub):
            m._upload("system", proc)
        return m.heard, got["bytes"]

    def test_the_two_clocks_agree(self):
        for answers in ([], [None] * 30, [502] * 30, ["words"] * 5, [None] * 180, [502] * 400):
            heard, there = self.run_with(answers, 500)
            self.assertEqual(heard, there, f"after {len(answers)} x {answers[:1]}")
        self.assertEqual(self.run_with([502] * 30, 500)[1], 500 * R.CHUNK, "a short outage loses nothing")


if __name__ == "__main__":
    unittest.main()

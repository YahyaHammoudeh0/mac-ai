#!/usr/bin/env python3
"""Tests of the laptop's recorder (agent/recorder_linux.py): what it takes from Teams for Linux about who is talking, and
what it sends to the Mac. No D-Bus, no sound, no network.

    python3 tests/test_laptop.py
"""
import importlib.util
import json
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("recorder_linux", REPO / "agent" / "recorder_linux.py")
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)
sys.path.insert(0, str(REPO / "asr"))
import remote  # noqa: E402  the Mac's side of it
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
        t.told("CallParticipantsChanged", people(*[("x" * 500, True)] * 130))
        self.assertEqual((len(t.people), len(t.people[0][0])), (100, 200))

    def test_the_hint_comes_once_and_only_for_teams(self):
        t, said = teams(), []
        with mock.patch.object(R, "log", said.append):
            t.hint("Teams")
            self.assertEqual(said, [], "it could not listen, whatever Teams were allowed to tell")
            t.gio = object()
            t.hint("Zoom")
            self.assertEqual(said, [])
            t.hint("Teams"), t.hint("Teams")
        self.assertEqual(said, [R.TEAMS_HINT])

    def test_no_hint_where_teams_tells_already(self):
        for what, value in (("InCallChanged", True), ("CallParticipantsChanged", "[]"), ("GetState", json.dumps({"inCall": True, "callParticipants": None}))):
            t, said = teams(), []
            t.gio = object()
            t.told(what, value)
            t.told("InCallChanged", False)  # he has hung up
            with mock.patch.object(R, "log", said.append):
                t.hint("Teams")
            self.assertEqual(said, [], what)


class Pipe:
    """A sound program: gives what it is fed, block by block, until it is ended."""
    def __init__(self):
        self.blocks, self.stdout = queue.Queue(), self

    def feed(self, *blocks):
        for b in blocks:
            self.blocks.put(b)

    def read(self, _):
        return self.blocks.get(timeout=20)

    def terminate(self):
        self.blocks.put(b"")


class Mac:
    """The hub. `now` is what it does: a status, None (away), "hangs" (takes it, and the answer gets lost) or "words"."""
    def __init__(self, folder):
        self.now, self.folder, self.tries, self.bytes, self.names, self.stopped = 200, folder, [], 0, [], False
        self.lock = threading.Lock()

    def request(self, method, path, body=None, ctype="", timeout=0):
        with self.lock:
            now = self.now
            self.tries.append((time.monotonic(), path, len(body or b"")))
            self.bytes += len(body or b"")
            if now is None:
                raise OSError("away")
            if now in (200, "hangs"):
                q = parse_qs(urlparse(path).query)
                if "/audio" in path:
                    remote.take(self.folder, q["track"][0], body, int(q["from"][0]))
                elif "/who" in path:
                    self.names += json.loads(body)
            if now == "hangs":
                raise OSError("timed out")
            return now, {}

    def post(self, path, obj):
        self.stopped = True

    def sound(self, track="system"):
        f = self.folder / f"{track}.pcm"
        return f.read_bytes() if f.exists() else b""


class Call(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="righthand-test-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        (self.folder / "meta.json").write_text(json.dumps({"started": time.time() - 3600}))
        self.mac, self.pipes, self.teams = Mac(self.folder), {"mic": Pipe(), "system": Pipe()}, teams()
        for what in (mock.patch.object(R, "Hub", lambda: self.mac), mock.patch.object(R, "SLOWEST_S", 0.2)):
            what.start()
            self.addCleanup(what.stop)

    def begin(self, with_teams=False):
        self.call = R.Meeting("Teams", "20261222-101500-laptop", self.teams if with_teams else None, self.pipes)
        self.addCleanup(self.call.leave.set)
        self.addCleanup(self.call.stop_evt.set)
        self.addCleanup(lambda: [p.terminate() for p in self.pipes.values()])
        return self.call

    def until(self, ready, seconds=8):
        end = time.time() + seconds
        while time.time() < end and not ready():
            time.sleep(0.01)
        self.assertTrue(ready())

    @staticmethod
    def block(n):
        return bytes([n % 250 + 1]) * R.CHUNK


class Sound(Call):
    def test_it_arrives_whole_whatever_the_hub_does_meanwhile(self):
        for trouble in (200, None, 502, "hangs", 404):
            with self.subTest(trouble):
                self.setUp()
                self.begin()
                blocks = [self.block(n) for n in range(30)]
                self.pipes["system"].feed(*blocks[:10])
                self.until(lambda: len(self.mac.sound()) == 10 * R.CHUNK)
                self.mac.now = trouble
                self.pipes["system"].feed(*blocks[10:20])
                time.sleep(0.5)
                self.mac.now = 200
                self.pipes["system"].feed(*blocks[20:])
                self.until(lambda: len(self.mac.sound()) >= 30 * R.CHUNK)
                self.assertEqual(self.mac.sound(), b"".join(blocks))

    def test_a_hub_that_is_not_well_is_not_flooded(self):
        with mock.patch.object(R, "SLOWEST_S", 10):
            self.begin()
            self.mac.now = 502
            self.pipes["system"].feed(*[self.block(n) for n in range(160)])  # 80 seconds of sound at once
            time.sleep(2.5)
            self.assertLessEqual(len(self.mac.tries), 3)   # at once, after 1 s, and after 2 more
            self.assertLessEqual(self.mac.bytes, R.PIECE + 2 * R.CHUNK)

    def test_an_outage_longer_than_it_can_keep_leaves_silence_of_that_length(self):
        with mock.patch.object(R, "KEEP", 4 * R.CHUNK):
            self.begin()
            self.pipes["system"].feed(self.block(0), self.block(1))
            self.until(lambda: len(self.mac.sound()) == 2 * R.CHUNK)
            self.mac.now = None
            self.pipes["system"].feed(*[self.block(n) for n in range(2, 12)])
            self.until(lambda: self.call.heard == 12 * R.CHUNK)
            time.sleep(0.05)
            self.mac.now = 200
            self.until(lambda: len(self.mac.sound()) == 12 * R.CHUNK)
        got = self.mac.sound()
        self.assertEqual(got[:2 * R.CHUNK], self.block(0) + self.block(1))
        self.assertEqual(got[8 * R.CHUNK:], b"".join(self.block(n) for n in range(8, 12)))   # what was kept is where it was said
        self.assertEqual(set(got[2 * R.CHUNK:8 * R.CHUNK]), {0})

    def test_the_last_words_arrive_before_the_call_is_ended(self):
        call = self.begin()
        self.mac.now = 502
        self.pipes["system"].feed(*[self.block(n) for n in range(6)])
        self.until(lambda: call.heard == 6 * R.CHUNK)
        threading.Timer(0.3, lambda: setattr(self.mac, "now", 200)).start()
        call.stop()
        self.assertEqual((len(self.mac.sound()), self.mac.stopped), (6 * R.CHUNK, True))

    def test_stopping_does_not_wait_for_a_hub_that_is_away(self):
        call = self.begin(True)
        self.mac.now = None
        self.pipes["system"].feed(self.block(1))
        self.until(lambda: self.mac.tries)
        t0 = time.monotonic()
        call.stop()
        self.assertLess(time.monotonic() - t0, 7)

    def test_a_meeting_that_the_hub_has_ended(self):
        call = self.begin()
        self.mac.now = 409
        self.pipes["system"].feed(self.block(1))
        self.assertTrue(call.stop_evt.wait(5))


class Names(Call):
    def talk(self, *who):
        self.teams.people = [(n, t) for n, t in who]

    def test_nothing_known_nothing_sent(self):
        self.begin(True)
        time.sleep(0.4)
        self.assertEqual(self.mac.tries, [])

    def test_changes_carry_the_time_of_the_recording(self):
        call = self.begin(True)
        call.heard, call.heard_at = 32000 * 10, time.monotonic() + 1000   # as the block comes in
        self.talk(("Priya Nair", True), ("Tom Berg", False))
        self.until(lambda: self.mac.names)
        call.heard, call.heard_at = 32000 * 12, time.monotonic() - 0.4    # and four tenths later
        self.talk(("Priya Nair", False), ("Tom Berg", True))
        self.until(lambda: len(self.mac.names) > 1)
        self.teams.people = None                                           # they hung up
        self.until(lambda: len(self.mac.names) > 2)
        time.sleep(0.4)
        one, two, end = self.mac.names                                     # and the end is told once
        self.assertEqual((one["here"], one["speaking"], one["others"]), (["Priya Nair", "Tom Berg"], ["Priya Nair"], True))
        self.assertEqual((two["speaking"], end["speaking"], end["here"]), (["Tom Berg"], [], []))
        self.assertAlmostEqual(two["at"], 12.4 - R.TEAMS_LATE_S, delta=0.21)
        self.assertGreaterEqual(end["at"], two["at"])

    def test_names_of_an_outage_are_not_moved_by_it(self):
        call = self.begin(True)
        self.mac.now = None
        for n in range(8):
            self.pipes["system"].feed(self.block(n))
            self.until(lambda n=n: call.heard == (n + 1) * R.CHUNK)
            who = f"Person {'ABCDEFGH'[n]}"
            self.talk((who, True))
            self.until(lambda: any(who in x["speaking"] for x in call.names))
        self.mac.now = 200
        self.until(lambda: len(self.mac.names) >= 8)
        for n, x in enumerate(self.mac.names[:8]):
            late = x["at"] - max(0, (n + 1) * 0.5 - R.TEAMS_LATE_S)  # up to 0.6 s on a machine that is busy; the outage took longer
            self.assertTrue(-0.02 <= late <= 0.62, (n, x["at"], late))

    def test_an_older_hub_is_left_alone(self):
        self.begin(True)
        self.mac.now = 404
        self.talk(("Tom Berg", True))
        self.until(lambda: self.mac.tries)
        time.sleep(0.6)
        self.assertEqual(len([p for _, p, _ in self.mac.tries if "/who" in p]), 1)


class Take(unittest.TestCase):
    """What the Mac does with a block (asr/remote.py)."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="righthand-test-"))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        (self.d / "meta.json").write_text(json.dumps({"started": time.time() - 10}))

    def test_blocks(self):
        f = self.d / "mic.pcm"
        self.assertEqual(remote.take(self.d, "mic", b"aabb", 0), 4)
        self.assertEqual(remote.take(self.d, "mic", b"aabb", 0), 4)         # came twice
        self.assertEqual(remote.take(self.d, "mic", b"bbcc", 2), 6)         # partly there
        self.assertEqual(remote.take(self.d, "mic", b"dd", 10), 12)         # some was lost
        self.assertEqual(f.read_bytes(), b"aabbcc\0\0\0\0dd")
        self.assertEqual(remote.take(self.d, "mic", b"ee"), 14)             # an older recorder does not say where
        self.assertEqual(remote.take(self.d, "mic", b"ffg", 14), 16)        # never half a sample
        self.assertEqual(f.read_bytes()[-4:], b"eeff")

    def test_a_place_far_ahead_is_nonsense(self):
        remote.take(self.d, "mic", b"aabb", 0)
        self.assertEqual(remote.take(self.d, "mic", b"cc", 32000 * 86400), 6)
        self.assertEqual(remote.take(self.d, "mic", b"dd", 32000 * 60), 32000 * 60 + 2)


class Connection(unittest.TestCase):
    """The recorder's own small client against a real server."""
    def test_errors_that_are_not_json_and_closed_connections(self):
        says = []

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                says.append(self.path)
                code, body = (404, b"<html>no") if "404" in self.path else (502, b"") if "502" in self.path else (200, b"<html>") if "odd" in self.path else (200, b'{"ok": 1}')
                self.send_response(code), self.send_header("Content-Length", str(len(body))), self.end_headers(), self.wfile.write(body)
                self.close_connection = "close" in self.path
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close), self.addCleanup(srv.shutdown)
        with mock.patch.object(R, "HUB", f"http://127.0.0.1:{srv.server_port}"):
            hub = R.Hub()
            self.assertEqual([hub.request("GET", p) for p in ("/404", "/502", "/close", "/fine")], [(404, {}), (502, {}), (200, {"ok": 1}), (200, {"ok": 1})])
            self.assertRaises(OSError, hub.request, "GET", "/odd")
        with mock.patch.object(R, "HUB", "http://127.0.0.1:9"):
            self.assertRaises(OSError, R.Hub().request, "GET", "/")


if __name__ == "__main__":
    unittest.main()

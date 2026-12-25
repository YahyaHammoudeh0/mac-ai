#!/usr/bin/env python3
"""The speech service is started again, or a piece of sound is lost, in the middle of a dictation or a call: nothing that
was said may be missing, come twice or be written up halfway. The service as it is, with a stand-in for the speech model
(needs numpy and soundfile, so it is left out with a Python that has none).

    .venv/bin/python tests/test_restart.py
"""
import atexit
import http.client
import importlib.util
import json
import os
import shutil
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
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(HOME / "Meetings"), RIGHTHAND_SPEECH_WORKER="off", HF_HUB_OFFLINE="1")
try:
    import numpy as np
    import soundfile  # noqa: F401
except ImportError:
    print("left out: this Python has no numpy or soundfile")
    sys.exit(0)
spec = importlib.util.spec_from_file_location("speech", REPO / "asr" / "service.py")
speech = importlib.util.module_from_spec(spec)
sys.modules["speech"] = speech
spec.loader.exec_module(speech)
LOG = []
speech.log = LOG.append
speech.agent = lambda *a, **k: None  # nothing is asked of the real assistant
WORD = 3200  # bytes in a tenth of a second: one "word" of the sound made here


def sound(first, last):
    """Words number first to last, a tenth of a second each."""
    return b"".join(np.full(WORD // 2, 100 * (n + 1), dtype="<i2").tobytes() for n in range(first, last + 1))


def heard(audio, *a, **k):
    """What the stand-in makes of it: w0 w1 w2 ..."""
    v = np.round(np.asarray(audio) * 32768 / 100).astype(int)
    out = [int(x) for i, x in enumerate(v) if x and (i == 0 or v[i - 1] != x)]
    return " ".join(f"w{x - 1}" for x in out)


speech.worker.ready = True
speech.worker.transcribe = heard
speech.worker.speech = lambda audio, *a, **k: []


def said(first, last):
    return " ".join(f"w{n}" for n in range(first, last + 1))


class Served(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = speech.Server(("127.0.0.1", 0), speech.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def post(self, path, body=b""):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        c.request("POST", path, body if isinstance(body, bytes) else json.dumps(body))
        r = c.getresponse()
        out = r.status, json.loads(r.read())
        c.close()
        return out


class Dictating(Served):
    def send(self, sid, first, last, final=False, at=None):
        at = first * WORD if at is None else at
        status, got = self.post(f"/dictate/stream?id={sid}&from={at}&final={int(final)}", sound(first, last) if last >= first else b"")
        return got.get("text") if status == 200 else (status, got)

    def test_piece_by_piece(self):
        self.assertEqual(self.send("a", 0, 4), said(0, 4))
        self.assertEqual(self.send("a", 5, 9), said(0, 9))
        self.assertEqual(self.send("a", 10, 9, final=True), said(0, 9))

    def test_a_piece_that_comes_twice(self):
        """The answer to it was lost, so the app sends it again, with what has been said since."""
        self.send("b", 0, 4)
        self.send("b", 5, 9)
        self.assertEqual(self.send("b", 5, 12), said(0, 12))
        self.assertEqual(self.send("b", 5, 9), said(0, 12))
        self.assertEqual(self.send("b", 13, 14, final=True), said(0, 14))

    def test_a_piece_that_is_missing(self):
        self.send("c", 0, 4)
        self.assertEqual(self.send("c", 8, 9), (409, {"have": 5 * WORD}))
        self.assertEqual(self.send("c", 5, 9, final=True), said(0, 9))

    def test_started_again_in_the_middle(self):
        for final in (False, True):
            self.send("d", 0, 9)
            speech.dictations.clear()
            self.assertEqual(self.send("d", 10, 14, final=final), (409, {"have": 0}), "the end alone was taken for all of it")
            self.assertEqual(self.send("d", 0, 14, final=True), said(0, 14))

    def test_the_last_answer_is_lost(self):
        self.send("e", 0, 4)
        self.send("e", 5, 9, final=True)
        self.assertEqual(self.send("e", 5, 9, final=True), (409, {"have": 0}))
        self.assertEqual(self.send("e", 0, 9, final=True), said(0, 9))

    def test_a_long_one_is_heard_to_its_end(self):
        """The recogniser ends after so many words: more than a minute at once is cut, at a pause or without one."""
        most = []

        def limited(audio, *a, **k):
            most.append(len(audio) / speech.RATE)
            return heard(audio)
        long = sound(0, 299)  # half a minute, sent again in one piece, and six seconds in place of the minute
        for pauses in ([], [(0, 2), (2.5, 4.2), (4.6, 6)]):
            with mock.patch.object(speech.worker, "transcribe", limited), mock.patch.object(speech, "PIECE_S", 6.0), \
                    mock.patch.object(speech.worker, "speech", lambda audio, *a, p=pauses, **k: p):
                status, got = self.post(f"/dictate/stream?id=long{len(pauses)}&from=0&final=1", long)
            self.assertEqual((status, len(set(got["text"].split()))), (200, 300))
            self.assertLessEqual(max(most), 6.0)

    def test_an_older_app(self):
        for first, last in ((0, 4), (5, 9)):
            got = self.post("/dictate/stream?id=f&final=0", sound(first, last))
        self.assertEqual(got[1]["text"], said(0, 9))


class Calls(Served):
    def setUp(self):
        shutil.rmtree(HOME / "Meetings", ignore_errors=True)
        speech.silent_before.clear()
        self.addCleanup(self.over)
        self.jobs = []
        p = mock.patch.object(speech, "jobs", mock.Mock(put=self.jobs.append, queue=self.jobs))
        p.start()
        self.addCleanup(p.stop)

    def over(self):
        if speech.live:
            speech.live.stop()
        speech.live = None

    def call(self, name, seconds=5.0, ago=0.0, recording=True, app="Brave"):
        d = HOME / "Meetings" / ".audio" / f"{name}-{time.time_ns()}"
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"app": app, "started": time.time() - seconds}))
        for t in ("mic", "system"):
            (d / f"{t}.pcm").write_bytes(b"\0" * int(seconds * 32000))
            os.utime(d / f"{t}.pcm", (time.time() - ago,) * 2)
        if recording:
            (d / "recording").touch()
        os.utime(d, (time.time() - 3600,) * 2)  # the folder's own time stays as it is while the files in it grow
        return d

    def test_a_call_in_progress_is_not_written_up(self):
        now, ended = self.call("now"), self.call("ended", recording=False)
        lost, offline = self.call("lost", ago=1000), self.call("offline", ago=280)
        speech.requeue_pending()
        self.assertIn(ended, self.jobs)
        self.assertIn(lost, self.jobs, "its recorder is gone")
        self.assertNotIn(now, self.jobs)
        self.assertNotIn(offline, self.jobs, "a laptop without network for some minutes")

    def test_nor_when_it_was_queued_all_the_same(self):
        import queue
        now, ended = self.call("queued"), self.call("queued-ended", recording=False)
        q, done = queue.Queue(), []

        def write(d):
            done.append(d)
            raise RuntimeError("one that fails does not hold up the next")
        with mock.patch.object(speech, "jobs", q), mock.patch.object(speech, "process_meeting", write):
            threading.Thread(target=speech.job_loop, daemon=True).start()
            for d in (now, ended, ended):
                q.put(d)
            until = time.time() + 5
            while len(done) < 2 and time.time() < until:
                time.sleep(0.01)
            time.sleep(0.05)
            self.assertEqual(speech.current_job["name"], "")
        self.assertEqual(done, [ended, ended])

    def test_the_app_says_it_again(self):
        d = self.call("again")
        self.assertEqual(self.post("/meeting/start", {"dir": str(d)})[0], 200)
        first = speech.live
        (d / "meta.json").write_text(json.dumps({"app": "Google Meet", "started": time.time()}))
        self.post("/meeting/start", {"dir": str(d)})
        self.assertIs(speech.live, first, "the captions began anew")
        self.assertEqual(speech.live.state()["app"], "Google Meet")

    def test_the_service_was_started_again(self):
        """It goes on with the call from about now, and the notes still come from all of it."""
        d = self.call("joined", seconds=400)
        speech.live = None
        self.post("/meeting/start", {"dir": str(d)})
        self.assertTrue(speech.live.state()["active"])
        for t in speech.live.tracks:
            self.assertGreaterEqual(t.base / speech.RATE, 309)
        short = self.call("joined-early", seconds=60)
        self.post("/meeting/start", {"dir": str(short)})
        self.assertEqual(speech.live.session, short)
        self.assertLess(speech.live.tracks[0].base / speech.RATE, 61)

    def test_a_recording_that_ended_without_a_word(self):
        gone, now, other = self.call("gone", ago=3600), self.call("going", ago=1), self.call("remote", ago=3600)
        slept = self.call("slept", ago=3600)  # the Mac slept in the middle of it, and its app goes on
        with mock.patch.dict(speech.remote_last, {other.name: time.time()}):
            speech.abandoned()
            self.assertEqual(self.jobs, [], "at the first look")
            with open(slept / "mic.pcm", "ab") as f:
                f.write(b"\0" * 3200)
            for _ in range(3):
                speech.abandoned()
        self.assertEqual(self.jobs, [gone])
        self.assertFalse((gone / "recording").exists())

    def test_the_app_was_killed_while_this_service_followed_its_call(self):
        """Nothing else would ever end it, and for as long as a call seems to be on, much else waits."""
        d = self.call("killed", ago=3600)
        speech.live = follows = mock.Mock(session=d)
        speech.abandoned()
        self.assertIs(speech.live, follows)
        speech.abandoned()
        follows.stop.assert_called_once()
        self.assertIsNone(speech.live)
        self.assertEqual(self.jobs, [d])

    def test_a_call_that_has_ended_is_not_begun_again(self):
        d = self.call("over", recording=False)
        self.assertEqual(self.post("/meeting/start", {"dir": str(d)})[0], 409)
        self.assertIsNone(speech.live)

    def test_minutes_of_silence_at_once(self):
        """What the Mac plays begins forty minutes into the call: the captions go on from there."""
        d = self.call("quiet", seconds=3)
        t = speech.Track(d / "system.pcm", "Others")
        t.read_new()
        with open(d / "system.pcm", "ab") as f:
            f.write(b"\0" * (40 * 60 * 32000) + sound(0, 9))
        t.read_new()
        self.assertEqual(len(t.buf), 30 * speech.RATE)
        self.assertEqual(t.base, (3 + 40 * 60 + 1 - 30) * speech.RATE)
        self.assertEqual(heard(t.buf), said(0, 9))

    def test_a_note_with_another_name(self):
        d = self.call("renamed", recording=False)
        note = HOME / "Meetings" / "Another name.md"
        note.write_text(f"# A call\n\nToday · Brave · 1 min · audio: `{d}`\n\n_Summary unavailable (no memory)_\n\n---\n\n## Transcript\n")
        (d / "done.json").write_text(json.dumps({"note": str(HOME / "Meetings" / "First name.md"), "at": time.time() - 400}))
        LOG.clear()
        with mock.patch.object(speech.desk, "ask", lambda names: None):
            self.assertEqual(speech.missing_summaries(time.time()), [d.name])
            note.unlink()
            self.assertEqual(speech.missing_summaries(time.time() + 1000), [])
        self.assertEqual(LOG, [])


class Asking(unittest.TestCase):
    """The model, asked for notes."""
    def answer(self, body):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                seen.append(self.headers.get("X-Righthand-Wait"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        p = mock.patch.object(speech, "LLM_URL", f"http://127.0.0.1:{srv.server_port}/v1/chat/completions")
        p.start()
        self.addCleanup(p.stop)
        return seen

    def test_half_a_summary_is_none(self):
        part = b'data: {"choices": [{"delta": {"content": "TITLE: Prices\\nThey agreed that the kitchen"}}]}\n\n'
        self.answer(part)
        with self.assertRaisesRegex(RuntimeError, "in the middle"):
            speech.summarize("...", "Zoom")
        for end in (b"data: [DONE]\n\n", b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\n'):
            self.answer(part + end)
            self.assertEqual(speech.summarize("...", "Zoom")[0], "Prices")

    def test_a_dictation_does_not_wait_for_memory(self):
        seen = self.answer(b'data: {"choices": [{"delta": {"content": "Clean text."}}]}\n\ndata: [DONE]\n\n')
        self.assertEqual(speech.clean_dictation("um this is what he said"), "Clean text.")
        speech.llm([{"role": "user", "content": "x"}])
        self.assertEqual(seen, ["0", None])


if __name__ == "__main__":
    unittest.main()

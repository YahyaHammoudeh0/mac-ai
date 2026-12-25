#!/usr/bin/env python3
"""What happens when the model does not answer: its plan is used up, there is no room for it in memory, it stops in the
middle, its service is down. He has to be told why, and what could not be done has to be done later. Also what the logs
keep. No model, no network, nothing outside a temporary folder.

    python3 tests/test_refused.py
"""
import atexit
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
os.environ["HOME"] = str(HOME)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
(HOME / ".config" / "righthand").mkdir(parents=True)
sys.path.insert(0, str(REPO / "agent"))
import core  # noqa: E402
import service  # noqa: E402

LOG = []
core.log = LOG.append
spec = importlib.util.spec_from_file_location("proxy", REPO / "llm" / "proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)
proxy.log = LOG.append


def words(*said, end=True):
    out = [b"data: " + json.dumps({"choices": [{"delta": {"content": w}}]}).encode() + b"\n\n" for w in said]
    return b"".join(out) + (b"data: [DONE]\n\n" if end else b"")


FULL = (429, json.dumps({"error": {"message": "Your plan is used up until 15:00."}}).encode())
NO_ROOM = (400, json.dumps({"error": {"message": "Prefill would require ~18 GB", "omlx_code": "prefill_memory_exceeded"}}).encode())
OPENING = b'data: {"id": "c1", "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": null}]}\n\n'
NO_ROOM_LATE = (200, b'data: {"type": "error", "error": {"message": "aborted", "omlx_code": "prefill_memory_aborted"}}\n\ndata: [DONE]\n\n')


class Model:
    """A model's server that gives these answers one after the other, and the last one from then on."""
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), 0
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                me.asked += 1
                status, body = me.answers.pop(0) if len(me.answers) > 1 else me.answers[0]
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if isinstance(body, list) or body.startswith(b"data:") else "application/json")
                self.end_headers()
                for piece in (body if isinstance(body, list) else [body]):  # as it comes, piece by piece
                    self.wfile.write(piece)
                    self.wfile.flush()
                    time.sleep(0.03 if isinstance(body, list) else 0)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def serve(server, handler):
    srv = server(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Island(unittest.TestCase):
    """POST /ask as the island sends it."""
    def setUp(self):
        LOG.clear()
        self.srv = serve(service.Server, service.Handler)
        self.addCleanup(self.srv.shutdown)

    def ask(self, *answers):
        m = Model(*answers) if answers else None
        port = m.port if m else 9  # nothing listens there
        with mock.patch.object(core, "LLM_URL", f"http://127.0.0.1:{port}/v1/chat/completions"):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
            c.request("POST", "/ask", json.dumps({"prompt": "What is 2+2?", "stream": True, "tools": []}), {"Content-Type": "application/json"})
            r = c.getresponse()
            out = [json.loads(x) for x in r.read().splitlines()]  # an answer that is cut off fails here
            c.close()
        if m:
            m.close()
        return out

    def test_an_answer(self):
        self.assertEqual(self.ask((200, words("fo", "ur")))[-1]["done"]["answer"], "four")

    def test_it_says_why_there_is_none(self):
        self.assertEqual(self.ask(FULL), [{"error": "The model did not answer: Your plan is used up until 15:00."}])
        self.assertEqual(self.ask((502, b"<html>")), [{"error": "The model did not answer: error 502"}])
        self.assertIn("could not be reached", self.ask()[-1]["error"])
        self.assertFalse([x for x in LOG if "ended without an answer" in x], "taken for him stopping it")

    def test_one_that_breaks_off_is_not_a_whole_one(self):
        self.assertIn("stopped in the middle", self.ask((200, words("The first of the", end=False)))[-1]["error"])
        late = words("Let me", end=False) + b'data: {"error": {"message": "Overloaded"}}\n\n'
        self.assertEqual(self.ask((200, late))[-1]["error"], "The model stopped answering: Overloaded")

    def test_stopping_is_still_stopping(self):
        def slowly(messages, tools, most, temperature, on_delta):
            for _ in range(200):
                on_delta("word ")
                time.sleep(0.01)
        with mock.patch.object(core, "chat", slowly):
            s = socket.create_connection(("127.0.0.1", self.srv.server_port))
            body = json.dumps({"prompt": "Tell me a story", "stream": True, "tools": []}).encode()
            s.sendall(b"POST /ask HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            s.recv(200)
            s.close()
            until = time.time() + 5
            while time.time() < until and not any("ended without an answer" in x for x in LOG):
                time.sleep(0.02)
        self.assertTrue(any("ended without an answer" in x for x in LOG), LOG)


    def test_no_step_begins_after_he_stopped_it(self):
        """The first thing written to somebody who has gone still seems to arrive, and the step it told of was done."""
        done, gone = [], threading.Event()

        def model(messages, tools, most, temperature, on_delta):
            gone.wait(5)  # he presses Esc while it thinks
            time.sleep(0.1)
            return {"content": "", "tool_calls": [{"id": "1", "function": {"name": "send_it", "arguments": "{}"}}]}
        tool = mock.Mock(group="mac", action=True, params={}, description="Sends it.", schema=lambda: {}, fn=lambda **k: done.append(1) or "sent")
        tool.name = "send_it"
        with mock.patch.object(core, "chat", model), mock.patch.dict(core.TOOLS, {"send_it": tool}):
            s = socket.create_connection(("127.0.0.1", self.srv.server_port))
            body = json.dumps({"prompt": "Send it", "stream": True, "actions": True, "confirm": False, "tools": ["send_it"]}).encode()
            s.sendall(b"POST /ask HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            s.recv(4096)  # all of it: closed with something unread, the very first write would fail
            s.close()
            gone.set()
            until = time.time() + 5
            while time.time() < until and not any("ended without an answer" in x for x in LOG):
                time.sleep(0.02)
        self.assertEqual(done, [], "it was sent although he had stopped it")
        self.assertTrue(any("ended without an answer" in x for x in LOG), LOG)


class NoRoom(unittest.TestCase):
    """The front door of the local model, while other programs leave the model no memory."""
    def door(self, *answers, wait=10):
        m = Model(*answers)
        srv = serve(proxy.Server, proxy.Handler)
        for target, name, value in ((proxy, "BACKEND_PORT", m.port), (proxy, "MEMORY_WAIT_S", wait), (proxy.backend, "ensure", lambda: None),
                                    (proxy.time, "sleep", lambda s, real=time.sleep: real(min(s, 0.02)))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(m.close)
        self.addCleanup(srv.shutdown)
        return m, srv.server_port

    def ask(self, port, **more):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("POST", "/v1/chat/completions", json.dumps({"model": "local", "messages": []}), {"Content-Type": "application/json", **more})
        r = c.getresponse()
        return r.status, r.read()

    def test_it_waits_for_room(self):
        opened = (200, [OPENING, b": still here\n\n", OPENING[:40], OPENING[40:], NO_ROOM_LATE[1]])  # as it came in a real call
        for refusal in (NO_ROOM, NO_ROOM_LATE, opened, (200, OPENING + NO_ROOM_LATE[1])):
            m, port = self.door(refusal, refusal, (200, [OPENING, words("yes")]))
            self.assertEqual(self.ask(port), (200, OPENING + words("yes")))
            self.assertEqual(m.asked, 3)

    def test_what_has_begun_is_not_begun_again(self):
        """Words have gone out already: then the refusal goes out as well."""
        half = [OPENING, words("The first", end=False), NO_ROOM_LATE[1]]
        m, port = self.door((200, half))
        self.assertEqual(self.ask(port), (200, b"".join(half)))
        self.assertEqual(m.asked, 1)

    def test_a_long_reading_is_not_held_back(self):
        """While the server reads a long prompt its caller sees that it is there."""
        with mock.patch.object(proxy, "OPENING_S", 0.05):
            m, port = self.door((200, [OPENING] * 8 + [words("yes")]))
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            t0 = time.monotonic()
            c.request("POST", "/v1/chat/completions", json.dumps({"model": "local", "messages": []}))
            r = c.getresponse()
            self.assertTrue(r.read1(100).startswith(b"data:"))
            self.assertLess(time.monotonic() - t0, 0.2)
            self.assertTrue(r.read().endswith(words("yes")))

    def test_it_says_so_when_there_is_none(self):
        m, port = self.door(NO_ROOM, wait=0.1)
        status, body = self.ask(port)
        said = json.loads(body)["error"]
        self.assertEqual((status, said["omlx_code"]), (400, "prefill_memory_exceeded"))
        self.assertIn("not enough free memory", said["message"])
        self.assertGreater(m.asked, 1)

    def test_who_cannot_wait_is_told_at_once(self):
        m, port = self.door(NO_ROOM, wait=60)
        self.assertEqual(self.ask(port, **{"X-Righthand-Wait": "0"})[0], 400)
        self.assertEqual(m.asked, 1)

    def test_other_refusals_pass_at_once(self):
        for other in ((400, b'{"error": {"message": "bad request"}}'), (200, b'data: {"choices": [{"delta": {"content": "\\"omlx_code\\": \\"prefill_memory_exceeded\\""}}]}\n\n')):
            m, port = self.door(other)
            self.assertEqual(self.ask(port), other)
            self.assertEqual(m.asked, 1)

    def test_nobody_waits_any_more(self):
        m, port = self.door(NO_ROOM, wait=60)
        s = socket.create_connection(("127.0.0.1", port))
        s.sendall(b'POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\n\r\n{}')
        while not m.asked:
            time.sleep(0.01)
        s.close()
        time.sleep(0.3)
        n = m.asked
        time.sleep(0.3)
        self.assertEqual(m.asked, n, "goes on asking for somebody who has gone")

    def test_its_server_is_down(self):
        m, port = self.door((200, words("x")))
        m.close()
        with mock.patch.object(proxy, "BACKEND_PORT", 9):
            status, body = self.ask(port)
        self.assertEqual(status, 502)
        self.assertIn("starting again", json.loads(body)["error"]["message"])


def part_of_speech_service(first, last, env):
    """asr/service.py needs the speech models' libraries, so a part of it is tried as it stands."""
    src = (REPO / "asr" / "service.py").read_text()
    exec(src[src.index(first):src.index(last)], env)  # noqa: S102
    return env


class WithoutSummary(unittest.TestCase):
    def test_it_is_written_up_again_later(self):
        root = HOME / "Meetings" / ".audio"
        now, asked = time.time(), []

        def session(name, ago, text="_Summary unavailable (no memory)_", **more):
            (root / name).mkdir(parents=True)
            note = HOME / "Meetings" / f"{name}.md"
            note.write_text(text)
            (root / name / "done.json").write_text(json.dumps({"note": str(note), "at": now - ago, **more}))
        session("just-now", 60)
        session("due", 400)
        session("whole", 400, text="## Summary\n- all of it")
        session("old", 5 * 86400)
        session("given-up", 86000, summary_tries=5, summary_at=now - 80000)
        session("tried", 5000, summary_tries=1, summary_at=now - 400)
        (root / "odd").mkdir()
        (root / "odd" / "done.json").write_text("{")
        def note_of(session):
            return next((n for n in [HOME / "Meetings" / f"{session.name}.md"] if n.exists()), None)
        again = mock.Mock(Failed=RuntimeError, _put_json=lambda f, d: f.write_text(json.dumps(d)), note_of=note_of)
        desk = mock.Mock(waiting=[], ask=lambda names: asked.extend(names))
        env = part_of_speech_service("SUMMARY_AGAIN_S =", "def summaries_later", {
            "json": json, "Path": Path, "audio_dir": lambda: root, "again": again, "desk": desk, "log": LOG.append})
        self.assertEqual(env["missing_summaries"](now), ["due"])
        self.assertEqual(env["missing_summaries"](now + 60), [], "asked for twice in a row")
        self.assertEqual(asked, ["due"])
        self.assertEqual(sorted(env["missing_summaries"](now + 1000)), ["due", "just-now", "tried"])

    def test_every_try_comes(self):
        root = HOME / "Tries" / ".audio"
        (root / "one").mkdir(parents=True)
        note, t0, asked = HOME / "Tries" / "one.md", time.time(), []
        note.write_text("_Summary unavailable (no memory)_")
        (root / "one" / "done.json").write_text(json.dumps({"note": str(note), "at": t0}))
        env = part_of_speech_service("SUMMARY_AGAIN_S =", "def summaries_later", {
            "json": json, "Path": Path, "audio_dir": lambda: root, "log": LOG.append, "desk": mock.Mock(waiting=[], ask=asked.append),
            "again": mock.Mock(Failed=RuntimeError, _put_json=lambda f, d: f.write_text(json.dumps(d)), note_of=lambda s: note)})
        for minutes in range(0, 3 * 1440, 2):
            env["missing_summaries"](t0 + minutes * 60)
        self.assertEqual(len(asked), 5)


class SpeechService(unittest.TestCase):
    def test_it_may_call_what_it_calls(self):
        """The copilot's request for fresh GitHub work was refused from 2026-12-21 to 23, by a check meant for others."""
        srv = serve(service.Server, service.Handler)
        self.addCleanup(srv.shutdown)
        names = set(re.findall(r'agent\("tool", \{"name": "(\w+)"', (REPO / "asr" / "service.py").read_text()))
        self.assertIn("github_refresh", names)

        def status(name, **headers):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
            c.request("POST", "/tool", json.dumps({"name": name}), {"Content-Type": "application/json", **headers})
            r = c.getresponse()
            r.read()
            return r.status
        tools = {n: mock.Mock(group="internal" if n in ("github_refresh", "ui_step") else "github") for n in names | {"ui_step"}}
        with mock.patch.object(core, "TOOLS", tools), mock.patch.object(core, "call_tool", return_value="unchanged"):
            for n in names:
                self.assertEqual(status(n), 200, n)
            self.assertEqual(status("ui_step"), 403)


class Logs(unittest.TestCase):
    def test_they_stay_short(self):
        d = HOME / "Logs"
        d.mkdir()
        big, small = d / "agent.log", d / "app.log"
        noise = b"python(1) MallocStackLogging: can't turn off malloc stack logging because it was not enabled.\n"
        big.write_bytes(b"".join(b"12:00:00 line %06d\n" % i + noise for i in range(3000)))
        small.write_text("12:00:00 a\n")
        with open(big, "ab") as writer:  # as a service holds it open
            service.short_logs(d, most=100_000, keep=50_000)
            writer.write(b"12:00:01 after\n")
        lines = big.read_bytes().splitlines()
        self.assertLess(big.stat().st_size, 50_000)
        self.assertEqual(lines[-2:], [b"12:00:00 line 002999", b"12:00:01 after"])
        self.assertTrue(all(x.startswith(b"12:00:0") for x in lines), "a line cut in two, or noise")
        self.assertEqual(small.read_text(), "12:00:00 a\n")

    def test_what_is_dictated_on_the_laptop_is_not_in_them(self):
        for f in ("dictate_linux.py", "recorder_linux.py"):
            for line in (REPO / "agent" / f).read_text().splitlines():
                if re.search(r"\blog\(", line):
                    self.assertIsNone(re.search(r"\{(text|data|add|target|heard|said)\b[^}]*\}", re.sub(r"\{len\(\w+\)", "", line)), f"{f}: {line.strip()}")


if __name__ == "__main__":
    unittest.main()

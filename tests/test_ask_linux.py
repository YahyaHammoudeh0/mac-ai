#!/usr/bin/env python3
"""Tests of Ask Righthand on a Linux laptop (agent/ask_linux.py): the conversation with the Mac, what is kept while the
Mac is away, the words in the window, and the shortcut. No GTK, no display and nothing outside this computer: a small
server on 127.0.0.1 stands in for the Mac, and a dictionary for GNOME's settings.

    python3 tests/test_ask_linux.py
"""
import atexit
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import xml.dom.minidom
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith(("RIGHTHAND_", "XDG_"))]:
    del os.environ[k]
os.environ.update(HOME=str(HOME), RIGHTHAND_NODE_NAME="My-Laptop")
sys.modules["gi"] = None  # so that a use of GTK outside the window itself fails here, also where GTK is installed
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import ask_linux as ask  # noqa: E402


class Mac(BaseHTTPRequestHandler):
    """Answers with the lines in `says`: a dict is sent as it is, "cut" ends the connection, "hold" waits to be let go."""
    protocol_version = "HTTP/1.1"
    says, got, status, go = [], [], 200, threading.Event()

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        if self.path != "/ask" or self.status != 200:
            body = b"" if self.status == 502 else json.dumps({"ok": True} if self.status == 200 else {"error": "not allowed"}).encode()
            self.send_response(self.status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for line in self.says:
            if line == "cut":
                return self.connection.shutdown(socket.SHUT_RDWR)
            if line == "hold":
                self.go.wait(10)
                continue
            data = json.dumps(line).encode() + b"\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.write(b"0\r\n\r\n")


def until(what, seconds=8):
    end = time.time() + seconds
    while not what() and time.time() < end:
        time.sleep(0.01)
    return what()


def done(text, **more):
    return [{"delta": text[:3]}, {"delta": text[3:]}, {"done": {"answer": text, "steps": [], "failed": [], **more}}]


class Conversation(unittest.TestCase):
    def setUp(self):
        self.srv = self.serve(0)
        Mac.says, Mac.got, Mac.status, Mac.go = done("Right."), [], 200, threading.Event()
        self.talk = ask.Talk(ask.Hub(f"http://127.0.0.1:{self.srv.server_port}"), lambda t: None)

    def tearDown(self):
        Mac.go.set()
        self.talk.stop()
        self.stop()

    def serve(self, port):
        srv = ThreadingHTTPServer(("127.0.0.1", port), Mac)
        srv.daemon_threads = True
        srv.handle_error = lambda *_: None  # it is stopped in the middle of answers on purpose
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        return srv

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def ask(self, question):
        t = self.talk.ask(question)
        self.assertTrue(until(lambda: not t.busy), t.state)
        return t

    def test_answer_and_follow_up(self):
        first = self.ask("What is 17 times 23?")
        self.assertEqual((first.state, first.text, first.problems), ("done", "Right.", []))
        self.ask("And twice that?")
        body = Mac.got[1][1]
        self.assertEqual(body["history"], [{"role": "user", "content": "What is 17 times 23?"}, {"role": "assistant", "content": "Right."}])
        self.assertEqual((body["confirm"], body["device"]), ("risky", "mylaptop"))
        self.talk.turns = [first] * 20
        self.assertEqual(len(self.talk.history()), ask.KEPT)

    def test_what_did_not_work_is_shown(self):
        Mac.says = [{"delta": "Let me see"}, {"tool": "notes_search", "args": {}}] + done("Found it.", failed=[
            {"tool": "mac_open_app", "error": "no such app"}, {"tool": "ui", "error": "This action was not allowed: the answer was no."}])
        t = self.ask("look")
        self.assertEqual((t.text, t.problems), ("Found it.", ["Did not work: mac open app. no such app"]))
        Mac.says = [{"error": "the model is not loaded"}]
        t = self.ask("again")
        self.assertEqual((t.state, t.problems), ("failed", ["Something went wrong on the Mac: the model is not loaded"]))

    def test_refused(self):
        Mac.status = 403
        t = self.ask("hello")
        self.assertEqual((t.state, len(Mac.got)), ("failed", 1))
        self.assertIn("not allowed", t.problems[0])

    def test_away_and_back(self):
        port = self.srv.server_port
        self.stop()
        t = self.talk.ask("Is Priya in today?")
        self.assertTrue(until(lambda: t.state == "waiting"))
        self.assertEqual(self.talk.unsent(), "Is Priya in today?")
        self.srv = self.serve(port)
        self.talk.retry.set()  # as when the window finds the Mac back; it also tries by itself
        self.assertTrue(until(lambda: t.state == "done"))
        self.assertEqual((t.text, len(Mac.got), self.talk.unsent()), ("Right.", 1, ""))

    def test_righthand_not_running_behind_tailscale(self):
        Mac.status = 502
        t = self.talk.ask("hello")
        self.assertTrue(until(lambda: t.state == "waiting"))
        Mac.status = 200
        self.assertTrue(until(lambda: t.state == "done"))  # by itself, after three seconds

    def test_broken_off_is_not_asked_again(self):
        for says in (["cut"], [{"delta": "Half an ans"}, "cut"], [{"delta": "Half an ans"}], [{"delta": None}], [[]], ["odd"]):
            Mac.says, Mac.got = says, []
            t = self.ask("send it to Tom Berg")
            self.assertEqual((t.state, len(Mac.got), self.talk.unsent()), ("broken", 1, ""), says)

    def test_stop(self):
        Mac.says = [{"delta": "One"}, "hold", *done("One two")]
        t = self.talk.ask("count")
        self.assertTrue(until(lambda: t.text))
        self.talk.stop()
        Mac.go.set()
        time.sleep(0.1)
        self.assertEqual((t.state, t.text, t.doing()), ("stopped", "One", "Stopped."))

    def test_new_words_replace_a_question_under_way(self):
        Mac.says = [{"delta": "One"}, "hold"]
        first = self.talk.ask("count")
        self.assertTrue(until(lambda: first.text))
        Mac.says = done("Fine.")
        self.assertEqual((self.ask("no, stop at two").text, first.state), ("Fine.", "stopped"))

    def test_yes_to_a_step(self):
        card = {"id": "c1", "tool": "mail_send", "args": {"to": "Ingrid Moe", "copies": 2}, "risky": True, "summary": "This sends something."}
        Mac.says = [{"tool": "mail_send", "args": {}}, {"confirm": card}, "hold", {"result": {"tool": "mail_send", "ok": True, "error": ""}}, *done("Sent.")]
        t = self.talk.ask("send it")
        self.assertTrue(until(lambda: t.card))
        self.assertEqual(ask.card_text(t.card), "mail send\nto: Ingrid Moe\ncopies: 2")
        self.talk.answer(t, True)
        self.talk.answer(t, True)  # a double click says it once
        self.assertTrue(until(lambda: len(Mac.got) == 2))
        self.assertEqual(Mac.got[1], ("/confirm", {"id": "c1", "allow": True}))
        Mac.go.set()
        self.assertTrue(until(lambda: t.state == "done"))
        self.assertEqual((t.card, len(Mac.got)), (None, 2))


class Words(unittest.TestCase):
    def test_markup(self):
        for text, want in (("**Best:** `df -h` & <you>", "<b>Best:</b> <tt>df -h</tt> &amp; &lt;you&gt;"),
                           ("**`a`**", "<b><tt>a</tt></b>"), ("`**a** <b>`", "<tt>**a** &lt;b&gt;</tt>"),
                           ("- one\n* two\n2 * 3 * 4", "• one\n• two\n2 * 3 * 4"), ("## Plan\nx", "<b>Plan</b>\nx"),
                           ("See https://example.org/a?b=1&c=2.", 'See <a href="https://example.org/a?b=1&amp;c=2">https://example.org/a?b=1&amp;c=2</a>.'),
                           ("Try:\n```sh\na < b **c**\n", "Try:\n<tt>a &lt; b **c**\n</tt>"), ("half **bo", "half **bo")):
            self.assertEqual(ask.markup(text), want)

    def test_markup_is_never_broken(self):
        # GTK shows nothing at all for markup that does not add up, and an answer passes through every half-written stage
        text = "# **A `b** c` d**\n```\n**x\n```\n- **`y`** <https://example.org/`z`> \0 0\0 &amp; \"q\" https://example.org/**\n```"
        for n in range(len(text) + 1):
            xml.dom.minidom.parseString(f"<m>{ask.markup(text[:n])}</m>".encode())

    def test_call(self):
        self.assertEqual(ask.call_line({"app": "Teams", "device": "mylaptop", "elapsed": 724}), "Recording Teams on this laptop, 12:04")
        self.assertEqual(ask.call_line({"device": "mac", "elapsed": 5}), "Recording a call on your Mac, 0:05")

    def test_todos(self):
        todos = [{"note": n, "meeting": n.upper(), "day": "2026-12-21", "mine": m, "text": t}
                 for n, m, t in (("a", True, "1"), ("a", False, "2"), ("b", True, "3"), ("a", True, "4"))]
        self.assertEqual([(m, [t["text"] for t in items]) for m, _, items in ask.by_meeting(todos)], [("A", ["1", "4"]), ("B", ["3"])])

    def test_draft(self):
        self.assertEqual(ask.draft(), "")
        ask.draft("half a thought, نصف فكرة")
        self.assertEqual((ask.draft(), ask.DRAFT.stat().st_mode & 0o777), ("half a thought, نصف فكرة", 0o600))
        ask.draft("")
        self.assertFalse(ask.DRAFT.exists())


class Shortcut(unittest.TestCase):
    """install() and remove(), with a dictionary in place of GNOME's settings."""
    LIST = (ask.MEDIA, "custom-keybindings")

    def setUp(self):
        self.set = {self.LIST: "['/his/']", (f"{ask.MEDIA}.custom-keybinding:/his/", "binding"): "'<Super>period'"}
        self.ran = []
        self.gnome = "org.gnome.shell.keybindings toggle-quick-settings ['<Super>s']"
        patch = mock.patch.object(ask, "run", self.run_)
        patch.start()
        self.addCleanup(patch.stop)

    def run_(self, *cmd):
        self.ran.append(cmd)
        if cmd[:2] == ("gsettings", "list-recursively"):
            return self.gnome
        if cmd[:2] == ("gsettings", "get"):
            return self.set.get(cmd[2:], "")
        if cmd[:2] == ("gsettings", "set"):
            self.set[cmd[2:4]] = cmd[4] if cmd[4].startswith("[") else f"'{cmd[4]}'"
        if cmd[:2] == ("gsettings", "reset-recursively"):
            self.set = {k: v for k, v in self.set.items() if k[0] != cmd[2]}
        return ""

    def say(self, what):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            what()
        return out.getvalue()

    def test_there_and_back(self):
        before = dict(self.set)
        self.assertIn("press Super+R.", self.say(ask.install))
        self.assertEqual(self.set[self.LIST], str(["/his/", ask.SLOT]))
        self.assertEqual(self.set[ask.MINE, "command"], "'gapplication launch app.righthand.Ask'")
        self.assertTrue(all(f.exists() for f in ask.FILES))
        self.say(ask.install)  # an update does not add it twice
        self.assertEqual(self.set[self.LIST], str(["/his/", ask.SLOT]))
        self.say(ask.remove)
        self.assertEqual(self.set, before)
        self.assertFalse(any(f.exists() for f in ask.FILES))
        self.assertIn(("systemctl", "--user", "disable", "--now", "righthand-ask.service"), self.ran)

    def test_never_one_in_use(self):
        self.gnome += "\nsome.program run ['<Super>R']"
        self.assertIn("press Super+Slash.", self.say(ask.install))
        self.say(ask.remove)
        schema = ask.SHARE / "gnome-shell" / "extensions" / "x@example.org" / "schemas" / "x.xml"
        schema.parent.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, schema.parents[2])
        schema.write_text("<default>['&lt;Super&gt;slash']</default>")
        self.set[f"{ask.MEDIA}.custom-keybinding:/his/", "binding"] = "'<Alt><Primary>r'"
        self.assertIn("no free shortcut", self.say(ask.install))
        self.assertEqual(self.set[ask.MINE, "binding"], "''")

    def test_his_own_choice_stays(self):
        self.say(ask.install)
        self.set[ask.MINE, "binding"] = "'<Super>y'"
        self.assertIn("press Super+Y.", self.say(ask.install))

    def test_another_desktop(self):
        self.set = {}
        self.assertIn("have your desktop run: gapplication launch", self.say(ask.install))
        self.say(ask.remove)
        self.assertEqual(self.set, {})

    def test_the_installer_brings_it(self):
        import service
        self.assertIn("ask_linux.py", service.NODE_FILES)
        self.assertIn(f"BusName={ask.APP}\n", service.INSTALL_SH)
        self.assertIn(ask.UNIT.name, service.INSTALL_SH)
        self.assertEqual(subprocess.run(["sh", "-n"], input=service.INSTALL_SH, text=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()

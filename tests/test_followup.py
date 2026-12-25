#!/usr/bin/env python3
"""Tests of the drafts after a meeting (agent/followup.py): what the model is told of the note and what it is not, and
what comes back when it does not answer. No model, no network, nothing outside a temporary folder.

    python3 tests/test_followup.py
"""
import atexit
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
MEETINGS = HOME / "Meetings"
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(MEETINGS))
(HOME / ".config" / "righthand").mkdir(parents=True)
(HOME / ".config" / "righthand" / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
MEETINGS.mkdir()
sys.path[:0] = [str(REPO / "agent")]
import core  # noqa: E402
import followup  # noqa: E402
import service  # noqa: E402
import todos  # noqa: E402

core.log = lambda m: None
NAME = "2026-12-18 1000 Zoom - Demo.md"
NOTE = """# Demo

Friday 18 December 2026, 10:00 · Zoom · 20 min · audio: `/x/.audio/20261218-100000`

## Summary
Ingrid, Priya and Speaker 2 prepared the demo. Speaker 2 seemed tired.

## Decisions
- One shop costs 29 a month.
- Speaker 2 fixes the export.

## Action items
- [ ] Me: book the room (Monday)
- [x] Priya Nair: write the invitation
- [ ] Speaker 2: fix the export of large files (Friday)
- [-] Priya Nair: enjoy the weekend

## Open questions
None.

---

## Transcript

**[00:00] Priya Nair:** The export of large files drops the last column, every time.

**[00:09] Speaker 2:** I saw that too, it is the buffer. I will fix it.

**[00:20] Me:** Good. And I book the room.

**[00:30] Priya Nair:** The weather is lovely today.
"""


class Drafts(unittest.TestCase):
    def setUp(self):
        self.asked, self.reply = [], "Hi all,\n\nThe demo is on Monday."
        (MEETINGS / NAME).write_text(NOTE)

        def chat(messages, tools, most, temperature=0.2, timeout=300, on_delta=None):
            self.asked.append(messages)
            if isinstance(self.reply, Exception):
                raise self.reply
            return {"content": self.reply}
        patch = mock.patch.object(core, "chat", chat)
        patch.start()
        self.addCleanup(patch.stop)

    def todo(self, words):
        return next(t["id"] for t in todos.items(states=tuple(todos.STATES)) if words in t["text"])

    def test_what_the_model_is_told(self):
        self.assertEqual(followup.draft(NAME), {"text": self.reply, "note": ""})
        system, notes = (m["content"] for m in self.asked[0])
        self.assertIn("- Ingrid: book the room (Monday)\n- Priya Nair: write the invitation [done]\n- (who?): fix the export of large files (Friday)", notes)
        self.assertIn("- (who?) fixes the export.", notes)
        for gone in ("Speaker 2", "weekend", "Open questions", "20261218"):
            self.assertNotIn(gone, notes)
        self.assertIn("How they talked:\nThe export of large files", notes)
        self.assertIn('as in "Hi all,"', system)  # one of them has no name yet
        for left in ("__", "Ingrid's does"):
            self.assertNotIn(left, system)

    def test_greeting(self):
        for old, new, hello in (("Speaker 2", "Tom Berg", "Priya and Tom by first name"), ("Speaker 2", "Others", "without names")):
            (MEETINGS / NAME).write_text(NOTE.replace(f"] {old}:", f"] {new}:"))
            followup.draft(NAME)
            self.assertIn(hello, self.asked[-1][0]["content"])
        self.assertEqual([followup._hello(n, m) for n, m in ((["Tom Berg"], False), (["Tom", "Leo Costa", "Priya"], False), (["Tom"], True), ([], False), (list("ABCDE"), False))],
                         ["Hi Tom,", "Hi Tom, Leo and Priya,", "Hi all,", "Hi all,", "Hi all,"])

    def test_the_language_of_the_call(self):
        (MEETINGS / NAME).write_text(NOTE.replace("The export of large files drops the last column, every time.", "الملفات الكبيرة عم تضيع آخر عمود كل مرة، لازم نصلح الـ export بالـ backend")
                                     .replace("I saw that too, it is the buffer. I will fix it.", "أي شفتها، المشكلة بالـ buffer، أنا بصلحها يوم الجمعة"))
        followup.draft(NAME)
        self.assertIn("Write in Arabic", self.asked[0][0]["content"])
        self.assertNotIn("How they talked", self.asked[0][1]["content"])
        self.reply = "مرحبا Priya،\n- Tom: يصلح الـ export\n- أنا: أحجز الغرفة\nOK"
        self.assertEqual(followup.draft(NAME)["text"], "مرحبا Priya،\n\u200f- Tom: يصلح الـ export\n- أنا: أحجز الغرفة\nOK")  # reads from the right all the same
        self.assertFalse(followup.in_arabic("\n**[00:01] Me:** We say مرحبا to the customers and that is all of it\n"))

    def test_somebody_without_a_name(self):
        self.reply = "```\nHi all,\n- **Speaker 2** fixes the export\n```"
        got = followup.draft(NAME)
        self.assertEqual(got["text"], "Hi all,\n- (who?) fixes the export")
        self.assertIn("(who?)", got["note"])

    def test_without_the_model(self):
        for reply in (OSError("away"), "", "<think>hm</think>"):
            self.reply = reply
            got = followup.draft(NAME)
            self.assertIn("did not answer", got["note"])
            self.assertEqual(got["text"], "Hi all,\n\nThanks for the call. A short summary:\n\nWhat we decided:\n- One shop costs 29 a month.\n- (who?) fixes the export.\n\n"
                             "Who does what:\n- Ingrid: book the room (Monday)\n- Priya Nair: write the invitation (done)\n- (who?): fix the export of large files (Friday)")

    def test_issue(self):
        self.reply = "**Title:** Export drops the last column\n\nLarge files lose their last column.\n\nTo do:\n- fix the buffer\n"
        got = followup.draft(NAME, "issue", self.todo("fix the export"))
        self.assertEqual(got, {"title": "Export drops the last column", "text": "Large files lose their last column.\n\nTo do:\n- fix the buffer", "note": ""})
        told = self.asked[0][1]["content"]
        self.assertTrue(told.startswith("The action item:\nfix the export of large files\n"))
        self.assertIn("(who?): I saw that too, it is the buffer", told)  # what was said beside the lines about it
        self.assertNotIn("weather", told)
        self.reply = OSError("away")
        got = followup.draft(NAME, "issue", self.todo("fix the export"))
        self.assertEqual((got["title"], got["text"], "did not answer" in got["note"]), ("Fix the export of large files", "", True))

    def test_what_is_not_there(self):
        outside = HOME / "secret.md"
        outside.write_text("secret")
        for args in ((NAME, "issue", "nothing"), (NAME, "issue", self.todo("enjoy")), ("gone.md",), ("../secret.md",), (str(outside),), ("..",), ("",)):
            with self.assertRaises(RuntimeError, msg=args):
                followup.draft(*args)
        self.assertEqual(self.asked, [])

    def test_route(self):
        """Through the service: for this Mac only, and with the model of the notes even where the island has another."""
        srv = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        used = []
        real = core.chat

        def ask(body, **headers):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            c.request("POST", "/followup", json.dumps(body), headers)
            r = c.getresponse()
            said = r.status, json.loads(r.read())
            c.close()
            return said

        def chat(*a, **k):
            used.append(core._run_state.url)
            return real(*a, **k)
        with mock.patch.object(core, "chat", chat):
            self.assertEqual(ask({"note": NAME}), (200, {"text": self.reply, "note": ""}))
        self.assertEqual(used, [""])
        self.assertEqual(ask({"note": "gone.md"}), (409, {"error": "That note is no longer there."}))
        self.assertEqual(ask({"note": NAME}, Origin="https://example.com")[0], 403)
        with mock.patch.object(service, "tailnet_names", lambda: {"mac"}), mock.patch.object(service, "tailnet_logins", lambda: ["me"]):
            self.assertEqual(ask({"note": NAME}, **{"Host": "mac", "X-Forwarded-For": "100.1.1.1", "Tailscale-User-Login": "me"})[0], 404)


if __name__ == "__main__":
    unittest.main(verbosity=1)

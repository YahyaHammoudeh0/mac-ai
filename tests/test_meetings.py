#!/usr/bin/env python3
"""Tests of what the Meetings window relies on in the assistant service. No model, no network, nothing outside a
temporary folder.

    python3 tests/test_meetings.py
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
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
sys.path[:0] = [str(REPO / "agent"), str(REPO / "agent" / "tools")]
import core  # noqa: E402
import meetings  # noqa: E402
import service  # noqa: E402
import todos  # noqa: E402

core.log = lambda m: None
NOTE = MEETINGS / "2026-12-18 1000 Zoom - Planning.md"
TEXT = """# Planning

Friday 18 December 2026, 10:00 · Zoom · 20 min · audio: `/x/.audio/20261218-100000`

## Action items
- [ ] Me: send Tom the price list
- [x] Speaker 2: book the room
- [ ] Speaker 1 and Tom: check the export
- [ ] Option 2: look at it again

## Open questions
None.
"""


class Window(unittest.TestCase):
    def setUp(self):
        NOTE.write_text(TEXT)

    def test_todos_say_which_line_they_are(self):
        """The window lays them over the lines of the note it has read itself, the ticked ones too."""
        srv = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/todos?all=1", timeout=5) as r:
            got = json.load(r)["todos"]
        lines = TEXT.split("\n")
        self.assertEqual([t["state"] for t in got], ["open", "done", "open", "open"])
        for t in got:
            self.assertIn(t["text"], lines[t["line"]])

    def test_a_voice_without_a_name_is_someone(self):
        self.assertEqual([(t["who"], t["text"]) for t in todos.items(states=tuple(todos.STATES))],
                         [("Me", "send Tom the price list"), ("Speaker 2", "book the room"), ("Speaker 1 and Tom", "check the export"),
                          ("", "Option 2: look at it again")])

    def open(self, running: bool, **kw):
        ran = []
        link = mock.Mock() if running else mock.Mock(side_effect=ConnectionRefusedError)
        with mock.patch.object(meetings.socket, "create_connection", link), \
                mock.patch.object(meetings.subprocess, "run", lambda cmd, **_: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0)):
            return meetings.meetings_open("planning", **kw), ran

    def test_opening_a_meeting(self):
        said, ran = self.open(running=True)
        self.assertIn("Meetings window", said)
        self.assertEqual(ran, [[str(meetings.POST), "app.righthand.openMeetings", NOTE.name]])
        said, ran = self.open(running=False)  # the app is not there: the file, as before
        self.assertEqual((ran, "Meetings window" in said), ([["/usr/bin/open", str(NOTE)]], False))
        self.assertEqual(self.open(running=True, file="reveal")[1], [["/usr/bin/open", "-R", str(NOTE)]])
        self.assertIn("no meeting matches", meetings.meetings_open("elephant"))


if __name__ == "__main__":
    unittest.main()

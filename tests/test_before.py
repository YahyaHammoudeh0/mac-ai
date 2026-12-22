#!/usr/bin/env python3
"""Tests of what is shown before a call (agent/before.py, agent/tools/prepare.py): which people and which past meeting
belong to a calendar entry, and above all when nothing is shown. No model, no network, no calendar: made-up notes and a
stand-in for the app.

    python3 tests/test_before.py
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
MEETINGS = HOME / "Meetings"
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(MEETINGS))
CONF = HOME / ".config" / "righthand"
CONF.mkdir(parents=True)
(CONF / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
MEETINGS.mkdir()
sys.path.insert(0, str(REPO / "agent"))
import before  # noqa: E402
import core  # noqa: E402
import service  # noqa: E402

core.log = lambda m: None


def note(days, title, said, todo=(), decided=(), app="Teams", summary="They went through it. It went well."):
    """A meeting so many days ago. said: who talked."""
    at = time.localtime(time.time() - days * 86400)
    stem = time.strftime("%Y-%m-%d", at) + f" 1000 {app} - {title}"
    (MEETINGS / (stem + ".md")).write_text(
        f"# {title}\n\nSome day · {app} · 20 min\n\n## Summary\n{summary}\n\n## Decisions\n" + ("\n".join(f"- {d}" for d in decided) or "None recorded.")
        + "\n\n## Action items\n" + ("\n".join(f"- [ ] {t}" for t in todo) or "None recorded.") + "\n\n## Open questions\nNone.\n\n---\n\n## Transcript\n\n"
        + "\n\n".join(f"**[00:{n:02d}] {who}:** something" for n, who in enumerate(said)) + "\n", encoding="utf-8")
    return stem + ".md"


class Notes(unittest.TestCase):
    def setUp(self):
        for f in MEETINGS.glob("*.md"):
            f.unlink()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(before, "_from_people", lambda name: (False, None)).start()  # as without people.py; see Together

    def note_of(self, title="", people=()):
        got = before.find(title, people)
        return got and got["last"] and got["last"]["note"]


class WithOnePerson(Notes):
    def setUp(self):
        super().setUp()
        self.old = note(9, "Printing costs", ["Me", "Tom Berg"], ["Me: ask for a second offer", "Tom: find the old invoice"])
        self.last = note(2, "Launch plan", ["Me", "Tom Berg", "Priya Nair"],
                         ["Me: send the price list (by Thursday)", "Tom: check why the export drops the last row", "Priya: share the numbers"],
                         ["The launch moves to **Sunday**.", "No new pages before that."])
        note(1, "Website review", ["Me", "Priya Nair"], ["Me: tell Tom about the new header", "Me: book the demo room"])

    def test_the_card(self):
        got = before.find("Weekly with Tom", ["Tom Berg", "Ingrid Moe"])
        self.assertEqual((got["who"], got["how"], got["last"]["note"], got["title"]), ("Tom Berg", "Last spoke", self.last, "Weekly with Tom"))
        self.assertEqual(got["decided"], ["The launch moves to Sunday.", "No new pages before that."])
        # what names him, and what was taken on in a call with him alone; not what may have been promised to Priya
        self.assertEqual(got["mine"], ["Tell Tom about the new header", "Ask for a second offer"])
        self.assertEqual(got["theirs"], ["Check why the export drops the last row", "Find the old invoice"])

    def test_however_the_name_is_written(self):
        for people in (["Berg, Tom"], ["Tom Berg (Guest)"], ["tom.berg@example.com"], ["TOM BERG"], ["Tom"], ["Tom Berg", "ingrid.moe@example.com"]):
            self.assertEqual(self.note_of("Weekly", people), self.last, people)
        for title in ("Tom Berg: pricing", "Tom / Ingrid", "1:1 Tom <> Ingrid", "Call with Tom", "Printing, with Tom", "tom berg"):
            self.assertEqual(self.note_of(title), self.last, title)

    def test_another_person_is_nobody_known(self):
        for people in (["Tom Hale"], ["Leo Costa"], ["sales@example.com"], ["tberg@example.com"]):
            self.assertIsNone(before.find("Weekly", people), people)
        for title in ("Gift for Tom", "Tom's birthday", "Tomorrow", "Interview with Tom", "Tom and Leo: budget", "Weekly", "", "Lunch", "Focus time"):
            self.assertIsNone(before.find(title), title)

    def test_two_with_one_first_name(self):
        note(5, "Hiring", ["Me", "Tom Hale"], ["Tom: write the advert"])
        self.assertIsNone(before.find("Call with Tom"))
        got = before.find("Weekly", ["Tom Berg"])
        self.assertEqual(got["last"]["note"], self.last)
        self.assertEqual(got["theirs"], [])  # "Tom: check the export" could be either of them now
        self.assertNotIn("Tell Tom about the new header", got["mine"])
        with self.assertRaisesRegex(RuntimeError, "Tom Berg, Tom Hale"):
            before.prepare("Tom")

    def test_known_by_first_name_only(self):
        self.old = note(0, "Lisbon", ["Me", "Leo"])
        got = before.find("Weekly", ["Leo Costa"])
        self.assertEqual((got["who"], got["last"]["note"]), ("Leo Costa", self.old))

    def test_who_never_talked_under_that_name(self):
        came_up = note(3, "Holiday plans", ["Me", "Others"], ["Leo: say when he is away"])
        got = before.find("Leo / Ingrid")
        self.assertEqual((got["how"], got["last"]["note"], got["theirs"]), ("Last came up", came_up, ["Say when he is away"]))

    def test_tomorrow_was_another_day_then(self):
        t = {"who": "Tom", "text": "check the **export**", "day": "2026-12-18"}   # a Friday
        for due, said in (("tomorrow", " (Saturday 19 December)"), ("today", " (Friday 18 December)"), ("Monday", " (Monday 21 December)"),
                          ("Friday", " (Friday 25 December)"), ("next week", ""), ("end of day", ""), ("24 December", " (24 December)"),
                          ("Thursday 24 Dec", " (Thursday 24 Dec)"), ("24/12/2026", " (24/12/2026)"), ("", "")):
            self.assertEqual(before._line({**t, "due": due}), "Check the export" + said, due)
        self.assertEqual(before._line({**t, "due": "tomorrow", "day": "2026-13-45"}, whose=True), "Tom: Check the export")

    def test_done_and_long_ago_are_left_out(self):
        f = MEETINGS / self.old
        f.write_text(f.read_text().replace("- [ ] Me: ask", "- [x] Me: ask"))
        note(200, "Old things", ["Me", "Tom Berg"], ["Me: something forgotten", "Tom: something else"])
        got = before.find("", ["Tom Berg"])
        self.assertEqual(got["mine"], ["Tell Tom about the new header"])
        self.assertNotIn("Something else", got["theirs"])

    def test_words_that_are_names_too(self):
        note(3, "Garden", ["Me", "May Lind"])
        self.assertIsNone(before.find("May planning"))
        self.assertEqual(before.find("Call with May")["who"], "May Lind")


class WithSeveral(Notes):
    def setUp(self):
        super().setUp()
        self.round = note(7, "Export and speed", ["Me", "Tom Berg", "Priya Nair", "Leo Costa"], ["Tom: test the export", "Me: ask the bank", "Book a room"])
        note(3, "Holiday plans", ["Me", "Tom Berg"])
        note(2, "Hiring", ["Me", "Priya Nair", "Anna Vik", "Max Lund", "Ola Dahl", "Tom Berg"])

    def test_the_same_round(self):
        got = before.find("Team weekly", ["Tom Berg", "Priya Nair", "Leo Costa"])
        self.assertEqual((got["who"], got["how"], got["last"]["note"]), ("Tom Berg, Priya Nair and Leo Costa", "Last time", self.round))
        self.assertEqual((got["mine"], got["theirs"]), (["Ask the bank"], ["Tom: Test the export"]))
        self.assertEqual(before.find("Weekly", ["Tom Berg", "Priya Nair", "Leo Costa", "A B"])["who"], "Tom Berg, Priya Nair and 2 others")

    def test_not_a_round_that_only_shares_some(self):
        self.assertIsNone(self.note_of("All hands", ["Tom Berg", "Priya Nair"] + [f"Person {x}" for x in "ABCDEF"]))
        self.assertIsNone(self.note_of("Weekly", ["Leo Costa", "Anna Vik"]))

    def test_one_known_in_a_small_round(self):
        got = before.find("Lisbon", ["Leo Costa", "Sofia Reis"])
        self.assertEqual((got["who"], got["last"]["note"]), ("Leo Costa", self.round))
        self.assertIsNone(before.find("Lisbon", ["Leo Costa", "Sofia Reis", "Rui Reis", "Ana Reis"]))


class ByTitle(Notes):
    def test_every_telling_word_and_two_of_them(self):
        old = note(20, "Launch plan", ["Me", "Others"])
        last = note(4, "Launch plan and printing", ["Me", "Others"], ["Me: write the text", "Tom: order paper"], ["Paper, not card."])
        got = before.find("Launch plan (weekly)")
        self.assertEqual((got["who"], got["people"], got["last"]["note"]), ("", [], last))
        self.assertEqual((got["decided"], got["mine"], got["theirs"]), (["Paper, not card."], ["Write the text"], ["Tom: Order paper"]))
        self.assertEqual(self.note_of("Weekly: launch plan", ["Leo Costa"]), last)  # nobody there is named, so it may have been him
        for title in ("Launch", "Plan", "Weekly review", "Launch plan for Acme", "Status update", "Team meeting"):
            self.assertIsNone(before.find(title), title)
        self.assertNotEqual(old, last)

    def test_not_when_other_people_were_talking(self):
        note(4, "Launch plan", ["Me", "Tom Berg", "Priya Nair"])
        self.assertIsNone(before.find("Launch plan", ["Leo Costa"]))
        older = note(9, "Launch plan", ["Me", "Leo Costa", "Tom Berg"])
        self.assertEqual(self.note_of("Launch plan", ["Leo Costa", "Tom Berg"]), note(4, "Launch plan", ["Me", "Tom Berg", "Priya Nair"]))
        self.assertEqual(self.note_of("Launch plan", ["Leo Costa", "Sofia Reis"]), older)

    def test_summary_where_nothing_was_decided(self):
        note(4, "Launch plan", ["Me", "Others"], summary="One. " + "Two is a longer sentence. " * 20)
        got = before.find("Launch plan")
        self.assertEqual(got["decided"], [])
        self.assertTrue(got["summary"].startswith("One. Two") and len(got["summary"]) <= 260, got["summary"])

    def test_notes_of_any_shape(self):
        (MEETINGS / "empty.md").write_text("")
        (MEETINGS / "ideas.md").write_bytes(b"# Launch plan ideas\n\xff\xfe\n**[xx] ** nothing\n")
        (MEETINGS / "2026-13-45 9999 Zoom - Launch plan.md").write_text("no date like that")
        self.assertIsNone(before.find("Launch plan"))
        cut = note(3, "Launch plan", [])
        (MEETINGS / cut).write_bytes(b"\xff\xfe not much is left of it\n## Decisions\n- One thing\n**[xx] ** nothing\n")
        self.assertEqual(before.find("Launch plan")["decided"], ["One thing"])

    def test_arabic(self):
        last = note(1, "خطة الإطلاق الجديدة", ["Me", "Others"], decided=["الإطلاق يوم الأحد."])
        self.assertEqual(self.note_of("خطة الإطلاق"), last)


class Together(Notes):
    """With agent/people.py, which another part of Righthand brings."""

    def setUp(self):
        super().setUp()
        mock.patch.stopall()
        note(5, "Printing costs", ["Me", "Tom Berg"], ["Me: from the note"], ["Paper, not card."])

    def test_its_answer_is_used(self):
        about = {"name": "Tom Berg", "calls": [{"note": str(next(MEETINGS.glob("*.md"))), "title": "x", "at": 0, "summary": ""}],
                 "mine": ["send the price list"], "theirs": ["check the export"]}
        with mock.patch.dict(sys.modules, people=types.SimpleNamespace(about=lambda name: about if name == "Tom Berg" else None)):
            got = before.find("Weekly", ["Tom Berg"])
        self.assertEqual((got["mine"], got["theirs"], got["decided"]), (["Send the price list"], ["Check the export"], ["Paper, not card."]))

    def test_without_it_or_when_it_fails(self):
        def broken(name):
            raise KeyError(name)
        for people in (None, types.SimpleNamespace(about=broken)):
            with mock.patch.dict(sys.modules, people=people):
                self.assertEqual(before.find("Weekly", ["Tom Berg"])["mine"], ["From the note"])

    def test_it_is_believed_when_it_does_not_know(self):
        with mock.patch.dict(sys.modules, people=types.SimpleNamespace(about=lambda name: None)):
            self.assertIsNone(before.find("Weekly", ["Tom Berg"]))

    @unittest.skipUnless((REPO / "agent" / "people.py").exists(), "people.py is not here")
    def test_the_real_one(self):
        last = note(1, "Launch plan", ["Me", "Tom Berg", "Priya Nair"], ["Me: send Tom the price list (tomorrow)", "Tom: check the export", "Me: book a room"])
        today = time.localtime()
        for title, people in (("Weekly", ["Berg, Tom"]), ("Weekly", ["tom.berg@example.com"]), ("Call with Tom", [])):
            got = before.find(title, people)
            self.assertEqual((got["who"], got["how"], got["last"]["note"], got["mine"], got["theirs"]),
                             ("Tom Berg", "Last spoke", last, [f"Send Tom the price list ({time.strftime('%A', today)} {today.tm_mday} {time.strftime('%B', today)})", "From the note"], ["Check the export"]), title)
        note(0, "Holiday", ["Me", "Others"], ["Leo: say when he is away"])
        self.assertEqual(before.find("Leo / Ingrid")["how"], "Last came up")
        note(3, "Hiring", ["Me", "Tom Hale"])
        self.assertIsNone(before.find("Call with Tom"))
        with self.assertRaisesRegex(RuntimeError, "Tom Berg, Tom Hale"):
            before.prepare("Tom")


class App(BaseHTTPRequestHandler):
    """Stands in for Righthand.app: says what the test put in `says`."""
    says, asked = (200, {}), []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        App.asked.append((self.path, body, self.headers["Authorization"]))
        out = json.dumps(App.says[1]).encode()
        self.send_response(App.says[0])
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Calendar(Notes):
    @classmethod
    def setUpClass(cls):
        cls.app = HTTPServer(("127.0.0.1", 0), App)
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        (CONF / "hands-token").write_text("t" * 40)

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        (CONF / "hands-token").unlink()

    def setUp(self):
        super().setUp()
        mock.patch.object(before, "HANDS_URL", f"http://127.0.0.1:{self.app.server_port}").start()
        mock.patch.dict(core.NOTICE, emit=lambda ev: None).start()   # he has just asked, and is waiting for the answer
        App.asked.clear()
        soon = time.time() + 600
        self.day = [{"title": "Dentist", "start": soon, "end": soon + 1800, "people": []},
                    {"title": "Weekly", "start": soon + 3600, "end": soon + 5400, "people": ["Tom Berg", "Ingrid Moe"], "calendar": "Work"},
                    {"title": "Over", "start": soon - 9000, "end": soon - 7200, "people": ["Tom Berg"]},
                    {"title": "Holiday", "start": soon - 9000, "end": soon + 80000, "people": [], "all_day": True}]
        App.says = (200, {"events": self.day})
        note(2, "Launch plan", ["Me", "Tom Berg"], ["Me: send the price list"])

    def test_as_text(self):
        got = before.calendar_text()
        self.assertRegex(got, r"(?m)^\w+ \d\d:\d\d-\d\d:\d\d: Weekly, with Tom Berg \[Work\]$")
        self.assertIn("Today all day: Holiday", got)
        self.assertEqual(App.asked, [("/calendar", {"ask": True}, "Bearer " + "t" * 40)])

    def test_macos_only_asks_him_while_he_is_there(self):
        """A routine that briefs him every morning runs without anyone to answer macOS's question."""
        with mock.patch.dict(core.NOTICE, emit=None):
            before.calendar_text()
            before.prepare("")
        self.assertEqual([body for _, body, _ in App.asked], [{"ask": False}] * 2)

    def test_the_next_call(self):
        got = before.prepare("")
        self.assertIn("nothing in the notes about them:\n- ", got)
        self.assertRegex(got, r"The next one with something in the notes: \w+ [\d:-]+: Weekly, with Tom Berg")
        self.assertIn("Ingrid promised, and it is not ticked off:\n- Send the price list", got)
        self.assertNotIn("Over", got)
        self.assertNotIn("Holiday", got)

    def test_not_allowed_is_said(self):
        App.says = (409, {"error": "Righthand may not see your calendars."})
        with self.assertRaisesRegex(RuntimeError, "may not see"):
            before.calendar_text()
        self.assertIsNotNone(before.find("Weekly", ["Tom Berg"]))  # the notes need no calendar

    def test_an_app_that_cannot_tell(self):
        """An app from before this, or none: the brief asks Calendar as it always did."""
        said = core.Tool("skill_calendar_today", "x", "", {}, [], lambda: "22/12/2026 10:00 - Design review")
        with mock.patch.dict(core.TOOLS, skill_calendar_today=said):
            App.says = (404, {"error": "not found"})
            self.assertIn("Design review", before.calendar_text())
            with mock.patch.object(before, "HANDS_URL", "http://127.0.0.1:9"):
                self.assertIn("Design review", before.calendar_text())
                with self.assertRaisesRegex(RuntimeError, "not answering"):
                    before.prepare("")


class AskedInWords(Notes):
    def test_with_a_name(self):
        name = note(1, "Launch plan", ["Me", "Tom Berg"], ["Me: send the price list", "Tom: check the export"], ["Sunday it is."])
        for who in ("Tom", "tom berg", "the call with Tom", "launch plan"):
            got = before.prepare(who)
            for part in (f"yesterday at 10:00, \"Launch plan\" (its note: {name[:-3]})", "- Sunday it is.", "- Send the price list"):
                self.assertIn(part, got, who)
        self.assertRegex(before.prepare("Tom"), r"^Tom Berg\nLast spoke: ")
        self.assertIn("Nothing in the meeting notes", before.prepare("Leo"))

    def test_as_a_tool(self):
        with mock.patch.object(core, "_wanted", lambda f: f.stem == "prepare"):
            core.load_tools()
        self.assertFalse(core.TOOLS["call_prepare"].action)
        import connections
        in_a_call = {t.name for t in core.offered(list(connections.COPILOT_SOURCES), False)}   # nothing there may bring up macOS's question
        self.assertNotIn("call_prepare", in_a_call)
        self.assertIn("Nothing in the meeting notes", core.call_tool("call_prepare", {"who": "Leo"}))


class Route(Notes):
    """POST /before: for the app on this Mac, and nobody else."""
    def setUp(self):
        super().setUp()
        self.server = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, body, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/before", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **headers})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)["card"]

    def test_it(self):
        last = note(1, "Launch plan", ["Me", "Tom Berg"])
        self.assertEqual(self.ask({"title": "Weekly", "people": ["Tom Berg"]})["last"]["note"], last)
        self.assertIsNone(self.ask({"title": "Weekly", "people": []}))
        self.assertIsNone(self.ask({}))
        with mock.patch.object(service, "tailnet_names", lambda: {"mac"}), mock.patch.object(service, "tailnet_logins", lambda: ["ingrid"]):
            for headers in ({"Origin": "https://example.com"}, {"X-Forwarded-For": "100.64.0.9"},
                            {"X-Forwarded-For": "100.64.0.9", "X-Forwarded-Host": "mac", "Tailscale-User-Login": "ingrid"}):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    self.ask({"title": "Weekly", "people": ["Tom Berg"]}, **headers)
                self.assertIn(e.exception.code, (403, 404))


if __name__ == "__main__":
    unittest.main(verbosity=1)

#!/usr/bin/env python3
"""Tests of who is who in the meeting notes, and of what was promised to whom (agent/people.py). No model, no network,
nothing outside a temporary folder.

    python3 tests/test_people.py
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
MEETINGS = HOME / "Meetings"
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(MEETINGS))
CONF = HOME / ".config" / "righthand"
CONF.mkdir(parents=True)
MEETINGS.mkdir()
sys.path[:0] = [str(REPO / "agent"), str(REPO / "agent" / "tools")]
import core  # noqa: E402
import people  # noqa: E402
import people_tools  # noqa: E402
import service  # noqa: E402
import todos  # noqa: E402

core.log = lambda m: None


def note(day: int, title: str, voices, todo=(), decided=(), summary="A short call.") -> Path:
    path = MEETINGS / f"2026-12-{day:02d} 1000 Zoom - {title}.md"
    path.write_text("\n".join([
        f"# {title}", "", f"Friday {day} December 2026, 10:00 · Zoom · 20 min · audio: `/x/.audio/202612{day:02d}-100000`", "",
        "## Summary", summary, "", "## Decisions", *([f"- {d}" for d in decided] or ["None recorded."]), "",
        "## Action items", *([t if t.startswith("- [") else f"- [ ] {t}" for t in todo] or ["None recorded."]), "",
        "## Open questions", "None.", "", "---", "", "## Transcript", "",
        "\n\n".join(f"**[00:{i:02d}] {who}:** Good morning." for i, who in enumerate(voices, 1)), ""]), "utf-8")
    return path


class Case(unittest.TestCase):
    owner = "Leo"

    def setUp(self):
        for f in MEETINGS.glob("*"):
            f.unlink()
        people.FILE.unlink(missing_ok=True)
        (CONF / "config.json").write_text(json.dumps({"owner": self.owner}))

    def names(self) -> list:
        return [p["name"] for p in people.everybody()]


class WhoIsWho(Case):
    def test_another_tom_is_nobody_the_notes_know(self):
        """Tom Berg, Tom Hansen and a plain Tom are in the notes. Tom Hale is none of them, and gets nobody's promises."""
        note(1, "Launch", ["Me", "Tom Berg"])
        note(2, "Printing", ["Me", "Tom Hansen"])
        note(3, "Salary", ["Me", "Tom"], todo=["Me: raise Tom's salary offer"])
        self.assertIsNone(people.about("Tom Hale"))
        self.assertEqual(people.about("Tom Berg")["name"], "Tom Berg")

    def test_taking_a_name_apart_on_somebodys_page(self):
        note(1, "Launch", ["Me", "Tom Berg", "Tom"])
        note(2, "Printing", ["Me", "Tom Hansen"])
        try:
            people.part("Tom", "Tom Hansen")
        except RuntimeError:
            pass  # his entry is not written that way: nothing is done to the other's
        self.assertIn("Tom Berg", self.names())
        self.assertIn("Tom Hansen", self.names())

    def test_one_person_several_spellings(self):
        note(1, "A", ["Me", "Tom Berg"])
        note(2, "B", ["Me", "Berg, Tom"])
        note(3, "C", ["Me", "TOM BERG (Guest)"])
        note(4, "D", ["Me", "Tom"])
        note(5, "E", ["Me", "Tom B."])
        self.assertEqual(self.names(), ["Tom Berg"])
        for asked in ("Tom", "tom berg", "Berg, Tom", "Tom B", "tom.berg@example.org"):
            self.assertEqual(len(people.about(asked)["calls"]), 5, asked)

    def test_a_first_name_of_two_people_is_neither(self):
        note(1, "A", ["Me", "Tom Berg"])
        note(2, "B", ["Me", "Tom Hansen"])
        note(3, "C", ["Me", "Tom"])
        self.assertEqual(sorted(self.names()), ["Tom", "Tom Berg", "Tom Hansen"])
        self.assertEqual(people.find("Tom")[0]["maybe"], ["Tom Berg", "Tom Hansen"])
        (MEETINGS / "2026-12-03 1000 Zoom - C.md").unlink()
        self.assertIsNone(people.about("Tom"))                              # could be either: no answer rather than a wrong one
        self.assertEqual(len(people.find("Tom")), 2)

    def test_in_one_note_a_first_name_is_whoever_speaks_there(self):
        note(1, "A", ["Me", "Tom Berg", "Priya"], ["Tom: check the export", "Me: send Tom the list"])
        note(2, "B", ["Me", "Tom Hansen", "Priya"], ["Tom: book the room"])
        self.assertEqual(sorted(self.names()), ["Priya", "Tom Berg", "Tom Hansen"])
        self.assertEqual(people.about("Tom Berg")["theirs"], ["check the export"])
        self.assertEqual(people.about("Tom Berg")["mine"], ["send Tom the list"])
        self.assertEqual(people.about("Tom Hansen")["theirs"], ["book the room"])

    def test_two_voices_of_one_call_are_two_people(self):
        note(1, "A", ["Me", "Tom", "Tom Berg"])
        self.assertEqual(sorted(self.names()), ["Tom", "Tom Berg"])

    def test_nobody(self):
        note(1, "A", ["Me", "Speaker 1", "Speaker 2", "Others", "Unknown"],
             ["They: call back", "The team: write it down", "Speaker 1: look", "Others: wait", "Design team: draw", "Everyone: read it"])
        self.assertEqual(self.names(), [])

    def test_himself(self):
        note(1, "A", ["Me", "Leo", "Priya"], ["Leo: write it down", "Leo Costa: call Priya", "Me and Priya: test it", "I: look"])
        self.assertEqual(self.names(), ["Priya"])
        self.assertIsNone(people.about("Me"))
        self.assertEqual(people.about("Priya")["mine"], ["write it down", "call Priya", "test it", "look"])  # only the two of them

    def test_somebody_else_with_his_name(self):
        """His own voice is always "Me": who speaks as Leo Hansen is another Leo."""
        note(1, "A", ["Me", "Leo Hansen", "Priya"], ["Leo Hansen: book the room"])
        self.assertEqual(sorted(self.names()), ["Leo Hansen", "Priya"])
        self.assertEqual(people.about("Leo Hansen")["theirs"], ["book the room"])

    def test_two_owners_and_a_last_name_first(self):
        note(1, "A", ["Me", "Tom Berg", "Priya", "Ingrid"], ["Berg, Tom: one", "Priya, Ingrid: two", "Priya & Tom: three"])
        self.assertEqual(sorted(self.names()), ["Ingrid", "Priya", "Tom Berg"])
        self.assertEqual(people.about("Tom")["theirs"], ["one", "three"])
        self.assertEqual(people.about("Ingrid")["theirs"], ["two"])

    def test_only_named_is_no_call(self):
        note(1, "A", ["Me", "Others"], ["Ingrid: send the files"])
        p = people.everybody()[0]
        self.assertEqual((p["name"], p["calls"], len(p["named"])), ("Ingrid", [], 1))
        self.assertEqual(people.about("Ingrid"), {"name": "Ingrid", "calls": [], "mine": [], "theirs": ["send the files"]})
        note(1, "A", ["Me", "Others"], ["- [-] Marketing: this is no to-do"])
        self.assertEqual(self.names(), [])

    def test_alphabets_stay_apart_until_joined(self):
        note(1, "A", ["Me", "Tom Berg"])
        path = note(2, "B", ["Me", "توم", "Priya"], ["توم: ابعت الملف", "Me: إرسال القائمة إلى توم"])
        before = path.read_bytes()
        self.assertEqual(sorted(self.names()), ["Priya", "Tom Berg", "توم"])
        self.assertEqual(people.about("توم")["theirs"], ["ابعت الملف"])
        self.assertEqual(people.about("توم")["mine"], ["إرسال القائمة إلى توم"])
        self.assertEqual(people.join("توم", "Tom Berg"), "Tom Berg")
        self.assertEqual(sorted(self.names()), ["Priya", "Tom Berg"])
        self.assertEqual(len(people.about("توم")["calls"]), 2)
        self.assertEqual(people.find("Tom")[0]["also"], ["توم"])
        self.assertEqual(path.read_bytes(), before)                          # never by changing a note
        self.assertEqual(people.FILE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(people.part("توم"), "Tom Berg")
        self.assertEqual(sorted(self.names()), ["Priya", "Tom Berg", "توم"])

    def test_arabic_written_loosely(self):
        note(1, "A", ["Me", "أحمد"])
        note(2, "B", ["Me", "احمد"])
        self.assertEqual(len(self.names()), 1)


class HisWord(Case):
    def test_taken_apart_stays_apart(self):
        note(1, "A", ["Me", "Tom Berg"])
        note(2, "B", ["Me", "Tom"])
        self.assertEqual(self.names(), ["Tom Berg"])
        self.assertEqual(people.part("Tom"), "Tom Berg")
        self.assertEqual(sorted(self.names()), ["Tom", "Tom Berg"])
        self.assertEqual(people.find("Tom")[0]["maybe"], [])                 # he has said so: not asked again
        note(3, "C", ["Me", "Tom B."])
        self.assertEqual([(p["name"], len(p["calls"])) for p in people.everybody()], [("Tom Berg", 2), ("Tom", 1)])
        note(4, "D", ["Me", "Priya", "Ingrid"], ["Me: send Tom the list", "Tom: look at it"])
        self.assertEqual([[t["text"] for t in people.find(w)[0]["mine"] + people.find(w)[0]["rest"]] for w in ("Tom", "Tom Berg")],
                         [["send Tom the list", "look at it"], []])
        (MEETINGS / "2026-12-04 1000 Zoom - D.md").unlink()
        people.join("Tom", "Tom Berg")                                       # and he may change his mind
        self.assertEqual(self.names(), ["Tom Berg"])

    def test_the_rest_holds_together(self):
        """Two spellings that were one person through a third stay one when the third is taken out."""
        for day, other in enumerate(("Priya", "Pria"), 10):  # the first one goes with Priya Nair by itself
            self.setUp()
            note(1, "A", ["Me", "Priya Nair"])
            note(2, "B", ["Me", "بريا"])
            note(day, "C", ["Me", other])
            people.join("بريا", "Priya Nair")
            if other == "Pria":
                people.join("Pria", "Priya Nair")
            self.assertEqual(self.names(), ["Priya Nair"])
            people.part("Priya Nair")
            self.assertEqual(sorted(len(p["calls"]) for p in people.everybody()), [1, 2], other)

    def test_a_name_that_is_his_own(self):
        note(1, "A", ["Me", "Priya", "Ingrid"], ["ليو: write to Priya", "Lio: call Ingrid"])
        self.assertEqual(sorted(self.names()), ["Ingrid", "Lio", "Priya"])
        self.assertEqual(people.join("Lio", "Me"), "Me")
        self.assertEqual(sorted(self.names()), ["Ingrid", "Priya"])
        self.assertEqual(people.about("Ingrid")["mine"], ["call Ingrid"])
        self.assertEqual(people.for_window()["me"], ["Lio"])
        people.part("Lio")
        self.assertEqual(sorted(self.names()), ["Ingrid", "Lio", "Priya"])

    def test_refusals(self):
        note(1, "A", ["Me", "Tom Berg", "Priya"])
        for wrong in (lambda: people.join("Tom", "Nobody Known"), lambda: people.join("Tom", "Tom Berg"), lambda: people.part("Tom Berg")):
            with self.assertRaises(RuntimeError):
                wrong()
        self.assertFalse(people.FILE.exists())

    def test_a_broken_file_is_not_written_over(self):
        note(1, "A", ["Me", "Tom Berg", "Priya"])
        for broken in ("{not json", "[1, 2]", '{"same": 3}'):
            people.FILE.write_text(broken)
            self.assertEqual(sorted(self.names()), ["Priya", "Tom Berg"])     # the notes are still shown
            self.assertIn("cannot be read", people.for_window()["error"])
            with self.assertRaises(RuntimeError):
                people.join("Tom Berg", "Priya")
            self.assertEqual(people.FILE.read_text(), broken)


class Promises(Case):
    """Right rather than complete: what is not clear is among the rest."""

    def group(self, *todo) -> None:
        note(1, "A", ["Me", "Tom Berg", "Priya Nair", "Ingrid"], todo)

    def side(self, todo: str, who: str = "Tom") -> str:
        self.group(todo)
        p = people.find(who)[0]
        return next((w for w in ("mine", "theirs", "rest") if p[w]), "")

    def test_he_owes_them(self):
        for text in ("Send Tom the price list", "Send the price list to Tom", "Share the numbers with Tom Berg", "Get back to Tom about the export",
                     "Call Tom", "Reply to Tom by Friday", "Find the file and send it to Tom", "Let Tom know when it is done",
                     "Send Priya and Tom the slides", "Send the slides to Ingrid, Priya and Tom", "Prepare the draft for Tom to review",
                     "Send Tom PDF copies", "Email Tom’s team and call Tom", "send Tom the list", "To send Tom the list"):
            self.assertEqual(self.side(f"Me: {text}"), "mine", text)
        self.assertEqual(self.side("Me and Tom: test the export"), "mine")

    def test_naming_them_is_not_promising_them(self):
        for text in ("Ask Priya about Tom's numbers", "Ask Tom for the numbers", "Send Priya Tom's numbers", "Wait for Tom to finish",
                     "Forward the email Tom wrote", "Remind Priya to send it to Tom", "Check Tom's export", "Talk to Tom about the budget",
                     "Tell Priya to talk to Tom", "Find a replacement for Tom", "Send a reminder and wait for Tom", "Ask Priya to check it and send it to Tom", "Move the launch before Tom leaves", "Ask Priya and call Tom's office"):
            self.assertEqual(self.side(f"Me: {text}"), "rest", text)

    def test_somebody_else(self):
        for text in ("Send Tom Hansen the list", "Mark the tasks as done", "Book the room", "Send it on Monday"):
            self.assertEqual(self.side(f"Me: {text}"), "", text)
        note(2, "B", ["Me", "Mark", "May"], ["Me: Mark the tasks as done", "Me: Move the launch to May", "Me: Send the plan to May"])
        self.assertEqual([people.find(w)[0][side] for w in ("Mark", "May") for side in ("mine", "rest")], [[], [], [], []])

    def test_they_owe_him(self):
        for text in ("check the export", "send me the contract", "Send Leo the contract", "book a room for Thursday", "Move it to January"):
            self.assertEqual(self.side(f"Tom: {text}"), "theirs", text)
        for text in ("send Priya the contract", "Send the contract to Priya", "send Sara the contract", "Send the contract to Sara Lund"):
            self.assertEqual(self.side(f"Tom: {text}"), "rest", text)
        self.assertEqual(self.side("Priya: send Tom the numbers"), "rest")
        self.assertEqual(self.side("Tom: send Priya and me the numbers"), "theirs")

    def test_who_was_not_there_has_promised_nothing(self):
        note(1, "A", ["Me", "Tom Berg"], ["Priya: share the numbers", "Me: send Priya the plan"])
        p = people.find("Priya")[0]
        self.assertEqual([[t["text"] for t in p[w]] for w in ("mine", "theirs", "rest")], [["send Priya the plan"], [], ["share the numbers"]])
        note(1, "A", ["Me", "Tom Berg", "Others"], ["Priya: share the numbers"])  # one voice has no name: it may be Priya's
        self.assertEqual(people.about("Priya")["theirs"], ["share the numbers"])

    def test_a_call_of_two(self):
        """What is taken on there is taken on towards the other one, whatever it says."""
        note(1, "A", ["Me", "Tom Berg"], ["Me: book the room", "Tom: send Priya the numbers", "They: call the bank", "- [x] Me: write it down"])
        got = people.about("Tom")
        self.assertEqual((got["mine"], got["theirs"]), (["book the room"], ["send Priya the numbers", "call the bank"]))
        note(1, "A", ["Me", "Tom Berg", "Others"], ["Me: book the room"])    # somebody else was there too
        self.assertEqual(people.about("Tom")["mine"], [])

    def test_only_open_ones_and_with_their_date(self):
        self.group("- [x] Me: Send Tom the draft", "- [-] Me: Send Tom the old draft", "Me: Send Tom the price list (by Thursday)")
        self.assertEqual(people.about("Tom")["mine"], ["Send Tom the price list (Thursday)"])
        todos.mark(people.find("Tom")[0]["mine"][2]["id"], "done")
        self.assertEqual(people.about("Tom")["mine"], [])


class Told(Case):
    def test_calls_newest_first(self):
        note(1, "First", ["Me", "Tom Berg"], decided=["One"])
        last = note(9, "Last", ["Me", "Tom"], decided=["Two", "Three"], summary="What was said.\nAnd more.")
        got = people.about("Tom Berg")["calls"]
        self.assertEqual([c["title"] for c in got], ["Last", "First"])
        self.assertEqual(got[0], {"note": str(last), "title": "Last", "at": "2026-12-09T10:00", "summary": "What was said. And more."})
        shown = people.for_window("Tom")
        self.assertEqual([d["text"] for d in shown["decisions"]], ["Two", "Three", "One"])
        lines = last.read_text().split("\n")
        self.assertEqual([lines[d["line"]] for d in shown["decisions"][:2]], ["- Two", "- Three"])
        self.assertEqual(shown["calls"][0]["minutes"], 20)

    def test_a_changed_note_is_read_again(self):
        note(1, "First", ["Me", "Speaker 1"])
        self.assertEqual(self.names(), [])
        todos.name_speaker("2026-12-01 1000 Zoom - First.md", "Speaker 1", "Priya Nair")
        self.assertEqual(self.names(), ["Priya Nair"])

    def test_notes_by_hand(self):
        (MEETINGS / "ideas.md").write_text("---\ntags: [x]\n---\n# Ideas\n\n## Transcript\n[1:02:05] Priya: One more thing\nnot in the usual form\n")
        (MEETINGS / "2026-11-03 Offsite.md").write_bytes(b"Some words, \xff\xfe and nothing else.\r\n")
        (MEETINGS / "empty.md").write_text("")
        self.assertEqual(self.names(), ["Priya"])
        self.assertEqual(people.about("Priya")["calls"][0]["title"], "Ideas")

    def test_tool(self):
        ask = people_tools.people_about
        self.assertIn("No meeting note names anybody", ask())
        note(9, "Prices", ["Me", "Tom Berg", "Priya Nair"], ["Me: Send Tom the price list (Thursday)", "Tom: check the export", "Me: Ask Priya about Tom's laptop"],
             ["The list goes on the home page"])
        said = ask("Tom")
        for part in ("Tom Berg", "Wednesday 9 December 2026, 10:00", "Prices", "Leo owes Tom Berg", "Send Tom the price list (due: Thursday)",
                     "Tom Berg owes Leo", "check the export", "Ask Priya about Tom's laptop", "The list goes on the home page"):
            self.assertIn(part, said)
        self.assertLess(said.index("price list"), said.index("Tom's laptop"))
        self.assertIn("Nothing open", ask("Priya"))
        everybody = ask()
        self.assertIn("Tom Berg", everybody)
        self.assertIn("Priya Nair", everybody)
        note(10, "B", ["Me", "Tom Hansen"])
        self.assertRegex(ask("Tom"), "(?s)Tom Berg.*Tom Hansen|Tom Hansen.*Tom Berg")
        self.assertIn("Priya Nair", ask("Prya"))                             # offered, not taken for it
        self.assertNotIn("Decided", ask("Prya"))

    def test_window_and_who_may_ask(self):
        note(1, "A", ["Me", "Tom Berg"])
        note(2, "B", ["Me", "توم"])
        srv = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def http(path, body=None, **headers):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", data=None if body is None else json.dumps(body).encode(), headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)
        self.assertEqual([p["name"] for p in http("/people")[1]["people"]], ["توم", "Tom Berg"])
        self.assertEqual(http("/people?name=Tom%20Berg")[1]["calls"][0]["title"], "A")
        self.assertIn("Nobody is called Priya", http("/people?name=Priya")[1]["error"])
        self.assertEqual(http("/people", {"join": ["توم", "Tom Berg"]}), (200, {"name": "Tom Berg"}))
        self.assertEqual(http("/people")[1]["people"][0]["also"], ["توم"])
        self.assertEqual(http("/people", {"part": "توم"}), (200, {"name": "Tom Berg"}))
        self.assertEqual(http("/people", {"join": ["توم", "Priya"]})[0], 409)
        self.assertEqual(http("/people", Origin="https://example.org")[0], 403)
        service._tailnet_names.add("mac.example.ts.net")
        service._tailnet_login.append("leo@example.org")
        phone = {"X-Forwarded-For": "100.64.0.9", "X-Forwarded-Host": "mac.example.ts.net", "Tailscale-User-Login": "leo@example.org"}
        self.assertEqual(http("/todos", **phone)[0], 200)                     # his phone may see the to-dos
        self.assertEqual(http("/people", **phone)[0], 404)                    # this is for the Mac alone
        self.assertEqual(http("/people", {"part": "توم"}, **phone)[0], 404)


if __name__ == "__main__":
    unittest.main()

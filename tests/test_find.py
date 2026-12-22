#!/usr/bin/env python3
"""Tests of finding anything (agent/find.py): what is found and in which order, what is left alone because it is a
question or an order, how the index keeps up, and who may ask it. Made-up notes in a temporary folder; no model, no network.

    python3 tests/test_find.py
"""
import atexit
import importlib.util
import json
import os
import random
import shutil
import statistics
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
MEETINGS, NOTES, CONF = HOME / "Meetings", HOME / "Notes", HOME / ".config" / "righthand"
TALKS = HOME / "Library" / "Application Support" / "Righthand" / "conversations.json"
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(MEETINGS))
for d in (MEETINGS, NOTES, CONF, TALKS.parent):
    d.mkdir(parents=True)
(CONF / "config.json").write_text(json.dumps({"owner": "Ingrid", "vaults": [str(NOTES)]}))
sys.path.insert(0, str(REPO / "agent"))
import core  # noqa: E402
import find  # noqa: E402
import service  # noqa: E402

core.log = lambda m: None


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"righthand_tools_{name}", REPO / "agent" / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


load("notes")
with mock.patch.object(find, "start"):   # no reading in the background: each test says when
    tools = load("find_tools")
DAY = 86400


def meeting(days: int, title: str, body: str) -> str:
    name = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * DAY)) + f" 1000 Zoom - {title}.md"
    (MEETINGS / name).write_text(f"# {title}\n\nFriday 18 December 2026, 10:00 · Zoom · 20 min · audio: `/x/.audio/{days}`\n\n{body}\n")
    return name


def note(days: float, name: str, text: str, folder: Path = NOTES) -> Path:
    f = folder / f"{name}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    os.utime(f, (time.time() - days * DAY,) * 2)
    return f


def talk(days: int, *turns: str) -> dict:
    return {"id": f"ID-{days}", "at": time.time() - days * DAY - 978307200, "app": "Mail",
            "turns": [{"role": "assistant" if i % 2 else "user", "content": t} for i, t in enumerate(turns)]}


def hits(typed: str) -> list:
    return find.search(typed)["hits"]


def titles(typed: str) -> list:
    return [h["title"] for h in hits(typed)]


PLANNING = """## Summary
The price list moves up.

## Action items
- [ ] Me: send Tom the quotation (by Friday)
- [x] Tom: book the big room
- [-] Priya: paint the fence

## Transcript

**[00:04] Priya Nair:** Good morning everybody.

**[01:12] Tom Berg:** The nightly export drops the last row of the customers.

**[02:30] Me:** I will look at it on Thursday."""


class Case(unittest.TestCase):
    def setUp(self):
        for d in (MEETINGS, NOTES):
            shutil.rmtree(d)
            d.mkdir()
        for f in (TALKS, CONF / "memory.md"):
            f.unlink(missing_ok=True)
        (CONF / "config.json").write_text(json.dumps({"owner": "Ingrid", "vaults": [str(NOTES)]}))
        sys.modules.pop("righthand_tools_github", None)
        find.refresh()


class Found(Case):
    def test_a_line_that_would_take_minutes_and_half_an_emoji(self):
        note(1, "Odd", "[" * 300_000 + "\n\nharbour\n")
        with mock.patch.object(find, "_read", wraps=find._read) as read:
            real = read._mock_wraps
            read.side_effect = lambda src, source: [d._replace(text=d.text + "\ud83d lantern") for d in real(src, source) or []]
            began = time.time()
            find.refresh()
        self.assertLess(time.time() - began, 5)
        self.assertEqual([h["kind"] for h in hits("harbour")], ["note"])
        self.assertTrue(hits("lantern"), "what is broken in it does not keep the rest out")

    def test_everything_he_has_is_there_with_its_place(self):
        name = meeting(2, "Planning", PLANNING)
        path = note(3, "Work/Server", "# Server\n\n## Moving it\n\nThe **backup** runs on [[Old machine|the old one]].\n")
        TALKS.write_text(json.dumps([talk(1, "Which font goes with Helvetica?", "Garamond.", "and for numbers?", "Tabular figures:\nInter has them.")]))
        (CONF / "memory.md").write_text("# mine\n- Leo Costa likes short letters (2026-12-01)\n")
        gh = sys.modules["righthand_tools_github"] = types.ModuleType("github")
        gh._repos = {"order": ["priya/ferry"], "items": {"priya/ferry": {
            "at": 1, "pushed": "2026-12-10T09:00:00Z", "branch": "main", "about": "Carries files across.", "docs": ["README.md", "docs/deploy guide.md"],
            "readme": "# ferry\n\n## Getting started\n\nInstall it with a harbour key.\n"}}}
        gh._docs_cache = {}
        find.refresh()

        said = hits("nightly row")[0]
        self.assertEqual((said["kind"], said["note"], said["title"], said["where"]), ("meeting", name, "Planning", "01:12 Tom Berg"))
        self.assertEqual(said["text"], "The nightly export drops the last row of the customers.")
        self.assertEqual(said["marks"], ["nightly", "row"])
        self.assertIn("nightly export", (MEETINGS / name).read_text().split("\n")[said["line"]])   # the line of the file, for the window
        self.assertEqual((hits("planning")[0]["kind"], hits("planning")[0]["line"]), ("meeting", -1))
        todo = hits("quotation")
        self.assertEqual([(t["kind"], t["title"], t["text"], t["done"]) for t in todo], [("todo", "send Tom the quotation", "Me · Planning · Friday", False)])
        self.assertIn("quotation", (MEETINGS / name).read_text().split("\n")[todo[0]["line"]])
        self.assertEqual([t["done"] for t in hits("big room")], [True])
        self.assertEqual(hits("paint fence"), [])                                                  # dropped: not a to-do after all
        n = hits("backup")[0]
        self.assertEqual((n["kind"], n["path"], n["in"], n["where"], n["text"]), ("note", str(path), "Notes/Work", "Moving it", "The backup runs on the old one."))
        c = hits("tabular")[0]
        self.assertEqual((c["kind"], c["conversation"], c["turn"], c["title"]), ("conversation", "ID-1", 1, "Which font goes with Helvetica?"))
        self.assertEqual((hits("helvetica")[0]["turn"], hits("helvetica")[0]["answer"]), (0, "Garamond."))
        self.assertIn("You answered there: Tabular figures: Inter has them.", tools.find_anything("which font for numbers"))
        self.assertEqual([(m["kind"], m["title"]) for m in hits("short letters")], [("memory", "Leo Costa likes short letters")])
        self.assertEqual(hits("harbour")[0]["url"], "https://github.com/priya/ferry#getting-started")
        self.assertEqual([h["url"] for h in hits("deploy")], ["https://github.com/priya/ferry/blob/main/docs/deploy%20guide.md"])

    def test_beginnings_and_words_apart(self):
        note(1, "Trip", "We take the night train to Bergen in the spring.\n")
        note(1, "House", "The roof first.\n\nThen the garden.\n\nThen one or the other thing.\n\nIn May.\n\nIn June.\n\nIn July.\n\nPaint the kitchen.\n")
        find.refresh()
        for typed in ("ber", "berg", "Bergen", "train bergen", "bergen train", "night spr", "BERGEN,", "the bergen train"):
            self.assertEqual(titles(typed), ["Trip"], typed)
        self.assertEqual(titles("roof kitchen"), ["House"])        # in the same note, far from each other
        self.assertEqual(titles("house kitchen"), ["House"])       # one in the title
        self.assertEqual(titles("ergen"), [])                      # inside a word is not its beginning
        self.assertEqual(titles("bergen kitchen"), [])             # never in one place

    def test_one_wrong_letter_in_a_longer_word(self):
        note(1, "Money", "The quarterly budget for the mouse trap.\n")
        note(2, "Months", "حجزنا الفندق في برشلونة\n")
        find.refresh()
        for typed in ("quartrely", "quaterly", "quarterlly", "quarteely", "qaurterly", "wuarterly", "quartrel", "budgte quarterly", "badget"):
            self.assertEqual(titles(typed), ["Money"], typed)
        self.assertEqual(titles("برشلومة"), ["Months"])
        for typed in ("qartrely", "trep", "house", "budget paint", "bodgat"):      # two wrong; a short word; another word
            self.assertEqual(titles(typed), [], typed)
        note(300, "Badge", "Every badget counts.\n")               # written just so somewhere: that is what is meant
        find.refresh()
        self.assertEqual(titles("badget"), ["Badge"])

    def test_arabic_however_it_is_written(self):
        note(1, "One", "اتفقنا على ميزانيّة المَشْرُوع مع أحمد.\n")
        note(2, "Two", "الموعد في مقهى المدينة، والتصدير يبدأ الأحد. إلى اللقاء يا ليلى\n")
        find.refresh()
        for typed in ("ميزانية", "ميزانيه", "الميزانية", "المشروع", "مشروع", "المَشرُوع", "احمد", "أحمد", "إحمد", "ميزا"):
            self.assertEqual(titles(typed), ["One"], typed)
        for typed in ("مقهي", "مقهى", "التصدير", "تصدير", "والتصدير", "المدينه", "مدينة", "ليلي", "الاحد", "الأحد", "مقهى الأحد"):
            self.assertEqual(titles(typed), ["Two"], typed)
        self.assertEqual(hits("مشروع")[0]["marks"], ["المَشْرُوع"])          # as it stands there, to be made bold
        note(1, "Café", "Crème brûlée in Tromsø, naïve\n")
        find.refresh()
        for typed in ("creme brulee", "CRÈME", "cafe", "naive"):
            self.assertEqual(titles(typed), ["Café"], typed)


class Order(Case):
    def test_recent_and_exact_first_and_at_most_six(self):
        for days in (30, 5, 60, 1, 90, 12, 200, 45):
            note(days, f"Day {days}", "Something about the harbour.\n")
        find.refresh()
        self.assertEqual(titles("harbour"), ["Day 1", "Day 5", "Day 12", "Day 30", "Day 45", "Day 60"])
        note(200, "Harbour", "Where the boats are.\n")             # it is called that
        note(2, "Boats", "All the harbourmasters came.\n")         # it only begins like that
        find.refresh()
        got = titles("harbour")
        self.assertEqual((got[0], len(got)), ("Harbour", 6))
        self.assertGreater(got.index("Boats") if "Boats" in got else 9, got.index("Day 5"))

    def test_an_old_exact_place_is_not_lost_among_many_new_ones(self):
        for n in range(120):
            note(n / 50, f"Log {n}", "The planner planned the plane.\n")
        note(700, "Old", "The plan of the house.\n")
        find.refresh()
        self.assertEqual(titles("plan")[0], "Old")

    def test_words_beside_each_other_before_words_strewn(self):
        note(9, "Together", "The price list is ready.\n")
        note(1, "Apart", "The price went up.\n" + "\nSomething else.\n" * 20 + "\nA list of guests.\n")
        find.refresh()
        self.assertEqual(titles("price list"), ["Together"])
        (NOTES / "Together.md").unlink()
        find.refresh()
        self.assertEqual(titles("price list"), ["Apart"])          # better than nothing

    def test_one_meeting_does_not_fill_the_list_with_its_to_dos(self):
        meeting(1, "Fair", "## Action items\n" + "".join(f"- [ ] Me: order banner {n}\n" for n in range(9)))
        find.refresh()
        self.assertEqual([h["kind"] for h in hits("banner")], ["todo", "todo"])
        self.assertEqual([h["kind"] for h in hits("fair")], ["meeting"])   # and not each of its to-dos, for its title

    def test_the_words_are_in_the_part_that_is_shown(self):
        note(1, "a/b/c/Long", "Many words come first in this line, " * 12 + "and then the lighthouse, " + "and more after it, " * 20)
        find.refresh()
        h = hits("lighthouse")[0]
        self.assertTrue(h["text"].startswith("…") and h["text"].endswith("…"))
        self.assertLess(h["text"].index("lighthouse"), 50)
        self.assertEqual(h["in"], "b/c")

    def test_a_copy_in_the_notes_is_shown_once(self):
        name = meeting(1, "Planning", PLANNING)
        shutil.copy(MEETINGS / name, NOTES / name)
        note(1, "a/Same", "The lighthouse keeper.\n")
        note(1, "b/Same", "The lighthouse keeper.\n")
        find.refresh()
        self.assertEqual([h["kind"] for h in hits("nightly")], ["meeting"])
        self.assertEqual(titles("lighthouse"), ["Same"])


class Asked(Case):
    def test_a_question_or_an_order_is_left_to_righthand(self):
        note(1, "Browsers", "Open Safari and see. Where did we talk about the export? Remind me to call Tom. Send Tom the list.\n")
        TALKS.write_text(json.dumps([talk(1, "open Safari", "Opened Safari.")]))
        find.refresh()
        self.assertTrue(hits("safari"))
        for typed in ("open Safari", "open saf", "open", "Open ", "where did we talk about the export", "where did we talk about the export?", "safari export?",
                      "remind me to call Tom", "send Tom the list", "is Safari open", "call Tom and send the list?", "please open Safari",
                      "email the list to Tom", "can you call Tom", "افتح سفاري", "وين التصدير؟", "yes", "thanks", "the", "a", "", "  ", "?!",
                      "Safari is open and I would like to see where Tom put the list with the export that we talked about"):
            self.assertEqual(titles(typed), [], typed)

    def test_what_is_called_like_an_order_is_found_all_the_same(self):
        note(1, "Open source licence", "MIT.\n")
        note(1, "Email template", "Dear Tom.\n")
        find.refresh()
        self.assertEqual(titles("open sou"), ["Open source licence"])
        self.assertEqual(titles("open so"), [])
        self.assertEqual(titles("email temp"), ["Email template"])
        self.assertEqual(titles("find the template"), ["Email template"])

    def test_what_may_still_become_an_order_waits(self):
        note(1, "Export", "Explain, exporter, open.\n")
        find.refresh()
        self.assertEqual([find.search(t)["wait"] for t in ("exp", "expo", "export")], [True, False, False])   # "explain ..."
        self.assertTrue(hits("exp"))

    def test_the_same_search_answers_a_question(self):
        name = meeting(2, "Planning", PLANNING)
        find.refresh()
        said = tools.find_anything("Where did we talk about the export?")
        self.assertIn("1. Meeting: Planning · 01:12 Tom Berg (", said)
        self.assertIn("The nightly export drops the last row", said)
        self.assertIn(time.strftime("%B %Y", time.localtime(time.time() - 2 * DAY)), said)
        self.assertTrue(name)
        self.assertIn("What has most of them", tools.find_anything("the export of oranges"))
        self.assertTrue(tools.find_anything("zeppelin").startswith("Nothing"))
        self.assertTrue(tools.find_anything("?").startswith("Nothing"))


class KeepingUp(Case):
    def test_changed_ticked_and_gone(self):
        name = meeting(2, "Planning", PLANNING)
        path = note(1, "Tree", "An oak.\n")
        TALKS.write_text(json.dumps([talk(1, "about walnuts", "Yes.")]))
        self.assertEqual(find.refresh(), 3)
        self.assertEqual(find.refresh(), 0)                        # nothing new: nothing read
        path.write_text("A chestnut now.\n")
        f = MEETINGS / name
        f.write_text(f.read_text().replace("- [ ] Me: send", "- [x] Me: send"))
        TALKS.unlink()                                             # cleared in Settings
        find.refresh()
        self.assertEqual((titles("oak"), titles("chestnut"), titles("walnuts")), ([], ["Tree"], []))
        self.assertTrue(hits("quotation")[0]["done"])
        for word in (b"oak", b"walnuts"):                          # gone from the file as well, not only from the answers
            self.assertNotIn(word, find.FILE.read_bytes())
        (CONF / "config.json").write_text(json.dumps({"owner": "Ingrid", "vaults": []}))
        find.refresh()
        self.assertEqual(titles("chestnut"), [])

    def test_a_note_that_cannot_be_read_does_not_stop_the_rest(self):
        TALKS.write_text("{ not json")
        note(1, "Fine", "A birch.\n")
        note(1, "Empty", "")
        (NOTES / "Odd.md").write_bytes(b"\xff\xfe larch \x00 tree\r\nsecond")
        (NOTES / "loop").symlink_to(NOTES)
        note(1, ".hidden/Secret", "A birch as well.\n")
        sys.modules["righthand_tools_github"] = types.ModuleType("github")   # its file stopped half way: nothing is set up
        find.refresh()
        self.assertEqual((titles("birch"), titles("larch")), (["Fine"], ["Odd"]))

    def test_an_index_that_is_broken_or_old_is_made_again(self):
        note(1, "Tree", "An oak.\n")
        find.refresh()
        self.assertEqual(titles("oak"), ["Tree"])
        find._afresh()
        find.FILE.write_bytes(b"this is not a database" * 500)
        find.refresh()
        self.assertEqual(titles("oak"), ["Tree"])
        find._afresh()
        db = find._open()
        db.execute("PRAGMA user_version=99")
        db.close()
        find.refresh()
        self.assertEqual(titles("oak"), ["Tree"])
        find.FILE.unlink()                                         # macOS may empty the Caches folder at any time
        find.refresh()
        self.assertEqual(titles("oak"), ["Tree"])

    def test_searching_while_it_reads(self):
        for n in range(400):
            note(n / 10, f"Log {n}", f"Harbour number {n}.\n")
        find.refresh()
        shutil.rmtree(NOTES)
        NOTES.mkdir()
        reading = threading.Thread(target=find.refresh)
        reading.start()
        while reading.is_alive():
            for h in hits("harbour"):
                self.assertTrue(h["text"].startswith("Harbour number"))
        self.assertEqual(hits("harbour"), [])


class Private(Case):
    def test_the_index_is_for_him_alone(self):
        note(1, "Tree", "An oak.\n")
        find.refresh()
        hits("oak")
        self.assertTrue(str(find.FILE).startswith(str(HOME)))
        for f in find.FILE.parent.glob("find.sqlite*"):
            self.assertEqual(f.stat().st_mode & 0o777, 0o600, f.name)

    def test_only_this_mac_may_ask(self):
        note(1, "Tree", "An oak.\n")
        find.refresh()
        srv = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        core.TOOLS["find_anything"].fn = tools.find_anything

        def post(path, body, **headers):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)

        code, got = post("/find", {"typed": "oak"})
        self.assertEqual((code, [h["title"] for h in got["hits"]], got["typed"]), (200, ["Tree"], "oak"))
        self.assertEqual(post("/find", {}), (200, {"hits": [], "typed": "", "wait": False}))       # the island opens
        self.assertIn("Tree", post("/tool", {"name": "find_anything", "args": {"query": "oak"}})[1]["result"])
        self.assertEqual(post("/find", {"typed": "oak"}, Origin="https://example.org")[0], 403)    # a page in his browser
        phone = {"X-Forwarded-For": "100.64.0.9", "Tailscale-User-Login": "ingrid@example.org", "X-Forwarded-Host": "mac.example.ts.net"}
        with mock.patch.object(service, "tailnet_logins", lambda: ["ingrid@example.org"]), mock.patch.object(service, "tailnet_names", lambda: {"mac.example.ts.net"}):
            self.assertEqual(post("/find", {"typed": "oak"}, **phone)[0], 404)
            self.assertEqual(post("/find/open", {"path": str(NOTES / "Tree.md")}, **phone)[0], 404)
            self.assertNotIn("oak", json.dumps(post("/tool", {"name": "find_anything", "args": {"query": "oak"}}, **phone)))
            offered = []
            with mock.patch.object(core, "run", lambda prompt, **kw: offered.append([t.name for t in core.offered(None, True)]) or {"answer": ""}):
                post("/ask", {"prompt": "hello"}, **phone)
                post("/ask", {"prompt": "hello"})
        self.assertEqual(["find_anything" in names for names in offered], [False, True])

    def test_opens_only_a_note_it_knows(self):
        path = note(1, "Work/A & B?", "An oak.\n")
        find.refresh()
        with mock.patch.object(find.subprocess, "run") as run:
            find.open_note(str(path))
            self.assertEqual(run.call_args[0][0], ["/usr/bin/open", str(path)])
            (NOTES / ".obsidian").mkdir()
            find.open_note(str(path))
            self.assertEqual(run.call_args[0][0][1], f"obsidian://open?path={find.quote(str(path))}")
            self.assertNotIn("&", run.call_args[0][0][1])
            run.reset_mock()
            for other in ("/etc/hosts", str(CONF / "config.json"), str(NOTES), ""):
                with self.assertRaises(RuntimeError):
                    find.open_note(other)
            path.unlink()
            with self.assertRaisesRegex(RuntimeError, "no longer there"):
                find.open_note(str(path))
            run.assert_not_called()


class Quick(Case):
    def test_thousands_of_notes_answer_under_every_key(self):
        random.seed(3)
        words = ["".join(random.choice("bdfgklmnprst") + random.choice("aeiou") for _ in range(random.randint(2, 5))) for _ in range(9000)]
        for n in range(3000):
            folder = NOTES / f"area {n % 30}"
            folder.mkdir(exist_ok=True)
            (folder / f"{random.choice(words)} {n}.md").write_text("\n\n".join(" ".join(random.choices(words, k=30) + ["export", "price"][:n % 3]) for _ in range(6)))
        find.refresh()
        took = []
        for typed in ("export price list", "customer exprot", "bakide", "ma", "zebra crossing"):
            for n in range(1, len(typed) + 1):
                t0 = time.perf_counter()
                find.search(typed[:n])
                took.append((time.perf_counter() - t0) * 1000)
        self.assertLess(statistics.median(took), 50)
        self.assertEqual(len(hits("export")), 6)


if __name__ == "__main__":
    unittest.main()

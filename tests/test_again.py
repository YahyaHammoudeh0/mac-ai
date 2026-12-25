#!/usr/bin/env python3
"""Tests of writing a finished meeting up again (asr/again.py): what is carried over from the old note, that the note is
as it was whatever goes wrong, and that it keeps out of the way of a call. The models are stood in for: no download, no
GPU, no network, nothing outside a temporary folder.

    python3 tests/test_again.py
"""
import atexit
import http.client
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
MEETINGS = HOME / "Meetings"
AUDIO = MEETINGS / ".audio"
AUDIO.mkdir(parents=True)
(HOME / "whisper").mkdir()
(HOME / ".config" / "righthand").mkdir(parents=True)
(HOME / ".config" / "righthand" / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(MEETINGS), RIGHTHAND_BATCH_ASR_MODEL=str(HOME / "whisper"))
sys.path[:0] = [str(REPO / "asr"), str(REPO / "agent")]
import again  # noqa: E402
import todos  # noqa: E402

SESSION = "20261218-100000"
A = "I looked at the export yesterday and it drops the last column when the file is bigger than ten thousand rows"
B = "Good to know, then I will book the room for the demo on Monday and tell the printer about the new prices"
C = "Is there anything else that we need to settle before the customers come and see it next week"
D = "No, I think that is all of it for now, and thank you both for looking at it so quickly"


def note(title="Demo", todo=(), said=(), extra="", session=SESSION, front="", below=""):
    """A note as process_meeting writes it."""
    boxes = "\n".join(f"- [{s}] {t}" for s, t in todo) or "None recorded."
    lines = "\n\n".join(f"**[{at}] {who}:** {text}" for at, who, text in said)
    return (f"{front}# {title}\n\nFriday 18 December 2026, 10:00 · Zoom · 20 min · audio: `{AUDIO / session}`\n\n{extra}"
            f"## Summary\nThey talked about the demo.\n\n## Decisions\n- The demo is on Monday.\n\n## Action items\n{boxes}\n\n"
            f"## Open questions\nNone.\n\n---\n\n## Transcript\n\n{lines}\n{below}")


NAME = "2026-12-18 1000 Zoom - Demo.md"
OTHERS = [("00:00", "Others", A), ("00:20", "Me", B), ("00:40", "Others", C), ("01:00", "Me", D)]


def carry(old, new, ask=None, name=NAME):
    return again.carry(old, new, name, again.Same(ask))


def boxes(text):
    return [r for r in text.split("\n") if r.startswith("- [")]


class Todos(unittest.TestCase):
    def test_a_tick_never_moves_to_another_thing(self):
        """Alike in most words, and not the same: the model is asked, and without its yes both are kept."""
        for a, b in (("Me: write the test plan for the export", "Me: review the test plan for the export"),
                     ("Me: send Tom the draft contract", "Me: send Tom the signed contract"), ("Me: open the ticket for the printer", "Me: close the ticket for the printer")):
            got = boxes(carry(note(todo=[("x", a)]), note(todo=[(" ", b)]), lambda rules, cases: "[]")["text"])
            self.assertIn(f"- [ ] {b}", got, a)
            self.assertIn(f"- [x] {a}", got, "what he did is not lost")

    def test_his_own_lines_under_the_action_items_stay(self):
        old = note(todo=[(" ", "Me: call the bank")]).replace("- [ ] Me: call the bank", "- [ ] Me: call the bank\n  ask for Mrs Lind\nBring the old folder.")
        got = carry(old, note(todo=[(" ", "Me: call the bank")]))["text"]
        self.assertIn("- [ ] Me: call the bank\n  ask for Mrs Lind", got)
        self.assertIn("Bring the old folder.", got)

    def test_a_name_he_gave_to_file_and_heading_stays(self):
        old = note(title="Budget with Tom")
        got = again.carry(old, note(title="Quarterly numbers"), "2026-12-18 1000 Zoom - Budget with Tom.md", again.Same(None), "2026-12-18 1000 Zoom - Demo.md")
        self.assertIn("Budget with Tom", got["name"])
        self.assertTrue(got["text"].lstrip().startswith("# Budget with Tom") or "# Budget with Tom" in got["text"][:200])

    def test_nothing_done_nothing_changed(self):
        new = note("Demo and room", [(" ", "Me: book the room (Monday)")], OTHERS)
        got = carry(note(todo=[(" ", "Me: book a room (by Monday)")], said=OTHERS), new)
        self.assertEqual((got["text"], got["name"]), (new, "2026-12-18 1000 Zoom - Demo and room.md"))

    def test_ticks_go_to_the_same_ones(self):
        old = note(todo=[("x", "Me: book the room for the demo (Monday)"), ("-", "Others: check the export of large files"), (" ", "Me: call the printer")])
        new = note(todo=[(" ", "Me: call the printer about the prices"), (" ", "Others: check the export of big files"), (" ", "**Me:** book the demo room"), (" ", "Me: write to the customers")])
        self.assertEqual(boxes(carry(old, new)["text"]),
                         ["- [ ] Me: call the printer about the prices", "- [-] Others: check the export of big files", "- [x] **Me:** book the demo room", "- [ ] Me: write to the customers"])

    def test_one_that_is_missing_is_kept(self):
        """A promise must not disappear because the notes were worded anew. One he dropped himself may."""
        old = note(todo=[(" ", "Me: call the bank about the loan"), ("x", "Me: order the banner"), ("-", "Others: enjoy the weekend")])
        got = carry(old, note(todo=[(" ", "Me: book the room")]))["text"]
        self.assertEqual(boxes(got), ["- [ ] Me: book the room", "- [ ] Me: call the bank about the loan", "- [x] Me: order the banner"])
        self.assertIn("- [ ] Me: book the room\n\n## Action items from the earlier version\n- [ ] Me: call the bank", got)
        self.assertIn("order the banner\n\n## Open questions\nNone.\n\n---\n\n## Transcript", got)
        third = carry(got, note(todo=[("x", "Me: book the room"), (" ", "Me: call the bank about the loan")]))["text"]  # and once more
        self.assertEqual(boxes(third), ["- [x] Me: book the room", "- [ ] Me: call the bank about the loan", "- [x] Me: order the banner"])
        self.assertEqual(third.count("from the earlier version"), 1)
        (MEETINGS / NAME).write_text(got)  # and the to-do list finds them all there
        self.assertEqual([t["state"] for t in todos.items(states=tuple(todos.STATES))], ["open", "open", "done"])
        (MEETINGS / NAME).unlink()

    def test_not_the_same(self):
        for a, b in (("Me: review pull request 412", "Me: review pull request 413"), ("Me: check the export of the prices", "Tom: check the export of the prices"),
                     ("Me: check the export", "Me: check the import"),
                     ("Me: tell Tom about the new price list for the shops", "Me: tell Priya about the new price list for the shops")):
            self.assertLess(again.alike(a, b)[0], again.CLEAR, (a, b))
            got = boxes(carry(note(todo=[("x", a)]), note(todo=[(" ", b)]))["text"])
            self.assertEqual(got, [f"- [ ] {b}", f"- [x] {a}"])

    def test_as_two_runs_of_the_model_worded_them(self):
        old = ["Colleague 1: Fix the export bug where the discount column is missing for files over 10,000 rows and write a test with a large file (Due: Friday).",
               "Colleague 2: Review the export fix on Friday afternoon and verify the discount column using the Bergen shop file.",
               "Ingrid: Update the text on the price page tonight.", "Ingrid: Inform the printer about the new prices for the flyers.",
               "Ingrid: Book a room for the demo today.", "Priya: Write and send an invitation to shop owners with the address and time (Due: Tomorrow morning)."]
        new = ["Speaker 2: Fix the export bug (missing discount column for files over 10,000 rows) and write a test with a large file (by Friday)",
               "Speaker 1: Review Speaker 2's export fix and verify the discount column by hand (Friday afternoon)",
               "Ingrid: Update the price page text with new pricing (tonight)", "Ingrid: Inform the printer about the new prices for flyers",
               "Ingrid: Book a room for Monday's demo",
               "Speaker 1: Write and send the invitation to shop owners with address and time (Monday at 10), copying Ingrid and Speaker 2 (by tomorrow morning)"]
        got = boxes(carry(note(todo=[("x", t) for t in old]), note(todo=[(" ", t) for t in new]))["text"])
        self.assertEqual(got, [f"- [x] {t}" for t in new])

    def test_the_model_settles_the_doubtful_ones(self):
        old = note(todo=[("x", "Me: check the export"), ("x", "Me: tell the printer the new prices"), ("x", "Me: water the plants")])
        new = note(todo=[(" ", "Me: check the import"), (" ", "Me: inform the printer of price changes")])
        asked = []

        def ask(rules, pairs):
            asked.append(pairs)
            return "Pair 1 is another thing. [2]"
        got = again.carry(old, new, NAME, again.Same(ask))["text"]
        self.assertEqual(boxes(got), ["- [ ] Me: check the import", "- [x] Me: inform the printer of price changes", "- [x] Me: check the export", "- [x] Me: water the plants"])
        self.assertEqual((len(asked), asked[0].count("Pair "), "plants" in asked[0]), (1, 2, False))
        for silly in ("", "yes", "[7]"):
            self.assertEqual(boxes(carry(old, new, lambda r, p: silly)["text"])[:2], ["- [ ] Me: check the import", "- [ ] Me: inform the printer of price changes"])

    def test_asked_once_about_a_pair(self):
        asked, same = [], again.Same(lambda r, p: asked.append(p) or "[1]")
        old, new = note(todo=[(" ", "Me: tell the printer the new prices")]), note(todo=[(" ", "Me: inform the printer of price changes")])
        again.carry(old, new, NAME, same)
        got = again.carry(old.replace("- [ ]", "- [x]"), new, NAME, same)  # he ticked it while this was going on
        self.assertEqual((len(asked), boxes(got["text"])), (1, ["- [x] Me: inform the printer of price changes"]))

    def test_the_same_promise_twice(self):
        """Kept from the version before, and by now in the notes themselves: once is enough while it is open."""
        a, b = "Priya: Write and send the invitation to shop owners with address and time (Monday at 10), copying Tom (by tomorrow morning)", "Priya: Write and send an invitation to shop owners with the address and time (Due: Tomorrow morning)."
        new = note(todo=[(" ", "Priya: Write and send the invitation for the shop owners with address and time (Monday at 10) (by tomorrow morning).")])
        got = carry(note(todo=[(" ", a), (" ", b)]), new)
        self.assertEqual((boxes(got["text"]), "earlier version" in got["text"], len(got["pairs"])), (boxes(new), False, 2))
        self.assertEqual(boxes(carry(note(todo=[("x", a), (" ", b)]), new)["text"])[1:], [f"- [ ] {b}"])  # one of them open: he decides

    def test_twins(self):
        old = note(todo=[("x", "Me: call Tom"), (" ", "Me: call Tom")])
        self.assertEqual(boxes(carry(old, note(todo=[(" ", "Me: call Tom"), (" ", "Me: call Tom")]))["text"]), ["- [x] Me: call Tom", "- [ ] Me: call Tom"])
        self.assertEqual(boxes(carry(old, note(todo=[(" ", "Me: call Tom")]))["text"]), ["- [x] Me: call Tom", "- [ ] Me: call Tom"])

    def test_no_to_dos_in_the_new_one(self):
        got = carry(note(todo=[(" ", "Me: book the room")]), note())["text"]
        self.assertIn("## Action items\nNone recorded.\n\n## Action items from the earlier version\n- [ ] Me: book the room\n\n## Open", got)

    def test_it_reads_them_as_the_to_do_list_does(self):
        text = note(todo=[(" ", "Me: a"), ("X", "**Tom:** b (Friday)"), ("-", "c: d")], extra="- [ ] not one\n\n").replace("## Open", "* [ ] e\n- [ ]no\n## Open")
        (MEETINGS / NAME).write_text(text)
        self.assertEqual([(t["line"], t["raw"]) for t in todos.items(states=tuple(todos.STATES))], [(i["line"], i["text"]) for i in again.items(text)])
        (MEETINGS / NAME).unlink()


class Names(unittest.TestCase):
    said = [("00:00", "Speaker 1", A), ("00:20", "Speaker 2", B), ("00:40", "Speaker 1", C), ("01:00", "Speaker 2", D), ("01:20", "Me", "Thank you all, and see you there on Monday then")]

    def put(self, **who):
        return [(at, who.get(w.replace(" ", "_"), w), t) for at, w, t in self.said]

    def test_same_voice_other_number(self):
        old = note(todo=[(" ", "Priya: check the export"), ("x", "Speaker 1: tell the printer")], said=self.put(Speaker_1="Priya", Speaker_2="Speaker 1"))
        new = note(todo=[(" ", "Speaker 1: check the export"), (" ", "Speaker 2: tell the printer")], said=self.said).replace("They talked", "Speaker 1 and Speaker 2 talked")
        got = carry(old, new)["text"]
        self.assertEqual(boxes(got), ["- [ ] Priya: check the export", "- [x] Speaker 2: tell the printer"])
        self.assertEqual((got.count("Priya:**"), got.count("Speaker 2:**"), got.count("Speaker 1"), got.count("Me:**")), (2, 2, 0, 1))
        self.assertIn("Priya and Speaker 2 talked", got)

    def test_a_kept_to_do_does_not_change_hands(self):
        """Speaker 1 of the old note is Speaker 2 in the new one."""
        old = note(todo=[(" ", "Speaker 1: water the plants"), (" ", "Speaker 7: feed the cat")], said=self.put(Speaker_1="Priya", Speaker_2="Speaker 1"))
        self.assertEqual(boxes(carry(old, note(said=self.said))["text"]), ["- [ ] Speaker 2: water the plants", "- [ ] Others: feed the cat"])

    def test_a_call_with_one_other(self):
        old = note(said=[(at, "Priya" if w == "Others" else w, t) for at, w, t in OTHERS])
        self.assertEqual(carry(old, note(said=OTHERS))["text"].count("Priya:**"), 2)
        split = [(at, w, t) for (at, _, t), w in zip(OTHERS, ("Speaker 1", "Me", "Speaker 2", "Me"))]  # one voice heard as two
        self.assertEqual(carry(old, note(said=split))["text"].count("Priya:**"), 2)

    def test_a_name_he_corrected_stays(self):
        new = note(todo=[(" ", "Tom: check the export")], said=self.put(Speaker_1="Tom")).replace("They talked", "They talked with Tom")
        got = carry(note(said=self.put(Speaker_1="Leo")), new)["text"]
        self.assertEqual((got.count("Leo:**"), got.count("Tom:**"), boxes(got)), (2, 0, ["- [ ] Leo: check the export"]))
        self.assertIn("with Tom", got)  # somebody who is spoken of

    def test_no_longer_told_apart(self):
        """Two names, and now one voice: each line keeps its own."""
        for one in ("Others", "Speaker 1"):
            got = carry(note(said=self.put(Speaker_1="Priya", Speaker_2="Tom")), note(said=self.put(Speaker_1=one, Speaker_2=one)))["text"]
            self.assertEqual([r.split("] ")[1].split(":")[0] for r in got.split("\n") if r.startswith("**[")], ["Priya", "Tom", "Priya", "Tom", "Me"])

    def test_two_names_change_places(self):
        old, new = note(said=self.put(Speaker_1="Priya", Speaker_2="Tom")), note(said=self.put(Speaker_1="Tom", Speaker_2="Priya"))
        self.assertEqual(carry(old, new)["text"], old)

    def test_other_words_other_people(self):
        other = [("00:00", "Priya", "We could go to the lake at the weekend if the weather holds and nobody has to work"), ("00:40", "Tom", "I would rather stay at home and read, to be honest with you all")]
        got = carry(note(said=other), note(said=self.said))["text"]
        self.assertEqual(("Priya" in got, "Tom" in got), (False, False))
        far = [("40:00", "Priya", A), ("41:00", "Tom", B)]  # the same words, but not then
        self.assertNotIn("Priya", carry(note(said=far), note(said=self.said))["text"])

    def test_cut_and_spelled_a_little_differently(self):
        old = [("00:01", "Priya", A.replace("yesterday", "last night") + " " + "and nobody saw it"), ("00:22", "Tom", B[:60]), ("00:31", "Tom", B[60:]), ("00:41", "Priya", C.upper())]
        got = carry(note(said=old), note(said=self.said))["text"]
        self.assertEqual((got.count("Priya:**"), got.count("Tom:**")), (2, 2))

    def test_what_was_said_stays_as_it_is(self):
        got = carry(note(said=self.put(Speaker_1="Priya")), note(said=[*self.said, ("02:00", "Speaker 2", "Speaker 1 is what it calls you: look")]))["text"]
        self.assertIn("Speaker 1 is what it calls you: look", got)


class Own(unittest.TestCase):
    def test_what_he_wrote_himself(self):
        old = note(front="---\ntags: [demo]\n---\n\n", extra="#work #demo\n\n", said=OTHERS, below="\n## Afterwards\nTom called.\n")
        old = old.replace("\n---\n\n## Transcript", "\n## My notes\n- bring cables\n\nand water\n\n---\n\n## Transcript")
        got = carry(old, note(said=OTHERS))["text"]
        self.assertEqual(got.replace("\n\n#work #demo\n\n## Summary", "\n\n#work #demo\n\n\n## Summary").replace("\n\n\n", "\n\n"), old.replace("\n\n\n", "\n\n"))
        self.assertEqual(carry(got, note(said=OTHERS))["text"], got)  # and not once more each time

    def test_a_note_without_a_summary(self):
        old = note("Meeting", said=OTHERS)
        old = old[:old.index("## Summary")] + "_Summary unavailable (local LLM error: x). Re-run later: `bin/righthand-reprocess '/x'`._" + old[old.index("\n\n---"):]
        new = note("Demo", [(" ", "Me: book the room")], OTHERS)
        got = carry(old, new, name="2026-12-18 1000 Zoom - Meeting.md")
        self.assertEqual((got["text"], got["name"]), (new, NAME))

    def test_titles(self):
        for name, before, title, then, called in ((NAME, "Demo", "Price: list/2", "2026-12-18 1000 Zoom - Price- list-2.md", "Price: list/2"),
                                                  ("Demo with Tom.md", "Demo", "Prices", "Demo with Tom.md", "Demo"),      # he renamed the file
                                                  (NAME, "The great demo", "Prices", NAME, "The great demo"),             # or the title in it
                                                  (NAME, "Demo", "Meeting", NAME, "Demo")):                               # the model gave none
            got = carry(note(before), note(title), name=name)
            self.assertEqual((got["name"], got["text"].split("\n")[0]), (then, f"# {called}"))

    def test_line_ends_and_odd_bytes(self):
        old = note(todo=[("x", "Me: book the room")], said=OTHERS, extra="caf\udce9\n\n").replace("\n", "\r\n")
        got = carry(old, note(todo=[(" ", "Me: book the room")], said=OTHERS))["text"]
        self.assertEqual((boxes(got), "caf\udce9" in got), (["- [x] Me: book the room"], True))


class Files(unittest.TestCase):
    def setUp(self):
        for f in MEETINGS.glob("*.md"):
            f.unlink()
        self.session = AUDIO / SESSION
        subprocess.run(["rm", "-rf", str(self.session)], check=True)
        self.session.mkdir()
        for f in ("mic.pcm", "system.pcm"):
            (self.session / f).write_bytes(b"\0" * 32000 * 60)
        self.note = MEETINGS / NAME
        self.text = note(todo=[("x", "Me: book the room")], said=OTHERS)
        self.note.write_text(self.text)
        (self.session / "done.json").write_text(json.dumps({"note": str(self.note), "at": 5}))

    def files(self):
        return sorted(f.name for f in MEETINGS.iterdir() if f.name != ".audio")

    def put(self, title="Prices", **kw):
        new = note(title, [(" ", "Me: book the room")], OTHERS)
        return again.place(self.session, self.note, lambda now: again.carry(now, new, self.note.name, again.Same()), **kw)


class Placing(Files):
    def test_one_note_under_its_new_name(self):
        out = self.put()
        self.assertEqual(self.files(), ["2026-12-18 1000 Zoom - Prices.md"])
        self.assertEqual((out.name, boxes(out.read_text())), (self.files()[0], ["- [x] Me: book the room"]))
        self.assertEqual(again.earlier(self.session).read_text(), self.text)

    def test_a_name_that_is_taken(self):
        (MEETINGS / "2026-12-18 1000 Zoom - Prices.md").write_text("another meeting")
        self.assertEqual(self.put().name, NAME)
        self.assertEqual((MEETINGS / "2026-12-18 1000 Zoom - Prices.md").read_text(), "another meeting")

    def test_whatever_fails(self):
        real = os.fsync
        for what, patch in (("full", mock.patch.object(again.os, "fsync", side_effect=OSError(28, "No space left"))),
                            ("copy", mock.patch.object(again.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "cp"))),
                            ("swap", mock.patch.object(again.os, "replace", side_effect=OSError("no")))):
            with self.subTest(what), patch, self.assertRaises(again.Failed):
                self.put()
            self.assertEqual((self.files(), self.note.read_text(), again.earlier(self.session)), ([NAME], self.text, None))
        self.assertIs(os.fsync, real)
        self.note.unlink()  # he threw it away meanwhile: it does not come back
        with self.assertRaises(again.Failed):
            self.put()
        self.assertEqual(self.files(), [])

    def test_a_tick_in_the_last_moment(self):
        """The window ticks by writing into the file: done while the new version is being saved, it still counts."""
        self.note.write_text(self.text.replace("- [x]", "- [ ]"))
        real, ticked = os.fsync, []

        def sync(fd):
            real(fd)
            if not ticked:
                ticked.append(todos.mark(todos.items()[0]["id"], "done"))
        with mock.patch.object(again.os, "fsync", sync):
            out = self.put()
        self.assertEqual((len(ticked), boxes(out.read_text())), (1, ["- [x] Me: book the room"]))
        self.assertIn("- [x]", again.earlier(self.session).read_text())

    def test_finder_tags_stay(self):
        if not Path("/usr/bin/xattr").exists():
            self.skipTest("not a Mac")
        subprocess.run(["/usr/bin/xattr", "-w", "com.example.tag", "red", str(self.note)], check=True)
        for f in (self.put(), again.earlier(self.session)):
            self.assertEqual(subprocess.run(["/usr/bin/xattr", "-p", "com.example.tag", str(f)], capture_output=True, text=True).stdout.strip(), "red")

    def test_back_and_forth(self):
        self.put()
        first = (MEETINGS / self.files()[0]).read_text()
        self.assertTrue(again.bring_back(self.session)["back"])
        self.assertEqual((self.files(), self.note.read_text()), ([NAME], self.text))
        self.assertFalse(again.bring_back(self.session)["back"])
        self.assertEqual((self.files(), (MEETINGS / self.files()[0]).read_text()), (["2026-12-18 1000 Zoom - Prices.md"], first))
        self.assertEqual(len(list((self.session / "earlier").iterdir())), 1)
        out = MEETINGS / self.files()[0]
        out.write_text(first.replace("- [x]", "- [ ]"))  # since then he found that it is not done after all
        again.bring_back(self.session)
        self.assertEqual(self.note.read_text(), self.text.replace("- [x]", "- [ ]"))

    def test_nothing_to_bring_back(self):
        with self.assertRaises(again.Failed):
            again.bring_back(self.session)

    def test_which_note_is_whose(self):
        self.note.rename(MEETINGS / "renamed.md")
        (MEETINGS / "no sound.md").write_text("# Ideas\n")
        self.assertEqual(again.note_of(self.session).name, "renamed.md")
        self.note.write_text(self.text)  # two of one recording: the one that done.json names
        self.assertEqual(again.note_of(self.session).name, NAME)


def pretend(text=None, answers=True, says="[1]", none=False):
    """The speech service, as far as write() uses it."""
    svc = types.SimpleNamespace(MEETINGS_DIR=MEETINGS, OWNER="Ingrid", log=lambda m: None)

    def llm(messages, **kw):
        if not answers:
            raise OSError("away")
        return says

    def process(session):
        svc.seen = {f.name: f.is_symlink() for f in session.iterdir()}
        svc.meta = json.loads((session / "meta.json").read_text())
        svc.summarize()
        if none:
            return None
        (session / "voices.json").write_text("{}")
        out = svc.MEETINGS_DIR / "2026-12-18 1000 Zoom - Prices.md"
        out.write_text((text or note("Prices", [(" ", "Ingrid: book the room")], OTHERS)).replace(str(AUDIO / SESSION), str(session)))
        (session / "done.json").write_text("{}")
        return out
    svc.llm, svc.process_meeting, svc.summarize = llm, process, lambda: None
    return svc


class Writing(Files):
    def write(self, svc):
        said = []
        with tempfile.TemporaryDirectory() as t:
            try:
                return again.write(self.session, Path(t), svc, said.append)
            finally:
                self.said = [s["step"] for s in said]

    def test_all_of_it(self):
        (self.session / "who.jsonl").write_text("{}")
        svc = pretend()
        done = self.write(svc)
        self.assertEqual(self.files(), ["2026-12-18 1000 Zoom - Prices.md"])
        text = (MEETINGS / self.files()[0]).read_text()
        self.assertIn(f"audio: `{self.session}`", text)  # the real one
        self.assertEqual(boxes(text), ["- [x] Ingrid: book the room"])  # "Me" was she before
        self.assertEqual({k: done[k] for k in ("at", "with", "back", "seconds")}, {"at": 5, "with": again.WITH, "back": False, "seconds": 60})
        self.assertEqual(svc.seen, {"mic.pcm": True, "system.pcm": True, "who.jsonl": False, "meta.json": False})
        self.assertEqual(time.localtime(svc.meta["started"])[:5], (2026, 12, 18, 10, 0))  # by the folder's name, when nothing else says it
        self.assertTrue((self.session / "voices.json").exists())
        self.assertEqual(self.said, ["Writing the notes", again.PLACING])
        self.assertEqual(json.loads((self.session / "done.json").read_text())["note"], str(MEETINGS / self.files()[0]))

    def test_the_note_is_as_it_was(self):
        done = (self.session / "done.json").read_bytes()
        for svc, why in ((pretend(answers=False), "not answering"), (pretend(none=True), "No speech"),
                         (pretend(note(said=OTHERS[:1])), "Much less"), (pretend("_Summary unavailable (x)"), "no summary")):
            with self.subTest(why), self.assertRaisesRegex(again.Failed, why):
                self.write(svc)
            self.assertEqual((self.files(), self.note.read_text(), (self.session / "done.json").read_bytes()), ([NAME], self.text, done))

    def test_without_sound(self):
        for f in self.session.glob("*.pcm"):
            f.unlink()
        with self.assertRaisesRegex(again.Failed, "deleted"):
            self.write(pretend())


PROGRAM = '''import json, sys, time, pathlib
session = pathlib.Path(sys.argv[1])
how = (session / "how").read_text() if (session / "how").exists() else ""
with open(session.parent / "ran", "a") as f: f.write(session.name + "\\n")
print("a line of some library", flush=True)
print(json.dumps({"step": "Transcribing"}), flush=True)
if how == "slow": time.sleep(30)
if how == "crash": sys.exit(9)
if how == "bad": print(json.dumps({"error": "No speech was found."})); sys.exit(1)
print(json.dumps({"done": {}}), flush=True)
'''


class InLine(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=str(HOME)))
        self.audio, self.why, self.first = self.home / ".audio", "", []
        self.audio.mkdir()
        (self.home / "program.py").write_text(PROGRAM)
        for patch in (mock.patch.object(again, "SETTLE_S", 0), mock.patch.object(again.Desk, "program", [sys.executable, str(self.home / "program.py")])):
            patch.start()
            self.addCleanup(patch.stop)
        self.desk = again.Desk(lambda: self.audio, lambda: self.why, self.first.append, lambda m: None)

    def meeting(self, name, how="", sound=True, written=True, **done):
        d = self.audio / name
        d.mkdir()
        (d / "how").write_text(how)
        if sound:
            (d / "mic.pcm").write_bytes(b"\0" * 32000 * 20)
        (d / "done.json").write_text(json.dumps(done))
        if written:
            (self.home / f"{name}.md").write_text(note(session=name))
        return d

    def until(self, what, seconds=10):
        end = time.time() + seconds
        while not what():
            self.assertLess(time.time(), end, "it did not happen")
            time.sleep(0.02)

    def ran(self):
        f = self.audio / "ran"
        return f.read_text().split() if f.exists() else []

    def test_one_after_the_other(self):
        for n in ("a", "b", "c"):
            self.meeting(n)
        self.desk.start()
        code, said = self.desk.post({"write": ["b", "a"]})
        self.assertEqual((code, said["of"]), (200, 2))
        self.until(lambda: not self.desk.waiting)
        self.assertEqual(self.ran(), ["b", "a"])
        self.assertFalse(list(self.audio.glob("*/again.json")))

    def test_all_older_ones(self):
        self.meeting("20261201-1")
        self.meeting("20261203-1")
        self.meeting("20261202-1", **{"with": again.WITH})   # written with what there is today
        self.meeting("20261204-1", sound=False)
        self.why = "call"
        self.assertEqual(self.desk.post({"write": "older"})[1]["waiting"], ["20261203-1", "20261201-1"])

    def test_never_during_a_call(self):
        self.meeting("a", "slow")
        self.why = "call"
        self.desk.start()
        self.desk.post({"write": ["a"]})
        time.sleep(1.2)
        said = self.desk.state()
        self.assertEqual((self.ran(), said["now"], said["why"], said["waiting"]), ([], {}, "call", ["a"]))
        self.why = ""
        self.until(lambda: self.desk.now.get("step") == "Transcribing")
        self.why = "call"  # one begins: it is stopped at once, and begun anew afterwards
        self.until(lambda: not self.desk.now, 3)
        self.assertEqual(self.desk.waiting, ["a"])
        (self.audio / "a" / "how").write_text("")
        self.why = ""
        self.until(lambda: not self.desk.waiting)
        self.assertEqual(self.ran(), ["a", "a"])

    def test_stop(self):
        for n in ("a", "b"):
            self.meeting(n, "slow")
        self.desk.start()
        self.desk.post({"write": ["a", "b"]})
        self.until(lambda: self.desk.now.get("step"))
        self.desk.post({"stop": True})
        self.until(lambda: not self.desk.now, 3)
        self.assertEqual((self.desk.waiting, list(self.audio.glob("*/again.json"))), ([], []))
        self.assertEqual(self.desk.state()["meetings"]["a"]["failed"], "")

    def test_failures_are_said_and_the_next_one_goes_on(self):
        for n, how in (("a", "crash"), ("b", "bad"), ("c", "")):
            self.meeting(n, how)
        self.desk.start()
        self.desk.post({"write": ["a", "b", "c"]})
        self.until(lambda: not self.desk.waiting)
        said = self.desk.state()["meetings"]
        self.assertEqual([said[n]["failed"] for n in "abc"], ["It stopped in the middle.", "No speech was found.", ""])
        self.desk.post({"forget": "a"})
        self.assertEqual(self.desk.state()["meetings"]["a"]["failed"], "")

    def test_after_a_restart(self):
        self.meeting("a")
        self.meeting("b")
        self.meeting("c")
        (self.audio / "b" / "again.json").write_text(json.dumps({"asked": 1, "tries": 1}))
        (self.audio / "a" / "again.json").write_text(json.dumps({"asked": 2, "tries": 0}))
        (self.audio / "c" / "again.json").write_text(json.dumps({"asked": 0, "tries": 2}))  # it ended the service twice
        self.desk.start()
        self.until(lambda: not self.desk.waiting)
        self.assertEqual((self.ran(), self.desk.state()["meetings"]["c"]["failed"]), (["b", "a"], "It was interrupted twice."))

    def test_refused(self):
        self.meeting("a", sound=False)
        self.meeting("new", written=False)
        for body in ({"write": ["a"]}, {"write": ["../.audio"]}, {"write": [".."]}, {"write": ["nobody"]}, {"back": "a"}, []):
            code, said = self.desk.post(body)
            self.assertEqual((code, bool(said["error"])), (409, True), body)
        self.desk.post({"write": ["new"]})
        self.assertEqual((self.first, self.desk.waiting), ([self.audio / "new"], []))  # it has no note yet: the usual way

    def test_how_long(self):
        d = self.meeting("a")
        (d / "mic.pcm").write_bytes(b"")
        with open(d / "system.pcm", "wb") as f:
            f.truncate(32000 * 3600)
        one = self.desk.state()["meetings"]["a"]
        self.assertEqual((one["seconds"], one["takes"]), (3600, round(again.TAKES[0] + 3600 * again.TAKES[1])))
        self.meeting("b", took=3 * (again.TAKES[0] + 1000 * again.TAKES[1]), seconds=1000)  # this Mac is slower
        self.assertEqual(self.desk.state()["meetings"]["a"]["takes"], 3 * one["takes"])

    def test_a_recording_nobody_told_us_of(self):
        d = self.meeting("a")
        self.assertFalse(again.being_recorded(self.audio))
        (d / "recording").touch()
        self.assertTrue(again.being_recorded(self.audio))
        os.utime(d / "mic.pcm", (1, 1))  # left behind by a crash
        self.assertFalse(again.being_recorded(self.audio))


class Service(Files):
    """The real speech service with the programs and the model stood in for, from the request to the note."""
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("righthand_speech_service", REPO / "asr" / "service.py")
        cls.svc = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.svc
        with mock.patch.dict(sys.modules, {"numpy": mock.MagicMock(), "soundfile": mock.MagicMock()}), mock.patch.object(threading.Thread, "start"):
            spec.loader.exec_module(cls.svc)
        cls.svc.log = lambda m: None

    def test_its_own_process_meeting(self):
        real = subprocess.run

        def run(cmd, **kw):
            if cmd[0] == "/bin/cp":
                return real(cmd, **kw)
            out = {"spans": []} if cmd[2].endswith("speakers.py") else {
                "me": [{"start": 20, "end": 30, "text": B}, {"start": 60, "end": 70, "text": D}], "others": [{"start": 0, "end": 10, "text": A}, {"start": 40, "end": 50, "text": C}]}
            return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")
        self.note.write_text(self.text.replace("Others:**", "Priya:**"))
        svc = self.svc
        said = []
        with mock.patch.object(svc.subprocess, "run", run), mock.patch.object(svc, "llm", lambda *a, **k: "TITLE: Prices\n## Action items\n- [ ] Me: book the room"), \
                mock.patch.multiple(svc, **{n: getattr(svc, n) for n in ("MEETINGS_DIR", *again.STEPS)}), tempfile.TemporaryDirectory() as t:
            again.write(self.session, Path(t), svc, said.append)
        text = (MEETINGS / "2026-12-18 1000 Zoom - Prices.md").read_text()
        self.assertEqual((text.count("Priya:**"), boxes(text)), (2, ["- [x] Me: book the room"]))
        self.assertEqual([s["step"] for s in said], ["Listening for who is speaking", "Transcribing", "Writing the notes", again.PLACING])

    def test_busy(self):
        svc = self.svc
        self.assertEqual(svc.busy(), "")
        with mock.patch.object(svc, "live", mock.Mock(state=lambda: {"active": True})):
            self.assertEqual(svc.busy(), "call")
        with mock.patch.dict(svc.current_job, name="x"):
            self.assertEqual(svc.busy(), "notes")

    def test_route(self):
        srv = self.svc.ThreadingHTTPServer(("127.0.0.1", 0), self.svc.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def ask(method, body=None, **headers):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            c.request(method, "/again", json.dumps(body) if body else None, headers)
            r = c.getresponse()
            said = r.status, json.loads(r.read())
            c.close()
            return said
        code, said = ask("GET")
        self.assertEqual((code, list(said["meetings"]), said["meetings"][SESSION]["older"]), (200, [SESSION], True))
        for headers in ({"Origin": "https://example.com"}, {"Host": "example.com"}):
            self.assertEqual((ask("GET", **headers)[0], ask("POST", {"write": [SESSION]}, **headers)[0]), (403, 403))
        self.assertEqual(ask("POST", {"write": [SESSION]})[1]["waiting"], [SESSION])  # nobody works them off here
        self.assertEqual(ask("POST", {"back": SESSION}), (409, {"error": "It is being written up again right now."}))
        self.assertEqual(ask("POST", {"stop": SESSION})[1]["waiting"], [])


if __name__ == "__main__":
    unittest.main(verbosity=1)

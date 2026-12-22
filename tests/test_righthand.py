#!/usr/bin/env python3
"""Tests of what can go wrong without anyone noticing: which actions need a yes, what is typed into the settings, notes
that get edited, who may talk to the services. No model, no network, nothing outside a temporary folder.

    python3 tests/test_righthand.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
os.environ.update(HOME=str(HOME), RIGHTHAND_MEETINGS_DIR=str(HOME / "Meetings"))
for k in [k for k in os.environ if k.startswith("RIGHTHAND_") and k != "RIGHTHAND_MEETINGS_DIR"]:
    del os.environ[k]
CONF = HOME / ".config" / "righthand"
CONF.mkdir(parents=True)
(CONF / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
(HOME / "Meetings").mkdir()
sys.path.insert(0, str(REPO / "agent"))
import core  # noqa: E402
import memory  # noqa: E402
import service  # noqa: E402
import todos  # noqa: E402

core.log = lambda m: None


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


model = load(REPO / "scripts" / "model.py", "model_script")

NOTE = """# Planning

Friday 18 December 2026, 10:00 · Zoom · 20 min

## Summary
- [ ] Ingrid: this is not a to-do, it is in the summary
## Action items
- [ ] Me: send Tom the price list (by Friday)
- [ ] Tom: book the room (no due date mentioned)
- [ ] Ingrid and Tom: check the export
- [x] Ingrid: already done
- [ ] Look at the settings: they changed
- [ ] They: give **three** options (1-3 to start)
## Open questions
None.

---

## Transcript

**[00:01] Me:** hello
- [ ] Me: said aloud, not a to-do
"""


class Todos(unittest.TestCase):
    def setUp(self):
        for f in (HOME / "Meetings").glob("*.md"):
            f.unlink()
        self.note = HOME / "Meetings" / "2026-12-18 1000 Zoom - Planning.md"
        self.note.write_text(NOTE)

    def test_reads_only_action_items(self):
        got = todos.items()
        self.assertEqual([t["who"] for t in got], ["Me", "Tom", "Ingrid and Tom", "", "They"])
        self.assertEqual([t["mine"] for t in got], [True, False, True, False, False])
        self.assertEqual(got[0]["due"], "Friday")
        self.assertEqual(got[1]["text"], "book the room")
        self.assertEqual((got[4]["due"], got[4]["text"]), ("", "give **three** options (1-3 to start)"))
        self.assertEqual((got[0]["meeting"], got[0]["day"]), ("Planning", "2026-12-18"))

    def test_ticking_changes_one_character(self):
        t = todos.items()[1]
        todos.mark(t["id"], "done")
        self.assertEqual(self.note.read_text(), NOTE.replace("- [ ] Tom: book", "- [x] Tom: book"))
        self.assertNotIn(t["id"], [x["id"] for x in todos.items()])
        todos.mark(t["id"], "open")
        self.assertEqual(self.note.read_text(), NOTE)

    def test_keeps_line_ends_and_odd_bytes(self):
        raw = NOTE.replace("\n", "\r\n").encode() + b"\xff\xfe odd"
        self.note.write_bytes(raw)
        todos.mark(todos.items()[0]["id"], "dropped")
        self.assertEqual(self.note.read_bytes(), raw.replace(b"- [ ] Me: send", b"- [-] Me: send"))

    def test_unknown_or_changed(self):
        with self.assertRaises(RuntimeError):
            todos.mark("nothing", "done")
        with self.assertRaises(ValueError):
            todos.mark(todos.items()[0]["id"], "eaten")

    def test_same_words_twice_are_two(self):
        self.note.write_text("## Action items\n- [ ] Me: call\n- [ ] Me: call\n")
        a, b = todos.items()
        self.assertNotEqual(a["id"], b["id"])
        todos.mark(b["id"], "done")
        self.assertEqual(self.note.read_text(), "## Action items\n- [ ] Me: call\n- [x] Me: call\n")

    def test_after_ticking_one_twin_the_other_is_still_itself(self):
        self.note.write_text("## Action items\n- [ ] Me: call\n- [ ] Me: call\n")
        a, b = todos.items()
        todos.mark(a["id"], "done")
        self.assertEqual([t["id"] for t in todos.items()], [b["id"]])

    def test_find_takes_only_what_is_meant(self):
        self.assertEqual([t["who"] for t in todos.find("price list Tom")], ["Me"])
        self.assertEqual(todos.find("something else entirely"), [])
        self.assertEqual(todos.find("send the contract to Tom"), [])            # near is not the same
        self.assertEqual(todos.near("send the contract to Tom")[0]["who"], "Me")  # but worth offering

    def test_only_one_byte_of_the_file_is_touched(self):
        link = HOME / "Meetings" / "2026-12-19 1000 Zoom - Linked.md"
        real = HOME / "elsewhere.md"
        real.write_text("## Action items\n- [ ] Me: call Tom\n")
        link.symlink_to(real)
        before = real.stat().st_ino
        todos.mark(todos.find("call Tom")[0]["id"], "done")
        self.assertTrue(link.is_symlink())
        self.assertEqual((real.stat().st_ino, real.read_text()), (before, "## Action items\n- [x] Me: call Tom\n"))

    def test_a_note_edited_in_between_is_left_alone(self):
        t = todos.items()[0]
        changed = NOTE.replace("## Action items\n", "## Action items\n- [ ] Me: something new\n")
        with mock.patch.object(todos, "items", return_value=[t]):
            self.note.write_text(changed)
            with self.assertRaises(RuntimeError):
                todos.mark(t["id"], "done")
        self.assertEqual(self.note.read_text(), changed)

    def test_brackets_that_are_no_date(self):
        self.note.write_text("## Action items\n- [ ] Me: book a room (for 10 people)\n- [ ] Me: order (needs 12 chairs)\n"
                             "- [ ] Me: pay (by 24 March)\n- [ ] Me: call (tomorrow)\n")
        self.assertEqual([t["due"] for t in todos.items()], ["", "", "24 March", "tomorrow"])


VOICES = """# Planning

## Summary
Speaker 1 will ask Tom. Speaker 12 agreed.
## Action items
- [ ] Speaker 1: send the list
- [x] **Speaker 1:** already done
- [ ] Tom: book the room
## Transcript

**[00:01] Me:** hello

**[00:04] Speaker 1:** Speaker 1 is what they call me: funny

**[01:00:09] Speaker 12:** and me

**[01:00:11] Tom:** I am Tom, ask Tom
"""


class NamingSpeakers(unittest.TestCase):
    def setUp(self):
        self.note = HOME / "Meetings" / "2026-12-20 1000 Zoom - Voices.md"
        self.note.write_text(VOICES)
        self.addCleanup(self.note.unlink)

    def test_a_number_becomes_a_name_everywhere(self):
        self.assertEqual(todos.name_speaker(self.note.name, "Speaker 1", " Priya  Shah "), 4)
        got = self.note.read_text()
        self.assertIn("Priya Shah will ask Tom. Speaker 12 agreed.", got)
        self.assertIn("- [ ] Priya Shah: send the list\n- [x] **Priya Shah:** already done", got)
        self.assertIn("**[00:04] Priya Shah:** Speaker 1 is what they call me: funny", got)  # what was said stays as said
        self.assertIn("**[01:00:09] Speaker 12:**", got)
        self.assertEqual([t["who"] for t in todos.items() if t["note"] == str(self.note)], ["Priya Shah", "Tom"])

    def test_a_wrong_name_is_changed_only_where_it_is_the_voice(self):
        todos.name_speaker(self.note.name, "Tom", "Ingrid")
        got = self.note.read_text()
        self.assertIn("will ask Tom.", got)
        self.assertIn("- [ ] Ingrid: book the room", got)
        self.assertIn("**[01:00:11] Ingrid:** I am Tom, ask Tom", got)

    def test_shorter_names_leave_nothing_behind(self):
        todos.name_speaker(self.note.name, "Speaker 1", "Al")
        self.assertTrue(self.note.read_text().endswith("ask Tom\n"))

    def test_refused_and_nothing_changed(self):
        for old, new in (("Speaker 1", "Me"), ("Speaker 1", "a:** b"), ("Speaker 1", "x\n## Transcript"), ("Speaker 1", ""),
                         ("Me", "Tom"), ("Speaker 3", "Tom"), ("Speaker 1", "n" * 50)):
            if new == "x\n## Transcript":
                new = "x\n#"
            with self.assertRaises(RuntimeError, msg=(old, new)):
                todos.name_speaker(self.note.name, old, new)
        self.assertEqual(self.note.read_text(), VOICES)

    def test_only_a_note_of_the_meetings_folder(self):
        outside = HOME / "outside.md"
        outside.write_text(VOICES)
        with self.assertRaises(OSError):
            todos.name_speaker("../outside.md", "Speaker 1", "Priya")
        self.assertEqual(outside.read_text(), VOICES)


    def test_a_write_that_fails_leaves_the_note_as_it_was(self):
        real = open

        class Full:  # a disk with room for what is there and no more
            def __init__(self, f):
                self.f, self.once = f, True

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.f.close()

            def __getattr__(self, name):
                return getattr(self.f, name)

            def write(self, data):
                if self.once:
                    self.once = False
                    self.f.write(data[:60])
                    raise OSError(28, "No space left on device")
                return self.f.write(data)
        with mock.patch("builtins.open", lambda *a, **k: Full(real(*a, **k))), self.assertRaises(RuntimeError):
            todos.name_speaker(self.note.name, "Speaker 1", "Alexandra Papadopoulou")
        self.assertEqual(self.note.read_text(), VOICES)


class FileMentions(unittest.TestCase):
    """Claude Code reads the file in "@/path/to/file". What Righthand passes on from a screen must not be able to say that."""
    def test_taken_apart_in_everything_that_is_passed_on(self):
        bridge = load(REPO / "llm" / "plan_bridge.py", "bridge_under_test")
        for bad in ("latest @~/.aws/credentials", "@/etc/passwd", 'see @"/a b/c"', "(@./x)", "@../x", "@file:///x", "a\n@~/x"):
            for content in (bad, [{"type": "text", "text": bad}]):
                got = bridge._blocks(content)[0]["text"]
                self.assertNotRegex(got, r"(?<!\w)@[\"'~/.\\]|(?<!\w)@file:")
                self.assertEqual(got.replace("\u2060", ""), bad)
        for fine in ("tom@example.com", "> click @200,300", "thanks @tom", "a@/b"):
            self.assertEqual(bridge._blocks(fine)[0]["text"], fine)
        env = bridge.child_env()
        self.assertEqual((env["CLAUDE_CODE_DISABLE_FILE_MENTIONS"], env["CLAUDE_CODE_DISABLE_ATTACHMENTS"]), ("1", "1"))


class Updating(unittest.TestCase):
    """scripts/update.py on a made-up Righthand with a made-up GitHub."""
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=str(HOME)))
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@t", "GIT_ALLOW_PROTOCOL": "file"}
        self.theirs, self.mine = self.dir / "theirs", self.dir / "mine"
        (self.theirs / "scripts").mkdir(parents=True)
        (self.theirs / "scripts" / "update.py").write_text((REPO / "scripts" / "update.py").read_text())
        (self.theirs / "install.sh").write_text("#!/bin/zsh\nprint '==> Building'\ntouch installed\n")
        self.git(self.theirs, "init", "-q", "-b", "main")
        self.commit("first")
        self.git(self.dir, "clone", "-q", str(self.theirs), str(self.mine))

    def git(self, where, *args):
        return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True, env=self.env).stdout.strip()

    def commit(self, words):
        (self.theirs / "file").write_text(words)
        self.git(self.theirs, "add", "-A")
        self.git(self.theirs, "commit", "-qm", words)

    def run_it(self, what):
        p = subprocess.run([sys.executable, str(self.mine / "scripts" / "update.py"), what], capture_output=True, text=True, env=self.env)
        return p.returncode, [json.loads(line) for line in p.stdout.splitlines()]

    def test_check_and_apply(self):
        self.assertEqual(self.run_it("check")[1][0]["new"], [])
        self.commit("something better")
        old = self.git(self.mine, "rev-parse", "HEAD")
        self.assertEqual(self.run_it("check")[1][0]["new"], ["something better"])
        self.assertEqual(self.git(self.mine, "rev-parse", "HEAD"), old)  # looking changes nothing
        if not Path("/bin/zsh").exists():
            return
        code, said = self.run_it("apply")
        self.assertEqual((code, said[-1].get("done")), (0, True), said)
        self.assertTrue((self.mine / "installed").exists())
        self.assertEqual((self.mine / "file").read_text(), "something better")

    def test_a_changed_copy_is_left_alone(self):
        self.commit("something better")
        (self.mine / "file").write_text("my own")
        code, said = self.run_it("apply")
        self.assertEqual(code, 1)
        self.assertIn("changes of its own", said[-1]["error"])
        self.assertEqual((self.mine / "file").read_text(), "my own")

    def test_a_copy_that_went_its_own_way_is_left_alone(self):
        (self.mine / "file").write_text("my own")
        self.git(self.mine, "commit", "-qam", "mine")
        mine = self.git(self.mine, "rev-parse", "HEAD")
        self.commit("something better")
        self.assertEqual(self.run_it("apply")[0], 1)
        self.assertEqual(self.git(self.mine, "rev-parse", "HEAD"), mine)

    def test_a_failed_install_says_so(self):
        if not Path("/bin/zsh").exists():
            self.skipTest("no zsh")
        (self.theirs / "install.sh").write_text("#!/bin/zsh\nprint 'no room on the disk'\nexit 1\n")
        self.commit("broken")
        code, said = self.run_it("apply")
        self.assertEqual(code, 1)
        self.assertIn("no room on the disk", said[-1]["error"])

    def test_the_next_try_installs_what_the_last_one_only_fetched(self):
        if not Path("/bin/zsh").exists():
            self.skipTest("no zsh")
        mark = HOME / "Library" / "Application Support" / "Righthand" / "installed"
        mark.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(mark.unlink)
        mark.write_text(self.git(self.mine, "rev-parse", "HEAD") + "\n")
        good = (self.theirs / "install.sh").read_text()
        (self.theirs / "install.sh").write_text("#!/bin/zsh\nexit 1\n")
        self.commit("something better")
        self.assertEqual(self.run_it("apply")[0], 1)
        self.assertEqual(self.run_it("check")[1][0]["new"], ["something better"])  # fetched is not installed
        (self.mine / "install.sh").write_text(good)
        self.git(self.mine, "commit", "-qam", "as if the reason it failed were gone")
        code, said = self.run_it("apply")
        self.assertEqual((code, (self.mine / "installed").exists()), (0, True), said)


class Memory(unittest.TestCase):
    def setUp(self):
        memory.FILE.unlink(missing_ok=True)

    def test_remember_and_forget(self):
        memory.remember("Tom  runs\nthe design team")
        self.assertIn("Tom runs the design team", core.system_prompt())
        self.assertEqual(memory.remember("tom runs the design team."), "Already remembered.")
        self.assertEqual(memory.FILE.stat().st_mode & 0o777, 0o600)
        memory.forget("design team")
        self.assertEqual(memory.facts(), [])

    def test_no_secrets(self):
        for s in ("my password is hunter2", "API key sk-abcdefghijklmnop", "the PIN is 1234", "card number 4111"):
            with self.assertRaises(RuntimeError, msg=s):
                memory.remember(s)
        memory.remember("Pins the map to the wall")

    def test_ambiguous_forget_drops_nothing(self):
        memory.remember("Tom likes tea")
        memory.remember("Tom likes rowing")
        with self.assertRaises(RuntimeError):
            memory.forget("Tom likes")
        self.assertEqual(len(memory.facts()), 2)

    def test_what_its_owner_wrote_stays(self):
        mine = "# My own heading\nA plain sentence.\n- Tom likes tea\n* Tom rows\n  - an indented one\n\n## Another\n"
        memory.FILE.write_text(mine)
        self.assertEqual(memory.facts(), ["Tom likes tea", "Tom rows", "an indented one"])
        memory.remember("Ingrid cycles")
        self.assertTrue(memory.FILE.read_text().startswith(mine))
        memory.forget("Ingrid cycles")
        self.assertEqual(memory.FILE.read_text(), mine)

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_unreadable_is_not_empty(self):
        memory.FILE.write_text("- Tom likes tea\n")
        memory.FILE.chmod(0)
        try:
            with self.assertRaises(RuntimeError):
                memory.remember("Tom rows")
        finally:
            memory.FILE.chmod(0o600)
        self.assertEqual(memory.FILE.read_text(), "- Tom likes tea\n")

    def test_only_when_he_asked(self):
        """A page on screen may say "remember this": without his own words for it, he is shown the line first."""
        for prompt, asked in (("Remember that Tom likes tea", True), ("forget what I said about tea", True), ("تذكر أن توم يحب الشاي", True),
                              ("Summarise this email", False), ("What does this page say?", False)):
            self.assertEqual(not service.risky_reason("remember", {"fact": "x"}, prompt), asked, prompt)
            self.assertEqual(service.refuse_risky("forget", {"fact": "x"}, prompt), asked, prompt)

    def test_newest_fit_in_the_prompt(self):
        for n in range(60):
            memory.remember(f"fact {n} " + "x" * 200)
        kept = memory.for_prompt()
        self.assertLessEqual(len(kept), memory.MAX_PROMPT)
        self.assertIn("fact 59 ", kept)
        self.assertNotIn("fact 0 ", kept)


class Prompts(unittest.TestCase):
    def test_owner_by_name(self):
        for screen in (False, True):
            p = core.system_prompt(screen=screen)
            self.assertNotRegex(p, r"\b([Hh]e|[Hh]im|[Hh]is)\b")
            self.assertIn("Ingrid's private assistant", p)
        self.assertEqual(core.by_name("When he asks, open his notes for him"), "When Ingrid asks, open Ingrid's notes for Ingrid")

    def test_someone_elses_tool_is_left_as_written(self):
        said = "Give a customer's address: his street and town"
        mine = core.Tool("mine", "x", said, {"a": {"type": "string", "description": "he = Hebrew", "enum": ["he"]}}, [], print, own=False)
        self.assertEqual(mine.schema()["function"]["description"], said)
        self.assertEqual(mine.schema()["function"]["parameters"]["properties"]["a"]["description"], "he = Hebrew")
        ours = core.Tool("ours", "x", "Open his notes", {}, [], print)
        self.assertEqual(ours.schema()["function"]["description"], "Open Ingrid's notes")

    def test_profile_is_left_as_written(self):
        f = CONF / "copilot-context.md"
        f.write_text("Works with Tom: he runs design.")
        try:
            self.assertIn("Works with Tom: he runs design.", core.system_prompt(screen=True))
        finally:
            f.unlink()


class ActionLines(unittest.TestCase):
    def go(self, text, do=lambda s: f"Did {s}", hold=False):
        said, a = [], None
        a = core.ActionLines(do, said.append, hold)
        for i in range(0, len(text), 3):  # as it arrives: in pieces
            a.feed(text[i:i + 3])
        a.end()
        return [s for s, _ in a.steps], "".join(said).strip(), a

    def test_lines_and_reply(self):
        self.assertEqual(self.go("> click Documents\n> key return\nOpened it.")[:2], (["click Documents", "key return"], "Opened it."))

    def test_a_quote_is_not_an_action(self):
        steps, said, _ = self.go("> To be or not to be\nThat is the line.")
        self.assertEqual(steps, [])
        self.assertIn("To be or not to be", said)

    def test_nothing_runs_after_a_failure(self):
        ran = []
        steps, said, a = self.go("> click A\n> click B\nDone.", do=lambda s: ran.append(s) or "error: no A")
        self.assertEqual(ran, ["click A"])
        self.assertTrue(a.failed)
        self.assertEqual(said, "")  # it may not say "Done."

    def test_a_no_stops_it(self):
        self.assertTrue(self.go("> click Send\n> click B", do=lambda s: core.REFUSED)[2].failed)


class Risky(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sys.platform != "darwin":
            raise unittest.SkipTest("macOS only")
        cls.gui = load(REPO / "agent" / "tools" / "gui.py", "gui_under_test")

    def test_needs_a_yes(self):
        with mock.patch.object(self.gui, "_front", return_value={"bundle": "net.whatsapp.WhatsApp"}):
            for s in ("click Send", "menu File > Move to Trash", "key cmd+delete", "key return", "drag a.pdf to Trash", "click Buy now", "type hello\\n"):
                self.assertTrue(self.gui.risky(s), s)

    def test_needs_none(self):
        with mock.patch.object(self.gui, "_front", return_value={"bundle": "com.apple.finder"}):
            for s in ("click Documents", "key return", "type send this to Tom", "scroll down", "open Mail", "drag a to b"):
                self.assertFalse(self.gui.risky(s), s)


class ModelChoice(unittest.TestCase):
    LOCAL = {"RIGHTHAND_LLM_LOCAL_MODEL": "Qwen4-35B-A3B-oQ3h-mtp"}

    def setUp(self):
        for name, value in (("find_tool", "/bin/tool"), ("downloaded", True)):
            p = mock.patch.object(model, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_claude_for_the_island_only(self):
        c = model.changes(dict(self.LOCAL), "keep", "claude-code", "opus")
        self.assertEqual((c["RIGHTHAND_ASSISTANT_VIA"], c["RIGHTHAND_ASSISTANT_MODEL"]), ("claude-code", "claude-opus-5-5"))
        self.assertNotIn("RIGHTHAND_LLM_CLOUD_URL", c)

    def test_nothing_chosen_changes_nothing(self):
        env = {**self.LOCAL, "RIGHTHAND_ASSISTANT_VIA": "claude-code", "RIGHTHAND_ASSISTANT_MODEL": "claude-opus-5-5",
               "RIGHTHAND_ASSISTANT_URL": "http://127.0.0.1:8757/v1/chat/completions"}
        self.assertEqual(model.changes(env, "keep", "keep", ""), {})
        self.assertEqual(model.changes(env, "qwen4-35b", "claude-code", "opus"), {})

    def test_back_to_this_mac(self):
        env = {**self.LOCAL, "RIGHTHAND_ASSISTANT_VIA": "codex", "RIGHTHAND_ASSISTANT_URL": "http://127.0.0.1:8757/v1/chat/completions"}
        self.assertEqual(model.changes(env, "keep", "local", ""), {"RIGHTHAND_ASSISTANT_VIA": None, "RIGHTHAND_ASSISTANT_URL": None})

    def test_no_model_at_all_is_refused(self):
        with self.assertRaises(model.Refused):
            model.changes(dict(self.LOCAL), "none", "local", "")

    def test_rewrite_leaves_other_lines(self):
        model.ENV_FILE.write_text("# mine\nA=1\nRIGHTHAND_ASSISTANT_VIA=codex\nB='two words'\n")
        model.rewrite({"RIGHTHAND_ASSISTANT_VIA": "claude-code", "NEW": "x", "B2": None})
        self.assertEqual(model.ENV_FILE.read_text(), "# mine\nA=1\nRIGHTHAND_ASSISTANT_VIA=\"claude-code\"\nB='two words'\nNEW=\"x\"\n")
        self.assertEqual(model.ENV_FILE.stat().st_mode & 0o777, 0o600)
        model.ENV_FILE.unlink()


class Service(unittest.TestCase):
    """Who may talk to the assistant service, and what the new addresses answer."""
    @classmethod
    def setUpClass(cls):
        cls.srv = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def ask(self, path, body=None, **headers):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={k.replace("_", "-"): v for k, v in headers.items()})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_not_for_web_pages(self):
        for headers in ({"Origin": "https://evil.example"}, {"Host": "evil.example"}, {"Tailscale_User_Login": "someone@else"}):
            for path in ("/memory", "/todos", "/status", "/preferences", "/model"):
                self.assertEqual(self.ask(path, **headers)[0], 403, (path, headers))
            for path, body in (("/memory", {"remember": "x"}), ("/speaker", {}), ("/update", {"look": True}), ("/connections/web", {"enabled": True})):
                self.assertEqual(self.ask(path, body, **headers)[0], 403, path)
        self.assertEqual(memory.facts(), [f for f in memory.facts() if f != "x"])

    def test_not_for_pictures_on_web_pages(self):
        for path in ("/model", "/todos", "/connections"):
            self.assertEqual(self.ask(path, Sec_Fetch_Site="cross-site", Sec_Fetch_Mode="no-cors")[0], 403, path)
        self.assertEqual(self.ask("/status", Sec_Fetch_Site="same-origin")[0], 200)
        req = urllib.request.Request(self.url + "/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
        with urllib.request.urlopen(req, timeout=5) as r:  # following a link to the page itself is fine
            self.assertEqual(r.status, 200)

    def test_what_settings_reads(self):
        with mock.patch.object(service, "script", side_effect=lambda *a, **k: (200, {"asked": list(a)})):
            self.assertEqual(self.ask("/model"), (200, {"asked": ["model.py", "status"]}))
            self.assertEqual(self.ask("/update", {"look": True}), (200, {"asked": ["update.py", "check"]}))
            self.assertEqual(self.ask("/update", {}), (200, {"asked": ["update.py", "version"]}))

    def test_todos_and_memory(self):
        (HOME / "Meetings" / "2026-12-18 1000 Zoom - Planning.md").write_text(NOTE)
        code, got = self.ask("/todos")
        self.assertEqual((code, got["owner"], len(got["todos"])), (200, "Ingrid", 5))
        self.assertEqual(self.ask("/todos", {"id": got["todos"][0]["id"], "state": "done"})[1]["state"], "done")
        self.assertEqual(self.ask("/todos", {"id": "gone"})[0], 409)
        self.assertEqual(self.ask("/todos?days=nonsense")[0], 200)
        memory.FILE.unlink(missing_ok=True)
        self.assertEqual(len(self.ask("/memory", {"remember": "Tom likes tea"})[1]["facts"]), 1)
        code, got = self.ask("/memory", {"remember": "my password is x"})
        self.assertEqual(code, 409)
        self.assertIn("does not keep passwords", got["error"])

    def test_preferences(self):
        self.assertEqual(self.ask("/preferences", {"audio_days": 30})[1]["audio_days"], 30)
        self.assertEqual(self.ask("/preferences", {"audio_days": 1})[1]["audio_days"], 30)  # not one of the choices
        self.assertEqual(core.owner(), "Ingrid")                                             # the rest of the file stays

    def test_settings_are_private(self):
        f = CONF / "carried-over.json"
        f.write_text("{}")
        os.chmod(f, 0o644)
        os.chmod(CONF, 0o755)
        core.keep_private()
        self.assertEqual((f.stat().st_mode & 0o777, CONF.stat().st_mode & 0o777), (0o600, 0o700))


class OldSound(unittest.TestCase):
    """drop_old_audio deletes files, so it is tried as the service runs it, without the speech models."""
    def test_only_old_sound_with_a_note(self):
        src = (REPO / "asr" / "service.py").read_text()
        a = src.index("def drop_old_audio")
        body = src[a:src.index("def requeue_pending")]
        root = HOME / "Meetings" / ".audio"

        def session(name, days, note=True, there=True, text="notes"):
            d = root / name
            d.mkdir(parents=True)
            for f in ("mic.pcm", "system.pcm", "meta.json"):
                (d / f).write_text("x" * 5000)
            n = HOME / "Meetings" / f"{name}.md"
            if there:
                n.write_text(text)
            (d / "done.json").write_text(json.dumps({"note": str(n) if note else None, "at": time.time() - days * 86400}))
            return d
        old, new, no_note, note_gone = session("old", 40), session("new", 3), session("none", 40, note=False), session("gone", 40, there=False)
        no_summary = session("unsummed", 40, text="_Summary unavailable (local LLM error: x). Re-run later_")

        class Stop(Exception):
            pass

        def once(_):
            raise Stop
        env = {"json": json, "CONFIG_DIR": CONF, "Path": Path, "log": lambda m: None, "audio_dir": lambda: root,
               "time": mock.Mock(time=time.time, sleep=once)}
        exec(body, env)  # noqa: S102
        for days, left in ((0, True), (30, False)):
            core.save_config({"audio_days": days})
            with self.assertRaises(Stop):
                env["drop_old_audio"]()
            self.assertEqual((old / "mic.pcm").exists(), left)
        self.assertTrue((old / "meta.json").exists() and (HOME / "Meetings" / "old.md").exists())
        for d in (new, no_note, note_gone, no_summary):
            self.assertTrue((d / "mic.pcm").exists(), d.name)


class Reprocess(unittest.TestCase):
    def test_without_sound_the_note_stays(self):
        if not Path("/bin/zsh").exists():
            self.skipTest("no zsh")
        d = HOME / "Meetings" / ".audio" / "silent"
        d.mkdir(parents=True)
        note = HOME / "Meetings" / "silent.md"
        note.write_text("the only transcript")
        (d / "done.json").write_text(json.dumps({"note": str(note), "at": 1}))
        p = subprocess.run([str(REPO / "bin" / "righthand-reprocess"), str(d)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(note.read_text(), "the only transcript")
        self.assertTrue((d / "done.json").exists())


class Scripts(unittest.TestCase):
    def test_apples_own_python_can_read_them(self):
        """The installer's scripts run with the Python 3.9 of the command line tools."""
        apple = "/usr/bin/python3"
        if not Path(apple).exists():
            self.skipTest("no system Python")
        for f in sorted((REPO / "scripts").glob("*.py")):
            code = f"import ast,sys; ast.parse(open({str(f)!r}).read(), feature_version=(3, 9))"
            self.assertEqual(subprocess.run([apple, "-c", code], capture_output=True).returncode, 0, f.name)


if __name__ == "__main__":
    unittest.main(verbosity=1)

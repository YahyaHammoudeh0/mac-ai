#!/usr/bin/env python3
"""Tests of what can go wrong without anyone noticing: which actions need a yes, what is typed into the settings, notes
that get edited, who may talk to the services. No model, no network, nothing outside a temporary folder.

    python3 tests/test_righthand.py
"""
import atexit
import importlib.util
import json
import os
import shutil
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
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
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


# the updater asks the speech service whether a call is being recorded: not the one of the Mac these tests run on
NO_CALL = (REPO / "scripts" / "update.py").read_text().replace("http://127.0.0.1:8752/status", "http://127.0.0.1:9/status")


class Updating(unittest.TestCase):
    """scripts/update.py on a made-up Righthand with a made-up GitHub."""
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=str(HOME)))
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@t", "GIT_ALLOW_PROTOCOL": "file"}
        self.theirs, self.mine = self.dir / "theirs", self.dir / "mine"
        (self.theirs / "scripts").mkdir(parents=True)
        (self.theirs / "scripts" / "update.py").write_text(NO_CALL)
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

    def test_not_during_a_call(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Speech(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"live": "20261223-100000"}')
        srv = HTTPServer(("127.0.0.1", 0), Speech)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.commit("something better")
        old, mine = self.git(self.mine, "rev-parse", "HEAD"), self.mine / "scripts" / "update.py"
        mine.write_text(mine.read_text().replace("127.0.0.1:9/", f"127.0.0.1:{srv.server_port}/"))
        self.git(self.mine, "update-index", "--assume-unchanged", "scripts/update.py")
        code, said = self.run_it("apply")
        self.assertNotEqual(code, 0, said)
        self.assertIn("recorded", json.dumps(said))
        self.assertEqual(self.git(self.mine, "rev-parse", "HEAD"), old)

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


@unittest.skipUnless(Path("/usr/bin/ssh-keygen").exists() and Path("/bin/zsh").exists(), "only on a Mac")
class Releases(Updating):
    """The same, and more, with new versions coming from a web address (scripts/release.py) and no GitHub anywhere."""
    def setUp(self):
        super().setUp()
        import functools
        import http.server
        (self.theirs / "scripts" / "release.py").write_text((REPO / "scripts" / "release.py").read_text())
        self.maker = self.dir / "maker"   # the home folder of whoever puts out versions
        self.maker.mkdir()
        self.out = self.maker / "Library" / "Application Support" / "Righthand" / "release"
        self.out.mkdir(parents=True)

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(self.out)))
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        self.at = f"http://127.0.0.1:{web.server_address[1]}/"
        (self.theirs / "scripts" / "updates.json").write_text(json.dumps({"from": self.at}))
        self.release("key")
        self.commit("with a key")
        shutil.rmtree(self.mine)
        self.git(self.dir, "clone", "-q", str(self.out / "righthand-2.bundle"), str(self.mine), "-b", "main")
        self.git(self.mine, "remote", "remove", "origin")

    def release(self, *args, code=0):
        p = subprocess.run([sys.executable, str(self.theirs / "scripts" / "release.py"), *args], capture_output=True, text=True, env={**self.env, "HOME": str(self.maker)})
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def commit(self, words):
        super().commit(words)
        if hasattr(self, "at"):   # from the moment there is an address
            self.release("make")

    def refused(self, words):
        old = self.git(self.mine, "rev-parse", "HEAD")
        for what in ("check", "apply"):
            said = self.run_it(what)[1][-1]
            self.assertIn(words, said.get("error", ""), said)
        self.assertEqual(self.git(self.mine, "rev-parse", "HEAD"), old)

    def test_where_it_comes_from_is_said(self):
        self.assertEqual(self.run_it("check")[1][0]["from"], "127.0.0.1")

    def test_several_versions_at_once(self):
        for words in ("two", "three", "four"):
            self.commit(words)
        self.assertEqual(self.run_it("check")[1][0]["new"], ["four", "three", "two"])
        self.assertEqual(self.run_it("apply")[0], 0)
        self.assertEqual(self.run_it("check")[1][0]["new"], [])

    def test_what_is_not_signed_with_the_key_is_not_used(self):
        self.commit("something better")
        note = self.out / "latest.json"
        note.write_text(note.read_text().replace("something better", "something else"))
        self.refused("not signed")

    def test_a_signature_by_another_key_is_not_used(self):
        self.commit("something better")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.dir / "other")], check=True)
        (self.out / "latest.json.sig").unlink()
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(self.dir / "other"), "-n", "righthand-update", str(self.out / "latest.json")], check=True, capture_output=True)
        self.refused("not signed")

    def test_a_signature_for_something_else_is_not_used(self):
        self.commit("something better")
        (self.out / "latest.json.sig").unlink()
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(self.maker / ".config/righthand/release-key"), "-n", "file", str(self.out / "latest.json")], check=True, capture_output=True)
        self.refused("not signed")

    def test_a_version_changed_on_the_way_is_not_used(self):
        self.commit("something better")
        with open(self.out / "righthand-3.bundle", "ab") as f:
            f.write(b"x")
        old = self.git(self.mine, "rev-parse", "HEAD")
        self.assertIn("did not arrive as it was sent", self.run_it("apply")[1][-1]["error"])
        self.assertEqual(self.git(self.mine, "rev-parse", "HEAD"), old)

    def test_an_old_version_put_back_is_noticed(self):
        old = {n: (self.out / n).read_bytes() for n in ("latest.json", "latest.json.sig")}
        self.commit("something better")
        self.assertEqual(self.run_it("apply")[0], 0)
        for n, data in old.items():
            (self.out / n).write_bytes(data)
        self.refused("an older version")
        self.assertEqual((self.mine / "file").read_text(), "something better")

    def test_a_version_that_cannot_be_written_leaves_everything_as_it_was(self):
        """As when the disk fills up half way."""
        (self.theirs / "sub").mkdir()
        (self.theirs / "sub" / "one").write_text("1")
        self.commit("with a folder")
        self.assertEqual(self.run_it("apply")[0], 0)
        (self.theirs / "a new file").write_text("new")
        (self.theirs / "sub" / "one").write_text("2")
        self.commit("something better")
        (self.mine / "his own").write_text("his")
        os.chmod(self.mine / "sub", 0o500)
        self.addCleanup(os.chmod, self.mine / "sub", 0o700)
        self.assertIn("everything is as it was", self.run_it("apply")[1][-1]["error"])
        self.assertEqual(self.git(self.mine, "status", "--porcelain").splitlines(), ["?? \"his own\"", "?? installed"])
        self.assertEqual((self.mine / "file").read_text(), "with a folder")
        os.chmod(self.mine / "sub", 0o700)   # there is room again
        self.assertEqual(self.run_it("apply")[0], 0)
        self.assertEqual((self.mine / "sub" / "one").read_text(), "2")

    def test_a_file_of_his_in_the_way_stays(self):
        (self.mine / "notes").write_text("his")
        (self.theirs / "notes").write_text("theirs")
        self.commit("something better")
        self.assertIn("as it was", self.run_it("apply")[1][-1]["error"])
        self.assertEqual((self.mine / "notes").read_text(), "his")

    def test_what_was_fetched_and_never_installed_is_installed(self):
        self.assertFalse((HOME / "Library" / "Application Support" / "Righthand" / "installed").exists())
        self.assertEqual(self.run_it("apply")[0], 0)
        self.assertTrue((self.mine / "installed").exists())

    def test_a_key_or_an_address_that_is_not_committed_puts_nothing_out(self):
        signers = self.theirs / "scripts" / "release-signers"
        kept = signers.read_text()
        self.git(self.theirs, "rm", "-q", "--cached", "scripts/release-signers")
        self.git(self.theirs, "commit", "-qm", "forgot the key")
        self.assertIn("Commit it", self.release("make", code=1))
        self.assertEqual(signers.read_text(), kept)
        self.git(self.theirs, "reset", "-q", "--hard", "HEAD~1")
        (self.theirs / "scripts" / "updates.json").write_text('{"from": ""}')
        self.git(self.theirs, "commit", "-qam", "forgot the address")
        self.env["RIGHTHAND_UPDATES_FROM"] = self.at
        self.assertIn("would not know where to look", self.release("put", code=1))

    def test_a_new_key_has_to_be_brought_by_the_old_one(self):
        conf = self.maker / ".config" / "righthand"
        for f in ("release-key", "release-key.pub"):
            (conf / f).rename(conf / f"old-{f}")
        self.release("key")
        self.git(self.theirs, "commit", "-qam", "a new key")
        self.assertIn("copies out there now", self.release("make", code=1))
        for f in ("release-key", "release-key.pub"):   # signed with the old one, it brings the new one
            (conf / f).rename(conf / f"new-{f}")
            (conf / f"old-{f}").rename(conf / f)
        self.release("make")
        self.assertEqual(self.run_it("apply")[0], 0)
        for f in ("release-key", "release-key.pub"):
            (conf / f"new-{f}").rename(conf / f)
        self.commit("signed with the new key")
        self.assertEqual(self.run_it("check")[1][0]["new"], ["signed with the new key"])

    def test_another_mac_that_puts_out_versions_goes_by_what_is_out_there(self):
        there = self.dir / "there"
        shutil.copytree(self.out, there)
        (self.maker / ".config/righthand/release-put").write_text("true\n")
        self.git(self.theirs, "commit", "-q", "--amend", "-m", "another history")
        shutil.rmtree(self.out)   # it has never made one
        self.out.mkdir()
        self.assertIn("release.py put --first", self.release("put", code=1))
        for f in there.iterdir():
            shutil.copy(f, self.out)
        self.assertIn("could not move on", self.release("put", code=1))

    def test_nothing_there(self):
        (self.out / "latest.json").unlink()
        self.refused("could not be fetched")

    def test_only_https(self):
        self.env["RIGHTHAND_UPDATES_FROM"] = "http://example.org/"
        self.refused("https://")

    def test_a_version_that_copies_could_not_move_on_to_is_not_made(self):
        self.commit("something better")
        self.git(self.theirs, "reset", "-q", "--hard", "HEAD~1")
        (self.theirs / "file").write_text("another way")
        self.git(self.theirs, "commit", "-qam", "another way")
        self.assertIn("could not move on", self.release("make", code=1))
        (self.theirs / "file").write_text("not committed")
        self.assertIn("not committed", self.release("make", code=1))

    def test_only_main_goes_out(self):
        self.git(self.theirs, "checkout", "-q", "-b", "private")
        (self.theirs / "secret").write_text("x")
        self.git(self.theirs, "add", "-A")
        self.git(self.theirs, "commit", "-qm", "a secret")
        self.assertIn("branch main", self.release("make", code=1))
        self.git(self.theirs, "checkout", "-q", "main")
        self.commit("something better")
        heads = self.git(self.dir, "bundle", "list-heads", str(self.out / "righthand-3.bundle"))
        self.assertEqual([h.split()[1] for h in heads.splitlines()], ["refs/heads/main"])

    def test_put(self):
        self.assertIn("Write that command", self.release("put", code=1))
        (self.maker / ".config/righthand/release-put").write_text("touch put-there\n")
        self.assertIn("hands out", self.release("put", "--say", "In plain words"))
        self.assertTrue((self.out / "put-there").exists())
        self.assertIn("In plain words", self.release("check"))

    def test_a_first_install(self):
        env = {**self.env, "HOME": str(self.dir / "new"), "RIGHTHAND_FOLDER": str(self.dir / "new" / "Righthand"), "RIGHTHAND_ONLY_FETCH": "1"}
        (self.dir / "new").mkdir()
        get = lambda: subprocess.run(["/bin/zsh", "-c", f"curl -fsSL {self.at}get.sh | zsh"], env=env, capture_output=True, text=True)  # noqa: E731
        p = get()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.dir / "new" / "Righthand" / "file").read_text(), "with a key")
        (self.dir / "new" / "Righthand" / "install.sh").chmod(0o644)
        self.assertIn("there already", get().stderr)
        (self.dir / "new" / "Righthand" / "install.sh").chmod(0o755)
        self.assertIn("To go on:  cd", get().stderr)   # fetched, but the installer broke off
        shutil.rmtree(self.dir / "new" / "Righthand")
        note = self.out / "latest.json"
        note.write_text(note.read_text() + " ")
        self.assertIn("not signed", get().stderr)
        self.assertFalse((self.dir / "new" / "Righthand").exists())


class Dragging(unittest.TestCase):
    """Letting go of something is not its having moved: what it says of it waits until it has seen the screen."""
    def test_it_looks_before_it_says_that_something_moved(self):
        rounds, waiting = [], {"look": False}

        def model(messages, *_, on_delta=None, **__):
            rounds.append(messages[-1]["content"])
            words = "> drag old.dmg to Trash\nMoved it to the Trash." if len(rounds) == 1 else "It is still there: it did not move."
            on_delta(words)
            return {"content": words}

        def step(step):
            waiting["look"] = True
            return "Let go of old.dmg over Trash. Whether it moved is not known yet."

        def after(**_):
            waiting["look"] = False
            return 'In front: Finder. old.dmg is still in the window.'
        T = lambda name, fn: core.Tool(name, "internal", "", {"step": {}, "brief": {}}, [], fn)  # noqa: E731
        said = []
        with mock.patch.dict(core.TOOLS, {"ui_step": T("ui_step", step), "ui_after": T("ui_after", after),
                                          "gui_drew": T("gui_drew", lambda: "yes" if waiting["look"] else "")}, clear=True), \
                mock.patch.object(core, "chat", model):
            out = core.run("Put old.dmg in the Trash", actions=True, screen=True, on_event=lambda e: said.append(e.get("delta") or ""))
        self.assertEqual((len(rounds), out["answer"]), (2, "It is still there: it did not move."))
        self.assertNotIn("Moved it", "".join(said))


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


class WhatItLandsOn(unittest.TestCase):
    """Return and "Continue" say nothing about what goes on: the button they press and the dialog they answer do."""
    setUpClass = classmethod(lambda cls: Risky.setUpClass.__func__(cls))

    def asks(self, step, bundle="com.apple.finder", strict=False, **lands):
        with mock.patch.object(self.gui, "_front", return_value={"bundle": bundle}), mock.patch.object(self.gui, "_lands_on", return_value=lands):
            return bool(self.gui.risky(step, strict))

    CHARGE = "Start your plan. You will be charged $49.00 today."
    DELETE = "Are you sure you want to permanently erase the items in the Trash? You can’t undo this action."
    SAVE = "Do you want to keep this new document “Untitled”? You can choose to save your changes, or delete this document immediately."

    def test_asks(self):
        for step, lands in (("key return", dict(button="Delete")), ("key return", dict(button="Empty Trash")), ("key space", dict(focused="Send")),
                            ("key return", dict(button="OK", dialog=self.DELETE)), ("click Continue", dict(dialog=self.CHARGE)), ("click OK", dict(dialog=self.DELETE)),
                            ("click the Yes button", dict(dialog=self.DELETE)), ("click Confirm", dict(dialog=self.CHARGE)), ("click موافق", dict(dialog="سيتم حذف الملف")),
                            ("type hunter2", dict(secret=True)), ("key tab return", dict(button="Pay now")), ("key return", dict(dialog=self.CHARGE)),
                            ("type hello\\n", dict(button="Send")), ("type 5\\n", dict(dialog=self.CHARGE)), ("key tab space", dict(focused="Cancel", dialog=self.DELETE)),
                            ("click cancel my subscription", {}), ("click Cancel subscription", {}), ("click Close account", {})):
            self.assertTrue(self.asks(step, **lands), (step, lands))

    def test_does_not_ask(self):
        for step, lands in (("key return", {}), ("key return", dict(button="Open")), ("key return", dict(button="Save", dialog=self.SAVE)), ("click Cancel", dict(dialog=self.DELETE)),
                            ("key return", dict(button="Cancel", dialog=self.DELETE)), ("click Continue", dict(dialog="Welcome. Choose a language.")), ("click Next", {}),
                            ("click OK", dict(dialog="The file was saved.")), ("key space", dict(button="Delete")), ("type hello", {}), ("click Documents", dict(dialog=self.DELETE)),
                            ("key escape", dict(button="Delete")), ("type hello\\n", dict(button="Search")), ("key space", {}), ("key tab space", dict(focused="Cancel")), ("click Cancel", {}),
                            ("key return", dict(dialog="We use cookies to improve your purchase experience.")), ("click No", dict(dialog=self.DELETE)), ("click Close", dict(dialog=self.DELETE))):
            self.assertFalse(self.asks(step, **lands), (step, lands))

    def test_only_what_needs_it_is_looked_up(self):
        def never():
            raise AssertionError("looked")
        with mock.patch.object(self.gui, "_front", return_value={"bundle": "com.apple.finder"}), mock.patch.object(self.gui, "_lands_on", never):
            for step in ("click Documents", "scroll down", "open Mail", "key cmd+n", "key escape", "click Reply", "go x.com", "key down down"):
                self.assertFalse(self.gui.risky(step), step)

    def test_the_page_scripts_can_be_read(self):
        """A slip in one of them shows nowhere: the page just does not say anything."""
        scripts = [self.gui.JS_LANDS.replace("__CLICKED__", '["ok"]'), self.gui.JS_OBSERVE, self.gui._click_js(["send"]), self.gui._click_js(["send"], locate=True)]
        for js in scripts:
            p = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", "function run(a) { new Function('return ' + a[0]); return 'fine'; }", js], capture_output=True, text=True, timeout=20)
            self.assertEqual(p.stdout.strip(), "fine", p.stderr[:300])

    def test_the_browser_helper_ends_with_the_service(self):
        """It did not until 2026-12-26: each restart of the service left one behind that kept a processor core busy."""
        p = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", self.gui.JXA_SERVER], stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 0)

    def test_vaults_in_a_browser(self):
        for url in ("https://vault.bitwarden.com/#/vault", "https://my.1password.com/home", "https://passwords.google.com/", "https://pass.proton.me/u/0", "https://lastpass.com/vault/"):
            self.assertTrue(self.gui.VAULT_SITES.match(url), url)
        for url in ("https://bitwarden.com/pricing", "https://example.com/?u=https://vault.bitwarden.com/", "https://notlastpass.com/", "https://google.com/", "https://proton.me/mail"):
            self.assertFalse(self.gui.VAULT_SITES.match(url), url)
        page = json.dumps({"url": "https://vault.bitwarden.com/#/vault", "title": "Vault", "ready": "complete", "items": [["c", "hunter2"]], "text": "hunter2"})
        with mock.patch.object(self.gui, "_web_js", return_value=page):
            self.assertNotIn("hunter2", self.gui._web_observe("com.brave.Browser", ""))
        with mock.patch.object(self.gui, "_web_js", return_value="https://vault.bitwarden.com/"), mock.patch.object(self.gui, "_front", return_value={"bundle": "com.brave.Browser"}):
            self.assertEqual(self.gui.gui_read(), self.gui.NO_VAULTS)
            with self.assertRaises(RuntimeError):
                self.gui._capture()


class ModelChoice(unittest.TestCase):
    LOCAL = {"RIGHTHAND_LLM_LOCAL_MODEL": "Qwen4-35B-A3B-oQ3h-mtp"}

    def setUp(self):
        for name, value in (("find_tool", "/bin/tool"), ("downloaded", True)):
            p = mock.patch.object(model, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_claude_for_the_island_only(self):
        c = model.changes(dict(self.LOCAL), "keep", "claude-code", "opus")
        self.assertEqual((c["RIGHTHAND_ASSISTANT_VIA"], c["RIGHTHAND_ASSISTANT_MODEL"]), ("claude-code", "opus"))
        self.assertNotIn("RIGHTHAND_LLM_CLOUD_URL", c)

    def test_nothing_chosen_changes_nothing(self):
        env = {**self.LOCAL, "RIGHTHAND_ASSISTANT_VIA": "claude-code", "RIGHTHAND_ASSISTANT_MODEL": "claude-opus-5-5",
               "RIGHTHAND_ASSISTANT_URL": "http://127.0.0.1:8757/v1/chat/completions"}
        self.assertEqual(model.changes(env, "keep", "keep", ""), {})
        self.assertEqual(model.changes(env, "qwen4-35b", "claude-code", "claude-opus-5-5"), {})
        self.assertEqual(model.changes(env, "qwen4-35b", "claude-code", "opus"), {"RIGHTHAND_ASSISTANT_MODEL": "opus"}, "from this one to always the newest")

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
            service.MODEL_VIEW.clear()
            with mock.patch.object(service, "SPEECH_URL", "http://127.0.0.1:9"):
                self.assertEqual(self.ask("/model"), (200, {"asked": ["model.py", "status"], "recording": False}))
            service.MODEL_VIEW.clear()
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

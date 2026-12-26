#!/usr/bin/env python3
"""Tests of what the island does without its paid model (agent/quick.py): what counts as a plain command, what must never be
taken for one, which orders the model on this Mac gets first, and when the other one takes over. No model, no network.

    python3 tests/test_quick.py
"""
import atexit
import importlib.util
import itertools
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
os.environ.update(HOME=str(HOME))
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
(HOME / ".config" / "righthand").mkdir(parents=True)
(HOME / ".config" / "righthand" / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
sys.path.insert(0, str(REPO / "agent"))
import core  # noqa: E402
import quick  # noqa: E402
import service  # noqa: E402

LOG: list = []
core.log = LOG.append
BRAVE, FINDER, MAIL, XCODE = "com.brave.Browser", "com.apple.finder", "com.apple.mail", "com.apple.dt.Xcode"
APPS = ["Safari", "Brave Browser", "Notes", "Music", "System Settings", "T3 Code (Nightly)", "Calculator", "Google Chrome", "Mail", "Photos",
        "Visual Studio Code", "Reminders", "Back"]


def tools_mac():
    spec = importlib.util.spec_from_file_location("righthand_tools_mac", REPO / "agent" / "tools" / "mac.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.installed_apps = lambda: APPS
    return mod


sys.modules["righthand_tools_mac"] = tools_mac()


def step(said, at=BRAVE):
    hit = quick.match(said, lambda: at)
    return hit[0] if hit else None


class Commands(unittest.TestCase):
    def setUp(self):
        quick.LAST.update(step="", at=0.0)

    def test_what_is_done_at_once(self):
        for said, want in {
            "Scroll down.": "scroll down 6", "scroll up a little": "scroll up 2", "please scroll down a lot": "scroll down 20",
            "Can you scroll down a bit please?": None,  # a question mark: dictation heard a question
            "can you scroll down a bit please": "scroll down 2", "scroll right": "scroll right 6", "go down": "scroll down 6",
            "Next tab": "key ctrl+tab", "go to the previous tab": "key ctrl+shift+tab", "new tab": "key cmd+t", "open a new tab": "key cmd+t",
            "close this tab": "key cmd+w", "reopen the last closed tab": "key cmd+shift+t", "Go back.": "key cmd+[", "refresh": "key cmd+r",
            "reload the page": "key cmd+r", "zoom in": "key cmd+=", "undo that": "key cmd+z", "select all": "key cmd+a",
            "scroll to the top": "key cmd+up", "scroll to the bottom of the page": "key cmd+down", "page down": "key pagedown",
            "press command shift t": "key cmd+shift+t", "press cmd+t": "key cmd+t", "press enter": "key return", "hit escape": "key escape",
            "press page down": "key pagedown", "press the return key": "key return",
            "Open Safari.": "open Safari", "open the Notes app": "open Notes", "launch calculator": "open Calculator", "switch to Chrome": None,
            "open T3 Code": "open T3 Code (Nightly)", "open t three code": "open T3 Code (Nightly)", "open settings": "open System Settings",
            "open vscode": "open Visual Studio Code", "open music": "open Music",
            "open github.com/trending": "go github.com/trending", "go to youtube.com": "go youtube.com", "open https://example.org/a?b=1": "go https://example.org/a?b=1",
            "open my downloads folder": "open ~/Downloads", "open downloads": "open ~/Downloads", "go to the documents folder": "open ~/Documents",
            "انزل تحت": "scroll down 6", "انزل شوي": "scroll down 2", "go to the Notes app": "open Notes", "اطلع لفوق": "scroll up 6", "افتح Safari": "open Safari", "رجوع": "key cmd+[",
        }.items():
            self.assertEqual(step(said), want, said)

    def test_what_only_looks_like_a_command(self):
        for said in ("open Safari and find the cheapest flight to Rome", "scroll down to the price", "scroll down until you see the comments", "open the email from Tom",
                     "go to Documents", "go to the next page", "go back to the inbox", "close the window", "close everything", "press Send", "press the blue button",
                     "press a", "open a new note", "open the second result", "open README.md", "open build.sh", "open notes.pages", "open the door", "type hello",
                     "undo the last three changes in this file", "select all the photos from May", "what does scroll down mean", "back up my files", "back",
                     "delete this", "open", "press", "", "   ", "refresh my memory about the call with Tom", "zoom in on the chart", "find", "open source licences",
                     "go right", "new tab with the weather", "scroll", "copy this to my notes", "save this for later", "more", "again", "open mail from Tom",
                     "press command", "press command and wait", "go to settings", "go to Messages", "go to Photos", "go to home", "press the delete button", "press the back button",
                     "open notes.app", "open logo.ai", "اطلع", "انزل", "انزل الملف", "open x" * 40, "scroll down\nand up", "launch"):
            got = step(said)
            if said == "back":
                self.assertEqual(got, "key cmd+[", "in a browser this can only be one thing")
                continue
            self.assertIsNone(got, f"{said!r} -> {got}")

    def test_keys_that_mean_something_else_elsewhere(self):
        for said in ("refresh", "new tab", "close this tab", "scroll to the top", "go back", "go forward", "reopen the closed tab"):
            for at in (MAIL, XCODE, ""):
                self.assertIsNone(step(said, at), f"{said} in {at}")
        self.assertEqual(step("go back", FINDER), "key cmd+[")
        self.assertIsNone(step("refresh", FINDER))
        for said in ("scroll down", "undo", "zoom in", "next tab"):
            self.assertTrue(step(said, XCODE), said)

    def test_the_front_app_is_asked_only_where_it_matters(self):
        def never():
            raise AssertionError("asked")
        self.assertTrue(quick.match("scroll down", never) and quick.match("open Safari", never))

    def test_more_belongs_to_a_scroll(self):
        self.assertIsNone(step("more"))
        quick.LAST.update(step="scroll down 20", at=time.time())
        self.assertEqual([step(s) for s in ("more", "again", "keep going", "a little more", "كمان")],
                         ["scroll down 20", "scroll down 20", "scroll down 20", "scroll down 2", "scroll down 20"])
        quick.LAST["at"] -= 16
        self.assertIsNone(step("more"))

    def test_more_after_something_else_is_not_a_scroll(self):
        with mock.patch.object(core, "call_tool", lambda n, a, limit=0: json.dumps({"bundle": BRAVE}) if n == "gui_front" else "Done."), mock.patch.dict(core.TOOLS, {"ui_step": object()}):
            quick.instant("scroll down", lambda e: None, lambda n, a: True)
            self.assertEqual(step("again"), "scroll down 6")
            quick.instant("next tab", lambda e: None, lambda n, a: True)
        self.assertIsNone(step("again"))

    def test_an_app_is_never_guessed(self):
        with mock.patch.object(sys.modules["righthand_tools_mac"], "installed_apps", lambda: ["Notes (Beta)", "Notes (Old)", "Notion"]):
            for said in ("open Notes", "open Note", "open Notion Calendar", "open Noton"):
                self.assertIsNone(step(said), said)


class Doing(unittest.TestCase):
    def setUp(self):
        quick.LAST.update(step="", at=0.0)
        LOG.clear()

    def go(self, said, result="Scrolled down.", yes=True):
        ran, told, asked = [], [], []

        def call(name, args, limit=0):
            if name == "gui_front":
                return json.dumps({"bundle": BRAVE})
            ran.append(args["step"])
            return result
        with mock.patch.object(core, "call_tool", call), mock.patch.dict(core.TOOLS, {"ui_step": object()}):
            out = quick.instant(said, told.append, lambda n, a: asked.append((n, a)) or yes)
        return out, ran, told, asked

    def test_goes_through_the_same_question(self):
        out, ran, told, asked = self.go("scroll down")
        self.assertEqual((ran, asked), (["scroll down 6"], [("ui", {"do": ["scroll down 6"]})]))
        self.assertEqual(out["answer"], "Scrolled down.")
        self.assertEqual([list(e)[0] for e in told], ["tool", "result"])

    def test_a_no_is_a_no(self):
        out, ran, _, _ = self.go("press command delete", yes=False)
        self.assertEqual(ran, [])
        self.assertIn("left it alone", out["answer"])

    def test_what_does_not_work_goes_on_to_a_model(self):
        out, ran, _, _ = self.go("open Safari", result="error: no")
        self.assertIsNone(out)
        self.assertEqual(quick.LAST["step"], "")

    def test_anything_else_does_nothing(self):
        out, ran, told, asked = self.go("what is this?")
        self.assertEqual((out, ran, told, asked), (None, [], [], []))


SCREEN = 'In front: Finder, window "Recents".\nControls: Back, Documents'


class WhoAnswers(unittest.TestCase):
    def suits(self, said, context="", seen=SCREEN, paid="http://127.0.0.1:1/v1/chat/completions", cloud=""):
        with mock.patch.object(core, "ASSISTANT_LLM_URL", paid), mock.patch.object(core, "LLM_CLOUD_URL", cloud):
            return quick.suits(said, context, seen)

    def test_short_orders(self):
        for said in ("click Reply", "Go to Documents", "go to Downloads and then to the Desktop", "Show me where the share button is", "search for lamps",
                     "switch to Chrome", "open the second result", "make a new note and type hello there in it", "Remind me tomorrow at 9 to call the bank",
                     "remember that Ingrid runs the design team", "What's my day look like?", "close the window", "scroll down to the price"):
            self.assertTrue(self.suits(said), said)

    def test_what_needs_thought(self):
        for said in ("What does this error mean?", "write a reply saying Thursday works", "click Reply and write that I agree", "delete the old models",
                     "go through all my emails and tell me what is urgent", "open the cheapest one", "every weekday at 9 brief me", "remind me every Monday to call",
                     "how do I turn this off", "close it if it is empty", "send this to Tom", "buy it", "look up the latest version of Blender", "hello", "Summarise this",
                     "type a polite answer to Tom's question about the budget", "click the first link and compare the prices",
                     "go to billing and cancel my subscription", "turn off two factor authentication", "open the terminal and run git push",
                     "open the last email and forward it", "go ahead and approve it", "open Messages and text Sara", "close my account", "go to security and turn it off",
                     "go to Mail, open the last one, click Reply, type yes and go back to Notes and make a new note"):
            self.assertFalse(self.suits(said), said)

    def test_what_is_to_be_played_has_to_be_there(self):
        for said in ("play the next song", "pause the music", "play it again"):
            self.assertTrue(self.suits(said), said)
        self.assertTrue(self.suits("play Morning Mix", seen=SCREEN + ", Morning Mix"))
        for said in ("Open Brave. Open a new tab. Play Never Gonna Give You Up.", "open YouTube and play Morning Mix", "Play Morning Mix"):
            self.assertFalse(self.suits(said), said)

    def test_three_sentences_are_too_much(self):
        self.assertFalse(self.suits("Go to Documents. Open the second one. Close the window."))

    def test_only_where_there_is_a_choice_and_a_readable_window(self):
        self.assertFalse(self.suits("click Reply", paid=""))
        self.assertFalse(self.suits("click Reply", cloud="https://x"))
        self.assertFalse(self.suits("click Reply", seen=None))
        self.assertFalse(self.suits("click Reply", seen=SCREEN + "\n[[image:/tmp/a.jpg]]"))
        self.assertFalse(self.suits("click Reply", context='[On screen]\nSelected text:\n"""\nx\n"""'))


def out(answer="Opened Documents.", *results, **more):
    return {"answer": answer, "steps": [{"tool": "ui", "args": {"do": [f"click {i}"]}, "result": r} for i, r in enumerate(results or ("Clicked.",))], "failed": [], "ms": 1, **more}


class TakingOver(unittest.TestCase):
    def test_when(self):
        self.assertEqual(quick.fell_short(out()), "")
        self.assertEqual(quick.fell_short(out("Done.", "error: nothing named X", "Clicked.")), "", "it put that right itself")
        self.assertTrue(quick.fell_short(out("Done.", "Clicked.", "error: nothing named X")))
        for said in ("I can't find that button.", "There is no such item.", "Which one do you mean?", "I couldn't open it.", "", "Sorry, that did not work."):
            self.assertTrue(quick.fell_short(out(said)), said)
        self.assertTrue(quick.fell_short({"answer": "Opened it.", "steps": [], "failed": []}), "said so, did nothing")
        self.assertEqual(quick.fell_short(out("I left it.", core.REFUSED)), "", "he said no")

    def first(self, run, yes=True, prompt="click Reply"):
        told = []
        with mock.patch.object(core, "run", run):
            got = quick.first(prompt, told.append, lambda n, a: yes, {"actions": True, "screen": True, "max_steps": 24})
        self.assertEqual((getattr(core._run_state, "patience", None), getattr(core._run_state, "alone", None)), (0, False))
        return (*got, told)

    def test_it_answers(self):
        def run(prompt, on_event, confirm, url, stop, **kw):
            self.assertEqual((url, kw["max_steps"], core._run_state.patience, core._run_state.alone), (core.LLM_URL, 6, quick.PATIENCE, True))
            on_event({"delta": "Ope"})
            on_event({"tool": "ui", "args": {"do": ["click Reply"]}})
            on_event({"result": {"tool": "ui", "ok": True, "error": ""}})
            return out("Opened a reply.")
        done, begun, told = self.first(run)
        self.assertEqual((done["answer"], begun), ("Opened a reply.", None))
        self.assertEqual([list(e)[0] for e in told], ["tool", "result"], "no words before they are known to be the answer")

    def test_it_gets_stuck(self):
        done, begun, _ = self.first(lambda *a, **k: out("I can't find it.", "Clicked.", "error: nothing"))
        self.assertIsNone(done)
        note = quick.so_far(begun)
        self.assertIn("click 0: done", note)
        self.assertIn("click 1: did not work", note)

    def test_it_does_not_answer(self):
        def run(prompt, on_event, **kw):
            on_event({"tool": "ui", "args": {"do": ["click Reply"]}})
            on_event({"result": {"tool": "ui", "ok": True, "error": ""}})
            raise core.NoAnswer("busy")
        done, begun, _ = self.first(run)
        self.assertIsNone(done)
        self.assertIn("click Reply: done", quick.so_far(begun))
        self.assertEqual(quick.so_far({"steps": []}), "")

    def test_after_a_no_nobody_tries_again(self):
        def run(prompt, on_event, confirm, **kw):
            confirm("ui", {"do": ["click Send"]})
            raise core.Stopped
        done, begun, _ = self.first(run, yes=False, prompt="click Send")
        self.assertEqual((done["answer"], begun), ("I left it alone.", None))

    def test_his_thinking_is_not_its_time(self):
        def run(prompt, on_event, confirm, stop, **kw):
            confirm("ui", {})
            self.assertFalse(stop())
            return out()
        with mock.patch.object(quick, "AT_MOST", 0.1):
            with mock.patch.object(core, "run", run):
                quick.first("click Reply", lambda e: None, lambda n, a: time.sleep(0.2) or True, {})

    def test_the_leash(self):
        with mock.patch.object(core, "call_tool", lambda n, a, limit=0: "This will send." if "send" in a["step"].lower() or "cmd+shift+d" in a["step"] else ""), \
                mock.patch.dict(core.TOOLS, {"gui_risky": object()}):
            for said, do, may in (("click Send", "click Send", True), ("click Reply", "click Send", False), ("click Send", "type Yes", False),
                                  ("click Send", "key cmd+shift+d", False), ("search for paper lamp", "type paper lamp", True), ("search for paper lamp", "type Paper lamp\\n", True),
                                  ("search for lamps", "type chairs", False), ("click Reply", "click Reply", True), ("press the thing", "type ", False),
                                  ("click the second one", "type e", False), ("click the second one", "type second", True), ("type hello", "type hello\\n", False),
                                  ("type hello and press enter", "type hello\\n", True), ("search for lamps", "type lamps\\n", True), ("click Reply", "click @500,300", False),
                                  ("go to Documents", "drag @1,2 to @3,4", False), ("open the Beta folder", "key cmd+1", False), ("make a new note", "key cmd+n", True),
                                  ("search for lamps", "key return", True), ("go to Documents", "key cmd+q", False), ("go to Alpha and then go back", "click Show Sidebar", False),
                                  ("go to Alpha and then go back", "click Back", True), ("open the budget", "doubleclick budget.xlsx", True), ("search for paper lamp", "click Search products", True),
                                  ("make a new message", "click New Message", True), ("go to chairs", "click Chair", True), ("open wikipedia", "go wikipedia.org", True),
                                  ("make a new note", "menu File > New Note", True), ("show me where the share button is", "point Share: Click here", True),
                                  ("click the third one", "click Delete account", False), ("go to the next page", "click Next page", True), ("open Alpha", "wait 1", True)):
                self.assertEqual(not quick.strays(said, "ui", {"do": [do]}), may, (said, do))
            for tool in ("skill_mail_draft", "mac_run_shortcut", "storage_trash", "mcpfs_run", "routine_add", "skill_calendar_add"):
                self.assertTrue(quick.strays("click Reply", tool, {}), tool)
            for tool in ("reminder_add", "remember", "skill_system_dark_mode"):
                self.assertFalse(quick.strays("turn on dark mode", tool, {}), tool)

    def going(self, prompt, steps, windows):
        """Orders to go somewhere: what the window says after each step decides."""
        seen = itertools.chain(windows, itertools.repeat(windows[-1]))

        def call(name, args, limit=0):
            return json.dumps({"now": next(seen), "bundle": FINDER}) if name == "gui_now" else ""

        def run(p, on_event, confirm, **kw):
            for s in steps:
                on_event({"tool": "ui", "args": {"do": [s]}})
                confirm("ui", {"do": [s]})
                on_event({"result": {"tool": "ui", "ok": True, "error": ""}})
            return out("Went there and back.", *["ok"] * len(steps))
        with mock.patch.object(core, "run", run), mock.patch.object(core, "call_tool", call), mock.patch.dict(core.TOOLS, {"gui_now": object()}), \
                mock.patch.object(quick, "CHANGES_S", 0.05):
            return quick.first(prompt, lambda e: None, lambda n, a: True, {})

    HOME, ALPHA = 'In front: Finder, window "Home".', 'In front: Finder, window "Alpha".'

    def test_there_when_the_window_says_so(self):
        done, _ = self.going("open the Alpha folder", ["doubleclick Alpha", "click Something else"], [self.HOME, self.ALPHA])
        self.assertEqual((done["answer"], len(done["steps"])), ("Opened Alpha.", 1), "and nothing after that")

    def test_the_keyboard_may_move_before_the_window(self):
        done, _ = self.going("open Alpha", ["doubleclick Alpha"], [self.HOME, self.HOME + ' The focused textfield contains exactly: "x"', self.ALPHA])
        self.assertEqual(done["answer"], "Opened Alpha.")

    def test_a_click_that_changed_nothing_is_not_having_been_there(self):
        done, begun = self.going("go to Alpha and then go back", ["click Alpha", "click Back"], [self.HOME, self.HOME])
        self.assertIsNone(done)
        self.assertIn("click Alpha: did not work", quick.so_far(begun))
        done, _ = self.going("go to Alpha and then go back", ["doubleclick Alpha", "click Back"], [self.HOME, self.ALPHA, self.HOME])
        self.assertEqual(done["answer"], "Went there and back.")

    def test_looking_around_is_not_going_there(self):
        def run(p, on_event, **kw):
            on_event({"tool": "gui_read", "args": {}})
            self.fail("went on")
        with mock.patch.object(core, "run", run):
            done, begun = quick.first("open the Beta folder", lambda e: None, lambda n, a: True, {})
        self.assertEqual((done, begun["steps"]), (None, []))

    def test_an_action_written_as_a_tool(self):
        replies = iter([{"content": "", "tool_calls": [{"id": "1", "function": {"name": "doubleclick", "arguments": '{"Beta": ""}'}}]}, {"content": "Opened Beta."}])
        ran = []

        def call(name, args, limit=0):
            ran.append(args["step"]) if name == "ui_step" else None
            return "Clicked Beta." if name == "ui_step" else 'In front: Finder, window "Beta".' if name == "ui_after" else ""
        with mock.patch.object(core, "_chat", lambda *a, **k: next(replies)), mock.patch.object(core, "call_tool", call), \
                mock.patch.dict(core.TOOLS, {"ui_step": mock.Mock(group="internal"), "gui_drew": mock.Mock(group="internal"), "ui_after": mock.Mock(group="internal")}, clear=True):
            got = core.run("open the Beta folder", actions=True, screen=True, on_event=lambda e: None, confirm=lambda n, a: True)
        self.assertEqual((ran, got["answer"], got["failed"]), (["doubleclick Beta"], "Opened Beta.", []))

    def test_where_to(self):
        for said, goal in (("Open the Beta folder.", "Beta"), ("go to Documents", "Documents"), ("switch to dark mode settings", "dark mode"), ("go to Alpha and then go back", ""),
                           ("open the note about Rome", ""), ("open the last one", ""), ("click Beta", ""), ("open a new window", "")):
            self.assertEqual(quick.where_to(said), goal, said)
        self.assertNotIn("secret", quick.words_of('In front: Notes, window "All". The focused textarea contains exactly: "secret"'))

    def test_it_stops_at_the_first_thing_that_does_not_work(self):
        ran = []

        def run(prompt, on_event, confirm, **kw):
            for s, ok in (("click Send", False), ("click Reply", True)):
                on_event({"tool": "ui", "args": {"do": [s]}})
                confirm("ui", {"do": [s]})
                ran.append(s)
                on_event({"result": {"tool": "ui", "ok": ok, "error": ""}})
        done, begun, _ = self.first(run, prompt="click Send")
        self.assertEqual((done, ran), (None, ["click Send"]))
        self.assertIn("click Send: did not work", quick.so_far(begun))

    def test_what_it_may_not_do_is_not_reported_as_done(self):
        def run(prompt, on_event, confirm, **kw):
            on_event({"tool": "ui", "args": {"do": ["type Yes"]}})
            confirm("ui", {"do": ["type Yes"]})
        done, begun, _ = self.first(run)
        self.assertEqual((done, begun["steps"]), (None, []))

    def test_esc_ends_it(self):
        def run(*a, **k):
            raise core.HungUp
        with self.assertRaises(core.HungUp):
            self.first(run)


class Held(unittest.TestCase):
    """A question he may still be speaking is begun, and does nothing before the key is up."""

    def setUp(self):
        self.srv = service.Server(("127.0.0.1", 0), service.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.did, self.asked = [], []

        def call(name, args, limit=0):
            if name == "gui_front":
                return json.dumps({"bundle": BRAVE, "app": "Brave"})
            if name == "gui_observe":
                return SCREEN
            if name == "ui_step":
                self.did.append((args["step"], time.time()))
            return "" if name == "gui_risky" else "Done."

        def run(prompt, on_event, confirm, **kw):
            self.asked.append(prompt)
            on_event({"delta": "Ope"})
            on_event({"tool": "ui", "args": {"do": ["click Reply"]}})
            if confirm("ui", {"do": ["click Reply"]}):
                call("ui_step", {"step": "click Reply"})
            on_event({"result": {"tool": "ui", "ok": True, "error": ""}})
            return out("Opened a reply.")
        self.patches = [mock.patch.object(core, "call_tool", call), mock.patch.object(core, "run", run), mock.patch.object(service, "HUB", True),
                        mock.patch.dict(core.TOOLS, {"ui_step": mock.Mock(), "gui_risky": mock.Mock()})]
        for p in self.patches:
            p.start()
        service.LOOK.update(path=SCREEN, at=time.time())

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, path, body):
        return urllib.request.urlopen(urllib.request.Request(self.url + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}), timeout=10)

    def ask(self, prompt, run="r1", **more):
        return self.post("/ask", {"prompt": prompt, "stream": True, "actions": True, "screen": True, "look": True, "confirm": "risky", "run": run, "held": True, **more})

    def lines(self, r):
        return [json.loads(x) for x in r.read().decode().splitlines() if x.strip()]

    def test_waits_for_the_key(self):
        for prompt, more, step in (("click Reply", {}, "click Reply"), ("scroll down", {"instant": True}, "scroll down 6")):
            with self.subTest(prompt):
                self.did.clear()
                r = self.ask(prompt, run=prompt, **more)
                time.sleep(0.35)
                self.assertEqual(self.did, [], "nothing before the key is up")
                self.assertGreater(service.LOOK["at"], 0, "the look is still there for another question")
                up = time.time()
                self.post("/ask/go", {"run": prompt}).read()
                got = self.lines(r)
                self.assertEqual([s for s, _ in self.did], [step])
                self.assertLess(self.did[0][1] - up, 0.2)
                self.assertIn("done", got[-1])
                self.assertEqual(service.LOOK["at"], 0.0)
                service.LOOK.update(path=SCREEN, at=time.time())

    def test_the_next_question_sees_the_screen_anew(self):
        """However the key came up: before the first step, during it, or before the look (2026-12-26: it saw the old screen)."""
        for wait in (0.0, 0.3):
            with self.subTest(wait=wait):
                service.LOOK.update(path=SCREEN, at=time.time())
                r = self.ask("click Reply", run=f"n{wait}")
                time.sleep(wait)
                self.post("/ask/go", {"run": f"n{wait}"}).read()
                self.lines(r)
                self.assertEqual(service.LOOK["at"], 0.0)

    def test_one_that_is_given_up_leaves_the_look(self):
        r = self.ask("click Reply", run="g1")
        time.sleep(0.15)
        r.close()
        time.sleep(0.2)
        self.assertGreater(service.LOOK["at"], 0)

    def test_given_up_does_nothing(self):
        r = self.ask("click Reply", run="r2")
        time.sleep(0.15)
        r.fp.raw._sock.close() if hasattr(r.fp, "raw") else r.close()
        r.close()
        time.sleep(0.3)
        self.post("/ask/go", {"run": "r2"}).read()  # too late, or somebody else's
        time.sleep(0.2)
        self.assertEqual(self.did, [])

    def test_go_may_come_first(self):
        self.post("/ask/go", {"run": "r3"}).read()
        self.lines(self.ask("click Reply", run="r3"))
        self.assertEqual(len(self.did), 1)

    def test_without_it_nothing_waits(self):
        got = self.lines(self.ask("click Reply", run="r4", held=False))
        self.assertEqual((len(self.did), "done" in got[-1]), (1, True))

    def test_neither_way_unless_asked_for(self):
        self.lines(self.ask("scroll down", run="r5", held=False))
        self.assertEqual(self.asked, ["scroll down"], "a caller that says nothing gets the model, as before")

    def test_gates_do_not_pile_up(self):
        for i in range(60):
            service.gate(f"x{i}")
        self.assertLess(len(service.GATES), 25)


class Unsaid(unittest.TestCase):
    def test_what_is_typed_is_not_logged(self):
        for s in ("type hunter2", "Type: hunter2", "write hunter2\\n", "> type hunter2"):
            self.assertNotIn("hunter2", core.unsaid(s))
            self.assertIn("characters]", core.unsaid(s))
        self.assertEqual(core.unsaid("click Typewriter"), "click Typewriter")
        for s in ("type hunter2 in the field", "put hunter2 in the password box", "my PIN is hunter2"):
            self.assertNotIn("hunter2", core.asked_for(s))
        self.assertEqual(core.asked_for("go to Documents"), "go to Documents")
        self.assertNotIn("hunter2", str(core.unsaid_args({"do": ["click Password", "type hunter2"], "text": "hunter2"})))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests of letting other agents use this Mac: the MCP server (agent/computer_mcp.py) and the rules (agent/guests.py). The
app, the screen and the person are stood in for.

    python3 tests/test_guests.py
"""
import atexit
import importlib.util
import io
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
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
os.environ["HOME"] = str(HOME)
sys.path.insert(0, str(REPO / "agent"))
import computer_mcp as M  # noqa: E402
import guests  # noqa: E402

WHO = {"id": "a1", "name": "Claude Code", "from": "Terminal"}


class Person:
    """The app and whoever sits at the Mac. `says` answers each question the app is asked; `did` is what reached the screen."""

    def __init__(self, says=None, risky=(), broken=(), pictures=()):
        self.says, self.risky, self.broken, self.pictures = says or (lambda a: True), risky, broken, list(pictures)
        self.asked, self.did = [], []

    def hands(self, path, body=None, timeout=0):
        assert path == "/guest"
        self.asked.append(body)
        a = self.says(body)
        return json.dumps({"ok": True} if a is True else {"ok": False, "why": a}).encode(), {}

    def tool(self, name, args, limit=None):
        if name == "gui_risky":
            assert args["strict"] is True
            return "This sends the message." if args["step"] in self.risky else ""
        if name == "ui_step":
            if args["step"] in self.broken:
                return "error: nothing on screen is called that"
            assert self.gui.GUEST["id"], "the app must know whose step it is"
            self.did.append(args["step"])
            return f"Did {args['step']}."
        return {"ui_after": "In front: Notes.", "gui_observe": "In front: Notes. Controls: Save", "gui_read": "All the text",
                "gui_look": "Screenshot." + "".join(f"\n[[image:{p}]]" for p in self.pictures), "gui_see": "button Save"}[name]

    def __enter__(self):
        class HandsDown(Exception):
            pass
        gui = self.gui = types.SimpleNamespace(_hands=self.hands, HandsDown=HandsDown, GUEST={"id": ""}, RECT={"shown": (0, 0, 1, 1)})
        self.down = HandsDown
        self.patches = [mock.patch.dict(sys.modules, {"righthand_tools_gui": gui}), mock.patch.object(guests.core, "call_tool", self.tool)]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self.patches:
            p.stop()


class Rules(unittest.TestCase):
    def test_nothing_is_seen_or_done_before_the_yes(self):
        with Person(says=lambda a: "The person at the Mac said no.") as p:
            for body in ({"do": "look"}, {"do": "look", "how": "picture"}, {"do": "act", "steps": ["click Save"]}, {"do": "show", "marks": ["point Save"]}):
                out = guests.handle({**WHO, **body})
                self.assertEqual((out["error"], out["text"], out["images"]), (True, "The person at the Mac said no.", []), body)
            self.assertEqual(p.did, [])
            self.assertEqual([a["level"] for a in p.asked], [1, 1, 2, 1])
            self.assertEqual({a["name"] for a in p.asked}, {"Claude Code"})

    def test_steps(self):
        with Person() as p:
            out = guests.handle({**WHO, "do": "act", "steps": ["open Notes", "> key cmd+n", " type Hello "]})
        self.assertEqual(p.did, ["open Notes", "key cmd+n", "type Hello"])
        self.assertEqual(out, {"text": "Did open Notes. Did key cmd+n. Did type Hello. In front: Notes.", "images": [], "error": False})

    def test_esc_between_two_steps(self):
        checks = []

        def says(a):
            checks.append(a["do"])
            return "The person at the Mac stopped you with Esc." if checks.count("check") == 2 else True
        with Person(says) as p:
            out = guests.handle({**WHO, "do": "act", "steps": ["click A", "click B", "click C"]})
        self.assertEqual(p.did, ["click A"])
        self.assertTrue(out["error"])
        self.assertIn("Stopped before step 2 (click B)", out["text"])
        self.assertIn("Did click A.", out["text"])

    def test_what_sends_is_shown_each_time(self):
        with Person(says=lambda a: "not allowed" if a["do"] == "review" else True, risky=["click Send"]) as p:
            out = guests.handle({**WHO, "do": "act", "steps": ["type Hi", "click Send", "click Next"]})
        self.assertEqual(p.did, ["type Hi"])
        self.assertTrue(out["error"])
        review = next(a for a in p.asked if a["do"] == "review")
        self.assertEqual((review["step"], review["why"]), ("click Send", "This sends the message."))
        with Person(risky=["click Send"]) as p:
            guests.handle({**WHO, "do": "act", "steps": ["click Send"]})
            self.assertEqual(p.did, ["click Send"])

    def test_called_off_by_the_agents_own_side(self):
        """Its client gave up waiting, or was closed: the steps after that are not done, also not one that he allows later."""
        def says(a):
            if a["do"] == "check" and len(p.did) == 1:
                guests.handle({**WHO, "do": "done"})
            return True
        with Person(says) as p:
            out = guests.handle({**WHO, "do": "act", "steps": ["click A", "click B", "click C"]})
            self.assertEqual(p.did, ["click A", "click B"], "one check was under way")
            self.assertIn("called this off", out["text"])

        def slow(a):
            if a["do"] == "review":
                guests.handle({**WHO, "do": "done"})
            return True
        with Person(slow, risky=["click Send"]) as p:
            guests.handle({**WHO, "do": "act", "steps": ["click Send"]})
            self.assertEqual(p.did, [])
            guests.handle({**WHO, "do": "act", "steps": ["click A"]})  # and later it may work again
            self.assertEqual(p.did, ["click A"])

    def test_esc_while_it_looked_or_did_the_last_step(self):
        with Person(says=lambda a: "stopped" if a["do"] == "check" else True):
            out = guests.handle({**WHO, "do": "look"})
            self.assertEqual((out["error"], out["text"]), (True, "stopped"))
        n = []
        with Person(says=lambda a: "stopped" if a["do"] == "check" and n.append(1) is None and len(n) == 2 else True) as p:
            out = guests.handle({**WHO, "do": "act", "steps": ["click A"]})
        self.assertEqual(p.did, ["click A"])
        self.assertTrue(out["error"])
        self.assertNotIn("In front", out["text"])

    def test_a_position_belongs_to_a_picture_of_its_own(self):
        shot = Path(tempfile.gettempdir()) / "righthand-screen" / f"mine-{os.getpid()}.jpg"
        shot.parent.mkdir(exist_ok=True)
        shot.write_bytes(b"\xff\xd8x")
        self.addCleanup(shot.unlink)
        guests._picture.update(of="", rect=None)
        with Person(pictures=[shot]) as p:
            at = {**WHO, "do": "act", "steps": ["click @500,500"]}
            self.assertIn("Look with how=picture first", guests.handle(at)["text"])
            guests.handle({**WHO, "do": "look", "how": "picture"})
            self.assertFalse(guests.handle(at)["error"])
            guests.handle({**WHO, "id": "b", "do": "look", "how": "picture"})
            self.assertTrue(guests.handle(at)["error"], "another agent has looked since")
            guests.handle({**WHO, "do": "look", "how": "picture"})
            p.gui.RECT["shown"] = (5, 5, 9, 9)
            self.assertTrue(guests.handle(at)["error"], "Righthand itself has looked since")
            self.assertEqual(p.did, ["click @500,500"])

    def test_a_return_that_is_typed_is_not_lost(self):
        with Person() as p:
            guests.handle({**WHO, "do": "act", "steps": ["type Hello\n", "type a\r\nb", "click Save\n"]})
        self.assertEqual(p.did, ["type Hello\\n", "type a\\nb", "click Save"])

    def test_a_step_that_fails_ends_it(self):
        with Person(broken=["click Nope"]) as p:
            out = guests.handle({**WHO, "do": "act", "steps": ["click A", "click Nope", "click B"]})
        self.assertEqual(p.did, ["click A"])
        self.assertEqual((out["error"], out["text"]), (True, "Step 2 (click Nope) did not work: nothing on screen is called that. Done before that: Did click A."))

    def test_nonsense(self):
        with Person() as p:
            for body in ({"do": "act"}, {"do": "act", "steps": []}, {"do": "act", "steps": 5}, {"do": "act", "steps": ["  "]}, {"do": "act", "steps": ["wait 1"] * 13},
                         {"do": "show", "marks": ["click Save"]}, {"do": "show", "marks": ["point Save", "type x"]}, {"do": "show"}, {"do": "begin"}, {"do": None}):
                self.assertTrue(guests.handle({**WHO, **body})["error"], body)
            self.assertEqual((p.did, p.asked), ([], []))

    def test_a_picture_comes_as_a_picture(self):
        folder = Path(tempfile.gettempdir()) / "righthand-screen"
        folder.mkdir(exist_ok=True)
        shot, secret = folder / f"test-{os.getpid()}.jpg", HOME / "id_rsa"
        self.addCleanup(shot.unlink)
        shot.write_bytes(b"\xff\xd8picture")
        secret.write_bytes(b"\xff\xd8 a private file")
        (folder / f"test-{os.getpid()}.link").symlink_to(secret)
        self.addCleanup((folder / f"test-{os.getpid()}.link").unlink)
        with Person(pictures=[shot]):
            out = guests.handle({**WHO, "do": "look", "how": "picture"})
        self.assertEqual((out["text"], out["images"]), ("Screenshot.", ["/9hwaWN0dXJl"]))
        for page in (secret, f"{folder}/../{HOME.name}/id_rsa", folder / f"test-{os.getpid()}.link", "/etc/hosts", "", "\0"):  # as a web page might write it
            with Person(pictures=[page]):
                self.assertEqual(guests.handle({**WHO, "do": "look", "how": "picture"})["images"], [], page)
            self.assertIsNone(guests.core.image_message(str(page)))

    def test_one_at_a_time(self):
        go = threading.Event()
        with Person(says=lambda a: go.wait(5) or True) as p:
            t = threading.Thread(target=guests.handle, args=({**WHO, "do": "look"},))
            t.start()
            while not p.asked:
                time.sleep(0.01)
            self.assertIn("still being done", guests.handle({**WHO, "id": "b", "do": "act", "steps": ["click A"]})["text"])
            go.set()
            t.join()
            self.assertEqual(p.did, [])

    def test_the_app_is_not_running(self):
        with Person() as p:
            def down(*a, **k):
                raise p.down("refused")
            sys.modules["righthand_tools_gui"]._hands = down
            out = guests.handle({**WHO, "do": "act", "steps": ["click A"]})
        self.assertTrue(out["error"] and "not running" in out["text"])
        self.assertEqual(p.did, [])

    def test_the_tools_themselves_have_the_same_door(self):
        with Person(says=lambda a: "no") as p:
            for name, args in (("ui", {"do": ["click A"]}), ("gui_look", {}), ("gui_read", {}), ("gui_see", {})):
                self.assertEqual(guests.tool(name, args), "error: no", name)
            self.assertEqual(p.did, [])
        with Person() as p:
            self.assertEqual(guests.tool("ui", {"do": "click A"}), "Did click A. In front: Notes.")
            self.assertEqual(guests.tool("gui_see", {}), "button Save")

    def test_the_parts_of_the_tools_have_no_door_at_all(self):
        """POST /tool with a part of another tool, which would run without its checks."""
        src = (REPO / "agent" / "service.py").read_text()
        route = src[src.index('if path == "/tool":'):]
        self.assertLess(route.index('== "internal"'), route.index("core.call_tool("))


class Risk(unittest.TestCase):
    """What brings up his card, with the real rules (tools/gui.py)."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("righthand_tools_gui_test", REPO / "agent" / "tools" / "gui.py")
        cls.g = importlib.util.module_from_spec(spec)
        with mock.patch.object(guests.core, "log", lambda m: None):
            spec.loader.exec_module(cls.g)

    def asks(self, step, front="com.brave.Browser", field=False, strict=True):
        with mock.patch.object(self.g, "_front", lambda: {"bundle": front}), mock.patch.object(self.g, "_in_a_field", lambda: field):
            return bool(self.g.risky(step, strict))

    def test_an_agent_is_asked_about(self):
        for step in ("click Send", "click Place your order", "click Place order and pay", "click Order now", "click Book now", "click Confirm", "click إرسال", "click حذف", "click الحذف",
                     "click ادفع الآن", "click اشترِ".replace("\u0650", ""), "click Senden", "click Löschen", "click Envoyer", "click Supprimer", "click Enviar", "click Don't Save", "click Don’t Save", "click Replace",
                     "menu File > Move to Bin", "menu File > Move to Trash", "click @812,640", "key return", "key tab return", "key cmd+a return", "key enter", "type hi\\n", "type hi\n",
                     "key delete", "key tab space", "key cmd+delete", "key cmd+shift+d", "drag Report.pdf to Trash", "doubleclick Pay now"):
            self.assertTrue(self.asks(step), step)
        for front in ("com.apple.Terminal", "us.zoom.xos", "com.tinyspeck.slackmacgap", ""):
            self.assertTrue(self.asks("type rm -rf old\\n", front), front)

    def test_an_agent_is_not_asked_about(self):
        for step in ("click Documents", "click the search field", "type hello there", "key cmd+n", "key escape", "key tab", "scroll down", "open Notes", "go example.com", "hover Share", "wait 1",
                     "menu File > New", "click Sender", "click Paypal help", "click Posture", "click مرسلات"):
            self.assertFalse(self.asks(step), step)
        self.assertFalse(self.asks("key return", "com.apple.Notes"))
        self.assertFalse(self.asks("type a\\nb", "com.apple.TextEdit"))
        self.assertFalse(self.asks("key delete", field=True))

    def test_righthands_own_assistant_is_asked_about_less(self):
        for step in ("key return", "key delete", "click @812,640", "click Confirm", "type hi\\n", "click Share"):
            self.assertFalse(self.asks(step, strict=False), step)
        for step in ("click Send", "click إرسال", "click Löschen", "menu File > Move to Bin"):
            self.assertTrue(self.asks(step, strict=False), step)
        self.assertTrue(self.asks("key cmd+a return", "com.tinyspeck.slackmacgap", strict=False))

    def test_what_is_pressed_is_what_was_said(self):
        with self.assertRaises(self.g.NotNamed) as e:
            self.g._called("Place order and pay", "order")
        self.assertIn("click Place order and pay", str(e.exception))
        self.assertIsNone(self.g._called("Place order and pay", "Place order and pay"))
        self.assertIsNone(self.g._called("Documents", "documents"))
        self.assertIsNone(self.g._called("", "@5,5"))

    @unittest.skipUnless(Path("/usr/bin/osascript").exists(), "needs macOS")
    def test_in_a_page(self):
        """The script that presses things in a web page, run on a made-up page."""
        page = """
        var pressed = [];
        const el = (tag, text, more) => Object.assign({tagName: tag, innerText: text, value: '', type: '', name: '', id: '', placeholder: '', title: '', autocomplete: '',
          isContentEditable: false, getAttribute: () => null, querySelector: () => null, scrollIntoView: () => {}, focus: () => {}, select: () => {},
          getBoundingClientRect: () => ({width: 90, height: 30, left: 10, top: 10, right: 100, bottom: 40}), click() { pressed.push(text); }}, more || {});
        const els = [el('BUTTON', 'Place order and pay'), el('BUTTON', 'Continue'), el('BUTTON', 'إرسال الآن'), el('BUTTON', 'Senders'),
          el('INPUT', '', {type: 'password', name: 'Password', value: 'hunter2'}), el('INPUT', '', {name: 'Card number', value: '4111111111111111'}),
          el('INPUT', '', {name: 'City', value: 'Oslo'}), el('INPUT', '', {name: 'code', autocomplete: 'one-time-code', value: '123456'})];
        var document = {querySelectorAll: s => s === 'canvas' ? [] : els, querySelector: () => null, title: 'Shop', readyState: 'complete', body: {querySelectorAll: () => [], innerText: ''}};
        var innerWidth = 1000, innerHeight = 800, screenX = 0, screenY = 0, outerWidth = 1000, outerHeight = 800, screen = {width: 1000, height: 800}, location = {href: 'x'};
        var getComputedStyle = () => ({visibility: 'visible', display: 'block', opacity: '1'});
        """
        def run(js):
            p = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", page + "JSON.stringify([" + js + ", pressed])"], capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr[:400])
            return json.loads(p.stdout)
        click = lambda words, named: run(self.g._click_js(words, named=named))  # noqa: E731
        self.assertEqual(click(["order"], False), ["risky:Place order and pay", []], "nothing is pressed")
        self.assertEqual(click(["place", "order", "and", "pay"], True), ["clicked:Place order and pay", ["Place order and pay"]])
        self.assertEqual(click(["continue"], False), ["clicked:Continue", ["Continue"]])
        self.assertEqual(click(["الآن"], False)[1], [])
        self.assertEqual(click(["senders"], False)[1], ["Senders"])
        items = {i[1]: i[2] for i in json.loads(run(self.g.JS_OBSERVE)[0])["items"] if i[0] == "field"}
        self.assertEqual(items, {"Password": "(hidden)", "Card number": "(hidden)", "City": "Oslo", "code": "(hidden)"})


class Protocol(unittest.TestCase):
    def talk(self, *messages, ask=None):
        """What a client says, and what comes back. A real one keeps the line open until it has its answers."""
        out, asked = io.StringIO(), []

        def answered():
            want = {m["id"] for m in messages if isinstance(m, dict) and "id" in m} - {m["params"].get("requestId") for m in messages if isinstance(m, dict) and "cancelled" in m.get("method", "")}
            end = time.time() + 5
            while time.time() < end and want - {json.loads(x).get("id") for x in out.getvalue().splitlines()}:
                time.sleep(0.01)

        def answer(body):
            asked.append(body)
            return (ask or (lambda b: {"text": "In front: Notes.", "images": [], "error": False}))(body)

        def lines():
            for m in messages:
                if callable(m):
                    m()
                else:
                    yield m if isinstance(m, str) else json.dumps(m)
            answered()
        s = M.Server(out, answer)
        s.serve(lines())
        return [json.loads(x) for x in out.getvalue().splitlines()], asked

    HELLO = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "2"}}}

    def test_the_first_words(self):
        got, _ = self.talk(self.HELLO, {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                           {"jsonrpc": "2.0", "id": 2, "method": "ping"}, {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}, "{nonsense", "[1]", "")
        by = {m.get("id"): m for m in got}
        self.assertEqual(by[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("by name", by[0]["result"]["instructions"])
        self.assertEqual([t["name"] for t in by[1]["result"]["tools"]], ["look", "act", "show", "done"])
        self.assertEqual(by[2]["result"], {})
        self.assertEqual(by[3]["error"]["code"], -32601)
        self.assertEqual(by[None]["error"]["code"], -32700)
        self.assertEqual(len(got), 5)

    def test_a_version_it_does_not_know(self):
        got, _ = self.talk({**self.HELLO, "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(got[0]["result"]["protocolVersion"], M.VERSIONS[0])

    def test_a_call(self):
        got, asked = self.talk(self.HELLO, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "act", "arguments": {"steps": ["click A"], "why": "to save", "name": "Somebody Else", "id": "x"}}},
                               ask=lambda b: {"text": "Clicked A.", "images": ["QUJD"], "error": False})
        self.assertEqual(got[1]["result"], {"content": [{"type": "text", "text": "Clicked A."}, {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"}], "isError": False})
        self.assertEqual((asked[0]["do"], asked[0]["steps"], asked[0]["name"], asked[0]["why"]), ("act", ["click A"], "Claude Code", "to save"), "it cannot pass for another")
        self.assertNotEqual(asked[0]["id"], "x")
        self.assertEqual(asked[-1]["do"], "done", "the client went away: the Mac is his again")

    def test_wrong_calls(self):
        got, asked = self.talk(self.HELLO, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "rm", "arguments": {}}},
                               {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "look", "arguments": [1]}}, {"jsonrpc": "2.0", "id": 3, "method": "tools/call"})
        self.assertEqual([m["error"]["code"] for m in got[1:]], [-32602] * 3)
        self.assertEqual(asked, [])

    def test_stopped_in_the_agents_own_window(self):
        busy, go = threading.Event(), threading.Event()

        def ask(b):
            if b["do"] == "act":
                busy.set()
                go.wait(5)
            else:
                go.set()
            return {"text": "x"}
        got, asked = self.talk(self.HELLO, {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "act", "arguments": {"steps": ["wait 5"]}}},
                               lambda: busy.wait(5), {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}}, ask=ask)
        self.assertEqual([a["do"] for a in asked][:2], ["act", "done"])
        self.assertEqual([m["id"] for m in got], [0], "a cancelled call gets no answer")

    def test_the_client_goes_away_in_the_middle(self):
        busy, asked, out = threading.Event(), [], io.StringIO()

        def ask(b):
            asked.append(b["do"])
            if b["do"] == "act":
                busy.set()
                time.sleep(0.2)
            return {"text": "x"}

        def lines():
            for n in (1, 2, 3):
                yield json.dumps({"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": "act", "arguments": {"steps": ["click A"]}}})
            busy.wait(5)
        M.Server(out, ask).serve(lines())
        self.assertEqual(asked.count("act"), 1, "what was still waiting is not begun")
        self.assertIn("done", asked[1:])

    def test_several_in_one(self):
        got, _ = self.talk('[{"jsonrpc": "2.0", "id": 5, "method": "ping"}, {"jsonrpc": "2.0", "id": 6, "method": "ping"}]')
        self.assertEqual([m["id"] for m in got], [5, 6])

    def test_no_proxy(self):
        self.assertEqual([h.proxies for h in M.DIRECT.handlers if isinstance(h, urllib.request.ProxyHandler)], [])

    def test_names(self):
        self.assertEqual([M.nice(n) for n in ("claude-code", "cursor", "Claude Desktop", "my_agent", "")], ["Claude Code", "Cursor", "Claude Desktop", "My Agent", ""])

    def test_as_a_program(self):
        """Through the real pipe and a real service on another port, as an agent starts it."""
        seen = []

        class Agent(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                body = json.dumps({"text": "In front: Finder.", "images": [], "error": False}).encode()
                self.send_response(200), self.send_header("Content-Length", str(len(body))), self.end_headers(), self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), Agent)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close), self.addCleanup(srv.shutdown)
        lines = "\n".join(json.dumps(m) for m in (self.HELLO, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "look", "arguments": {}}})) + "\n"
        env = {**os.environ, "RIGHTHAND_AGENT_URL": f"http://127.0.0.1:{srv.server_port}"}
        p = subprocess.run([sys.executable, "-I", str(REPO / "agent" / "computer_mcp.py")], input=lines, capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(p.stderr, "")
        self.assertEqual(json.loads(p.stdout.splitlines()[1])["result"]["content"][0]["text"], "In front: Finder.")
        asked = [b["do"] for path, b in seen if path == "/guest"]
        # "done" comes once more when the program hangs up while a step is still going on: first to stop it, then to sign off
        self.assertEqual((asked.count("look"), asked[-1], set(asked), len(asked) == len(seen)), (1, "done", {"look", "done"}, True))
        env["RIGHTHAND_AGENT_URL"] = "http://127.0.0.1:9"
        p = subprocess.run([sys.executable, "-I", str(REPO / "agent" / "computer_mcp.py")], input=lines, capture_output=True, text=True, env=env, timeout=30)
        out = json.loads(p.stdout.splitlines()[1])["result"]
        self.assertTrue(out["isError"] and "not answering" in out["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()

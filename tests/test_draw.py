#!/usr/bin/env python3
"""Drawing on a page (tools/gui.py: "draw ..."), drawing ahead of the model (core.Ahead), and a model call nobody waits for any more.

    python3 tests/test_draw.py

Nothing is clicked or drawn: the page, the pointer and the model are stand-ins. Whether drawings look right and how long they
take is what tests/eval_draw.py is for."""
import atexit
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
os.environ.update(HOME=str(HOME))
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
sys.path.insert(0, str(REPO / "agent"))
import core  # noqa: E402

core.log = lambda m: None
spec = importlib.util.spec_from_file_location("gui_under_test", REPO / "agent" / "tools" / "gui.py")
gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gui)
W, H = 1600.0, 900.0


class Shapes(unittest.TestCase):
    """A step -> what the pointer does. The page is 1600 by 900 and fills the screen."""

    def setUp(self):
        self.did, self.pens = [], []
        gui.RECT["canvas"] = True
        gui.CANVAS.update(client=[0, 0, W, H], view=[W, H], win=[0, 0, W, H], screen=[W, H], bundle="com.brave.Browser", rect=(0.0, 0.0, 1000.0, 1000.0), at=time.time())
        gui.PENS.clear()
        gui.SEEN["at"] = time.time()
        self.over, self.late, self.open_, self.asked = None, False, False, 0
        for name, stand_in in (("_front", lambda: {"bundle": "com.brave.Browser"}), ("_web_js", self.page), ("_act", lambda a: self.did.extend(a) or True), ("_dialog", lambda: "")):
            p = mock.patch.object(gui, name, stand_in)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: (gui.CANVAS.clear(), gui.RECT.update(canvas=False)))

    def page(self, bundle, js, timeout=12, op=""):
        if js == gui.JS_TAKEN:
            self.asked += 1
            return json.dumps([self.asked if self.late else 99, self.open_])
        if "toolbar-" in js:
            return json.dumps({"over": self.over, "i": 0} if self.over else {"clicks": True, "ups": 0})
        self.pens.append(json.loads(js.split("corners] = ")[1].split(", was")[0]))
        return json.dumps({"was": {"line": "#1e1e1e", "fill": "transparent", "corners": "round"}, "left": 0})

    def draw(self, step):
        self.did.clear()
        self.assertTrue(gui._step1(step).startswith("Drew the "), step)
        return [a["do"] for a in self.did]

    def test_two_corners_are_one_drag(self):
        self.assertEqual(self.draw("draw rectangle @200,300 @450,500"), ["drag"])
        self.assertEqual(self.did[0]["points"], [[200, 300], [450, 500]])
        self.assertEqual(self.pens[-1], ["#1e1e1e", "transparent", ""])  # the corners of a box stay as he has them

    def test_a_line_through_many_places_is_clicked(self):
        self.assertEqual(self.draw("draw line #2f9e44 #b2f2bb @500,300 @600,250 @700,300 @500,300"), ["click"] * 4)
        self.assertEqual((self.did[0]["x"], self.did[-1]["x"], self.pens[-1]), (500, 500, ["#2f9e44", "#b2f2bb", "sharp"]))
        self.assertEqual(len(self.draw("draw curve @100,300 @200,250 @300,300")), 4)  # left open: its last corner once more ends it
        self.assertEqual(self.pens[-1][2], "round")

    def test_two_corners_too_close_would_end_it(self):
        self.assertEqual(len(self.draw("draw line @500,300 @502,302 @600,250 @700,300")), 4)

    def test_more_clicks_than_the_app_takes_at_once(self):
        with mock.patch.object(gui, "_act", lambda a: self.did.append(len(a)) or True):
            self.did.clear()
            gui._step1("draw line " + " ".join(f"@{100 + 20 * i},{300 + 40 * (i % 2)}" for i in range(30)))
        self.assertEqual((max(self.did), sum(self.did)), (12, 31))

    def test_it_waits_until_the_page_has_had_every_click(self):
        self.late = True   # they arrive one by one. (The next shape's tool was chosen before the last had come, and sides were missing.)
        self.draw("draw line @500,300 @600,250 @700,300 @500,300")
        self.assertEqual(self.asked, 4)

    def test_a_line_left_open_is_ended(self):
        self.open_ = True
        self.assertEqual(self.draw("draw line @500,300 @600,250 @700,300 @500,300")[-1], "key")

    def test_words_in_a_shape(self):
        self.assertEqual(self.draw("draw rectangle @200,300 @450,500: Pay now"), ["drag", "key", "wait", "type", "key"])
        self.assertEqual(self.did[3]["text"], "Pay now")
        self.assertEqual(gui.risky("draw rectangle @200,300 @450,500: Delete the account"), "")
        self.assertNotEqual(gui.risky("draw a.pdf to Trash"), "")

    def test_three_numbers_are_places_in_a_scene(self):
        back, right, front, left = (gui._isometric(*p, 0, W, H) for p in ((0, 0), (100, 0), (100, 100), (0, 100)))
        self.assertAlmostEqual(back[0], front[0])
        self.assertAlmostEqual(right[1], left[1])
        self.assertAlmostEqual((right[0] - left[0]) / 1000 * W, 2 * (front[1] - back[1]) / 1000 * H)  # twice as wide as high
        for x, y in (back, right, front, left):
            self.assertTrue(150 <= x <= 850 and 150 <= y <= 870, (x, y))
        self.draw("draw line @0,0,0 @100,0,0")
        self.assertEqual([round(v) for v in self.did[0]["points"][1]], [round(v) for v in right])

    def test_a_block_shows_three_sides(self):
        self.assertEqual(self.draw("draw block #1e1e1e #ffec99 @20,10,0 @45,30,18"), ["click"] * 15)
        self.assertEqual(self.draw("draw block @20,10,0 @45,30,0"), ["click"] * 5)  # flat on the ground: only its top
        with self.assertRaisesRegex(ValueError, "opposite corners"):
            gui._step1("draw block @20,10 @45,30")

    def test_a_circle_about_a_place_is_round(self):
        self.draw("draw circle @60,20,14 6")
        (x1, y1), (x2, y2) = self.did[0]["points"]
        self.assertAlmostEqual((x2 - x1) * W, (y2 - y1) * H)

    def test_what_cannot_be_drawn_is_said(self):
        self.over = "Library"
        with self.assertRaisesRegex(RuntimeError, "is not on the drawing area: 'Library'"):
            gui._step1("draw rectangle @960,20 @990,60")
        self.assertEqual(self.did, [])
        gui.RECT["canvas"] = False
        with self.assertRaisesRegex(RuntimeError, "no drawing area in front"):
            gui._step1("draw rectangle @200,300 @450,500")

    def test_his_pens_are_put_back(self):
        self.draw("draw line #e03131 @200,300 @450,500 @500,300")
        gui._put_pens_back()
        self.assertEqual((self.pens[-1], gui.PENS), (["#1e1e1e", "transparent", "round"], {}))

    def test_what_is_a_shape(self):
        for step in ("draw ellipse #1971c2 #a5d8ff @1,2 @3,4", "draw text @300,400: Title: one", "draw line @1,2 to @3,4", "draw circle @1,2,-3 4.5", "Draw Rectangle @10.5,20 @30,40"):
            self.assertEqual(gui.gui_shape(step), "yes", step)
        for step in ("draw @200,300 to @450,500", "drag @1,2 to @3,4", "draw a.pdf to Trash", "click @1,2", "draw line"):
            self.assertEqual(gui.gui_shape(step), "", step)

    def test_the_instructions_are_complete_and_the_scripts_can_be_read(self):
        self.assertNotIn("__", gui.how_to_draw(W, H))
        if sys.platform == "darwin":
            for js in (gui.JS_TAKEN, gui.JS_TOOL.replace("__TOOL__", '["Line","line"]').replace("__POINTS__", "[[1,2]]"), gui.JS_PENS.replace("__PENS__", '["#1e1e1e","transparent",""]')):
                p = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", "function run(a) { new Function('return ' + a[0]); return 'fine'; }", js], capture_output=True, text=True, timeout=20)
                self.assertEqual(p.stdout.strip(), "fine", p.stderr[:300])


class WhichBrowser(unittest.TestCase):
    """Two browsers of one name are running, his and an agent's: the scripts go to the one in front."""

    def test_by_its_process(self):
        gui.PIDS.clear()
        with mock.patch.object(gui, "_front", lambda: {"bundle": "com.brave.Browser", "pid": 41}):
            self.assertEqual(gui._browser_pid("com.brave.Browser"), 41)
        with mock.patch.object(gui, "_front", lambda: {"bundle": "app.righthand.Righthand", "pid": 7}):  # the island is in front of it
            self.assertEqual((gui._browser_pid("com.brave.Browser"), gui._browser_pid("com.google.Chrome")), (41, 0))


class DrawingAhead(unittest.TestCase):
    def go(self, replies, result=lambda s: "Drew it.", on_event=lambda e: None, takes=0.05):
        """One request, with these replies of the model's. -> (the answer, in which order things happened, what the model was told)"""
        order, told, left = [], [], list(replies)

        def model(messages, *_, on_delta=None, **__):
            told.append(messages[-1]["content"])
            order.append(f"model {len(told)}")
            words = left.pop(0)
            on_delta(words)
            return {"content": words}

        def ui_step(step):
            time.sleep(takes)
            order.append(step)
            return result(step)

        def look(**_):
            order.append("look")
            return "The canvas now."
        T = lambda name, fn: core.Tool(name, "internal", "", {"step": {}, "brief": {}}, [], fn)  # noqa: E731
        with mock.patch.dict(core.TOOLS, {"ui_step": T("ui_step", ui_step), "ui_after": T("ui_after", look), "gui_drew": T("gui_drew", lambda: ""),
                                          "gui_shape": T("gui_shape", lambda step: "yes" if step.startswith("draw") else "")}, clear=True), mock.patch.object(core, "chat", model):
            out = core.run("Draw a house", actions=True, screen=True, on_event=on_event)
        return out, order, told

    def test_the_next_ones_are_written_while_these_are_drawn(self):
        said = []
        out, order, told = self.go(["> draw A\n> draw B\n", "> draw C\nAll there.", "Your house is there."], on_event=lambda e: said.append(e.get("delta") or ""))
        self.assertLess(order.index("model 2"), order.index("draw B"))
        self.assertEqual([x for x in order if x.startswith("draw") or x == "look"], ["draw A", "draw B", "draw C", "look"])
        self.assertEqual((out["answer"], "".join(said)), ("Your house is there.", "Your house is there."))  # not a word of it before it has looked
        self.assertEqual([s["result"] for s in out["steps"]], ["Drew it."] * 3)

    def test_words_alone_end_it_and_are_checked_too(self):
        out, order, told = self.go(["> draw A\n", "That is all.", "Done, a house."])
        self.assertEqual(out["answer"], "Done, a house.")
        self.assertLess(order.index("look"), order.index("model 3"))

    def test_other_steps_wait_their_turn(self):
        _, order, _ = self.go(["> draw A\n> key delete\n> draw B\n", "Done.", "Done."])
        self.assertEqual([x for x in order if x[:4] in ("draw", "key ")], ["draw A", "key delete", "draw B"])

    def test_one_that_is_off_the_canvas_does_not_stop_the_others(self):
        out, order, told = self.go(["> draw A\n> draw B\nDone.", "Done but for one."], result=lambda s: "error: @1,1 is not on the drawing area: x" if s == "draw A" else "Drew it.")
        self.assertIn("draw B", order)
        self.assertIn("Not drawn:\n> draw A", told[-1])
        self.assertEqual(len(out["failed"]), 1)

    def test_when_the_page_is_gone_nothing_more_is_drawn(self):
        out, order, told = self.go(["> draw A\n> draw B\n> draw C\nDone.", "The page is gone."], result=lambda s: "error: there is no drawing area in front")
        self.assertEqual([x for x in order if x.startswith("draw")], ["draw A"])
        self.assertIn("no drawing area", told[-1])

    def test_he_stops_it_in_the_middle(self):
        seen = []

        def listen(e):
            if "tool" in e:
                seen.append(e)
                if len(seen) == 2:
                    raise core.HungUp
        with self.assertRaises(core.HungUp):
            self.go(["> draw A\n> draw B\n> draw C\n", "> draw D\n", "Done.", "Done."], on_event=listen)
        time.sleep(0.3)
        self.assertEqual(len(seen), 2)


class WhatASmallWindowSays(unittest.TestCase):
    """After a sum on the Calculator the app and the window are what they were: what has changed is in it."""

    def after(self, text, now="In front: Calculator."):
        asked = []

        def hands(path, body=None, timeout=30):
            asked.append(path)
            return json.dumps({"text": text}).encode(), {}
        with mock.patch.object(gui, "_hands", hands), mock.patch.object(gui, "_page_loaded", lambda *_: None), mock.patch.object(gui, "_front", lambda: {}), \
                mock.patch.object(gui, "_observe", lambda **_: now), mock.patch.dict(gui.LAST, {"state": "In front: Calculator."}):
            return gui.ui_after(brief=True), asked

    def test_told_at_once(self):
        self.assertIn("The window says: 5×18\n90", self.after("5×18\n90")[0])

    def test_not_when_it_says_much_or_something_else_is_in_front(self):
        self.assertEqual(self.after("word " * 100)[0], "In front: Calculator.")
        self.assertEqual(self.after("90", now="In front: Notes."), ("In front: Notes.", []))


class NobodyWaits(unittest.TestCase):
    """While he speaks, each pause starts a question that the next one replaces."""

    def test_the_connection_to_the_model_is_cut_while_it_thinks(self):
        s = socket.create_server(("127.0.0.1", 0))
        ended = threading.Event()

        def server():
            c, _ = s.accept()
            c.recv(65536)
            c.settimeout(5)
            try:
                while c.recv(65536):  # it says nothing, and hears when the caller has gone
                    pass
                ended.set()
            except OSError:
                pass
        threading.Thread(target=server, daemon=True).start()
        t0 = time.time()
        with mock.patch.object(core._run_state, "gone", lambda: time.time() - t0 > 0.3, create=True), \
                mock.patch.object(core._run_state, "url", f"http://127.0.0.1:{s.getsockname()[1]}/v1/chat/completions", create=True):
            with self.assertRaises(core.HungUp):
                core.chat([{"role": "user", "content": "x"}], None, 10, on_delta=lambda d: None)
        self.assertLess(time.time() - t0, 1.5)
        self.assertTrue(ended.wait(2))
        s.close()

    def test_the_adapter_stops_listening_to_the_tool(self):
        spec_ = importlib.util.spec_from_file_location("bridge_under_test", REPO / "llm" / "plan_bridge.py")
        sys.path.insert(0, str(REPO / "llm"))
        bridge = importlib.util.module_from_spec(spec_)
        spec_.loader.exec_module(bridge)
        import queue
        t0 = time.time()
        with self.assertRaises(ConnectionResetError):
            bridge.heard(queue.Queue(), lambda: time.time() - t0 > 0.2, 60)
        self.assertLess(time.time() - t0, 1)
        with self.assertRaises(queue.Empty):
            bridge.heard(queue.Queue(), lambda: False, 0.05)


if __name__ == "__main__":
    unittest.main()

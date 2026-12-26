#!/usr/bin/env python3
"""Do drawings look right, and how long do they take? Run this after changing how Righthand draws or what the model is told of it.

The real model, through the real loop and the real step code (agent/tools/gui.py), on the real Excalidraw. But the page is one that
nobody sees (tests/eval_draw_page.swift): it has a storage of its own that is thrown away, nothing appears on the screen, and the
pointer stays where it is. Needs the assistant's service running, and the internet.

    .venv/bin/python tests/eval_draw.py --out /tmp/drawings [--only scene] [--agent DIR]

first: seconds until something is drawn. pauses: when nothing was drawn for more than 1.5 s. Then look at the pictures.
--agent  another copy of agent/ to compare with (an earlier version checked out elsewhere)
"""
import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
W, H = 1685.0, 956.0
HOUSE = ["draw line @150,700 @850,700", "draw rectangle @200,520 @350,700", "draw line @185,520 @275,400 @365,520 @185,520", "draw rectangle @257,600 @293,700",
         "draw ellipse @380,490 @442,625", "draw rectangle @405,620 @417,700", "draw ellipse @480,460 @840,790", "draw rectangle @560,550 @760,700"]
MAP = ["draw rectangle #2f9e44 #b2f2bb @180,210 @828,818", "draw line #1971c2 #a5d8ff @450,210 @558,210 @558,818 @450,818 @450,210", "draw rectangle #1e1e1e #ffc9c9 @672,218 @822,362: Keep",
       "draw ellipse #1971c2 #a5d8ff @237,520 @285,584: L", "draw text @400,165: The Siege"]
CASES = {  # what is there already, and what he asks for
    "scene": (HOUSE, "Make this whole thing look like one isometric scene, with people playing in the football arena."),
    "house": ([], "Draw a house, a football arena, and scenery."),
    "flow": ([], "Draw a flowchart: user signs up, then we check the email, if it is valid create the account, otherwise show an error."),
    "add": (HOUSE, "Add a car next to the house."),
    "sun": (HOUSE, "Draw a sun above the house."),
    # His own drawing has to be as it was afterwards, and nothing may lie on it. (Righthand drew over it twice, 2026-12-26.)
    "again": (HOUSE, "Draw me an isometric landscape with a house, trees, and a football field on a new Excalidraw tab."),
    "next": (HOUSE, "Draw me an isometric landscape."),
    "oops": (HOUSE, "You drew it on top of something else."),   # which it did, with MAP
    "fresh": (HOUSE, "Do it in a fresh tab. What are you doing?"),
}
CLEAR = {"again", "next", "oops", "fresh"}
HOVER = """(() => { const c = document.elementFromPoint(%f, %f) || document.body, o = {clientX: %f, clientY: %f, bubbles: true, cancelable: true, composed: true,
  pointerId: 1, pointerType: 'mouse', isPrimary: true, button: -1}; c.dispatchEvent(new PointerEvent('pointermove', o)); c.dispatchEvent(new MouseEvent('mousemove', o)); return ''; })()"""
KEY = """(() => { const a = document.activeElement; for (const t of ['keydown', 'keyup']) (a && a !== document.body ? a : document).dispatchEvent(new KeyboardEvent(t,
  {key: %s, code: %s, keyCode: %d, metaKey: %s, bubbles: true, cancelable: true})); return ''; })()"""
KEYS = {"escape": ("Escape", "Escape", 27), "delete": ("Backspace", "Backspace", 8), "return": ("Enter", "Enter", 13)}


class Page:
    """Stands in for Righthand.app: takes what would go to the screen."""

    def __init__(self, program: Path) -> None:
        self.p = subprocess.Popen([str(program), "https://excalidraw.com/"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        time.sleep(5)
        self.js(f"for (const [k, v] of [['width', {W}], ['height', {H}]]) Object.defineProperty(screen, k, {{value: v}}); ''")

    def ask(self, **o) -> str:
        self.p.stdin.write((json.dumps(o) + "\n").encode())
        self.p.stdin.flush()
        d = json.loads(self.p.stdout.readline())
        if not d["ok"]:
            raise RuntimeError(d["e"][:300])
        return d["r"]

    def js(self, js: str) -> str:
        return self.ask(js=js)

    def mouse(self, kind: str, x: float, y: float, count: int = 1) -> None:
        if kind == "move":  # macOS passes a bare move only to the window under the real pointer
            self.js(HOVER % (x, y, x, y))
        else:
            self.ask(mouse=kind, x=x, y=y, count=count)

    def hands(self, path: str, body: dict | None = None, timeout: int = 30):
        if path == "/screenshot":
            f = Path(tempfile.gettempdir()) / "righthand-eval.jpg"
            self.ask(shot=str(f), max_pixels=420_000)
            return f.read_bytes(), {"X-Screen-Width": str(W), "X-Screen-Height": str(H), "X-Rect": f"0,0,{W},{H}"}
        for a in body["actions"] if path == "/input" else []:
            self.act(a)
        here = {"app": "Brave Browser", "bundle": "com.brave.Browser", "now": "Brave Browser", "elements": [], "displays": 1, "x": 0, "y": 0, "screen": True, "accessibility": True}
        return json.dumps(here if path in ("/state", "/elements", "/look", "/status", "/input") else {}).encode(), {}

    def act(self, a: dict) -> None:
        at = [(p[0] / 1000 * W, p[1] / 1000 * H) for p in (a.get("points") or ([(a["x"], a["y"])] if "x" in a else []))]
        if a["do"] in ("click", "move"):
            self.mouse("move", *at[0])
            for n in range(1, 0 if a["do"] == "move" else 3 if a.get("double") else 2):
                time.sleep(0.012)
                self.mouse("down", *at[0], n)
                self.mouse("up", *at[0], n)
            time.sleep(0.015)
        elif a["do"] == "drag":
            self.mouse("move", *at[0])
            self.mouse("down", *at[0])
            for (x1, y1), (x2, y2) in zip(at, at[1:]):
                for f in (0.5, 1):
                    time.sleep(0.017)
                    self.mouse("drag", x1 + (x2 - x1) * f, y1 + (y2 - y1) * f)
            time.sleep(0.017)
            self.mouse("up", *at[-1])
        elif a["do"] == "key":
            for chord in a["keys"].split():
                k = chord.split("+")[-1]
                key, code, n = KEYS.get(k, (k, "Key" + k.upper(), ord(k[0].upper())))
                self.js(KEY % (json.dumps(key), json.dumps(code), n, "true" if "cmd+" in chord else "false"))
                time.sleep(0.03)
        elif a["do"] == "type":
            self.js("(() => { const e = document.activeElement; if (e && 'value' in e) { e.value += %s; e.dispatchEvent(new Event('input', {bubbles: true})); } return ''; })()" % json.dumps(a["text"]))
        elif a["do"] == "wait":
            time.sleep(a.get("seconds", 0.1))


def shapes(page: Page) -> dict:
    """What Excalidraw has kept: every shape and where it is."""
    return {e["id"]: (round(e["x"]), round(e["y"]), round(e["x"] + e["width"])) for e in json.loads(page.js("localStorage.getItem('excalidraw') || '[]'")) if not e.get("isDeleted")}


def there_already(page: Page, step: str, gui) -> str:
    """Another tab of Excalidraw is this page, loaded again."""
    verb, _, rest = step.partition(" ")
    if verb in ("go", "open"):
        if verb == "go":
            page.js("location.reload(); ''")
            time.sleep(4)
            gui.OPENED["at"] = time.time()
            page.js(f"for (const [k, v] of [['width', {W}], ['height', {H}]]) Object.defineProperty(screen, k, {{value: v}}); ''")
        return f"Went to {rest}." if verb == "go" else f"Opened {rest}."
    return "Pressed it." if step in ("key cmd+t", "key cmd+n", "key cmd+shift+n") else ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--agent", default=str(HERE.parent / "agent"))
    ap.add_argument("--model-url", default="http://127.0.0.1:8757/v1/chat/completions")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, args.agent)
    import core
    core.log = lambda m: None
    core.load_tools()
    core.ASSISTANT_LLM_URL = args.model_url
    gui = sys.modules["righthand_tools_gui"]
    program = Path(tempfile.mkdtemp(prefix="righthand-eval-")) / "page"
    subprocess.run(["swiftc", "-O", str(HERE / "eval_draw_page.swift"), "-o", str(program)], check=True, stderr=subprocess.DEVNULL)
    bad, step_fn = 0, core.TOOLS["ui_step"].fn
    for name, (there, prompt) in CASES.items():
        if args.only and args.only != name:
            continue
        page = Page(program)
        gui._web_js = lambda bundle, js, timeout=12, op="", page=page: page.js(js).strip()
        gui._hands, gui._scripts_ok, gui._dialog = page.hands, lambda b: True, lambda: ""
        gui._front, gui._page_map, gui._page_loaded = lambda: {"app": "Brave Browser", "bundle": "com.brave.Browser"}, lambda *a: (1.0, 1.0, 0.0, 0.0), lambda *a: None
        gui.PENS.clear() if hasattr(gui, "PENS") else None
        core.TOOLS["gui_observe"].fn()
        for step in there:
            core.TOOLS["ui_step"].fn(step=step)
        gui.PAGE_MAP[("com.brave.Browser", (W, H), tuple(json.loads(page.js("JSON.stringify([screenX, screenY, outerWidth, outerHeight])"))))] = ((1.0, 1.0, 0.0, 0.0), time.time())
        core.TOOLS["ui_after"].fn()
        time.sleep(0.6)
        his = shapes(page)
        history = []
        if name in ("oops", "fresh"):
            core._run_state.began = 1
            for step in MAP:
                core.TOOLS["ui_step"].fn(step=step)
            core.TOOLS["ui_after"].fn()
            core._run_state.began = 0
            history = [{"role": "user", "content": "Open Excalidraw and draw a fire emblem map."}, {"role": "assistant", "content": "The map is all there: terrain, a keep and both armies."}]
        for t, does in (("ui_step", core.TOOLS["ui_step"].fn),):  # what opens apps and pages stays on this page
            core.TOOLS[t].fn = lambda step, does=does, page=page: there_already(page, step, gui) or does(step=step)
        seen, at, t0 = core.TOOLS["gui_observe"].fn(), [], time.time()
        got = core.run(prompt, actions=True, screen=True, observation=seen, max_steps=24, max_tokens=900, history=history, on_event=lambda e: at.append(time.time() - t0) if "tool" in e else None)
        total = time.time() - t0
        time.sleep(0.5)
        page.ask(shot=str(out / f"{name}.jpg"), max_pixels=900_000)
        if name in CLEAR:
            now = shapes(page)
            right = max(b[2] for b in his.values())
            print(f"       his drawing {'as it was' if all(now.get(k) == v for k, v in his.items()) else 'CHANGED'}, "
                  f"{sum(1 for k, b in now.items() if k not in his and b[0] < right)} of {len(now) - len(his)} new shapes on or left of it")
        core.TOOLS["ui_step"].fn = step_fn
        page.p.stdin.close()
        bad += bool(got["failed"]) or not at
        print(f"{name:6} first {at[0] if at else 0:5.1f} s, all {total:5.1f} s, {len(at)} steps, {len(got['failed'])} failed, pauses "
              f"{[round(b - a, 1) for a, b in zip(at, at[1:]) if b - a > 1.5]}: {got['answer'][:100]}" + "".join(f"\n       failed: {f['error'][:200]}" for f in got["failed"]), flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

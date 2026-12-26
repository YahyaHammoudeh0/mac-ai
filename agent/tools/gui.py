# righthand: platform=darwin role=hub
"""See and operate any app on screen, the way a person would.

gui_see lists an app's elements as text (Accessibility tree, via Peekaboo). gui_look hands the model a screenshot:
the local model reads images and points at things in 0-1000 coordinates. The action tools click, type, press keys
and scroll through Peekaboo (brew install steipete/tap/peekaboo), and every one of them returns a fresh screenshot,
so the model sees the result of an action without spending another round on looking. gui_do runs several actions
in one go.

Speed (M3 Max): screenshot 0.05 s, a click about 0.7 s all in, the model about 1.2 s per round at 896 px.
`screen_width` in ~/.config/righthand/config.json trades reading small text (1024, 1280) against speed (896, the default).

Needs Accessibility and Screen Recording for Peekaboo's helper. If this Python itself has Screen Recording,
screenshots use /usr/sbin/screencapture, which is several times faster.
"""
from __future__ import annotations

import ctypes
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import core
from core import tool

PEEKABOO = shutil.which("peekaboo") or next((p for p in ("/opt/homebrew/bin/peekaboo", "/usr/local/bin/peekaboo")
                                              if shutil.os.path.exists(p)), "")
MAX_CHARS = 4000
SETTLE_S = 0.15  # let the app react before the screenshot that follows an action
PERM_HELP = ("macOS blocked the GUI action. Grant Accessibility and Screen Recording (System Settings > Privacy & "
             "Security) to Peekaboo and to the agent's Python, "
             "then retry. `peekaboo permissions` shows the current state.")
SHOT_DIR = Path(tempfile.gettempdir()) / "righthand-screen"
SCREEN = {"w": 0.0, "h": 0.0}  # size in points of the display that is worked on


HANDS_URL = "http://127.0.0.1:8756"  # Righthand.app (app/Hands.swift): screenshots and input under the app's own permissions
SEEN = {"at": 0.0}                   # when the model was last given a screenshot
NOW = {"text": ""}                   # what Righthand.app read from the system after the last input (front app, focused field)


class HandsDown(Exception):
    """Righthand.app is not running: fall back to Peekaboo."""


def _hands(path: str, body: dict | None = None, timeout: int = 30):
    try:
        token = (core.CONFIG_DIR / "hands-token").read_text().strip()
    except OSError as e:
        raise HandsDown(str(e)) from e
    req = urllib.request.Request(HANDS_URL + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(), r.headers
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or f"HTTP {e.code}"
        except ValueError:
            msg = f"HTTP {e.code}"
        raise RuntimeError(msg) from e
    except TimeoutError as e:  # it is there, and may still do it: nobody else must do it a second time, or while he uses the mouse
        raise RuntimeError("Righthand did not say in time whether this was done, perhaps because the person at the Mac is using it. Look before you go on") from e
    except (urllib.error.URLError, OSError) as e:
        raise HandsDown(str(e)) from e


GUEST = {"id": ""}  # another agent whose step this is (guests.py): the app stops its input in the middle when he presses Esc


def _guest() -> dict:
    """Whose step it is, so that the app can stop it in the middle: another agent's, or which of his own requests."""
    if GUEST["id"]:
        return {"guest": GUEST["id"]}
    run = getattr(core._run_state, "island", "")
    return {"run": run} if run else {}


def _yield() -> None:
    """Wait while he uses the mouse or keyboard, before a step that does not go through /input (which waits itself),
    and give up if he does not pause, or has stopped the agent whose step this is."""
    try:
        _hands("/yield", _guest(), timeout=45)
    except HandsDown:
        pass


def _act(actions: list[dict], only: int = 0) -> bool:
    """Send input through Righthand.app. False if the app is not running (the caller then uses Peekaboo).
    only: the process it is meant for. Nothing more is sent once another one is in front."""
    try:
        NOW["text"] = str(json.loads(_hands("/input", {"actions": actions, **({"only": only} if only else {}), **_guest()}, timeout=60)[0]).get("now") or "")
        return True
    except HandsDown:
        NOW["text"] = ""
        return False


READY = {"at": 0.0}


def _ready() -> None:
    """Refuse to act when Righthand cannot see the screen or cannot send input: acting blind is how a wrong 'done'
    happens. (Skipped when Righthand.app is not running and Peekaboo is doing the work.)"""
    if time.time() - READY["at"] < 5:  # permissions do not change in the middle of a task
        return
    try:
        st = json.loads(_hands("/status", timeout=5)[0])
    except HandsDown:
        return
    if not st.get("screen"):
        raise RuntimeError("nothing was done: Righthand is not allowed to see the screen, so it will not click or type blind. "
                           "In System Settings > Privacy & Security > Screen & System Audio Recording, turn on Righthand, "
                           "then quit and reopen Righthand")
    if not st.get("accessibility"):
        raise RuntimeError("nothing was done: Righthand is not allowed to control the Mac. In System Settings > Privacy & "
                           "Security > Accessibility, turn on Righthand")
    READY["at"] = time.time()


def _must_have_seen() -> None:
    if time.time() - SEEN["at"] > 180:
        raise RuntimeError("you have no current screenshot, so a position would be a guess. Call gui_look first; if "
                           "that fails, stop and say that Righthand cannot see the screen")


def _own_capture_allowed() -> bool:
    """True if this process may record the screen itself (then screencapture works and is fast)."""
    try:
        cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        return bool(cg.CGPreflightScreenCaptureAccess())
    except (OSError, AttributeError):
        return False


FAST_CAPTURE = _own_capture_allowed()
core.log(f"gui: screenshots via {'screencapture (fast)' if FAST_CAPTURE else 'Peekaboo'}")


def _peek(args: list[str], timeout: int = 25) -> dict:
    if not PEEKABOO:
        raise RuntimeError("Peekaboo is not installed (brew install steipete/tap/peekaboo).")
    p = subprocess.run([PEEKABOO, *args, "--json"], capture_output=True, text=True, timeout=timeout)
    try:
        out = json.loads(p.stdout)
    except ValueError:
        out = {"success": False, "error": {"message": (p.stderr or p.stdout).strip()[:300]}}
    if not out.get("success"):
        msg = (out.get("error") or {}).get("message", "failed")
        if re.search(r"permission|not authorized|accessibility|screen recording|denied", msg, re.I):
            raise RuntimeError(f"{msg} -- {PERM_HELP}")
        raise RuntimeError(msg[:300])
    return out


def _app(app: str) -> list[str]:
    """Peekaboo's app selector. A name can match several processes (helpers, login items), so use the app's pid."""
    if not app:
        return []
    try:
        pids = subprocess.run(["/usr/bin/pgrep", "-x", app], capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        pids = []
    return ["--app", f"PID:{pids[0]}" if pids else app]


def _short(s: object, n: int = 60) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def _screen_size() -> None:
    if SCREEN["w"]:
        return
    try:
        out = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e",
                              "ObjC.import('AppKit'); const f = $.NSScreen.screens.objectAtIndex(0).frame; f.size.width + ' ' + f.size.height"],
                             capture_output=True, text=True, timeout=10).stdout.split()
        SCREEN.update(w=float(out[0]), h=float(out[1]))
    except (ValueError, IndexError, OSError, subprocess.SubprocessError):
        pass


RECT = {"last": (0.0, 0.0, 1000.0, 1000.0), "shown": (0.0, 0.0, 1000.0, 1000.0)}  # x, y, w, h of a screenshot on the screen, in 0-1000


CANVAS: dict = {}  # the drawing area of the web page in front: where it is in the page, and (once measured) on screen
DROPPED: dict = {}  # what was dragged by its name and where to, until it has been looked at: only the screen shows whether it moved
DREW = {"n": 0}    # positions used on that drawing area since it was last looked at: the result has to be checked by eye


PAGE_MAP: dict = {}  # (bundle, window and page size) -> (kx, ky, ox, oy): page position -> screen points


DISPLAY = {"at": 0.0, "n": 1, "x": 0.0, "y": 0.0}  # the display positions are on (0-1000), and where it begins among all of them


def _on_display(win: list) -> list:
    """A page says where its window is among all displays. Positions here are on one of them: that of the window in front."""
    if DISPLAY["n"] > 1 or time.time() - DISPLAY["at"] > 5:
        try:
            d = json.loads(_hands("/look", {}, timeout=5)[0])
            DISPLAY.update(at=time.time(), n=int(d["displays"]), x=float(d["x"]), y=float(d["y"]))
        except (HandsDown, RuntimeError, ValueError, KeyError):
            DISPLAY.update(at=time.time(), n=1, x=0.0, y=0.0)
    return [win[0] - DISPLAY["x"], win[1] - DISPLAY["y"], *win[2:]]


def _page_map(bundle: str, view: list, win: list, probe: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """How positions inside the web page map to the screen. A browser does not say where a page sits inside its
    window (toolbars, sidebars and zoom all move it), so it is measured: the pointer is put on two spots inside
    `probe` (a part of the page, in page coordinates) and the page is asked where it saw it. Done once per page
    size and window position."""
    key = (bundle, tuple(view), tuple(win))
    got = PAGE_MAP.get(key)
    if got and time.time() - got[1] < 6 * 3600:  # the key holds the window's and the page's size: it changes when they do
        return got[0]
    l, t, r, b = probe
    iw, ih = view
    sx, sy, ow, oh = win
    zoom = ow / iw if iw and 0.3 < ow / iw < 5 else 1.0
    # a first guess (page at the bottom-left of the window, no sidebar), used to aim and if measuring fails
    kx, ky, ox, oy = zoom, zoom, sx, sy + oh - ih * zoom
    sw, sh = SCREEN_PT["w"], SCREEN_PT["h"]
    try:
        _web_js(bundle, "(() => { window.__righthand_mm = null; if (!window.__righthand_l) { window.__righthand_l = 1; "
                        "addEventListener('mousemove', e => { window.__righthand_mm = [e.clientX, e.clientY]; }, true); } "
                        "return 'ok'; })()")
        seen = []
        for f in (0.35, 0.65, 0.5, 0.42, 0.58):  # the first move after the browser comes to the front is often not reported
            px, py = ox + (l + (r - l) * f) * kx, oy + (t + (b - t) * f) * ky  # screen points
            _web_js(bundle, "window.__righthand_mm = null; 'ok'")
            _act([{"do": "move", "x": min(999, max(1, px / sw * 1000)), "y": min(999, max(1, py / sh * 1000))}])
            time.sleep(0.04)
            at = json.loads(_web_js(bundle, "JSON.stringify(window.__righthand_mm)") or "null")
            if at:
                seen.append((px, py, float(at[0]), float(at[1])))
            if len(seen) >= 2 and abs(seen[-1][2] - seen[0][2]) > 20 and abs(seen[-1][3] - seen[0][3]) > 20:
                break
        if len(seen) >= 2 and abs(seen[-1][2] - seen[0][2]) > 20 and abs(seen[-1][3] - seen[0][3]) > 20:
            kx = (seen[-1][0] - seen[0][0]) / (seen[-1][2] - seen[0][2])
            ky = (seen[-1][1] - seen[0][1]) / (seen[-1][3] - seen[0][3])
            ox, oy = seen[0][0] - kx * seen[0][2], seen[0][1] - ky * seen[0][3]
        elif seen:  # one sighting fixes where the page is, with the zoom as estimated
            ox, oy = seen[0][0] - kx * seen[0][2], seen[0][1] - ky * seen[0][3]
        else:
            core.log("gui: could not measure where the page is; using an estimate, and measuring again next time")
            return kx, ky, ox, oy
    except Exception as e:  # noqa: BLE001
        core.log(f"gui: could not measure where the page is ({e}); using an estimate, and measuring again next time")
        return kx, ky, ox, oy
    PAGE_MAP[key] = ((kx, ky, ox, oy), time.time())
    return kx, ky, ox, oy


SCREEN_PT = {"w": 1728.0, "h": 1117.0}  # the display in points, as the page reports it


def _canvas_rect() -> tuple[float, float, float, float]:
    """Where the page's drawing area is on the screen (0-1000). Measured when the first position on it is used."""
    c = CANVAS
    if c.get("rect") and time.time() - c.get("at", 0) < 300:
        return c["rect"]
    SCREEN_PT.update(w=float(c["screen"][0]), h=float(c["screen"][1]))
    l, t, r, b = c["client"]
    kx, ky, ox, oy = _page_map(c["bundle"], c["view"], c["win"], (l, t, r, b))
    sw, sh = SCREEN_PT["w"], SCREEN_PT["h"]
    c["rect"] = ((ox + l * kx) / sw * 1000, (oy + t * ky) / sh * 1000, (r - l) * kx / sw * 1000, (b - t) * ky / sh * 1000)
    c["at"] = time.time()
    core.log(f"gui: canvas on screen at {[round(v) for v in c['rect']]}")
    return c["rect"]


def _covered(x: float, y: float) -> str:
    """What lies over this spot of the drawing area (a toolbar, a panel), or "" if the canvas itself is there."""
    c = CANVAS
    if not (RECT.get("canvas") and c.get("client")):
        return ""
    l, t, r, b = c["client"]
    cx, cy = l + x / 1000 * (r - l), t + y / 1000 * (b - t)
    try:
        return _web_js(c["bundle"], "(() => { const e = document.elementFromPoint(%f, %f); if (!e || e.tagName === 'CANVAS') return ''; "
                                    "const n = e.closest('[aria-label],[title],button,label,[role]'); "
                                    "return ((n && (n.getAttribute('aria-label') || n.getAttribute('title') || n.innerText)) || e.tagName || 'something')"
                                    ".trim().slice(0, 40) || 'a panel'; })()" % (cx, cy)).strip()
    except Exception:  # noqa: BLE001
        return ""


def _on_screen(x: float, y: float, which: str = "shown") -> tuple[float, float]:
    """A 0-1000 position inside a screenshot (which may be of one window) -> a 0-1000 position on the screen."""
    on_canvas = which == "shown" and RECT.get("canvas") and CANVAS.get("client")
    if on_canvas:
        DREW["n"] += 1
    rx, ry, rw, rh = _canvas_rect() if on_canvas else RECT[which]
    return rx + x / 1000 * rw, ry + y / 1000 * rh


def _capture(width: int | None = None, window: bool = False, max_pixels: int | None = None, rect: tuple | None = None) -> Path:
    """Screenshot of the main display at `screen_width` pixels across, or (window=True) of just the front window at
    that same scale. Righthand's own island is never in it (its window is excluded from capture)."""
    if _vault_page():
        raise RuntimeError(NO_VAULTS)
    SHOT_DIR.mkdir(exist_ok=True)
    raw, small = SHOT_DIR / "screen.jpg", SHOT_DIR / f"screen-{time.time_ns()}.jpg"
    for old in SHOT_DIR.glob("screen-*.jpg"):
        if time.time() - old.stat().st_mtime > 120:
            old.unlink(missing_ok=True)
    # 896 px keeps each model round short; exact positions do not depend on it (see _aim), and _ground looks at 1024
    width = max(640, min(int(width or core.config().get("screen_width") or 896), 3456))
    try:
        data, headers = _hands("/screenshot", {"width": width, "window": window, **({"max_pixels": max_pixels} if max_pixels else {}),
                                               **({"rect": [float(v) for v in rect]} if rect else {})})
        small.write_bytes(data)
        SCREEN.update(w=float(headers.get("X-Screen-Width") or 0), h=float(headers.get("X-Screen-Height") or 0))
        try:
            x, y, w, h = (float(v) for v in (headers.get("X-Rect") or "").split(","))
            RECT["last"] = (x / SCREEN["w"] * 1000, y / SCREEN["h"] * 1000, w / SCREEN["w"] * 1000, h / SCREEN["h"] * 1000)
        except (ValueError, ZeroDivisionError):
            RECT["last"] = (0.0, 0.0, 1000.0, 1000.0)
        SEEN["at"] = time.time()
        return small
    except HandsDown:
        pass  # Righthand.app is not running: Peekaboo below
    RECT["last"] = (0.0, 0.0, 1000.0, 1000.0)
    done = False
    if FAST_CAPTURE:
        _screen_size()
        p = subprocess.run(["/usr/sbin/screencapture", "-x", "-m", "-t", "jpg", str(raw)], capture_output=True, timeout=15)
        done = p.returncode == 0 and bool(SCREEN["w"])
    if not done:
        out = _peek(["see", "--no-elements", "--mode", "screen", "--screen-index", "0", "--format", "jpg", "--path", str(raw),
                     "--capture-engine", "classic"], timeout=30)  # classic: about 0.43 s, the default about 0.6 s
        try:
            (_, _), (w, h) = out["data"]["observations"][0]["coordinates"]["logical_bounds"]
            SCREEN.update(w=float(w), h=float(h))
        except (KeyError, IndexError, TypeError, ValueError):
            pass
    subprocess.run(["/usr/bin/sips", "-Z", str(width), "-s", "formatOptions", "70", str(raw), "--out", str(small)],
                   capture_output=True, timeout=20, check=True)
    SEEN["at"] = time.time()
    return small


def _after(text: str) -> str:
    """What an action returns: what was done, plus the screen as it is now."""
    time.sleep(SETTLE_S)
    now, NOW["text"] = NOW["text"], ""
    try:
        return f"{text} {now} The screen now is in the new screenshot.\n[[image:{_capture()}]]".replace("  ", " ")
    except Exception as e:  # noqa: BLE001
        return (f"error: the input was sent ({text}) but the screen cannot be seen, so nothing is confirmed: {e}. "
                "Stop here and say exactly that.")


def _point(x: float, y: float) -> tuple[int, int]:
    """0-1000 screenshot coordinates -> screen points."""
    if not SCREEN["w"]:
        _capture()
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        raise ValueError("x and y must be between 0 and 1000 (position in the screenshot)")
    return round(x / 1000 * SCREEN["w"]), round(y / 1000 * SCREEN["h"])


# ------------------------------------------------------------------------------------------------ the actions

def _elements(app: str = "") -> dict:
    data, _ = _hands("/elements", {"app": app})
    return json.loads(data)


def _elements_text(app: str = "") -> str:
    d = _elements(app)
    lines = [f"{e['role']} \"{_short(e['label'])}\"" + (f" = \"{_short(e['value'], 40)}\"" if e.get("value") else "") + f" at {e['x']},{e['y']}"
             for e in sorted(d["elements"], key=lambda e: (e["y"] // 12, e["x"]))]
    text = f"{d['app']} - window: {_short(d.get('window'), 80) or '(untitled)'}\n" + ("\n".join(lines) or "(nothing readable in this window)")
    if d.get("truncated"):
        text += "\n(list truncated)"
    SEEN["at"] = time.time()  # positions read from the app are as good as a screenshot
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n…(truncated)"


FILLER = {"the", "a", "an", "in", "of", "on", "at", "to", "and", "for", "with", "its", "this", "that", "button", "window",
          "tab", "box", "field", "icon", "menu", "item", "sidebar", "area", "link", "row", "list", "bar", "app", "first", "top"}


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9\u0600-\u06ff]+", s.lower())


def _ground(target: str) -> tuple[float, float] | None:
    """Ask the model, with nothing else in its context, where something is, on a fresh picture of the front window.
    Alone it points within a few pixels (with the assistant's instructions and tools in front it can be a row off).
    The window is drawn large (up to 1.5x a whole-screen picture's scale, at most 400k pixels) and the answer is
    two bare numbers. Only things without words come here (words are read off the screen by _ocr_find). Measured
    on ten of Finder's toolbar icons, a different picture each time so nothing is cached: 9 of 10 right at 400k
    pixels, 8 of 10 at 280k, both in about 0.55-0.6 s. Any picture costs this model about 0.4 s before a token.
    Models trained for pointing did worse here: ShowUI-2B 3 of 10 (0.23-0.42 s), Holo2-4B garbled answers
    (0.45 s), Qwen3.5-2B 5 of 12."""
    import base64
    shot = base64.b64encode(_capture(1536, window=True, max_pixels=400_000).read_bytes()).decode()
    body = {"model": "local", "max_tokens": 16, "temperature": 0, "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{shot}"}},
                {"type": "text", "text": f"Where is the centre of {target}? Answer with exactly two integers from 0 to 1000 "
                                         "separated by a comma: x,y"}]}]}
    req = urllib.request.Request(core.LLM_URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            out = json.load(r)["choices"][0]["message"].get("content") or ""
        nums = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", out)]
        if len(nums) != 2 or not all(0 <= v <= 1000 for v in nums):
            raise ValueError(f"unexpected answer {out[:60]!r}")
        return _on_screen(nums[0], nums[1], "last")
    except Exception as e:  # noqa: BLE001
        core.log(f"gui: could not locate {target!r}: {e}")
        return None


def _aim(x: float, y: float, target: str) -> tuple[float, float, str]:
    """Turn the model's rough position into an exact one. First choice: a control on screen whose label is named in
    the target (its real position, from the system). Otherwise a clean second look by the model. Last: as given."""
    words = set(_words(target))
    if not words:
        return x, y, ""
    try:  # only controls whose label is made of the target's words; at most 0.35 s (Electron trees are huge)
        els = json.loads(_hands("/elements", {"app": "", "budget": 0.35, "words": sorted(words)})[0])["elements"]
    except (HandsDown, RuntimeError):
        els = []
    best, score = None, (0, 0.0)
    for e in els:
        lw = _words(e["label"])
        if not lw or not set(lw) <= words or not any(len(w) >= 3 and w not in FILLER for w in lw):
            continue
        s = (len(lw), -((e["x"] - x) ** 2 + (e["y"] - y) ** 2))  # most of the label's words, then nearest to the guess
        if best is None or s > score:
            best, score = e, s
    if best:
        return float(best["x"]), float(best["y"]), f" (the control labelled \"{best['label']}\")"
    g = _ground(target)
    if g:
        return g[0], g[1], " (located on a fresh screenshot)"
    return x, y, ""


def _find(label: str, app: str = "") -> tuple[int, int, str]:
    """The on-screen position of the control with this label."""
    els = _elements(app)["elements"]
    want = label.lower().strip()
    clickable = [e for e in els if e["role"] not in ("statictext", "image")] + els
    for match in (lambda e: e["label"].lower() == want, lambda e: e["label"].lower().startswith(want), lambda e: want in e["label"].lower()):
        hit = next((e for e in clickable if match(e)), None)
        if hit:
            return hit["x"], hit["y"], hit["label"]
    raise RuntimeError(f"nothing labelled '{label}' in the window. Look at the screenshot and click by x,y instead")

def _click(element: str = "", x: float | None = None, y: float | None = None, target: str = "",
           double: bool = False, right: bool = False, app: str = "") -> str:
    element = (element or "").strip()
    how = (["--double"] if double else []) + (["--right"] if right else [])
    is_id = bool(re.fullmatch(r"elem_\d+", element))
    if x is not None and y is not None and not is_id:  # a position beats a label: it is what the model saw
        _must_have_seen()
        x, y, how_found = _aim(float(x), float(y), target)
        if not _act([{"do": "click", "x": float(x), "y": float(y), "double": double, "right": right}]):
            px, py = _point(float(x), float(y))
            _peek(["click", "--at", f"{px},{py}", "--global", "--foreground", *how])
        return f"Clicked {target or 'there'} at {x:g},{y:g}{how_found}."
    if not element:
        raise ValueError("pass element, or both x and y")
    if not is_id:
        try:
            ex, ey, label = _find(element, app)
            if _act([{"do": "click", "x": ex, "y": ey, "double": double, "right": right}]):
                return f"Clicked \"{label}\"."
        except HandsDown:
            pass
    args = ["click", *(["--on", element] if is_id else [element, "--foreground"]), *_app(app), *how]
    try:
        _peek(args)
    except RuntimeError as e:
        if "stale" not in str(e).lower():
            raise
        _peek(["see", *_app(app), "--no-screenshot", "--tree", "--max-elements", "400"], timeout=30)  # refresh ids, retry once
        _peek(args)
    return f"Clicked {element}."


def _type(text: str, app: str = "") -> str:
    if app or not _act([{"do": "type", "text": text}]):
        _peek(["type", text, *(_app(app) or ["--foreground"]), "--accept-dispatched"], timeout=60)
    return f"Typed {len(text)} characters."


def _keys(keys: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9+_\- \[\];',./\\=`]{1,60}", keys or ""):  # also the keys cmd+[ and cmd+] go back and forward with
        raise ValueError("keys must look like cmd+shift+t")
    if not _act([{"do": "key", "keys": keys}]):
        _peek(["press", *keys.split(), "--foreground"])
    return f"Pressed {keys}."


def _scroll(direction: str, amount: int = 5, x: float | None = None, y: float | None = None) -> str:
    if direction not in ("up", "down", "left", "right"):
        raise ValueError("direction must be up, down, left or right")
    at = {"x": float(x), "y": float(y)} if x is not None and y is not None else {}
    if _act([{"do": "scroll", "direction": direction, "amount": int(amount or 5), **at}]):
        return f"Scrolled {direction}."
    if x is not None and y is not None:
        px, py = _point(float(x), float(y))
        _peek(["move", "--at", f"{px},{py}", "--global", "--foreground"])
    _peek(["scroll", "--direction", direction, "--amount", str(max(1, min(int(amount or 5), 40)))])
    return f"Scrolled {direction}."



# ------------------------------------------------------------------------------------------------- web pages
# Chromium browsers run JavaScript sent by Apple Events (View > Developer > Allow JavaScript from Apple Events),
# so a page's links, buttons and fields can be read and clicked by name: no screenshot, no guessing positions.

JS_BROWSERS = {"com.brave.Browser": "Brave Browser", "com.google.Chrome": "Google Chrome", "com.microsoft.edgemac": "Microsoft Edge"}
JXA_RUN = ("function run(argv) { const tab = Application(argv[0]).windows[0].activeTab();"
           " const r = tab.execute({javascript: argv[1]}); return r === null || r === undefined ? '' : String(r); }")
JS_LIB = r"""
const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  return r.width > 3 && r.height > 3 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth
    && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
const isField = e => (e.tagName === 'INPUT' && !/^(button|submit|checkbox|radio|hidden|image|file|reset)$/i.test(e.type))
  || e.tagName === 'TEXTAREA' || e.isContentEditable || /^(textbox|searchbox|combobox)$/.test(e.getAttribute('role') || '');
const label = e => ((isField(e) ? (e.getAttribute('aria-label') || e.placeholder || e.name || e.id || e.title)
  : (e.getAttribute('aria-label') || e.innerText || e.value || e.title || (e.querySelector('img[alt]') || {}).alt)) || '')
  .replace(/\s+/g, ' ').trim().slice(0, 70);
const SEL = 'a[href],button,input,textarea,select,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[role=textbox],[role=searchbox],[role=combobox],[role=checkbox],[contenteditable=true]';
const items = () => [...document.querySelectorAll(SEL)].filter(vis);
// the screen shows dots there, or he would not read it out: passwords, one-time codes, cards
const secret = e => e.type === 'password' || /password|one-time-code|cc-/i.test(e.autocomplete || '')
  || /passw|passcode|\bpin\b|\botp\b|cvv|cvc|card.?n(o|um)|iban|\bssn\b|كلمة (ال)?(سر|مرور)/i.test([e.name, e.id, e.placeholder, e.getAttribute('aria-label')].join(' '));
// what the page says: its real paragraphs first (menus and link lists are not what he means by "the page")
const pageText = (main, n) => { if (!main) return '';
  const ps = [...main.querySelectorAll('p, h1, h2, li')].map(p => p.innerText.replace(/\s+/g, ' ').trim())
    .filter((t, i, a) => t.length > 60 || /^H/.test(main.querySelectorAll('p, h1, h2, li')[i].tagName));
  const body = ps.filter(t => t.length > 60).join('\n');
  return (body.length > 200 ? body : main.innerText.replace(/[ \t]+/g, ' ').replace(/\n\s*\n+/g, '\n').trim()).slice(0, n); };
"""
JS_OBSERVE = "(() => {" + JS_LIB + r"""
  const out = [], seen = new Set();
  for (const e of items()) { const n = label(e), f = isField(e); if (!n && !f) continue;
    const k = (f ? 'f:' : 'c:') + n.toLowerCase(); if (seen.has(k)) continue; seen.add(k);
    out.push(f ? ['field', n, secret(e) ? ((e.value || '') && '(hidden)') : String(e.value || e.innerText || '').slice(0, 40)] : ['c', n]); if (out.length >= 110) break; }
  const main = document.querySelector('main, article, [role=main]') || document.body;
  let cv = null, big = 0;   // a drawing area: the largest canvas, if it takes up a good part of the page
  for (const c of document.querySelectorAll('canvas')) { const r = c.getBoundingClientRect();
    const l = Math.max(r.left, 0), t = Math.max(r.top, 0), rr = Math.min(r.right, innerWidth), b = Math.min(r.bottom, innerHeight);
    const a = Math.max(0, rr - l) * Math.max(0, b - t); if (a > big) { big = a; cv = [l, t, rr, b]; } }
  if (big < innerWidth * innerHeight * 0.3) cv = null;
  return JSON.stringify({title: document.title, url: location.href, ready: document.readyState, items: out,
    text: pageText(main, 600), canvas: cv, view: [innerWidth, innerHeight],
    win: [screenX, screenY, outerWidth, outerHeight], screen: [screen.width, screen.height]}); })()
"""
JS_CLICK = "(() => {" + JS_LIB + r"""
  const want = __WORDS__, filler = __FILLER__;
  const gt = (a, b) => { for (let i = 0; i < a.length; i++) { if (a[i] !== b[i]) return a[i] > b[i]; } return false; };
  const words = s => (s.toLowerCase().match(/[a-z0-9؀-ۿ]+/g) || []);
  let best = null, bs = null;
  for (const e of items()) { const lw = words(label(e)); if (!lw.length || lw.length > 12) continue;
    const hit = lw.filter(w => want.includes(w)).length;
    if (hit === 0 || !lw.some(w => w.length >= 2 && !filler.includes(w) && want.includes(w))) continue;
    // every word of a short label named, or most words of the target found in a longer one (a video title, a headline)
    const all = hit === lw.length, cover = want.filter(w => !filler.includes(w) && lw.includes(w)).length;
    const need = want.filter(w => !filler.includes(w)).length;
    if (!all && cover < Math.max(1, Math.ceil(need * 0.6))) continue;
    const s = [all ? 1 : 0, cover, -want.indexOf(lw.find(w => want.includes(w))), -lw.length];
    if (!bs || gt(s, bs)) { best = e; bs = s; } }
  if (!best) return '';
  const name = label(best);
  if (!isField(best) && !__LOCATE__ && new RegExp(__RISKY__, 'iu').test(name) && !__NAMED__) return 'risky:' + name;
  if (__LOCATE__) { best.scrollIntoView({block: 'nearest'}); const r = best.getBoundingClientRect();
    return JSON.stringify({name, rect: [r.left, r.top, r.right, r.bottom], view: [innerWidth, innerHeight],
      win: [screenX, screenY, outerWidth, outerHeight], screen: [screen.width, screen.height]}); }
  if (isField(best)) { best.focus(); if (best.select) best.select(); return 'field:' + name; }
  best.scrollIntoView({block: 'nearest'}); best.click(); return 'clicked:' + name; })()
"""


# Several browsers of one name may be running: an agent's test browser is a Brave too. By name macOS picks one of them, and not always
# his (found 2026-12-26, with four others open for two days). So the page scripts go to the process in front, by its number.
JXA_SERVER = r"""
ObjC.import('Foundation');
const D = $.NSAppleEventDescriptor, code = s => [...s].reduce((n, c) => n * 256 + c.charCodeAt(0), 0);
const object = (want, from, form, which) => { const r = D.recordDescriptor;
  for (const [k, v] of [['want', D.descriptorWithTypeCode(code(want))], ['from', from], ['form', D.descriptorWithEnumCode(code(form))], ['seld', which]]) r.setDescriptorForKeyword(v, code(k));
  return r.coerceToDescriptorType(code('obj ')); };
const property = (of, name) => object('prop', of, 'prop', D.descriptorWithTypeCode(code(name)));
const TAB = property(object('cwin', D.nullDescriptor, 'indx', D.descriptorWithInt32(1)), 'acTa');
const tell = (pid, suite, id, params) => {
  const e = D.appleEventWithEventClassEventIDTargetDescriptorReturnIDTransactionID(code(suite), code(id), D.descriptorWithProcessIdentifier(pid), -1, 0);
  for (const [k, v] of params) e.setParamDescriptorForKeyword(v, code(k));
  const err = $(), r = e.sendEventWithOptionsTimeoutError(3, 10, err);
  if (r.isNil()) throw new Error('the browser did not answer: ' + ObjC.unwrap(err.localizedDescription));
  const no = r.paramDescriptorForKeyword(code('errn')), why = r.paramDescriptorForKeyword(code('errs'));
  if (!no.isNil() && no.int32Value) throw new Error(why.isNil() ? 'the browser has no page open (' + no.int32Value + ')' : ObjC.unwrap(why.stringValue));
  const out = r.paramDescriptorForKeyword(code('----')); return out.isNil() ? '' : ObjC.unwrap(out.stringValue) || ''; };
const stdin = $.NSFileHandle.fileHandleWithStandardInput, stdout = $.NSFileHandle.fileHandleWithStandardOutput;
const send = o => stdout.writeData($(JSON.stringify(o) + "\n").dataUsingEncoding($.NSUTF8StringEncoding));
let buf = '';
while (true) {
  const data = stdin.availableData;
  if (Number(data.length) === 0) break;  // the service has ended. (Here length is a string: "0" === 0 is false, and it went on for ever)
  buf += $.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding).js;
  let i;
  while ((i = buf.indexOf("\n")) >= 0) {
    const line = buf.slice(0, i); buf = buf.slice(i + 1);
    if (!line.trim()) continue;
    try { const req = JSON.parse(line);
      const of = {loading: 'ldng', url: 'URL '}[req.op];
      if (req.pid) { send({ok: true, r: of ? tell(req.pid, 'core', 'getd', [['----', property(TAB, of)]])
        : req.op === 'goto' ? tell(req.pid, 'core', 'setd', [['----', property(TAB, 'URL ')], ['data', D.descriptorWithString(req.js)]])
        : tell(req.pid, 'CrSu', 'ExJa', [['----', TAB], ['JvSc', D.descriptorWithString(req.js)]])}); continue; }
      const tab = Application(req.app).windows[0].activeTab();
      if (of) { send({ok: true, r: String(req.op === 'url' ? tab.url() : tab.loading())}); continue; }
      if (req.op === 'goto') { tab.url = req.js; send({ok: true, r: ''}); continue; }
      const r = tab.execute({javascript: req.js}); send({ok: true, r: r === null || r === undefined ? '' : String(r)}); }
    catch (e) { send({ok: false, e: String(e.message || e)}); }
  }
}
"""
JXA_PROC: dict = {"p": None}
JXA_LOCK = __import__("threading").Lock()


JS_OFF: dict[str, float] = {}  # browser -> when it last said that page scripts are switched off
JS_OFF_HELP = ("{app} has 'Allow JavaScript from Apple Events' switched off, so Righthand reads its pages from pictures: "
               "slower, and it misses things. To turn it on: in {app}'s menu bar, View > Developer > Allow JavaScript "
               "from Apple Events (in Safari: Settings > Developer).")


def _scripts_ok(bundle: str) -> bool:
    """False for a while after the browser has said page scripts are switched off: asking again on every step
    only costs time (seen on a second Mac: the same refusal 70 times in 15 minutes)."""
    return time.time() - JS_OFF.get(bundle, 0) > 600


def _page_loaded(bundle: str, limit: float = 4.0) -> None:
    """Wait until the browser's front tab has finished loading before it is looked at. Without this the look came
    a few tenths of a second after a click or "go" and the model was shown a blank or half-built page."""
    if bundle not in JS_BROWSERS or "Safari" in JS_BROWSERS[bundle]:
        return
    t = time.time()
    time.sleep(0.12)  # a click takes a moment to start a page load
    while time.time() - t < limit:
        try:
            if _web_js(bundle, "", op="loading", timeout=3) != "true":
                break
        except Exception:  # noqa: BLE001  the browser would not say: do not hold things up
            return
        time.sleep(0.1)
    if time.time() - t > 0.6:
        core.log(f"waited {round((time.time() - t) * 1000)} ms for the page to load")


PIDS: dict = {}  # the process of a browser that was last in front


def _browser_pid(bundle: str) -> int:
    d = _front()
    if d.get("bundle") == bundle and d.get("pid"):
        PIDS[bundle] = int(d["pid"])
    return PIDS.get(bundle, 0)  # 0: a Righthand.app of before 2026-12-26 does not say; then it goes by name


def _web_js(bundle: str, js: str, timeout: int = 12, op: str = "") -> str:
    """Run JavaScript in the browser's active tab. A helper process is kept running, because starting osascript
    costs about 0.12 s each time; if it cannot be used the script is run the slow way."""
    import select
    pid = _browser_pid(bundle)
    with JXA_LOCK:
        try:
            p = JXA_PROC["p"]
            if p is None or p.poll() is not None:
                p = JXA_PROC["p"] = subprocess.Popen(["/usr/bin/osascript", "-l", "JavaScript", "-e", JXA_SERVER],
                                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            p.stdin.write((json.dumps({"app": JS_BROWSERS[bundle], "pid": pid, "js": js, "op": op}) + "\n").encode())
            p.stdin.flush()
            if not select.select([p.stdout], [], [], timeout)[0]:
                raise TimeoutError("the page did not answer")
            out = json.loads(p.stdout.readline() or b"{}")
            if out.get("ok"):
                return str(out.get("r", "")).strip()
            err = str(out.get("e") or "page script failed")[:200]
            if "turned off" in err or "JavaScript through AppleScript" in err or "Allow JavaScript" in err:
                if _scripts_ok(bundle):  # say it once, on the island, with what to click
                    core.notice(JS_OFF_HELP.format(app=JS_BROWSERS[bundle]))
                JS_OFF[bundle] = time.time()
            raise RuntimeError(err)
        except (OSError, ValueError, TimeoutError):
            if JXA_PROC["p"] is not None:
                JXA_PROC["p"].kill()
                JXA_PROC["p"] = None
    if op or pid:  # by its name it might be another browser that answers
        raise RuntimeError("the browser did not answer")
    p = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", JXA_RUN, JS_BROWSERS[bundle], js],
                       capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or "page script failed").strip()[:200])
    return p.stdout.strip()


# A vault opened in a browser is one too (Context.swift, Vaults). Not covered: the small window of a password extension.
VAULT_SITES = re.compile(r"^https?://(?:(?:vault|app)\.bitwarden\.(?:com|eu)|(?:[\w-]+\.)?1password\.(?:com|eu|ca)|passwords\.google\.com|(?:[\w-]+\.)?lastpass\.com|"
                         r"app\.dashlane\.com|pass\.proton\.me|keepersecurity\.(?:com|eu)|app\.nordpass\.com)(?:[/:?#]|$)", re.I)


NO_VAULTS = "A password vault is open in the browser. Righthand does not read or photograph it."


def _vault_page() -> bool:
    """For browsers whose pages are read by script. (For the others, and for its own reading, the app looks: Vaults, Context.swift.)"""
    bundle = _front().get("bundle", "")
    if bundle not in JS_BROWSERS or not _scripts_ok(bundle):
        return False
    try:
        return bool(VAULT_SITES.match(_web_js(bundle, "location.href", timeout=2)))
    except Exception:  # noqa: BLE001  no page there
        return False


def _web_observe(bundle: str, now: str, picture: bool = False) -> str:
    d: dict = {}
    deadline = time.time() + 3  # a page that is still loading gets up to 3 s
    while True:
        d = json.loads(_web_js(bundle, JS_OBSERVE) or "{}")
        # usable as soon as it has content to read and act on; images and the like may still be arriving
        if (d.get("ready") in ("interactive", "complete") and d.get("items") and (d.get("text") or d.get("canvas"))) or time.time() > deadline:
            break
        time.sleep(0.06)
    if VAULT_SITES.match(str(d.get("url") or "")):
        return f"In front: {JS_BROWSERS[bundle]}, with a password vault open. Righthand does not read or photograph it."
    controls = [i[1] for i in d.get("items", []) if i[0] == "c"]
    fields = [f'{i[1] or "field"}="{i[2]}"' for i in d.get("items", []) if i[0] == "field"]
    SEEN["at"] = time.time()
    text = f'In front: {JS_BROWSERS[bundle]}, page "{_short(d.get("title"), 70)}" ({_short(d.get("url"), 110)}).'
    if fields:
        text += "\nFields: " + ", ".join(fields[:10])
    text += "\nLinks and buttons: " + (", ".join(_short(c, 34) for c in controls[:45]) or "none")
    if len(controls) > 45:
        text += f" (+{len(controls) - 45} more)"
    if d.get("text"):
        text += "\nThe page starts: " + _short(d["text"], 330)
    RECT["canvas"] = bool(d.get("canvas"))
    if d.get("canvas"):
        d["win"] = _on_display(d["win"])
        same = CANVAS.get("client") == d["canvas"] and CANVAS.get("win") == d["win"] and CANVAS.get("view") == d["view"]
        if not same:
            CANVAS.clear()
            CANVAS.update(client=d["canvas"], view=d["view"], win=d["win"], screen=d["screen"], bundle=bundle)
        w, h = d["canvas"][2] - d["canvas"][0], d["canvas"][3] - d["canvas"][1]
        text += (f"\nThis page is a drawing area (a canvas, {round(w)} by {round(h)} points; nothing on it has a name). " + how_to_draw(w, h) + _drawn_already(bundle))
        mapped = PAGE_MAP.get((bundle, tuple(d["view"]), tuple(d["win"])))
        if picture and mapped:  # where the page sits is known from before: show what is on the canvas now
            try:
                SCREEN_PT.update(w=float(d["screen"][0]), h=float(d["screen"][1]))
                CANVAS.pop("rect", None)
                shot = _capture(rect=_canvas_rect(), max_pixels=420_000)
                text += f" What is on it now is in the screenshot (same @x,y positions): no need to look again.\n[[image:{shot}]]"
            except Exception as e:  # noqa: BLE001
                core.log(f"gui: no picture of the canvas ({e})")
        else:
            text += " To see what is already drawn on it, call gui_look first."
    return text


# One line per finished shape. (Until 2026-12-26 each stroke was a line of its own, after another that chose the tool, and a
# box in perspective took 16 of them. The model worked such a drawing out in full before it wrote the first line: 53 s
# in which nothing was to be seen.)
HOW_TO_DRAW = """Positions on it are @x,y, with @0,0 its top-left corner and @1000,1000 its bottom-right. Toolbars cover its edges: stay between 150 and 850. Draw with one line per shape; its tool and colours are chosen for you:
> draw rectangle @200,300 @450,500        (two opposite corners; the same for ellipse and diamond)
> draw line #2f9e44 #b2f2bb @500,300 @600,250 @700,300 @600,350 @500,300        (straight from each position to the next, as many as you like; ending where it began closes it, and a closed shape can be filled)
> draw curve @200,200 @260,150 @330,190        (the same, but smooth: hills, clouds, limbs)
> draw arrow @450,400 @600,400
> draw rectangle @200,600 @350,700: Sign up        (words inside a shape; words alone: draw text @300,560: Title)
For anything isometric or in 3D give three numbers, @x,y,z, and Righthand works out the slant: x runs 0-100 to the lower right, y 0-100 to the lower left, z is the height above the ground. (The ground's back corner @0,0,0 lies at __BACK__, @100,0,0 at __RIGHT__, @100,100,0 at __FRONT__, @0,100,0 at __LEFT__.) All shapes take them, and there are two more:
> draw block #1e1e1e #ffec99 @20,10,0 @45,30,18        (a box between two opposite corners, its three visible sides drawn: ground, walls, stands, trunks)
> draw circle #2f9e44 #b2f2bb @60,20,14 6        (a round thing of that radius about that place: a treetop, a head, a ball)
A roof or a wall is a closed line: draw line #e03131 #ffc9c9 @45,10,18 @45,30,18 @32,30,28 @32,10,28 @45,10,18. What has a larger x or y stands further to the front, so it comes later.
A first colour is the line's, a second one fills it; without them it is black and see-through. Lines: #1e1e1e #e03131 #2f9e44 #1971c2 #f08c00. Fills: #ffc9c9 #b2f2bb #a5d8ff #ffec99 (there is no white: leave that unfilled). What is filled hides what was drawn before it, so go from the back to the front, and keep what you add later clear of what it would wrongly cover.
He is watching the canvas. A small drawing or an addition (up to ten shapes) you write in one go, straight away and by eye, ending with one short line for him. Anything larger in stages: reply with only the first five or six shapes, the largest and furthest back, without working out the rest. You are asked for the next five or six while these are being drawn, and so on until all he asked for is there; then you are shown the canvas.
To take something away: 'click @x,y' on its outline, or 'click Selection' and 'drag' a box around it, then 'key delete'. Everything: 'key cmd+a', 'key delete'. When most of it has to change, clearing it and drawing anew is quicker than mending. Never type unless a text box is open: letters are the app's shortcut keys."""

# what he may call it -> the tool's name in the drawing app, and in Excalidraw's own page, where names depend on the language
SHAPES = {"line": ("Line", "line"), "polyline": ("Line", "line"), "polygon": ("Line", "line"), "curve": ("Line", "line"), "rectangle": ("Rectangle", "rectangle"),
          "rect": ("Rectangle", "rectangle"), "square": ("Rectangle", "rectangle"), "box": ("Rectangle", "rectangle"), "ellipse": ("Ellipse", "ellipse"),
          "circle": ("Ellipse", "ellipse"), "block": ("Line", "line"), "oval": ("Ellipse", "ellipse"), "diamond": ("Diamond", "diamond"), "arrow": ("Arrow", "arrow"),
          "freehand": ("Draw", "freedraw"), "pen": ("Draw", "freedraw"), "text": ("Text", "text")}
PLACE = r"@\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?){1,2}"
DRAW = re.compile(rf"^({'|'.join(SHAPES)})\b\s*((?:(?:#[0-9a-f]{{6}}|transparent)\s+)*)((?:(?:to\s+)?{PLACE}\s*)+)(\d+(?:\.\d+)?\s*)?(?::\s*(.*))?$", re.I | re.S)


def _isometric(x: float, y: float, z: float, w: float, h: float) -> tuple[float, float]:
    """A place in a scene (0-100 to the lower right, 0-100 to the lower left, height) -> @x,y on a drawing area of that size."""
    half = min(0.35 * w, 0.6 * h)  # the ground is a diamond twice as wide as it is high, with its front corner near the bottom
    down = 0.86 * h - half + (x + y) / 200 * half - z / 100 * half * 1.118
    return (0.5 * w + (x - y) / 100 * half) / w * 1000, max(down, 72) / h * 1000  # a peak at the back would reach into the toolbar: it is lowered


def how_to_draw(w: float, h: float) -> str:
    out = HOW_TO_DRAW
    for mark, place in (("__BACK__", (0, 0)), ("__RIGHT__", (100, 0)), ("__FRONT__", (100, 100)), ("__LEFT__", (0, 100))):
        out = out.replace(mark, "@{:.0f},{:.0f}".format(*_isometric(*place, 0, w, h)))
    return out


# Excalidraw keeps one drawing for the whole browser. "On a new tab" it once opened one, was shown his last drawing there and drew
# over it, twice; and to take that back it pressed Undo 88 times, as each change of colour is a step of its own (2026-12-26).
# This is told only where it is wanted: when the request has itself opened the page, or by what he says (gui_hint). With these two
# lines among the others it thought for 7 s instead of 1.4 before "make this whole thing isometric", in half of the tries.
THERE_ALREADY = """
What is on it now is his earlier drawing: Excalidraw shows the same one in every tab and window. So your next line is '> draw blank' (moves to an empty part of the canvas), and your closing line says that the earlier one is to the left."""
A_NEW_ONE = ("(This is a new drawing: begin with '> draw blank', which moves to an empty part of the canvas. What is there stays as it is, to the left, and your closing line says so. "
             "Another tab or window would only show the same drawing again.)")
PERHAPS_NEW = "(Only if this is a drawing of its own, and not something in or beside the one that is there: begin with '> draw blank', which moves to an empty part of the canvas.)"
TAKE_BACK = "('> draw undo' takes away exactly what you drew last, in one go: never cmd+z.)"
IN_THE_WAY = ("(What you drew last lies on his own drawing. Begin with '> draw undo', which takes away exactly yours, in one go. Then '> draw blank' moves to an empty part of the canvas: "
              "draw it there. Another tab or window would only show the same drawing again.)")
_NEW = re.compile(r"\b(?:new|fresh|blank|empty|clean|another|separate)\s+(?:[\w-]+\s+){0,3}?(?:tab|canvas|page|drawing|window|sheet|one|file)\b|(?:رسمة|صفحة|لوحة|نافذة)\s+(?:جديدة|فارغة|فاضية|ثانية|أخرى)", re.I)
_DRAWS = re.compile(r"\b(?:draw|sketch|doodle)\b|(?:^|\s)[إا]رسم", re.I)
_FOR_HIM = re.compile(r"\b(?:draw|sketch|doodle)\s+me\s+(?:an?|some|another)\b|\b(?:open|go to|start)\b[^.?!]*\b(?:and|then)\s+(?:draw|sketch)\b", re.I)
# It is about something that is there: a part of it, or a place in it
_OF_THIS = re.compile(r"\b(?:add|put|change|move|this|these|that|it|next to|beside|inside|around|here|existing|current|between|underneath|in the (?:picture|drawing|middle|background))\b|"
                      r"أضف|اضف|ضيف|غي[ّ]?ر|هذا|هذه|بجانب|جنب", re.I)
_A_PLACE = re.compile(r"\b(?:from|above|below|under|behind|over|onto|on|near|left|right|top|bottom|to) (?:of )?(?:the|my|his|her|its)\b|(?:فوق|تحت|خلف|بين|على|من) ال", re.I)
_UNHAPPY = re.compile(r"\b(?:undo|wrong|not what|take (?:it|that|this) (?:away|back|off)|remove (?:it|that|what)|get rid|mess(?:ed)?|fuck\w*|wtf|what the|why (?:did|are|is|would) (?:you|it))\b", re.I)
_ONCE_MORE = re.compile(r"\b(?:do|draw|put|make|move|try|start) (?:it|this|that|all of it|over)\b|\b(?:again|instead|redo|redraw)\b|مرة (?:ثانية|أخرى)|من جديد", re.I)
_ON_TOP = re.compile(r"\b(?:on top of|over (?:my|the|something|it|another)|cover(?:s|ed|ing)?|overlap\w*)\b", re.I)
JS_THERE = r"""(() => { const kept = localStorage.getItem('excalidraw'), st = JSON.parse(localStorage.getItem('excalidraw-state') || '{}');
  if (!document.querySelector('.excalidraw') || /room=|json=/.test(location.hash)) return '';
  if (!kept) return JSON.stringify({n: 0, seen: 0});
  const all = JSON.parse(kept).filter(e => !e.isDeleted && !e.containerId), zoom = (st.zoom || {}).value || 1, x = st.scrollX || 0, y = st.scrollY || 0;
  if (!all.length) return JSON.stringify({n: 0, seen: 0});
  const box = all.map(e => { const px = (e.points || []).map(p => p[0]), py = (e.points || []).map(p => p[1]);
    return px.length ? [e.x + Math.min(...px), e.y + Math.min(...py), e.x + Math.max(...px), e.y + Math.max(...py)] : [e.x, e.y, e.x + e.width, e.y + e.height]; });
  const seen = box.filter(b => b[2] > -x && b[0] < -x + innerWidth / zoom && b[3] > -y && b[1] < -y + innerHeight / zoom).length;
  return JSON.stringify({n: all.length, seen, right: Math.max(...box.map(b => b[2])), top: Math.min(...box.map(b => b[1])), bottom: Math.max(...box.map(b => b[3])), x, y, zoom, w: innerWidth, h: innerHeight}); })()"""
JS_WHEEL = """(() => { const c = [...document.querySelectorAll('canvas')].pop(); c.dispatchEvent(new WheelEvent('wheel', {deltaX: %f, deltaY: %f, bubbles: true, cancelable: true,
  clientX: innerWidth / 2, clientY: innerHeight / 2})); return 'ok'; })()"""
# The scripts run walled off from the page's own objects. What only those know is asked by a script put into the page.
JS_INSIDE = """(() => { const s = document.createElement('script'), h = document.documentElement; s.textContent = %s; h.appendChild(s); s.remove();
  const r = h.getAttribute('data-righthand'); h.removeAttribute('data-righthand'); return r || ''; })()"""
JS_CANVAS = r"""(() => { let out = null; try { let app = null;
  for (const r of document.querySelectorAll('.excalidraw, .excalidraw *')) { const k = Object.keys(r).find(k => k.startsWith('__reactFiber')); if (!k) continue;
    for (let f = r[k]; f; f = f.return) { const n = f.stateNode; if (n && n.scene && n.updateScene && n.scene.getNonDeletedElements) { app = n; break; } } break; }
  if (app && !/room=/.test(location.hash)) out = (__DO__)(app); } catch (e) { }   // (in a shared drawing others draw too)
  document.documentElement.setAttribute('data-righthand', JSON.stringify(out)); })()"""
JS_IDS = "app => app.scene.getNonDeletedElements().map(e => e.id)"
JS_VIEW = "app => [app.state.scrollX, app.state.scrollY]"
JS_AWAY = r"""app => { const go = new Set(__IDS__), mine = e => !e.isDeleted && (go.has(e.id) || go.has(e.containerId)), all = app.scene.getElementsIncludingDeleted();
  const k = all.filter(e => mine(e) && !e.containerId).length;
  app.updateScene({elements: all.map(e => mine(e) ? {...e, isDeleted: true, version: e.version + 1, versionNonce: Math.floor(Math.random() * 2 ** 31), updated: Date.now()} : e),
    appState: {selectedElementIds: {}, selectedGroupIds: {}}, captureUpdate: 'IMMEDIATELY'}); return k; }"""
MINE: dict = {"run": None, "before": None, "ids": [], "at": 0.0}  # what was on the canvas before this request, and the shapes it has added


def _inside(bundle: str, do: str) -> object:
    """What one of these scripts gives back, or None. It is the page that answers: whoever uses it checks what it is."""
    try:
        return json.loads(_web_js(bundle, JS_INSIDE % json.dumps(JS_CANVAS.replace("__DO__", do))) or "null")
    except Exception:  # noqa: BLE001  another drawing app, or a page that lets no script in
        return None


def _on_canvas(bundle: str) -> list[str] | None:
    """The ids of all shapes on the canvas."""
    ids = _inside(bundle, JS_IDS)
    return [i for i in ids if isinstance(i, str) and len(i) < 60] if isinstance(ids, list) else None


def _note_drawn() -> None:
    """Which shapes this request has added: those "draw undo" takes away. Shapes he draws himself later are his."""
    if MINE["before"] is not None and MINE["run"] == getattr(core._run_state, "began", 0):
        now = _on_canvas(CANVAS.get("bundle", ""))
        if now is not None:
            MINE.update(ids=[i for i in now if i not in MINE["before"]], at=time.time())


def _there(bundle: str) -> dict:
    try:
        return json.loads(_web_js(bundle, JS_THERE, timeout=2) or "{}")
    except Exception:  # noqa: BLE001
        return {}


def _drawn_already(bundle: str) -> str:
    if OPENED["at"] <= getattr(core._run_state, "began", 0) or not _there(bundle).get("seen"):
        return ""
    OPENED["at"] = 0.0  # said once
    return THERE_ALREADY


def _blank() -> str:
    """An empty part of the canvas, to the right of all there is."""
    bundle = _front().get("bundle", "")
    if not (RECT.get("canvas") and bundle == CANVAS.get("bundle")):
        raise RuntimeError("there is no drawing area in front. Open one first, and wait until you are shown it")
    at = _there(bundle)
    if not at:
        raise RuntimeError("this page does not say what is drawn where (a shared drawing, or another app), so an empty place was not looked for. Look (gui_look), and scroll to one")
    if not at["seen"]:
        return "It is empty here."
    _web_js(bundle, JS_WHEEL % ((at["x"] + at["right"]) * at["zoom"],  # until the last of it is just past the left edge
                                ((at["top"] + at["bottom"]) / 2 + at["y"]) * at["zoom"] - at["h"] / 2))
    view = _inside(bundle, JS_VIEW)
    if isinstance(view, list) and view and type(view[0]) in (int, float):
        moved = abs(view[0] + at["right"]) < 5
    else:  # what it keeps follows a moment later
        time.sleep(0.5)
        moved = _there(bundle).get("seen") == 0
    if not moved:
        raise RuntimeError("the canvas did not move, so this place is not empty. Look (gui_look), and scroll to an empty one")
    return "This part of the canvas is empty. What was drawn before is to the left."


def _take_back() -> str:
    bundle = _front().get("bundle", "")
    gone = _inside(bundle, JS_AWAY.replace("__IDS__", json.dumps(MINE["ids"]))) if MINE["ids"] and bundle in JS_BROWSERS else 0
    if type(gone) is not int or gone < 1:
        raise RuntimeError("nothing was taken away: none of the shapes you drew last is on this page")
    MINE.update(ids=[], run=None)
    return f"Took away the {gone} shapes drawn last. Nothing else was touched."


@tool(group="internal", description="What the model should know for this request about the drawing in front, or nothing.", params={"prompt": {"type": "string"}})
def gui_hint(prompt: str) -> str:
    bundle = _front().get("bundle", "")
    if not (RECT.get("canvas") and CANVAS.get("client") and bundle == CANVAS.get("bundle")):
        return ""
    if MINE["ids"] and time.time() - MINE["at"] < FRESH_S:
        way = _ON_TOP.search(prompt) or (_NEW.search(prompt) and (_UNHAPPY.search(prompt) or _ONCE_MORE.search(prompt)))
        if way or _UNHAPPY.search(prompt):
            UNDOS["unhappy"] = time.time()
            return IN_THE_WAY if way else TAKE_BACK
    about = _OF_THIS.search(prompt) or _A_PLACE.search(prompt)
    sure = _NEW.search(prompt) or (_FOR_HIM.search(prompt) and not about)
    if not (sure or (_DRAWS.search(prompt) and not _OF_THIS.search(prompt))) or not _there(bundle).get("seen"):
        return ""
    return A_NEW_ONE if sure else PERHAPS_NEW


UNDOS = {"run": None, "n": 0, "unhappy": 0.0}  # presses of Undo in this request, and when he last complained of a drawing
FRESH_S = 1800  # for this long what was drawn last is what he speaks of


def _undone() -> str:
    """Undo pressed again and again on a drawing page means: away with what I drew. Each change of colour is a step of its own
    there, so it takes dozens. From the third on it is done exactly, in one go; where he has not complained (he may want
    his own last five steps undone) only from the thirteenth on."""
    if not RECT.get("canvas") or _front().get("bundle") != CANVAS.get("bundle"):
        return ""
    run = getattr(core._run_state, "began", 0)
    UNDOS.update(run=run, n=UNDOS["n"] + 1 if UNDOS["run"] == run else 1)
    if run and UNDOS.get("gone") == run:
        return "all of it is gone already: nothing more to undo"
    most = 3 if UNDOS["unhappy"] >= run else 13
    if UNDOS["n"] < most or not MINE["ids"] or time.time() - MINE["at"] > FRESH_S:
        return ""
    UNDOS["gone"] = run
    return _take_back()


PENS: dict = {}  # how his pens were set before Righthand drew with them: put back when it has finished

# Chooses the tool, unless something lies over one of the positions (a toolbar, a panel): a press there draws nothing.
JS_TOOL = "(() => {" + JS_LIB + r"""
  const [name, id] = __TOOL__, pts = __POINTS__;
  for (const [i, p] of pts.entries()) { const e = document.elementFromPoint(p[0], p[1]); if (e && e.tagName === 'CANVAS') continue;
    if (!e) return JSON.stringify({over: 'the edge of the page', i});  // beyond it are the browser's own tabs and buttons
    const n = e.closest('[aria-label],[title],button,label,[role]');
    return JSON.stringify({over: ((n && (n.getAttribute('aria-label') || n.getAttribute('title') || n.innerText)) || e.tagName).trim().slice(0, 40) || 'a panel', i}); }
  const own = document.querySelector('[data-testid="toolbar-' + id + '"]');
  const t = own || items().find(e => label(e).toLowerCase().split(/[^a-z]/)[0] === name.toLowerCase());
  if (!t) return JSON.stringify({none: true});
  if (window.__righthand_ups === undefined) { window.__righthand_ups = 0; addEventListener('pointerup', () => { window.__righthand_ups++; }, true); }
  t.click(); return JSON.stringify({clicks: !!own, ups: window.__righthand_ups}); })()
"""
# How often the button has come up on the page, and whether the line tool is still in hand (then a line is not finished).
JS_TAKEN = """(() => { const t = document.querySelector('[data-testid="toolbar-line"]');
  return JSON.stringify([window.__righthand_ups, !!t && (t.matches('[aria-pressed=true],[aria-checked=true],.active') || !!t.querySelector('input:checked'))]); })()"""
# Sets the colours and corners of the tool in hand, where they are not so already, and says how they were.
JS_PENS = "(() => {" + JS_LIB + r"""
  const [line, fill, corners] = __PENS__, was = {}, rows = new Map(), wrong = [];
  for (const b of document.querySelectorAll('button')) { const c = (b.title || b.getAttribute('aria-label') || '').trim().toLowerCase();
    if (/^(#[0-9a-f]{6}|transparent)$/.test(c) && vis(b)) { if (!rows.has(b.parentElement)) rows.set(b.parentElement, []); rows.get(b.parentElement).push([c, b]); } }
  const rgb = c => [1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16));
  const near = (row, c) => row.find(x => x[0] === (c !== 'transparent' && Math.min(...rgb(c)) > 235 ? 'transparent' : c)) || (c === 'transparent' ? null : row.filter(x => x[0] !== 'transparent')
    .map(x => [x, rgb(x[0]).reduce((s, v, i) => s + (v - rgb(c)[i]) ** 2, 0)]).sort((a, b) => a[1] - b[1]).map(x => x[0])[0]);
  [...rows.values()].slice(0, 2).forEach((row, i) => { const c = [line, fill][i], on = row.find(x => /(^| )active( |$)/.test(x[1].className));
    was[i ? 'fill' : 'line'] = on ? on[0] : ''; const x = c && near(row, c); if (x && x !== on) wrong.push(x[1]); });
  const edges = [...document.querySelectorAll('input[name=edges]')];
  if (edges.length === 2) { was.corners = edges[1].checked ? 'round' : 'sharp'; if (corners && corners !== was.corners) wrong.push(edges[corners === 'round' ? 1 : 0]); }
  if (wrong.length) wrong[0].click();  // one at a time: of two in one go the page keeps only the last
  return JSON.stringify(rows.size ? {was, left: wrong.length - 1} : {}); })()
"""


def _pens(bundle: str, line: str, fill: str, corners: str) -> dict:
    js = JS_PENS.replace("__PENS__", json.dumps([line, fill, corners]))
    was: dict = {}
    for _ in range(5):
        got = json.loads(_web_js(bundle, js) or "{}")
        was = was or got.get("was") or {}
        if got.get("left", 1) < 1:
            break
        if not got:  # the panel comes a moment after the tool
            time.sleep(0.02)
    return was


def _put_pens_back() -> None:
    """His next rectangle is to look the way his last one did."""
    was, bundle = dict(PENS), CANVAS.get("bundle", "")
    PENS.clear()
    if was and _front().get("bundle") == bundle:
        try:
            _web_js(bundle, JS_TOOL.replace("__TOOL__", '["Line", "line"]').replace("__POINTS__", "[]"))
            _pens(bundle, was.get("line", ""), was.get("fill", ""), was.get("corners", ""))
            _web_js(bundle, JS_TOOL.replace("__TOOL__", '["Selection", "selection"]').replace("__POINTS__", "[]"))
        except Exception as e:  # noqa: BLE001
            core.log(f"gui: the pens are not as they were ({e})")


def _choose(bundle: str, shape: str, at: list) -> dict:
    """Takes the tool for this shape in hand, once it is sure that the canvas lies open at all these places (@x,y)."""
    l, t, r, b = CANVAS["client"]
    points = [(l + x / 1000 * (r - l), t + y / 1000 * (b - t)) for x, y in at]
    got = json.loads(_web_js(bundle, JS_TOOL.replace("__TOOL__", json.dumps(SHAPES[shape])).replace("__POINTS__", json.dumps(points))) or "{}")
    if got.get("over"):
        x, y = at[got["i"]]
        raise RuntimeError(f"@{x:.0f},{y:.0f} is not on the drawing area: '{str(got['over'])[:40]}' covers that spot. Nothing was drawn; use positions further inside (toolbars sit along the edges)")
    if got.get("none"):
        raise RuntimeError(f"this page has no tool called {SHAPES[shape][0]}")
    return got


def _draw(shape: str, ink: str, where: str, size: str, words: str) -> str:
    """One finished shape on a drawing area."""
    bundle = _front().get("bundle", "")
    if not (RECT.get("canvas") and CANVAS.get("client") and bundle == CANVAS.get("bundle")):
        raise RuntimeError("there is no drawing area in front. Open one first, and wait until you are shown it")
    shape = shape.lower()
    l, t, r, b = CANVAS["client"]
    w, h = r - l, b - t
    places = [[float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", p)] for p in re.findall(PLACE, where)][:200]
    if len(places) < (1 if shape == "text" or size else 2):
        raise ValueError(f"draw {shape} needs {'a position' if shape == 'text' else 'at least two positions'}: 'draw {shape} @200,300{'' if shape == 'text' else ' @450,500'}'")
    if shape == "block":
        if len(places) != 2 or any(len(p) != 3 for p in places):
            raise ValueError("a block needs two opposite corners of three numbers each: 'draw block @20,10,0 @45,30,18'")
        (x1, x2), (y1, y2), (z1, z2) = (sorted(v) for v in zip(*places))
        top = [(x1, y1, z2), (x2, y1, z2), (x2, y2, z2), (x1, y2, z2)]
        sides = [top] if z1 == z2 else [[(x1, y2, z1), (x2, y2, z1), (x2, y2, z2), (x1, y2, z2)], [(x2, y1, z1), (x2, y2, z1), (x2, y2, z2), (x2, y1, z2)], top]
        _choose(bundle, shape, [_isometric(*c, w, h) for side in sides for c in side])  # all of it has room, before a part of it is drawn
        for side in sides:
            if len({_isometric(*c, w, h) for c in side}) == 4:
                _draw("line", ink, " ".join(f"@{x:g},{y:g},{z:g}" for x, y, z in [*side, side[0]]), "", "")
        return "Drew the block."
    at = [tuple(p) if len(p) == 2 else _isometric(*p, w, h) for p in places]
    if size and len(at) == 1:  # a circle about a place. Its radius is in the scene's measure with three numbers, else in thousandths of the width
        px = float(size) / 100 * min(0.35 * w, 0.6 * h) * 1.118 if len(places[0]) == 3 else float(size) / 1000 * w
        at = [(at[0][0] - px / w * 1000, at[0][1] - px / h * 1000), (at[0][0] + px / w * 1000, at[0][1] + px / h * 1000)]
    elif SHAPES[shape][1] == "ellipse" and all(len(p) == 3 for p in places) and places[0][2] == places[1][2]:
        # lying on the ground: seen from this side a circle is an ellipse as wide as its square's diagonal, less a bit
        (cx, cy), half = _isometric((places[0][0] + places[1][0]) / 2, (places[0][1] + places[1][1]) / 2, places[0][2], w, h), min(0.35 * w, 0.6 * h)
        rad = (abs(places[0][0] - places[1][0]) + abs(places[0][1] - places[1][1])) / 4 / 100 * half * 2 ** 0.5
        at = [(cx - rad / w * 1000, cy - rad / 2 / h * 1000), (cx + rad / w * 1000, cy + rad / 2 / h * 1000)]
    on_page = [(l + x / 1000 * w, t + y / 1000 * h) for x, y in at]
    colours = ink.lower().split() + ["", ""]

    def taken(ups: int) -> bool:
        """Waits until the page has had the strokes. They go through macOS, the scripts do not, and may overtake them: then the
        next shape's tool is chosen in the middle of this one. -> whether a line is still open"""
        until = time.time() + 1.5
        while True:
            had, open_ = json.loads(_web_js(bundle, JS_TAKEN) or "[0, false]")
            if (had or 0) >= ups:
                return bool(open_)
            if time.time() > until:  # they went somewhere else
                raise RuntimeError("the page has not had the last stroke: something else may be in front now. Look before you go on")
            time.sleep(0.004)

    run = getattr(core._run_state, "began", 0)
    if MINE["run"] != run:  # the first shape of this request
        before = _on_canvas(bundle)
        MINE.update(run=run, before=set(before) if before is not None else None, ids=[])
    got = _choose(bundle, shape, at)
    lines = SHAPES[shape][1] == "line"
    corners = "round" if shape == "curve" else "sharp" if lines else PENS.get("corners", "")  # those of a box are his choice
    was = _pens(bundle, colours[0] or "#1e1e1e", colours[1] or "transparent", corners)
    if was and not PENS:
        PENS.update(was)
    screen = [_on_screen(x, y) for x, y in at]

    def act(*actions: dict) -> None:
        for i in range(0, len(actions), 12):  # as many as the app takes at once
            if not _act(list(actions[i:i + 12]), only=PIDS.get(bundle, 0)):
                raise RuntimeError("Righthand.app is not running, and drawing needs it")

    def stroke(points: list) -> None:
        pts = [((x - r0[0]) / r0[2] * (r - l), (y - r0[1]) / r0[3] * (b - t)) for x, y in points]
        long = sum(abs(q[0] - p[0]) + abs(q[1] - p[1]) for p, q in zip(pts, pts[1:]))
        act({"do": "drag", "points": [list(p) for p in points], "hold": 0.02, "seconds": round(max(0.03, 0.018 * len(points) if len(points) > 2 else 0, long / 8000 if len(points) > 2 else 0), 3), "quick": True})

    r0 = _canvas_rect()
    if shape == "text":
        act({"do": "click", "x": screen[0][0], "y": screen[0][1]})
    elif lines and len(at) > 2 and got.get("clicks"):
        # a click at each corner makes one line of it. Two closer than 9 points end it, so the second of such a pair is left out
        keep = [0]
        for i in range(1, len(at)):
            if max(abs(on_page[i][0] - on_page[keep[-1]][0]), abs(on_page[i][1] - on_page[keep[-1]][1])) >= 9:
                keep.append(i)
        closed = max(abs(on_page[-1][0] - on_page[0][0]), abs(on_page[-1][1] - on_page[0][1])) < 9 and len(keep) > 3
        path = [screen[i] for i in keep]
        path = path[:-1] + [path[0]] if closed else path + [path[-1]]  # back at its beginning it is closed; the last corner again ends it
        act(*({"do": "click", "x": x, "y": y, "quick": True} for x, y in path))
        if taken(got.get("ups", 0) + len(path)):
            act({"do": "key", "keys": "escape"})
    elif lines and len(at) > 2:  # an app that makes one straight line at a time
        for i in range(1, len(at)):
            ups = (_choose(bundle, shape, []) if i > 1 else got).get("ups", 0)
            stroke(screen[i - 1:i + 1])
            taken(ups + 1)
    else:
        stroke(screen if shape in ("freehand", "pen") else [screen[0], screen[-1]])
        taken(got.get("ups", 0) + 1)
    if words.strip():
        if shape != "text":
            xs, ys = [p[0] for p in screen], [p[1] for p in screen]
            if got.get("clicks"):  # Excalidraw: Return writes in the shape just drawn, whatever lies under its middle
                act({"do": "key", "keys": "return"})
            else:
                act({"do": "click", "x": (min(xs) + max(xs)) / 2, "y": (min(ys) + max(ys)) / 2, "double": True})
        act({"do": "wait", "seconds": 0.05}, {"do": "type", "text": " ".join(words.replace("\\n", " ").split())}, {"do": "key", "keys": "escape"})
    return f"Drew the {shape}."


class NotNamed(RuntimeError):
    """What would be pressed is called something else than the step says, and it sends, pays or deletes. Written with
    its own name, the step comes before his eyes first; as it is, he would not know."""

    def __init__(self, label: str) -> None:
        super().__init__(f'nothing was pressed: that is "{_short(label, 80)}". If this is what is wanted, name it: click {_short(label, 80)}')


def _click_js(words: list[str], locate: bool = False, named: bool = False) -> str:
    out = JS_CLICK
    for mark, value in (("__WORDS__", words), ("__FILLER__", sorted(FILLER)), ("__LOCATE__", locate), ("__NAMED__", named), ("__RISKY__", RISKY_JS)):
        out = out.replace(mark, json.dumps(value))
    return out


def _web_click(bundle: str, target: str) -> str | None:
    """Click (or focus, for a field) the page element a description names. None if the page has no such element."""
    words = _words(target)
    if not words:
        return None
    js = _click_js(words, named=bool(RISKY_WORDS.search(target)))
    _yield()
    out = _web_js(bundle, js)
    if not out:
        return None
    kind, _, name = out.partition(":")
    if kind == "risky":
        raise NotNamed(name)
    return f'Clicked "{_short(name, 50)}".' if kind == "clicked" else f'Put the cursor in the "{_short(name, 40)}" field.'


def _web_locate(bundle: str, target: str) -> tuple[float, float] | None:
    """Where on the screen (0-1000) the page element a description names is: for hovering over it, dragging it,
    pointing at it. None if the page has no such element."""
    words = _words(target)
    if not words:
        return None
    js = _click_js(words, locate=True)
    out = _web_js(bundle, js)
    if not out:
        return None
    d = json.loads(out)
    d["win"] = _on_display(d["win"])
    SCREEN_PT.update(w=float(d["screen"][0]), h=float(d["screen"][1]))
    l, t, r, b = d["rect"]
    iw, ih = d["view"]
    # measure on a quiet part of the page: its middle
    kx, ky, ox, oy = _page_map(bundle, d["view"], d["win"], (iw * 0.2, ih * 0.2, iw * 0.8, ih * 0.8))
    return (ox + (l + r) / 2 * kx) / SCREEN_PT["w"] * 1000, (oy + (t + b) / 2 * ky) / SCREEN_PT["h"] * 1000


def _front() -> dict:
    try:
        return json.loads(_hands("/front", timeout=5)[0])
    except (HandsDown, RuntimeError):
        return {}

SYSTEM_DIALOGS = {"com.apple.UserNotificationCenter": "UserNotificationCenter", "com.apple.SecurityAgent": "SecurityAgent",
                  "com.apple.coreservices.uiagent": "CoreServicesUIAgent"}


def _dialog() -> str:
    """The words of the macOS permission or password dialog on screen, or "" if there is none. Such a dialog asks
    HIM whether something may be done; Righthand reads it to him and never answers it. (It floats over everything
    without being the app in front, so Righthand.app looks for its window.)"""
    try:
        d = json.loads(_hands("/dialog", timeout=4)[0])
    except (HandsDown, RuntimeError, ValueError):
        return ""
    if not d:
        return ""
    said = (d.get("text") or "").split(" Allowing control will")[0].strip()  # who wants what; the rest is boilerplate
    buttons = ", ".join(d.get("buttons") or [])
    return (_short(said, 240) or "macOS is asking something") + (f" [{buttons}]" if buttons else "")


def _not_mine_to_answer() -> None:
    d = _dialog()
    if d:
        raise RuntimeError(f'macOS is asking a question that only the person at the Mac may answer: "{_short(d, 300)}". Nothing was '
                           "done. Say what it asks; the answer is theirs to click")


# Apps in which Return makes a new line or moves to the next cell, and nothing else.
WRITERS = {"com.apple.TextEdit", "com.apple.Notes", "com.apple.iWork.Pages", "com.apple.iWork.Numbers", "com.microsoft.Word",
           "com.microsoft.Excel", "md.obsidian"}
MESSENGERS = {"com.apple.MobileSMS", "net.whatsapp.WhatsApp", "ru.keepcoder.Telegram", "com.tinyspeck.slackmacgap",
              "com.hnc.Discord", "com.microsoft.teams2", "com.facebook.archon", "org.whispersystems.signal-desktop"}
_LATIN_RISK = (r"cancel (?:my |your |the |this )?(?:subscription|plan|membership|order|booking|reservation|account)|(?:close|deactivate) (?:my |your |the |this )?account|send|delete|erase|remove|trash|move to bin|empty|buy|pay|purchase|checkout|check out|place (?:your |the |my )?order|order now|book now|subscribe|submit|post|publish|"
               r"tweet|uninstall|discard|don['’]t save|replace|overwrite|transfer|donate|"
               r"senden|absenden|l(ö|oe)schen|entfernen|kaufen|bezahlen|bestellen|ver(ö|oe)ffentlichen|papierkorb|(ü|ue)berweisen|"
               r"envoyer|supprimer|effacer|acheter|payer|commander|publier|corbeille|enviar|eliminar|borrar|comprar|pagar|publicar|papelera|"
               r"invia|elimina|cancella|acquista|paga|pubblica|apagar|excluir|g(ö|o)nder|sil|sat(ı|i)n al|verzenden|verwijderen|kopen|betalen|bestel")
_ARABIC_RISK = ("(?:و|ال|لل)?(?:[إا]رسال|[أا]رسل|حذف|[إا]حذف|[إا]زالة|مسح|[إا]مسح|دفع|[إا]دفع|شراء|[إا]شتر|طلب|[إا]طلب|نشر|[أا]نشر|تحويل|حو[ّ]?ل|"
                "[إا]لغاء الاشتراك|سلة المهملات)")
RISKY_WORDS = re.compile(rf"\b({_LATIN_RISK})\b|(?<!\w)({_ARABIC_RISK})(?!\w)", re.I)
RISKY_JS = rf"(^|[^\p{{L}}\p{{N}}])({_LATIN_RISK}|{_ARABIC_RISK})($|[^\p{{L}}\p{{N}}])"  # the same for a page: \b knows only a-z there
# Words that mostly lead somewhere harmless. Righthand's own assistant may press them; another agent asks.
STRICT_WORDS = re.compile(r"\b(confirm|approve|authori[sz]e|accept|agree|sign|call|share|invite|merge|deploy|reset|clear|revoke|leave|withdraw|"
                          r"best(ä|ae)tigen|confirmer|confirmar|conferma)\b|(?<!\w)(?:ال)?(?:ت[أا]كيد|[أا]ك[ّ]?د|موافق|موافقة|قبول|مشاركة)(?!\w)", re.I)
RISKY_KEYS = re.compile(r"\b(cmd\+(shift\+)?(delete|backspace|return|enter)|cmd\+shift\+d|cmd\+option\+(shift\+)?(delete|backspace))\b")


# "Continue" and Return do whatever the dialog they answer is about: there its words decide, not those on the button.
GO_AHEAD = re.compile(r"^(?:click|press|tap|doubleclick)?\s*(?:on\s+)?(?:the\s+)?(?:ok(?:ay)?|yes|continue|confirm|proceed|accept|agree|allow|apply|done|next|finish|submit|"
                      r"go ahead|got it|sure|ja|oui|s(?:i|í)|weiter|continuer|continuar|نعم|موافق|متابعة|استمرار|تأكيد|تاكيد|حسن(?:ا|ًا))(?:\s+button)?$", re.I)
BACKS_OUT = re.compile(r"^\s*(?:cancel|no|not now|close|don['’]t(?! save)|do not|keep|later|back|go back|dismiss|stay|abbrechen|annuler|cancelar|لا|إلغاء|الغاء|إغلاق)\b", re.I)
DIALOG_RISK = re.compile(r"\b(?:you will be charged|will be billed|card ending|total due|per month|subscription (?:starts|begins|renews)|cannot be undone|can['’]t be undone|"
                   r"permanently|for good|irreversible|delet\w+|eras\w+|uninstall\w*|move(?:d)? to the (?:trash|bin)|overwrit\w+|will be (?:lost|replaced|sent|removed|posted)|(?:confirm|complete|make) (?:your |the |this |a )?(?:purchase|payment)|"
                   r"pay(?: now)?|buy|place (?:your |the )?order|send (?:this|the|your|a|it)|l(?:ö|oe)schen|kaufen|supprimer|acheter|eliminar|comprar)\b|حذف|مسح|دفع|شراء|لا يمكن التراجع|نهائي(?:ا|ًا)", re.I)


JS_LANDS = """(() => { const own = e => (e.getAttribute('aria-label') || e.innerText || e.value || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 3 && r.height > 3 && getComputedStyle(e).visibility !== 'hidden'; };
  const a = document.activeElement, out = {button: '', focused: '', dialog: '', secret: false}, clicked = __CLICKED__;
  if (a && a !== document.body) {
    const role = a.getAttribute('role') || '';
    out.secret = a.type === 'password';
    if (a.tagName === 'BUTTON' || role === 'button' || /^(submit|button)$/.test(a.type || '')) out.button = out.focused = own(a);
    else if (a.form && a.tagName === 'INPUT' && a.type !== 'search' && !/search|combobox/.test(role) && !/search|^q$/i.test(a.name + ' ' + a.id + ' ' + (a.placeholder || ''))) {
      const b = [...a.form.querySelectorAll('button:not([type=button]):not([type=reset]), input[type=submit]')].find(vis); if (b) out.button = own(b); } }
  // chats in a browser: there Return sends. (Not every field called "message": in a mail it begins a new line.)
  if (a && (a.isContentEditable || a.tagName === 'TEXTAREA') && /^(web\\.whatsapp\\.com|web\\.telegram\\.org|(www\\.)?messenger\\.com|discord\\.com|app\\.slack\\.com|teams\\.(microsoft|live|cloud\\.microsoft)\\.com|messages\\.google\\.com|chat\\.google\\.com|(www\\.)?instagram\\.com)$/.test(location.hostname)
      && !/search/i.test(a.getAttribute('aria-label') || '')) out.button = 'Send';
  const words = s => s.toLowerCase().match(/[a-z0-9\\u0600-\\u06ff]+/g) || [];
  const d = [...document.querySelectorAll('dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true]')].filter(vis).filter(x => clicked.length
    ? [...x.querySelectorAll('button, [role=button], input[type=submit], a')].some(b => { const w = words(own(b)); return w.length && w.every(v => clicked.includes(v)); })
    : x.contains(a) || (a === document.body && x.getAttribute('aria-modal') === 'true')).pop();
  if (d) out.dialog = d.innerText.replace(/\\s+/g, ' ').trim().slice(0, 600);
  return JSON.stringify(out); })()"""


def _lands_on(button: str = "") -> dict:
    """What Return or a click on "Continue" would do now: {"button": the one that Return presses, "dialog": the words of the
    dialog it answers, "secret": whether the keyboard is in a password field}. Empty where it cannot be told.
    button: what is about to be clicked; on a page only a dialog that has such a button counts (not a cookie notice beside it)."""
    out: dict = {}
    try:
        out = json.loads(_hands("/lands", timeout=3)[0])
    except (HandsDown, RuntimeError, ValueError):
        pass
    bundle = _front().get("bundle", "")
    if bundle in JS_BROWSERS and _scripts_ok(bundle) and not out.get("dialog"):
        try:
            page = json.loads(_web_js(bundle, JS_LANDS.replace("__CLICKED__", json.dumps(_words(button))), timeout=2) or "{}")
            out = {k: page.get(k) or out.get(k) for k in ("button", "dialog", "secret", "focused")}
        except Exception as e:  # noqa: BLE001  the page does not say
            core.log(f"gui: the page did not say what Return does there ({type(e).__name__})")
    return out


def _by_what_it_lands_on(button: str = "", space: bool = False, moved: bool = False) -> str:
    """Why this answer to a dialog, or this press of a button that is not named in the step, deserves his eyes; or ""."""
    at = _lands_on(button)
    button = button or ("" if moved and space else str(at.get("focused" if space else "button") or ""))
    if space and not button and not moved:
        return ""  # a space
    m = RISKY_WORDS.search(button)
    if m:
        return f'This presses "{_short(button, 40)}".'
    if button and (BACKS_OUT.search(button) or not GO_AHEAD.match(button)):
        return ""  # it says itself what it does ("Save"), whatever else the dialog speaks of
    text = str(at.get("dialog") or "")
    m = DIALOG_RISK.search(text)
    return f'It answers a dialog that says: "{_short(text, 140)}"' if m else ""


def _in_a_field() -> bool:
    """Whether the keyboard is in a field, where Delete takes back a letter and Space is a space."""
    try:
        return "The focused" in str(json.loads(_hands("/state", timeout=5)[0]).get("now") or "")
    except (HandsDown, RuntimeError, ValueError):
        return False


def risky(step: str, strict: bool = False) -> str:
    """Why this step deserves his eyes first (it sends, posts, pays for or deletes something), or "". It goes by the
    words of the step; that they are those of the thing that will be pressed is made sure when it is pressed
    (NotNamed). strict: the step of another agent, whom he has let in without knowing it. It is asked about whatever
    is not clearly harmless."""
    verb, _, rest = step.lstrip().partition(" ")
    verb, typed, rest = verb.lower().rstrip(":").strip(), rest, rest.strip()
    if verb == "draw" and strict and rest.lower().startswith("undo"):
        return "This takes away what was drawn last."
    if verb == "draw" and DRAW.match(rest):
        return ""  # whatever the words in the picture are
    if verb in ("drag", "draw"):
        return "This moves something to the Trash." if re.search(r"\b(trash|bin)\b", rest, re.I) or RISKY_WORDS.search(rest) else ""
    if verb in ("type", "write"):
        if _lands_on().get("secret"):
            return "This types into a password field."
        if "\\n" not in typed and "\n" not in typed and "\r" not in typed:
            return ""
        front = _front().get("bundle")
        if front in MESSENGERS:
            return "This sends the message."  # typing that ends in Return, in a messaging app
        why = _by_what_it_lands_on()
        if why:
            return why
        return "It types Return, which sends or runs what is written in many places." if strict and front not in WRITERS else ""
    if verb in ("scroll", "wait", "open", "launch", "switch", "go", "goto", "visit", "browse", "hover") or verb in OVERLAY_VERBS:
        return ""
    if verb in ("key", "press", "hotkey"):
        keys = rest.lower().replace("command", "cmd").replace("alt", "option").replace("opt+", "option+")
        if RISKY_KEYS.search(keys):
            return "This key deletes or sends."
        pressed = {chord.rsplit("+", 1)[-1] for chord in keys.split()}
        if not pressed & {"return", "enter", "delete", "backspace", "forwarddelete", "space"}:
            return ""
        front = _front().get("bundle")
        if pressed & {"return", "enter"} and front in MESSENGERS:
            return "This sends the message."
        if pressed & {"return", "enter", "space"}:
            moved = bool(pressed & {"tab"}) and len(keys.split()) > 1  # what it will be on by then is not known
            why = _by_what_it_lands_on(space=not pressed & {"return", "enter"}, moved=moved)
            if why:
                return why
        if strict and pressed & {"return", "enter"} and front not in WRITERS:
            return "Return sends, runs or confirms something in many places."
        if strict and pressed & {"delete", "backspace", "forwarddelete", "space"} and not _in_a_field():
            return "Outside a text field this key deletes or presses something."
        return ""
    m = RISKY_WORDS.search(rest)  # a click or a menu item
    if m:
        return f'This will "{m.group(0).strip().lower()}".'
    if GO_AHEAD.match(rest):
        why = _by_what_it_lands_on(rest)
        if why:
            return why
    if strict and re.match(r"@?\s*\d+(\.\d+)?\s*,", rest) and not RECT.get("canvas"):
        return "It clicks at a place it saw in a picture, on something it does not name."
    m = STRICT_WORDS.search(rest) if strict else None
    return f'This will "{m.group(0).strip().lower()}".' if m else ""


def _called(label: str, step_words: str) -> None:
    """Before something found by its name is pressed: is it what the step said?"""
    if label and RISKY_WORDS.search(label) and not RISKY_WORDS.search(step_words):
        raise NotNamed(label)


# -------------------------------------------------------------------------------------------------- the tools

BROWSERS = {"com.brave.Browser", "com.google.Chrome", "com.apple.Safari", "company.thebrowser.Browser", "com.microsoft.edgemac",
            "org.mozilla.firefox", "com.vivaldi.Vivaldi"}
CLICKABLE = {"button", "menubutton", "radiobutton", "checkbox", "popupbutton", "link", "tab", "combobox", "slider", "disclosuretriangle"}
FIELDS = {"textfield", "textarea", "searchfield"}
NOISE = re.compile(r"^\d[\d.,]*\s?(KB|MB|GB|TB|bytes)\b|\b\d{1,2} \w{3} \d{4}\b|^\d{1,2}:\d{2}|^(Today|Yesterday) at ", re.I)
LAST = {"key": None}
SHOWN: dict = {"app": None, "names": set()}  # control and text names the model has been told in this request  # (app, window) the model was last shown, to send the full list only when it changes


def _labels(els: list[dict], roles: set[str] | None, limit: int) -> str:
    out, seen = [], set()
    for e in sorted(els, key=lambda e: (e["y"] // 12, e["x"])):
        lab = _short(e["label"], 32)
        if lab and lab.lower() not in seen and (roles is None or e["role"] in roles):
            seen.add(lab.lower())
            out.append(lab)
    more = len(out) - limit
    return ", ".join(out[:limit]) + (f" (+{more} more)" if more > 0 else "")


def _observe(force_full: bool = False, since: str | None = None, brief: bool = False) -> str:
    """What is in front now, as cheaply as the model can read it: one line of facts from the system, plus (when the
    window is new to the model) the names of its controls. Browsers and apps that do not describe themselves get a
    screenshot instead, which costs the model about a second to read."""
    waited = False
    if not force_full and LAST.get("where"):
        # Same app and window as last time (the usual case after typing or pressing a key)? Then the one line of
        # facts is all that changed, and reading it takes a tenth of the time of listing the window again.
        try:
            st = json.loads(_hands("/state", {"since": since, "wait": 0.15} if since else None, timeout=5)[0])
            waited = bool(since)
            LAST["waited_ms"] = st.get("waited_ms")
            now = st.get("now") or ""
            if st.get("bundle") not in JS_BROWSERS and now.split(". The focused")[0].rstrip(".") == LAST["where"]:
                LAST["state"] = now
                SEEN["at"] = time.time()
                return now
        except (HandsDown, RuntimeError):
            pass
    try:
        # after an action 0.12 s of reading is enough to tell what changed; the first look may take longer
        # (brief: he asked for something to be done, not for what the window says, so a glance is enough)
        d = json.loads(_hands("/elements", {"app": "", "budget": 0.05 if brief else 0.12 if since else 0.25,
                                            **({"since": since, "wait": 0.15} if since and not waited else {})})[0])
    except HandsDown:
        return f"The screen now is in the new screenshot.\n[[image:{_capture()}]]"
    except RuntimeError as e:  # no window, etc.
        try:
            now = json.loads(_hands("/state")[0]).get("now", "")
        except (HandsDown, RuntimeError):
            now = ""
        LAST["key"] = None
        return f"{now} ({e})".strip()
    asked = _dialog() if (force_full or d.get("bundle") in SYSTEM_DIALOGS) else ""
    if asked:
        LAST["key"] = LAST["where"] = None
        SEEN["at"] = time.time()
        return (f'On screen: a macOS dialog that only the person at the Mac may answer: "{_short(asked, 320)}". Say what it asks. '
                "Do not click it: the answer is theirs, and nothing else can be done until it is given.")
    els = d["elements"]
    for _ in range(4):  # an Electron app that has just been asked to describe itself needs a moment to do so
        if not d.get("described") or len(els) >= 6:
            break
        time.sleep(0.25)
        d = json.loads(_hands("/elements", {"app": "", "budget": 0.25})[0])
        els = d["elements"]
    if d.get("bundle") in JS_BROWSERS and _scripts_ok(d["bundle"]):  # a web page: read it through the browser, by name
        try:
            LAST["key"] = LAST["state"] = LAST["where"] = None
            return _web_observe(d["bundle"], d.get("now", ""), picture=force_full)
        except Exception as e:  # noqa: BLE001  not allowed, or no page: fall back to a screenshot
            core.log(f"gui: could not read the page ({e}); using a screenshot")
    key = (d["app"], d["window"])
    changed, LAST["key"] = force_full or key != LAST["key"], key
    LAST["state"] = d.get("now")
    LAST["where"] = (d.get("now") or "").split(". The focused")[0].rstrip(".")
    visual = d.get("bundle") in BROWSERS or len(els) < 6
    text = d.get("now") or f"In front: {d['app']}."
    if visual:
        LAST["where"] = None  # has to be read again each time
        try:  # its words, read off the screen: the model reads those far faster than it looks at a picture
            seen_words, out_words = set(), []
            for t in sorted(_ocr(), key=lambda t: (t["y"] // 14, t["x"])):
                w = _short(t["text"], 44)
                if len(w) > 1 and w.lower() not in seen_words:
                    seen_words.add(w.lower())
                    out_words.append(w)
            if len(out_words) >= 5:
                SEEN["at"] = time.time()
                more = f" (+{len(out_words) - 70} more)" if len(out_words) > 70 else ""
                return (f"{text} This app does not describe its controls; the words visible in its window, read from the "
                        f"picture, in reading order: {' | '.join(out_words[:70])}{more}\n"
                        "(Click one by its words. gui_look shows the picture itself, for things without words.)")
        except (HandsDown, RuntimeError) as e:
            core.log(f"gui: could not read the screen's text ({e})")
        shot = _capture(window=True)
        RECT["shown"], RECT["canvas"] = RECT["last"], False
        return (f"{text} Its window is in the new screenshot (positions in it: x,y from 0 to 1000, 0,0 its top-left; "
                f"click one with '> click @x,y').\n[[image:{shot}]]")
    SEEN["at"] = time.time()
    if changed:
        # unlabelled fields holding text (file names in Finder, cells) read as texts; dates and sizes are noise
        named = [e for e in els if e["role"] in FIELDS and e["label"]]
        texts = [e for e in els if e["role"] in ("statictext", "cell", "row") and not NOISE.search(e["label"])]
        texts += [{**e, "label": e["value"]} for e in els if e["role"] in FIELDS and not e["label"] and e["value"]]
        controls = [e for e in els if e["role"] in CLICKABLE]
        # things shown as pictures with a name: files in Finder's icon view, photos, app icons
        # (small pictures are decoration: the icons beside a sidebar's entries)
        items = [e for e in els if e["role"] == "image" and e["label"] and e.get("w", 99) >= 28
                 and not re.search(r"\bicon\b", e["label"], re.I)]
        # In the same app as a moment ago, most names are ones the model has already been told (a sidebar, a
        # toolbar): only the new ones are listed. Every name is a few tokens it must read before it can act.
        same_app = not force_full and SHOWN.get("app") == d["app"]
        if not same_app:
            SHOWN.update(app=d["app"], names=set())
        known = SHOWN["names"]
        fresh = lambda es: [e for e in es if e["label"].lower() not in known]  # noqa: E731
        controls, texts, items = fresh(controls), fresh(texts), fresh(items)
        known.update(e["label"].lower() for e in controls + texts + items)
        new = " new here" if same_app else ""
        if brief and same_app:  # a glance: the first few new names; gui_read has the rest
            names = _labels(controls + texts + items, None, 10)
            return text + (f" New: {names}" if names else "")  # that gui_read has the rest is in its instructions
        if controls or not same_app:
            text += f"\nControls{new}: " + (_labels(controls, None, 40) or "none")
        if named:
            text += "\nFields: " + ", ".join(f'{_short(e["label"], 24)}="{_short(e["value"], 30)}"' for e in named[:8])
        # the last few texts too: a window's summary ("95 items") sits at its bottom
        ordered = sorted(texts, key=lambda e: (e["y"] // 12, e["x"]))
        tail = ordered[-5:] if len(ordered) > 45 else []
        if ordered or not same_app:
            text += f"\nTexts{new}: " + (_labels(ordered[:len(ordered) - len(tail)], None, 40) or "none")
        if tail:
            text += "; at the bottom: " + _labels(tail, None, 5)
        if items:
            text += f"\nItems{new}: " + _labels(items, None, 30)
        if same_app:
            text += "\n(The rest of the window is as before.)"
    return text


def _ocr(screen: bool = False) -> list[dict]:
    """The words visible in the front window (or on the whole screen) with their positions (0-1000 on the screen),
    read by the Mac's own text recognition in Righthand.app: about 0.17 s, no model involved."""
    # 5 s at most: it takes a fraction of one, and every caller has the picture to fall back on (the first read after
    # Screen Recording was granted once sat for the full 30 s, with nothing shown to the person waiting)
    return json.loads(_hands("/ocr", {"screen": True} if screen else {}, timeout=5)[0]).get("texts", [])


def _ocr_find(target: str, screen: bool = False) -> tuple[float, float, str] | None:
    """The recognised text a description names: all its words named ("Play", "Sign in"), earliest-named first.
    With `screen`, the whole screen is read (the menu bar, the Dock, other windows), and a text that contains all
    the words named also counts, if it is the only one that does ("9:54 PM" for the clock "Sat 19 Dec 9:54 PM")."""
    order = _words(target)
    words = set(order)
    best = None
    texts = _ocr(screen)
    if screen and len(order) >= 2:
        holding = [t for t in texts if words <= set(_words(t["text"])) and len(_words(t["text"])) <= len(order) + 6]
        if len(holding) == 1:
            return float(holding[0]["x"]), float(holding[0]["y"]), holding[0]["text"]
    for t in texts:
        lw = _words(t["text"])
        if not lw or len(lw) > 8 or not set(lw) <= words or not any(len(w) >= 2 and w not in FILLER for w in lw):
            continue
        s = (len(lw), -order.index(lw[0]))
        if best is None or s > best[0]:
            best = (s, t)
    return (float(best[1]["x"]), float(best[1]["y"]), best[1]["text"]) if best else None


def _described() -> bool:
    """Does the front window describe its controls (so names can be trusted and pictures are not needed)?"""
    try:
        return len(json.loads(_hands("/elements", {"app": "", "budget": 0.2})[0])["elements"]) >= 6
    except (HandsDown, RuntimeError):
        return False


PICTURED = re.compile(r"\b(icon|logo|arrow|image|picture|photo|thumbnail|avatar|symbol|badge|dot|circle|square|triangle|gear|cog|"
                      r"cross|plus|minus|checkbox|toggle|switch|slider|handle|red|green|blue|yellow|orange|purple|grey|gray|"
                      r"black|white|first|second|third|last|top|bottom|left|right|middle|centre|center|corner)\b", re.I)


FOUND = {"label": ""}  # what the thing that _target found is called on screen


def _target(target: str, page: bool = True) -> tuple[float, float, str]:
    """Where to click for a description like 'Applications' or 'the Send button'. `page`: look for it in the web
    page in front first (False when the page has already been asked)."""
    target = target.strip().strip("\"'")
    FOUND["label"] = ""
    m = re.fullmatch(r"@?\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)", target)
    if m:
        _must_have_seen()
        return (*_on_screen(float(m.group(1)), float(m.group(2))), "")
    if target in SYMBOLS:  # "×" is written on the key; the control is called "Multiply"
        try:
            els = json.loads(_hands("/elements", {"app": "", "budget": 0.35, "exact": SYMBOLS[target]})[0])["elements"]
            hit = next((e for e in els if e["label"].strip().lower() == SYMBOLS[target]), None)
            if hit:
                return float(hit["x"]), float(hit["y"]), ""
        except (HandsDown, RuntimeError):
            pass
    words = set(_words(target))
    order = _words(target)
    if page:
        bundle = _front().get("bundle", "")
        if bundle in JS_BROWSERS and _scripts_ok(bundle):
            try:
                at = _web_locate(bundle, target)
                if at and 0 <= at[0] <= 1000 and 0 <= at[1] <= 1000:
                    return at[0], at[1], ""
            except Exception as e:  # noqa: BLE001
                core.log(f"gui: could not find it on the page ({e}); trying the window's own controls")
    cut = re.sub(r"\s*(…|\.\.\.)\s*$", "", target)
    if cut != target and len(cut) >= 4:
        # Long names are shown to the model shortened, and it asks for them that way. No control has that name, and
        # the search for the words on screen would then click some other place where one of them is written.
        try:
            named = json.loads(_hands("/elements", {"app": "", "budget": 0.6})[0])["elements"]
        except (HandsDown, RuntimeError):
            named = []
        start = re.sub(r"\s+", " ", cut).strip().lower()
        hits = [e for e in named if re.sub(r"\s+", " ", e["label"]).strip().lower().startswith(start)]
        if hits:
            e = max(hits, key=lambda e: (e["role"] in FIELDS, e["role"] in CLICKABLE))
            FOUND["label"] = "" if e["role"] in FIELDS else e["label"]
            return float(e["x"]), float(e["y"]), ""
    for attempt in range(4):  # in a list of steps the window a step needs may still be opening: short retries, the last one a thorough look
        try:
            els = json.loads(_hands("/elements", {"app": "", "budget": 0.35, "words": sorted(words), "exact": target} if attempt < 3 else
                                    {"app": "", "budget": 1.0})[0])["elements"]
            els = els if attempt < 3 else [e for e in els if _words(e["label"]) and set(_words(e["label"])) <= words]
        except (HandsDown, RuntimeError):
            els = []
        best = None
        for e in els:
            lw = _words(e["label"])
            if lw and (e["label"].strip().lower() == target.lower() or any(len(w) >= 2 and w not in FILLER for w in lw)):
                # most of the label's words; then the label named first ("Documents in the Favorites sidebar" means
                # Documents, not the Favorites heading); then something made to be clicked
                s = (len(lw), -order.index(lw[0]), e["role"] in CLICKABLE or e["role"] in FIELDS)
                if best is None or s > best[0]:
                    best = (s, e)
        if best:
            FOUND["label"] = "" if best[1]["role"] in FIELDS else best[1]["label"]
            return float(best[1]["x"]), float(best[1]["y"]), ""
        if attempt < 3 and LAST.get("key"):  # only where windows describe themselves; elsewhere words are read off the screen
            time.sleep(0.15 if attempt < 2 else 0)
        else:
            break
    front = _front().get("bundle", "")
    try:  # not in the window: it may be somewhere else on the screen (the menu bar clock, another window)
        hit = _ocr_find(target, screen=True)
        if hit:
            FOUND["label"] = hit[2]
            return hit[0], hit[1], ""
    except (HandsDown, RuntimeError) as e:
        core.log(f"gui: could not read the screen's text ({e})")
    if front and front not in BROWSERS and _described():
        # a window that describes itself has nothing with this name: a guess from a picture would be a wrong click
        raise RuntimeError(f"nothing named '{target}' in this window. Use a name you were shown, 'menu File > New' for "
                           "the menu bar, or a keyboard shortcut (key cmd+n)")
    try:  # its words, read off the screen (0.17 s); the model's eyes (0.6 s) only for things without words
        hit = _ocr_find(target)
        if hit:
            FOUND["label"] = hit[2]
            return hit[0], hit[1], ""
    except (HandsDown, RuntimeError) as e:
        core.log(f"gui: could not read the screen's text ({e})")
    if not PICTURED.search(target):
        # a name ("Desktop", "Sign in") that is not written anywhere on screen is not there; the model's eyes are
        # only asked about things described by how they look ("the gear icon", "the red button")
        raise RuntimeError(f"nothing on screen says '{target}'. Look at what is in front and name something that is there")
    g = _ground(target if len(words) > 1 else f"'{target}'")
    if g:
        if GUEST["id"]:  # nobody has said what is there; by its position he is asked
            raise RuntimeError(f"'{target}' has no name on screen. Look with a picture and click its position, @x,y")
        return g[0], g[1], " (found by looking)"
    raise RuntimeError(f"could not find '{target}' on screen")


TIMES: list[float] = []


ACTED = {"at": 0.0}  # when the last step finished: a look asked for right after it would catch the screen mid-movement


def _settled() -> None:
    """Called before a picture or a reading that the model asked for itself: give a scroll or a click that was sent
    a moment ago time to finish (0.4 s after the step), and a page time to load."""
    wait = 0.4 - (time.time() - ACTED["at"])
    if 0 < wait <= 0.4:
        time.sleep(wait)
        _page_loaded(_front().get("bundle", ""))


OVERLAY_VERBS = {"point", "circle", "box", "arrow", "note", "trace", "clear"}  # drawn over his screen; they change nothing
MARK_S = 90  # how long a mark stays if he neither clicks the thing nor leaves the app
COORD = r"@?\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)"
SYMBOLS = {"×": "multiply", "*": "multiply", "÷": "divide", "/": "divide", "−": "subtract", "-": "subtract", "–": "subtract",
           "+": "add", "=": "equals", "%": "percent", "±": "negate", "⌫": "delete", ".": "point"}


def _frame(target: str) -> tuple[float, float, float, float, str]:
    """Where a thing is, how big (x, y in 0-1000; width and height in points, 0 if not known), and how it was
    found, in a few words for the model: it should know a mark on an exact name from one on a near match."""
    target = target.strip().strip("\"'")
    if not re.fullmatch(COORD, target):
        try:
            d = json.loads(_hands("/elements", {"app": "", "budget": 0.35, "words": sorted(set(_words(target))),
                                                "exact": target.lower(), "exact_all": True})[0])
            hit = next((e for e in d["elements"] if e["label"].strip().lower() == target.lower()), None)
            if hit:
                n, picked = int(d.get("matches") or 1), d.get("picked")
                how = f"the {hit['role']} with exactly that name"
                if n > 1:  # several things are called that: say which one was taken, so a blind pick can be owned up to
                    how = ("one of several called exactly that: the one that is selected" if picked == "selected" else
                           "one of several called exactly that, the first; it may not be the one meant")
                return float(hit["x"]), float(hit["y"]), float(hit.get("w", 0)), float(hit.get("h", 0)), how
        except (HandsDown, RuntimeError):
            pass
    else:
        x, y, _ = _target(target)
        return x, y, 0.0, 0.0, "the position you gave"
    x, y, how = _target(target)
    return x, y, 0.0, 0.0, "found by looking at a picture, so it may be a little off" if how else "found by that name or those words"


def _mark(verb: str, rest: str) -> str:
    """Draw over his screen: 'point X: words' (a ring), 'box X: words' or 'box @a,b to @c,d: words', 'arrow A to B:
    words', 'note X: words' (words beside it), 'trace @a,b @c,d ...' (a freehand line), 'clear'. Nothing on the
    screen is clicked or changed. Marks stay until he clicks the marked thing, goes to another app, or they are
    cleared."""
    if verb == "clear":
        _hands("/annotate", {"items": [], "clear": True})
        return "Cleared the marks."
    # the words start after the first colon that is followed by a space: "18:00" and "https://..." stay whole
    m = re.match(r"(.+?):\s+(.*)$", rest, flags=re.S)
    what, words = (m.group(1).strip(), m.group(2).strip()) if m else (rest.rstrip(":").strip(), "")
    if verb == "trace":
        pts = [list(_on_screen(float(a), float(b))) for a, b in re.findall(COORD, rest)]
        if len(pts) < 2:
            raise ValueError("trace needs at least two positions: 'trace @200,300 @260,340 @320,300'")
        item = {"kind": "stroke", "points": pts}
    elif verb == "arrow":
        ends = [e.strip() for e in re.split(r"\s+to\s+|\s*->\s*|\s*→\s*", what) if e.strip()]
        if len(ends) != 2:
            raise ValueError("arrow needs a start and an end: 'arrow Save to Share: then send it'")
        (x1, y1, _, _, h1), (x2, y2, _, _, h2) = _frame(ends[0]), _frame(ends[1])
        found = f"from {h1}, to {h2}"
        item = {"kind": "arrow", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "text": words}
    elif verb == "box" and len(re.findall(COORD, what)) == 2 and not re.sub(COORD, "", what).strip(" ,;to->→"):
        (a, b), (c, d) = re.findall(COORD, what)
        (x1, y1), (x2, y2) = _on_screen(float(a), float(b)), _on_screen(float(c), float(d))
        item = {"kind": "box", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "text": words}
        found = "the area you gave"
    else:
        x, y, w, h, found = _frame(what)
        if verb == "note":
            item = {"kind": "note", "x": x, "y": y, "text": words or what, **({"w": w, "h": h} if w and h else {})}
        elif verb == "box" and w and h:
            item = {"kind": "box", "x": x, "y": y, "w": w, "h": h, "text": words}
        else:  # a ring, sized to the thing when its size is known
            item = {"kind": "ring", "x": x, "y": y, "text": words, **({"r": max(w, h) / 2 + 6} if w and h and max(w, h) < 260 else {})}
    _hands("/annotate", {"items": [item], "seconds": MARK_S})
    if verb == "trace":
        return "Drew the line on his screen."
    return f"Drew an arrow from {what} ({found})." if verb == "arrow" else f"Marked {what} ({found})."


def _step(step: str) -> str:
    t = time.time()
    try:
        return _step1(step)
    finally:
        TIMES.append(time.time() - t)
        ACTED["at"] = time.time()


def _go(url: str) -> None:
    """In the empty tab that is in front, if there is one (he or the last step has just opened it), else in a new one. (macOS opens
    every address in a new tab, and in his ordinary window: the empty tab stayed behind, and a private window empty.)"""
    bundle = _front().get("bundle", "")
    if bundle in JS_BROWSERS and _scripts_ok(bundle):
        until = time.time() + (0.6 if time.time() - NEW_TAB["at"] < 3 else 0)
        while True:
            try:
                if EMPTY_TAB.match(_web_js(bundle, "", op="url", timeout=3)):
                    _web_js(bundle, url, op="goto", timeout=5)
                    time.sleep(0.4)
                    return
            except Exception as e:  # noqa: BLE001
                core.log(f"gui: the tab in front did not say what it shows ({e})")
                break
            if time.time() >= until:
                break
            time.sleep(0.05)
    subprocess.run(["/usr/bin/open", url], capture_output=True, text=True, timeout=20, check=True)
    time.sleep(0.5)


EMPTY_TAB = re.compile(r"^(?:(?:chrome|brave|edge)://(?:newtab|new-tab-page)|about:(?:blank|newtab))/?$", re.I)
OPENED = {"at": 0.0}  # when a step last went to a page
NEW_TAB = {"at": 0.0}  # when a step last opened a tab or a window


def _step1(step: str) -> str:
    step = step.strip()
    verb, _, rest = step.partition(" ")
    verb, rest = verb.lower().rstrip(":"), rest.strip()
    if verb not in ("wait", "open", "launch", "switch", "go", "goto", "visit", "browse") and verb not in OVERLAY_VERBS:
        _not_mine_to_answer()
    if verb == "draw" and rest.lower().rstrip(".") in ("blank", "undo"):
        return _blank() if rest.lower().startswith("blank") else _take_back()
    shape = DRAW.match(rest) if verb == "draw" else None
    if shape:
        _must_have_seen()
        return _draw(*(g or "" for g in shape.groups()))
    if verb in ("drag", "draw"):
        # "drag Report.pdf to Trash", "drag @200,300 to @450,500", or a line through many points (a freehand stroke)
        parts = [p.strip() for p in re.split(r"\s+to\s+|\s*->\s*|\s*→\s*", rest) if p.strip()]
        coord = r"@?\s*\d+(?:\.\d+)?\s*,\s*\d+(?:\.\d+)?"
        flat: list[str] = []
        for part in parts:  # "@1,2 @3,4 @5,6" in one part is a run of positions
            run = re.findall(coord, part)
            flat += run if len(run) > 1 and not re.sub(coord, "", part).strip(" ,;") else [part]
        if len(flat) < 2:
            raise ValueError("drag needs a start and an end: 'drag Report.pdf to Trash' or 'drag @200,300 to @450,500'")
        named = any(not re.fullmatch(coord, f) for f in flat)
        for f in (flat[0], flat[-1]):  # on a drawing page: a press on a toolbar draws nothing and may choose a tool
            m = re.fullmatch(r"@?\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)", f)
            over = _covered(float(m.group(1)), float(m.group(2))) if m else ""
            if over:
                raise RuntimeError(f"{f} is not on the drawing area: '{over}' covers that spot. Nothing was drawn; use "
                                   "positions further inside (toolbars sit along the edges)")
        points = [list(_target(f)[:2]) for f in flat[:200]]
        # a thing picked up by name (a file, a window, a slider) is only taken after a moment's hold
        if not _act([{"do": "drag", "points": points, "hold": 0.3 if named else 0.06}]):
            raise RuntimeError("Righthand.app is not running, and dragging needs it")
        if named and not _guest():   # another agent looks for itself
            DROPPED.update(what=flat[0], to=flat[-1])   # letting go of something is not yet its having moved
            return f"Let go of {flat[0]} over {flat[-1]}. Whether it moved is not known yet."
        return f"Dragged from {flat[0]} to {flat[-1]}." if len(flat) == 2 else f"Drew a line through {len(flat)} points."
    if verb == "hover":
        x, y, how = _target(rest)
        if not _act([{"do": "move", "x": x, "y": y}]):
            raise RuntimeError("Righthand.app is not running, and moving the pointer needs it")
        return f"The pointer is on {rest}{how}."
    if verb in OVERLAY_VERBS:
        return _mark(verb, rest)
    special = {"tripleclick": {"count": 3}, "triple-click": {"count": 3}}
    for mod, names in (("shift", ("shift",)), ("cmd", ("cmd", "command")), ("option", ("opt", "option", "alt")), ("ctrl", ("ctrl", "control"))):
        for n in names:
            special[f"{n}click"] = special[f"{n}-click"] = {"mods": mod}
    if verb in special:
        x, y, how = _target(rest)
        _called(FOUND["label"], rest)
        if not _act([{"do": "click", "x": x, "y": y, **special[verb]}]):
            raise RuntimeError("Righthand.app is not running, and this kind of click needs it")
        return f"{verb.capitalize()}ed {rest}{how}."
    if verb in ("click", "doubleclick", "double-click", "rightclick", "right-click", "tap"):
        bundle = _front().get("bundle", "")
        if bundle in JS_BROWSERS and _scripts_ok(bundle) and verb in ("click", "tap") and not re.match(r"@?\s*\d", rest):
            try:
                hit = _web_click(bundle, rest)
                if hit:
                    return hit
            except NotNamed:
                raise
            except Exception as e:  # noqa: BLE001
                core.log(f"gui: page click failed ({e}); trying the window's own controls")
        x, y, how = _target(rest, page=verb not in ("click", "tap"))
        _called(FOUND["label"], rest)
        before = ""
        if verb.startswith("double") and bundle not in JS_BROWSERS:
            try:
                before = str(json.loads(_hands("/state", timeout=5)[0]).get("now") or "")
            except (HandsDown, RuntimeError, ValueError):
                pass
        if not _act([{"do": "click", "x": x, "y": y, "double": verb.startswith("double"), "right": verb.startswith("right")}]):
            px, py = _point(x, y)
            _peek(["click", "--at", f"{px},{py}", "--global", "--foreground"])
        if before:  # it opens something: what comes next is meant for that ("go into Alpha and back" went back too early)
            try:
                _hands("/state", {"since": before, "wait": 0.6}, timeout=5)
            except (HandsDown, RuntimeError):
                pass
        return f"Clicked {rest}{how}."
    if verb in ("type", "write"):
        text = rest[1:-1] if len(rest) > 1 and rest[0] == rest[-1] and rest[0] in "\"'" else rest
        _type(text.replace("\\n", "\n"))
        return f"Typed {len(text)} characters."
    if verb in ("key", "press", "hotkey"):
        if re.search(r"cmd\+(?:shift\+)?[tn]\b", rest.lower().replace("command", "cmd")):
            NEW_TAB["at"] = time.time()
        done = _undone() if re.fullmatch(r"(?:cmd|command)\+z", rest.lower()) else ""
        if done:
            return done
        return _keys(rest.lower().replace("command", "cmd"))
    if verb == "scroll":
        parts = rest.lower().split()
        return _scroll(parts[0] if parts else "down", int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 5)
    if verb in ("go", "goto", "visit", "browse") and rest[:1] in ("/", "~"):
        verb = "open"  # a folder or file, not a web address
    if verb in ("go", "goto", "visit", "browse"):
        url = rest if re.match(r"https?://", rest) else "https://" + rest
        _yield()
        _go(url)
        OPENED["at"] = time.time()
        return f"Went to {url}."
    if verb in ("open", "launch", "switch") and rest[:1] in ("/", "~"):  # a folder or file, by path
        path = Path(rest).expanduser()
        if not path.exists():
            raise RuntimeError(f"there is no {path}")
        _yield()
        subprocess.run(["/usr/bin/open", str(path)], capture_output=True, text=True, timeout=20, check=True)
        time.sleep(0.25)
        return f"Opened {path}."
    if verb in ("open", "launch", "switch"):
        mac = sys.modules.get("righthand_tools_mac")
        if mac is not None:
            try:
                rest = mac.resolve_app(rest)  # "T three code" -> "T3 Code (Nightly)"; raises with the nearest names
            except RuntimeError:
                if _front().get("bundle") != "com.apple.finder":
                    raise
                els = json.loads(_hands("/elements", {"app": "", "budget": 0.35, "words": sorted(set(_words(rest))), "exact": rest})[0])["elements"]
                hit = next((e for e in els if e["label"].strip().lower() == rest.strip().lower()), None)
                if not hit:
                    raise
                _act([{"do": "click", "x": hit["x"], "y": hit["y"], "double": True}])  # a folder or file that is there to see
                return f"Opened {hit['label']}."
        _yield()
        subprocess.run(["/usr/bin/open", "-a", rest], capture_output=True, text=True, timeout=20, check=True)
        for _ in range(20):  # until it is in front (at most 2 s)
            try:
                if json.loads(_hands("/state", timeout=3)[0]).get("app", "").lower() == rest.lower():
                    break
            except (HandsDown, RuntimeError):
                break
            time.sleep(0.1)
        return f"Opened {rest}."
    if verb == "menu":
        # an item may be named by its beginning, but not one that sends or deletes: that has to be written in full
        _hands("/menu", {"app": "", "path": rest, "in_full": RISKY_WORDS.pattern, **_guest()}, timeout=45)
        if re.search(r"\bnew\b", rest, re.I):
            NEW_TAB["at"] = time.time()
        return f"Chose {rest}."
    if verb == "wait":
        time.sleep(max(0.1, min(float(rest or 1), 10)))
        return "Waited."
    raise ValueError(f"unknown step '{verb}'. Steps start with: click, doubleclick, rightclick, shift-click, cmd-click, drag, "
                     "hover, point, type, key, scroll, open, go, menu, wait")


@tool(group="gui", action=True, name="ui", description=(
    "Work the Mac like a person: do one or more steps in a row, then get back what is in front. Steps (strings): "
    "'click <name of a control or a few words describing it>' (or 'click @x,y' with 0-1000 screenshot positions), "
    "'doubleclick ...', 'rightclick ...', 'type <text>', 'key <return | cmd+n | escape ...>', 'scroll down', "
    "'open <App name>', 'go <web address>', 'menu File > New', 'wait 1'. Put every step you can foresee in one call. "
    "If these steps obviously finish what he asked, also give `say`: the one short sentence to tell him."),
    params={"do": {"type": "array", "items": {"type": "string"}, "description": "The steps, in order (at most 8)"},
            "say": {"type": "string", "description": "Optional. Final reply if the steps complete the request; then you are not asked again."}},
    required=["do"])
def ui(do: list | str, say: str = "") -> str:
    _ready()
    steps = [do] if isinstance(do, str) else [str(s) for s in do][:8]
    done: list[str] = []
    for i, step in enumerate(steps):
        try:
            done.append(_step(step))
        except subprocess.CalledProcessError as e:
            return f"error: step {i + 1} ({step}) failed: {(e.stderr or '').strip()[:200] or e}. Done before it: {' '.join(done) or 'nothing'}"
        except Exception as e:  # noqa: BLE001
            return f"error: step {i + 1} ({step}) failed: {e}. Done before it: {' '.join(done) or 'nothing'}"
        if i < len(steps) - 1:
            time.sleep(0.08)
    if str(say or "").strip():  # the model has already said what to tell him: nothing more to look at
        core.log(f"ui: steps {[round(x * 1000) for x in TIMES]} ms")
        TIMES.clear()
        LAST["key"] = None
        return " ".join(done)
    time.sleep(SETTLE_S)
    t = time.time()
    out = " ".join(done) + " " + _observe()
    core.log(f"ui: steps {[round(x * 1000) for x in TIMES]} ms, look {round((time.time() - t) * 1000)} ms")
    TIMES.clear()
    return out


@tool(group="internal", description="Run one step (the island's streamed action lines).", params={"step": {"type": "string"}})
def ui_step(step: str) -> str:
    try:
        _ready()
        return _step(step)
    except subprocess.CalledProcessError as e:
        return f"error: {(e.stderr or '').strip()[:200] or e}"
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"


@tool(group="internal", description="What is in front after the island's action lines.",
      params={"settle": {"type": "number"}, "brief": {"type": "boolean"}})
def ui_after(settle: float = SETTLE_S, brief: bool = False) -> str:
    """Windows take a moment to react. Rather than always waiting for the slowest, look after a short pause and
    look once more only if nothing appears to have changed."""
    t = time.time()
    if DREW["n"] and RECT.get("canvas") and CANVAS.get("rect"):
        # what was drawn has no name to read: a picture of the drawing area, in which positions are the same @x,y
        DREW["n"] = 0
        _note_drawn()
        _put_pens_back()
        time.sleep(0.12)
        shot = _capture(rect=CANVAS["rect"], max_pixels=420_000)
        core.log(f"look after drawing: {round((time.time() - t) * 1000)} ms (a picture of the canvas)")
        return ("The canvas now, in the screenshot (same @x,y). If something he asked for is still missing, reply with the next five or six shapes, "
                "again without working out the rest. If all of it is there, say so in one short line and draw nothing: never draw again what is already there, "
                f"and leave small flaws.\n[[image:{shot}]]")
    _page_loaded(_front().get("bundle", ""))
    before = LAST.get("state")
    if before and float(settle) <= SETTLE_S:
        out = _observe(since=before, brief=brief)  # Righthand.app waits until the window has reacted (at most 0.15 s), then reads it
    else:
        time.sleep(float(settle))
        out = _observe(brief=brief)
    if before and out == before:
        # Nothing about the window has changed, so what did is in it: a sum on the Calculator, a counter. If it says little, that
        # is told at once. (It was asked for with a tool, which took another round of the model: 0.9 of 3.4 s.)
        try:
            says = (json.loads(_hands("/text", {}, timeout=3)[0]).get("text") or "").strip()
            if 0 < len(says) <= 300:
                out += f"\nThe window says: {says}"
        except (HandsDown, RuntimeError, ValueError):
            pass
    if DROPPED:
        what, to = DROPPED["what"], DROPPED["to"]
        DROPPED.clear()
        time.sleep(0.5)
        out += (f"\nYou let go of {what} over {to}. Look at the screenshot to see whether that did anything. A file or folder that is still where it was did NOT move: "
                "say so, and do not try the same drag again. Large files and folders go to the Trash with storage_trash.")
        try:
            out += f"\n[[image:{_capture()}]]"
        except Exception as e:  # noqa: BLE001
            core.log(f"gui: no picture after dragging ({e})")
    core.log(f"look after acting: {round((time.time() - t) * 1000)} ms, {len(out)} chars (of which waiting for the app to react: {LAST.get('waited_ms')} ms)")
    return out


@tool(group="internal", description="One line on what is in front, as JSON: {now, bundle}; with `since`, once it differs from that or after `wait` seconds.",
      params={"since": {"type": "string"}, "wait": {"type": "number"}})
def gui_now(since: str = "", wait: float = 0) -> str:
    try:
        d = json.loads(_hands("/state", {"since": since, "wait": wait} if since else None, timeout=5)[0])
    except (HandsDown, RuntimeError, ValueError):
        return "{}"
    return json.dumps({"now": d.get("now") or "", "bundle": d.get("bundle") or ""})


@tool(group="internal", description="The app in front, as JSON: {app, bundle}.")
def gui_front() -> str:
    return json.dumps(_front())


@tool(group="internal", description="The words of the macOS permission dialog in front, or nothing.")
def gui_dialog() -> str:
    try:
        return _dialog()
    except Exception:  # noqa: BLE001
        return ""


@tool(group="internal", description="Whether something was drawn or dropped that has not been looked at yet.")
def gui_drew() -> str:
    return "yes" if DROPPED or (DREW["n"] and RECT.get("canvas")) else ""


@tool(group="internal", description="The request in which something was drawn is over, perhaps because he stopped it.")
def gui_drawn() -> str:
    if DREW["n"] or PENS:
        DREW["n"] = 0
        _note_drawn()
        _put_pens_back()
    return ""


@tool(group="internal", description="Whether a step draws one shape on the drawing area in front: these can be drawn while the next are written.",
      params={"step": {"type": "string"}})
def gui_shape(step: str) -> str:
    verb, _, rest = step.strip().partition(" ")
    return "yes" if verb.lower() == "draw" and RECT.get("canvas") and DRAW.match(rest.strip()) else ""


@tool(group="internal", description="Why a step should be reviewed by him first, or nothing.",
      params={"step": {"type": "string"}, "strict": {"type": "boolean"}})
def gui_risky(step: str, strict: bool = False) -> str:
    try:
        return risky(step, strict)
    except Exception:  # noqa: BLE001
        return "It could not be told what this step does." if strict else ""


@tool(group="internal", description="What is in front right now (for the island's first message).")
def gui_observe() -> str:
    return _observe(force_full=True)


@tool(group="gui", description=(
    "List every button, field and text of an app's window with its position ('role \"label\" at x,y'). Rarely needed: "
    "you are already told what is in front, and action lines find controls by name."),
    params={"app": {"type": "string", "description": "App name (optional, default frontmost)"}})
def gui_see(app: str = "") -> str:
    try:
        return _elements_text(app)
    except HandsDown:
        pass  # Righthand.app is not running: Peekaboo below
    out = _peek(["see", *_app(app), "--no-screenshot", "--tree", "--max-elements", "400"], timeout=30)
    d = out["data"]
    els = [e for e in d.get("ui_elements", []) if e.get("is_actionable") or e.get("is_value_settable")]
    els.sort(key=lambda e: ((e.get("bounds") or {}).get("y", 0) // 20, (e.get("bounds") or {}).get("x", 0)))
    head = f"{d.get('application_name', app or 'frontmost app')} - window: {_short(d.get('window_title'), 80) or '(none)'}"
    lines = []
    for e in els:
        label = _short(e.get("label") or e.get("title") or e.get("description"))
        value = _short(e.get("value"), 40)
        extra = f" = \"{value}\"" if value and value != label else ""
        off = "" if e.get("is_enabled", True) else " (disabled)"
        lines.append(f"{e['id']} {e.get('role', '?')} \"{label}\"{extra}{off}")
    text = head + "\n" + ("\n".join(lines) or "(no actionable elements found)")
    if d.get("truncation", {}).get("max_element_count_reached"):
        text += "\n(element list truncated)"
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n…(truncated)"


@tool(group="gui", description=(
    "Take a screenshot of the whole screen, to see things the text description of a window does not give (pictures, "
    "layout, colours). Positions in it are x,y from 0 to 1000 (0,0 = top-left corner)."))
def gui_look() -> str:
    _settled()
    if RECT.get("canvas") and CANVAS.get("client") and _front().get("bundle") in JS_BROWSERS:
        # a drawing page: a picture of the drawing area alone, so that positions stay the ones it already uses
        try:
            DREW["n"] = 0
            shot = _capture(rect=_canvas_rect(), max_pixels=420_000)
            return ("The drawing area as it is now (positions in it are the same @x,y: @0,0 its top-left corner, "
                    f"@1000,1000 its bottom-right).\n[[image:{shot}]]")
        except Exception as e:  # noqa: BLE001
            core.log(f"gui: no picture of the canvas ({e}); the whole screen instead")
    shot = _capture()
    RECT["shown"], RECT["canvas"] = RECT["last"], False
    return f"Screenshot of the screen as it is now (positions run 0-1000 from the top-left).\n[[image:{shot}]]"


@tool(group="gui", description="Read the text visible in the front window (a document, a list, a dialog), as plain text.")
def gui_read() -> str:
    _settled()
    bundle = _front().get("bundle", "")
    if bundle in JS_BROWSERS and _scripts_ok(bundle):
        try:
            js = "(() => {" + JS_LIB + "return document.title + '\\n' + pageText(document.querySelector('main, article, [role=main]') || document.body, 6000); })()"
            return NO_VAULTS if _vault_page() else _web_js(bundle, js)
        except Exception as e:  # noqa: BLE001
            core.log(f"gui: could not read the page ({e})")
    d = json.loads(_hands("/text", {})[0])
    return f"{d.get('app')}:\n{d.get('text') or '(no readable text; use gui_look)'}"

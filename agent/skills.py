# righthand: platform=darwin role=hub
"""Skills: small JSON files that become tools (group "skills", name skill_<name>).

Built-ins live in agent/skills/*.json, your own in ~/.config/righthand/skills/*.json (same name = yours wins).
Fields: name, description, params ({arg: JSON-schema property}), required, action (true if it changes anything),
and exactly one of:
  applescript  source using `on run argv`; params arrive as argv in params order (never pasted into the source)
  jxa          JavaScript for Automation using `function run(argv)`, same argv rule
  shell        zsh source; params are env vars RIGHTHAND_<NAME> (upper-case)
  shortcut     name of an Apple Shortcut; the "input" param (if any) is passed as its input
A script may be a string or a list of lines. Script bodies are re-read from disk on every call, so editing a
skill's script takes effect at once; adding a skill or changing its params needs the agent to reload tools.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import core
from core import TOOLS, call_tool, log, notice, tool

BUILTIN_DIR = Path(__file__).resolve().parent / "skills"
USER_DIR = Path.home() / ".config" / "righthand" / "skills"
KINDS = ("applescript", "jxa", "shell", "shortcut")
TIMEOUT = 30
SCRIPT_TIMEOUT = 10        # AppleScript / JXA: an app that has not answered by then is waiting on a permission dialog
BLOCKED: dict[str, float] = {}  # skill name -> until when it is not retried (it just hung)
HANDS_URL = "http://127.0.0.1:8756"


def _via_righthand(language: str, src: str, argv: list[str], limit: float = SCRIPT_TIMEOUT
               ) -> tuple[int, str, str, bool] | None:
    """Run a script as a child of Righthand.app, so that macOS asks about "Righthand" and remembers the answer for it. None
    if the app is not running (then the script is run from here)."""
    import urllib.error
    import urllib.request
    try:
        token = (Path.home() / ".config" / "righthand" / "hands-token").read_text().strip()
        req = urllib.request.Request(HANDS_URL + "/osascript", data=json.dumps(
            {"language": language, "source": src, "args": argv, "timeout": limit}).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=limit + 5) as r:
            d = json.load(r)
        return int(d.get("code", 1)), d.get("out", ""), d.get("err", ""), bool(d.get("timed_out"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


DIALOG_WAIT = 90  # how long a script waits for him to answer macOS's "Righthand wants to control ..." question


def _run_or_wait_for_him(language: str, src: str, argv: list[str], limit: float) -> tuple[int, str, str, bool] | None:
    """Run the script. If macOS answers it with a permission dialog, say so on the island, in the dialog's own
    words, and keep THIS run waiting for his answer: starting it again would do the thing twice once he allows."""
    import threading
    box: list = []
    t = threading.Thread(target=lambda: box.append(_via_righthand(language, src, argv, DIALOG_WAIT)), daemon=True)
    t.start()
    t.join(2.5)
    if not t.is_alive():
        return box[0] if box else None
    asked = call_tool("gui_dialog", {}) if "gui_dialog" in TOOLS else ""
    if asked and not asked.startswith("error"):
        notice(f"macOS is asking: {asked[:260]} Click Allow and this continues by itself.")
        t.join(DIALOG_WAIT)
        if t.is_alive():
            return 1, "", "macOS's question has not been answered yet", True
        return box[0] if box else None
    t.join(max(0.1, limit - 2.5))
    if t.is_alive():
        return 1, "", "", True
    return box[0] if box else None


MAX_OUT = 5000
WORKED = core.CONFIG_DIR / "scripts-that-worked.json"  # so he has answered macOS's question about their apps


def _worked() -> list[str]:
    try:
        return list(json.loads(WORKED.read_text()))
    except (OSError, ValueError, TypeError):
        return []


def _load(path: Path) -> dict:
    spec = json.loads(path.read_text())
    name = spec.get("name") or path.stem
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ValueError(f"bad skill name {name!r} (use lower-case letters, digits, _)")
    kinds = [k for k in KINDS if k in spec]
    if len(kinds) != 1:
        raise ValueError(f"needs exactly one of {', '.join(KINDS)}, found {kinds or 'none'}")
    if not spec.get("description"):
        raise ValueError("missing description")
    spec["name"] = name
    spec["_kind"] = kinds[0]
    spec.setdefault("params", {})
    spec.setdefault("required", [])
    return spec


def _source(spec: dict) -> str:
    v = spec[spec["_kind"]]
    return "\n".join(v) if isinstance(v, list) else str(v)


def _hint(msg: str) -> str:
    if "-1743" in msg or "not authorized" in msg.lower():
        return msg + " (macOS blocked it: allow Righthand under System Settings > Privacy & Security > Automation.)"
    if "-1712" in msg or "timed out" in msg.lower():
        return msg + (" (macOS is probably asking whether Righthand may control that app: click Allow and ask "
                      "again. For now do it with action lines instead, or say so.)")
    return msg


def _run_skill(path: Path, args: dict) -> str:
    spec = _load(path)  # re-read: script edits apply immediately
    names = list(spec["params"])
    missing = [r for r in spec["required"] if args.get(r) in (None, "")]
    if missing:
        raise ValueError(f"missing required: {', '.join(missing)}")
    vals = {n: ("" if args.get(n) is None else (str(args[n]).lower() if isinstance(args[n], bool) else str(args[n])))
            for n in names}
    kind, src = spec["_kind"], _source(spec)
    stdin = None
    if kind == "applescript":
        cmd, stdin = ["/usr/bin/osascript", "-", *vals.values()], src
    elif kind == "jxa":
        cmd, stdin = ["/usr/bin/osascript", "-l", "JavaScript", "-", *vals.values()], src
    elif kind == "shell":
        cmd = ["/bin/zsh", "-c", src]
    else:
        cmd, stdin = ["/usr/bin/shortcuts", "run", spec["shortcut"]], vals.get("input") or None
        if stdin:
            cmd += ["-i", "-"]
    import time
    if kind in ("applescript", "jxa"):
        # Always as a child of Righthand.app while it is running, never from here first. A script sent from this
        # service makes macOS ask about "python3.12" instead, and while that dialog waits, nothing reaches the
        # app, not even from Righthand, which he has already allowed.
        # A skill that just hung is probably waiting on a dialog: it is tried again, but only briefly.
        if getattr(core._run_state, "alone", False) and spec["name"] not in _worked():
            raise RuntimeError(f"not read: macOS may first have to ask whether Righthand may use that app, and nobody is there to answer. Ask Righthand for it once ({spec['name']}).")
        limit = 2 if BLOCKED.get(spec["name"], 0) > time.time() else SCRIPT_TIMEOUT
        r = _run_or_wait_for_him("JavaScript" if kind == "jxa" else "AppleScript", src, list(vals.values()), limit)
        if r is not None:
            code, out, err, timed_out = r
            if timed_out:
                BLOCKED[spec["name"]] = time.time() + 120  # until he has had time to answer the dialog
                raise RuntimeError(_hint(f"skill {spec['name']} timed out after {limit} s"))
            BLOCKED.pop(spec["name"], None)
            if code != 0:
                raise RuntimeError(_hint((err or out).strip()[:400] or f"exit {code}"))
            if spec["name"] not in _worked():
                WORKED.write_text(json.dumps([*_worked(), spec["name"]]))
            out = (out or err).strip()
            return (out if len(out) <= MAX_OUT else out[:MAX_OUT] + "\n…(truncated)") or f"Done: {spec['name']}."
    env = {**os.environ, **{f"RIGHTHAND_{n.upper()}": v for n, v in vals.items()}}
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, input=stdin, env=env)
    except subprocess.TimeoutExpired:
        raise RuntimeError(_hint(f"skill {spec['name']} timed out after {TIMEOUT} s")) from None
    if p.returncode != 0:
        raise RuntimeError(_hint((p.stderr or p.stdout).strip()[:400] or f"exit {p.returncode}"))
    out = (p.stdout or p.stderr).strip()  # osascript prints JXA return values on stderr
    out = out if len(out) <= MAX_OUT else out[:MAX_OUT] + "\n…(truncated)"
    return out or f"Done: {spec['name']}."


def _register(path: Path, spec: dict) -> None:
    def fn(_path=path, **args) -> str:
        return _run_skill(_path, args)

    tool(group="skills", name=f"skill_{spec['name']}", description=spec["description"], params=spec["params"],
         required=spec["required"], action=bool(spec.get("action", False)), own=path.parent == BUILTIN_DIR)(fn)


def scan() -> int:
    found: dict[str, tuple[Path, dict]] = {}
    for d in (BUILTIN_DIR, USER_DIR):  # user dir last: same name wins
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            try:
                spec = _load(f)
            except Exception as e:  # noqa: BLE001
                log(f"skill {f} skipped: {e}")
                continue
            found[spec["name"]] = (f, spec)
    for path, spec in found.values():
        _register(path, spec)
    return len(found)


scan()

# righthand: platform=darwin
"""Things the assistant can do on this Mac. Tools with action=True are only offered when the caller allows actions."""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from core import tool


def _run(cmd: list[str], timeout: int = 30, stdin: str | None = None) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:300] or f"exit {p.returncode}")
    return p.stdout.strip()


APP_DIRS = ["/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
            str(Path.home() / "Applications"), "/System/Library/CoreServices/Applications", "/System/Library/CoreServices"]
NUMBER_WORDS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
                "eight": "8", "nine": "9", "ten": "10"}
APP_ALIASES = {"vscode": "visualstudiocode", "vs": "visualstudiocode", "word": "microsoftword", "excel": "microsoftexcel",
               "powerpoint": "microsoftpowerpoint", "outlook": "microsoftoutlook", "teams": "microsoftteams",
               "settings": "systemsettings", "preferences": "systemsettings", "terminal": "terminal", "imessage": "messages"}
_apps: dict = {"at": 0.0, "names": []}


def installed_apps() -> list[str]:
    """Names of the apps on this Mac (rescanned at most once a minute)."""
    if time.time() - _apps["at"] > 60:
        names = set()
        for d in APP_DIRS:
            try:
                names.update(f[:-4] for f in os.listdir(d) if f.endswith(".app"))
            except OSError:
                pass
        _apps.update(at=time.time(), names=sorted(names))
    return _apps["names"]


def _squash(name: str) -> str:
    """A name as it sounds: lower case, number words as digits, nothing but letters and digits."""
    words = re.findall(r"[a-z0-9\u0600-\u06ff]+", name.lower())
    return "".join(NUMBER_WORDS.get(w, w) for w in words)


def resolve_app(name: str) -> str:
    """The app he means, by its real name. He says "T three code" (dictation) or "T3 Code" for an app called
    "T3 Code (Nightly)"; `open -a` only takes the exact name, and a model left to guess spellings goes round in
    circles. Raises with the nearest names when nothing fits."""
    import difflib
    name = name.strip().strip("\"'").removesuffix(".app")
    apps = installed_apps()
    exact = next((a for a in apps if a.lower() == name.lower()), None)
    if exact:
        return exact
    want = _squash(name)
    if not want:
        raise RuntimeError("no app name given")
    want = APP_ALIASES.get(want, want)
    base = {a: _squash(re.sub(r"\s*\([^)]*\)", "", a)) for a in apps}   # without "(Nightly)", "(Beta)"...
    full = {a: _squash(a) for a in apps}
    for test in (lambda a: full[a] == want, lambda a: base[a] == want,
                 lambda a: base[a].startswith(want) and len(want) >= 3, lambda a: want.startswith(base[a]) and len(base[a]) >= 4):
        hits = [a for a in apps if test(a)]
        if hits:
            return min(hits, key=len)
    # a word (or run of words) of the name: "chrome" for Google Chrome, "studio code" for Visual Studio Code
    def parts(a: str) -> set[str]:
        ws = [NUMBER_WORDS.get(w, w) for w in re.findall(r"[a-z0-9\u0600-\u06ff]+", re.sub(r"\s*\([^)]*\)", "", a).lower())]
        return {"".join(ws[i:j]) for i in range(len(ws)) for j in range(i + 1, len(ws) + 1)}
    hits = [a for a in apps if len(want) >= 4 and want in parts(a)]
    if len(hits) == 1:
        return hits[0]
    if not hits:  # a slip of the tongue or of the keys: the one name that is clearly closest
        scored = sorted(((difflib.SequenceMatcher(None, want, base[a]).ratio(), a) for a in apps), reverse=True)[:3]
        if scored and scored[0][0] >= 0.84 and (len(scored) < 2 or scored[0][0] - scored[1][0] >= 0.06):
            return scored[0][1]
        hits = [a for r, a in scored if r >= 0.6]
    raise RuntimeError(f"no app called {name!r} on this Mac" + (f". Nearest: {', '.join(hits)}" if hits else "")
                       + ". Do not try other spellings: ask him which app he means")


@tool(group="mac", action=True, description="Open (or bring to the front) an application by name, e.g. 'Notes', 'Xcode', 'Brave Browser'.",
      params={"name": {"type": "string", "description": "Application name"}}, required=["name"])
def mac_open_app(name: str) -> str:
    app = resolve_app(name)
    _run(["/usr/bin/open", "-a", app])
    return f"Opened {app}."


@tool(group="mac", action=True, description="Open a web page (http/https URL) in the default browser.",
      params={"url": {"type": "string", "description": "Full URL starting with http:// or https://"}}, required=["url"])
def mac_open_url(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        raise ValueError("only http(s) URLs")
    _run(["/usr/bin/open", url])
    return f"Opened {url}."


@tool(group="mac", description=(
    "List the user's Apple Shortcuts by name. Shortcuts are how to control things beyond the built-in tools "
    "(smart home, reminders, timers, focus modes, messages...). Check this before saying something cannot be done."))
def mac_list_shortcuts() -> str:
    return _run(["/usr/bin/shortcuts", "list"]) or "No shortcuts."


@tool(group="mac", action=True, description="Run one of the user's Apple Shortcuts by its exact name, optionally passing it text input.",
      params={"name": {"type": "string", "description": "Exact shortcut name from mac_list_shortcuts"},
              "input": {"type": "string", "description": "Optional text to pass to the shortcut"}}, required=["name"])
def mac_run_shortcut(name: str, input: str = "") -> str:
    cmd = ["/usr/bin/shortcuts", "run", name]
    out = _run(cmd + ["-i", "-"], timeout=120, stdin=input) if input else _run(cmd, timeout=120)
    return out or f"Ran shortcut {name}."


@tool(group="mac", description="Find files on this Mac by name or content (Spotlight). Returns up to 15 paths.",
      params={"query": {"type": "string", "description": "File name or words to look for"}}, required=["query"])
def mac_find_files(query: str) -> str:
    out = _run(["/usr/bin/mdfind", "-onlyin", "/Users", query], timeout=20)
    return "\n".join(out.splitlines()[:15]) or "No files found."


@tool(group="mac", action=True, description="Set the Mac's output volume, 0 (mute) to 100.",
      params={"percent": {"type": "integer", "description": "0-100"}}, required=["percent"])
def mac_set_volume(percent: int) -> str:
    v = max(0, min(100, int(percent)))
    _run(["/usr/bin/osascript", "-e", f"set volume output volume {v}"])
    return f"Volume set to {v}%."


@tool(group="mac", description="Read the text currently on the clipboard (e.g. 'summarise what I copied').")
def mac_clipboard() -> str:
    return _run(["/usr/bin/pbpaste"])[:5000] or "(clipboard is empty or not text)"

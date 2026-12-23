#!/usr/bin/python3
"""righthand doctor: is everything Righthand needs there and answering? Says what is wrong and what to do about it.

Changes nothing. What it prints holds no questions, notes or names of yours, so it can go into a bug report as it is.
Works with the Python 3.9 that comes with Apple's command line tools. Ends with 1 when something is wrong.
"""
import importlib.util
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parent.parent
AGENTS = HOME / "Library" / "LaunchAgents"
LOGS = HOME / "Library" / "Logs" / "righthand"
APP = HOME / "Applications" / "Righthand.app"
DOMAIN = f"gui/{os.getuid()}"
SERVICES = {"app.righthand.speech": ("speech", 8752, "/status", "speech.log"), "app.righthand.agent": ("assistant", 8753, "/status", "agent.log"),
            "app.righthand.llm": ("language model", 8750, "/status", "llm.log"),
            "app.righthand.assistant": ("paid model's adapter", 8757, "/health", "assistant.log")}
wrong = 0


def say(ok, what: str, more: str = "", do: str = "") -> None:
    """ok: True, False, or None for something worth knowing that is not a fault."""
    global wrong
    wrong += ok is False
    print(f"  {'ok ' if ok else ' - ' if ok is None else 'BAD'}  {what}" + (f": {more}" if more else ""))
    if do and not ok:
        print(f"         -> {do}")


def get(port: int, path: str, timeout: float = 5):
    """What answers there: a dict (empty when it is not JSON), or None when nothing does."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError:
        return {}
    except ValueError:
        return {}
    except OSError:
        return None


def run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def owner_of(port: int) -> str:
    pid = (run("/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t").split() or [""])[0]
    return pid


def script(name: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def last_error(log: str) -> str:
    """The kind of the last error in a service's log, without what it was about (that may be private)."""
    try:
        with open(LOGS / log, "rb") as f:
            f.seek(max(0, (LOGS / log).stat().st_size - 40000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    kinds = re.findall(r"^(\w+(?:\.\w+)*(?:Error|Exception|Exit)\b)", text, re.M)
    return kinds[-1] if kinds else ""


def main() -> int:
    env = script("services").machine_env()
    print(f"\nRighthand {run('git', '-C', str(REPO), 'rev-parse', '--short', 'HEAD').strip() or '(no version)'}, "
          f"macOS {platform.mac_ver()[0]}, {run('sysctl', '-n', 'machdep.cpu.brand_string').strip()}, "
          f"{int(run('sysctl', '-n', 'hw.memsize').strip() or 0) // 2**30} GB")

    print("\nThe app")
    say(APP.exists(), "installed", do="run ./install.sh")
    hands = get(8756, "/status")  # refuses without its secret, which is still an answer
    say(hands is not None, "running", do="open Righthand from the Applications folder in your home folder")
    if hands is not None:
        try:
            req = urllib.request.Request("http://127.0.0.1:8756/status", headers={"Authorization": "Bearer " + (HOME / ".config/righthand/hands-token").read_text().strip()})
            with urllib.request.urlopen(req, timeout=5) as r:
                can = json.load(r)
        except (OSError, ValueError):
            can = {}
        for key, name in (("microphone", "Microphone"), ("accessibility", "Accessibility"), ("screen", "Screen Recording"),
                          ("sound", "System Audio Recording (the other side of calls)")):
            if key in can:
                say(bool(can[key]), f"allowed: {name}", do="menu bar icon > Finish Setting Up")

    print("\nServices")
    for label, (name, port, path, log) in SERVICES.items():
        plist = AGENTS / f"{label}.plist"
        if not plist.exists():
            if label == "app.righthand.assistant":
                if not env.get("RIGHTHAND_ASSISTANT_VIA"):
                    continue
            say(False, name, "not set up", "run ./install.sh")
            continue
        try:
            port = int(plistlib.loads(plist.read_bytes()).get("EnvironmentVariables", {}).get("RIGHTHAND_ASSISTANT_PORT", port)) if label.endswith("assistant") else port
        except (ValueError, plistlib.InvalidFileException):
            pass
        job = run("launchctl", "print", f"{DOMAIN}/{label}")
        pid = re.search(r"^\s*pid = (\d+)", job, re.M)
        heard = get(port, path)
        if heard is not None:
            holder = owner_of(port)
            if not job:
                say(False, name, "answering, but not under launchd: nothing brings it back after a crash", f"launchctl bootstrap {DOMAIN} {plist}")
            elif pid and holder and holder != pid.group(1):
                say(False, name, f"another program holds its port, {port}", f"see which: lsof -nP -iTCP:{port}")
            else:
                say(True, name, "loading its models" if heard.get("ready") is False else "")
            continue
        error = last_error(log)
        if not job:
            say(False, name, "not loaded", f"launchctl bootstrap {DOMAIN} {plist}")
        elif pid and str(REPO).startswith("/Volumes/"):
            say(False, name, "started, and not answering",
                "Righthand is on an external drive: while macOS waits for an answer to a permission question, programs on such a "
                f"drive hang as they start. Answer any question on screen, then: launchctl kickstart -k {DOMAIN}/{label}")
        else:
            say(False, name, ("started, and not answering" if pid else "keeps ending") + (f" (last error: {error})" if error else ""),
                f"see ~/Library/Logs/righthand/{log}, then: launchctl kickstart -k {DOMAIN}/{label}")

    print("\nThe model")
    try:
        s = script("model").status()
        local = {"custom": "set up by hand", "none": "none on this Mac"}.get(s["local"]) or s["models"][s["local"]]["name"]
        have = s["models"].get(s["local"], {}).get("downloaded", True)
        say(have, f"on this Mac: {local}", "" if have else "not downloaded", "Settings > Model, or ./install.sh")
        who = {"claude-code": "claude", "codex": "codex"}.get(s["assistant"])
        if who:
            t = s["tools"][who]
            say(bool(t["path"] and t["signedIn"]), f"Ask Righthand: {'Claude Code' if who == 'claude' else 'Codex'}",
                "" if t["signedIn"] else "not signed in" if t["path"] else "not installed", "in Terminal: " + ("claude, then /login" if who == "claude" else "codex login"))
        elif s["assistant"] == "anthropic-key":
            say(s["key"], "Ask Righthand: Claude with an API key", "" if s["key"] else "no key stored", "Settings > Model")
    except Exception as e:  # noqa: BLE001
        say(False, "could not be looked at", type(e).__name__, "run ./install.sh")

    print("\nThis Mac")
    free = shutil.disk_usage(HOME).free // 10**9
    say(free >= 10, f"{free} GB free", do="meetings and models need room: Settings > Meetings can delete old recordings")
    conf = HOME / ".config" / "righthand"
    if conf.exists() and conf.stat().st_mode & 0o077:  # closed, the folder keeps everything in it private
        say(False, "Righthand's settings can be read by other accounts on this Mac", do="chmod 700 ~/.config/righthand")
    print("\nAll is well.\n" if not wrong else f"\n{wrong} thing{'s' if wrong > 1 else ''} to look at.\n")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())

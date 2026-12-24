# righthand: platform=darwin role=hub
"""What Righthand is connected to, for the Connections section of Settings: GitHub, note folders, the web, what the meeting
copilot may read, whether the profile is filled in, and browsers that have page scripts switched off.
Everything here can be done from the app; nobody should need a terminal or a config file for it."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import core

GH_PATHS = ["/opt/homebrew/bin/gh", "/usr/local/bin/gh"]
COPILOT_SOURCES = ("github", "meetings", "notes")  # tool groups the meeting copilot may use
LOGIN: dict = {"proc": None, "code": "", "url": "", "error": "", "at": 0.0}
_gh_cache: dict = {"at": 0.0, "account": ""}


def gh_path() -> str:
    return shutil.which("gh") or next((p for p in GH_PATHS if Path(p).exists()), "")


def _github() -> dict:
    gh = gh_path()
    out = {"installed": bool(gh), "connected": False, "account": "", "code": "", "url": "", "error": LOGIN["error"]}
    if not gh:
        return out
    if time.time() - _gh_cache["at"] > 20 or (LOGIN["proc"] is not None and LOGIN["proc"].poll() is not None):
        try:
            p = subprocess.run([gh, "api", "user", "-q", ".login"], capture_output=True, text=True, timeout=12)
            _gh_cache.update(at=time.time(), account=p.stdout.strip() if p.returncode == 0 else "")
        except (OSError, subprocess.SubprocessError):
            _gh_cache.update(at=time.time(), account="")
    out["account"] = str(core.config().get("github_account") or "") or _gh_cache["account"]
    out["signed_in"] = bool(_gh_cache["account"])
    out["connected"] = out["signed_in"] and github_enabled()
    proc = LOGIN["proc"]
    if proc is not None:
        if proc.poll() is None and time.time() - LOGIN["at"] < 900:
            out.update(code=LOGIN["code"], url=LOGIN["url"])  # waiting for him to enter the code on github.com
        else:
            if proc.poll() is None:
                proc.kill()
            LOGIN.update(proc=None, code="", url="")
            _gh_cache["at"] = 0.0
            if out["signed_in"]:  # he asked for the sign-in from Settings and finished it: that is his yes
                core.save_config({"github_enabled": True})
                out["connected"] = True
                reload_tools()  # GitHub's tools come on without restarting anything
    return out


def github_enabled() -> bool:
    """Has he said Righthand may read his GitHub? (Set up before this switch existed: an account named in config.)"""
    cfg = core.config()
    return bool(cfg.get("github_enabled", bool(cfg.get("github_account"))))


def github_off() -> dict:
    """Stop reading GitHub. The Mac's own `gh` sign-in is left alone: other tools use it too."""
    core.save_config({"github_enabled": False})
    for stem in ("github",):
        core.unload_tools(stem)
    _gh_cache["at"] = 0.0
    return {"ok": True}


def github_login() -> dict:
    """Start GitHub's own sign-in for this Mac (`gh auth login`): it gives a one-time code to type in at
    github.com/login/device, and finishes by itself once he has. Righthand only ever reads from GitHub.
    Already signed in (many developers are): pressing Connect is his yes, and nothing more is needed."""
    gh = gh_path()
    if not gh:
        return {"error": "GitHub's command line tool (gh) is not installed"}
    _gh_cache["at"] = 0.0
    if _github()["signed_in"]:
        core.save_config({"github_enabled": True})
        reload_tools()
        return {"connected": True}
    if LOGIN["proc"] is not None and LOGIN["proc"].poll() is None:
        LOGIN["proc"].kill()
    LOGIN.update(code="", url="", error="", at=time.time())
    proc = LOGIN["proc"] = subprocess.Popen(
        [gh, "auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "BROWSER": "/usr/bin/true"})

    def read() -> None:
        seen = ""
        for line in proc.stdout:  # type: ignore[union-attr]
            seen += line
            m = re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b", line)
            if m:
                LOGIN["code"] = m.group(1)
            m = re.search(r"https://github\.com/login/device\S*", line)
            if m:
                LOGIN["url"] = m.group(0)
        if proc.wait() != 0 and LOGIN["proc"] is proc:
            LOGIN["error"] = (seen.strip().splitlines() or ["sign-in did not finish"])[-1][:200]
        _gh_cache["at"] = 0.0

    threading.Thread(target=read, daemon=True).start()
    deadline = time.time() + 8
    while time.time() < deadline and not LOGIN["code"] and proc.poll() is None:
        time.sleep(0.1)
    if not LOGIN["code"]:
        return {"error": LOGIN["error"] or "GitHub did not give a code; try again"}
    return {"code": LOGIN["code"], "url": LOGIN["url"] or "https://github.com/login/device"}


def _count_notes(folder: Path, limit: int = 20000) -> int:
    n = 0
    for _root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        n += sum(1 for f in files if f.endswith(".md"))
        if n >= limit:
            break
    return n


_counts: dict[str, tuple[float, int]] = {}


def _notes() -> dict:
    added = [str(Path(p).expanduser()) for p in (core.config().get("vaults") or [])]
    found: list[str] = []
    for f in [Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json"]:
        try:
            found += [v["path"] for v in json.loads(f.read_text()).get("vaults", {}).values()]
        except (OSError, ValueError, KeyError):
            pass
    folders = []
    for path, source in [(p, "added") for p in added] + [(p, "obsidian") for p in found if p not in added]:
        if not Path(path).is_dir():
            folders.append({"path": path, "source": source, "notes": 0, "missing": True})
            continue
        at, n = _counts.get(path, (0.0, 0))
        if time.time() - at > 120:
            n = _count_notes(Path(path))
            _counts[path] = (time.time(), n)
        folders.append({"path": path, "source": source, "notes": n, "missing": False})
    return {"folders": folders}


def notes_change(add: str = "", remove: str = "") -> dict:
    vaults = [str(Path(p).expanduser()) for p in (core.config().get("vaults") or [])]
    if add:
        path = str(Path(add).expanduser())
        if not Path(path).is_dir():
            return {"error": f"{path} is not a folder"}
        if path not in vaults:
            vaults.append(path)
    if remove:
        vaults = [v for v in vaults if v != str(Path(remove).expanduser())]
    core.save_config({"vaults": vaults})
    if _notes()["folders"]:
        reload_tools()
    else:
        core.unload_tools("notes")  # nothing left to search: do not offer the model a search that finds nothing
    return _notes()


def copilot_sources() -> dict[str, bool]:
    chosen = core.config().get("copilot_sources")
    return {s: (chosen is None or s in chosen) for s in COPILOT_SOURCES}


def copilot_change(sources: dict) -> dict[str, bool]:
    now = copilot_sources()
    now.update({k: bool(v) for k, v in sources.items() if k in COPILOT_SOURCES})
    core.save_config({"copilot_sources": [s for s, on in now.items() if on]})
    return now


def plan_bridge():
    """llm/plan_bridge.py as a module. It knows which Claude Code to run, under which of its sign-ins and with what
    environment; whatever else runs Claude Code for him asks it, so that nothing is ever done on another account."""
    if "righthand_plan_bridge" not in sys.modules:
        spec = importlib.util.spec_from_file_location("righthand_plan_bridge", Path(__file__).resolve().parent.parent / "llm" / "plan_bridge.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["righthand_plan_bridge"] = mod
    return sys.modules["righthand_plan_bridge"]


# Why there is no web lookup with the other models. (A key could do it, but Anthropic bills each search on top, and what
# a lookup costs would be missing from the amount Settings shows: the adapter counts that, in a process of its own.)
NO_WEB = {"": "Looking things up on the web needs Ask Righthand to run on a Claude subscription (Settings > Model).",
          "anthropic-key": "Looking things up on the web is not built for an Anthropic API key yet, only for a Claude subscription.",
          "codex": "Looking things up on the web is not built for ChatGPT yet, only for a Claude subscription."}


def web(assistant: dict | None = None) -> dict:
    """Can questions be looked up on the web (agent/tools/web.py), and does he want that? On until he says otherwise
    where the assistant already runs on his Claude plan: what he asks goes to Anthropic there anyway. Elsewhere it
    cannot be on. assistant: what _assistant() found, to tell whether Claude Code is signed in."""
    via = os.environ.get("RIGHTHAND_ASSISTANT_VIA", "").strip().lower()
    why = "" if via == "claude-code" else NO_WEB.get(via, NO_WEB[""])
    if not why and not Path(plan_bridge().BIN).exists():
        why = "Claude Code was not found on this Mac."
    if not why and assistant and assistant.get("up") and not assistant.get("key", True):
        why = "Claude Code is not signed in on this Mac."
    return {"available": not why, "enabled": bool(core.config().get("web_enabled", via == "claude-code")), "why": why}


def web_change(enabled: bool) -> dict:
    """Turn looking things up on the web on or off; the tool comes and goes at once."""
    core.save_config({"web_enabled": bool(enabled)})
    if enabled:
        reload_tools()
    else:
        core.unload_tools("web")
    return web()


def reload_tools() -> int:
    """Load tool files that were off because their source was not set up (see core.NotConfigured)."""
    before = len(core.TOOLS)
    core.load_tools()
    return len(core.TOOLS) - before


def _assistant() -> dict:
    """What Ask Righthand runs on when it has a model of its own (RIGHTHAND_ASSISTANT_URL): Settings must say where
    his questions and his screen go. Empty when the island uses the same model as everything else."""
    from urllib.parse import urlsplit
    url, scope = core.ASSISTANT_LLM_URL, "assistant"
    if not url:
        # the adapter on this Mac as the model for everything: the same cost figure is worth showing
        url, scope = os.environ.get("RIGHTHAND_LLM_CLOUD_URL", "").strip(), "all"
        if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1") or not os.environ.get("RIGHTHAND_ASSISTANT_VIA"):
            return {}
    u = urlsplit(url)
    out = {"host": u.hostname or "", "up": False, "scope": scope}
    try:
        with urllib.request.urlopen(f"{u.scheme}://{u.netloc}/health", timeout=1.5) as r:
            h = json.loads(r.read())
        out.update(up=True, model=str(h.get("model") or ""), key=bool(h.get("key", True)),
                   spent_usd=h.get("spent_usd"), requests=h.get("requests"), since=h.get("since"),
                   first_ms=int(h.get("first_ms") or 0), via=str(h.get("via") or ""), plan=str(h.get("plan") or ""), tool=str(h.get("tool") or ""))  # via "subscription": his Claude plan, nothing billed
        if str(h.get("model") or "").startswith("claude-"):
            out["service"] = "Anthropic"
        elif h.get("tool") == "codex":
            out["service"] = "OpenAI"
    except (OSError, ValueError):
        pass
    return out


def status() -> dict:
    profile = core.user_profile()
    browsers = []
    gui = sys.modules.get("righthand_tools_gui")
    if gui is not None:
        for bundle, at in getattr(gui, "JS_OFF", {}).items():
            if time.time() - at < 3600:
                browsers.append({"app": gui.JS_BROWSERS.get(bundle, bundle), "scripts": "off"})
    loaded = {t.group for t in core.TOOLS.values()}
    assistant = _assistant()
    return {"github": {**_github(), "tools": "github" in loaded},
            "notes": {**_notes(), "tools": "notes" in loaded},
            "copilot": copilot_sources(),
            "profile": {"filled": bool(profile) and len(profile) > 40
                        and not any(p in profile for p in ("(say here who you are", "(Add a line or two"))},
            "browsers": browsers, "assistant": assistant, "web": web(assistant)}

#!/usr/bin/python3
"""Carries an install of MacAI (this project's earlier name) over to Righthand. Run by install.sh when it finds
~/.config/mac-ai and no ~/.config/righthand; does nothing otherwise. Works with the Python 3.9 that comes with
Apple's command line tools.

What it does: stops and removes the old services and the old app, moves the settings, logs, caches and downloaded
models to their new names, renames the settings in machine.env, and copies the app's preferences. Meeting notes
are not touched. macOS sees Righthand as a new app, so it asks for its permissions again.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
OLD_CONF, NEW_CONF = HOME / ".config" / "mac-ai", HOME / ".config" / "righthand"
OLD_LABELS = ["app.macai." + n for n in ("llm", "claude", "assistant", "speech", "agent", "mcpfs", "app")]
MOVES = [(OLD_CONF, NEW_CONF),
         (HOME / "Library" / "Logs" / "mac-ai", HOME / "Library" / "Logs" / "righthand"),
         (HOME / "Library" / "Caches" / "mac-ai", HOME / "Library" / "Caches" / "righthand"),
         (HOME / ".local" / "state" / "mac-ai", HOME / ".local" / "state" / "righthand"),
         (HOME / "Library" / "Application Support" / "MacAI", HOME / "Library" / "Application Support" / "Righthand")]
# settings whose name changed for another reason than the project's
RENAMED = {"CLAUDE_MODEL": "ASSISTANT_MODEL", "CLAUDE_EFFORT": "ASSISTANT_EFFORT", "CLAUDE_PORT": "ASSISTANT_PORT",
           "ASSISTANT_LLM_URL": "ASSISTANT_URL"}


def run(*cmd: str) -> None:
    subprocess.run(list(cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def machine_env(path: Path) -> None:
    lines, via, has_claude = [], "", False
    for line in path.read_text().splitlines():
        m = re.match(r"MACAI_([A-Z0-9_]+)=(.*)$", line)
        if not m:
            lines.append(line.replace("MacAI", "Righthand"))
            continue
        key, value = m.group(1), m.group(2).replace("Application Support/MacAI", "Application Support/Righthand")
        if key == "CLAUDE_VIA":  # "subscription" meant Claude Code
            via = "claude-code" if "subscription" in value else "anthropic-key"
            continue
        if key == "ASSISTANT_VIA":
            via = value.strip('"')
            continue
        has_claude = has_claude or key == "CLAUDE_MODEL"
        lines.append(f"RIGHTHAND_{RENAMED.get(key, key)}={value}")
    if via or has_claude:  # a Claude model with nothing said about how: it was the API key
        lines.append(f'RIGHTHAND_ASSISTANT_VIA="{via or "anthropic-key"}"')
    path.write_text("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def main() -> None:
    if not OLD_CONF.is_dir() or OLD_CONF.is_symlink() or NEW_CONF.exists():
        return
    print("==> Carrying over MacAI (this project's earlier name) to Righthand")
    uid = str(os.getuid())
    for label in OLD_LABELS:
        run("launchctl", "bootout", f"gui/{uid}/{label}")
        (HOME / "Library" / "LaunchAgents" / f"{label}.plist").unlink(missing_ok=True)
    for _ in range(80):  # a model has to let go of its memory
        if all(subprocess.run(["launchctl", "print", f"gui/{uid}/{l}"], capture_output=True).returncode != 0 for l in OLD_LABELS):
            break
        time.sleep(0.5)
    run("pkill", "-x", "MacAI")
    shutil.rmtree(HOME / "Applications" / "MacAI.app", ignore_errors=True)
    for old, new in MOVES:
        if old.exists() and not old.is_symlink() and not new.exists():
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
            print(f"    moved {str(old).replace(str(HOME), '~')} -> {str(new).replace(str(HOME), '~')}")
    env = NEW_CONF / "machine.env"
    if env.exists():
        shutil.copy2(env, NEW_CONF / "machine.env.before-rename")
        machine_env(env)
    mcpfs = NEW_CONF / "mcpfs.json"
    if mcpfs.exists():  # its entry for this project's own tools names a file and a server that were renamed
        text = mcpfs.read_text()
        mcpfs.write_text(text.replace("macai_mcp.py", "righthand_mcp.py").replace('"macai"', '"righthand"').replace("MACAI_", "RIGHTHAND_")
                         .replace(".config/mac-ai", ".config/righthand").replace(".local/state/mac-ai", ".local/state/righthand"))
    # other programs on this Mac may know the tools folder by its old path
    old_state, new_state = HOME / ".local" / "state" / "mac-ai", HOME / ".local" / "state" / "righthand"
    if new_state.exists() and not old_state.exists():
        old_state.symlink_to(new_state)
    # the app's own preferences (what is switched on in Settings)
    tmp = NEW_CONF / "prefs.plist"
    if subprocess.run(["defaults", "export", "app.macai.MacAI", str(tmp)], capture_output=True).returncode == 0 and tmp.exists():
        run("defaults", "import", "app.righthand.Righthand", str(tmp))
        tmp.unlink()
    run("security", "delete-keychain", str(HOME / "Library" / "Keychains" / "macai-signing.keychain-db"))
    (Path(__file__).resolve().parent.parent / "bin" / "macai-post").unlink(missing_ok=True)  # built under the old name
    print("    Settings, models and meeting notes are kept. macOS sees Righthand as a new app: it will ask for")
    print("    Microphone, Accessibility, Screen Recording and the per-app permissions again.")
    print("    GitHub is now off until you press Connect in Settings > Connections, also where it was in use before.")


if __name__ == "__main__":
    main()

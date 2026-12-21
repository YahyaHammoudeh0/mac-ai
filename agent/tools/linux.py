# righthand: platform=linux role=node
"""Things the assistant can do on a Linux laptop (GNOME/Wayland). Tools with action=True change something."""
from __future__ import annotations

import configparser
import os
import shutil
import subprocess
from pathlib import Path

from core import tool

APP_DIRS = [Path("/usr/share/applications"), Path.home() / ".local/share/applications",
            Path("/var/lib/flatpak/exports/share/applications"), Path.home() / ".local/share/flatpak/exports/share/applications",
            Path("/usr/local/share/applications")]


def _run(cmd: list[str], timeout: int = 30, stdin: str | None = None) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:300] or f"exit {p.returncode}")
    return p.stdout.strip()


def _apps() -> dict[str, Path]:
    """Application name -> .desktop file."""
    out: dict[str, Path] = {}
    for d in APP_DIRS:
        for f in d.glob("*.desktop") if d.is_dir() else []:
            cp = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                cp.read(f, encoding="utf-8")
                e = cp["Desktop Entry"]
                if e.get("NoDisplay", "false").lower() != "true" and e.get("Type", "Application") == "Application" and e.get("Name"):
                    out.setdefault(e["Name"], f)
            except Exception:  # noqa: BLE001
                continue
    return out


@tool(group="device", description="List the applications installed on this laptop.")
def list_apps() -> str:
    return ", ".join(sorted(_apps(), key=str.lower)) or "No applications found."


@tool(group="device", action=True, description="Open an application on this laptop by name, e.g. 'Firefox', 'Obsidian', 'Files'.",
      params={"name": {"type": "string", "description": "Application name"}}, required=["name"])
def open_app(name: str) -> str:
    apps = _apps()
    want = name.lower().strip()
    match = next((n for n in apps if n.lower() == want), None) or next((n for n in sorted(apps, key=len) if want in n.lower()), None)
    if not match:
        return f"No application called {name!r}. Installed: {', '.join(sorted(apps, key=str.lower)[:60])}"
    subprocess.Popen(["gio", "launch", str(apps[match])], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return f"Opened {match}."


@tool(group="device", action=True, description="Open a web page (http/https URL) in the default browser of this laptop.",
      params={"url": {"type": "string", "description": "Full URL starting with http:// or https://"}}, required=["url"])
def open_url(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        raise ValueError("only http(s) URLs")
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return f"Opened {url}."


@tool(group="device", description="Find files on this laptop by name (under the home folder). Returns up to 20 paths.",
      params={"name": {"type": "string", "description": "Part of the file or folder name"}}, required=["name"])
def find_files(name: str) -> str:
    skip = {".cache", "node_modules", ".git", ".local", ".var", ".cargo", ".rustup", "target", ".venv", "__pycache__"}
    want, out = name.lower(), []
    for root, dirs, files in os.walk(Path.home()):
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        for n in dirs + files:
            if want in n.lower():
                out.append(os.path.join(root, n))
                if len(out) >= 20:
                    return "\n".join(out)
    return "\n".join(out) or "No files found."


@tool(group="device", action=True, description="Show a desktop notification on this laptop.",
      params={"title": {"type": "string", "description": "Short title"}, "text": {"type": "string", "description": "Message"}},
      required=["title"])
def notify(title: str, text: str = "") -> str:
    _run(["notify-send", "-a", "Righthand", title, text])
    return "Notification shown."


@tool(group="device", action=True, description="Set this laptop's output volume, 0 (mute) to 100.",
      params={"percent": {"type": "integer", "description": "0-100"}}, required=["percent"])
def set_volume(percent: int) -> str:
    v = max(0, min(100, int(percent)))
    _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{v}%"])
    return f"Volume set to {v}%."


@tool(group="device", description="Read the text currently on this laptop's clipboard.")
def clipboard() -> str:
    if not shutil.which("wl-paste"):
        return "Clipboard reading needs wl-clipboard (wl-paste), which is not installed here."
    return _run(["wl-paste", "--no-newline"])[:5000] or "(clipboard is empty or not text)"


@tool(group="device", action=True, description="Put text on this laptop's clipboard, e.g. to hand over a link or a snippet.",
      params={"text": {"type": "string", "description": "Text to copy"}}, required=["text"])
def set_clipboard(text: str) -> str:
    if not shutil.which("wl-copy"):
        return "Clipboard writing needs wl-clipboard (wl-copy), which is not installed here."
    _run(["wl-copy"], stdin=text)
    return "Copied to the clipboard."


@tool(group="device", description="This laptop's status: battery, disk space, memory and uptime.")
def status() -> str:
    out = []
    for b in Path("/sys/class/power_supply").glob("BAT*"):
        try:
            out.append(f"Battery: {(b / 'capacity').read_text().strip()}% ({(b / 'status').read_text().strip().lower()})")
        except OSError:
            pass
    du = shutil.disk_usage(Path.home())
    out.append(f"Disk: {du.free // 2**30} GB free of {du.total // 2**30} GB")
    try:
        mem = dict(l.split(":")[0:2] for l in Path("/proc/meminfo").read_text().splitlines()[:3])
        out.append(f"Memory: {int(mem['MemAvailable'].split()[0]) // 2**20} GB available of {int(mem['MemTotal'].split()[0]) // 2**20} GB")
        out.append(f"Up for {float(Path('/proc/uptime').read_text().split()[0]) / 3600:.1f} hours")
    except (OSError, KeyError, ValueError):
        pass
    return "\n".join(out)

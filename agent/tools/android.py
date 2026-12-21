# righthand: platform=android role=node
"""Things the assistant can do on an Android phone, through Termux and the Termux:API app.

Needs: the Termux and Termux:API apps (both from F-Droid) and `pkg install termux-api python`.
Tools with action=True change something or reach other people (SMS, calls).
"""
from __future__ import annotations

import json
import subprocess

from core import tool

APPS = {  # spoken name -> package, for the common ones; any package id also works
    "whatsapp": "com.whatsapp", "chrome": "com.android.chrome", "brave": "com.brave.browser", "youtube": "com.google.android.youtube",
    "maps": "com.google.android.apps.maps", "gmail": "com.google.android.gm", "camera": "com.sec.android.app.camera",
    "settings": "com.android.settings", "telegram": "org.telegram.messenger", "spotify": "com.spotify.music",
    "calendar": "com.samsung.android.calendar", "clock": "com.sec.android.app.clockpackage", "phone": "com.samsung.android.dialer",
    "messages": "com.samsung.android.messaging", "gallery": "com.sec.android.gallery3d", "play store": "com.android.vending",
    "obsidian": "md.obsidian", "github": "com.github.android", "slack": "com.Slack", "teams": "com.microsoft.teams",
    "x": "com.twitter.android", "instagram": "com.instagram.android", "tailscale": "com.tailscale.ipn", "notes": "com.samsung.android.app.notes",
}


def _run(cmd: list[str], timeout: int = 30, stdin: str | None = None) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:300] or f"exit {p.returncode}")
    return p.stdout.strip()


@tool(group="device", action=True, description="Show a notification on the phone (a reminder, a result, a link to tap).",
      params={"title": {"type": "string", "description": "Short title"}, "text": {"type": "string", "description": "Message"}},
      required=["title"])
def notify(title: str, text: str = "") -> str:
    _run(["termux-notification", "--title", title, "--content", text or title])
    return "Notification shown on the phone."


@tool(group="device", action=True, description="Open an app on the phone by name (e.g. 'WhatsApp', 'Maps', 'Camera') or by package id.",
      params={"name": {"type": "string", "description": "App name or Android package id"}}, required=["name"])
def open_app(name: str) -> str:
    pkg = APPS.get(name.lower().strip(), name.strip())
    if "." not in pkg:
        return f"I don't know the package for {name!r}. Known: {', '.join(sorted(APPS))}. A package id like com.example.app also works."
    _run(["monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"])
    return f"Opened {name}."


@tool(group="device", action=True, description="Open a web page (http/https URL) or a maps/tel/mailto link on the phone.",
      params={"url": {"type": "string", "description": "URL to open"}}, required=["url"])
def open_url(url: str) -> str:
    _run(["termux-open-url", url])
    return f"Opened {url} on the phone."


@tool(group="device", description="Read the text currently on the phone's clipboard.")
def clipboard() -> str:
    return _run(["termux-clipboard-get"])[:5000] or "(clipboard is empty or not text)"


@tool(group="device", action=True, description="Put text on the phone's clipboard, e.g. to hand over a link or a code.",
      params={"text": {"type": "string", "description": "Text to copy"}}, required=["text"])
def set_clipboard(text: str) -> str:
    _run(["termux-clipboard-set"], stdin=text)
    return "Copied to the phone's clipboard."


@tool(group="device", description="The phone's status: battery level, charging state and temperature.")
def status() -> str:
    b = json.loads(_run(["termux-battery-status"]))
    return f"Battery {b.get('percentage')}% ({str(b.get('status', '')).lower()}, {b.get('plugged', '').lower()}), {b.get('temperature', '?')} °C"


@tool(group="device", description="Where the phone is right now (latitude, longitude, accuracy). Takes a few seconds.")
def location() -> str:
    loc = json.loads(_run(["termux-location", "-p", "network", "-r", "once"], timeout=40))
    return (f"Latitude {loc.get('latitude')}, longitude {loc.get('longitude')}, accuracy {round(loc.get('accuracy', 0))} m. "
            f"https://maps.google.com/?q={loc.get('latitude')},{loc.get('longitude')}")


@tool(group="device", action=True, description="Set an alarm on the phone.",
      params={"hour": {"type": "integer", "description": "0-23"}, "minute": {"type": "integer", "description": "0-59"},
              "label": {"type": "string", "description": "Optional label"}}, required=["hour", "minute"])
def set_alarm(hour: int, minute: int, label: str = "") -> str:
    _run(["am", "start", "-a", "android.intent.action.SET_ALARM", "--ei", "android.intent.extra.alarm.HOUR", str(int(hour)),
          "--ei", "android.intent.extra.alarm.MINUTES", str(int(minute)), "--es", "android.intent.extra.alarm.MESSAGE", label or "Righthand",
          "--ez", "android.intent.extra.alarm.SKIP_UI", "true"])
    return f"Alarm set for {int(hour):02d}:{int(minute):02d}."


@tool(group="device", action=True, description="Start a countdown timer on the phone.",
      params={"minutes": {"type": "number", "description": "How long, in minutes"}, "label": {"type": "string", "description": "Optional label"}},
      required=["minutes"])
def set_timer(minutes: float, label: str = "") -> str:
    _run(["am", "start", "-a", "android.intent.action.SET_TIMER", "--ei", "android.intent.extra.alarm.LENGTH", str(int(float(minutes) * 60)),
          "--es", "android.intent.extra.alarm.MESSAGE", label or "Righthand", "--ez", "android.intent.extra.alarm.SKIP_UI", "true"])
    return f"Timer started for {minutes} minutes."


@tool(group="device", action=True, description="Make the phone ring loudly and vibrate so it can be found.")
def find_phone() -> str:
    _run(["termux-volume", "music", "15"])
    _run(["termux-vibrate", "-d", "1500", "-f"])
    subprocess.Popen(["termux-tts-speak", "I am here. I am here. I am here."], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "The phone is ringing."


@tool(group="device", action=True, description="Turn the phone's flashlight on or off.",
      params={"on": {"type": "boolean", "description": "true = on, false = off"}}, required=["on"])
def flashlight(on: bool) -> str:
    _run(["termux-torch", "on" if on else "off"])
    return f"Flashlight {'on' if on else 'off'}."


@tool(group="device", description="Read the most recent SMS messages on the phone (sender, time, text).",
      params={"limit": {"type": "integer", "description": "How many, default 10"}})
def sms_recent(limit: int = 10) -> str:
    msgs = json.loads(_run(["termux-sms-list", "-l", str(max(1, min(int(limit), 30)))]) or "[]")
    return "\n".join(f"- {m.get('received', '')} {m.get('sender') or m.get('number', '')}: {str(m.get('body', ''))[:300]}" for m in msgs) or "No messages."


@tool(group="device", action=True, description=(
    "Open the phone's messaging app with an SMS to a number filled in, for him to review and send himself. "
    "Never claims the message was sent."),
    params={"number": {"type": "string", "description": "Phone number in international format"},
            "text": {"type": "string", "description": "Message text"}}, required=["number", "text"])
def sms_draft(number: str, text: str) -> str:
    _run(["am", "start", "-a", "android.intent.action.SENDTO", "-d", f"smsto:{number}", "--es", "sms_body", text])
    return "The message is open on the phone, ready for him to send."

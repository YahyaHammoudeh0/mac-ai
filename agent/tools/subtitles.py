# righthand: platform=darwin role=hub
"""Turning the subtitles on and off by asking. The app shows them (app/Subtitles.swift) and the speech service writes them
(asr/subtitles.py). What they say never comes through here: the assistant's model may be in the cloud, and subtitles stay
on this Mac."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

from core import tool

POST = Path(__file__).resolve().parents[2] / "bin" / "righthand-post"
SPEECH = f"http://127.0.0.1:{os.environ.get('RIGHTHAND_ASR_PORT', '8752')}/subtitles"
WORDS = {"english": "en", "arabic": "ar", "as said": "original", "off": "off"}


def _state() -> dict:
    with urllib.request.urlopen(SPEECH, timeout=3) as r:
        return json.load(r)


@tool(group="mac", action=True, description=(
    "Subtitles on his screen for whatever this Mac plays (a video, a call, a voice message): translated into English or "
    "Arabic, or as it is said. Also turns them off. You are not told what they say."),
      params={"show": {"type": "string", "enum": list(WORDS), "description": "as said: not translated"}}, required=["show"])
def subtitles(show: str) -> str:
    want = WORDS.get(show.strip().lower())
    if want is None:
        raise RuntimeError(f"subtitles are one of {', '.join(WORDS)}")
    try:
        socket.create_connection(("127.0.0.1", 8756), timeout=1).close()  # app/Hands.swift
    except OSError:
        raise RuntimeError("Righthand's app is not running, and it is what shows the subtitles.") from None
    try:
        _state()
    except (OSError, ValueError):
        raise RuntimeError("Speech is not answering, so there can be no subtitles now. Righthand's menu can restart it.") from None
    subprocess.run([str(POST), "app.righthand.subtitles", want], check=True, timeout=10)
    is_so = {"on": False} if want == "off" else {"on": True, "to": "" if want == "original" else want}
    until = time.monotonic() + 4
    now: dict = {}
    while time.monotonic() < until:  # said once it is so, not because it was asked for
        time.sleep(0.2)
        try:
            now = _state()
        except (OSError, ValueError):
            continue
        if all(now.get(k) == v for k, v in is_so.items()):
            break
    else:
        raise RuntimeError("The subtitles did not turn off." if want == "off" else
                           "The subtitles did not come on. The strip on his screen, or Righthand's menu, says why.")
    if want == "off":
        return "Subtitles are off."
    time.sleep(0.4)  # whether there is a model to translate with is known a moment later
    note = _state().get("note") or ""
    return "Subtitles are on, " + {"en": "in English", "ar": "in Arabic", "original": "as it is said"}[want] + "." + (f" But: {note}" if note else "")

"""Sound that a recorder on another device sends in for a call (agent/recorder_linux.py), put where it belongs.

A block says where in the recording it begins (`from`, in bytes). So a block that arrives twice, because the answer to the
first got lost, is written once; and where sound was lost, in an outage longer than the recorder could keep, there is
silence of the same length. The names from the call window carry the time of the recording (onscreen.py): without this
they would be off from the first lost block to the end of the call.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

RATE = 32000     # bytes a second: 16 kHz, mono, 16 bits
AHEAD_S = 60     # a block may lie this far beyond the time since the call began; further is nonsense, not an outage
_lock = threading.Lock()


def begun(session: Path) -> float:
    try:
        return float(json.loads((session / "meta.json").read_text())["started"])
    except (OSError, ValueError, KeyError, TypeError):
        return time.time()


def take(session: Path, track: str, sound: bytes, start: int | None = None) -> int:
    """Adds a block to a track; how long the track is then, in bytes. start None: from a recorder that does not say."""
    file = session / f"{track}.pcm"
    sound = sound[:len(sound) - len(sound) % 2]
    with _lock, open(file, "ab") as f:
        size = os.fstat(f.fileno()).st_size
        if start is not None and start >= 0 and start % 2 == 0:
            if start < size:
                sound = sound[size - start:]
            elif start > size and start <= (time.time() - begun(session) + AHEAD_S) * RATE:
                f.truncate(start)   # silence, and no room on the disk
                size = start
        f.seek(0, os.SEEK_END)
        f.write(sound)
        return size + len(sound)

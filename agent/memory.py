# righthand: role=hub
"""What Righthand was told to remember: one line each in ~/.config/righthand/memory.md, which its owner can read,
edit and delete like any text file (Settings > You shows the same list).

Every line is put in front of the model with every question, so the list is kept short, and nothing gets in by
itself: the model is told to add to it only when asked to, or when corrected about its owner. What it adds shows on the
island as it happens.
"""
from __future__ import annotations

import os
import re
import threading
import time

import core

FILE = core.CONFIG_DIR / "memory.md"
MAX_CHARS = 300       # one line
MAX_PROMPT = 4000     # all of it, in the prompt: the newest that fit
HEAD = "# What Righthand remembers. One line each; edit or delete them freely.\n"
SECRET = re.compile(r"\b(passwords?|passcode|pass ?phrase|pin (?:code|number|is)|otp|one[- ]time code|cvv|card number|"
                    r"api[ _-]?key|secret key|private key|seed phrase|recovery (?:code|key))\b|\bsk-[\w-]{12,}|\bgh[pousr]_\w{20,}", re.I)
_lock = threading.Lock()


def facts() -> list[str]:
    try:
        return [line[2:].strip() for line in FILE.read_text(errors="replace").splitlines() if line.startswith("- ") and line[2:].strip()]
    except OSError:
        return []


def _save(lines: list[str]) -> None:
    core.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".md.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(HEAD + "".join(f"- {line}\n" for line in lines))
    os.replace(tmp, FILE)


def _bare(line: str) -> str:
    """The fact without its date, for comparing."""
    return re.sub(r"\s*\(\d{4}-\d\d-\d\d\)$", "", line).strip().rstrip(".").lower()


def remember(fact: str) -> str:
    fact = " ".join(str(fact).split()).lstrip("-• ").strip()
    if not fact:
        raise RuntimeError("Nothing to remember was given.")
    if SECRET.search(fact):
        raise RuntimeError("Righthand does not keep passwords, codes or keys: its memory is a plain text file, and it is "
                           "sent along with every question. A password manager is the place for that.")
    if len(fact) > MAX_CHARS:
        raise RuntimeError(f"That is too long to keep as one line ({len(fact)} characters, {MAX_CHARS} at most). Say it shorter.")
    with _lock:
        now = facts()
        if any(_bare(f) == _bare(fact) for f in now):
            return "Already remembered."
        _save([*now, f"{fact} ({time.strftime('%Y-%m-%d')})"])
    return f"Remembered: {fact}"


def forget(words: str) -> str:
    """Drops the one line meant. With several that fit, says which, and drops none."""
    with _lock:
        now = facts()
        want = _bare(str(words))
        hit = [f for f in now if _bare(f) == want]
        if not hit and want:
            keys = [w for w in re.findall(r"\w+", want) if len(w) > 2]
            hit = [f for f in now if keys and all(k in f.lower() for k in keys)]
        if not hit:
            raise RuntimeError("Nothing like that is in memory. It holds: " + ("; ".join(now) or "nothing yet."))
        if len(hit) > 1:
            raise RuntimeError("Several lines fit, so none was dropped: " + "; ".join(hit))
        _save([f for f in now if f != hit[0]])
    return f"Forgotten: {hit[0]}"


def for_prompt() -> str:
    kept, size = [], 0
    for f in reversed(facts()):
        size += len(f) + 3
        if size > MAX_PROMPT:
            break
        kept.append(f"- {f}")
    return "\n".join(reversed(kept))

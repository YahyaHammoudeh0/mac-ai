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


def _read() -> list[str]:
    """The file line by line. Only a missing file is an empty one: one that cannot be read must never be written over."""
    try:
        return FILE.read_text(errors="surrogateescape").splitlines()
    except FileNotFoundError:
        return HEAD.splitlines()
    except OSError as e:
        raise RuntimeError(f"Righthand's memory ({FILE}) cannot be read: {e.strerror}. Nothing was changed.") from None


def _fact(line: str) -> str:
    m = re.match(r"^\s*[-*•]\s+(.*\S)", line)
    return m.group(1) if m else ""


def facts() -> list[str]:
    """Every line that is a list item. Whatever else its owner writes in the file is theirs: kept, and not used."""
    try:
        return [f.encode("utf-8", "replace").decode() for f in map(_fact, _read()) if f]
    except RuntimeError:
        return []


def _save(lines: list[str]) -> None:
    core.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    real = FILE.resolve()  # it may be a link into someone's own notes or dotfiles
    tmp = real.with_name(real.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", errors="surrogateescape") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, real)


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
        now = _read()
        if any(_bare(_fact(line)) == _bare(fact) for line in now):
            return "Already remembered."
        _save([*now, f"- {fact} ({time.strftime('%Y-%m-%d')})"])
    return f"Remembered: {fact}"


def forget(words: str) -> str:
    """Drops the one line meant. With several that fit, says which, and drops none."""
    with _lock:
        lines = _read()
        now = [f for f in map(_fact, lines) if f]
        want = _bare(str(words))
        hit = [f for f in now if _bare(f) == want]
        if not hit and want:
            keys = [w for w in re.findall(r"\w+", want) if len(w) > 2]
            hit = [f for f in now if keys and all(k in f.lower() for k in keys)]
        if not hit:
            raise RuntimeError("Nothing like that is in memory. It holds: " + ("; ".join(now) or "nothing yet."))
        if len(hit) > 1:
            raise RuntimeError("Several lines fit, so none was dropped: " + "; ".join(hit))
        lines.pop(next(i for i, line in enumerate(lines) if _fact(line) == hit[0]))
        _save(lines)
    return f"Forgotten: {hit[0]}"


def for_prompt() -> str:
    kept, size = [], 0
    for f in reversed(facts()):
        size += len(f) + 3
        if size > MAX_PROMPT:
            break
        kept.append(f"- {f}")
    return "\n".join(reversed(kept))

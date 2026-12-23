"""Is what the microphone heard only the call again, out of the loudspeakers? By its words; whether both were heard at the
same time is up to who asks (batch_mlx.py from the sound, service.py from when each was said)."""
from __future__ import annotations

import difflib
import re

ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
NON_WORD_RE = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)


def normalize_text(text: str) -> str:
    """Normalize Arabic + English text for similarity & hallucination matching."""
    t = ARABIC_DIACRITICS_RE.sub("", (text or "").lower())
    # Normalize common Arabic orthographic variants (alef, teh marbuta, alef maksura)
    t = t.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي"}))
    t = NON_WORD_RE.sub(" ", t)
    return " ".join(t.split())


def same_words(mine: str, theirs: str) -> float:
    """How much of `mine` is said in `theirs`, in the same order: 0 to 1. Word by word: letter by letter any two English
    sentences of one length are about half the same, and until 2026-12-23 his own were taken for an echo for it."""
    a, b = mine.split(), theirs.split()
    if not a or not b:
        return 0.0
    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    # a word that stands alone between others ("the", "is") proves nothing in a longer sentence
    return sum(m.size for m in blocks if m.size > 1 or len(a) <= 3) / len(a)


def repeats(mine: str, theirs: list[str], together: float) -> bool:
    """Is a line of his only what the others say? theirs: what they say around it; together: the part of it, 0 to 1, in
    which they are heard as well. An echo is often understood a little differently from its original. Where the two are
    heard together all the time, it is therefore enough that they look alike letter by letter; else the words decide."""
    if together < 0.5:
        return False
    a = normalize_text(mine)
    around = [normalize_text(t) for t in theirs] + [normalize_text(" ".join(theirs))]
    return any(same_words(a, b) >= 0.6 or together >= 0.9 and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() > 0.45 for b in around if a and b)

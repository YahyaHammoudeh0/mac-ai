"""Who spoke when in the system track of a finished meeting, by voice. Used by speakers.py when that is run as a program.

The model turns a second and a half of speech into a direction that depends on whose voice it is and hardly on what is
said. Directions of one voice lie close together, so people are told apart by grouping them.

A stretch of speech is given to a voice only where that is clear, because a name from the call window or the
conversation may be put on everything a voice said. Two people taken for one are worse than "Others"; so is one person
split in two, who puts somebody into the meeting who was not there.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np

RATE = 16000
FRAME = 160          # samples in 10 ms, the step in which everything here is counted
VAD_MODEL = "mlx-community/silero-vad"
VAD_STEP = 512       # samples it judges at a time
WINDOW = 150         # frames of speech for one direction: shorter ones are unreliable, longer ones span two people
HOP = 25
PIECE = 600          # a longer stretch of speech counts as several pieces of this length
UNIT = 75            # directions at least this far apart are grouped; the others only get the nearest group's voice
MOST = 4000          # and no more of them than this, however long the meeting

# Whether two groups are two people. Set on made-up calls of 12 voices of `say` and 66 readers of LibriSpeech, over a full
# band, a telephone's and 24 kbit/s AAC, and checked on other calls and other readers (docs/NOTES.md).
SAME = 0.8           # more alike than this is one voice
OTHER = 0.45         # less alike than this is not one person with another microphone (those came out at 0.5 to 0.9)
TWIN = 0.9           # no two pieces of speech are this alike unless they are the same sound (in real calls: 0.8 at most)
MANY, FEW = 8, 4     # directions a group needs to be judged, and to be kept at all
TURNS, TURN_S = 5, 15.0
NEAR = 0.5           # speech less than half as near to every voice as those voices' own is somebody else's: he spoke too
                     # little, or in pieces too short, for a voice of his own


def speech(sound: np.ndarray, vad) -> list[tuple[int, int]]:
    """[start, end) in frames of every stretch of speech without a pause of a tenth of a second."""
    import mlx.core as mx

    minute = 1875 * VAD_STEP  # judged side by side, or an hour takes 20 s
    parts = np.zeros((-(-len(sound) // minute), minute), np.float32)
    for i in range(len(parts)):
        part = sound[i * minute:(i + 1) * minute]
        parts[i, :len(part)] = part.astype(np.float32) / 32768
    judged = [np.array(vad._predict_proba_array(mx.array(parts[i:i + 60]), RATE)).reshape(-1) for i in range(0, len(parts), 60)]
    out, start, quiet = [], None, 0
    steps = np.concatenate([*judged, np.zeros(3)]).tolist()
    for i, p in enumerate(steps):
        if start is None:
            if p >= 0.5:
                start, quiet = i, 0
        elif p >= 0.35:
            quiet = 0
        else:
            quiet += 1
            if quiet == 3:
                out.append((start, i - 2))
                start = None
    to_frames = VAD_STEP / FRAME
    last = len(sound) // FRAME
    return [(max(0, int(a * to_frames) - 3), min(last, int(b * to_frames) + 3)) for a, b in out if b - a >= 6]


def windows(stretches: list[tuple[int, int]]) -> tuple[list[np.ndarray], np.ndarray]:
    """The frames of every window, and for each (stretch, start, end, whether it is full). A stretch shorter than a
    window is repeated until it fills one."""
    rows, at = [], []
    for i, (a, b) in enumerate(stretches):
        if b - a < WINDOW:
            rows.append(np.resize(np.arange(a, b), WINDOW))
            at.append((i, a, b, 0))
            continue
        for s in sorted({*range(a, b - WINDOW + 1, HOP), b - WINDOW}):
            rows.append(np.arange(s, s + WINDOW))
            at.append((i, s, s + WINDOW, 1))
    return rows, np.array(at, dtype=int).reshape(-1, 4)


def directions(sound: np.ndarray, rows: list[np.ndarray], model) -> np.ndarray:
    """One unit vector for every window."""
    import mlx.core as mx
    from mlx_audio.codec.models.ecapa_tdnn.speaker import speaker_log_mel

    minute = RATE * 60
    mel = np.concatenate([np.array(speaker_log_mel(mx.array(sound[i:i + minute].astype(np.float32) / 32768)))[:minute // FRAME]
                          for i in range(0, len(sound), minute)])
    out = []
    for i in range(0, len(rows), 16):
        part = mel[np.minimum(np.stack(rows[i:i + 16]), len(mel) - 1)]
        part = part - part.mean(1, keepdims=True)  # what is the same all through is the line, not the voice
        found = model(mx.array(part))
        out.append(np.array(found / mx.linalg.norm(found, axis=1, keepdims=True)))
    return np.concatenate(out)


class Groups:
    """Directions `u`, each from the piece of speech with that number, and how groups of them (masks) compare."""

    def __init__(self, u: np.ndarray, piece: np.ndarray) -> None:
        self.u, self.piece = u, piece

    def _inside(self, group: np.ndarray) -> tuple[float, int]:
        """The likenesses of all pairs within a group, summed, and how many pairs."""
        total, n = self.u[group].sum(0), int(group.sum())
        return float(total @ total) - n, n * (n - 1)

    def usual(self, groups: list[np.ndarray]) -> float:
        sums = [self._inside(g) for g in groups]
        return sum(s for s, _ in sums) / max(1, sum(n for _, n in sums))

    def alike(self, a: np.ndarray, b: np.ndarray, usual: float) -> float:
        """How alike two groups are: the likeness across, measured by the likeness within, so that it is about 1 for one
        voice however noisy single directions are. Small groups lean on what is usual in this call."""
        def within(g: np.ndarray) -> float:
            total, n = self._inside(g)
            return max(0.05, (total + 20 * usual) / (n + 20))
        return float(self.u[a].mean(0) @ self.u[b].mean(0)) / (within(a) * within(b)) ** 0.5

    def _halves(self, group: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """A group's own pieces of speech, by turns to one half and the other. (Not every other piece of the call: where
        two people take turns, those are one person's.)"""
        one = np.zeros(len(group), bool)
        one[group] = np.unique(self.piece[group], return_inverse=True)[1] % 2 == 0
        return one, group & ~one

    def gap(self, a: np.ndarray, b: np.ndarray) -> float:
        """Whether there is a gap between two groups: the share of the spread along the line from one to the other that
        a cut in two explains. One voice is one heap, and gives 0.6 to 0.8 wherever it is cut; two voices give 0.9 and
        more. The line is drawn with half of the speech and tried on the other half, and the other way round, because
        along a line drawn to separate them any two groups look apart."""
        found = []
        (a1, a2), (b1, b2) = self._halves(a), self._halves(b)
        for drawn_a, drawn_b, tried in ((a1, b1, a2 | b2), (a2, b2, a1 | b1)):
            if drawn_a.sum() < 2 or drawn_b.sum() < 2 or tried.sum() < 6:
                continue
            one, two = self.u[drawn_a].sum(0), self.u[drawn_b].sum(0)
            p = np.sort(self.u[tried] @ (one / np.linalg.norm(one) - two / np.linalg.norm(two)))
            n, left = len(p), np.arange(1, len(p))
            below = np.cumsum(p)[:-1]
            explained = left * (n - left) / n * (below / left - (p.sum() - below) / (n - left)) ** 2
            edge = max(2, int(0.03 * n))
            found.append(explained[edge - 1:n - edge].max() / max(1e-9, p.var() * n))
        return float(np.mean(found)) if found else 0.0

    def two_people(self, a: np.ndarray, b: np.ndarray, alike: float) -> bool:
        return self.gap(a, b) >= 0.68 + 0.3 * max(0.0, alike)  # the more alike, the clearer the gap has to be

    def find(self) -> list[np.ndarray]:
        """Many small groups, joined while the two most alike may be one voice. The largest first."""
        from scipy.cluster.hierarchy import fcluster, linkage

        first = fcluster(linkage(self.u, "average", metric="cosine"), 30, "maxclust")
        groups, apart = [first == i for i in np.unique(first)], set()
        while True:
            usual = self.usual(groups)
            pairs = [(self.alike(a, b, usual), i, j) for j, b in enumerate(groups) for i, a in enumerate(groups[:j])
                     if (a.tobytes(), b.tobytes()) not in apart]
            if not pairs:
                return sorted((g for g in groups if g.sum() >= FEW), key=lambda g: -g.sum())
            alike, i, j = max(pairs)
            a, b = groups[i], groups[j]
            if alike < OTHER or alike < SAME and min(a.sum(), b.sum()) >= MANY and self.two_people(a, b, alike):
                apart.add((a.tobytes(), b.tobytes()))
            else:
                groups[i] = a | b
                del groups[j]


def answer_each_other(spans: list[list], a: int, b: int) -> bool:
    """One person who changes microphone can sound like two, but does not take turns with himself."""
    turns: list[list] = []
    for start, end, voice in spans:
        if voice in (a, b) and end - start >= 1:
            if turns and turns[-1][0] == voice:
                turns[-1][1] += end - start
            else:
                turns.append([voice, end - start])
    changes = len(turns) - 1
    return changes >= TURNS and sum(s for _, s in turns) <= TURN_S * changes


def tell(stretches: list[tuple[int, int]], at: np.ndarray, found: np.ndarray) -> list[list]:
    """[start, end, voice] in seconds, from the directions of all windows. What belongs to no clear voice is left out."""
    units, last = [], (-1, 0)
    for k, (stretch, start, _, full) in enumerate(at):
        if full and (stretch != last[0] or start - last[1] >= UNIT):
            units.append(k)
            last = (stretch, start)
    units = np.array(units[::max(1, -(-len(units) // MOST))], dtype=int)
    # The same recording heard again (a jingle, a prompt) counts once, or it makes a group of its own.
    units = units[(np.triu(found[units] @ found[units].T, 1) < TWIN).all(0)]
    if len(units) < 2 * FEW:
        return []
    known = Groups(found[units], at[units, 0] * 1000 + at[units, 1] // PIECE)
    groups = known.find()
    if not groups:
        return []
    usual = known.usual(groups)
    alike = [[known.alike(a, b, usual) for b in groups] for a in groups]
    people: list[int] = []  # a small group far from everybody, but without a gap, is a laugh or a cough
    for i, g in enumerate(groups):
        if all(known.two_people(groups[j], g, alike[j][i]) for j in people):
            people.append(i)

    middles = np.stack([known.u[g].sum(0) for g in groups])
    near = found @ (middles / np.linalg.norm(middles, axis=1, keepdims=True)).T
    usually = np.array([near[units][g, i].mean() for i, g in enumerate(groups)])
    spans: list[list] = []
    for i, (first, end) in enumerate(stretches):
        mine = np.flatnonzero(at[:, 0] == i)
        n = np.arange(len(mine))
        summed = np.concatenate([np.zeros((1, len(groups))), np.cumsum(near[mine], 0)])  # each with those beside it
        after, before = np.minimum(n + 2, len(n)), np.maximum(n - 1, 0)
        beside = (summed[after] - summed[before]) / (after - before)[:, None]
        voices = np.where((beside < NEAR * usually).all(1), -1, beside.argmax(1))  # far from everybody: nobody's
        middle = at[mine, 1:3].mean(1)
        cuts = [first, *((middle[1:] + middle[:-1]) / 2), end]
        for k, voice in enumerate(voices.tolist()):
            if k and spans[-1][2] == voice:
                spans[-1][1] = cuts[k + 1] / 100
            else:
                spans.append([cuts[k] / 100, cuts[k + 1] / 100, voice])
    for i in range(len(groups)):
        for j in range(i):
            if alike[i][j] >= OTHER and not answer_each_other(spans, i, j):
                spans = [[a, b, j if v == i else v] for a, b, v in spans]
    order = list(dict.fromkeys(v for _, _, v in spans if v in people))  # numbered as they are first heard
    return [[round(float(a), 2), round(float(b), 2), order.index(v)] for a, b, v in spans if v in people]


def listen(path: str, model_name: str) -> list[list]:
    """[start, end, voice] for the speech in a recording (.pcm: 16 kHz mono s16le, or WAV)."""
    import mlx.core as mx
    from mlx_audio.codec.models.ecapa_tdnn.speaker import EcapaSpeakerEmbeddingExtractor
    from mlx_audio.vad import load

    if path.endswith(".pcm"):
        sound = np.memmap(path, dtype="<i2", mode="r", shape=(os.path.getsize(path) // 2,))  # may end in half a sample
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's folder
        from batch_mlx import load_audio_mono16k
        sound = (load_audio_mono16k(path) * 32767).astype("<i2")
    if len(sound) < RATE:
        return []
    mx.set_cache_limit(2**29)  # or it holds on to far more memory than it needs
    model = EcapaSpeakerEmbeddingExtractor.from_pretrained(model_name).model
    stretches = speech(sound, load(VAD_MODEL))
    rows, at = windows(stretches)
    return tell(stretches, at, directions(sound, rows, model)) if rows else []

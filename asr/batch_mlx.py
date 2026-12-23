#!/usr/bin/env python3
"""Production batch transcription for Righthand meetings using local MLX Whisper large-v3-turbo.

Designed to be invoked as a subprocess by `asr/service.py` (so MLX Metal state never
conflicts with the live Qwen3-ASR worker thread and RAM is freed immediately on exit),
and also usable standalone as a CLI or importable module.

Key capabilities:
- Offline-only loading from the folder in `RIGHTHAND_BATCH_ASR_MODEL`
  (override via `RIGHTHAND_BATCH_ASR_MODEL` or `--model`).
- Multi-window language detection (`--language auto` default): samples up to 5 active
  speech windows across the meeting so bilingual Arabic+English calls never silently
  collapse into English translation while English-only meetings stay in English.
- Fast NumPy energy + high-pass speech chunking (milliseconds, no extra VAD model)
  with Layer-1 acoustic echo gating for `mic.pcm` against `system.pcm`.
- Layer-2 post-Whisper echo filtering (time overlap + normalized text similarity +
  segment-level mic/system RMS ratio).
- Decoding stability (`condition_on_previous_text=False`) plus segment quality,
  known Whisper subtitle hallucination, and repetition-loop cleanup.

Usage:
    # Paired meeting tracks (preferred by service.py)
    python3 batch_mlx.py --mic mic.pcm --system system.pcm --json-out result.json

    # Standalone file(s)
    python3 batch_mlx.py system.pcm [mic.pcm ...] [--language auto] [--json-out out.json]
"""
from __future__ import annotations

import argparse
import array
import json
import os
import re
import struct
import sys
import time
import warnings
from pathlib import Path
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's folder
from echo import normalize_text, repeats  # noqa: E402

# Local-only: never let HuggingFace Hub try to hit the network.
os.environ.setdefault("HF_HUB_OFFLINE", "1")

DEFAULT_MODEL_DIR = ""  # set RIGHTHAND_BATCH_ASR_MODEL (install.sh does) to the folder holding whisper-large-v3-turbo for MLX
MODEL_DIR = os.environ.get(
    "RIGHTHAND_BATCH_ASR_MODEL",
    os.environ.get("RIGHTHAND_MLX_TURBO_MODEL", DEFAULT_MODEL_DIR),
)
RATE = 16000
HOP_S = 0.05
HOP_SAMPLES = int(HOP_S * RATE)

# Scripts nobody in these meetings speaks; appearance indicates decoder noise/hallucination.
FOREIGN_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0400-\u04ff\u0e00-\u0e7f\u0900-\u097f]"
)
# Substrings that are unmistakable Whisper subtitle-training hallucinations.
HALLUCINATION_SUBSTRINGS = (
    "نانسي قنقر",
    "ترجمه نانسي",
    "اشتركوا في القناه",
    "اشترك في القناه",
    "لا تنسوا الاشتراك",
    "شكرا للمشاهده",
    "المترجم للقناه",
    "ترجمه وتحرير",
    "amara.org",
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "subscribe to the channel",
    "subscribe to my channel",
    "subtitles by",
    "captions by",
    "translated by",
)

# Exact normalized phrases that are Whisper silence hallucinations.
HALLUCINATION_EXACT = frozenset(
    {
        "ترجمه",
        "النهايه",
        "اشتركوا",
        "اشترك",
        "استمر في التحدث",
        "شكرا لكم",
        "شكرا لكم علي المشاهده",
        "شكرا لمشاهدتكم",
        "music",
        "applause",
        "laughter",
    }
)

# Short phrases that are very commonly hallucinated by Whisper on brief noise/breath blips,
# but can also be spoken legitimately in context -> only dropped when acoustically/statistically suspect.
SUSPECT_SHORT_HALLUCINATIONS = frozenset(
    {
        "شكرا",
        "شكرا لكم",
        "شكرا جزيلا",
        "عفوا",
        "thank you",
        "thanks",
        "you",
        "bye",
        "goodbye",
    }
)


def load_audio_mono16k(path: str | Path) -> np.ndarray:
    """Load raw s16le 16 kHz mono `.pcm` or PCM WAV as float32 mono at 16 kHz."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"audio file not found: {p}")
    if p.suffix.lower() == ".pcm":
        size = p.stat().st_size
        size -= size % 2
        if size <= 0:
            return np.zeros(0, dtype=np.float32)
        return np.fromfile(p, dtype="<i2", count=size // 2).astype(np.float32) / 32768.0

    # Try stdlib WAV parser first (zero extra deps), fall back to soundfile if needed.
    with open(p, "rb") as fh:
        riff = fh.read(12)
        if len(riff) == 12 and riff[:4] == b"RIFF" and riff[8:12] == b"WAVE":
            fmt = None
            data = None
            while True:
                head = fh.read(8)
                if len(head) < 8:
                    break
                cid, size = head[:4], struct.unpack("<I", head[4:])[0]
                body = fh.read(size + (size & 1))
                if cid == b"fmt ":
                    fmt = struct.unpack("<HHIIHH", body[:16])
                elif cid == b"data":
                    data = body[:size]
            if fmt is not None and data is not None and fmt[5] == 16:
                _, channels, rate, _, _, _ = fmt
                samples = array.array("h")
                samples.frombytes(data[: len(data) - (len(data) % 2)])
                if sys.byteorder == "big":
                    samples.byteswap()
                audio = np.asarray(samples, dtype=np.float32) / 32768.0
                if channels > 1:
                    audio = audio.reshape(-1, channels).mean(axis=1)
                if rate != RATE and len(audio):
                    n_out = int(round(len(audio) * RATE / rate))
                    audio = np.interp(
                        np.linspace(0, len(audio) - 1, n_out), np.arange(len(audio)), audio
                    ).astype(np.float32)
                return audio

    import soundfile as sf

    audio, sr = sf.read(p, dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if sr != RATE and len(audio):
        n_out = int(round(len(audio) * RATE / sr))
        audio = np.interp(
            np.linspace(0, len(audio) - 1, n_out), np.arange(len(audio)), audio
        ).astype(np.float32)
    return audio


def load_model(model_path: str | Path = MODEL_DIR):
    """Load the local MLX Whisper model offline."""
    from mlx_audio.stt.utils import load_model as _load

    path = Path(model_path).expanduser()
    if not path.is_dir():
        raise FileNotFoundError(
            f"MLX Whisper model directory not found at {path}. "
            "Set RIGHTHAND_BATCH_ASR_MODEL or pass --model."
        )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = _load(str(path))
    # Avoid harmless per-segment transformers BPE clean_up_tokenization_spaces warning.
    proc = getattr(model, "_processor", None)
    tok = getattr(proc, "tokenizer", None)
    if tok is not None and hasattr(tok, "clean_up_tokenization_spaces"):
        tok.clean_up_tokenization_spaces = False
    return model


def _rms_frames(audio: np.ndarray) -> np.ndarray:
    n = len(audio) // HOP_SAMPLES
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    return np.sqrt(np.mean(audio[: n * HOP_SAMPLES].reshape(n, HOP_SAMPLES) ** 2, axis=1))


def detect_speech_spans(
    audio: np.ndarray,
    ref_sys: np.ndarray | None = None,
    *,
    merge_gap_s: float = 5.0,
    max_chunk_s: float = 29.0,
    pad_s: float = 0.35,
    min_dur_s: float = 0.45,
) -> tuple[list[tuple[float, float]], dict[str, float]]:
    """Fast NumPy energy + high-pass speech chunker with optional acoustic echo gating.

    When `ref_sys` is supplied (paired `system.pcm` for `mic.pcm`), frames where the
    remote system audio is active and the mic energy falls within the speaker-to-mic
    echo envelope are excluded before chunking. Unmodified audio slices of the resulting
    chunks are then passed to Whisper so there are no mid-utterance hard-zero clicks.
    """
    rms = _rms_frames(audio)
    if len(rms) == 0:
        return [], {"r_floor": 0.0, "d_floor": 0.0, "echo_ratio": 0.0}

    # First-difference RMS acts as a simple high-pass proxy that ignores low-frequency fan/AC hum.
    diff = np.diff(audio, prepend=audio[0])
    d_rms = _rms_frames(diff)

    echo_ratio = 0.0
    if ref_sys is not None and len(ref_sys) >= HOP_SAMPLES:
        s_rms = _rms_frames(ref_sys)
        n = min(len(rms), len(s_rms))
        # Dilate system envelope across [-300ms, +150ms] relative to mic frame t
        # to cover speaker->mic acoustic lag, room reverb, and minor clock drift.
        s_pad = np.pad(s_rms[:n], (6, 3), mode="constant")
        s_dil = sliding_window_view(s_pad, 10).max(axis=1)

        quiet_sys = s_dil < 0.008
        bg_idx = quiet_sys if int(quiet_sys.sum()) > 20 else np.ones(n, dtype=bool)
        r_floor = float(np.percentile(rms[:n][bg_idx], 25))
        d_floor = float(np.percentile(d_rms[:n][bg_idx], 25))

        loud_sys = s_dil > 0.03
        if int(loud_sys.sum()) > 20:
            echo_ratio = float(
                np.percentile(rms[:n][loud_sys] / (s_dil[loud_sys] + 1e-9), 70)
            )
            echo_ratio = min(max(echo_ratio, 0.0), 1.0)

        above_noise = (d_rms[:n] > max(0.005, d_floor * 2.5)) & (
            rms[:n] > max(0.007, r_floor * 1.5)
        )
        # With headphones nothing of the call reaches the microphone: then a quiet voice that speaks at the same time as
        # the others is a voice, and only what is far below them is left out.
        echo_ceil = (max(echo_ratio * 1.4, 0.55) if echo_ratio >= NO_ECHO else 0.1) * s_dil
        not_echo = (s_dil <= 0.012) | (rms[:n] > echo_ceil)
        active = above_noise & not_echo

        if len(rms) > n:
            tail_active = (d_rms[n:] > max(0.005, d_floor * 2.5)) & (
                rms[n:] > max(0.007, r_floor * 1.5)
            )
            active = np.concatenate([active, tail_active])
    else:
        r_floor = float(np.percentile(rms, 15))
        d_floor = float(np.percentile(d_rms, 15))
        active = (rms > max(0.003, r_floor * 2.0)) & (d_rms > max(0.0015, d_floor * 2.0))

    info = {
        "r_floor": round(r_floor, 5),
        "d_floor": round(d_floor, 5),
        "echo_ratio": round(echo_ratio, 3),
    }

    idx = np.flatnonzero(active)
    if len(idx) == 0:
        return [], info

    # Group active frames, closing gaps <= 300ms (6 frames)
    raw_spans: list[tuple[float, float]] = []
    start_i = prev_i = int(idx[0])
    for i in idx[1:]:
        ii = int(i)
        if ii - prev_i > 6:
            raw_spans.append((start_i * HOP_S, (prev_i + 1) * HOP_S))
            start_i = ii
        prev_i = ii
    raw_spans.append((start_i * HOP_S, (prev_i + 1) * HOP_S))

    raw_spans = [(a, b) for a, b in raw_spans if b - a >= min_dur_s]
    if not raw_spans:
        return [], info

    dur_total = len(audio) / RATE
    padded = [(max(0.0, a - pad_s), min(dur_total, b + pad_s)) for a, b in raw_spans]

    merged: list[list[float]] = [list(padded[0])]
    for a, b in padded[1:]:
        if a - merged[-1][1] <= merge_gap_s and b - merged[-1][0] <= max_chunk_s:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    # Split any continuous stretch longer than max_chunk_s at its lowest-energy pause
    chunks: list[tuple[float, float]] = []
    for a, b in merged:
        while b - a > max_chunk_s:
            f0 = int((a + min(18.0, max_chunk_s * 0.65)) / HOP_S)
            f1 = min(len(rms) - 1, int((a + max_chunk_s) / HOP_S))
            if f1 > f0:
                cut_f = f0 + int(np.argmin(rms[f0 : f1 + 1]))
                cut_s = max(a + 5.0, cut_f * HOP_S)
            else:
                cut_s = a + max_chunk_s
            chunks.append((round(a, 3), round(cut_s, 3)))
            a = cut_s
        chunks.append((round(a, 3), round(b, 3)))

    return chunks, info


def detect_language_multiwindow(
    model,
    audios: list[np.ndarray],
    max_windows: int = 5,
) -> tuple[str, list[dict[str, Any]]]:
    """Sample up to `max_windows` active 30s windows and decide meeting language.

    Biased safely for Arabic+English code-switching: if Arabic is the top language in
    any sampled window (or >= 0.30 probability in >= 20% of windows), return 'ar' so
    Whisper never silently translates Arabic into English. Otherwise return the
    highest-scoring language (e.g. 'en' for English-only meetings).
    """
    from mlx_audio.stt.models.whisper.audio import N_FRAMES, log_mel_spectrogram, pad_or_trim

    win_samples = 30 * RATE
    candidates: list[tuple[float, np.ndarray]] = []

    for audio in audios:
        if len(audio) < RATE:
            continue
        if len(audio) <= win_samples:
            rms = float(np.sqrt(np.mean(audio**2)))
            if rms > 0.005:
                candidates.append((rms, audio))
            continue
        for start in range(0, len(audio) - RATE * 3, win_samples):
            chunk = audio[start : start + win_samples]
            rms = float(np.sqrt(np.mean(chunk**2)))
            if rms > 0.01:
                candidates.append((rms, chunk))
        if len(candidates) >= max_windows:
            break  # primary track already has plenty of active windows

    if not candidates:
        return "en", []

    # Spread samples evenly across all active windows so late language switches are caught.
    if len(candidates) > max_windows:
        idxs = np.linspace(0, len(candidates) - 1, max_windows, dtype=int)
        sampled = [candidates[int(i)] for i in idxs]
    else:
        sampled = candidates

    details: list[dict[str, Any]] = []
    totals: dict[str, float] = {}
    ar_top_count = 0
    ar_strong_count = 0

    for rms, chunk in sampled:
        mel = log_mel_spectrogram(chunk, n_mels=model.dims.n_mels)
        mel_seg = pad_or_trim(mel, N_FRAMES, axis=-2).astype(model.dtype)
        _, probs = model.detect_language(mel_seg)
        top_lang = max(probs, key=probs.get)
        p_ar = float(probs.get("ar", 0.0))
        if top_lang == "ar":
            ar_top_count += 1
        if p_ar >= 0.30:
            ar_strong_count += 1
        for k, v in probs.items():
            totals[k] = totals.get(k, 0.0) + float(v)
        top3 = sorted(probs.items(), key=lambda kv: -kv[1])[:3]
        details.append(
            {
                "rms": round(rms, 4),
                "top": top_lang,
                "probs": {k: round(float(v), 3) for k, v in top3},
            }
        )

    n = len(sampled)
    if ar_top_count >= 1 or (ar_strong_count / n) >= 0.20:
        return "ar", details
    best_lang = max(totals, key=totals.get) if totals else "en"
    return best_lang, details


def collapse_inline_repetitions(text: str) -> str:
    """Collapse any 1-to-6-word phrase repeated >= 3 times consecutively inside one segment."""
    words = text.split()
    if len(words) < 3:
        return text
    out: list[str] = []
    i = 0
    n = len(words)
    while i < n:
        collapsed = False
        max_k = min(6, (n - i) // 3)
        for k in range(1, max_k + 1):
            phrase = [normalize_text(w) for w in words[i : i + k]]
            if not any(phrase):
                continue
            reps = 1
            while i + (reps + 1) * k <= n:
                nxt = [normalize_text(w) for w in words[i + reps * k : i + (reps + 1) * k]]
                if nxt == phrase:
                    reps += 1
                else:
                    break
            if reps >= 3:
                out.extend(words[i : i + k])
                i += reps * k
                collapsed = True
                break
        if not collapsed:
            out.append(words[i])
            i += 1
    return " ".join(out)


def is_hallucination_text(text: str) -> bool:
    """Return True if text matches a known Whisper subtitle hallucination or garbage script."""
    if not text or FOREIGN_RE.search(text):
        return True
    norm = normalize_text(text)
    if not norm:
        return True
    if norm in HALLUCINATION_EXACT:
        return True
    for pat in HALLUCINATION_SUBSTRINGS:
        if pat in norm:
            return True
    return False


def clean_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter Whisper hallucinations, low-confidence garbage, and consecutive repetition loops."""
    filtered: list[dict[str, Any]] = []
    for seg in segments:
        txt = collapse_inline_repetitions(" ".join(str(seg.get("text", "")).split()))
        if not txt or is_hallucination_text(txt):
            continue

        avg_lp = float(seg.get("avg_logprob", 0.0))
        cr = float(seg.get("compression_ratio", 1.0))
        nsp = float(seg.get("no_speech_prob", 0.0))
        dur = max(0.0, float(seg["end"]) - float(seg["start"]))

        # Drop clear decoder failures (typically t=1.0 fallback garbage)
        if avg_lp < -1.25:
            continue
        if cr > 2.6:
            continue
        if nsp > 0.75 and avg_lp < -0.8:
            continue

        norm = normalize_text(txt)
        words = norm.split()
        # Drop suspicious isolated 1-2 word Whisper silence hallucinations (e.g. stray "شكرا" on a breath)
        if norm in SUSPECT_SHORT_HALLUCINATIONS:
            if dur > 8.0 or (cr < 0.55 and len(words) <= 2):
                continue

        entry = dict(seg)
        entry["text"] = txt
        entry["_norm"] = norm
        filtered.append(entry)

    # Collapse consecutive identical segments from the same speaker (decoding loops)
    deduped: list[dict[str, Any]] = []
    i = 0
    while i < len(filtered):
        j = i + 1
        while j < len(filtered) and filtered[j]["_norm"] == filtered[i]["_norm"]:
            j += 1
        run_len = j - i
        seg = filtered[i]
        # If a short phrase looped >= 3 times consecutively, keep just one copy unless it's suspect
        if run_len >= 3 and seg["_norm"] in SUSPECT_SHORT_HALLUCINATIONS:
            i = j
            continue
        if run_len >= 2 and len(seg["_norm"].split()) <= 5:
            # Merge/collapse repeated burst into a single segment
            seg = dict(seg)
            seg["end"] = filtered[j - 1]["end"]
            deduped.append(seg)
            i = j
            continue
        deduped.append(seg)
        i += 1

    for s in deduped:
        s.pop("_norm", None)
    return deduped


def _segment_rms(audio: np.ndarray | None, start: float, end: float) -> float:
    if audio is None or len(audio) == 0:
        return 0.0
    s0 = max(0, int(start * RATE))
    e0 = min(len(audio), int(end * RATE))
    if e0 <= s0:
        return 0.0
    return float(np.sqrt(np.mean(audio[s0:e0] ** 2)))


NO_ECHO = 0.05     # loudness of the microphone while the others talk, against theirs: below this they are not in it
SAME_TIME = 0.5    # an echo comes while its original is heard: at least so much of it
LATE_S = 0.6       # and at most so much later (a loudspeaker over Bluetooth)


def heard_meanwhile(me: np.ndarray, others: np.ndarray, start: float, end: float) -> float:
    """Of the time in which the microphone hears something between start and end, the part in which the others were
    heard too, or a moment before."""
    a, b = int(max(0.0, start) / HOP_S), int(end / HOP_S) + 1
    mine, late = _rms_frames(me[a * HOP_SAMPLES:b * HOP_SAMPLES]), int(LATE_S / HOP_S)
    from_ = max(0, a - late)
    theirs = _rms_frames(others[from_ * HOP_SAMPLES:b * HOP_SAMPLES]) > 0.008
    if not len(mine) or not theirs.any():
        return 0.0
    loud = np.flatnonzero(mine > max(0.0008, 0.25 * float(np.percentile(mine, 90))))
    if not len(loud):
        return 0.0
    return float(np.mean([bool(theirs[max(0, k + a - from_ - late):k + a - from_ + 1].any()) for k in loud]))


def filter_echo_segments(
    me_segs: list[dict[str, Any]],
    others_segs: list[dict[str, Any]],
    mic_audio: np.ndarray | None = None,
    sys_audio: np.ndarray | None = None,
    echo_ratio: float = 0.0,
) -> tuple[list[dict[str, Any]], int]:
    """Leaves out of his own lines what the microphone picked up from the loudspeakers. An echo is heard while its
    original is; what he says in a pause of the others stays, whatever its words. (Without the sound only the words are
    compared.)"""
    if not me_segs or not others_segs:
        return me_segs, 0

    kept: list[dict[str, Any]] = []
    sound = mic_audio is not None and sys_audio is not None
    for m in me_segs:
        start, end = float(m["start"]), float(m["end"])
        near = [o for o in others_segs if float(o["end"]) >= start - 2.0 and float(o["start"]) <= end + 2.0]
        together = heard_meanwhile(mic_audio, sys_audio, start, end) if sound else SAME_TIME
        if not near or together < SAME_TIME:
            kept.append(m)
            continue
        if sound:
            mic_r, sys_r = _segment_rms(mic_audio, start, end), _segment_rms(sys_audio, start, end)
            if echo_ratio < NO_ECHO and mic_r > 0.15 * sys_r:  # with headphones: far louder than what leaks out of them
                kept.append(m)
                continue
            if echo_ratio >= NO_ECHO and sys_r > 0.02 and mic_r < max(echo_ratio * 1.6, 0.58) * sys_r:
                continue  # no louder than the echo is: also one that was understood as something else
        if not repeats(m["text"], [o["text"] for o in near], together):
            kept.append(m)
    return kept, len(me_segs) - len(kept)


def word_times(model, chunk: np.ndarray, segments: list[dict[str, Any]], language: str | None) -> list[list]:
    """When each word of the finished segments was said: for each segment, [[start, end, word], ...] in the chunk's time.

    Worked out after the text is final. Whisper's own `word_timestamps` also decides from it where to listen next,
    which changes the text, and telling speakers apart must not change what the notes say was said.
    """
    from mlx_audio.stt.models.whisper.audio import HOP_LENGTH, N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
    from mlx_audio.stt.models.whisper.timing import add_word_timestamps

    out: list[list] = [[] for _ in segments]
    windows: dict[int, list[int]] = {}
    for i, seg in enumerate(segments):
        if seg.get("tokens"):
            windows.setdefault(int(seg["seek"]), []).append(i)
    mel = log_mel_spectrogram(chunk, n_mels=model.dims.n_mels, padding=N_SAMPLES)
    tokenizer = model.get_tokenizer(language=language, task="transcribe")
    said_until = 0.0
    for seek, idxs in sorted(windows.items()):
        copies = [dict(segments[i]) for i in idxs]  # the call below moves their start and end
        add_word_timestamps(
            segments=copies,
            model=model,
            tokenizer=tokenizer,
            mel=pad_or_trim(mel[seek : seek + N_FRAMES], N_FRAMES, axis=-2).astype(model.dtype),
            num_frames=min(N_FRAMES, len(chunk) // HOP_LENGTH - seek),
            last_speech_timestamp=said_until,
        )
        said_until = float(copies[-1]["end"])
        for i, c in zip(idxs, copies):
            out[i] = [[float(w["start"]), float(w["end"]), w["word"]] for w in c.get("words", [])]
    return out


def transcribe_track(
    audio: np.ndarray,
    model,
    *,
    language: str | None = "ar",
    ref_sys: np.ndarray | None = None,
    initial_prompt: str | None = None,
    word_timestamps: bool = False,
    who: str | None = None,
    when: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Chunk an audio track into speech regions and transcribe each with MLX Whisper."""
    t0 = time.time()
    chunks, chunk_info = detect_speech_spans(audio, ref_sys=ref_sys)
    raw_segs: list[dict[str, Any]] = []

    for a, b in chunks:
        s0, e0 = int(a * RATE), int(b * RATE)
        chunk = audio[s0:e0]
        if len(chunk) < int(0.25 * RATE):
            continue
        result = model.generate(
            chunk,
            language=language,
            task="transcribe",
            temperature=(0.0, 0.2, 0.4, 0.6),
            condition_on_previous_text=False,
            compression_ratio_threshold=2.4,
            logprob_threshold=-1.0,
            no_speech_threshold=0.6,
            word_timestamps=word_timestamps,
            initial_prompt=initial_prompt,
            verbose=None,
        )
        words: list[list] = []
        if when and result.segments:
            try:
                words = word_times(model, chunk, result.segments, language)
            except Exception as exc:  # noqa: BLE001  the text matters more than when each word was said
                print(f"no word times at {a:.0f}s: {exc}", file=sys.stderr)
        for n, seg in enumerate(result.segments or []):
            text = " ".join(str(seg.get("text", "")).split())
            if not text:
                continue
            seg_start = min(b, a + max(0.0, float(seg.get("start", 0.0))))
            seg_end = min(b, a + max(0.0, float(seg.get("end", 0.0))))
            if seg_end <= seg_start:
                seg_end = min(b, seg_start + 0.5)
            item: dict[str, Any] = {
                "start": round(seg_start, 3),
                "end": round(seg_end, 3),
                "text": text,
                "avg_logprob": round(float(seg.get("avg_logprob", 0.0)), 3),
                "compression_ratio": round(float(seg.get("compression_ratio", 1.0)), 3),
                "no_speech_prob": round(float(seg.get("no_speech_prob", 0.0)), 3),
            }
            if who is not None:
                item["who"] = who
            if n < len(words) and words[n]:
                item["words"] = [[round(a + s, 2), round(a + e, 2), w] for s, e, w in words[n]]
            raw_segs.append(item)

    cleaned = clean_segments(raw_segs)
    stats = {
        **chunk_info,
        "chunks": len(chunks),
        "speech_s": round(sum(b - a for a, b in chunks), 1),
        "raw_segments": len(raw_segs),
        "cleaned_segments": len(cleaned),
        "wall_s": round(time.time() - t0, 2),
    }
    return cleaned, stats


def transcribe_session(
    *,
    mic_path: str | Path | None = None,
    system_path: str | Path | None = None,
    language: str | None = None,
    model=None,
    model_path: str | Path = MODEL_DIR,
    initial_prompt: str | None = None,
    word_timestamps: bool = False,
    system_word_times: bool = False,
) -> dict[str, Any]:
    """Transcribe a paired (mic + system) meeting session end-to-end.

    `system_word_times` adds "words" to the segments of the others: speakers.py needs them to split a segment in
    which one person stops and another begins.
    """
    t_total = time.time()
    t_load = time.time()
    if model is None:
        model = load_model(model_path)
    load_s = round(time.time() - t_load, 2)

    mic_audio = load_audio_mono16k(mic_path) if mic_path and Path(mic_path).is_file() else None
    sys_audio = load_audio_mono16k(system_path) if system_path and Path(system_path).is_file() else None

    dur_mic = len(mic_audio) / RATE if mic_audio is not None else 0.0
    dur_sys = len(sys_audio) / RATE if sys_audio is not None else 0.0
    duration = max(dur_mic, dur_sys)

    lang_details: list[dict[str, Any]] = []
    if language is None:
        # Prefer system audio for language ID (cleaner, typically more speech); include mic as fallback
        lang_sources = [a for a in (sys_audio, mic_audio) if a is not None and len(a) > 0]
        chosen_lang, lang_details = detect_language_multiwindow(model, lang_sources)
    else:
        chosen_lang = language

    others_segs: list[dict[str, Any]] = []
    others_stats: dict[str, Any] = {}
    if sys_audio is not None and len(sys_audio) > 0:
        others_segs, others_stats = transcribe_track(
            sys_audio,
            model,
            language=chosen_lang,
            initial_prompt=initial_prompt,
            word_timestamps=word_timestamps,
            who="Others",
            when=system_word_times,
        )

    me_segs: list[dict[str, Any]] = []
    me_stats: dict[str, Any] = {}
    echo_dropped = 0
    if mic_audio is not None and len(mic_audio) > 0:
        me_segs, me_stats = transcribe_track(
            mic_audio,
            model,
            language=chosen_lang,
            ref_sys=sys_audio,
            initial_prompt=initial_prompt,
            word_timestamps=word_timestamps,
            who="Me",
        )
        me_segs, echo_dropped = filter_echo_segments(
            me_segs,
            others_segs,
            mic_audio=mic_audio,
            sys_audio=sys_audio,
            echo_ratio=float(me_stats.get("echo_ratio", 0.0)),
        )

    # Strip internal diagnostic metrics from final segment dicts unless needed? Keep minimal clean fields
    def _public_seg(s: dict[str, Any]) -> dict[str, Any]:
        out = {"start": s["start"], "end": s["end"], "text": s["text"]}
        for k in ("who", "words"):
            if k in s:
                out[k] = s[k]
        return out

    me_pub = [_public_seg(s) for s in me_segs]
    others_pub = [_public_seg(s) for s in others_segs]
    combined = sorted(me_pub + others_pub, key=lambda x: x["start"])

    return {
        "language": chosen_lang,
        "duration": round(duration, 2),
        "me": me_pub,
        "others": others_pub,
        "segments": combined,
        "stats": {
            "load_s": load_s,
            "total_s": round(time.time() - t_total, 2),
            "language_windows": lang_details,
            "others": others_stats,
            "me": {**me_stats, "echo_dropped_l2": echo_dropped},
        },
    }


def mmss(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60:02d}:{total % 60:02d}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Batch MLX Whisper turbo transcription for Righthand meetings"
    )
    ap.add_argument("paths", nargs="*", help="Standalone WAV or raw 16 kHz mono s16le .pcm files")
    ap.add_argument("--mic", default=None, help="Mic track (.pcm or .wav) for paired meeting mode")
    ap.add_argument("--system", default=None, help="System track (.pcm or .wav) for paired meeting mode")
    ap.add_argument("--session", default=None, help="Meeting session directory containing mic.pcm/system.pcm")
    ap.add_argument("--language", default="auto", help="ISO code (e.g. ar, en) or 'auto' (default: auto)")
    ap.add_argument("--model", "--model-path", dest="model", default=MODEL_DIR,
                    help="Local combined MLX Whisper model directory")
    ap.add_argument("--prompt", default=None, help="Optional short initial prompt")
    ap.add_argument("--words", action="store_true", help="Compute word timestamps")
    ap.add_argument("--system-word-times", action="store_true",
                    help="Say when each word of the system track was said, without changing its text")
    ap.add_argument("--json-out", default=None, help="Write JSON output to path (or '-' for stdout)")
    args = ap.parse_args(argv)

    language = None if args.language.lower() in ("auto", "", "none") else args.language

    # Resolve --session shorthand
    mic_path = args.mic
    sys_path = args.system
    if args.session:
        sdir = Path(args.session).expanduser()
        for ext in (".pcm", ".wav"):
            if not mic_path and (sdir / f"mic{ext}").is_file():
                mic_path = str(sdir / f"mic{ext}")
            if not sys_path and (sdir / f"system{ext}").is_file():
                sys_path = str(sdir / f"system{ext}")

    # Paired session mode
    if mic_path or sys_path:
        try:
            res = transcribe_session(
                mic_path=mic_path,
                system_path=sys_path,
                language=language,
                model_path=args.model,
                initial_prompt=args.prompt,
                word_timestamps=args.words,
                system_word_times=args.system_word_times,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"batch_mlx FAILED: {exc}", file=sys.stderr)
            return 2

        if args.json_out == "-":
            sys.stdout.write(json.dumps(res, ensure_ascii=False))
            sys.stdout.flush()
        else:
            if args.json_out:
                Path(args.json_out).write_text(
                    json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8"
                )
            st = res["stats"]
            print(
                f"=== session: lang={res['language']}, dur={mmss(res['duration'])}, "
                f"Me={len(res['me'])}, Others={len(res['others'])}, "
                f"wall={st['total_s']:.1f}s (load {st['load_s']:.1f}s) ===",
                file=sys.stderr,
            )
            for seg in res["segments"]:
                print(f"[{mmss(seg['start'])}] {seg['who']}: {seg['text']}")
        return 0

    # Standalone positional file(s) mode
    if not args.paths:
        ap.error("provide either --mic/--system/--session or one or more audio paths")

    try:
        t0 = time.time()
        model = load_model(args.model)
        load_s = time.time() - t0
    except Exception as exc:  # noqa: BLE001
        print(f"model load FAILED: {exc}", file=sys.stderr)
        return 2

    all_out: dict[str, list[dict[str, Any]]] = {}
    for raw in args.paths:
        src = Path(raw).expanduser()
        if not src.is_file():
            print(f"skip {src}: not a file", file=sys.stderr)
            continue
        audio = load_audio_mono16k(src)
        chosen_lang = language
        if chosen_lang is None:
            chosen_lang, _ = detect_language_multiwindow(model, [audio])
        segs, stats = transcribe_track(
            audio,
            model,
            language=chosen_lang,
            initial_prompt=args.prompt,
            word_timestamps=args.words,
        )
        pub = [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in segs]
        dur = len(audio) / RATE
        rate = f"{dur / stats['wall_s']:.1f}x" if stats["wall_s"] else "n/a"
        print(
            f"=== {src.name}: lang={chosen_lang}, {len(pub)} segs, audio {mmss(dur)}, "
            f"wall {stats['wall_s']:.1f}s ({rate}), load {load_s:.1f}s ==="
        )
        for seg in pub:
            print(f"{mmss(seg['start'])}-{mmss(seg['end'])} {seg['text']}")
        all_out[str(src)] = pub

    if args.json_out and all_out:
        payload = json.dumps(all_out, ensure_ascii=False, indent=1)
        if args.json_out == "-":
            sys.stdout.write(payload)
            sys.stdout.flush()
        else:
            Path(args.json_out).write_text(payload, encoding="utf-8")
            print(f"wrote {args.json_out}", file=sys.stderr)
    return 0 if all_out else 1


if __name__ == "__main__":
    sys.exit(main())

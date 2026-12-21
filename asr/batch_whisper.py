#!/usr/bin/env python3
"""Batch transcription prototype for Righthand meeting audio using whisperkit-cli.

Standalone and stdlib-only (no mlx, no numpy): it shells out to the Homebrew
`whisperkit-cli` binary with the local CoreML large-v3 model, so it can transcribe
a whole saved meeting offline without loading anything into the speech service.

Input:  a 16 kHz mono s16le WAV, or a raw `.pcm` file (the Righthand recorder's
        `<session>/mic.pcm` / `system.pcm` format). Raw PCM is wrapped in a WAV
        header in a temp dir first, because whisperkit-cli refuses bare PCM.
Output: list of {"start": float, "end": float, "text": str} (seconds from file start).

Usage:
    python3 batch_whisper.py <wav-or-pcm> [more ...] [--language ar] [--model-path DIR]
    python3 batch_whisper.py system.pcm mic.pcm --language ar
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CLI = os.environ.get("RIGHTHAND_WHISPER_CLI", "/opt/homebrew/bin/whisperkit-cli")
MODEL_DIR = os.environ.get(
    "RIGHTHAND_WHISPER_MODEL",
    str(
        Path.home()
        / "Documents/huggingface/models/argmaxinc/whisperkit-coreml/openai_whisper-large-v3"
    ),
)
RATE = 16000
CHANNELS = 1
BITS = 16

# Whisper emits <|startoftranscript|>, <|ar|>, <|transcribe|>, <|12.34|>, <|endoftext|> ...
SPECIAL_TOKEN = re.compile(r"<\|[^|<>]*\|>")


def pcm_to_wav(pcm_path: str | Path, wav_path: str | Path, rate: int = RATE) -> Path:
    """Write a 44-byte-header WAV (mono s16le) around a raw PCM file, streaming."""
    pcm_path, wav_path = Path(pcm_path), Path(wav_path)
    data_bytes = pcm_path.stat().st_size
    data_bytes -= data_bytes % (CHANNELS * BITS // 8)  # whole samples only
    block_align = CHANNELS * BITS // 8
    header = (
        b"RIFF"
        + struct.pack("<I", 36 + data_bytes)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, CHANNELS, rate, rate * block_align, block_align, BITS)
        + b"data"
        + struct.pack("<I", data_bytes)
    )
    with open(pcm_path, "rb") as src, open(wav_path, "wb") as dst:
        dst.write(header)
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            dst.write(chunk)
    return wav_path


def _extract_json(text: str):
    """Pull the JSON document out of stdout that may be wrapped in progress noise."""
    text = text.strip()
    if not text:
        raise ValueError("empty output")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Balanced-scan from the first { or [ so trailing/leading logs are ignored.
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    return json.loads(text[start : i + 1])
    raise ValueError(f"no JSON object found in output: {text[:200]!r}")


def _clean(piece: str) -> str:
    return " ".join(SPECIAL_TOKEN.sub(" ", piece).split())


def transcribe_wav(
    wav_path: str | Path,
    language: str | None = None,
    model_path: str | Path = MODEL_DIR,
    timeout: float | None = None,
) -> list[dict]:
    """Transcribe one WAV with whisperkit-cli and return [{"start","end","text"}]."""
    wav_path = Path(wav_path)
    with tempfile.TemporaryDirectory(prefix="righthand-whisper-") as outdir:
        cmd = [
            CLI, "transcribe",
            "--audio-path", str(wav_path),
            "--model-path", str(model_path),
            "--skip-special-tokens",
            "--report",
            "--report-path", outdir,
        ]
        if language:
            cmd += ["--language", language]
        env = dict(os.environ, HF_HUB_OFFLINE="1")
        proc = subprocess.run(
            cmd, capture_output=True, text=True, env=env, timeout=timeout
        )
        # whisperkit-cli 1.1.1 writes <stem>.json via --report; if a future CLI
        # prints the same document on stdout instead, fall back to scanning it.
        report = Path(outdir) / (wav_path.stem + ".json")
        if report.exists():
            doc = json.loads(report.read_text(encoding="utf-8"))
        else:
            try:
                doc = _extract_json(proc.stdout or "")
            except ValueError:
                err = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(
                    f"whisperkit-cli produced no report for {wav_path} "
                    f"(exit {proc.returncode}): {err[-800:]}"
                ) from None

    segments = doc.get("segments") if isinstance(doc, dict) else doc
    if not isinstance(segments, list):
        raise RuntimeError(f"unexpected report shape: {type(doc).__name__}")

    out = []
    for seg in segments:
        text = _clean(seg.get("text", ""))
        if not text:
            continue
        out.append(
            {
                "start": round(float(seg.get("start", 0.0)), 3),
                "end": round(float(seg.get("end", 0.0)), 3),
                "text": text,
            }
        )
    return out


def mmss(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60:02d}:{total % 60:02d}"


def _prepare(path: Path, workdir: Path | None, keep_wav: bool) -> tuple[Path, Path | None]:
    """Return (wav_path, temp_wav_to_delete_or_None) for a wav or pcm input."""
    if path.suffix.lower() == ".pcm":
        target_dir = workdir if workdir else Path(tempfile.mkdtemp(prefix="righthand-whisper-"))
        target_dir.mkdir(parents=True, exist_ok=True)
        wav = pcm_to_wav(path, target_dir / (path.stem + ".wav"))
        return wav, (None if keep_wav else wav)
    return path, None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Batch Whisper transcription of Righthand meeting audio")
    ap.add_argument("paths", nargs="+", help="WAV or raw 16 kHz mono s16le .pcm files")
    ap.add_argument("--language", default=None, help="ISO code, e.g. ar (default: auto-detect)")
    ap.add_argument("--model-path", default=MODEL_DIR, help="CoreML model directory")
    ap.add_argument("--workdir", default=None, help="Where to put converted WAVs (default: tempdir)")
    ap.add_argument("--keep-wav", action="store_true", help="Keep converted WAVs")
    ap.add_argument("--json-out", default=None, help="Also write the segments to this JSON file")
    args = ap.parse_args(argv)

    all_out: dict[str, list[dict]] = {}
    for raw in args.paths:
        src = Path(raw).expanduser()
        if not src.is_file():
            print(f"skip {src}: not a file", file=sys.stderr)
            continue
        wav, cleanup = _prepare(src, Path(args.workdir) if args.workdir else None, args.keep_wav)
        started = time.time()
        try:
            segs = transcribe_wav(wav, language=args.language, model_path=args.model_path)
        except Exception as exc:  # keep going on the other track
            print(f"{src.name}: FAILED {exc}", file=sys.stderr)
            continue
        finally:
            if cleanup is not None:
                cleanup.unlink(missing_ok=True)
        elapsed = time.time() - started
        duration = segs[-1]["end"] if segs else 0.0
        rate = f"{duration / elapsed:.2f}x realtime" if elapsed else "n/a"
        print(f"=== {src.name}: {len(segs)} segments, audio {mmss(duration)}, "
              f"wall {elapsed:.1f}s ({rate})")
        for seg in segs:
            print(f"{mmss(seg['start'])}-{mmss(seg['end'])} {seg['text']}")
        all_out[str(src)] = segs

    if args.json_out and all_out:
        Path(args.json_out).write_text(
            json.dumps(all_out, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"wrote {args.json_out}", file=sys.stderr)
    return 0 if all_out else 1


if __name__ == "__main__":
    sys.exit(main())

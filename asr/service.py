"""Local speech service for Righthand: dictation, live meeting copilot, meeting notes.

127.0.0.1:8752, stdlib HTTP. All MLX work runs on one worker thread (MLX is not thread-safe).

Dictation
  POST /dictate?clean=0|1      body: WAV bytes -> {"text", "ms"}; &style=tidy|plain&edits=1: see dictation.py
  GET  /words; POST /words {"learn", "heard"?} or {"forget"}    his names and terms, for the recogniser
Meetings (the Righthand app records <session>/mic.pcm and system.pcm: raw int16 LE mono 16 kHz, plus meta.json)
  POST /meeting/start {"dir"}  start live captions + suggestions for that session
  POST /meeting/stop  {"dir"}  stop live work, queue the final transcript + notes
  POST /meeting       {"dir"}  (re)process a finished session
  GET  /again; POST /again {"write": [sessions] or "older"} ...   finished meetings written up again: again.py
  GET  /live                   captions, suggestions, last answer for the active session
  POST /live/ask      {"q"}    answer a question from the transcript so far -> {"answer"}
  POST /live/suggest           refresh suggestions now
Subtitles for whatever the Mac plays (subtitles.py)
  POST /subtitles/sound?to=en|ar|&after=n   body: raw int16 LE mono 16 kHz -> the lines after n; POST /subtitles/stop
  GET  /subtitles              whether they are on, and why they are not translated: never what they say
GET /status

Final notes go to MEETINGS_DIR as "<YYYY-MM-DD HHMM> <App> - <title>.md": summary, decisions and action items
from the local LLM (127.0.0.1:8750), then the timestamped transcript (Me = your mic, Others = system audio, or
their names where the call window showed who was talking: onscreen.py; or Speaker 1, Speaker 2 ... where several
people were heard: speakers.py).
"""
from __future__ import annotations

import base64
import difflib
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from concurrent.futures import Future
from dataclasses import asdict, dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's folder
import again  # noqa: E402
import dictation  # noqa: E402
import echo  # noqa: E402
import onscreen  # noqa: E402
import remote  # noqa: E402
import speakers  # noqa: E402
import subtitles  # noqa: E402

PORT = int(os.environ.get("RIGHTHAND_ASR_PORT", "8752"))
LLM_URL = os.environ.get("RIGHTHAND_LLM_URL", "http://127.0.0.1:8750/v1/chat/completions")
AGENT_URL = os.environ.get("RIGHTHAND_AGENT_URL", "http://127.0.0.1:8753")  # LLM + tools (GitHub, past meetings)
ASR_MODEL = os.environ.get("RIGHTHAND_ASR_MODEL", "mlx-community/Qwen3-ASR-1.7B-8bit")
BATCH_ASR_MODEL = os.environ.get("RIGHTHAND_BATCH_ASR_MODEL", "")  # a folder holding whisper-large-v3-turbo for MLX; the installer sets it
BATCH_SCRIPT = Path(__file__).resolve().with_name("batch_mlx.py")
BATCH_TIMEOUT_S = int(os.environ.get("RIGHTHAND_BATCH_TIMEOUT_S", "3600"))
SPEAKER_MODEL = os.environ.get("RIGHTHAND_SPEAKER_MODEL", "aufklarer/SpeechBrain-ECAPA-VoxCeleb-20M-MLX")  # "" turns telling speakers apart off
SPEAKER_TIMEOUT_S = 600
VAD_MODEL = "mlx-community/silero-vad"
MEETINGS_DIR = Path(os.environ.get("RIGHTHAND_MEETINGS_DIR", str(Path.home() / "Documents" / "Meetings")))
CONFIG_DIR = Path.home() / ".config" / "righthand"
HOTWORDS_FILE = CONFIG_DIR / "hotwords.txt"
CONTEXT_FILE = CONFIG_DIR / "copilot-context.md"


def _owner() -> str:
    """What to call the person this Mac belongs to: "owner" in config.json, else the macOS account's first name."""
    try:
        name = str(json.loads((CONFIG_DIR / "config.json").read_text()).get("owner") or "").strip()
    except (OSError, ValueError):
        name = ""
    if not name:
        try:
            import pwd
            name = (pwd.getpwuid(os.getuid()).pw_gecos or "").split(",")[0].split()[0]
        except (KeyError, IndexError, OSError):
            name = ""
    return name or "the user"


OWNER = _owner()


def personal(prompt: str) -> str:
    """The prompts below call the owner "he". The owner's name goes in his place before a model reads them, so they
    are right whoever that is (as core.by_name does for the assistant)."""
    text = re.sub(r"\b(He|he|Him|him|His|his)\b", lambda m: OWNER + "'s" if m.group(1).lower() == "his" else OWNER, prompt)
    return text.replace("__OWNER__", OWNER)


def copilot_groups() -> list[str]:
    """The sources the meeting copilot may read, as chosen in Settings > Connections (all of them by default)."""
    every = ["github", "meetings", "notes"]
    try:
        chosen = json.loads((CONFIG_DIR / "config.json").read_text()).get("copilot_sources")
    except (OSError, ValueError):
        chosen = None
    return every if chosen is None else [g for g in every if g in chosen]


def suggest_tools() -> list[str]:
    return SUGGEST_TOOLS if "github" in copilot_groups() else []
RATE = 16000
MAX_SEG_S = 25.0       # ASR chunk ceiling
JOIN_GAP_S = 0.6       # VAD segments closer than this are one utterance
TURN_GAP_S = 2.0       # same speaker, gap below this -> same live transcript paragraph
BATCH_TURN_GAP_S = 4.5 # same speaker, gap below this -> same final transcript paragraph
BATCH_MAX_TURN_CHARS = 900
MIN_MEETING_AUDIO_S = 15.0
MIN_MEETING_WORDS = 15
SUMMARY_MAX_CHARS = 90000
LIVE_TAIL_S = 0.7      # silence after speech before a live utterance is committed
KEEPWARM_S = 15        # idle seconds between tiny transcriptions that keep the speech models in memory
SUGGEST_EVERY_S = 45   # periodic suggestion refresh while people talk
LIVE_TICK_S = 0.5      # how often the live tracks are checked for finished utterances
STATEMENT_GAP_S = 8    # minimum seconds between suggestion runs triggered by statements (not questions)
QUESTION_DELAY_S = 0.2 # wait this long after a question from the others before suggesting
SUGGEST_TOOLS = ["github_search", "github_view", "github_repo"]  # live suggestions: quick lookups only (views of open work are pre-fetched)
QUESTION_RE = re.compile(r"[?؟]\s*$")


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def hotwords() -> list[str]:
    return dictation.terms()  # his words, without what each is often heard as


# The owner and the people he talks to mix Arabic and English inside one sentence. Left alone, the recognizer picks
# one language per utterance and writes everything in that script ("printing PR" -> "بالطباعة بيأر", "mute" -> "ميود").
ASR_TERMS = ["PR", "pull request", "printing", "settings", "merge", "branch", "deploy", "release", "bug", "feature", "issue",
             "review", "backend", "frontend", "API", "app", "mute", "mic", "laptop", "meeting", "GitHub", "Teams", "Google Meet"]
ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")
# Scripts nobody here speaks: when they show up it is the recognizer inventing text from noise.
FOREIGN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0400-\u04ff\u0e00-\u0e7f\u0900-\u097f]")


def asr_context() -> str:
    terms = ", ".join(dict.fromkeys(ASR_TERMS + hotwords()))
    return ("This is a work conversation between Arabic speakers (Levantine and Gulf dialects) who constantly mix English into "
            "Arabic sentences. Write Arabic words in Arabic script and keep every English word, technical term and name in "
            "English letters exactly as spoken; never translate them into Arabic and never spell them with Arabic letters. "
            f"Common terms: {terms}.")


def user_context() -> str:
    """The profile, and what the owner has asked the assistant to remember (agent/memory.py keeps that file)."""
    try:
        text = CONTEXT_FILE.read_text().strip()
    except OSError:
        text = ""
    try:
        kept = [line for line in (CONFIG_DIR / "memory.md").read_text(errors="replace").splitlines() if line.startswith("- ")]
    except OSError:
        kept = []
    while sum(len(line) + 1 for line in kept) > 2000:  # the newest that fit
        kept.pop(0)
    return (text + ("\n\nWorth remembering:\n" + "\n".join(kept) if kept else "")).strip()


def clean_text(text: str) -> str:
    t = (text or "").strip()
    if "<asr_text>" in t:
        t = t.split("<asr_text>", 1)[1]
    return " ".join(t.split())


def resample(audio: np.ndarray, sr: int) -> np.ndarray:
    if sr == RATE or not len(audio):
        return audio
    n = int(round(len(audio) * RATE / sr))
    return np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)


def load_audio(src) -> np.ndarray:
    if isinstance(src, Path) and src.suffix == ".pcm":
        return np.fromfile(src, dtype="<i2").astype(np.float32) / 32768.0
    audio, sr = sf.read(src, dtype="float32", always_2d=True)
    return resample(audio.mean(axis=1), sr)


# ---------------------------------------------------------------------------------------------- models

class Worker:
    """Single thread that owns the MLX models. Dictation jumps the queue ahead of meeting work."""

    def __init__(self) -> None:
        self.q: queue.PriorityQueue = queue.PriorityQueue()
        self.n = 0
        self.lock = threading.Lock()
        self.asr = None
        self.vad = None
        self.ready = False
        if os.environ.get("RIGHTHAND_SPEECH_WORKER") != "off":  # again.py needs none
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        from mlx_audio.stt.utils import load_model as load_stt
        from mlx_audio.vad import load_model as load_vad

        t0 = time.time()
        self.asr = load_stt(ASR_MODEL)
        self.vad = load_vad(VAD_MODEL)
        self._transcribe(np.zeros(RATE, dtype=np.float32))  # warm up kernels
        self.ready = True
        log(f"models ready in {time.time() - t0:.1f}s")
        try:  # let MLX keep these models resident (see llm/serve_backend.py for why this is needed)
            import mlx.core as mx
            mx.set_wired_limit(6 * 2**30)
        except Exception as e:  # noqa: BLE001
            log(f"could not pin the speech models: {e}")
        silence = np.zeros(RATE // 2, dtype=np.float32)
        while True:
            try:
                _, _, fn, fut = self.q.get(timeout=KEEPWARM_S)
            except queue.Empty:
                # Idle: run a tiny transcription. On a Mac that is short of memory macOS squeezes idle models out
                # within seconds, and the next dictation then waits ~10 s instead of ~0.3 s while they come back.
                try:
                    self.asr.generate(silence, max_tokens=4)
                except Exception:  # noqa: BLE001
                    pass
                continue
            try:
                fut.set_result(fn())
            except BaseException as e:  # noqa: BLE001
                fut.set_exception(e)

    def call(self, fn, priority: int = 5):
        fut: Future = Future()
        with self.lock:
            self.n += 1
            n = self.n
        self.q.put((priority, n, fn, fut))
        return fut.result()

    def _transcribe(self, audio: np.ndarray) -> str:
        if len(audio) < RATE // 2:
            audio = np.concatenate([audio, np.zeros(RATE // 2 - len(audio), dtype=np.float32)])
        ctx = asr_context()
        r = self.asr.generate(audio, max_tokens=1024, system_prompt=ctx)
        text = clean_text(getattr(r, "text", str(r)))
        if not text:
            # With the context in front, the recognizer answers some very short commands ("Open Notes", "Scroll
            # down") with nothing. Heard without it, it gets them; silence and noise still come back empty.
            text = clean_text(getattr(self.asr.generate(audio, max_tokens=1024), "text", ""))
        if not text or FOREIGN_RE.search(text):
            return ""  # no speech, or text invented from noise
        if ARABIC_RE.search(text):
            # Arabic sentence: decode again asking for English output. The model then keeps the Arabic in Arabic script
            # but writes the English words in English letters. Used only when the result really is a mix of both.
            mixed = clean_text(getattr(self.asr.generate(audio, max_tokens=1024, system_prompt=ctx, language="English"), "text", ""))
            if (mixed and ARABIC_RE.search(mixed) and LATIN_WORD_RE.search(mixed) and not FOREIGN_RE.search(mixed)
                    and 0.5 < len(mixed) / len(text) < 2):
                text = mixed
        return text

    def _transcribe_raw(self, audio: np.ndarray, context: str | None = None, max_tokens: int = 256) -> str:
        if len(audio) < RATE // 2:
            audio = np.concatenate([audio, np.zeros(RATE // 2 - len(audio), dtype=np.float32)])
        r = self.asr.generate(audio, system_prompt=context or None, max_tokens=max_tokens)
        return clean_text(getattr(r, "text", str(r)))

    def _speech(self, audio: np.ndarray) -> list[tuple[float, float]]:
        if len(audio) < RATE // 4:
            return []
        ts = self.vad.get_speech_timestamps(audio, sample_rate=RATE, return_seconds=True, speech_pad_ms=150)
        return [(float(t["start"]), float(t["end"])) for t in ts]

    def transcribe(self, audio: np.ndarray, priority: int = 5) -> str:
        return self.call(lambda: self._transcribe(audio), priority)

    def transcribe_raw(self, audio: np.ndarray, context: str | None = None, max_tokens: int = 256, priority: int = 0) -> str:
        return self.call(lambda: self._transcribe_raw(audio, context=context, max_tokens=max_tokens), priority)

    def speech(self, audio: np.ndarray, priority: int = 5) -> list[tuple[float, float]]:
        return self.call(lambda: self._speech(audio), priority)


worker = Worker()
DICTATE, LIVE, BATCH = 0, 3, 8  # priorities


# ---------------------------------------------------------------------------------------------- LLM

def llm(messages: list[dict], max_tokens: int = 1500, timeout: int = 900, temperature: float = 0.3, wait: bool = True) -> str:
    """wait: where the model has no room in memory just now, its front door may wait for it (llm/proxy.py)."""
    body = json.dumps({"model": "local", "messages": messages, "max_tokens": max_tokens, "temperature": temperature,
                       "chat_template_kwargs": {"enable_thinking": False}, "stream": True}).encode()
    req = urllib.request.Request(LLM_URL, data=body, headers={"Content-Type": "application/json", **({} if wait else {"X-Righthand-Wait": "0"})})
    text, other, ended = "", b"", False
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            said = json.loads(e.read(20_000))["error"]["message"]
        except (OSError, ValueError, KeyError, TypeError):
            said = f"error {e.code}"
        raise RuntimeError(f"the model did not answer: {str(said)[:300]}") from e
    with r:  # word by word: ended in the middle (again.py), the model stops too
        for raw in r:
            if not raw.startswith(b"data:"):
                other += raw if len(other) < 5_000_000 else b""
            elif raw[5:].strip() == b"[DONE]":
                ended = True
            else:
                got = json.loads(raw[5:])
                if got.get("error"):
                    raise RuntimeError(f"the model stopped: {str(got['error'])[:200]}")
                for choice in got.get("choices") or []:
                    text += (choice.get("delta") or {}).get("content") or ""
                    ended = ended or bool(choice.get("finish_reason"))
    if text and not ended:
        raise RuntimeError("the model stopped in the middle of its answer")
    if not text and other.strip().startswith(b"{"):  # a server that answers in one piece whatever it is asked
        text = json.loads(other)["choices"][0]["message"]["content"] or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def agent(path: str, body: dict, timeout: int = 300) -> dict | None:
    """Call the agent service (LLM with tools). None when it is not running, so callers can fall back to llm()."""
    try:
        req = urllib.request.Request(f"{AGENT_URL}/{path}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except Exception as e:  # noqa: BLE001
        log(f"agent {path} unavailable: {e}")
        return None


def agent_stream(body: dict, on_event, timeout: int = 300) -> dict | None:
    """Streamed agent run: on_event gets {"delta"} / {"tool","args"} as they happen. Returns the final result,
    or None when the agent service is not running."""
    try:
        req = urllib.request.Request(f"{AGENT_URL}/ask", data=json.dumps({**body, "stream": True}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                line = raw.strip()
                if not line:
                    continue
                ev = json.loads(line)
                if "done" in ev:
                    return ev["done"]
                if "error" in ev:
                    log(f"agent error: {ev['error']}")
                    return None
                on_event(ev)
    except Exception as e:  # noqa: BLE001
        log(f"agent ask unavailable: {e}")
    return None


def describe_tool(name: str, args: dict) -> str:
    """Short status line for the panel while a tool runs."""
    if name == "github_view":
        return f"Checking GitHub: {str(args.get('repo', '')).split('/')[-1]}#{args.get('number', '')}"
    if name == "github_search":
        return f"Searching GitHub: {args.get('query', '')}"
    if name.startswith("github_"):
        return "Checking GitHub"
    if name.startswith("meetings_"):
        return "Checking past meetings"
    return "Working"


def clean_dictation(text: str) -> str:
    if len(text.split()) < 4:
        return text
    try:
        return llm([
            {"role": "system", "content": (
                "You clean up dictated text. Fix punctuation and capitalization, remove filler words (um, uh, like, "
                "you know) and false starts, apply spoken corrections ('no, I mean ...'). Keep the speaker's words, "
                "tone and language (Arabic stays Arabic, mixed stays mixed). Never answer or add anything. "
                "Output only the cleaned text.")},
            {"role": "user", "content": text},
        ], max_tokens=max(64, len(text.split()) * 3), timeout=60, wait=False) or text
    except Exception as e:  # noqa: BLE001
        log(f"dictation cleanup skipped: {e}")
        return text


# ---------------------------------------------------------------------------------------------- transcripts

@dataclass
class Seg:
    who: str
    start: float
    end: float
    text: str = ""
    name: str = ""  # in the live captions: whose voice it is, where the call window shows it (`who` stays "Others")


def utterances(spans: list[tuple[float, float]], most: float = MAX_SEG_S) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for s, e in spans:
        if out and s - out[-1][1] < JOIN_GAP_S and e - out[-1][0] <= most:
            out[-1][1] = e
        else:
            out.append([s, e])
    final = []
    for s, e in out:  # hard-split anything VAD left longer than the ceiling
        while e - s > MAX_SEG_S:
            final.append((s, s + MAX_SEG_S))
            s += MAX_SEG_S
        final.append((s, e))
    return final


def is_speech_text(text: str) -> bool:
    return bool(text) and not re.fullmatch(r"[\W_]*", text)


def transcribe_track(audio: np.ndarray, who: str) -> list[Seg]:
    segs = []
    for s, e in utterances(worker.speech(audio, BATCH)):
        text = worker.transcribe(audio[int(s * RATE):int(e * RATE)], BATCH)
        if is_speech_text(text):
            segs.append(Seg(who, s, e, text))
    return segs


def is_echo(m: Seg, others: list[Seg]) -> bool:
    """On speakers, the mic also hears the call: a line of his that says what the others say in that very moment is echo.
    What he says after them is his, also where it takes up their words."""
    near = [o for o in others if o.end + 0.6 > m.start and o.start < m.end]
    both = sum(max(0.0, min(m.end, o.end + 0.6) - max(m.start, o.start)) for o in near)
    return bool(near) and echo.repeats(m.text, [o.text for o in near], both / max(0.1, m.end - m.start))


LOANWORD_PROMPT = (
    "You fix automatic transcripts of people who mix Arabic and English. In each numbered line, find English words that "
    "were written in Arabic letters (for example ميوت, لابتوب, بي آر or بيأر, ميتنج, سيتنجز, باك اند, إيشو, ديبلوي) and "
    "write them in English letters (mute, laptop, PR, meeting, settings, backend, issue, deploy). Change nothing else: keep "
    "every Arabic word, the word order, the dialect and the punctuation exactly, do not translate, do not correct grammar, "
    "do not add or remove words. If a line needs no change, return it unchanged. Reply with the same numbered lines and "
    "nothing else.")


def restore_english(segs: list[Seg]) -> None:
    """Final notes only: put English words that the recognizer spelled in Arabic letters back into English.
    Each rewritten line is kept only if it is still essentially the same sentence."""
    todo = [s for s in segs if ARABIC_RE.search(s.text)]
    for i in range(0, len(todo), 15):
        batch = todo[i:i + 15]
        try:
            out = llm([{"role": "system", "content": LOANWORD_PROMPT},
                       {"role": "user", "content": "\n".join(f"{n + 1}. {s.text}" for n, s in enumerate(batch))}],
                      max_tokens=sum(len(s.text) for s in batch) + 200, timeout=180, temperature=0)
        except Exception as e:  # noqa: BLE001
            log(f"loanword pass skipped: {e}")
            return
        for m in re.finditer(r"^\s*(\d+)\.\s*(.+)$", out, flags=re.M):
            n, new = int(m.group(1)) - 1, m.group(2).strip()
            if 0 <= n < len(batch) and new != batch[n].text and ARABIC_RE.search(new) \
                    and difflib.SequenceMatcher(None, batch[n].text, new).ratio() > 0.6:
                batch[n].text = new


def fmt_ts(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60:02d}:{t % 60:02d}"


def build_transcript(
    segs: list[Seg],
    markdown: bool = True,
    turn_gap_s: float = TURN_GAP_S,
    max_turn_chars: int = 0,
) -> str:
    lines: list[str] = []
    last: Seg | None = None
    for s in sorted(segs, key=lambda x: x.start):
        if (
            last
            and (s.who, s.name) == (last.who, last.name)
            and s.start - last.end < turn_gap_s
            and (not max_turn_chars or len(lines[-1]) + 1 + len(s.text) <= max_turn_chars)
        ):
            lines[-1] += " " + s.text
            last.end = max(last.end, s.end)
            continue
        who = s.name or s.who
        lines.append(f"**[{fmt_ts(s.start)}] {who}:** {s.text}" if markdown else f"[{fmt_ts(s.start)}] {who}: {s.text}")
        last = Seg(s.who, s.start, s.end, name=s.name)
    return ("\n\n" if markdown else "\n").join(lines)


# ---------------------------------------------------------------------------------------------- live copilot

COPILOT_PROMPT = """You are __OWNER__'s private, real-time meeting copilot. Only he can see what you write; the other \
people on the call cannot. "Me" in the transcript is __OWNER__; a name is the person the call window showed talking; \
"Others" is anyone else on the call.

About __OWNER__ and his work:
{context}

The conversation mixes Arabic and English; the transcript is automatic and may misspell words or write an English \
term in Arabic letters, so read it for meaning. Reply in English unless he is clearly speaking only Arabic.

Read the live transcript and give him up to 3 suggestions he can use in the next minute. Each must be specific to \
what was just said, short enough to read at a glance (max 30 words), and actionable. Kinds:
- "answer": a direct answer or reply he could give to something just asked of him
- "ask": a sharp question he should ask now
- "point": a point, number or argument worth raising
- "risk": something that sounds wrong, vague, risky or contradicts earlier statements
- "note": a commitment or action item to remember
- "ref": a fact from GitHub that settles or informs what is being discussed (status, owner, blocker)

The most important case: someone asks him a question or asks about a piece of work (a pull request, issue, bug, \
feature, release). Then you MUST help, starting with an "answer" he can say right now:
- If it matches one item in his GitHub work below, answer from that item: number, what it does, its status.
- If it could be several items (for example "the printing PR" when several are about printing), name the closest \
two or three by number with a few words each so he can pick, and add an "ask" that settles which one they mean.
- If nothing in the list matches, search GitHub for it (at most 2 searches) and answer from what you find; if that \
finds nothing either, give him a short honest reply plus a clarifying "ask".
Never return an empty list right after a question addressed to him.

His open GitHub work is listed at the end with its current status, fetched moments ago. When the conversation is \
about one of those items, answer straight from that list without calling a tool; tools are only for things NOT in \
the list. Never use tools for small talk, greetings or audio problems.

Prioritise the most recent minute. Skip generic advice. Return [] only when there is nothing to act on: small \
talk, greetings, silence, technical hiccups. Reply with only a JSON array like \
[{{"kind": "answer", "text": "..."}}]."""

ASK_PROMPT = """You are __OWNER__'s private meeting copilot. Answer his question using the live transcript of the \
meeting he is in right now ("Me" = __OWNER__, a name = that person, "Others" = anyone else) and what you know about him. This is an \
ongoing conversation with him: earlier questions and your answers are above, so treat short follow-ups ("and \
the tests?", "why?", "draft that") as continuing them. For implementation questions (how something was built, \
what a pull request changes) read the pull request and its code changes with your tools before answering. When the \
question is about an issue, pull request, project status or an earlier meeting, look it up with your tools \
instead of guessing. Be brief and direct: a few sentences or bullets he can read in seconds, plain text. If he \
asks you to draft something to say, write it in first person, ready to say aloud. If neither the transcript nor \
your tools have the answer, say so.

About __OWNER__:
{context}"""


class Track:
    """Tails a growing raw PCM file and turns finished utterances into segments."""

    def __init__(self, path: Path, who: str) -> None:
        self.path, self.who = path, who
        self.offset = 0                 # bytes consumed from file
        self.buf = np.zeros(0, dtype=np.float32)
        self.base = 0                   # sample index (from meeting start) of buf[0]

    def read_new(self) -> None:
        try:
            size = self.path.stat().st_size
        except OSError:
            return
        size -= size % 2
        if size <= self.offset:
            return
        if size - self.offset > 60 * 2 * RATE:  # minutes at once: the silence before the first sound, or what a laptop had kept
            self.base = size // 2 - 30 * RATE   # captions are of now, and dictation waits for the same recogniser
            self.offset = self.base * 2
            self.buf = self.buf[:0]
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            raw = f.read(size - self.offset)
        self.offset += len(raw)
        self.buf = np.concatenate([self.buf, np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0])

    def join_late(self, last_s: int = 90) -> None:
        """This service was started again in the middle of a call: go on from where it is now, or the captions would be
        busy with the past for minutes. The notes are made from all of it in any case."""
        try:
            size = self.path.stat().st_size // 2
        except OSError:
            return
        if size > 2 * last_s * RATE:
            self.base = size - last_s * RATE
            self.offset = self.base * 2

    def poll(self, final: bool = False) -> list[Seg]:
        self.read_new()
        dur = len(self.buf) / RATE
        if dur < 1.0 and not final:
            return []
        # with subtitles on, he reads these lines as they come: in a brisk talk they would otherwise take up to 25 s
        most, tail = (6.0, 0.4) if subs.get()["on"] else (MAX_SEG_S, LIVE_TAIL_S)
        spans = utterances(worker.speech(self.buf, LIVE), most)
        out, cut = [], 0.0
        for s, e in spans:
            if not final and dur - e < tail and dur < MAX_SEG_S:
                break  # still talking; wait for silence (unless the buffer is getting long)
            text = worker.transcribe(self.buf[int(s * RATE):int(e * RATE)], LIVE)
            if is_speech_text(text):
                out.append(Seg(self.who, (self.base / RATE) + s, (self.base / RATE) + e, text))
            cut = e
        if not spans and dur > 10:
            cut = dur - 1.0  # silence: drop all but the last second
        if cut > 0:
            n = int(cut * RATE)
            self.buf = self.buf[n:]
            self.base += n
        return out


class Live:
    def __init__(self, session: Path) -> None:
        self.session = session
        self.meta: dict = {}
        self.app = "Meeting"
        self.read_meta()
        self.started = self.meta.get("started", time.time())
        self.tracks = [Track(session / "mic.pcm", "Me"), Track(session / "system.pcm", "Others")]
        self.window = onscreen.Now(session, OWNER)
        self.segs: list[Seg] = []
        self.suggestions: list[dict] = []
        self.suggested_at = 0.0
        self.suggest_due: float | None = None
        self.segs_at_suggest = 0
        self.answer: dict = {}
        self.status = ""                # what the copilot is doing right now, for the panel
        self.qa: list[dict] = []        # ask-box conversation so far, so follow-up questions make sense
        self.brief = ""                 # the owner's open GitHub work, fetched once when the meeting starts
        self.lookups: list[str] = []    # GitHub facts the copilot already fetched during this meeting
        threading.Thread(target=self._load_brief, daemon=True).start()
        self.stop_evt = threading.Event()
        self.lock = threading.Lock()
        self.suggest_lock = threading.Lock()
        for t in self.tracks:
            t.join_late()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def read_meta(self) -> None:
        try:
            self.meta = json.loads((self.session / "meta.json").read_text())
        except (OSError, ValueError):
            return
        self.app = self.meta.get("app") or "Meeting"

    def transcript(self, max_chars: int = 14000) -> str:
        with self.lock:
            text = build_transcript(list(self.segs), markdown=False)
        return text[-max_chars:]

    def _load_brief(self) -> None:
        """GitHub work is fetched ahead of time by the agent service; take it, let the LLM read it now, then
        make sure it is current."""
        def load() -> None:
            out = agent("tool", {"name": "github_my_work", "full": True}, timeout=120)
            text = (out or {}).get("result", "")
            if text and not text.startswith("error"):
                # what his projects ARE, one line each (kept ready by the agent): people in meetings talk about
                # projects by name far more often than about pull request numbers
                repos = (agent("tool", {"name": "github_repos"}, timeout=60) or {}).get("result", "")
                if repos and not repos.startswith(("error", "No repositories")):
                    text = text[:13000] + f"\n\n{OWNER}'s repositories, most recently worked on first (github_repo gives a project's README and documentation):\n" + repos[:3000]
            if text and not text.startswith("error") and text[:16000] != self.brief:
                self.brief = text[:16000]
                self.warm()
        load()
        if (agent("tool", {"name": "github_refresh"}, timeout=180) or {}).get("result") == "changed":
            load()

    def system(self, prompt: str) -> str:
        """Instructions + profile + GitHub work. Stable for the whole meeting, so the LLM reads it once
        (prompt cache) and every later request only has to read the new transcript."""
        text = prompt.format(context=user_context() or "(no profile yet)")
        if self.brief:
            text += f"\n\n{OWNER}'s open GitHub work and its current status:\n{self.brief}"
        return text

    def warm(self) -> None:
        for prompt, body in ((personal(COPILOT_PROMPT), {"tools": suggest_tools()}), (personal(ASK_PROMPT), {"groups": copilot_groups()})):
            out = agent("prewarm", {"system": self.system(prompt), **body}, timeout=120)
            if out:
                log(f"live: prompt read ahead in {out.get('ms')} ms")

    def background(self) -> str:
        """GitHub facts looked up during this meeting (beyond the pre-fetched work list)."""
        if not self.lookups:
            return ""
        return "GitHub facts already fetched in this meeting:\n" + "\n\n".join(self.lookups[-4:]) + "\n\n"

    def _remember(self, steps: list[dict]) -> None:
        for st in steps or []:
            if str(st.get("tool", "")).startswith("github_") and not str(st.get("result", "")).startswith("error"):
                self.lookups.append(f"{st['tool']}({json.dumps(st.get('args', {}), ensure_ascii=False)}):\n{str(st['result'])[:900]}")
        self.lookups = self.lookups[-8:]

    def _run(self) -> None:
        log(f"live: started {self.session.name} ({self.app})")
        while not self.stop_evt.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                log(f"live tick failed:\n{traceback.format_exc()}")
            self.stop_evt.wait(LIVE_TICK_S)
        log(f"live: stopped {self.session.name}")

    def _tick(self) -> None:
        new: list[Seg] = []
        for tr in self.tracks:
            new += tr.poll()
        for s in new:
            if s.who == "Others":
                s.name = self.window.who(s.start, s.end)
        if not new:
            self._maybe_suggest()
            return
        with self.lock:
            others = [s for s in self.segs[-30:] if s.who == "Others"] + [s for s in new if s.who == "Others"]
            fresh_others = [s for s in new if s.who == "Others"]
            if fresh_others:  # the mic's copy of this audio may already be in the transcript: remove it
                self.segs = [s for s in self.segs if not (s.who == "Me" and s in self.segs[-12:] and is_echo(s, fresh_others))]
            for s in sorted(new, key=lambda x: x.start):
                if s.who == "Me" and is_echo(s, others):
                    continue
                self.segs.append(s)
                if s.who == "Others":
                    # A question gets suggestions at once; anything else substantial they say gets them shortly
                    # after, but not more often than every few seconds (not every request ends in a question mark).
                    if QUESTION_RE.search(s.text):
                        due = time.time() + QUESTION_DELAY_S
                    elif len(s.text.split()) >= 4:
                        due = max(time.time() + 1.5, self.suggested_at + STATEMENT_GAP_S)
                    else:
                        continue
                    self.suggest_due = min(self.suggest_due or 1e18, due)
            self.segs.sort(key=lambda x: x.start)
        self._maybe_suggest()

    def _maybe_suggest(self, force: bool = False) -> None:
        now = time.time()
        fresh = len(self.segs) - self.segs_at_suggest
        due = force or (self.suggest_due and now >= self.suggest_due) or (fresh >= 2 and now - self.suggested_at > SUGGEST_EVERY_S)
        if due and self.segs and not self.suggest_lock.locked():
            self.suggest_due = None
            threading.Thread(target=self._suggest, daemon=True).start()

    def _suggest(self) -> None:
        if not self.suggest_lock.acquire(blocking=False):
            return
        try:
            self.segs_at_suggest = len(self.segs)
            self.suggested_at = time.time()
            system = self.system(personal(COPILOT_PROMPT))
            user = f"Meeting app: {self.app}\n{self.background()}Live transcript (most recent last):\n\n{self.transcript(6000)}"
            before = list(self.suggestions)
            text, shown = "", 0
            self.status = "Thinking"

            def publish(final: bool = False) -> None:
                """Show each suggestion as soon as its JSON object is complete, not when the whole reply is."""
                nonlocal shown
                items = []
                for m in re.finditer(r"\{[^{}]*\}", text):
                    try:
                        i = json.loads(m.group(0))
                    except ValueError:
                        continue
                    if isinstance(i, dict) and str(i.get("text", "")).strip():
                        items.append({"kind": str(i.get("kind", "note")), "text": str(i["text"]).strip(), "at": time.time()})
                items = items[:3]
                if len(items) > shown or final:
                    shown = len(items)
                    if items:
                        self.suggestions = (items + before)[:9]

            def on_event(ev: dict) -> None:
                nonlocal text
                if "delta" in ev:
                    text += ev["delta"]
                    if "}" in ev["delta"]:
                        publish()
                elif "tool" in ev:
                    text = ""
                    self.status = describe_tool(ev["tool"], ev.get("args") or {})

            res = agent_stream({"system": system, "prompt": user, "tools": suggest_tools(),
                                "max_steps": 2, "max_tokens": 400, "temperature": 0.4}, on_event, timeout=180)
            if res and "answer" in res:
                text = res["answer"]
                self._remember(res.get("steps"))
            else:  # agent service down: plain LLM, no lookups
                text = llm([{"role": "system", "content": system}, {"role": "user", "content": user}],
                           max_tokens=400, timeout=120, temperature=0.4)
            publish(final=True)
        except Exception as e:  # noqa: BLE001
            log(f"live: suggestions failed: {e}")
        finally:
            self.status = ""
            self.suggest_lock.release()

    def ask(self, q: str) -> str:
        system = self.system(personal(ASK_PROMPT))
        context = f"{self.background()}Live transcript so far:\n\n{self.transcript(30000)}"
        partial = ""
        self.answer = {"q": q, "a": "", "at": time.time(), "partial": True}

        def on_event(ev: dict) -> None:
            nonlocal partial
            if "delta" in ev:
                partial += ev["delta"]
                self.answer = {"q": q, "a": partial, "at": time.time(), "partial": True}
            elif "tool" in ev:
                partial = ""
                self.answer = {"q": q, "a": describe_tool(ev["tool"], ev.get("args") or {}) + "…", "at": time.time(), "partial": True}

        res = agent_stream({"system": system, "prompt": f"My question: {q}", "context": context,
                            "history": self.qa[-8:], "groups": copilot_groups(), "max_steps": 5,
                            "max_tokens": 600}, on_event, timeout=300)
        if res and res.get("answer"):
            a = res["answer"]
            self._remember(res.get("steps"))
        else:
            a = llm([{"role": "system", "content": system}, {"role": "user", "content": f"{context}\n\nMy question: {q}"}],
                    max_tokens=500, timeout=180)
        self.answer = {"q": q, "a": a, "at": time.time()}
        self.qa += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
        return a

    def stop(self) -> None:
        self.stop_evt.set()
        self.thread.join(timeout=30)

    def state(self) -> dict:
        with self.lock:
            caps = [{**asdict(s), "who": s.name or s.who} for s in self.segs[-14:]]
        return {"active": not self.stop_evt.is_set(), "app": self.app, "session": self.session.name,
                "elapsed": round(time.time() - self.started), "captions": caps,
                "suggestions": self.suggestions, "thinking": self.suggest_lock.locked(), "answer": self.answer,
                "brief": self.brief, "status": self.status, "device": self.meta.get("device") or "mac"}


live_lock = threading.Lock()
live: Live | None = None


# ---------------------------------------------------------------------------------------------- final notes

ONE_VOICE = """"Others" is \
everyone else on the call (the transcript cannot tell remote speakers apart, so infer names from context when people \
are addressed by name, otherwise say "they")."""
SEVERAL_VOICES = """the \
other people on the call were told apart: by name where the call window or the conversation showed who was talking, \
otherwise by their voices as Speaker 1, Speaker 2 and so on ("Others" is a voice that could not be told). Refer to them as the transcript \
does, in the owner of an action item too. Someone who is only spoken of, or asked to do something, by name keeps that \
name; never guess which name belongs to which Speaker."""
SUMMARY_PROMPT = """You turn a meeting transcript into notes. "Me" is the owner of these notes (__OWNER__); """ + ONE_VOICE + """ \
The speakers mix Arabic and English; the transcript is automatic, so expect occasional misspellings and English \
terms written in Arabic letters, and go by the meaning. Write the notes in English.

Reply in Markdown with exactly these parts:
TITLE: <a 3-8 word title, no quotes>
## Summary
3-6 sentences.
## Decisions
Bullets, or "None recorded."
## Action items
"- [ ] <owner>: <task> (<due date if mentioned>)" bullets, or "None recorded."
## Open questions
Bullets, or "None."

Write in English. Keep names, numbers and product names exactly as said. Ignore occasional ASR noise or garbled words; \
only record decisions, action items and facts clearly supported by the transcript. Do not invent anything not in the transcript."""


def summarize(transcript: str, app: str, told_apart: bool = False) -> tuple[str, str]:
    body = transcript
    prompt = SUMMARY_PROMPT.replace(ONE_VOICE, SEVERAL_VOICES) if told_apart else SUMMARY_PROMPT
    if len(body) > SUMMARY_MAX_CHARS:
        half = SUMMARY_MAX_CHARS // 2
        body = body[:half] + "\n\n[... middle of long transcript omitted for length ...]\n\n" + body[-half:]
    out = llm([
        {"role": "system", "content": prompt.replace("__OWNER__", OWNER)},
        {"role": "user", "content": f"Meeting app: {app}\n\nTranscript:\n\n{body}"},
    ], max_tokens=2000, temperature=0.2)
    if not out.strip():
        raise RuntimeError("the model gave no answer")
    title = "Meeting"
    m = re.search(r"^\s*TITLE:\s*(.+)$", out, flags=re.M) or re.match(r"\s*# (.+)$", out, flags=re.M)  # some write it as a heading
    if m:
        title = m.group(1).strip().strip('"*# ')[:80]
        out = (out[:m.start()] + out[m.end():]).strip()
    if told_apart:  # "Me (Ingrid): ..." becomes "Me: ...", or the to-do list does not know whose it is. Of "Tom (Speaker 2)",
        # a guess, "Speaker 2" is kept.
        def one(m: re.Match) -> str:
            who, more = m[2], m[3]
            if re.fullmatch(r"Speaker \d+", more):
                return m[1] + more + m[4]
            known = who in ("Me", OWNER) or re.fullmatch(r"Speaker \d+", who)
            return m[1] + who + m[4] if known and re.fullmatch(r"[^\W\d_][\w .'-]{0,39}", more) else m[0]  # else it says something
        out = re.sub(r"^(\s*- \[ \] \**)([^:*()\n]{1,40}?) \(([^)\n]*)\)(\**:)", one, out, flags=re.M)
    return title, out


def safe_name(s: str) -> str:
    return re.sub(r"[/:\\\n\r\t]+", "-", s).strip()[:120]


def track_file(session: Path, stem: str) -> Path | None:
    for ext in (".pcm", ".wav"):
        p = session / (stem + ext)
        if p.exists() and p.stat().st_size > 3200:
            return p
    return None


def track_duration_s(p: Path | None) -> float:
    if p is None or not p.exists():
        return 0.0
    if p.suffix.lower() == ".pcm":
        return (p.stat().st_size // 2) / RATE
    try:
        info = sf.info(str(p))
        return float(info.duration)
    except Exception:  # noqa: BLE001
        return 0.0


def find_speakers(sys_path: Path | None) -> list[list]:
    """Who spoke when in the system track, from speakers.py in a subprocess of its own (for the same reasons as the
    transcription below). [] unless two or more people clearly spoke, and after any failure: the notes then say
    "Others", as they do without the model."""
    if not SPEAKER_MODEL or sys_path is None:
        return []
    try:
        proc = subprocess.run([sys.executable, "-I", speakers.__file__, str(sys_path), "--model", SPEAKER_MODEL],
                              env={**os.environ, "HF_HUB_OFFLINE": "1"}, capture_output=True, text=True,
                              timeout=SPEAKER_TIMEOUT_S, check=False)
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "").strip()[-300:] or f"exit {proc.returncode}")
        spans = json.loads(proc.stdout)["spans"]
        return spans if speakers.people(spans) else []
    except Exception as e:  # noqa: BLE001
        log(f"speakers not told apart: {e}")
        return []


def tell_apart(others: list[dict], spans: list[list], seen: list[dict]) -> list[Seg]:
    """The others' part of the transcript, with who said it: as the call window showed it, else as the voices tell."""
    try:
        labelled = onscreen.label(others, seen, spans, OWNER) if seen else None
    except Exception:  # noqa: BLE001
        log(f"names from the call window not used:\n{traceback.format_exc()}")
        labelled = None
    try:
        labelled = labelled or speakers.label(others, spans)
    except Exception as e:  # noqa: BLE001
        log(f"speakers not told apart: {e}")
        labelled = speakers.label(others, [])
    return [Seg(s["who"], float(s["start"]), float(s["end"]), str(s["text"])) for s in labelled]


def name_speakers(segs: list[Seg]) -> int:
    """Put a name in place of "Speaker 2" where the conversation gives it away. How many were named."""
    try:
        found = speakers.names([asdict(s) for s in segs], OWNER, lambda rules, cases: llm(
            [{"role": "system", "content": rules}, {"role": "user", "content": cases}], max_tokens=100, timeout=180, temperature=0))
    except Exception as e:  # noqa: BLE001
        log(f"speakers not named: {e}")
        return 0
    taken = {w for s in segs if not s.who.startswith("Speaker ") for w in s.who.casefold().split()}  # already on screen
    found = {who: name for who, name in found.items() if name.casefold() not in taken}
    for s in segs:
        s.who = found.get(s.who, s.who)
    return len(found)


def transcribe_meeting_batch(mic_path: Path | None, sys_path: Path | None, spans: list[list],
                             seen: list[dict]) -> tuple[list[Seg], list[Seg], dict]:
    """Run local MLX Whisper large-v3-turbo in a dedicated subprocess so Metal state stays isolated
    from the live Qwen3-ASR worker and GPU/RAM memory is released immediately when transcription ends."""
    cmd = [
        sys.executable,
        "-I",
        str(BATCH_SCRIPT),
        "--model",
        BATCH_ASR_MODEL,
        "--language",
        "auto",
        "--json-out",
        "-",
    ]
    if mic_path is not None:
        cmd += ["--mic", str(mic_path)]
    if sys_path is not None:
        cmd += ["--system", str(sys_path)]
    if spans or seen:
        cmd += ["--system-word-times"]
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONUNBUFFERED": "1"}
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=BATCH_TIMEOUT_S, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"batch_mlx exited {proc.returncode}: {(proc.stderr or proc.stdout or '').strip()[-800:]}")
        data = json.loads(proc.stdout)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
        if not spans and not seen:
            raise
        log(f"speakers not told apart: failed while timing the words: {str(e)[-300:]}")
        return transcribe_meeting_batch(mic_path, sys_path, [], [])  # the notes matter more than who said what
    me = [Seg("Me", float(s["start"]), float(s["end"]), str(s["text"])) for s in data.get("me", [])]
    others = tell_apart(data.get("others", []), spans, seen)
    return me, others, data


def _write_skipped_done(session: Path, reason: str) -> None:
    (session / "done.json").write_text(json.dumps({"note": None, "at": time.time(), "skipped": reason}))


def process_meeting(session: Path) -> Path | None:
    meta = {}
    try:
        meta = json.loads((session / "meta.json").read_text())
    except (OSError, ValueError):
        pass
    app = meta.get("app") or "Meeting"
    started = datetime.fromtimestamp(meta.get("started", session.stat().st_mtime))
    t0 = time.time()

    mic_path = track_file(session, "mic")
    sys_path = track_file(session, "system")
    duration = max(track_duration_s(mic_path), track_duration_s(sys_path))
    if duration < MIN_MEETING_AUDIO_S or (mic_path is None and sys_path is None):
        log(f"{session.name}: short recording ({duration:.1f}s < {MIN_MEETING_AUDIO_S:.0f}s), skipping")
        _write_skipped_done(session, "no_speech")
        return None

    spans, seen = find_speakers(sys_path), onscreen.read(session)
    use_mlx_batch = Path(BATCH_ASR_MODEL).is_dir() and BATCH_SCRIPT.is_file()
    if use_mlx_batch:
        me, others, info = transcribe_meeting_batch(mic_path, sys_path, spans, seen)
        lang = info.get("language", "?")
        stats = info.get("stats", {})
        log(f"{session.name}: batch_mlx ({lang}) Me={len(me)} Others={len(others)} "
            f"for {duration / 60:.1f} min in {time.time() - t0:.0f}s (load {stats.get('load_s', 0)}s)")
    else:
        log(f"WARNING: MLX batch model dir missing at {BATCH_ASR_MODEL}; falling back to legacy Qwen3-ASR batch")
        tracks = {who: load_audio(p) for who, p in (("Me", mic_path), ("Others", sys_path)) if p is not None}
        others = transcribe_track(tracks["Others"], "Others") if "Others" in tracks else []
        me = [s for s in (transcribe_track(tracks["Me"], "Me") if "Me" in tracks else []) if not is_echo(s, others)]
        if me or others:
            restore_english(me + others)
        others = tell_apart([asdict(s) for s in others], spans, seen)
        log(f"{session.name}: legacy transcribed {duration / 60:.1f} min in {time.time() - t0:.0f}s")

    all_segs = me + others
    total_words = sum(len(s.text.split()) for s in all_segs)
    if not all_segs or total_words < MIN_MEETING_WORDS:
        log(f"{session.name}: insufficient speech ({total_words} words, {duration:.1f}s), skipping")
        _write_skipped_done(session, "no_speech")
        return None

    apart = {s.who for s in others} - {"Others"}
    told_apart = len(apart)
    if told_apart:
        by_voice = sum(1 for who in apart if who.startswith("Speaker "))
        named = name_speakers(all_segs) if by_voice else 0
        log(f"{session.name}: {told_apart} other speakers told apart, {told_apart - by_voice} named by the call window, "
            f"{named} by what was said")
    transcript = build_transcript(
        all_segs,
        markdown=True,
        turn_gap_s=BATCH_TURN_GAP_S,
        max_turn_chars=BATCH_MAX_TURN_CHARS,
    )

    title, notes = "Meeting", ""
    try:
        title, notes = summarize(transcript, app, told_apart=bool(told_apart))
    except Exception as e:  # noqa: BLE001
        notes = (f"_Summary unavailable ({e}). Righthand tries again by itself during the next day. To do it now: the Meetings "
                 f"window, or `bin/righthand-reprocess '{session}'`._")
        log(f"{session.name}: summary failed: {e}")

    MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
    out = MEETINGS_DIR / (safe_name(f"{started:%Y-%m-%d %H%M} {app} - {title}") + ".md")
    header = (f"# {title}\n\n"
              f"{started:%A %d %B %Y, %H:%M} · {app} · {duration / 60:.0f} min · audio: `{session}`\n\n")
    out.write_text(header + notes + "\n\n---\n\n## Transcript\n\n" + transcript + "\n")
    (session / "done.json").write_text(json.dumps({"note": str(out), "at": time.time(), "with": again.WITH}))
    log(f"{session.name}: wrote {out}")
    return out


jobs: queue.Queue = queue.Queue()
current_job = {"name": ""}


def job_loop() -> None:
    while True:
        session = jobs.get()
        current_job["name"] = session.name
        try:
            if (session / "recording").exists() and again.sound_age(session) < 10:
                log(f"{session.name}: still being recorded, written up when it has ended")
                continue
            process_meeting(session)
        except Exception:  # noqa: BLE001
            log(f"meeting {session} failed:\n{traceback.format_exc()}")
        finally:
            current_job["name"] = ""


def busy() -> str:
    """What comes before writing an old meeting up again: a call that is being recorded, and the notes of one that has ended."""
    if live and live.state()["active"] or again.being_recorded(audio_dir()):
        return "call"
    return "notes" if jobs.qsize() or current_job["name"] else ""


def first_time(session: Path) -> None:
    """A recording without a note: written up as after a call, once, and not while it is still being recorded."""
    if (session / "recording").exists():
        raise again.Failed("This meeting is still being recorded.")
    if session.name != current_job["name"] and session not in list(jobs.queue):
        jobs.put(session)


desk = again.Desk(lambda: audio_dir(), busy, first_time, log)


SUMMARY_AGAIN_S = (300, 900, 3600, 4 * 3600, 16 * 3600)  # how long after the note, and after each try, the next one comes


def missing_summaries(now: float) -> list[str]:
    """Notes of the last days that have no summary, because the model did not answer when the call ended (no memory to
    spare, its service down), and whose next try is due. They are put in the line of again.py, as if he had asked for it."""
    due = []
    for f in audio_dir().glob("*/done.json"):
        try:
            d = json.loads(f.read_text())
            tries, since = int(d.get("summary_tries") or 0), now - float(d.get("summary_at") or d.get("at") or 0)
            if not d.get("note") or tries >= len(SUMMARY_AGAIN_S) or not SUMMARY_AGAIN_S[tries] <= since < 3 * 86400 or f.parent.name in desk.waiting:
                continue
            note = again.note_of(f.parent)  # he may have given it another name, or thrown it away
            if note is None or "_Summary unavailable" not in note.read_text(errors="replace"):
                continue
            again._put_json(f, {**d, "summary_tries": tries + 1, "summary_at": now})
            desk.ask([f.parent.name])
            due.append(f.parent.name)
        except (OSError, ValueError, TypeError, again.Failed) as e:
            log(f"{f.parent.name}: its summary was not tried again: {e}")
    return due


def summaries_later() -> None:
    while True:
        time.sleep(120)
        abandoned()
        for name in missing_summaries(time.time()):
            log(f"{name}: has no summary, written up again")


def drop_old_audio() -> None:
    """Sound takes about 230 MB an hour. Settings > Meetings says how long to keep it after the notes are written
    ("audio_days" in config.json; nothing there, or 0: for good). Only sound goes, and only where a note was written
    in full and is still there (one without its summary says to write it up again, which needs the sound): the note, its transcript and the session's own small files stay."""
    while True:
        try:
            days = float(json.loads((CONFIG_DIR / "config.json").read_text()).get("audio_days") or 0)
        except (OSError, ValueError, TypeError):
            days = 0
        for done in sorted(audio_dir().glob("*/done.json")) if days > 0 else []:
            try:
                d = json.loads(done.read_text())
                if not d.get("note") or not Path(d["note"]).is_file() or "_Summary unavailable" in Path(d["note"]).read_text(errors="replace") \
                        or time.time() - float(d.get("at") or time.time()) < days * 86400:
                    continue
                gone = [f for f in done.parent.iterdir() if f.suffix in (".pcm", ".wav") and f.is_file()]
                for f in gone:
                    f.unlink()
                if gone:
                    log(f"{done.parent.name}: sound deleted, {days:.0f} days after its notes were written (Settings > Meetings)")
            except (OSError, ValueError, TypeError) as e:
                log(f"{done.parent.name}: could not look at old sound: {e}")
        time.sleep(3600)


def requeue_pending() -> None:
    """Sessions that ended while this service was down get processed on startup."""
    audio_root = MEETINGS_DIR / ".audio"
    if not audio_root.exists():
        return
    for s in sorted(audio_root.iterdir()):
        if s.is_dir() and (s / "meta.json").exists() and not (s / "done.json").exists():
            if (s / "recording").exists() and again.sound_age(s) < ABANDONED_S:
                continue  # still being recorded: its app tells this service of it again (or abandoned() finds it later)
            jobs.put(s)


ABANDONED_S = 15 * 60  # sound is written several times a second for as long as a call is recorded, also when nobody talks;
#                        a laptop that has lost its network brings what it kept, up to five minutes, when it is back
silent_before: set[str] = set()


def abandoned() -> None:
    """Recordings that ended without a word: the app was killed, or the Mac lost its power. They are written up too. One
    has to be silent for two looks in a row: on a Mac that has just woken up, all are, until their app goes on."""
    global live
    silent = set()
    for mark in audio_dir().glob("*/recording"):
        s = mark.parent
        if not (s / "meta.json").exists() or (s / "done.json").exists() or s.name in remote_last \
                or s.name == current_job["name"] or s in list(jobs.queue) or again.sound_age(s) < ABANDONED_S:
            continue
        silent.add(s.name)
        if s.name not in silent_before:
            continue
        log(f"{s.name}: its recording ended without a word, written up now")
        with live_lock:
            if live and live.session == s:
                live.stop()
                live = None
        mark.unlink(missing_ok=True)
        jobs.put(s)
    silent_before.clear()
    silent_before.update(silent)


# ---------------------------------------------------------------------------------------------- HTTP

# ---------------------------------------------------------------------------------------------- live dictation
# The app sends the audio in small pieces while the key is held. Each call returns the transcript of everything
# said so far, so the app can type it as the user speaks and correct it as the recognizer changes its mind.
# Long dictations stay fast because finished stretches are frozen at a pause and never transcribed again.

DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0670\u0640]")  # Arabic marks: they make "delete one character" unreliable
FREEZE_AFTER_S = 12.0   # freeze the earlier part once this much unfrozen audio has built up
PIECE_S = 60.0          # and never give the recogniser more than this at once


class Dictation:
    def __init__(self) -> None:
        self.lock = threading.Lock()   # a piece that is sent again may come while the first of it is still worked on
        self.got = 0                   # bytes of sound received
        self.buf = np.zeros(0, dtype=np.float32)
        self.offset = 0          # samples already frozen
        self.frozen = ""         # their final text
        self.touched = time.time()

    def fit(self, pcm: bytes, start: int) -> bytes | None:
        """What is new of a piece that begins at byte `start` of the recording. None: what comes before it is not here
        (this service was started again in the middle, or an earlier piece was lost), and has to be sent first."""
        return None if start > self.got else pcm[self.got - start:]

    @staticmethod
    def tidy(text: str) -> str:
        return " ".join(DIACRITICS_RE.sub("", text).split())

    def feed(self, pcm: bytes, final: bool) -> str:
        self.touched = time.time()
        self.got += len(pcm)
        if pcm:
            self.buf = np.concatenate([self.buf, np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2").astype(np.float32) / 32768.0])
        active = self.buf[self.offset:]
        while len(active) / RATE > (PIECE_S if final else FREEZE_AFTER_S):
            # Cut at the last pause that leaves a couple of seconds of fresh audio after it. Never more than a minute in
            # one go: the recogniser ends after so many words, and what came after them was lost.
            long, part = len(active) / RATE, active[:int(PIECE_S * RATE)]
            spans = worker.speech(part, DICTATE)
            cut = next((e for (s0, e), (s1, _) in reversed(list(zip(spans, spans[1:])))
                        if s1 - e >= 0.35 and e >= 4.0 and len(part) / RATE - s1 >= 1.0), None)
            if cut is None and long <= PIECE_S:
                break
            n = int((cut + 0.15) * RATE) if cut is not None else len(part)
            self.frozen = self.tidy(f"{self.frozen} {worker.transcribe(active[:n], DICTATE)}")
            self.offset += n
            active = self.buf[self.offset:]
        text = worker.transcribe(active, DICTATE) if len(active) >= RATE * 0.4 else ""
        return self.tidy(f"{self.frozen} {text}")


dictations: dict[str, Dictation] = {}


# ---------------------------------------------------------------------------------------------- subtitles

def call_on_this_mac() -> tuple[str, list] | None:
    """The call being recorded on this Mac and what the others have said in it, for subtitles.py."""
    c = live
    if not c or c.stop_evt.is_set() or c.meta.get("device"):
        return None
    try:  # its sound has stopped coming: the app ended in the middle of the call
        if time.time() - (c.session / "system.pcm").stat().st_mtime > 15:
            return None
    except OSError:
        return None
    with c.lock:
        return c.session.name, [(s.start, s.name, s.text) for s in c.segs if s.who == "Others"]


subs = subtitles.Subtitles(  # behind dictation and calls in the worker's queue
    subtitles.Ears(worker, 5, hotwords, FOREIGN_RE), subtitles.Translator(int(os.environ.get("RIGHTHAND_LLM_PORT", "8750"))),
    busy=lambda: any(time.time() - d.touched < 1.5 for d in list(dictations.values())),
    thinking=lambda: bool(live) and not live.stop_evt.is_set() and (live.suggest_lock.locked() or bool(live.answer.get("partial"))),
    call=call_on_this_mac, log=log)


# ---------------------------------------------------------------------------------------------- remote capture
# A recorder on another device (e.g. the Linux laptop) sends its microphone and system audio here in small
# chunks. They are written to the same session files the Mac app writes, so live captions, the copilot and
# the final notes work exactly as for a meeting recorded on this Mac.

SOLO_MAX_S = 180  # an automatic recording shorter than this in which nobody else spoke was not a call


def finish_meeting(d: Path, discard_if_solo: bool) -> None:
    """End a meeting: stop live transcription, then either write notes or, for an automatic recording in which
    nobody else was ever heard (dictation into another app, a mic test), throw it away."""
    with live_lock:
        mine = live if live and live.session == d else None
    if mine:
        mine.stop()
        if (discard_if_solo and time.time() - mine.started < SOLO_MAX_S
                and not any(s.who == "Others" for s in mine.segs) and not mine.tracks[1].poll(final=True)):
            shutil.rmtree(d, ignore_errors=True)
            log(f"{d.name}: nobody else spoke, discarded (not a call)")
            return
    jobs.put(d)


SESSION_RE = re.compile(r"^[\w-]{8,60}$")
remote_last: dict[str, float] = {}  # session name -> time of the last audio chunk


def audio_dir() -> Path:
    return MEETINGS_DIR / ".audio"


GONE_S = 240  # a recorder that is not heard of for so long has gone; it keeps five minutes of sound for an outage


def remote_start(app: str, device: str) -> dict:
    global live
    device = re.sub(r"[^a-z0-9]", "", device.lower()) or "remote"
    before = live.session.name if live and live.state()["active"] else ""
    if before.endswith(f"-{device}") and time.time() - remote_last.get(before, time.time()) > 20:
        remote_stop(before)  # the same device begins afresh (it was restarted): its last call is over
        for _ in range(50):
            if not live.state()["active"]:
                break
            time.sleep(0.1)
    with live_lock:
        if live and live.state()["active"]:
            if len(live.segs) == 0 and time.time() - live.started > 60:
                log(f"{live.session.name}: preempting silent session ({live.app}) for {app} on {device}")
                live.stop()
            else:
                return {"error": "another meeting is already being recorded", "session": live.session.name}
        d = audio_dir() / f"{datetime.now():%Y%m%d-%H%M%S}-{device}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(json.dumps({"app": app or "Meeting", "bundle": "", "started": time.time(), "device": device}))
        for name in ("recording", "mic.pcm", "system.pcm"):
            (d / name).touch()
        remote_last[d.name] = time.time()
        live = Live(d)
    return {"session": d.name}


def remote_stop(name: str, discard_if_solo: bool = False) -> bool:
    remote_last.pop(name, None)
    d = audio_dir() / name
    if not SESSION_RE.match(name) or not (d / "recording").exists():
        return False
    (d / "recording").unlink(missing_ok=True)
    threading.Thread(target=finish_meeting, args=(d, discard_if_solo), daemon=True).start()
    return True


def remote_watchdog() -> None:
    """End a remote meeting whose recorder went away without saying so (laptop closed, network lost)."""
    while True:
        time.sleep(20)
        for name, at in list(remote_last.items()):
            if time.time() - at > GONE_S:
                log(f"{name}: no audio for {GONE_S} s, ending the remote meeting")
                remote_stop(name)


def from_this_mac(headers) -> bool:
    """False for a request that a web page sent through his browser: one that names where it came from (Origin),
    or one that reached us under another name than this Mac's (a site whose name was pointed at 127.0.0.1)."""
    host = (headers.get("Host") or "").strip().lower()
    name = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0] if ":" in host else host
    return not headers.get("Origin") and name in ("127.0.0.1", "localhost", "::1")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if not from_this_mac(self.headers):  # what is being said in a call is not for a web page to read
            return self._json(403, {"error": "not allowed"})
        if self.path == "/status":
            return self._json(200, {"ready": worker.ready, "queue": jobs.qsize(), "current": current_job["name"],
                                    "live": live.session.name if live and live.state()["active"] else None})
        if self.path == "/again":
            return self._json(200, desk.state())
        if self.path == "/words":  # his names and terms, and what each is often heard as (Settings > Dictation)
            return self._json(200, {"words": dictation.words()})
        if self.path == "/live":
            return self._json(200, live.state() if live else {"active": False})
        if self.path == "/subtitles":
            return self._json(200, subs.get())
        url = urlparse(self.path)
        if url.path == "/remote/note":
            name = parse_qs(url.query).get("session", [""])[0]
            done = audio_dir() / name / "done.json"
            if SESSION_RE.match(name) and not done.parent.exists():
                return self._json(200, {"done": True, "name": "", "text": ""})  # discarded: it was not a call
            if not SESSION_RE.match(name) or not done.exists():
                return self._json(200, {"done": False})
            note = json.loads(done.read_text()).get("note")
            if not note or not Path(note).is_file():
                return self._json(200, {"done": True, "name": "", "text": ""})
            return self._json(200, {"done": True, "name": Path(note).name, "text": Path(note).read_text(errors="replace")})
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        global live
        url = urlparse(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not from_this_mac(self.headers):
            return self._json(403, {"error": "not allowed"})
        if url.path == "/dictate":
            if not worker.ready:
                return self._json(503, {"error": "models loading"})
            t0 = time.time()
            d = Dictation()
            d.buf = load_audio(io.BytesIO(body))
            text = d.feed(b"", True)
            out = dictation.answer(text, parse_qs(url.query), clean=clean_dictation, names=ASR_TERMS)
            return self._json(200, {**out, "ms": round((time.time() - t0) * 1000)})

        if url.path == "/transcribe":
            if not worker.ready:
                return self._json(503, {"error": "models loading"})
            q = parse_qs(url.query)
            fmt = q.get("format", [""])[0].lower()
            ctype = (self.headers.get("Content-Type") or "").lower()
            if fmt == "f32" or "x-raw-f32" in ctype or "octet-stream" in ctype:
                audio = np.frombuffer(body[: len(body) - len(body) % 4], dtype="<f4").copy()
            elif fmt == "i16" or "x-raw-i16" in ctype:
                audio = np.frombuffer(body[: len(body) - len(body) % 2], dtype="<i2").astype(np.float32) / 32768.0
            else:
                audio = load_audio(io.BytesIO(body))
            ctx_b64 = self.headers.get("X-ASR-Context-B64") or ""
            ctx = base64.b64decode(ctx_b64).decode("utf-8") if ctx_b64 else (q.get("context", [""])[0] or None)
            try:
                max_tokens = max(1, min(1024, int(q.get("max_tokens", ["256"])[0])))
            except ValueError:
                max_tokens = 256
            t0 = time.time()
            text = worker.transcribe_raw(audio, context=ctx, max_tokens=max_tokens, priority=DICTATE)
            return self._json(200, {"text": text, "ms": round((time.time() - t0) * 1000)})

        if url.path.startswith("/subtitles/"):
            return self._json(*subs.post(url.path, parse_qs(url.query), body))

        if url.path == "/remote/audio":
            q = parse_qs(url.query)
            name, track = q.get("session", [""])[0], q.get("track", [""])[0]
            d = audio_dir() / name
            if not SESSION_RE.match(name) or track not in ("mic", "system") or not (d / "recording").exists():
                return self._json(409, {"error": "no such meeting in progress"})
            start = q.get("from", [""])[0]
            remote.take(d, track, body, int(start) if start.isdigit() else None)
            remote_last[name] = time.time()
            return self._json(200, {"ok": True})

        if url.path == "/remote/who":  # who the call window on that device shows talking
            name = parse_qs(url.query).get("session", [""])[0]
            d = audio_dir() / name
            if not SESSION_RE.match(name) or not (d / "recording").exists():
                return self._json(409, {"error": "no such meeting in progress"})
            try:
                lines = json.loads(body[:2_000_000] or b"[]")
            except ValueError:
                return self._json(400, {"error": "not JSON"})
            taken = sum(onscreen.add(d, x) for x in (lines if isinstance(lines, list) else [lines])[:500])
            return self._json(200, {"ok": True, "taken": taken})

        if url.path == "/dictate/stream":
            if not worker.ready:
                return self._json(503, {"error": "models loading"})
            q = parse_qs(url.query)
            sid, final = q.get("id", [""])[0], q.get("final", ["0"])[0] == "1"
            for old in [k for k, d in dictations.items() if time.time() - d.touched > 120]:
                dictations.pop(old, None)
            t0 = time.time()
            d, start = dictations.setdefault(sid, Dictation()), q.get("from", [""])[0]
            with d.lock:
                new = d.fit(body, int(start)) if start.isdigit() else body
                if new is None:
                    return self._json(409, {"have": d.got})
                text = d.feed(new, final)
                if final:
                    dictations.pop(sid, None)
                out = dictation.answer(text, q, final, d, clean_dictation, ASR_TERMS)
            return self._json(200, {**out, "ms": round((time.time() - t0) * 1000)})

        data = json.loads(body or b"{}") if body else {}
        if url.path == "/again":
            return self._json(*desk.post(data))
        if url.path == "/words":
            return self._json(*dictation.change(data))
        if url.path == "/words/correction":  # what he changed by hand in what was just dictated: is it worth learning?
            return self._json(200, dictation.correction(str(data.get("said") or ""), str(data.get("now") or "")))
        if url.path == "/remote/start":
            out = remote_start(str(data.get("app", "")), str(data.get("device", "")))
            return self._json(409 if "error" in out else 200, out)
        if url.path == "/remote/stop":
            return self._json(200, {"ok": remote_stop(str(data.get("session", "")), bool(data.get("discard_if_solo")))})
        if url.path in ("/meeting", "/meeting/start", "/meeting/stop"):
            d = Path(data.get("dir", ""))
            if not d.is_dir():
                return self._json(400, {"error": "dir not found"})
            if url.path == "/meeting/start":
                if not (d / "recording").exists():
                    return self._json(409, {"error": "this recording has ended"})
                with live_lock:
                    if live and live.session == d and live.state()["active"]:
                        live.read_meta()  # told again: its app has a better name now, or was not sure that this was heard
                    else:
                        if live:
                            live.stop()
                        live = Live(d)
                return self._json(200, {"live": d.name})
            if url.path == "/meeting/stop":
                threading.Thread(target=finish_meeting, args=(d, bool(data.get("discard_if_solo"))), daemon=True).start()
                return self._json(202, {"ok": True})
            jobs.put(d)
            return self._json(202, {"queued": jobs.qsize()})
        if url.path == "/live/ask":
            if not live:
                return self._json(409, {"error": "no meeting in progress"})
            try:
                return self._json(200, {"answer": live.ask(str(data.get("q", "")).strip())})
            except Exception as e:  # noqa: BLE001
                return self._json(503, {"error": f"local LLM unavailable: {e}"})
        if url.path == "/live/suggest":
            if live:
                live._maybe_suggest(force=True)
            return self._json(200, {"ok": bool(live)})
        self._json(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """Somebody hanging up in the middle is no fault; anything else is, and goes to the log."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def main() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not HOTWORDS_FILE.exists():
        HOTWORDS_FILE.write_text("# One name or term per line; the recognizer is biased toward these.\n"
                                 f"{OWNER}\n")
    if not CONTEXT_FILE.exists():
        CONTEXT_FILE.write_text(
            "# Read by the live meeting copilot so its suggestions fit you. Edit freely.\n"
            f"{OWNER}: (say here who you are and what you work on, in a line or two).\n"
            "Prefers short, direct, specific suggestions with numbers and next steps.\n")
    threading.Thread(target=job_loop, daemon=True).start()
    threading.Thread(target=remote_watchdog, daemon=True).start()
    threading.Thread(target=drop_old_audio, daemon=True).start()
    threading.Thread(target=summaries_later, daemon=True).start()
    requeue_pending()
    desk.start()
    threading.Thread(target=dictation.ordinary, args=("",), daemon=True).start()  # the Mac's list of words, before it is needed
    srv = Server(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    log(f"righthand speech service on 127.0.0.1:{PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()

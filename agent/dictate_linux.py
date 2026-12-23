"""Righthand live-streaming hold-to-talk dictation daemon for Linux (GNOME/Wayland). Stdlib only.

Zero keyboard grabbing (read-only passive evdev observer only — never uses EVIOCGRAB):
  - Right Alt is remapped at the kernel/udev hwdb level (90-righthand-ralt-f24.hwdb) to inert KEY_F24 (194)
    so holding Right Alt sets zero modifier bits in GNOME while every other key stays 100% native.
  - Hold Right Alt -> shows floating "Listening" pill (dictate_hud_linux.py), streams 16 kHz mono PCM
    every ~0.3 s to the Righthand hub's /speech/dictate/stream (Qwen3-ASR on your Mac), and types/pastes
    confirmed words live as you speak (Backspace + wl-copy + Shift+Insert, works for Arabic + English
    regardless of active US/Arabic keyboard layout).
  - Release Right Alt -> switches pill to "Transcribing", sends final 150 ms tail, applies final diff,
    restores previous clipboard, and hides the pill.
  - Tiny /dev/uinput device registers ONLY Backspace, Left Shift, and Insert (cannot stick any other key).
"""
from __future__ import annotations

import fcntl
import glob
import http.client
import json
import os
import queue
import select
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
HUB = os.environ.get("RIGHTHAND_HUB", "").rstrip("/")  # the Mac that runs Righthand, e.g. http://my-mac.my-tailnet.ts.net
MIC_SOURCE = os.environ.get("RIGHTHAND_MIC_SOURCE", "@DEFAULT_SOURCE@")
CLEAN = os.environ.get("RIGHTHAND_DICTATE_CLEAN", "0")
PID_FILE = Path("/tmp/righthand-dictate.pid")
MAX_RECORD_S = 120
HOLD_HUD_DELAY_S = 0.20
MIN_HOLD_S = 0.25
TAIL_S = 0.15
MIN_STREAM_FIRST = 12800  # 0.40 s — server requires >= 0.4 s before first transcript
MIN_STREAM_CHUNK = 6400   # 0.20 s of 16 kHz mono s16le per subsequent tick

# Linux evdev / uinput ioctls (x86_64 / arm64)
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_DEV_SETUP = 0x405C5503
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
EV_SYN, EV_KEY = 0x00, 0x01
KEY_BACKSPACE = 14
KEY_LEFTSHIFT = 42
KEY_INSERT = 110
KEY_F24 = 194  # Right Alt remapped via /etc/udev/hwdb.d/90-righthand-ralt-f24.hwdb

TRIGGER_KEYS = {int(x) for x in os.environ.get("RIGHTHAND_DICTATE_KEYS", str(KEY_F24)).split(",") if x.strip()}
EVENT_FMT = "qqHHi"
EVENT_SIZE = struct.calcsize(EVENT_FMT)


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


class HUDClient:
    """Drives the separate floating pill HUD process via stdin."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self._start()

    def _start(self) -> None:
        hud_py = HERE / "dictate_hud_linux.py"
        if not hud_py.exists():
            return
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-I", str(hud_py)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=sys.stderr,
            )
        except OSError as e:
            log(f"could not start HUD: {e}")
            self.proc = None

    def set_phase(self, phase: str) -> None:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            if self.proc and self.proc.stdin:
                try:
                    self.proc.stdin.write((phase + "\n").encode("ascii"))
                    self.proc.stdin.flush()
                except OSError:
                    self.proc = None

    def close(self) -> None:
        with self.lock:
            if self.proc and self.proc.poll() is None:
                try:
                    if self.proc.stdin:
                        self.proc.stdin.write(b"quit\n")
                        self.proc.stdin.flush()
                    self.proc.wait(timeout=2)
                except Exception:  # noqa: BLE001
                    self.proc.terminate()
            self.proc = None


class UInputPaster:
    """Minimal /dev/uinput paster — ONLY ever emits Backspace, Left Shift, and Insert.

    Registers keybits 1..247 purely so udev/libinput classifies the virtual device as
    ID_INPUT_KEYBOARD=1 (devices with <32 keybits are ignored by Mutter/libinput).
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.fd = os.open("/dev/uinput", os.O_WRONLY)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        for k in range(1, 248):
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
        setup = struct.pack("HHHH80sI", 0x03, 0x1234, 0x5678, 1, b"Righthand Dictation", 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(0.15)

    def _emit_key(self, code: int, value: int) -> None:
        buf = struct.pack(EVENT_FMT, 0, 0, EV_KEY, code, value) + struct.pack(EVENT_FMT, 0, 0, EV_SYN, 0, 0)
        os.write(self.fd, buf)

    def backspace(self, n: int) -> None:
        with self.lock:
            for _ in range(max(0, n)):
                self._emit_key(KEY_BACKSPACE, 1)
                time.sleep(0.004)
                self._emit_key(KEY_BACKSPACE, 0)
                time.sleep(0.004)

    def shift_insert(self) -> None:
        with self.lock:
            self._emit_key(KEY_LEFTSHIFT, 1)
            time.sleep(0.012)
            self._emit_key(KEY_INSERT, 1)
            time.sleep(0.012)
            self._emit_key(KEY_INSERT, 0)
            time.sleep(0.012)
            self._emit_key(KEY_LEFTSHIFT, 0)
            time.sleep(0.015)

    def close(self) -> None:
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


class Capture:
    """In-memory streaming 16 kHz mono s16le capture via parec (ignored by righthand-recorder)."""

    def __init__(self, source: str) -> None:
        self.buf = bytearray()
        self.buf_lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.proc = subprocess.Popen(
            [
                "parec",
                "--client-name=righthand-dictate",
                f"--device={source}",
                "--format=s16le",
                "--rate=16000",
                "--channels=1",
                "--latency-msec=40",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        while not self.stop_evt.is_set():
            b = self.proc.stdout.read(1280)  # 40 ms unbuffered
            if not b:
                break
            with self.buf_lock:
                self.buf.extend(b)

    def take_from(self, offset: int) -> tuple[bytes, int]:
        with self.buf_lock:
            n = len(self.buf)
            n -= n % 2
            if n <= offset:
                return b"", offset
            return bytes(self.buf[offset:n]), n

    def stop(self, tail_s: float = 0.0) -> bytes:
        if tail_s > 0:
            time.sleep(tail_s)
        self.stop_evt.set()
        try:
            self.proc.terminate()
            self.proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        self.reader.join(timeout=1)
        with self.buf_lock:
            n = len(self.buf) - (len(self.buf) % 2)
            return bytes(self.buf[:n])


class HubStream:
    """Kept-alive HTTP client to /speech/dictate/stream on the Mac hub."""

    def __init__(self) -> None:
        u = urlparse(HUB)
        self.host, self.port, self.https = u.hostname, u.port, u.scheme == "https"
        self.conn: http.client.HTTPConnection | None = None

    def send(self, sid: str, pcm: bytes, *, final: bool) -> str | None:
        path = f"/speech/dictate/stream?id={sid}&final={1 if final else 0}&clean={CLEAN}"
        for attempt in (1, 2):
            try:
                if self.conn is None:
                    cls = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
                    self.conn = cls(self.host, self.port, timeout=60)
                self.conn.request("POST", path, body=pcm, headers={"Content-Type": "application/octet-stream"})
                r = self.conn.getresponse()
                data = r.read()
                if r.status != 200:
                    log(f"stream HTTP {r.status}")
                    return None
                return str(json.loads(data).get("text") or "")
            except (OSError, http.client.HTTPException, ValueError) as e:
                self.conn = None
                if attempt == 2:
                    log(f"stream error: {e}")
                    return None
        return None


# Clipboard through the righthand-hud GNOME Shell extension. wl-copy/wl-paste open a hidden
# window on GNOME (no data-control protocol), which flashes in the dock on every call.
# Falls back to wl-clipboard if the extension isn't loaded.
_SHELL_CLIP = ["busctl", "--user", "--json=short", "--", "call",
               "org.gnome.Shell", "/app/righthand/Hud", "app.righthand.Hud"]


def _wl_paste() -> bytes | None:
    try:
        p = subprocess.run(_SHELL_CLIP + ["GetClipboard"], capture_output=True, timeout=1)
        if p.returncode == 0:
            text = json.loads(p.stdout)["data"][0]
            return text.encode("utf-8") if text else None
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError):
        pass
    try:
        p = subprocess.run(["wl-paste", "--no-newline", "--type", "text/plain;charset=utf-8"],
                           capture_output=True, timeout=2)
        return p.stdout if p.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None


def _wl_copy(data: bytes, *, primary: bool = False, timeout: float = 2.0) -> bool:
    if b"\x00" not in data and len(data) <= 32768:
        try:
            p = subprocess.run(
                _SHELL_CLIP + ["SetClipboard", "sb", data.decode("utf-8", errors="replace"),
                               "true" if primary else "false"],
                capture_output=True, timeout=1,
            )
            if p.returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    cmd = ["wl-copy", "--type", "text/plain;charset=utf-8"]
    if primary:
        cmd.append("--primary")
    try:
        # Prefer argv over stdin pipe: faster (~30ms) and avoids pipe/FD inheritance hangs.
        if b"\x00" not in data and len(data) <= 32768:
            text = data.decode("utf-8", errors="replace")
            p = subprocess.run(
                cmd + ["--", text],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
        else:
            p = subprocess.run(
                cmd,
                input=data,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
        return p.returncode == 0
    except subprocess.TimeoutExpired:
        log(f"wl-copy{' --primary' if primary else ''} timed out ({timeout:.1f}s)")
        return False
    except OSError as e:
        log(f"wl-copy error: {e}")
        return False


class StreamingSession:
    """One live-streaming dictation session — mirrors Righthand.swift's liveTick / applyLive."""

    def __init__(self, paster: UInputPaster, hud: HUDClient) -> None:
        self.paster = paster
        self.hud = hud
        self.sid = uuid.uuid4().hex[:12]
        self.cap = Capture(MIC_SOURCE)
        self.hub = HubStream()
        self.started = time.monotonic()
        self.release_evt = threading.Event()
        self.frozen = False
        self.typed = ""
        self.last_words: list[str] = []
        self.sent = 0
        self.saved_clip: bytes | None = None
        self.clip_touched = False
        self.last_payload: bytes | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def freeze(self) -> None:
        self.frozen = True

    def release(self) -> None:
        self.release_evt.set()

    def _apply(self, text: str, *, final: bool) -> None:
        if self.frozen:
            return
        target = text
        if not final:
            words = text.split()
            n = 0
            while n < min(len(words), len(self.last_words)) and (
                words[n].rstrip(".,!?;:،؟").lower() == self.last_words[n].rstrip(".,!?;:،؟").lower()
            ):
                n += 1
            self.last_words = words
            target = " ".join(words[:n])
        same = 0
        lim = min(len(self.typed), len(target))
        while same < lim and self.typed[same] == target[same]:
            same += 1
        delete = len(self.typed) - same
        if not final and (len(target) <= same or delete > 40):
            return
        if delete == 0 and len(target) == same:
            return
        add = target[same:]
        if not self.clip_touched and add:
            self.saved_clip = _wl_paste()
            self.clip_touched = True
        if delete:
            self.paster.backspace(delete)
        if add:
            payload = add.encode("utf-8")
            self.last_payload = payload
            _wl_copy(payload, primary=False)
            _wl_copy(payload, primary=True, timeout=1.5)
            time.sleep(0.05)
            self.paster.shift_insert()
        self.typed = target
        log(f"stream{' final' if final else ''}: -{delete} +{len(add)} chars ({len(target)} total)")

    def _run(self) -> None:
        try:
            while not self.release_evt.wait(0.04):
                if time.monotonic() - self.started >= HOLD_HUD_DELAY_S:
                    self.hud.set_phase("listening")
                    break

            while not self.release_evt.is_set():
                if time.monotonic() - self.started > MAX_RECORD_S:
                    break
                chunk, new_off = self.cap.take_from(self.sent)
                need = MIN_STREAM_FIRST if self.sent == 0 else MIN_STREAM_CHUNK
                if len(chunk) < need:
                    self.release_evt.wait(0.03)
                    continue
                self.sent = new_off
                t0 = time.monotonic()
                text = self.hub.send(self.sid, chunk, final=False)
                if text:
                    log(f"tick ({len(chunk)//32}ms audio, {(time.monotonic()-t0)*1000:.0f}ms rtt): {len(text)} characters")
                if text is not None:
                    self._apply(text, final=False)

            held = time.monotonic() - self.started
            if held < MIN_HOLD_S:
                self.cap.stop(tail_s=0.0)
                return

            self.hud.set_phase("transcribing")
            all_pcm = self.cap.stop(tail_s=TAIL_S)
            if len(all_pcm) < 8000:
                return
            tail = all_pcm[self.sent:] if self.sent < len(all_pcm) else b""
            self.sent = len(all_pcm)
            text = self.hub.send(self.sid, tail, final=True)
            if text is not None:
                self._apply(text, final=True)
                log(f"done ({len(all_pcm)/32000:.1f}s): {len(text)} characters")
        except Exception as e:  # noqa: BLE001
            log(f"session error: {e}")
        finally:
            self.hud.set_phase("hide")
            if self.clip_touched and self.saved_clip is not None:
                prev, expected = self.saved_clip, self.last_payload

                def _restore() -> None:
                    time.sleep(0.45)
                    if _wl_paste() == expected:
                        _wl_copy(prev, primary=False)

                threading.Thread(target=_restore, daemon=True).start()


def _typing_keyboard_paths() -> list[str]:
    paths = []
    for p in sorted(glob.glob("/dev/input/event*")):
        if not os.access(p, os.R_OK):
            continue
        b = os.path.basename(p)
        name_p = Path(f"/sys/class/input/{b}/device/name")
        name = name_p.read_text(errors="ignore").strip() if name_p.exists() else ""
        if name == "Righthand Dictation":
            continue
        ev_p = Path(f"/sys/class/input/{b}/device/capabilities/ev")
        rel_p = Path(f"/sys/class/input/{b}/device/capabilities/rel")
        if not ev_p.exists():
            continue
        try:
            ev_mask = int(ev_p.read_text().strip(), 16)
            rel_mask = int(rel_p.read_text().strip(), 16) if rel_p.exists() else 0
        except ValueError:
            continue
        if (ev_mask & 0x100002) == 0x100002 and rel_mask == 0:
            paths.append(p)
    return paths


def main() -> None:
    paster = UInputPaster()
    hud = HUDClient()
    events: queue.SimpleQueue[tuple[str, int]] = queue.SimpleQueue()
    stop = threading.Event()
    PID_FILE.write_text(str(os.getpid()) + "\n")

    def worker() -> None:
        session: StreamingSession | None = None
        active_key: int | None = None
        while not stop.is_set():
            try:
                kind, code = events.get(timeout=0.5)
            except queue.Empty:
                continue
            if kind == "down":
                if session is None or not session.thread.is_alive():
                    active_key = code
                    session = StreamingSession(paster, hud)
            elif kind == "up":
                if session is not None and (active_key is None or code == active_key):
                    session.release()
                    active_key = None
            elif kind == "other":
                if session is not None and session.thread.is_alive():
                    session.freeze()

    threading.Thread(target=worker, daemon=True).start()

    def _on_exit(*_):
        stop.set()

    signal.signal(signal.SIGTERM, _on_exit)
    signal.signal(signal.SIGINT, _on_exit)

    # Read-only passive evdev observer (NEVER uses EVIOCGRAB)
    fds: dict[int, str] = {}
    last_scan = 0.0
    log(f"righthand passive live-streaming dictation ready (hub {HUB}, source={MIC_SOURCE}, keys={sorted(TRIGGER_KEYS)}, pid={os.getpid()})")
    try:
        while not stop.is_set():
            now = time.monotonic()
            if now - last_scan >= 5.0:
                last_scan = now
                wanted = set(_typing_keyboard_paths())
                for fd, path in list(fds.items()):
                    if path not in wanted:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                        fds.pop(fd, None)
                opened = set(fds.values())
                for path in sorted(wanted - opened):
                    try:
                        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                        fds[fd] = path
                        name_p = Path(f"/sys/class/input/{os.path.basename(path)}/device/name")
                        name = name_p.read_text(errors="ignore").strip() if name_p.exists() else path
                        log(f"observing keyboard (read-only) {path} ({name})")
                    except OSError:
                        pass
            if not fds:
                stop.wait(1.0)
                continue
            r, _, _ = select.select(list(fds.keys()), [], [], 0.5)
            for fd in r:
                try:
                    data = os.read(fd, EVENT_SIZE * 64)
                except OSError:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fds.pop(fd, None)
                    continue
                for off in range(0, len(data) - (len(data) % EVENT_SIZE), EVENT_SIZE):
                    _, _, ev_type, code, value = struct.unpack_from(EVENT_FMT, data, off)
                    if ev_type != EV_KEY:
                        continue
                    if code in TRIGGER_KEYS:
                        if value == 1:
                            events.put(("down", code))
                        elif value == 0:
                            events.put(("up", code))
                    elif value == 1:
                        events.put(("other", code))
    finally:
        for fd in list(fds):
            try:
                os.close(fd)
            except OSError:
                pass
        PID_FILE.unlink(missing_ok=True)
        hud.close()
        paster.close()


if __name__ == "__main__":
    main()

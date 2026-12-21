"""Righthand meeting recorder for a Linux laptop (PipeWire / PulseAudio tools). Stdlib only.

Watches for another app using the microphone (Zoom, Teams, Meet in a browser, ...). After a few seconds of
use it starts capturing the microphone and the system audio and streams both to the Righthand hub, where they are
transcribed live (captions + copilot at <hub>/#meeting) and turned into notes when the call ends. Nothing is
stored or processed in the cloud; audio only goes to the user's own Mac over the tailnet.

When the notes are ready they are written into the Obsidian vault's `meetings/` folder on this machine.

Environment: RIGHTHAND_HUB (hub base URL), RIGHTHAND_NODE_NAME (this device's name on the hub).
Settings: ~/.config/righthand/recorder.json  {"auto": true, "ignore": ["App name", ...], "max_hours": 4}
"""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

HUB = os.environ.get("RIGHTHAND_HUB", "").rstrip("/")  # the Mac that runs Righthand, e.g. http://my-mac.my-tailnet.ts.net
DEVICE = os.environ.get("RIGHTHAND_NODE_NAME", "linux")
CLIENT = "righthand-recorder"                      # how our own capture streams are named, so we never detect ourselves
SETTINGS = Path.home() / ".config" / "righthand" / "recorder.json"
START_AFTER_S, STOP_AFTER_S, POLL_S = 4, 15, 2
CHUNK = 16000                                  # bytes per upload: 0.5 s of 16 kHz mono 16-bit audio
# Programs that capture the mic without it being a call: recorders, dictation tools, volume meters.
IGNORE_BINARIES = {"parec", "parecord", "pw-record", "pw-cat", "pacat", "ffmpeg", "gnome-shell", "pavucontrol",
                   "gnome-control-center", "tapeback", "python3", "python", "wireplumber", "xdg-desktop-portal"}
NAMES = {"zoom": "Zoom", "teams": "Teams", "teams-for-linux": "Teams", "brave": "Brave", "chrome": "Chrome", "chromium": "Chromium",
         "firefox": "Firefox", "slack": "Slack", "discord": "Discord", "telegram-desktop": "Telegram", "signal-desktop": "Signal",
         "webex": "Webex", "skypeforlinux": "Skype"}
# Dedicated call apps: announce immediately when recording starts instead of waiting for another voice.
CALL_APPS = {"Teams", "Zoom", "Webex", "Slack", "Discord", "Skype"}


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def settings() -> dict:
    try:
        return {"auto": True, "ignore": [], "max_hours": 4, "popup": False, **json.loads(SETTINGS.read_text())}
    except (OSError, ValueError):
        return {"auto": True, "ignore": [], "max_hours": 4, "popup": False}


def pactl_json(*args: str):
    p = subprocess.run(["pactl", "-f", "json", *args], capture_output=True, text=True, timeout=10)
    return json.loads(p.stdout or "null") if p.returncode == 0 else None


def mic_users() -> list[str]:
    """Names of apps capturing from a real microphone right now (not from a speaker monitor, not paused)."""
    outputs = pactl_json("list", "source-outputs") or []
    if not outputs:
        return []
    monitors = {s.get("index") for s in pactl_json("list", "sources") or [] if str(s.get("name", "")).endswith(".monitor")}
    ignore = {i.lower() for i in settings()["ignore"]}
    users = []
    for o in outputs:
        props = o.get("properties") or {}
        binary = os.path.basename(str(props.get("application.process.binary", ""))).lower()
        name = str(props.get("application.name") or binary or "an app")
        if (o.get("source") in monitors or o.get("corked") or name == CLIENT or binary in IGNORE_BINARIES
                or "peak detect" in str(props.get("media.name", "")).lower() or name.lower() in ignore):
            continue
        users.append(NAMES.get(binary, name))
    return users


def _open_copilot(url: str) -> None:
    for browser in ("brave-browser", "brave", "google-chrome", "chromium"):
        if subprocess.run(["which", browser], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            subprocess.Popen([browser, f"--app={url}", "--window-size=480,720"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
    if subprocess.run(["flatpak", "info", "com.brave.Browser"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        subprocess.Popen(["flatpak", "run", "com.brave.Browser", f"--app={url}", "--window-size=480,720"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def notify(title: str, text: str = "", *, critical: bool = False, action_label: str = "", open_target: str = "") -> None:
    """Show a GNOME notification. With critical=True it bypasses screen-share banner suppression;
    with action_label + open_target it adds a clickable button that opens the URL/file in a background thread."""
    cmd = ["notify-send", "-a", "Righthand", "-i", "audio-input-microphone"]
    if critical:
        cmd += ["-u", "critical"]
    if action_label and open_target:
        cmd += ["-A", f"open={action_label}"]

        def _wait() -> None:
            try:
                p = subprocess.run([*cmd, title, text], capture_output=True, text=True, timeout=600)
                if p.returncode != 0:
                    log(f"notify-send failed ({p.returncode}): {(p.stderr or p.stdout).strip()}")
                elif p.stdout.strip() == "open":
                    if open_target.startswith(("http://", "https://")):
                        _open_copilot(open_target)
                    else:
                        subprocess.Popen(["xdg-open", open_target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except Exception as e:  # noqa: BLE001
                log(f"notify failed: {e}")

        threading.Thread(target=_wait, daemon=True).start()
        return
    try:
        subprocess.run([*cmd, title, text], timeout=5)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------------------------- hub

class Hub:
    """Small JSON/bytes client for the hub with a kept-open connection (audio chunks go out twice a second)."""

    def __init__(self) -> None:
        u = urlparse(HUB)
        self.host, self.port, self.https = u.hostname, u.port, u.scheme == "https"
        self.conn: http.client.HTTPConnection | None = None

    def request(self, method: str, path: str, body: bytes | None = None, ctype: str = "application/json", timeout: int = 20):
        for attempt in (1, 2):
            try:
                if self.conn is None:
                    cls = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
                    self.conn = cls(self.host, self.port, timeout=timeout)
                self.conn.request(method, path, body=body, headers={"Content-Type": ctype} if body is not None else {})
                r = self.conn.getresponse()
                data = r.read()
                return r.status, (json.loads(data) if data else {})
            except (OSError, http.client.HTTPException, ValueError):
                self.conn = None
                if attempt == 2:
                    raise
        raise OSError("unreachable")

    def post(self, path: str, obj: dict):
        return self.request("POST", path, json.dumps(obj).encode())


# ---------------------------------------------------------------------------------------------- one meeting

class Meeting:
    def __init__(self, app: str, session: str) -> None:
        self.app, self.session, self.started = app, session, time.time()
        self.announced = False  # stays quiet until someone else on the call is heard
        self.stop_evt = threading.Event()
        self.procs = []
        for track, device in (("mic", "@DEFAULT_SOURCE@"), ("system", "@DEFAULT_MONITOR@")):
            p = subprocess.Popen(["parec", f"--client-name={CLIENT}", "--format=s16le", "--rate=16000", "--channels=1",
                                  "--latency-msec=200", f"--device={device}"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.procs.append(p)
            threading.Thread(target=self._upload, args=(track, p), daemon=True).start()

    def _upload(self, track: str, proc: subprocess.Popen) -> None:
        hub, path, pending = Hub(), f"/speech/remote/audio?session={quote(self.session)}&track={track}", b""
        while not self.stop_evt.is_set():
            data = proc.stdout.read(CHUNK)
            if not data:
                break
            pending += data
            try:
                status, _ = hub.request("POST", path, pending, "application/octet-stream")
                if status == 409:  # the hub ended this meeting
                    self.stop_evt.set()
                pending = b""
            except OSError:
                pending = pending[-CHUNK * 120:]  # hub unreachable: keep the last minute and try again

    def stop(self) -> None:
        self.stop_evt.set()
        for p in self.procs:
            p.terminate()
        try:
            Hub().post("/speech/remote/stop", {"session": self.session, "discard_if_solo": True})
        except OSError as e:
            log(f"could not tell the hub the meeting ended: {e}")


def meetings_dir() -> Path:
    """The `meetings` folder of the first Obsidian vault that has one; otherwise ~/Documents/Meetings."""
    for cfg in (Path.home() / ".var/app/md.obsidian.Obsidian/config/obsidian/obsidian.json", Path.home() / ".config/obsidian/obsidian.json"):
        try:
            for v in json.loads(cfg.read_text()).get("vaults", {}).values():
                d = Path(v["path"]) / "meetings"
                if d.is_dir():
                    return d
        except (OSError, ValueError, KeyError):
            pass
    return Path.home() / "Documents" / "Meetings"


def save_notes(m: Meeting) -> None:
    """Wait for the hub to finish the notes, then write them into the vault."""
    hub = Hub()
    for _ in range(360):
        time.sleep(10)
        try:
            _, out = hub.request("GET", f"/speech/remote/note?session={quote(m.session)}")
        except OSError:
            continue
        if not out.get("done"):
            continue
        if not out.get("text"):
            log(f"{m.session}: no speech, no notes")
            return
        start = time.localtime(m.started)
        minutes = max(1, round((time.time() - m.started) / 60))
        title = next((l[2:].strip() for l in out["text"].splitlines() if l.startswith("# ")), "Meeting")
        front = (f"---\ndate: {time.strftime('%Y-%m-%d', start)}\ntime: \"{time.strftime('%H:%M', start)}\"\n"
                 f"app: {m.app}\ntitle: \"{title.replace(chr(34), chr(39))}\"\nsource: righthand\ntags: [meeting]\n---\n\n")
        d = meetings_dir()
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{time.strftime('%Y-%m-%d_%H-%M-%S', start)}.md"
        f.write_text(front + out["text"])
        log(f"{m.session}: notes written to {f} ({minutes} min meeting)")
        notify("Meeting notes ready", title, critical=True, action_label="Open Notes", open_target=str(f))
        return
    log(f"{m.session}: gave up waiting for notes")


def main() -> None:
    log(f"righthand recorder: watching the microphone, hub {HUB}")
    meeting: Meeting | None = None
    active_since: float | None = None
    last_active = 0.0
    retry_at = 0.0
    while True:
        time.sleep(POLL_S)
        try:
            users = mic_users()
        except Exception as e:  # noqa: BLE001
            log(f"cannot list microphone users: {e}")
            continue
        now, cfg = time.time(), settings()
        if users:
            active_since = active_since or now
            last_active = now
            if meeting is None and cfg["auto"] and now - active_since >= START_AFTER_S and now >= retry_at:
                try:
                    status, out = Hub().post("/speech/remote/start", {"app": users[0], "device": DEVICE})
                except OSError as e:
                    status, out = 0, {"error": str(e)}
                if status == 200 and out.get("session"):
                    meeting = Meeting(users[0], out["session"])
                    log(f"recording {users[0]} -> {out['session']}")
                    if users[0] in CALL_APPS:
                        meeting.announced = True
                        url = f"{HUB}/#meeting"
                        if cfg.get("popup"):
                            _open_copilot(url)
                        notify(f"Recording {meeting.app}", "Transcribing on your Mac. Click to open Copilot.",
                               critical=True, action_label="Open Copilot", open_target=url)
                else:
                    err = str(out.get("error", status))
                    log(f"not recording: {err}")
                    if users[0] in CALL_APPS:
                        notify(f"NOT recording {users[0]}!", err, critical=True)
                    retry_at = now + 10
        else:
            active_since = None
        if meeting and not meeting.announced:
            # Dictation and voice notes also use the mic. Say nothing until another voice is heard on the call.
            try:
                _, state = Hub().request("GET", "/speech/live")
                if state.get("session") == meeting.session and any(c.get("who") != "Me" for c in state.get("captions") or []):
                    meeting.announced = True
                    url = f"{HUB}/#meeting"
                    if cfg.get("popup"):
                        _open_copilot(url)
                    notify(f"Recording {meeting.app}", f"Transcribing on your Mac. Click to open Copilot.",
                           critical=True, action_label="Open Copilot", open_target=url)
            except OSError:
                pass
        ended = meeting and (meeting.stop_evt.is_set() or now - last_active >= STOP_AFTER_S
                             or now - meeting.started > cfg["max_hours"] * 3600)
        if meeting and ended:
            log(f"meeting ended: {meeting.session}")
            meeting.stop()
            if meeting.announced:
                notify("Meeting ended", "Writing transcript and notes…")
            threading.Thread(target=save_notes, args=(meeting,), daemon=True).start()
            meeting = None
            retry_at = now + 5


if __name__ == "__main__":
    main()

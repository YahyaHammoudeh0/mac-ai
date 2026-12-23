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
import socket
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
RATE = 32000                                   # bytes a second: 16 kHz, mono, 16 bits
CHUNK = RATE // 2                              # what is read, and usually sent, at a time
PIECE = RATE * 10                              # what is sent at a time while catching up after an outage
KEEP = RATE * 300                              # sound kept for a hub that does not answer: five minutes of each track
SLOWEST_S = 10                                 # between two tries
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
        while True:
            new = self.conn is None
            try:
                if new:
                    cls = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
                    self.conn = cls(self.host, self.port, timeout=timeout)
                self.conn.request(method, path, body=body, headers={"Content-Type": ctype} if body is not None else {})
                r = self.conn.getresponse()
                data = r.read()
            except (OSError, http.client.HTTPException) as e:
                self.conn.close()
                self.conn = None
                if new or isinstance(e, (TimeoutError, socket.timeout)):  # at once again only where a kept-open connection had been closed
                    raise OSError(str(e) or type(e).__name__) from None
                continue
            try:
                return r.status, json.loads(data) if data else {}
            except ValueError:  # an error page of what stands before the hub: the status says enough
                if r.status == 200:
                    raise OSError("the answer was not the hub's") from None
                return r.status, {}

    def post(self, path: str, obj: dict):
        return self.request("POST", path, json.dumps(obj).encode())


# ---------------------------------------------------------------------------------------------- who is talking

TEAMS = "com.github.IsmaelMartinez.teams_for_linux"
TEAMS_LATE_S = 0.25  # it looks at its own window twice a second, so what it says is this old on average
TEAMS_HINT = ("Teams for Linux can tell who is speaking, which puts names into the notes. To allow it, set "
              '"dbusControl": {"enabled": true, "callParticipants": true} in its config.json and restart it. '
              "Every program of your login can then also read those names, mute you, and answer or leave calls.")


class TeamsWindow:
    """Who the window of Teams for Linux (2.33 or later) shows in the call and who of them is talking, as it says itself
    on the session bus if its owner allowed that. This only listens. It never asks Teams to do anything."""

    def __init__(self) -> None:
        self.people: list[tuple[str, bool]] | None = None  # [(name, talks)]; None: no call, or not known
        self.in_call = self.hinted = False
        self.tells = False  # it has answered: it is allowed to tell, and needs no hint
        self.gio = None
        try:
            from gi.repository import Gio, GLib  # part of every GNOME desktop; without it the notes say "Others"
        except (ImportError, ValueError):
            log("no names from the call window: python3-gobject is not installed")
            return
        self.gio, self.glib = Gio, GLib
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        Gio, GLib = self.gio, self.glib
        try:
            context = GLib.MainContext.new()
            context.push_thread_default()
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            path, face = "/" + TEAMS.replace(".", "/"), TEAMS + ".Control"

            def signal(_bus, _sender, _path, _face, name, args) -> None:  # from the owner of that name on the bus only
                if name in ("CallParticipantsChanged", "InCallChanged") and args.n_children():
                    self.told(name, args.unpack()[0])

            def there(*_) -> None:  # Teams started, or this did: ask once for what was said before
                def answer(_bus, result) -> None:
                    try:
                        self.told("GetState", bus.call_finish(result).unpack()[0])
                    except GLib.Error as e:
                        log(f"Teams did not say who is in the call: {e.message}")
                bus.call(TEAMS, path, face, "GetState", None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NO_AUTO_START, 3000, None, answer)

            bus.signal_subscribe(TEAMS, face, None, path, None, Gio.DBusSignalFlags.NONE, signal)
            Gio.bus_watch_name_on_connection(bus, TEAMS, Gio.BusNameWatcherFlags.NONE, there, lambda *_: self.told("InCallChanged", False))
            GLib.MainLoop.new(context, False).run()
        except Exception as e:  # noqa: BLE001
            log(f"no names from the call window: {e}")
            self.people = None

    def told(self, what: str, value) -> None:
        """Take in one message of Teams. Anything that is not as expected counts as not known."""
        try:
            if what == "GetState":
                state = json.loads(value)
                self.in_call, value = state.get("inCall") is True, state.get("callParticipants")
            elif what == "InCallChanged":
                self.in_call = value is True
                if self.in_call:
                    self.tells = True
                    return  # the people follow in a message of their own
                value = None
            else:
                value = json.loads(value)
            people = [(str(p["name"])[:200], p.get("speaking") is True) for p in value[:100]] if isinstance(value, list) else None
        except (ValueError, TypeError, KeyError, AttributeError):
            people = None
        self.people = people
        self.tells = self.tells or self.in_call or people is not None

    def hint(self, app: str) -> None:
        """Say once, in the log, how Teams could be allowed to tell."""
        if app == "Teams" and self.gio and not self.tells and not self.hinted:
            self.hinted = True
            log(TEAMS_HINT)


# ---------------------------------------------------------------------------------------------- one meeting

class Backlog:
    """One track's sound that is not on the hub yet, and where in the recording it begins. Of an outage longer than KEEP
    the oldest is let go; the hub puts silence there, as each piece says where it belongs."""

    def __init__(self) -> None:
        self.data, self.start, self.closed, self.changed = bytearray(), 0, False, threading.Condition()

    def add(self, sound: bytes) -> None:
        with self.changed:
            self.data += sound
            self._drop(len(self.data) - KEEP)
            self.changed.notify()

    def close(self) -> None:
        with self.changed:
            self.closed = True
            self.changed.notify()

    def next(self, most: int) -> tuple[int, bytes]:
        """What to send now; waits for sound. Nothing: there is no more, and none will come."""
        with self.changed:
            while not self.data and not self.closed:
                self.changed.wait()
            return self.start, bytes(self.data[:most])

    def sent(self, end: int) -> None:
        with self.changed:
            self._drop(end - self.start)

    def _drop(self, n: int) -> None:
        if n > 0:
            del self.data[:n]
            self.start += n


class Meeting:
    def __init__(self, app: str, session: str, teams: TeamsWindow | None = None, sources=None) -> None:
        self.app, self.session, self.started = app, session, time.time()
        self.announced = False  # stays quiet until someone else on the call is heard
        self.stop_evt = threading.Event()  # the call is over, here or on the hub
        self.leave = threading.Event()     # nothing more is tried
        self.heard, self.heard_at = 0, time.monotonic()  # bytes of the others' sound read so far, and when the last came
        self.names: list[dict] = []
        self.procs, self.senders = [], []
        for track, device in (("mic", "@DEFAULT_SOURCE@"), ("system", "@DEFAULT_MONITOR@")):
            p = sources[track] if sources else subprocess.Popen(
                ["parec", f"--client-name={CLIENT}", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=200", f"--device={device}"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.procs.append(p)
            backlog = Backlog()
            # read and sent apart, so that a hub that hangs does not hold up the sound, nor the clock that names go by
            threading.Thread(target=self._read, args=(track, p, backlog), daemon=True).start()
            self._sender(self._upload, track, backlog)
        if teams:
            threading.Thread(target=self._watch, args=(teams,), daemon=True).start()
            self._sender(self._tell)

    def _sender(self, do, *args) -> None:
        self.senders.append(threading.Thread(target=do, args=args, daemon=True))
        self.senders[-1].start()

    def _read(self, track: str, proc, backlog: Backlog) -> None:
        while True:
            sound = proc.stdout.read(CHUNK)
            if not sound:
                return backlog.close()
            if track == "system":
                self.heard, self.heard_at = self.heard + len(sound), time.monotonic()
            backlog.add(sound)

    def _send(self, hub: Hub, path: str, body: bytes, ctype: str = "application/json") -> int:
        try:
            return hub.request("POST", path, body, ctype)[0]
        except (OSError, ValueError, http.client.HTTPException):
            return 0

    def _upload(self, track: str, backlog: Backlog) -> None:
        hub, path, pause = Hub(), f"/speech/remote/audio?session={quote(self.session)}&track={track}&from=", 0
        while not self.leave.is_set():
            start, sound = backlog.next(CHUNK if pause else PIECE)  # a small one to see whether the hub is well again
            if not sound:
                return
            status = self._send(hub, path + str(start), sound, "application/octet-stream")
            if status == 200:
                backlog.sent(start + len(sound))
                pause = 0
            elif status == 409:  # the hub ended this meeting
                return self.stop_evt.set()
            else:  # it is away or not well: less and less often, so as not to make it worse
                pause = min(SLOWEST_S, pause * 2 or 1)
                self.leave.wait(pause)

    def at(self) -> float:
        """Now, in seconds of the recording. Sound comes in blocks: since the last one some time has passed."""
        return max(0.0, self.heard / RATE + min(0.6, time.monotonic() - self.heard_at) - TEAMS_LATE_S)

    def _watch(self, teams: TeamsWindow) -> None:
        """Note who the call window shows talking, whenever that changes, and every few seconds while it does not."""
        last, said_at = None, 0.0
        while not self.stop_evt.wait(0.1):
            people, now = teams.people, time.monotonic()
            if people == last and (people is None or now - said_at < 3):  # None: not in a call in Teams, or it does not say
                continue
            last, said_at = people, now
            # once empty when they hung up, or the last to talk would go on talking
            self.names.append({"at": round(self.at(), 2), "here": [n for n, _ in people or []],
                               "speaking": [n for n, talks in people or [] if talks], "others": True})
            del self.names[:-20000]

    def _tell(self) -> None:
        hub, path, pause = Hub(), f"/speech/remote/who?session={quote(self.session)}", 0
        while not self.leave.is_set():
            batch = self.names[:200]
            if not batch:
                if self.stop_evt.wait(0.1) and not self.names:
                    return
                continue
            status = self._send(hub, path, json.dumps(batch).encode())
            if status in (404, 409):  # a hub that does not know of this yet, or the meeting is over
                return
            if status in (200, 400):  # 400: what it cannot read now it will not read later
                del self.names[:len(batch)]
                pause = 0
            else:
                pause = min(SLOWEST_S, pause * 2 or 1)
                self.leave.wait(pause)

    def stop(self) -> None:
        self.stop_evt.set()
        for p in self.procs:
            p.terminate()
        until = time.monotonic() + 5
        for t in self.senders:  # the last words are still on their way
            t.join(max(0.0, until - time.monotonic()))
        self.leave.set()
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
    for _ in range(6 * 360):  # six hours: after a long day of calls the notes of the last one come late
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
    teams = TeamsWindow()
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
                    meeting = Meeting(users[0], out["session"], teams if users[0] == "Teams" else None)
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
        if meeting and now - meeting.started > 60:
            teams.hint(meeting.app)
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

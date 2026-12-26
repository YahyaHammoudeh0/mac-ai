"""Righthand agent service. Stdlib only. Runs in one of two roles (RIGHTHAND_ROLE):

hub  (default, on the Mac with the LLM), 127.0.0.1:8753. Other devices reach it through `tailscale serve`.
  GET  /                 web assistant (chat + voice) for any device on the tailnet
  POST /ask   {"prompt", "context"?, "system"?, "groups"?: [..], "tools"?: [names], "actions"?: bool,
               "history"?: [{"role","content"}], "device"?, "max_steps"?, "max_tokens"?, "stream"?}
              -> {"answer", "steps": [{"tool","args","result"}], "ms"}
              With "stream": true the reply is one JSON object per line: {"delta": text} while the answer is
              written, {"tool", "args"} before each tool runs, and finally {"done": <the result above>}.
              "screen": true adds the notch-assistant instructions (context = what is on screen).
              "look": true starts the run with a screenshot of the screen (needs the gui tools).
              "confirm": true (with stream) makes every action wait for the user: {"confirm": {"id","tool",
              "args","summary"}} is sent, then POST /confirm {"id", "allow": bool} lets it run or refuses it.
  POST /confirm {"id", "allow"}                            answer a pending action confirmation
  POST /tool  {"name", "args"?, "full"?} -> {"result"}     run one tool directly, no LLM
  POST /prewarm {"system", "groups"?, "tools"?, "screen"?, "look"?}   read a system prompt ahead of time (the island
                                                           sends screen + look as it opens: screenshot included)
  POST /dictate (audio/wav body)                           speech-to-text, passed to the speech service
  GET  /tools, /status, /nodes, /whoami
  GET  /todos[?days=30][&all=1]; POST /todos {"id", "state": done|dropped|open}    action items of the meeting notes
  GET  /memory; POST /memory {"remember"} or {"forget"}    what it was told to remember (from this Mac only)
  GET  /model                                              which model is in use, and what the others need (this Mac only)
  POST /speaker {"note", "from", "to"}                    says who "Speaker 2" of a meeting note is (this Mac only)
  GET  /people[?name=]; POST /people {"join": [a, b]} or {"part": name}    who he has calls with, and who is who (this Mac only)
  POST /find {"typed"}; POST /find/open {"path"}           search in all he has, under every key; open a note (this Mac only)
  POST /before {"title", "people"}                        what is known before a call with them, for the app's card (this Mac only)
  GET  /routines; POST /routines {"do", "id"?, ...}         reminders and routines: see post() in agent/routines.py (this Mac only)
  POST /followup {"note", "kind": message|issue, "todo"?}  drafts what comes after a meeting; sends nothing (this Mac only)
  POST /update {"look": bool}                              this version, and with look what a newer one brings (this Mac only)
  GET  /preferences; POST /preferences {"audio_days"}      how long meeting sound is kept (from this Mac only)
  GET  /events?since=<unix time>                           finished meeting notes since then (for another system)
  GET  /node/install.sh, /node/files/<path>                installer for a node on another device
  POST /nodes/register {"name", "label", "port", "token"}  a node announcing itself (its address is the caller's)

node (on another laptop or phone), <tailnet ip>:8754. No LLM: it only offers that device's tools to the hub.
  GET /tools, /status; POST /tool. Every request needs "Authorization: Bearer <token>".
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # python -I does not add the script dir
import core  # noqa: E402
import quick  # noqa: E402

HUB = core.ROLE == "hub"
PORT = int(os.environ.get("RIGHTHAND_AGENT_PORT", "8753" if HUB else "8754"))
HOST = os.environ.get("RIGHTHAND_AGENT_HOST", "127.0.0.1")
TOKEN = os.environ.get("RIGHTHAND_AGENT_TOKEN", "")
SPEECH_URL = os.environ.get("RIGHTHAND_SPEECH_URL", "http://127.0.0.1:8752")
LLM_HOST, LLM_PORT = "127.0.0.1", int(os.environ.get("RIGHTHAND_LLM_PORT", "8750"))
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-connection"}
SPEECH_PATHS = {"live", "live/ask", "live/suggest", "remote/start", "remote/audio", "remote/who", "remote/stop", "remote/note", "dictate/stream"}
NODE_FILES = ["core.py", "service.py", "recorder_linux.py", "ask_linux.py"] + sorted(f"tools/{f.name}" for f in (HERE / "tools").glob("*.py"))
_tailnet_login: list[str] = []
_tailnet_names: set[str] = set()
LOCAL_NAMES = {"127.0.0.1", "localhost", "::1"}
REFUSED = {"at": 0.0}


def _tailnet_self() -> None:
    """This Mac's Tailscale account and the names it is reached by on the tailnet (asked once)."""
    if _tailnet_login or _tailnet_names:
        return
    for exe in ("/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        try:
            d = json.loads(subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=10).stdout)
            me = d["Self"]
            _tailnet_login.append(d["User"][str(me["UserID"])]["LoginName"])
            dns = str(me.get("DNSName") or "").rstrip(".").lower()
            _tailnet_names.update(n for n in [dns, dns.split(".")[0], *map(str, me.get("TailscaleIPs") or [])] if n)
            break
        except Exception:  # noqa: BLE001
            continue


def tailnet_logins() -> list[str]:
    """Who may use the hub through `tailscale serve`: this Mac's own Tailscale account (or config tailnet_users)."""
    extra = core.config().get("tailnet_users")
    if extra:
        return list(extra)
    _tailnet_self()
    return _tailnet_login


def tailnet_names() -> set[str]:
    """The names this Mac answers to on the tailnet: its full name, its short name and its tailnet addresses."""
    _tailnet_self()
    return _tailnet_names


def host_name(value: str | None) -> str:
    """The name part of a Host header: "127.0.0.1:8753" -> "127.0.0.1", "[::1]:8753" -> "::1"."""
    v = (value or "").strip().lower()
    if v.startswith("["):
        return v[1:v.find("]")] if "]" in v else ""
    return v.rsplit(":", 1)[0] if ":" in v else v


ABOUT_MEMORY = re.compile(r"\b(remember|forget|memor\w*|keep in mind|don'?t forget|from now on|note that|recall)\b|تذكر|تذكّر|احفظ|انسى|انس\b|لا تنس", re.I)
ABOUT_WORDS = re.compile(r"\b(learn|teach|add)\b.{0,30}\b(words?|names?|terms?)\b|\b(dictat\w*|spell(ed|ing)?)\b|(تعل[ّ]?م|احفظ|ضيف|أضف).{0,20}(كلم[ةه]|اسم)", re.I)


LOGS = Path.home() / "Library" / "Logs" / "righthand"
NOISE = b"MallocStackLogging: can't turn off"  # macOS says this for every program started from a service: most of the log


def short_logs(folder: Path, most: int = 4_000_000, keep: int = 1_000_000) -> None:
    """Righthand's logs hold what was asked, and nothing else ever makes them shorter. One that has grown past `most`
    keeps its end. The services go on writing to it meanwhile: they only ever add at the end, and so does this."""
    for f in folder.glob("*.log"):
        try:
            if f.stat().st_size <= most:
                continue
            with open(f, "rb") as r:
                r.seek(-keep, os.SEEK_END)
                lines = r.read().split(b"\n")[1:]
            os.truncate(f, 0)
            with open(f, "ab") as w:
                w.write(b"\n".join(x for x in lines if NOISE not in x))
        except OSError as e:
            core.log(f"{f.name}: not made shorter ({e})")


def keep_logs_short() -> None:
    while True:
        short_logs(LOGS)
        time.sleep(86400)


FOR_SPEECH = {"github_refresh"}  # internal, only reads, and asked for by the speech service as a call begins (asr/service.py)
SEEN_FIRST = {"storage_clear", "storage_trash"}  # he sees what goes, also where he has switched the questions off, and nobody else gets to do it


def risky_reason(name: str, args: dict, prompt: str = "") -> str:
    """Why this action should have his yes first (it sends, posts, pays for or deletes something), or ""."""
    if name in ("remember", "forget") and not ABOUT_MEMORY.search(prompt):
        # What is remembered goes into every later conversation. A page or a mail on screen may try to talk the model
        # into it: unless his own words were about remembering, he sees the line and decides.
        return "You did not ask for this. It would change what Righthand remembers, for every later conversation."
    if name in ("reminder_add", "routine_add", "routine_change"):  # for the same reason
        import routines
        return "" if routines.ASKED.search(prompt) else "You did not ask for this. It would come up by itself later, or change what does."
    if name == "learn_word" and not ABOUT_WORDS.search(prompt):  # the same: it changes every later dictation
        return "You did not ask for this. It would change what is typed when you dictate."
    if name in SEEN_FIRST:
        return sys.modules[core.TOOLS[name].fn.__module__].preview(name, args)
    if name == "ui":
        return next((w for w in (core.call_tool("gui_risky", {"step": st}) for st in args.get("do") or []) if w), "")
    if name == "mcpfs_run" and re.search(r"send|post|reply|delete|remove|pay|publish", str(args.get("tool") or ""), re.I):
        return "This sends or changes something in another service."
    return ""


def refuse_risky(name: str, args: dict, prompt: str = "") -> bool:
    """For callers that cannot show him a question (the command line, a script, the phone page): what would be
    shown to him first on the island is simply not done."""
    why = risky_reason(name, args, prompt) if "gui_risky" in core.TOOLS or name != "ui" else ""
    if why:
        core.log(f"refused without asking (this caller cannot ask him): {name} {str(core.unsaid_args(args))[:120]} ({why})")
    return not why


INSTALL_SH = r"""#!/bin/sh
# Installs a Righthand node on this device: it offers this device's tools to the Righthand hub. Stdlib Python only.
# usage: curl -fsSL __HUB__/node/install.sh | sh -s -- <name> "<label>"
set -eu
HUB="__HUB__"
NAME="${1:?usage: install.sh <name> [label], e.g. install.sh phone 'his Android phone'}"
LABEL="${2:-$NAME}"
PORT=8754
DIR="$HOME/.local/share/righthand-node"
mkdir -p "$DIR/tools"
CONF="$HOME/.config/righthand"
for f in recorder.json config.json; do  # settings from before the project was renamed
  for old in mac-ai macai; do
    if [ ! -f "$CONF/$f" ] && [ -f "$HOME/.config/$old/$f" ]; then mkdir -p "$CONF" && cp -p "$HOME/.config/$old/$f" "$CONF/$f"; fi
  done
done
CURL="curl ${RIGHTHAND_CURL_OPTS:-}"  # e.g. RIGHTHAND_CURL_OPTS="--resolve host:80:ip" when the hub's name does not resolve
for f in __FILES__; do $CURL -fsSL "$HUB/node/files/$f" -o "$DIR/$f"; done
[ -f "$DIR/token" ] || { python3 -c "import secrets; print(secrets.token_urlsafe(32))" > "$DIR/token"; chmod 600 "$DIR/token"; }
case "${PREFIX:-}" in /data/data/com.termux*) TERMUX=1 ;; *) TERMUX=0 ;; esac
if [ "$TERMUX" = 1 ]; then BIND=0.0.0.0; else BIND="$(tailscale ip -4 2>/dev/null | head -1)"; fi
[ -n "$BIND" ] || { echo "Tailscale is not connected on this device, so it has no address for the hub. Connect it and run this again. Nothing was changed." >&2; exit 1; }
cat > "$DIR/run.sh" <<EOF
#!/bin/sh
cd "$DIR"
exec env RIGHTHAND_ROLE=node RIGHTHAND_AGENT_HOST=$BIND RIGHTHAND_AGENT_PORT=$PORT RIGHTHAND_AGENT_TOKEN="\$(cat "$DIR/token")" python3 -I "$DIR/service.py"
EOF
chmod +x "$DIR/run.sh"
if [ "$TERMUX" = 1 ]; then
  rm -f "$HOME/.termux/boot/macai-node"; pkill -f "share/macai-node/service.py" 2>/dev/null || true  # its earlier name
  mkdir -p "$HOME/.termux/boot"
  printf '#!/data/data/com.termux/files/usr/bin/sh\ntermux-wake-lock\nnohup "%s/run.sh" >> "%s/node.log" 2>&1 &\n' "$DIR" "$DIR" > "$HOME/.termux/boot/righthand-node"
  chmod +x "$HOME/.termux/boot/righthand-node"
  pkill -f "$DIR/service.py" 2>/dev/null || true
  termux-wake-lock 2>/dev/null || true
  nohup "$DIR/run.sh" >> "$DIR/node.log" 2>&1 &
else
  mkdir -p "$HOME/.config/systemd/user"
  cat > "$HOME/.config/systemd/user/righthand-node.service" <<EOF
[Unit]
Description=Righthand node (offers this device's tools to the Righthand hub)
After=network-online.target

[Service]
ExecStart=$DIR/run.sh
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
  # the system's own Python: it is the one that can read the session bus (python3-gobject), another one may come first in PATH
  if [ -x /usr/bin/python3 ]; then PY=/usr/bin/python3; else PY="/usr/bin/env python3"; fi
  # Meeting recorder: records calls automatically and streams the audio to the hub (needs PipeWire/PulseAudio tools).
  if command -v pactl >/dev/null && command -v parec >/dev/null; then
    cat > "$HOME/.config/systemd/user/righthand-recorder.service" <<EOF
[Unit]
Description=Righthand meeting recorder (auto-records calls, transcribed on the Righthand hub)
After=pipewire-pulse.service

[Service]
Environment=RIGHTHAND_HUB=$HUB RIGHTHAND_NODE_NAME=$NAME
ExecStart=$PY -I $DIR/recorder_linux.py
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
  fi
  systemctl --user daemon-reload
  OLD=macai-node
  if [ -f "$HOME/.config/systemd/user/righthand-recorder.service" ] && [ "${RIGHTHAND_RECORDER:-1}" = 1 ]; then OLD="$OLD macai-recorder"; fi
  for old in $OLD; do  # the same two under the project's earlier name: both at once would record twice
    if [ -f "$HOME/.config/systemd/user/$old.service" ]; then systemctl --user disable --now "$old.service" || true; fi
  done
  systemctl --user enable --now righthand-node.service
  systemctl --user restart righthand-node.service
  if [ -f "$HOME/.config/systemd/user/righthand-recorder.service" ] && [ "${RIGHTHAND_RECORDER:-1}" = 1 ]; then
    systemctl --user enable --now righthand-recorder.service
    systemctl --user restart righthand-recorder.service
  fi
  # Ask Righthand: a small window behind a keyboard shortcut (needs GTK 4 and libadwaita, which come with GNOME).
  if [ "${RIGHTHAND_ASK:-1}" = 1 ] && /usr/bin/python3 -c 'import gi; gi.require_version("Adw", "1")' 2>/dev/null; then
    cat > "$HOME/.config/systemd/user/righthand-ask.service" <<EOF
[Unit]
Description=Ask Righthand (keeps its window ready; the Righthand hub answers)
PartOf=graphical-session.target
Requisite=graphical-session.target
After=graphical-session.target

[Service]
Type=dbus
BusName=app.righthand.Ask
Environment=RIGHTHAND_HUB=$HUB RIGHTHAND_NODE_NAME=$NAME GSK_RENDERER=cairo
ExecStart=/usr/bin/python3 -I $DIR/ask_linux.py
Restart=always
RestartSec=10

[Install]
WantedBy=graphical-session.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable righthand-ask.service
    systemctl --user restart righthand-ask.service || echo "Ask Righthand starts the next time you log in to the desktop."
    /usr/bin/python3 -I "$DIR/ask_linux.py" --install || true
  fi
fi
sleep 2
$CURL -fsS -X POST "$HUB/nodes/register" -H 'Content-Type: application/json' \
  -d "{\"name\": \"$NAME\", \"label\": \"$LABEL\", \"port\": $PORT, \"token\": \"$(cat "$DIR/token")\"}"
echo
echo "Righthand node '$NAME' installed in $DIR"
"""


MEETINGS_DIR = Path(os.environ.get("RIGHTHAND_MEETINGS_DIR", str(Path.home() / "Documents" / "Meetings")))


def events_since(since: float) -> list[dict]:
    """Things another system of his should hear about, oldest first. For now: finished meeting notes."""
    out = []
    for done in (MEETINGS_DIR / ".audio").glob("*/done.json"):
        try:
            d = json.loads(done.read_text())
            if d.get("at", 0) <= since or not d.get("note"):
                continue
            note = Path(d["note"])
            text = note.read_text(errors="replace")
            meta = json.loads((done.parent / "meta.json").read_text())
        except (OSError, ValueError):
            continue
        head = text.split("\n## Transcript", 1)[0].strip()
        out.append({"kind": "meeting_notes", "at": d["at"], "session": done.parent.name, "note": note.stem,
                    "app": meta.get("app") or "Meeting", "device": meta.get("device") or "mac",
                    "started": meta.get("started"), "summary": head[:3500]})
    return sorted(out, key=lambda e: e["at"])


def preferences() -> dict:
    """What Settings shows about recordings: how long their sound is kept, and how much there is."""
    size = 0
    for f in (MEETINGS_DIR / ".audio").glob("*/*.*"):
        try:
            size += f.stat().st_size if f.suffix in (".pcm", ".wav") else 0
        except OSError:
            continue
    return {"audio_days": core.config().get("audio_days") or 0, "audio_bytes": size}


def script(name: str, *args: str, seconds: int = 35) -> tuple[int, dict]:
    """What one of the installer's scripts says, for Settings (reading only: what changes something is a job of its
    own that the app starts, see app/Job.swift). A process of its own, as those scripts are not part of this service."""
    try:
        p = subprocess.run([sys.executable, "-I", str(HERE.parent / "scripts" / name), *args], capture_output=True, text=True, timeout=seconds)
        return 200, json.loads(p.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        core.log(f"{name} {' '.join(args)}: {type(e).__name__}")
        return 502, {"error": "That could not be read. In Terminal, righthand doctor says more."}


MODEL_VIEW: dict = {}


def model_view(look: bool = False) -> tuple[int, dict]:
    """What Settings > Model shows. Asking Claude Code and Codex whether they are signed in takes most of half a second, so
    what they said last is shown at once; Settings then asks again with look, for what may have changed."""
    try:
        stamp = (core.CONFIG_DIR / "machine.env").stat().st_mtime_ns
    except OSError:
        stamp = 0
    if look or MODEL_VIEW.get("stamp") != stamp:
        code, got = script("model.py", "status", *(["--look"] if look else []))
        if code != 200:
            return code, got
        MODEL_VIEW.update(stamp=stamp, got=got)
    try:
        with urllib.request.urlopen(f"{SPEECH_URL}/status", timeout=1) as r:
            live = bool(json.load(r).get("live"))
    except (OSError, ValueError):
        live = False
    return 200, {**MODEL_VIEW["got"], "recording": live}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    # ---- helpers

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _remote_ip(self) -> str | None:
        """Tailnet address of the caller when the request came through `tailscale serve`, else None (local)."""
        xff = self.headers.get("X-Forwarded-For")
        return xff.split(",")[0].strip() if xff else None

    def _allowed(self) -> bool:
        if not HUB:
            return bool(TOKEN) and self.headers.get("Authorization") == f"Bearer {TOKEN}"
        # A web page in his browser must not get in. One on another site names itself in Origin. One whose own
        # name has been pointed at 127.0.0.1 (DNS rebinding) looks like a page of ours to the browser, but it still
        # arrives under its own name in Host: so the name we were reached by has to be one of ours.
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc not in (self.headers.get("Host"), self.headers.get("X-Forwarded-Host")):
            return False
        # A picture or a link on another site's page is asked for without an Origin. Browsers say so another way. Only
        # the page itself may be opened by following a link from elsewhere.
        if self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site") and not (
                self.command == "GET" and self.path.split("?")[0] == "/" and self.headers.get("Sec-Fetch-Mode") == "navigate"):
            return False
        if self._remote_ip() is None and not self.headers.get("Tailscale-User-Login"):
            return host_name(self.headers.get("Host")) in LOCAL_NAMES  # a program on this Mac
        if host_name(self.headers.get("X-Forwarded-Host") or self.headers.get("Host")) not in tailnet_names():
            return False
        return self.headers.get("Tailscale-User-Login") in tailnet_logins()

    def _device(self) -> str:
        ip = self._remote_ip()
        if ip is None:
            return "mac"
        for name, node in core.NODES.items():
            if urlparse(node.get("url", "")).hostname == ip:
                return name
        return "unknown"

    def _hub_url(self) -> str:
        proto = self.headers.get("X-Forwarded-Proto") or "http"
        return f"{proto}://{self.headers.get('X-Forwarded-Host') or self.headers.get('Host')}"

    # ---- routes

    def _refuse(self) -> None:
        if time.time() - REFUSED["at"] > 30:  # said in the log, but not once per request of something that keeps trying
            REFUSED["at"] = time.time()
            h = self.headers
            core.log(f"refused {self.command} {self.path[:60]}: host {h.get('Host')!r}, forwarded host {h.get('X-Forwarded-Host')!r}, "
                     f"origin {h.get('Origin')!r}, through tailscale: {bool(h.get('X-Forwarded-For') or h.get('Tailscale-User-Login'))}, "
                     f"tailscale login: {'yours' if h.get('Tailscale-User-Login') in tailnet_logins() else 'another' if h.get('Tailscale-User-Login') else 'none given'}, "
                     f"name is this Mac's: {host_name(h.get('X-Forwarded-Host') or h.get('Host')) in tailnet_names() | LOCAL_NAMES}")
        self._json(403, {"error": "not allowed"})

    def do_GET(self) -> None:
        if not self._allowed():
            return self._refuse()
        path = urlparse(self.path).path
        if path == "/status":
            return self._json(200, {"ok": True, "role": core.ROLE, "platform": core.PLATFORM, "tools": len(core.TOOLS)})
        if path == "/tools":
            return self._json(200, [{"name": t.name, "group": t.group, "action": t.action, "description": t.description,
                                     "params": t.params, "required": t.required}
                                    for t in sorted(core.TOOLS.values(), key=lambda t: (t.group, t.name))])
        if not HUB:
            return self._json(404, {"error": "not found"})
        if path.startswith("/speech/"):
            return self._speech("GET", None)
        if path.startswith("/v1/") or path == "/llm/status":
            return self._llm("GET", None, "/status" if path == "/llm/status" else self.path)
        if path in ("/", "/index.html"):
            return self._send(200, (HERE / "web" / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/manifest.json":
            return self._json(200, {"name": "Righthand", "short_name": "Righthand", "start_url": "/", "display": "standalone",
                                    "background_color": "#111113", "theme_color": "#111113"})
        if path == "/connections":
            import connections
            return self._json(200, connections.status())
        if path == "/todos":
            import todos
            q = parse_qs(urlparse(self.path).query)
            days = int(q.get("days", ["0"])[0] or 0) if q.get("days", ["0"])[0].isdigit() else 0
            keep = ("id", "text", "who", "mine", "due", "state", "day", "meeting", "note", "line")
            return self._json(200, {"owner": core.owner(), "todos": [{k: t[k] for k in keep} for t in todos.items(
                days, tuple(todos.STATES) if q.get("all") == ["1"] else ("open",))]})
        if path == "/people" and self._remote_ip() is None:
            import people
            return self._json(200, people.for_window(parse_qs(urlparse(self.path).query).get("name", [""])[0]))
        if path == "/memory" and self._remote_ip() is None:
            import memory
            return self._json(200, {"facts": memory.facts()})
        if path == "/preferences" and self._remote_ip() is None:
            return self._json(200, preferences())
        if path == "/routines" and self._remote_ip() is None:
            import routines
            return self._json(200, routines.view())
        if path == "/model" and self._remote_ip() is None:  # ?look=1: also ask for new models, which takes a moment
            return self._json(*model_view(look="look=1" in urlparse(self.path).query))
        if path == "/nodes":
            return self._json(200, [{"name": n, "label": d["label"], "online": d["online"], "tools": len(d["tools"])}
                                    for n, d in core.NODES.items()])
        if path == "/events":
            return self._json(200, events_since(float(parse_qs(urlparse(self.path).query).get("since", ["0"])[0] or 0)))
        if path == "/whoami":
            return self._json(200, {"device": self._device(), "user": self.headers.get("Tailscale-User-Login"),
                                    "nodes": [{"name": n, "label": d["label"], "online": d["online"]} for n, d in core.NODES.items()]})
        if path == "/node/install.sh":
            text = INSTALL_SH.replace("__HUB__", self._hub_url()).replace("__FILES__", " ".join(NODE_FILES))
            return self._send(200, text.encode(), "text/x-shellscript; charset=utf-8")
        if path.startswith("/node/files/"):
            rel = path[len("/node/files/"):]
            if rel in NODE_FILES:
                return self._send(200, (HERE / rel).read_bytes(), "text/x-python; charset=utf-8")
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not self._allowed():
            return self._refuse()
        path = urlparse(self.path).path
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if HUB and path == "/dictate":
            return self._dictate(raw)
        if HUB and path.startswith("/speech/"):
            return self._speech("POST", raw)
        if HUB and path.startswith("/v1/"):
            return self._llm("POST", raw, self.path)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return self._json(400, {"error": "bad json"})
        core._run_state.gone = None
        core._run_state.began = time.time()  # what is noted for one request (tools/gui.py) is not taken for the next one's
        core._run_state.island = ""  # which of the island's requests it is; a connection may serve several one after the other
        core._run_state.remote = self._remote_ip() is not None  # for tools that are for this Mac only (agent/find.py)
        try:
            if path == "/tool":
                if self._remote_ip() is not None and getattr(core.TOOLS.get(str(body.get("name", ""))), "group", "") == "memory":
                    return self._json(403, {"error": "what Righthand remembers is changed on the Mac itself"})
                if body.get("name") in SEEN_FIRST:  # it would refuse by itself, as nobody has said yes
                    return self._json(403, {"error": "clearing is done from the notch, where he sees what goes"})
                if getattr(core.TOOLS.get(str(body.get("name", ""))), "group", "") == "internal" and not (
                        body.get("name") in FOR_SPEECH and self._remote_ip() is None):  # parts of others, without their checks
                    return self._json(403, {"error": "this is not a tool to be called by itself"})
                if getattr(core.TOOLS.get(str(body.get("name", ""))), "group", "") == "gui":  # the screen: only as a guest, whom he has let in
                    if self._remote_ip() is not None:
                        return self._json(403, {"error": "the screen is seen and worked from the Mac itself only"})
                    import guests
                    return self._json(200, {"result": guests.tool(str(body["name"]), body.get("args") or {})})
                return self._json(200, {"result": core.call_tool(str(body.get("name", "")), body.get("args") or {},
                                                                 limit=None if body.get("full") else core.MAX_RESULT_CHARS)})
            if not HUB:
                return self._json(404, {"error": "not found"})
            if path == "/ask":
                if not str(body.get("prompt", "")).strip():
                    return self._json(400, {"error": "prompt required"})
                want = str(body.get("front") or "").strip().lower()
                if want:
                    # For scripts and tests: act only if the app they expect is the one in front. Whoever is at the
                    # Mac may have moved on to something else since the script was started.
                    front = json.loads(core.call_tool("gui_front", {}) or "{}") if "gui_front" in core.TOOLS else {}
                    if want not in (str(front.get("app", "")).lower(), str(front.get("bundle", "")).lower()):
                        return self._json(409, {"error": f"not run: {front.get('app') or 'another app'} is in front, not {body['front']}"})
                device = body.get("device") or self._device()
                kw = dict(context=str(body.get("context") or ""), system=body.get("system") or None,
                          groups=body.get("groups"), actions=bool(body.get("actions")),
                          max_steps=int(body.get("max_steps") or 6), max_tokens=int(body.get("max_tokens") or 700),
                          temperature=float(body.get("temperature", 0.2)), only=body.get("tools"),
                          history=body.get("history"), device=device, screen=bool(body.get("screen")))
                notice = None
                see = bool(body.get("look"))
                if see and not body.get("stream"):  # start with what is on his screen, so the first round can already act
                    notice = first_look(kw)
                # confirm: true or "all" = he allows every action himself; "risky" = only what sends, pays or deletes;
                # false = he has switched the question off (Settings). A caller that says nothing cannot show him a
                # question, so for it such steps are not done at all.
                mode = body.get("confirm")
                if not body.get("stream"):
                    return self._json(200, core.run(str(body["prompt"]), **kw, confirm=None if mode is False else
                                                      lambda name, args: refuse_risky(name, args, str(body["prompt"]))))
                core._run_state.island = str(body.get("run") or "")
                mode = "all" if mode is True else mode if mode in ("all", "risky") else "" if mode is False else "refuse"
                return self._stream(str(body["prompt"]), kw, confirm=mode, see=see, fast={k for k in ("instant", "quick") if body.get(k)},
                                    held=str(body.get("run") or "") if body.get("held") else "")
            if path == "/todos":
                import todos
                t = todos.mark(str(body.get("id", "")), str(body.get("state") or "done"))
                return self._json(200, {"id": t["id"], "state": t["state"]})
            if path == "/people" and self._remote_ip() is None:
                import people
                two = body.get("join") or []
                return self._json(200, {"name": people.join(str(two[0]), str(two[1])) if len(two) == 2 else people.part(str(body.get("part") or ""), str(body.get("of") or ""))})
            if path == "/speaker" and self._remote_ip() is None:
                import todos
                return self._json(200, {"changed": todos.name_speaker(str(body.get("note", "")), str(body.get("from", "")), str(body.get("to", "")))})
            if path == "/before" and self._remote_ip() is None:  # what is known before a call with these people, for the app's card
                import before
                return self._json(200, {"card": before.find(str(body.get("title") or ""), body.get("people") or [])})
            if path == "/followup" and self._remote_ip() is None:
                import followup
                return self._json(200, followup.draft(str(body.get("note", "")), str(body.get("kind") or "message"), str(body.get("todo") or "")))
            if path == "/update" and self._remote_ip() is None:  # says what there is; updating is not possible from here
                return self._json(*script("update.py", "check" if body.get("look") else "version", seconds=50))
            if path == "/memory" and self._remote_ip() is None:  # from this Mac only, as the settings below
                import memory
                said = memory.forget(str(body["forget"])) if body.get("forget") else memory.remember(str(body.get("remember") or ""))
                return self._json(200, {"said": said, "facts": memory.facts()})
            if path == "/find" and self._remote_ip() is None:  # what the ask field shows under what he types; {} = it has opened
                import find
                typed = str(body.get("typed") or "")
                return self._json(200, {"typed": typed, **(find.search(typed) if typed else find.ready())})
            if path == "/find/open" and self._remote_ip() is None:
                import find
                return self._json(200, {"opened": find.open_note(str(body.get("path") or ""))})
            if path == "/routines" and self._remote_ip() is None:
                import routines
                return self._json(200, routines.post(body))
            if path == "/preferences" and self._remote_ip() is None:
                days = body.get("audio_days")
                if days in (0, 7, 30, 90):
                    core.save_config({"audio_days": days})
                return self._json(200, preferences())
            if path.startswith("/connections/") and self._remote_ip() is None:  # from this Mac only
                import connections
                if path == "/connections/github/login":
                    return self._json(200, connections.github_login())
                if path == "/connections/github/off":
                    return self._json(200, connections.github_off())
                if path == "/connections/notes":
                    return self._json(200, connections.notes_change(str(body.get("add") or ""), str(body.get("remove") or "")))
                if path == "/connections/copilot":
                    return self._json(200, connections.copilot_change(body.get("sources") or {}))
                if path == "/connections/web":
                    return self._json(200, connections.web_change(bool(body.get("enabled"))))
                if path == "/connections/reload":
                    return self._json(200, {"added": connections.reload_tools()})
            if path == "/guest" and self._remote_ip() is None:  # another agent on this Mac (computer_mcp.py)
                import guests
                return self._json(200, guests.handle(body))
            if path == "/ask/go":  # the key is up and the question is the same: what was begun may act now
                g = gate(str(body.get("run") or ""))
                g.set()
                if getattr(g, "looked", False):  # the look it was begun with is used up: the next question gets one of its own
                    LOOK["at"] = 0.0
                return self._json(200, {"ok": True})
            if path == "/confirm":
                return self._json(200, {"ok": answer_confirm(str(body.get("id", "")), bool(body.get("allow")))})
            if path == "/prewarm":
                def warm(seen: str | None = None) -> int:
                    return core.prewarm(str(body.get("system") or ""), body.get("groups"), bool(body.get("actions")), body.get("tools"),
                                        screen=bool(body.get("screen")), device=self._device(), observation=seen)
                paid = bool(body.get("screen") and (core.ASSISTANT_LLM_URL or core.LLM_CLOUD_URL))  # a paid model is not shown the screen ahead of the question
                ms = warm() if paid else 0
                seen = look(max_age=0) if body.get("look") else None
                if paid and body.get("quick") and core.ASSISTANT_LLM_URL and not core.LLM_CLOUD_URL and seen and not core.IMAGE_MARK.search(seen):
                    # the model on this Mac gets the easy orders first (quick.py): nothing it reads leaves the Mac
                    core.prewarm("", None, bool(body.get("actions")), screen=True, device=self._device(), observation=seen, here=True)
                return self._json(200, {"ms": ms if paid else warm(seen)})
            if path == "/nodes/register":
                return self._register(body)
        except RuntimeError as e:  # said on purpose, for whoever asked
            return self._json(409, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            core.log(f"{path} failed:\n{traceback.format_exc()}")
            return self._json(500, {"error": str(e)})
        self._json(404, {"error": "not found"})

    def _register(self, body: dict) -> None:
        ip = self._remote_ip()
        name = "".join(c for c in str(body.get("name", "")).lower() if c.isalnum())
        if not ip or not name or name in ("mac", "github", "meetings", "notes", "internal"):
            return self._json(400, {"error": "register from the device itself, with a simple name"})
        node = {"name": name, "label": str(body.get("label") or name)[:60],
                "url": f"http://{ip}:{int(body.get('port') or 8754)}", "token": str(body.get("token", ""))}
        nodes = [n for n in core.config().get("nodes") or [] if n["name"] != name] + [node]
        core.save_config({"nodes": nodes})
        core.refresh_nodes()
        state = core.NODES.get(name, {})
        core.log(f"node registered: {name} at {node['url']} (online: {state.get('online')})")
        self._json(200, {"ok": True, "online": bool(state.get("online")), "tools": len(state.get("tools", []))})

    def _speech(self, method: str, body: bytes | None) -> None:
        """Pass meeting requests (live captions, copilot, audio from a recorder on another device) to the speech service."""
        u = urlparse(self.path)
        rest = u.path[len("/speech/"):]
        if rest not in SPEECH_PATHS:
            return self._json(404, {"error": "not found"})
        try:
            req = urllib.request.Request(f"{SPEECH_URL}/{rest}" + (f"?{u.query}" if u.query else ""), data=body, method=method,
                                         headers={"Content-Type": self.headers.get("Content-Type") or "application/json"})
            with urllib.request.urlopen(req, timeout=300) as r:
                return self._send(r.status, r.read(), "application/json; charset=utf-8")
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read(), "application/json; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            return self._json(502, {"error": f"speech service unavailable: {e}"})

    def _dictate(self, wav: bytes) -> None:
        try:
            req = urllib.request.Request(f"{SPEECH_URL}/dictate?clean=0", data=wav, headers={"Content-Type": "audio/wav"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return self._send(200, r.read(), "application/json; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            return self._json(502, {"error": f"speech service unavailable: {e}"})

    def _llm(self, method: str, body: bytes | None, target_path: str) -> None:
        """Stream OpenAI-compatible requests to the local Qwen4 LLM proxy (127.0.0.1:8750)."""
        try:
            conn = http.client.HTTPConnection(LLM_HOST, LLM_PORT, timeout=600)
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS | {"host", "content-length", "origin"}}
            if body is not None:
                headers["Content-Length"] = str(len(body))
            conn.request(method, target_path, body=body, headers=headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_HEADERS | {"content-length"}:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            conn.close()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            return self._json(502, {"error": f"local LLM unavailable: {e}"})

    def _hung_up(self) -> bool:
        """Whether whoever asked has gone: Esc ends the island's request."""
        try:
            return not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except BlockingIOError:
            return False
        except OSError:
            return True

    def _stream(self, prompt: str, kw: dict, confirm: str = "", see: bool = False, fast: set[str] = frozenset(),
                held: str = "") -> None:
        """One JSON object per line: {"delta"}, {"tool","args"} events, then {"done": result} (or {"error"}).
        With confirm, an action tool first sends {"confirm": {"id","tool","args","summary"}} and waits for
        POST /confirm {"id", "allow"} (refused after CONFIRM_TIMEOUT s).
        held: the run of a question he may still be speaking (app/Early.swift). It is answered, but stops at the first thing
        it would do until POST /ask/go; everything that acts or looks something up says so through emit() before it does."""
        wait = gate(held) if held else None
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        me, over = threading.get_ident(), threading.Event()

        def emit(obj: dict) -> None:
            if wait and not wait.is_set() and ("tool" in obj or "confirm" in obj):
                since = time.time()
                while not wait.wait(0.02):
                    if self._hung_up() or over.is_set() or time.time() - since > HELD_S:
                        raise core.HungUp
            if over.is_set() and threading.get_ident() != me:  # a shape still in hand (core.Ahead) after the last word of the reply
                raise core.HungUp
            data = json.dumps(obj, ensure_ascii=False).encode() + b"\n"
            if self._hung_up():  # the first write after that would still succeed, and the step it announces be done
                raise core.HungUp
            try:
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                self.wfile.flush()
            except OSError as e:
                raise core.HungUp from e

        def ask(name: str, args: dict) -> bool:
            # a step that sends, posts, pays for or deletes something is shown to him first, whatever the mode
            if confirm == "refuse":
                return refuse_risky(name, args, prompt)
            always = name in SEEN_FIRST
            if not confirm and not always:
                return True
            why = risky_reason(name, args, prompt)
            if (confirm == "risky" or always) and not why:
                return True
            cid = os.urandom(6).hex()
            ev = threading.Event()
            PENDING[cid] = [ev, False]
            t = core.TOOLS.get(name)
            emit({"confirm": {"id": cid, "tool": name, "args": {} if always else args, "risky": bool(why), "always": always,
                              "summary": why or (t.description.split(". ")[0] if t else name)[:160]}})
            try:
                ev.wait(CONFIRM_TIMEOUT)
                if always and PENDING[cid][1]:
                    sys.modules[core.TOOLS[name].fn.__module__].agreed(name, args)
                return PENDING[cid][1]
            finally:
                PENDING.pop(cid, None)

        ask.every = confirm not in ("", "risky", "refuse")  # a card before each step

        def answer() -> dict:
            if "instant" in fast and kw["actions"] and kw["screen"]:
                done = quick.instant(prompt, emit, ask)
                if done:
                    LOOK["at"] = 0.0  # the screen is another one now
                    return done
            quick.LAST["step"] = ""  # "more" after this belongs to something else
            begun_early = bool(wait) and not wait.is_set()
            notice = first_look(kw, keep=begun_early) if see else None
            if begun_early:
                wait.looked = True
                if wait.is_set():  # the key came up meanwhile
                    LOOK["at"] = 0.0
            if notice:
                emit({"notice": notice})
            if "quick" in fast and kw["actions"] and kw["screen"] and quick.suits(prompt, kw["context"], kw.get("observation")):
                done, begun = quick.first(prompt, emit, ask, kw)
                if done:
                    return done
                if begun and begun["steps"]:
                    kw["context"] = (kw["context"] + quick.so_far(begun)).strip()
                    kw["observation"] = look(max_age=0) or kw["observation"]
                    LOOK["at"] = 0.0
            return core.run(prompt, on_event=emit, confirm=ask, **kw)

        core._run_state.gone = self._hung_up  # then the model need not finish either
        try:
            done = answer()
            over.set()
            emit({"done": done})
        except core.HungUp:  # he stopped the run (Esc Esc) or closed the island
            core.log("ask: ended without an answer (stopped, the island closed, or a new request took its place)")
            self.close_connection = True
            return
        except Exception as e:  # noqa: BLE001
            over.set()
            core.log(f"ask: {e}" if isinstance(e, core.NoAnswer) else f"/ask stream failed:\n{traceback.format_exc()}")
            try:
                emit({"error": str(e) or type(e).__name__})
            except core.HungUp:
                self.close_connection = True
                return
        try:
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """Somebody hanging up in the middle is no fault; anything else is, and goes to the log."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


LOOK: dict = {"path": None, "at": 0.0}


def look(max_age: float) -> str | None:
    """A screenshot of the screen for the island. The one taken as the island opened (which the model has already
    read, see /prewarm) is reused for the question that follows, so the first answer does not wait for it."""
    if LOOK["path"] and time.time() - LOOK["at"] < max_age:
        return LOOK["path"]
    out = core.call_tool("gui_observe", {}, limit=None)
    bad = out.startswith("error")
    LOOK.update(path=None if bad else out, at=time.time(), error=out.removeprefix("error: ")[:300] if bad else None)
    return LOOK["path"]


def first_look(kw: dict, keep: bool = False) -> str | None:
    """What is on his screen, put with the question. Returns why there is nothing to see, if there is not.
    keep: the look may still be used by another question (this one was begun early and may be given up)."""
    kw["observation"] = look(max_age=45)
    # the look taken as the island opened serves the first question only: a second question in
    # the same island comes after the first one changed the screen
    if not keep:
        LOOK["at"] = 0.0
    if kw["observation"]:
        return None
    why = LOOK.get("error") or "Righthand cannot see the screen."
    kw["context"] = (kw["context"] + f"\n\n(You cannot see the screen right now: {why})").strip()
    return why


CONFIRM_TIMEOUT = 180
HELD_S = 90        # he does not hold the key for longer than this without a word
GATES: dict[str, threading.Event] = {}  # run -> set once he has let go of the key


def gate(run: str) -> threading.Event:
    while len(GATES) > 20:  # those of questions that were given up
        GATES.pop(next(iter(GATES)), None)
    return GATES.setdefault(run, threading.Event())


PENDING: dict[str, list] = {}  # confirmation id -> [threading.Event, allowed]


def answer_confirm(cid: str, allow: bool) -> bool:
    p = PENDING.get(cid)
    if not p:
        return False
    p[1] = allow
    p[0].set()
    return True


def node_watch() -> None:
    while True:
        try:
            core.refresh_nodes()
        except Exception:  # noqa: BLE001
            core.log(f"node refresh failed:\n{traceback.format_exc()}")
        time.sleep(30)


def main() -> None:
    if not HUB and not TOKEN:
        sys.exit("node role needs RIGHTHAND_AGENT_TOKEN")
    core.keep_private()
    core.load_tools()
    if HUB:
        threading.Thread(target=node_watch, daemon=True).start()
        if core.PLATFORM == "darwin":
            threading.Thread(target=keep_logs_short, daemon=True).start()
            threading.Thread(target=model_view, daemon=True).start()  # so that Settings has it at once
        import routines
        routines.start()  # the clock for reminders and routines
    srv = Server((HOST, PORT), Handler)
    srv.daemon_threads = True
    core.log(f"righthand agent ({core.ROLE}, {core.PLATFORM}) on {HOST}:{PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()

"""OpenAI-compatible front door for Righthand's model: one on this Mac (served by oMLX), or one in the cloud.

Listens on 127.0.0.1:8750. The first request starts the local model server on 8751 and waits until it answers;
requests are streamed through unchanged. After IDLE_SECONDS with no requests it is stopped so its memory goes
back to the system (0 keeps it loaded). With RIGHTHAND_LLM_CLOUD_URL set, requests go to that service instead and
nothing is loaded locally. Stdlib only.

GET /status  -> {"backend": "stopped|starting|running", "idle_s": ..., "model": ...}
POST /unload -> stop the backend now

Models: every request is served by the default model unless it names one of EXTRA_MODELS (a second model of
your own, RIGHTHAND_LLM_EXTRA_MODELS). Two large models do not fit in memory together, so they take turns: asking for
the extra model unloads the default one and loads it (about 7 s), and the default one comes back when something
asks for it or after EXTRA_IDLE_S without use. While a meeting is being recorded the default model stays put
and requests for the extra model are refused, because the meeting copilot needs it.

Other devices: the proxy itself only listens on 127.0.0.1. `tailscale serve --http=8750` publishes it on the
tailnet; such forwarded requests may only use /v1/... and must carry "Authorization: Bearer <key>", where the
key is the content of ~/.config/righthand/llm-api-key (created on first start). Local programs need no key.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("RIGHTHAND_LLM_PORT", "8750"))
BACKEND_PORT = int(os.environ.get("RIGHTHAND_LLM_BACKEND_PORT", "8751"))
# Where things are on this Mac comes from the environment, which install.sh fills from ~/.config/righthand/machine.env.
DATA = Path(os.environ.get("RIGHTHAND_HOME", str(Path.home() / "Library" / "Application Support" / "Righthand")))
OMLX_BIN = os.environ.get("RIGHTHAND_OMLX_BIN", str(HERE.parent / ".venv-llm" / "bin" / "omlx"))
OMLX_MODEL_DIR = os.environ.get("RIGHTHAND_OMLX_MODEL_DIR", str(DATA / "models"))
OMLX_CACHE_DIR = os.environ.get("RIGHTHAND_OMLX_CACHE_DIR", str(DATA / "kv-cache"))
OMLX_CACHE_MAX = os.environ.get("RIGHTHAND_OMLX_CACHE_MAX", "").strip()  # e.g. "8GB"; empty: by the room on that disk
# A model somewhere else instead of on this Mac: any OpenAI-compatible service (Ollama Cloud, OpenAI, OpenRouter, a
# server of your own). With RIGHTHAND_LLM_CLOUD_URL set nothing is loaded locally and every request goes there, with
# the key from ~/.config/righthand/cloud-key. What Righthand sends (your questions, what is on your screen when you ask,
# and the text of your meetings) then leaves this Mac. Claude is reached the same way, through the adapter on this
# Mac (claude_bridge.py), which holds its own key.
CLOUD_URL = os.environ.get("RIGHTHAND_LLM_CLOUD_URL", "").strip().rstrip("/")
CLOUD_MODEL = os.environ.get("RIGHTHAND_LLM_CLOUD_MODEL", "").strip()
CLOUD_KEY_FILE = Path(os.environ.get("RIGHTHAND_LLM_CLOUD_KEY_FILE", str(Path.home() / ".config" / "righthand" / "cloud-key")))
OMLX_HOT_CACHE = os.environ.get("RIGHTHAND_OMLX_HOT_CACHE", "0")  # measured 2026-12-19: no gain for the island, so off unless asked for
BACKEND_OVERRIDE = os.environ.get("RIGHTHAND_LLM_BACKEND", "").strip().lower()
# The model folder(s) under OMLX_MODEL_DIR to serve, best first. The installer sets the one that fits the Mac.
OMLX_PREFERRED_MODELS = tuple(m.strip() for m in os.environ.get("RIGHTHAND_LLM_LOCAL_MODEL", "Qwen4-35B-A3B-oQ3h-mtp").split(",") if m.strip())
# A second model of your own: the name a client may ask for -> its oMLX model folder, as "name=folder,name=folder"
# in RIGHTHAND_LLM_EXTRA_MODELS. Served only when that folder is complete on disk. None unless you set it.
EXTRA_MODELS = dict(pair.strip().split("=", 1) for pair in os.environ.get("RIGHTHAND_LLM_EXTRA_MODELS", "").split(",") if "=" in pair)
API_KEY_FILE = Path.home() / ".config" / "righthand" / "llm-api-key"
MODEL = os.environ.get("RIGHTHAND_LLM_MODEL", "")  # a plain mlx_lm model folder, used only when oMLX has nothing to serve
MODEL_NAME = os.environ.get("RIGHTHAND_LLM_MODEL_NAME", "qwen4-35b-a3b")
FALLBACK_MODEL = os.environ.get("RIGHTHAND_LLM_FALLBACK", "")


def complete(model_dir: str) -> bool:
    """True when every weight file named in the safetensors index is on disk (i.e. not mid-download)."""
    idx = Path(model_dir) / "model.safetensors.index.json"
    try:
        files = set(json.loads(idx.read_text())["weight_map"].values())
    except (OSError, ValueError, KeyError):
        return (Path(model_dir) / "model.safetensors").exists()
    return all((Path(model_dir) / f).exists() for f in files)


def cache_limit(folder: str) -> str:
    """How large the saved prompt states may grow: a quarter of the room there would be without them, 1 to 8 GB. It was
    16 GB on every disk until 2026-12-22, when it had taken the last room on a nearly full one. The server trims to this
    as it starts, oldest first; what is gone is worked out again when it is needed."""
    if OMLX_CACHE_MAX:
        return OMLX_CACHE_MAX
    GB = 1024 ** 3
    try:
        room = shutil.disk_usage(folder).free + sum(f.stat().st_blocks * 512 for f in Path(folder).rglob("*.safetensors"))
    except OSError:
        return "4GB"
    return f"{max(1, min(8, room // 4 // GB))}GB"


def pick_backend() -> tuple[str, str]:
    """Return (engine, model_id_or_path). Uses oMLX whenever an oMLX model (e.g. oQ4e-mtp) is complete."""
    if BACKEND_OVERRIDE != "mlx_lm" and Path(OMLX_BIN).exists():
        root = Path(OMLX_MODEL_DIR)
        for name in OMLX_PREFERRED_MODELS:
            cand = root / name
            if cand.exists() and complete(str(cand.resolve())):
                return "omlx", name
        if BACKEND_OVERRIDE == "omlx":
            for cand in sorted(root.iterdir()) if root.is_dir() else []:
                if cand.is_dir() and complete(str(cand.resolve())):
                    return "omlx", cand.name
        # whatever complete model is there, rather than nothing
        for cand in sorted(root.iterdir()) if root.is_dir() else []:
            if cand.is_dir() and complete(str(cand.resolve())):
                return "omlx", cand.name
    if MODEL and complete(MODEL):
        return "mlx_lm", MODEL
    if FALLBACK_MODEL and complete(FALLBACK_MODEL):
        log(f"{MODEL or 'no main model'}: using fallback {FALLBACK_MODEL}")
        return "mlx_lm", FALLBACK_MODEL
    raise RuntimeError(f"no model to serve: nothing complete in {OMLX_MODEL_DIR}. Run install.sh to download one, "
                       "or set RIGHTHAND_LLM_CLOUD_URL to use a cloud model")
IDLE_SECONDS = int(os.environ.get("RIGHTHAND_LLM_IDLE_SECONDS", "600"))  # <= 0: never unload
KEEP_LOADED = IDLE_SECONDS <= 0  # also load at startup and restart the backend if it dies
STARTUP_TIMEOUT = 300
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-connection"}


class Backend:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.active = 0
        self.last_used = time.monotonic()
        self.state = "stopped"
        self.engine = "mlx_lm"
        self.model = MODEL
        self.unloaded = False  # set by POST /unload so keep-loaded mode doesn't reload until the next request

    def _healthy(self) -> bool:
        try:
            c = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=2)
            c.request("GET", "/v1/models")
            ok = c.getresponse().status == 200
            c.close()
            return ok
        except OSError:
            return False

    def ensure(self) -> None:
        with self.lock:
            if self.proc and self.proc.poll() is None and self.state == "running":
                return
            if not (self.proc and self.proc.poll() is None):
                self.state = "starting"
                try:
                    self.engine, self.model = pick_backend()
                except RuntimeError:
                    self.state = "stopped"
                    raise
                if self.engine == "omlx":
                    Path(OMLX_CACHE_DIR).mkdir(parents=True, exist_ok=True)
                    cmd = [
                        OMLX_BIN, "serve",
                        "--model-dir", OMLX_MODEL_DIR,
                        "--no-hf-cache",
                        "--host", "127.0.0.1",
                        "--port", str(BACKEND_PORT),
                        "--headless",
                        "--paged-ssd-cache-dir", OMLX_CACHE_DIR,
                        "--paged-ssd-cache-max-size", cache_limit(OMLX_CACHE_DIR),
                        # Keep recently used prompt states in RAM as well. Without it every request restores its
                        # saved state from the SSD first, which the island's rounds (each a quarter of a second)
                        # pay for in full. Off has to be said: the server remembers what it was once started with, and
                        # so went on keeping 4 GB from a trial, which requests were then refused for (2026-12-23).
                        "--hot-cache-max-size", OMLX_HOT_CACHE or "0", *(["--hot-cache-write-through"] if OMLX_HOT_CACHE not in ("", "0") else []),
                        "--log-level", os.environ.get("RIGHTHAND_OMLX_LOG_LEVEL", "warning"),
                    ]
                    log(f"starting oMLX backend ({self.model}): {' '.join(cmd)}")
                    self.proc = subprocess.Popen(cmd, stdout=sys.stderr, stderr=sys.stderr, start_new_session=True)
                else:
                    log(f"starting mlx_lm backend: {self.model}")
                    self.proc = subprocess.Popen(
                        [sys.executable, "-I", str(HERE / "serve_backend.py"), self.model, str(BACKEND_PORT)],
                        stdout=sys.stderr, stderr=sys.stderr, start_new_session=True,
                    )
            deadline = time.monotonic() + STARTUP_TIMEOUT
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    self.state = "stopped"
                    raise RuntimeError(f"backend exited with code {self.proc.returncode}")
                if self._healthy():
                    self.state = "running"
                    swap.reset()
                    log("backend ready")
                    return
                time.sleep(0.5)
            self.stop()
            raise RuntimeError("backend did not become ready in time")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            log("stopping backend")
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=20)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.proc = None
        self.state = "stopped"

    def reaper(self) -> None:
        while True:
            if KEEP_LOADED:
                if not (self.proc and self.proc.poll() is None) and not self.unloaded:
                    try:
                        self.ensure()
                    except RuntimeError as e:
                        log(f"preload failed: {e}")
            else:
                with self.lock:
                    idle = time.monotonic() - self.last_used
                    if self.state == "running" and self.active == 0 and idle > IDLE_SECONDS:
                        self.stop()
            time.sleep(5 if KEEP_LOADED else 15)


backend = Backend()


def api_key() -> str:
    """The key other devices must send. Generated once; readable only by the owner."""
    try:
        return API_KEY_FILE.read_text().strip()
    except OSError:
        import secrets
        API_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        key = "righthand-" + secrets.token_urlsafe(32)
        API_KEY_FILE.write_text(key + "\n")
        API_KEY_FILE.chmod(0o600)
        return key


def extra_models() -> dict[str, str]:
    """The extra models that can be served right now (oMLX only, folder complete)."""
    if backend.engine != "omlx":
        return {}
    root = Path(OMLX_MODEL_DIR)
    return {alias: name for alias, name in EXTRA_MODELS.items()
            if (root / name).exists() and complete(str((root / name).resolve()))}


def resolve_model(requested) -> str:
    """Which backend model serves a request: a named extra model, otherwise always the default one."""
    extras = extra_models()
    if isinstance(requested, str):
        if requested in extras:
            return extras[requested]
        if requested in extras.values():
            return requested
    return backend.model


KEEPWARM_S = float(os.environ.get("RIGHTHAND_LLM_KEEPWARM_S", "4"))  # 0 disables
OMLX_KEEPWARM_S = float(os.environ.get("RIGHTHAND_OMLX_KEEPWARM_S", "60"))  # oMLX has its own native GPU keep-warm
EXTRA_IDLE_S = float(os.environ.get("RIGHTHAND_LLM_EXTRA_IDLE_S", "600"))  # swap back to the default model after this
# The model server refuses a request that would not fit in the memory other programs leave it, and how much that is
# changes from second to second. Such a request is tried again for this long before the refusal is passed on.
MEMORY_WAIT_S = float(os.environ.get("RIGHTHAND_LLM_MEMORY_WAIT_S", "45"))
NO_ROOM = re.compile(rb'"omlx_code":\s*"prefill_memory_(exceeded|aborted)"')
OPENING_S = 8  # so long the opening of an answer is held back, to see whether a refusal follows; then the caller gets it
NO_ROOM_SAID = ("There is not enough free memory for the model on this Mac right now. Close something large (a virtual machine, "
                "a browser with many tabs) and try again.")
SPEECH_LIVE_URL = os.environ.get("RIGHTHAND_SPEECH_LIVE_URL", "http://127.0.0.1:8752/live")


def backend_post(path: str, timeout: int = 90) -> int:
    try:
        c = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=timeout)
        c.request("POST", path, body=b"", headers={"Content-Length": "0"})
        r = c.getresponse()
        r.read()
        c.close()
        return r.status
    except OSError:
        return 0


def meeting_live() -> bool:
    try:
        import urllib.request
        with urllib.request.urlopen(SPEECH_LIVE_URL, timeout=1.5) as r:
            return bool(json.load(r).get("active"))
    except Exception:  # noqa: BLE001
        return False


class Swap:
    """Which model oMLX has loaded. Only one large model fits, so requests for the other one wait for a swap."""

    def __init__(self) -> None:
        self.cv = threading.Condition()
        self.current: str | None = None   # None: whatever the backend loads first (the default model)
        self.inflight = 0
        self.extra_used = 0.0             # last time the extra model was asked for or finished a request

    def reset(self) -> None:
        with self.cv:
            self.current, self.inflight = None, 0
            self.cv.notify_all()

    def on_extra(self) -> bool:
        return self.current is not None and self.current != backend.model

    def acquire(self, target: str) -> None:
        extra = target != backend.model
        with self.cv:
            current = self.current or backend.model
            if target != current:
                if not extra:
                    # Something wants the default model back. Let an agent that is mid-task on the extra model
                    # reach a pause first (its requests come seconds apart), but never keep the caller long.
                    t0 = time.monotonic()
                    while time.monotonic() - self.extra_used < 12 and time.monotonic() - t0 < 40:
                        self.cv.wait(1)
                while self.inflight > 0 and (self.current or backend.model) != target:
                    self.cv.wait(1)
                current = self.current or backend.model
                if target != current:
                    log(f"swapping models: {current} -> {target}")
                    backend_post(f"/v1/models/{current}/unload")
                    # The unload returns before the memory is free (or may race with pinned-model startup),
                    # and loading too early is refused with 507: retry unload + load until the engine accepts it.
                    for _ in range(40):
                        st = backend_post(f"/v1/models/{target}/load", timeout=180)
                        if st == 200:
                            break
                        if st == 507:
                            backend_post(f"/v1/models/{current}/unload")
                        time.sleep(1.5)
                    else:
                        log(f"could not load {target} after the swap")
                    self.current = target
            self.inflight += 1
            if extra:
                self.extra_used = time.monotonic()

    def release(self, target: str) -> None:
        with self.cv:
            self.inflight = max(0, self.inflight - 1)
            if target != backend.model:
                self.extra_used = time.monotonic()
            self.cv.notify_all()


swap = Swap()


def keepwarm() -> None:
    """While idle, send the backend a one-token request periodically. Touching the GPU renews the pin on
    the model's memory (see serve_backend.py), so macOS never gets to squeeze it out between real requests.
    oMLX already runs its own native gpu_keep_warm loop, so we only touch it every OMLX_KEEPWARM_S."""
    last_ping = 0.0
    while True:
        time.sleep(KEEPWARM_S)
        if backend.state != "running" or backend.active:
            continue
        if swap.on_extra():
            if time.monotonic() - swap.extra_used < EXTRA_IDLE_S:
                continue  # the extra model is in use; the default one is unloaded on purpose
            swap.acquire(backend.model)  # idle long enough: bring the default model back
            swap.release(backend.model)
        interval = OMLX_KEEPWARM_S if backend.engine == "omlx" else KEEPWARM_S
        if interval <= 0 or time.monotonic() - last_ping < interval:
            continue
        last_ping = time.monotonic()
        body = json.dumps({"model": backend.model, "messages": [{"role": "user", "content": "."}], "max_tokens": 1,
                           "chat_template_kwargs": {"enable_thinking": False}}).encode()
        try:
            c = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=30)
            c.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json"})
            c.getresponse().read()
            c.close()
        except OSError:
            pass


def cloud_name() -> str:
    """The cloud model by its name. Righthand's own adapter knows which one is chosen at the moment (llm/catalog.py)."""
    if CLOUD_MODEL not in ("as-chosen", "plan-default"):
        return CLOUD_MODEL
    try:
        c = http.client.HTTPConnection("127.0.0.1", int(CLOUD_URL.split(":")[2].split("/")[0]), timeout=0.6)
        c.request("GET", "/health")
        return str(json.loads(c.getresponse().read()).get("model") or CLOUD_MODEL)
    except (OSError, ValueError, IndexError, http.client.HTTPException):
        return CLOUD_MODEL


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def from_this_mac(headers) -> bool:
    """False for a request that a web page sent through his browser: one that names where it came from (Origin),
    or one that reached us under another name than this Mac's (a site whose name was pointed at 127.0.0.1)."""
    host = (headers.get("Host") or "").strip().lower()
    name = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0] if ":" in host else host
    return not headers.get("Origin") and name in ("127.0.0.1", "localhost", "::1")


def only_opened(sofar: bytes) -> bool:
    """Of a streamed answer: is there nothing in it yet, neither words nor a refusal? The model server opens it at once with
    a piece that says nothing, and repeats that while it reads the prompt, so that nobody hangs up."""
    *lines, rest = sofar.split(b"\n")  # the last one is not all there yet
    for line in lines:
        if not line.startswith(b"data:"):
            continue  # a comment, or nothing
        try:
            got = json.loads(line[5:])
        except ValueError:  # [DONE], or nothing known here
            return False
        if not isinstance(got, dict) or got.get("error") or got.get("usage"):
            return False
        for choice in got.get("choices") or []:
            said = {k: v for k, v in (choice.get("delta") or {}).items() if k != "role" and v}
            if said or choice.get("text") or choice.get("finish_reason"):
                return False
    return len(rest) < 100_000


class NoRoom(Exception):
    """The model server has refused a request for want of memory, for as long as is waited for it."""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # quiet
        pass

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _remote_ok(self) -> bool:
        """Requests that came in through `tailscale serve` (another device) need the key and may only use /v1/.
        Everything else has to be a program on this Mac, not a web page in his browser."""
        if not (self.headers.get("X-Forwarded-For") or self.headers.get("Tailscale-User-Login")):
            if from_this_mac(self.headers):
                return True
            self._json(403, {"error": {"message": "not allowed"}})
            return False
        import hmac
        sent = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        if not self.path.startswith("/v1/") or not hmac.compare_digest(sent, api_key()):
            self._json(401, {"error": {"message": "this endpoint needs the Righthand API key (Authorization: Bearer ...)"}})
            return False
        return True

    def do_GET(self) -> None:
        if not self._remote_ok():
            return
        if CLOUD_URL and self.path in ("/health", "/status"):
            name = cloud_name() if self.path == "/status" else CLOUD_MODEL
            return self._json(200, {"status": "ok", "backend": "running", "engine": "cloud", "model": name,
                                    "loaded": name, "active": backend.active, "cloud": CLOUD_URL, "idle_s": 0})
        if self.path == "/health":
            return self._json(200, {"status": "ok", "backend": backend.state, "engine": backend.engine})
        if self.path == "/status":
            if backend.state == "running" and not (backend.proc and backend.proc.poll() is None):
                backend.state = "stopped"
            return self._json(200, {
                "backend": backend.state, "engine": backend.engine,
                "model": backend.model if backend.state != "stopped" else MODEL_NAME, "active": backend.active,
                "loaded": (swap.current or backend.model) if backend.state == "running" else None,
                "idle_s": round(time.monotonic() - backend.last_used), "idle_unload_s": None if KEEP_LOADED else IDLE_SECONDS,
            })
        if self.path in ("/v1/models", "/models"):
            # Answered here: no need to load a model just to list them, and clients see the names they can ask for.
            if CLOUD_URL:
                return self._json(200, {"object": "list", "data": [{"id": n, "object": "model", "owned_by": "cloud"} for n in (MODEL_NAME, CLOUD_MODEL) if n]})
            names = [MODEL_NAME] + ([backend.model] if backend.state == "running" else []) + list(extra_models())
            return self._json(200, {"object": "list", "data": [{"id": n, "object": "model", "owned_by": "righthand"} for n in dict.fromkeys(names)]})
        self._proxy()

    def do_POST(self) -> None:
        if not self._remote_ok():
            return
        if self.path == "/unload" and CLOUD_URL:
            return self._json(200, {"backend": "running"})
        if self.path == "/unload":
            with backend.lock:
                if backend.active == 0:
                    backend.stop()
                    backend.unloaded = True
            return self._json(200, {"backend": backend.state})
        self._proxy()

    def _cloud(self, body: bytes | None) -> None:
        """Pass a request on to the cloud service, with its key and model name, and stream the answer back."""
        from urllib.parse import urlsplit
        u = urlsplit(CLOUD_URL)
        path = self.path
        if u.path and u.path != "/":  # the service's base path replaces our /v1
            path = u.path.rstrip("/") + (path[3:] if path.startswith("/v1") else path)
        try:
            key = CLOUD_KEY_FILE.read_text().strip()
        except OSError:
            key = ""
        if body and path.endswith(("/chat/completions", "/completions")):
            try:
                payload = json.loads(body)
                if CLOUD_MODEL:
                    payload["model"] = CLOUD_MODEL
                payload.pop("chat_template_kwargs", None)  # a setting of the local server; others reject unknown fields
                body = json.dumps(payload).encode()
            except ValueError:
                pass
        with backend.lock:
            backend.active += 1
        try:
            cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
            conn = cls(u.hostname, u.port or (443 if u.scheme == "https" else 80), timeout=600)
            headers = {"Content-Type": self.headers.get("Content-Type") or "application/json", "Accept": self.headers.get("Accept") or "*/*"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            if body is not None:
                headers["Content-Length"] = str(len(body))
            conn.request(self.command, path, body=body, headers=headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_HEADERS | {"content-length", "content-encoding"}:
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
        except OSError as e:
            try:
                self._json(502, {"error": {"message": f"could not reach the cloud model at {CLOUD_URL}: {e}"}})
            except OSError:
                pass
        finally:
            with backend.lock:
                backend.active -= 1

    def _hung_up(self) -> bool:
        """Whether the program that asked has gone meanwhile."""
        try:
            return not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except BlockingIOError:
            return False
        except OSError:
            return True

    def _send_on(self, body: bytes | None, headers: dict) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse, bytes]:
        """Passes the request to the model server; while that has no room for it in memory, again and again for a while.
        The answer comes with its first piece, already read: a refusal is known by it, before anything was sent back."""
        t0, tries = time.monotonic(), 0
        patience = 0.0 if self.headers.get("X-Righthand-Wait") == "0" else MEMORY_WAIT_S  # a dictation is wanted now, or as it was heard
        while True:
            conn = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=900)
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            first, began = resp.read() if resp.status == 400 else resp.read1(65536), time.monotonic()
            if resp.status == 200 and "event-stream" in (resp.getheader("Content-Type") or ""):
                while first and only_opened(first) and time.monotonic() - began < OPENING_S:
                    more = resp.read1(65536)
                    if not more:
                        break
                    first += more
            refused = (resp.status == 400 or only_opened(first[:first.rfind(b"data:", 0, m.start())]) if (m := NO_ROOM.search(first)) else False)
            if not refused:
                if tries:
                    log(f"room in memory again after {time.monotonic() - t0:.0f} s")
                return conn, resp, first
            conn.close()
            if time.monotonic() - t0 >= patience:
                log(f"no room in memory for {time.monotonic() - t0:.0f} s: refused")
                raise NoRoom
            if not tries:
                log("no room in memory for a request: waiting for it")
            tries += 1
            time.sleep(min(1.5, patience))
            if self._hung_up():
                raise BrokenPipeError

    def _proxy(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        if CLOUD_URL:
            return self._cloud(body)
        with backend.lock:
            backend.active += 1
            backend.last_used = time.monotonic()
            backend.unloaded = False
        held, begun = None, False  # the backend model this request holds loaded until it finishes; whether an answer went out
        try:
            try:
                backend.ensure()
            except RuntimeError as e:
                return self._json(503, {"error": {"message": f"local LLM unavailable: {e}"}})
            target = None
            if body and self.path.startswith("/v1/"):
                # Accept any model name from clients: a named extra model is served as asked, anything else by the default.
                try:
                    payload = json.loads(body)
                    if isinstance(payload, dict) and "model" in payload:
                        payload["model"] = target = resolve_model(payload["model"])
                        body = json.dumps(payload).encode()
                except ValueError:
                    pass
            if target and backend.engine == "omlx":
                if target != backend.model and not swap.on_extra() and meeting_live():
                    return self._json(409, {"error": {"message": "a meeting is being recorded, so the main model has to stay "
                                                                 "loaded; the other model is available again when it ends"}})
                swap.acquire(target)
                held = target
            # Local programs' headers pass through as before. A remote request's key is ours, not the backend's.
            remote = bool(self.headers.get("X-Forwarded-For") or self.headers.get("Tailscale-User-Login"))
            drop = HOP_HEADERS | {"host", "content-length"} | ({"authorization"} if remote else set())
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() not in drop and not k.lower().startswith(("x-forwarded-", "tailscale-"))}
            if body is not None:
                headers["Content-Length"] = str(len(body))
            try:
                conn, resp, chunk = self._send_on(body, headers)
            except NoRoom:  # still a 400 with the server's own code: a program that knows it can tell it from others
                return self._json(400, {"error": {"message": NO_ROOM_SAID, "type": "invalid_request_error",
                                                  "code": "prefill_memory_exceeded", "omlx_code": "prefill_memory_exceeded"}})
            begun = True
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_HEADERS | {"content-length"}:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while chunk:
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
                chunk = resp.read1(65536)
            self.wfile.write(b"0\r\n\r\n")
            conn.close()
        except (OSError, http.client.HTTPException) as e:
            if isinstance(e, BrokenPipeError) or begun:
                self.close_connection = True  # cut off, so that half an answer is not taken for a whole one
            else:
                log(f"the model server did not answer: {type(e).__name__}: {e}")
                try:
                    self._json(502, {"error": {"message": "the model on this Mac stopped; it is starting again"}})
                except OSError:
                    self.close_connection = True
        finally:
            if held:
                swap.release(held)
            with backend.lock:
                backend.active -= 1
                backend.last_used = time.monotonic()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """Somebody hanging up in the middle is no fault; anything else is, and goes to the log."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def main() -> None:
    api_key()
    if CLOUD_URL:
        log(f"using the cloud model {CLOUD_MODEL or '(as asked for)'} at {CLOUD_URL}: nothing is loaded on this Mac")
    else:
        threading.Thread(target=backend.reaper, daemon=True).start()
        if KEEP_LOADED and KEEPWARM_S > 0:
            threading.Thread(target=keepwarm, daemon=True).start()
    srv = Server(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True

    def shutdown(*_):
        backend.stop()
        os._exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    log(f"righthand LLM proxy on 127.0.0.1:{PORT} (backend :{BACKEND_PORT}, "
        + ("always loaded)" if KEEP_LOADED else f"idle unload {IDLE_SECONDS}s)"))
    srv.serve_forever()


if __name__ == "__main__":
    main()

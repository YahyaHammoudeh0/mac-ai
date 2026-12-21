"""Claude for Ask MacAI on your Claude subscription: a small local server that speaks OpenAI-style chat completions
and answers through Claude Code, the command line tool you are signed in to, run without its window.

Same place and same shape as llm/claude_bridge.py (which uses an Anthropic API key and bills by use); one of the
two runs, chosen by MACAI_CLAUDE_VIA in ~/.config/mac-ai/machine.env ("subscription" for this one).

    127.0.0.1:8757   POST /v1/chat/completions   GET /v1/models   GET /health

How it works. MacAI's loop asks one step at a time and each request repeats the whole conversation; Claude Code
keeps a conversation going in a process. So a process is kept per conversation ("session"): a request that
continues one is recognised by its earlier messages and only what is new is sent on. MacAI's tools are offered to
Claude Code through a tiny MCP server (claude_code_tools.py) that runs nothing: a tool call comes back here, is
returned to MacAI as an ordinary tool call, and MacAI's answer in its next request is handed back to Claude Code.
A spare process is kept started with the island's instructions, so a question does not wait for one to start.

What Claude Code is allowed here: none of its own tools (no shell, no files, no web), no settings, hooks, skills
or CLAUDE.md of yours, nothing saved to disk. It is the unmodified `claude` you installed and signed in to
yourself; MacAI never sees or stores the sign-in. Whether your plan allows this use is between you and Anthropic:
their terms speak of "ordinary, individual usage" of Claude Code on a plan.

What leaves the Mac is the same as with the API key: the question, what is on screen when he asks, pictures of the
screen, and what the assistant's tools returned.

Settings (environment): MACAI_CLAUDE_MODEL, MACAI_CLAUDE_EFFORT, MACAI_CLAUDE_PORT, MACAI_CLAUDE_CODE_BIN (the
`claude` to run), MACAI_CLAUDE_CODE_CONFIG_DIR (which Claude Code sign-in to use, where a Mac has several).
Log in ~/Library/Logs/mac-ai/claude.log. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("MACAI_CLAUDE_PORT", "8757"))
MODEL = os.environ.get("MACAI_CLAUDE_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("MACAI_CLAUDE_EFFORT", "low")  # the assistant acts step by step, so speed matters most
BIN = os.environ.get("MACAI_CLAUDE_CODE_BIN") or shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
CONFIG_DIR = os.path.expanduser(os.environ.get("MACAI_CLAUDE_CODE_CONFIG_DIR", "").strip())
WORK = Path.home() / "Library" / "Caches" / "mac-ai" / "claude-code"  # an empty folder per session to run in
IDLE_S = 300       # a conversation nobody continued for this long is closed
SPARE_S = 1800     # the spare process is let go after this long without a question
PREFIX = "mcp__m__"  # how Claude Code names the tools of the MCP server "m"

# The same sentence as in claude_bridge.py, where it was measured (0 of 25 do-nothing tool calls with it, 14 of 50
# without), and a line about names, since Claude Code puts a prefix before every tool.
ISLAND_NOTE = ("\n\nEnding a reply after your action lines does not end the task: you are always shown what happened "
               "and can continue. Never call a tool only to get another turn, and never call a tool that does nothing.")
NAMES_NOTE = f"\n\nYour tools are listed with the prefix {PREFIX}: a tool these instructions call X is {PREFIX}X."
STALE = ("The screenshot:", "(a screenshot was here; it is no longer current)")  # text MacAI swaps in for an old picture

STATS = {"requests": 0, "equivalent_usd": 0.0, "since": time.time(), "started": 0}
_lock = threading.Lock()
SESSIONS: dict[str, "Session"] = {}
SPARE: dict = {"session": None, "key": "", "at": 0.0}


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, file=sys.stderr, flush=True)


class BridgeError(Exception):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


def child_env() -> dict:
    """Claude Code's environment: never an API key (it would be billed instead of the plan), no update or telemetry
    traffic of its own, and long enough for a tool that waits for his yes."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDECODE")) and k != "CLAUDE_CONFIG_DIR"}
    if CONFIG_DIR:
        env["CLAUDE_CONFIG_DIR"] = CONFIG_DIR
    env.update(DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", MCP_TOOL_TIMEOUT="3600000",
               MCP_TIMEOUT="20000", ENABLE_TOOL_SEARCH="false")
    return env


_login: dict = {"at": 0.0, "info": {}}


def login() -> dict:
    """Is Claude Code signed in with a plan? Asked of Claude Code itself, at most once a minute."""
    if time.time() - _login["at"] > 60:
        info: dict = {}
        try:
            p = subprocess.run([BIN, "auth", "status"], capture_output=True, text=True, timeout=15, env=child_env())
            info = json.loads(p.stdout or "{}")
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        _login.update(at=time.time(), info=info)
    return _login["info"]


# ------------------------------------------------------------------------------------------ what MacAI sends

def _blocks(content) -> list[dict]:
    """OpenAI message content (a string, or a list of text and picture parts) -> Claude content blocks."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content.strip() else []
    out: list[dict] = []
    for p in content if isinstance(content, list) else []:
        if not isinstance(p, dict):
            continue
        if p.get("type") in ("text", "input_text") and str(p.get("text", "")).strip():
            out.append({"type": "text", "text": str(p["text"])})
        elif p.get("type") == "image_url":
            url = (p.get("image_url") or {}).get("url", "") if isinstance(p.get("image_url"), dict) else str(p.get("image_url") or "")
            m = re.match(r"data:(image/[a-z0-9.+-]+);base64,(.+)", url, flags=re.S | re.I)
            if m:
                out.append({"type": "image", "source": {"type": "base64", "media_type": m.group(1).lower(), "data": m.group(2).strip()}})
    return out


def _text(content) -> str:
    return "\n".join(b["text"] for b in _blocks(content) if b["type"] == "text")


def _args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        out = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def fingerprint(m: dict) -> str:
    """What a message of his or of a tool says, so a conversation can be recognised when it comes again. Pictures
    do not count: MacAI replaces an old screenshot by a line of text in the requests that follow."""
    text = _text(m.get("content"))
    for s in STALE:
        text = text.replace(s, "")
    return hashlib.sha1((str(m.get("role")) + "\0" + " ".join(text.split())).encode()).hexdigest()[:16]


def split(payload: dict) -> tuple[str, list[dict], list[dict]]:
    """-> the instructions, the conversation without them, the tools."""
    system, convo = [], []
    for m in payload.get("messages") or []:
        if m.get("role") in ("system", "developer"):
            if _text(m.get("content")).strip():
                system.append(_text(m.get("content")).strip())
        else:
            convo.append(m)
    tools = [t for t in payload.get("tools") or [] if (t.get("function") or {}).get("name")]
    text = "\n\n".join(system)
    if tools:
        text += (ISLAND_NOTE if "action lines" in text else "") + NAMES_NOTE
    return text, convo, tools


def as_history(history: list[dict]) -> str:
    """Earlier turns of a conversation no process holds any more (a follow-up question, or after a restart)."""
    lines = []
    for m in history:
        role, text = m.get("role"), re.sub(r"<think>.*?</think>", "", _text(m.get("content")), flags=re.S).strip()
        if role == "assistant":
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                text += f"\n[you used {fn.get('name', '')} {json.dumps(_args(fn.get('arguments')), ensure_ascii=False)}]"
            lines.append(f"You: {text.strip()}")
        elif role == "tool":
            lines.append(f"[result] {text or '(no output)'}")
        elif text:
            lines.append(f"He: {text}")
    return "[Earlier in this conversation]\n" + "\n".join(lines) + "\n\n[Now]\n" if lines else ""


# ------------------------------------------------------------------------------------------ one conversation

class Pending:
    """A tool call Claude Code is waiting on: MacAI has it, and answers in its next request."""

    def __init__(self, cid: str, name: str, args: dict) -> None:
        self.id, self.name, self.args = cid, name, args
        self.claimed = False          # the MCP server's request for it has arrived
        self.result: dict | None = None


class Session:
    def __init__(self, system: str, tools: list[dict]) -> None:
        self.id = secrets.token_hex(16)  # also what lets the MCP server in: nobody else knows it
        self.key = hashlib.sha1(system.encode()).hexdigest()
        self.has_tools = bool(tools)
        self.fps: list[str] = []      # his and the tools' messages this process has been given
        self.pending: list[Pending] = []
        self.cond = threading.Condition()
        self.busy = threading.Lock()  # one request at a time
        self.q: queue.Queue = queue.Queue()
        self.closed = False
        self.used = time.time()
        self.turns = 0
        self.calls = 0
        self.dir = WORK / self.id
        self.dir.mkdir(parents=True, mode=0o700)
        (self.dir / "system.txt").write_text(system or "You are a helpful assistant.")
        cmd = [BIN, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--include-partial-messages", "--model", MODEL, "--effort", EFFORT, "--tools", "",
               "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
               "--system-prompt-file", str(self.dir / "system.txt")]
        if tools:
            (self.dir / "tools.json").write_text(json.dumps(tools))
            server = {"command": sys.executable, "args": ["-I", str(HERE / "claude_code_tools.py"), str(self.dir / "tools.json"),
                                                          f"http://127.0.0.1:{PORT}/session/{self.id}/call"]}
            cmd += ["--mcp-config", json.dumps({"mcpServers": {"m": server}}), "--allowedTools", "mcp__m"]
        self.t0 = time.time()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     env=child_env(), cwd=str(self.dir))
        self.stderr: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        STATS["started"] += 1
        with _lock:
            SESSIONS[self.id] = self

    def _read(self) -> None:
        for line in self.proc.stdout:  # type: ignore[union-attr]
            try:
                self.q.put(json.loads(line))
            except ValueError:
                continue
        self.q.put({"type": "_eof"})

    def _read_err(self) -> None:
        for line in self.proc.stderr:  # type: ignore[union-attr]
            self.stderr = (self.stderr + [line.strip()])[-8:]

    def send(self, blocks: list[dict]) -> None:
        msg = {"type": "user", "message": {"role": "user", "content": blocks or [{"type": "text", "text": "(continue)"}]},
               "parent_tool_use_id": None}
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")  # type: ignore[union-attr]
            self.proc.stdin.flush()  # type: ignore[union-attr]
        except OSError as e:
            raise BridgeError(f"Claude Code is not running any more: {e}") from e

    def answer(self, results: list[dict]) -> None:
        """Hand MacAI's tool results to the calls Claude Code is waiting on, in the order they were asked."""
        with self.cond:
            waiting = [p for p in self.pending if p.result is None]
            for p, r in zip(waiting, results):
                p.result = r
            for p in waiting[len(results):]:
                p.result = {"content": [{"type": "text", "text": "(MacAI did not run this)"}], "isError": True}
            self.cond.notify_all()

    def close(self, why: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        with _lock:
            SESSIONS.pop(self.id, None)
        with self.cond:
            for p in self.pending:
                if p.result is None:
                    p.result = {"content": [{"type": "text", "text": "(stopped)"}], "isError": True}
            self.cond.notify_all()
        try:
            self.proc.kill()
        except OSError:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)
        if why:
            log(f"session {self.id[:6]} closed: {why}")

    def round(self, emit, tools_offered: bool) -> tuple[str, list[dict], dict, float | None]:
        """Read Claude Code's output until it has finished speaking or wants tools.
        -> ("stop" | "tool_calls", the calls, usage, seconds to the first text)."""
        t0, first, usage = time.time(), None, {}
        blocks: dict[int, dict] = {}
        while True:
            try:
                d = self.q.get(timeout=600)
            except queue.Empty:
                raise BridgeError("Claude Code said nothing for ten minutes") from None
            kind = d.get("type")
            if kind == "_eof":
                raise BridgeError("Claude Code stopped: " + (" / ".join(self.stderr[-3:]) or "no reason given"))
            if kind == "stream_event" and not d.get("parent_tool_use_id"):
                e = d.get("event") or {}
                et = e.get("type")
                if et == "message_start":
                    usage = dict((e.get("message") or {}).get("usage") or {})
                    blocks = {}
                elif et == "content_block_start" and (e.get("content_block") or {}).get("type") == "tool_use":
                    blocks[e.get("index", 0)] = {"name": e["content_block"].get("name", ""), "json": ""}
                elif et == "content_block_delta":
                    dl = e.get("delta") or {}
                    if dl.get("type") == "text_delta" and dl.get("text"):
                        if first is None:
                            first = time.time() - t0
                        emit(dl["text"])
                    elif dl.get("type") == "input_json_delta" and e.get("index", 0) in blocks:
                        blocks[e.get("index", 0)]["json"] += dl.get("partial_json", "")
                elif et == "message_delta":
                    usage.update({k: v for k, v in (e.get("usage") or {}).items() if isinstance(v, int)})
                    if (e.get("delta") or {}).get("stop_reason") == "tool_use" and blocks:
                        calls = []
                        with self.cond:
                            for i in sorted(blocks):
                                self.calls += 1
                                p = Pending(f"call_{self.id[:6]}_{self.calls}", blocks[i]["name"].removeprefix(PREFIX), _args(blocks[i]["json"]))
                                self.pending.append(p)
                                calls.append({"index": len(calls), "id": p.id, "type": "function",
                                              "function": {"name": p.name, "arguments": json.dumps(p.args, ensure_ascii=False)}})
                            self.cond.notify_all()
                        if tools_offered:
                            return "tool_calls", calls, usage, first
                        # MacAI's last round of a task offers no tools: say so and let it finish in words
                        self.answer([{"content": [{"type": "text", "text": "No more tools in this task: answer him in words now."}]}
                                     for _ in calls])
            elif kind == "result":
                STATS["equivalent_usd"] += float(d.get("total_cost_usd") or 0) - getattr(self, "_cost", 0.0)
                self._cost = float(d.get("total_cost_usd") or 0)
                if d.get("is_error"):
                    raise BridgeError(str(d.get("result") or d.get("subtype") or "Claude Code reported an error")[:500],
                                      429 if "limit" in str(d.get("result") or "").lower() else 502)
                return "stop", [], usage or dict(d.get("usage") or {}), first


def open_session(system: str, tools: list[dict]) -> Session:
    """A process for a new conversation: the spare one when it was started with these instructions and tools."""
    key = hashlib.sha1((system + "\0" + json.dumps(tools, sort_keys=True)).encode()).hexdigest()
    with _lock:
        spare = SPARE["session"] if SPARE["key"] == key else None
        if spare is not None:
            SPARE.update(session=None)
    if spare is not None and (spare.closed or spare.proc.poll() is not None):
        spare = None
    sess = spare or Session(system, tools)
    if tools:  # the island's questions: have the next process started before he asks again
        def warm() -> None:
            try:
                new = Session(system, tools)
            except OSError as e:
                return log(f"could not start a spare process: {e}")
            with _lock:
                old, SPARE["session"], SPARE["key"], SPARE["at"] = SPARE["session"], new, key, time.time()
            if old is not None:
                old.close()
        SPARE["at"] = time.time()
        threading.Thread(target=warm, daemon=True).start()
    return sess


def find_session(key: str, fps: list[str]) -> Session | None:
    """The process that holds the conversation this request continues, if any."""
    with _lock:
        fits = [s for s in SESSIONS.values() if not s.closed and s.key == key and s.fps and s is not SPARE["session"]
                and len(s.fps) < len(fps) and fps[:len(s.fps)] == s.fps]
    return max(fits, key=lambda s: len(s.fps), default=None)


def reaper() -> None:
    while True:
        time.sleep(30)
        now = time.time()
        with _lock:
            old = [s for s in SESSIONS.values() if s is not SPARE["session"] and now - s.used > IDLE_S and not s.busy.locked()]
            spare = SPARE["session"] if SPARE["session"] is not None and now - SPARE["at"] > SPARE_S else None
            if spare is not None:
                SPARE.update(session=None, key="")
        for s in old:
            s.close("idle")
        if spare is not None:
            spare.close("spare not needed for a while")


def mcp_result(m: dict, extra: list[dict]) -> dict:
    """A tool message of MacAI's (and anything it said right after) as what an MCP tool returns."""
    content = []
    for b in _blocks(m.get("content")) + extra:
        if b["type"] == "text":
            content.append({"type": "text", "text": b["text"]})
        elif b["type"] == "image":
            content.append({"type": "image", "data": b["source"]["data"], "mimeType": b["source"]["media_type"]})
    return {"content": content or [{"type": "text", "text": "(no output)"}]}


def usage_out(u: dict) -> dict:
    read, wrote = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
    prompt = (u.get("input_tokens") or 0) + read + wrote
    out = u.get("output_tokens") or 0
    return {"prompt_tokens": prompt, "completion_tokens": out, "total_tokens": prompt + out, "prompt_tokens_details": {"cached_tokens": read}}


class Call:
    """One request of MacAI's: find or open the conversation, pass on what is new, read the answer."""

    def __init__(self, payload: dict) -> None:
        self.id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        self.t0 = time.time()
        system, convo, tools = split(payload)
        self.tools_offered = bool(tools)
        fps = [fingerprint(m) for m in convo if m.get("role") != "assistant"]
        key = hashlib.sha1(system.encode()).hexdigest()
        sess = find_session(key, fps)
        if sess is not None and not sess.busy.acquire(blocking=False):
            sess = None
        self.kind = "continued"
        if sess is None:
            self.kind = "new"
            sess = open_session(system, tools)
            sess.busy.acquire()
            # everything before his newest words is told as a story: this process was not there for it
            i = len(convo)
            while i > 0 and convo[i - 1].get("role") == "user":
                i -= 1
            blocks = [b for m in convo[i:] for b in _blocks(m.get("content"))]
            story = as_history(convo[:i])
            if story:
                blocks = [{"type": "text", "text": story}] + (blocks or [{"type": "text", "text": "(continue)"}])
            sess.send(blocks)
        else:
            # only what he and the tools said since: tool results go to the calls that wait for them, and whatever
            # MacAI added after them (what its action lines did, a new picture of the screen) goes with the last one
            n, new = 0, []
            for m in convo:
                if m.get("role") == "assistant":
                    continue
                n += 1
                if n > len(sess.fps):
                    new.append(m)
            results = [m for m in new if m.get("role") == "tool"]
            said = [b for m in new if m.get("role") != "tool" for b in _blocks(m.get("content"))]
            with sess.cond:
                waiting = any(p.result is None for p in sess.pending)
            if waiting:
                out = [mcp_result(m, said if m is results[-1] else []) for m in results]
                if not results:
                    out = [{"content": [b if b["type"] == "text" else {"type": "image", "data": b["source"]["data"], "mimeType": b["source"]["media_type"]}
                                        for b in said] or [{"type": "text", "text": "(no result)"}]}]
                sess.answer(out)
            else:
                sess.send([{"type": "text", "text": f"[result] {_text(m.get('content')) or '(no output)'}"} for m in results] + said)
        sess.fps = fps
        sess.used = time.time()
        sess.turns += 1
        self.sess = sess

    def run(self, emit) -> tuple[str, list[dict], dict]:
        sess = self.sess
        try:
            finish, calls, usage, first = sess.round(emit, self.tools_offered)
        except BaseException:
            sess.busy.release()
            sess.close("the request did not finish")
            raise
        sess.used = time.time()
        sess.busy.release()
        STATS["requests"] += 1
        u = usage_out(usage)
        log(f"{MODEL} {EFFORT} ({self.kind} conversation {sess.id[:6]}, step {sess.turns}): {round((time.time() - self.t0) * 1000)} ms"
            + (f", first text {round(first * 1000)} ms" if first is not None else "")
            + f", read {u['prompt_tokens']} ({u['prompt_tokens_details']['cached_tokens']} cached), wrote {u['completion_tokens']}, {finish}"
            + (f" {[c['function']['name'] for c in calls]}" if calls else ""))
        return finish, calls, u


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a) -> None:  # requests are logged with their timing instead
        pass

    def _json(self, status: int, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        log(f"error {status}: {message[:300]}")
        self._json(status, {"error": {"message": message, "type": "claude_bridge_error"}})

    def _local(self) -> bool:
        """Not a web page in his browser: no Origin, and reached under this Mac's own name."""
        host = (self.headers.get("Host") or "").strip().lower()
        name = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0] if ":" in host else host
        return not self.headers.get("Origin") and name in ("127.0.0.1", "localhost", "::1")

    def do_GET(self) -> None:
        if not self._local():
            return self._json(403, {"error": {"message": "not allowed"}})
        path = self.path.split("?")[0]
        if path in ("/health", "/status"):
            info = login()
            return self._json(200, {"status": "ok", "model": MODEL, "effort": EFFORT, "via": "subscription",
                                    "key": bool(info.get("loggedIn")) and info.get("authMethod") == "claude.ai",
                                    "plan": str(info.get("subscriptionType") or ""), "requests": STATS["requests"],
                                    "equivalent_usd": round(STATS["equivalent_usd"], 4), "since": int(STATS["since"]),
                                    "conversations": len(SESSIONS)})
        if path == "/v1/models":
            return self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "anthropic"}]})
        self._json(404, {"error": {"message": "not found"}})

    def _tool_call(self, sid: str, body: dict) -> None:
        """The MCP server passing on a tool call of Claude Code's: wait until MacAI has answered it."""
        with _lock:
            sess = SESSIONS.get(sid)
        if sess is None:
            return self._json(404, {"error": {"message": "no such conversation"}})
        name, args = str(body.get("name", "")), body.get("arguments") or {}
        deadline = time.time() + 20
        mine = None
        with sess.cond:
            while mine is None and not sess.closed:
                free = [p for p in sess.pending if not p.claimed and p.name == name]
                mine = next((p for p in free if p.args == args), None) or (free[0] if free and time.time() > deadline - 15 else None)
                if mine is None:
                    if time.time() > deadline:
                        break
                    sess.cond.wait(0.1)
            if mine is None:
                return self._json(200, {"content": [{"type": "text", "text": "MacAI did not expect this tool call."}], "isError": True})
            mine.claimed = True
            while mine.result is None and not sess.closed:
                sess.cond.wait(1.0)
            result = mine.result or {"content": [{"type": "text", "text": "(stopped)"}], "isError": True}
        self._json(200, result)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self._local():
            return self._json(403, {"error": {"message": "not allowed"}})
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return self._error(400, "the request is not valid JSON")
        path = self.path.split("?")[0]
        m = re.fullmatch(r"/session/([0-9a-f]{32})/call", path)
        if m:
            return self._tool_call(m.group(1), payload)
        if path != "/v1/chat/completions":
            return self._json(404, {"error": {"message": "only /v1/chat/completions is served here"}})
        info = login()
        if not info.get("loggedIn"):
            return self._error(401, "Claude Code is not signed in on this Mac. In Terminal, run: claude  (then /login)")
        try:
            call = Call(payload)
        except BridgeError as e:
            return self._error(e.status, str(e))
        except OSError as e:
            return self._error(502, f"could not start Claude Code ({BIN}): {e}")
        created = int(time.time())
        if not payload.get("stream"):
            text: list[str] = []
            try:
                finish, calls, usage = call.run(text.append)
            except BridgeError as e:
                return self._error(e.status, str(e))
            message: dict = {"role": "assistant", "content": "".join(text)}
            if calls:
                message["tool_calls"] = calls
            return self._json(200, {"id": call.id, "object": "chat.completion", "created": created, "model": MODEL,
                                    "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})

        def chunk(delta: dict | None, finish: str | None = None, usage: dict | None = None) -> None:
            obj: dict = {"id": call.id, "object": "chat.completion.chunk", "created": created, "model": MODEL,
                         "choices": [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if usage:
                obj["usage"] = usage
            self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
            self.wfile.flush()

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            chunk({"role": "assistant", "content": ""})
            finish, calls, usage = call.run(lambda t: chunk({"content": t}))
            if calls:
                chunk({"tool_calls": calls})
            chunk({}, finish)
            chunk(None, usage=usage)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # MacAI stopped listening (the task was stopped or replaced); call.run has closed the conversation
        except BridgeError as e:
            log(f"error while answering: {e}")
            try:
                chunk({"content": f"\n(Claude could not answer: {e})"})
                chunk({}, "stop")
                self.wfile.write(b"data: [DONE]\n\n")
            except OSError:
                pass


if __name__ == "__main__":
    shutil.rmtree(WORK, ignore_errors=True)  # folders of conversations a previous run did not get to close
    WORK.mkdir(parents=True, exist_ok=True)
    os.chmod(WORK, 0o700)
    info = login()
    log(f"listening on 127.0.0.1:{PORT}, model {MODEL}, effort {EFFORT}, through Claude Code at {BIN}: "
        + (f"signed in ({info.get('authMethod')}, plan {info.get('subscriptionType') or 'unknown'})" if info.get("loggedIn") else "NOT signed in"))
    threading.Thread(target=reaper, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

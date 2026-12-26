"""Ask Righthand on a subscription you already pay for: a small local server that speaks OpenAI-style chat completions
and answers through a command line tool you are signed in to, run without its window.

    RIGHTHAND_ASSISTANT_VIA=claude-code    Claude Code, on a Claude plan
    RIGHTHAND_ASSISTANT_VIA=codex          Codex, on a ChatGPT plan

Same place and same shape as llm/claude_bridge.py (which uses an Anthropic API key and bills by use); one adapter
runs, chosen by RIGHTHAND_ASSISTANT_VIA in ~/.config/righthand/machine.env.

    127.0.0.1:8757   POST /v1/chat/completions   GET /v1/models   GET /health

How it works. Righthand's loop asks one step at a time and each request repeats the whole conversation; these tools
keep a conversation going themselves. So a conversation is kept open per task: a request that continues one is
recognised by its earlier messages and only what is new is sent on. Righthand's tools are offered to the tool as its
own, but nothing is run there: a tool call comes back here, is returned to Righthand as an ordinary tool call, and
Righthand's answer in its next request is handed back. So the checks Righthand makes before acting stay where they are.

  Claude Code: one process per conversation (`claude -p` with JSON in and out); Righthand's tools reach it through a
    tiny MCP server (plan_tools.py). A spare process is kept started, so a question does not wait for one.
  Codex: one long-running process (`codex app-server`) holds every conversation as a thread; Righthand's tools are
    declared to it directly.

What the tool is allowed here: none of its own tools (no shell, no files, no web) and nothing saved to disk.
Claude Code also loads none of your settings, hooks, skills or CLAUDE.md. Codex still reads your own
~/.codex/AGENTS.md: it has no switch for that, so the instructions say that file does not apply here.
It is the unmodified tool you installed and signed in to yourself; Righthand never sees or stores the sign-in.
Whether your plan allows this use is between you and the company that sells it.

What leaves the Mac is the same as with an API key: the question, what is on screen when he asks, pictures of the
screen, and what the assistant's tools returned.

Settings (environment): RIGHTHAND_ASSISTANT_VIA, RIGHTHAND_ASSISTANT_PORT; RIGHTHAND_ASSISTANT_MODEL and RIGHTHAND_ASSISTANT_EFFORT are read from
machine.env for each question, so that another choice counts at once (catalog.py);
RIGHTHAND_CLAUDE_CODE_BIN and RIGHTHAND_CLAUDE_CODE_CONFIG_DIR (which Claude Code, and which of its sign-ins where a Mac
has several), RIGHTHAND_CODEX_BIN. Log in ~/Library/Logs/righthand/assistant.log. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # python -I does not add the script's folder
import catalog  # noqa: E402

PORT = int(os.environ.get("RIGHTHAND_ASSISTANT_PORT", "8757"))
VIA = os.environ.get("RIGHTHAND_ASSISTANT_VIA", "claude-code").strip().lower()
CHOSEN = catalog.Chosen(VIA)  # .now(): the model ("": the tool's own default) and the effort


def _find(name: str, env: str) -> str:
    return os.environ.get(env) or shutil.which(name) or str(Path.home() / ".local" / "bin" / name)


BIN = _find("codex", "RIGHTHAND_CODEX_BIN") if VIA == "codex" else _find("claude", "RIGHTHAND_CLAUDE_CODE_BIN")
CONFIG_DIR = os.path.expanduser(os.environ.get("RIGHTHAND_CLAUDE_CODE_CONFIG_DIR", "").strip())
WORK = Path.home() / "Library" / "Caches" / "righthand" / "assistant"  # an empty folder per conversation to run in
IDLE_S = 300       # a conversation nobody continued for this long is closed
SPARE_S = 1800     # the spare process is let go after this long without a question
PREFIX = "mcp__m__"  # how Claude Code names the tools of the MCP server "m"

# The same sentence as in claude_bridge.py, where it was measured (0 of 25 do-nothing tool calls with it, 14 of 50
# without), and a line about names, since Claude Code puts a prefix before every tool.
ISLAND_NOTE = ("\n\nEnding a reply after your action lines does not end the task: you are always shown what happened "
               "and can continue. Never call a tool only to get another turn, and never call a tool that does nothing.")
NAMES_NOTE = f"\n\nYour tools are listed with the prefix {PREFIX}: a tool these instructions call X is {PREFIX}X."
# Codex adds the owner's own ~/.codex/AGENTS.md (his notes for coding work) to every conversation and has no switch
# for it; and its instructions are otherwise those of a coding agent.
# (A first wording, "you have only the tools listed", made it give up on a click: it took the action lines these
# instructions describe for something it did not have.)
CODEX_NOTE = ("\n\nYou are not doing coding work here. Codex's own shell and file tools do not exist in this conversation: "
              "you act only in the ways these instructions describe, which are action lines written in your reply and "
              "the tools listed. Any AGENTS.md text or project instructions that follow are about other work and do not "
              "apply. Do not plan aloud and do not narrate; reply as these instructions say, once.")
STALE = ("The screenshot:", "(a screenshot was here; it is no longer current)")  # text Righthand swaps in for an old picture

STATS = {"requests": 0, "equivalent_usd": 0.0, "since": time.time(), "started": 0}
_lock = threading.Lock()
SESSIONS: dict[str, "Session"] = {}
SPARE: dict = {"session": None, "key": "", "at": 0.0}
LAST: dict = {"system": "", "tools": None}   # what the island offered last, to have a process ready with the same
FIRST: list = []   # (model, milliseconds to the first word of an answer), the newest last


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, file=sys.stderr, flush=True)


class BridgeError(Exception):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


# what Claude Code says of a model that does not exist, that it is too old to know, or that the plan does not include
NO_SUCH_MODEL = re.compile(r"issue with the selected model|model .{0,60}(not (exist|found|available|supported)|no access)|not have access to (it|the model)"
                           r"|does not support this model|is not available with the .{0,40}plan", re.I)


def child_env() -> dict:
    """The tool's environment: never an API key (it would be billed instead of the plan), no update or telemetry
    traffic of its own, and long enough for a tool that waits for his yes."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDECODE", "OPENAI_", "CODEX_")) and k != "CLAUDE_CONFIG_DIR"}
    if CONFIG_DIR:
        env["CLAUDE_CONFIG_DIR"] = CONFIG_DIR
    env.update(DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", MCP_TOOL_TIMEOUT="3600000",
               MCP_TIMEOUT="20000", ENABLE_TOOL_SEARCH="false",
               CLAUDE_CODE_DISABLE_FILE_MENTIONS="1", CLAUDE_CODE_DISABLE_ATTACHMENTS="1")  # see MENTION
    return env


_login: dict = {"at": 0.0, "info": {}}
_asking = threading.Lock()


def ask_login() -> None:
    with _asking:
        if time.time() - _login["at"] < 5:
            return  # somebody else has just asked
        info: dict = {"loggedIn": False, "plan": "", "how": ""}
        try:
            if VIA == "codex":
                p = subprocess.run([BIN, "login", "status"], capture_output=True, text=True, timeout=15, env=child_env())
                said = (p.stdout + p.stderr).strip()
                info.update(loggedIn=p.returncode == 0 and "logged in" in said.lower(), how=said.splitlines()[0][:80] if said else "",
                            plan="ChatGPT" if "chatgpt" in said.lower() else "")
            else:
                p = subprocess.run([BIN, "auth", "status"], capture_output=True, text=True, timeout=15, env=child_env())
                d = json.loads(p.stdout or "{}")
                info.update(loggedIn=bool(d.get("loggedIn")) and d.get("authMethod") == "claude.ai", how=str(d.get("authMethod") or ""),
                            plan=("Claude " + str(d.get("subscriptionType") or "").capitalize()).strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        _login.update(at=time.time(), info=info)


def login() -> dict:
    """Is the tool signed in with a plan? Asked of the tool itself, about once a minute. Whoever was signed in a moment ago is
    taken to be so still, and asked behind the question: the question does not wait for it.
    -> {"loggedIn", "plan", "how"}"""
    if time.time() - _login["at"] > 60:
        if _login["info"].get("loggedIn") and time.time() - _login["at"] < 86400:
            threading.Thread(target=ask_login, daemon=True).start()
        else:
            ask_login()
    return _login["info"]


SIGN_IN = {"codex": "Codex is not signed in on this Mac. In Terminal, run: codex login",
           "claude-code": "Claude Code is not signed in on this Mac. In Terminal, run: claude  (then /login)"}


# ------------------------------------------------------------------------------------------ what Righthand sends

# Claude Code puts a file's contents in place of "@/path/to/file", in any text it is given and whatever tools it may use.
# Righthand gives it what is on screen: a page could name one of the owner's files that way and then talk the model into
# passing it on. The switches in child_env() stop it. Should a later version not know them, the sign is also taken apart
# here, by a character that takes no room. (Tried 2026-12-22 with a file made for it: it was read without these, and
# with either one alone it was not.)
MENTION = re.compile(r"(?<![\w])@(?=[\"'~/.\\]|file:)")


def _plain(text: str) -> str:
    return MENTION.sub("@\u2060", text)


def _blocks(content) -> list[dict]:
    """OpenAI message content (a string, or a list of text and picture parts) -> Claude content blocks."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": _plain(content)}] if content.strip() else []
    out: list[dict] = []
    for p in content if isinstance(content, list) else []:
        if not isinstance(p, dict):
            continue
        if p.get("type") in ("text", "input_text") and str(p.get("text", "")).strip():
            out.append({"type": "text", "text": _plain(str(p["text"]))})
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
    do not count: Righthand replaces an old screenshot by a line of text in the requests that follow."""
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
        text += (ISLAND_NOTE if "action lines" in text else "") + (NAMES_NOTE if VIA == "claude-code" else "")
    if VIA == "codex":
        text += CODEX_NOTE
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
            lines.append(f"The owner: {text}")
    return "[Earlier in this conversation]\n" + "\n".join(lines) + "\n\n[Now]\n" if lines else ""


# ------------------------------------------------------------------------------------------ one conversation

def heard(q: queue.Queue, gone, most: float) -> dict:
    """The next thing the tool says. ConnectionResetError once nobody waits for the answer: he spoke on, or closed the island.
    (Until 2026-12-26 that was noticed with the first word only, and a question given up went on thinking on his plan.)"""
    until = time.time() + most
    while True:
        try:
            return q.get(timeout=max(0.01, min(0.2, until - time.time())))
        except queue.Empty:
            if gone and gone():
                raise ConnectionResetError("nobody waits for this answer") from None
            if time.time() >= until:
                raise


class Pending:
    """A tool call Claude Code is waiting on: Righthand has it, and answers in its next request."""

    def __init__(self, cid: str, name: str, args: dict) -> None:
        self.id, self.name, self.args = cid, name, args
        self.claimed = False          # the MCP server's request for it has arrived (Claude Code)
        self.rid = None               # the request of Codex's that waits for it
        self.result: dict | None = None


class Session:
    def __init__(self, system: str, tools: list[dict], chosen: tuple[str, str] | None = None) -> None:
        self.model, self.effort = chosen or CHOSEN.now()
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
               "--include-partial-messages", "--model", self.model, "--effort", self.effort, "--tools", "",
               "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
               "--system-prompt-file", str(self.dir / "system.txt")]
        if tools:
            (self.dir / "tools.json").write_text(json.dumps(tools))
            server = {"command": sys.executable, "args": ["-I", str(HERE / "plan_tools.py"), str(self.dir / "tools.json"),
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
        """Hand Righthand's tool results to the calls Claude Code is waiting on, in the order they were asked."""
        with self.cond:
            waiting = [p for p in self.pending if p.result is None]
            for p, r in zip(waiting, results):
                p.result = r
            for p in waiting[len(results):]:
                p.result = {"content": [{"type": "text", "text": "(Righthand did not run this)"}], "isError": True}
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

    def round(self, emit, tools_offered: bool, gone=None) -> tuple[str, list[dict], dict, float | None]:
        """Read Claude Code's output until it has finished speaking or wants tools.
        -> ("stop" | "tool_calls", the calls, usage, seconds to the first text)."""
        t0, first, usage = time.time(), None, {}
        blocks: dict[int, dict] = {}
        while True:
            try:
                d = heard(self.q, gone, 600)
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
                        # Righthand's last round of a task offers no tools: say so and let it finish in words
                        self.answer([{"content": [{"type": "text", "text": "No more tools in this task: answer in words now."}]}
                                     for _ in calls])
            elif kind == "result":
                STATS["equivalent_usd"] += float(d.get("total_cost_usd") or 0) - getattr(self, "_cost", 0.0)
                self._cost = float(d.get("total_cost_usd") or 0)
                if d.get("is_error"):
                    raise BridgeError(str(d.get("result") or d.get("subtype") or "Claude Code reported an error")[:500],
                                      429 if "limit" in str(d.get("result") or "").lower() else 502)
                return "stop", [], usage or dict(d.get("usage") or {}), first


# ------------------------------------------------------------------------------------------ Codex

class CodexServer:
    """The one `codex app-server` process: it speaks JSON-RPC on its standard input and output, and holds every
    conversation as a thread. Started when first needed, and again if it has died."""

    # Codex's own tools and extras, all off: only Righthand's tools are to exist
    OFF = ("shell_tool", "unified_exec", "apps", "plugins", "browser_use", "computer_use", "image_generation", "hooks",
           "skill_search", "sleep_tool", "goals", "tool_suggest", "view_image", "multi_agent", "in_app_browser")

    def __init__(self) -> None:
        cmd = [BIN, "app-server", "-c", "mcp_servers={}"] + [a for f in self.OFF for a in ("--disable", f)]
        WORK.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     env=child_env(), cwd=str(WORK))
        self.write = threading.Lock()
        self.replies: dict[int, queue.Queue] = {}
        self.threads: dict[str, "CodexSession"] = {}
        self.n = 0
        self.stderr: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        try:
            self.rpc("initialize", {"clientInfo": {"name": "righthand", "title": "Righthand", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})  # tools declared by the client are behind this
            self.tell({"method": "initialized"})
        except BridgeError:
            self.proc.kill()
            raise
        # the model a ChatGPT plan offers by default (the one in his config.toml may be for an API key)
        try:
            models = self.rpc("model/list", {}, timeout=15).get("data") or []
        except BridgeError:
            models = []  # then Codex takes the one it is set to
        self.usual = next((m.get("id") or m.get("model") for m in models if m.get("isDefault")), "") or ""
        STATS["started"] += 1

    def alive(self) -> bool:
        return self.proc.poll() is None

    def tell(self, obj: dict) -> None:
        try:
            with self.write:
                self.proc.stdin.write(json.dumps(obj) + "\n")  # type: ignore[union-attr]
                self.proc.stdin.flush()  # type: ignore[union-attr]
        except OSError as e:
            raise BridgeError(f"Codex is not running any more: {e}") from e

    def rpc(self, method: str, params: dict, timeout: float = 60) -> dict:
        with _lock:
            self.n += 1
            rid = self.n
            box = self.replies[rid] = queue.Queue()
        self.tell({"id": rid, "method": method, "params": params})
        try:
            d = box.get(timeout=timeout)
        except queue.Empty:
            raise BridgeError(f"Codex did not answer {method}") from None
        finally:
            self.replies.pop(rid, None)
        if "error" in d:
            raise BridgeError(f"Codex refused {method}: {str((d['error'] or {}).get('message') or d['error'])[:300]}")
        return d.get("result") or {}

    def _read(self) -> None:
        for line in self.proc.stdout:  # type: ignore[union-attr]
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if "method" not in d:  # the answer to something we asked
                box = self.replies.get(d.get("id"))
                if box is not None:
                    box.put(d)
                continue
            sess = self.threads.get(str((d.get("params") or {}).get("threadId") or ""))
            if sess is not None:
                sess.q.put(d)
        for sess in list(self.threads.values()):
            sess.q.put({"method": "_eof"})
        for box in list(self.replies.values()):
            box.put({"error": {"message": "Codex stopped: " + (" / ".join(self.stderr[-3:]) or "no reason given")}})

    def _read_err(self) -> None:
        for line in self.proc.stderr:  # type: ignore[union-attr]
            self.stderr = (self.stderr + [line.strip()])[-8:]


_codex: dict = {"server": None}
_codex_start = threading.Lock()


def codex() -> CodexServer:
    with _codex_start:
        if _codex["server"] is None or not _codex["server"].alive():
            _codex["server"] = CodexServer()
        return _codex["server"]


class CodexSession:
    """One conversation as a thread in the Codex process. Same face as Session."""

    def __init__(self, system: str, tools: list[dict]) -> None:
        self.model, self.effort = CHOSEN.now()
        self.id = secrets.token_hex(16)
        self.key = hashlib.sha1(system.encode()).hexdigest()
        self.has_tools = bool(tools)
        self.fps: list[str] = []
        self.pending: list[Pending] = []
        self.cond = threading.Condition()
        self.busy = threading.Lock()
        self.q: queue.Queue = queue.Queue()
        self.closed = False
        self.used = time.time()
        self.turns = 0
        self.turn = ""               # the turn in progress, so it can be interrupted
        self.dir = WORK / self.id
        self.dir.mkdir(parents=True, mode=0o700)
        self.server = codex()
        declared = []
        for t in tools:
            fn = t.get("function") or {}
            schema = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
            declared.append({"type": "function", "name": str(fn.get("name", "")), "description": str(fn.get("description", "")),
                             "inputSchema": {"type": "object", "properties": {}, **schema}})
        params = {"baseInstructions": system or "You are a helpful assistant.", "dynamicTools": declared, "sandbox": "read-only",
                  "approvalPolicy": "never", "ephemeral": True, "cwd": str(self.dir)}
        if self.model or self.server.usual:
            params["model"] = self.model or self.server.usual
        self.thread = str((self.server.rpc("thread/start", params).get("thread") or {}).get("id") or "")
        if not self.thread:
            raise BridgeError("Codex did not open a conversation")
        self.server.threads[self.thread] = self
        with _lock:
            SESSIONS[self.id] = self

    def send(self, blocks: list[dict]) -> None:
        items = []
        for b in blocks or [{"type": "text", "text": "(continue)"}]:
            if b["type"] == "text":
                items.append({"type": "text", "text": b["text"]})
            elif b["type"] == "image":  # Codex takes a picture as a file
                import base64
                path = self.dir / f"screen-{secrets.token_hex(4)}.{b['source']['media_type'].split('/')[-1]}"
                path.write_bytes(base64.b64decode(b["source"]["data"]))
                items.append({"type": "localImage", "path": str(path)})
        turn = self.server.rpc("turn/start", {"threadId": self.thread, "input": items, "effort": self.effort}).get("turn") or {}
        self.turn = str(turn.get("id") or "")

    def answer(self, results: list[dict]) -> None:
        with self.cond:
            waiting = [p for p in self.pending if p.result is None]
            results = list(results) + [{"content": [{"type": "text", "text": "(Righthand did not run this)"}], "isError": True}] * (len(waiting) - len(results))
            for p, r in zip(waiting, results):
                p.result = r
                items = [{"type": "inputText", "text": c["text"]} if c["type"] == "text"
                         else {"type": "inputImage", "imageUrl": f"data:{c['mimeType']};base64,{c['data']}"} for c in r.get("content") or []]
                try:
                    self.server.tell({"id": p.rid, "result": {"contentItems": items or [{"type": "inputText", "text": "(no output)"}],
                                                              "success": not r.get("isError")}})
                except BridgeError:
                    pass

    def close(self, why: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        with _lock:
            SESSIONS.pop(self.id, None)
        self.server.threads.pop(self.thread, None)
        try:
            if self.turn:
                self.server.tell({"id": 0, "method": "turn/interrupt", "params": {"threadId": self.thread, "turnId": self.turn}})
            self.server.tell({"id": 0, "method": "thread/unsubscribe", "params": {"threadId": self.thread}})
        except BridgeError:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)
        if why:
            log(f"conversation {self.id[:6]} closed: {why}")

    def round(self, emit, tools_offered: bool, gone=None) -> tuple[str, list[dict], dict, float | None]:
        t0, first, usage = time.time(), None, {}
        calls: list[dict] = []
        # Codex may write several messages in one turn (a note on what it is doing, then the answer), sometimes the
        # same sentence twice. Each starts on a new line, so an action line is never glued to the text before it,
        # and a message that only repeats the one before is left out.
        item, prev, cur, holding, sent = "", "", "", False, False
        while True:
            try:
                # once it has asked for a tool, give it a moment to ask for more before handing them to Righthand together
                d = heard(self.q, gone, 0.15 if calls else 600)
            except queue.Empty:
                if calls:
                    return "tool_calls", calls, usage, first
                raise BridgeError("Codex said nothing for ten minutes") from None
            m, pr = d.get("method"), d.get("params") or {}
            if m == "_eof":
                raise BridgeError("Codex stopped: " + (" / ".join(self.server.stderr[-3:]) or "no reason given"))
            if m == "item/agentMessage/delta" and pr.get("delta"):
                if first is None:
                    first = time.time() - t0
                if pr.get("itemId") != item:
                    prev, item, cur = (cur if item else ""), pr.get("itemId"), ""
                    holding = bool(prev.strip())
                cur += pr["delta"]
                if holding:
                    if prev.strip().startswith(cur.strip()):
                        continue  # so far it repeats the message before: wait and see
                    holding = False
                    emit(("\n" if sent else "") + cur)
                else:
                    emit(pr["delta"])
                sent = True
            elif m == "item/tool/call":
                p = Pending(str(pr.get("callId") or f"call_{secrets.token_hex(6)}"), str(pr.get("tool") or ""), _args(pr.get("arguments")))
                p.rid = d.get("id")
                with self.cond:
                    self.pending.append(p)
                if tools_offered:
                    calls.append({"index": len(calls), "id": p.id, "type": "function",
                                  "function": {"name": p.name, "arguments": json.dumps(p.args, ensure_ascii=False)}})
                else:  # Righthand's last round of a task offers no tools: say so and let it finish in words
                    self.answer([{"content": [{"type": "text", "text": "No more tools in this task: answer in words now."}]}])
            elif m == "thread/tokenUsage/updated":
                last = (pr.get("tokenUsage") or {}).get("last") or {}
                cached = last.get("cachedInputTokens") or 0
                usage = {"input_tokens": max((last.get("inputTokens") or 0) - cached, 0), "cache_read_input_tokens": cached,
                         "output_tokens": last.get("outputTokens") or 0}
            elif m == "turn/completed":
                turn = pr.get("turn") or {}
                self.turn = ""
                if turn.get("status") == "failed":
                    msg = str((turn.get("error") or {}).get("message") or "Codex could not answer")[:500]
                    raise BridgeError(msg, 429 if "limit" in msg.lower() else 502)
                return "stop", [], usage, first


def _spare_key(system: str, tools: list[dict], chosen: tuple[str, str]) -> str:
    return hashlib.sha1((system + "\0" + json.dumps(tools, sort_keys=True) + "\0" + " ".join(chosen)).encode()).hexdigest()


_warming = threading.Lock()


def get_ready(system: str, tools: list[dict]) -> None:
    """Has a process started for the next question. Starting one takes most of a second, which he would wait for."""
    if VIA == "codex":
        codex()
        return
    with _warming:
        chosen = CHOSEN.now()
        key = _spare_key(system, tools, chosen)
        with _lock:
            spare = SPARE["session"]
            if spare is not None and SPARE["key"] == key and not spare.closed and spare.proc.poll() is None:
                SPARE["at"] = time.time()
                return
        try:
            new = Session(system, tools, chosen)
        except OSError as e:
            return log(f"could not start a spare process: {e}")
        with _lock:
            old, SPARE["session"], SPARE["key"], SPARE["at"] = SPARE["session"], new, key, time.time()
        if old is not None:
            old.close()


def _behind(what, *args) -> None:
    def run() -> None:
        try:
            what(*args)
        except Exception as e:  # noqa: BLE001  the question itself will say what is wrong
            log(f"not ready beforehand: {type(e).__name__}: {e}")
    threading.Thread(target=run, daemon=True).start()


def open_session(system: str, tools: list[dict]) -> "Session | CodexSession":
    """A process for a new conversation: the spare one when it was started with these instructions and tools."""
    if VIA == "codex":
        return CodexSession(system, tools)  # a thread in the running process: nothing to keep spare
    chosen = CHOSEN.now()
    key = _spare_key(system, tools, chosen)
    with _lock:
        spare = SPARE["session"] if SPARE["key"] == key else None
        if spare is not None:
            SPARE.update(session=None)
    if spare is not None and (spare.closed or spare.proc.poll() is not None):
        spare = None
    sess = spare or Session(system, tools, chosen)
    if tools:  # the island's questions: have the next process started before he asks again
        LAST.update(system=system, tools=tools)
        SPARE["at"] = time.time()
        _behind(get_ready, system, tools)
    return sess


def watch_choice() -> None:
    """Another model was chosen in Settings: have a process ready with it, before he goes back to the island."""
    before = CHOSEN.now()
    while True:
        time.sleep(1)
        now = CHOSEN.now()
        if now != before:
            log(f"the model is {now[0] or 'the usual one'}, effort {now[1]}, from now on (before: {before[0] or 'the usual one'}, {before[1]})")
            before = now
            if LAST["tools"] and time.time() - SPARE["at"] < SPARE_S:
                _behind(get_ready, LAST["system"], LAST["tools"])


def find_session(key: str, fps: list[str]) -> "Session | CodexSession | None":
    """The process that holds the conversation this request continues, if any. One with another model than is chosen now is
    not gone on with: a new one is told what was said before."""
    chosen = CHOSEN.now()
    with _lock:
        fits = [s for s in SESSIONS.values() if not s.closed and s.key == key and s.fps and s is not SPARE["session"] and (s.model, s.effort) == chosen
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
    """A tool message of Righthand's (and anything it said right after) as what an MCP tool returns."""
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


def model_name() -> str:
    return CHOSEN.now()[0] or (_codex["server"].usual if _codex["server"] is not None else "") or VIA


def first_ms() -> int:
    """How long the first word of an answer takes with the model in use: the middle one of the last ten."""
    name = model_name()
    last = sorted([ms for m, ms in FIRST if m == name][-10:])
    return last[len(last) // 2] if last else 0


class Call:
    """One request of Righthand's: find or open the conversation, pass on what is new, read the answer."""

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
            # Righthand added after them (what its action lines did, a new picture of the screen) goes with the last one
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

    def run(self, emit, gone=None) -> tuple[str, list[dict], dict]:
        sess = self.sess
        try:
            finish, calls, usage, first = sess.round(emit, self.tools_offered, gone)
        except BaseException:
            sess.busy.release()
            sess.close("the request did not finish")
            raise
        sess.used = time.time()
        sess.busy.release()
        STATS["requests"] += 1
        u = usage_out(usage)
        name = sess.model or model_name()
        if first is not None:
            FIRST.append((name, round(first * 1000)))
            del FIRST[:-200]
        log(f"{name} {sess.effort} ({self.kind} conversation {sess.id[:6]}, step {sess.turns}): {round((time.time() - self.t0) * 1000)} ms"
            + (f", first text {round(first * 1000)} ms" if first is not None else "")
            + f", read {u['prompt_tokens']} ({u['prompt_tokens_details']['cached_tokens']} cached), wrote {u['completion_tokens']}, {finish}"
            + (f" {[c['function']['name'] for c in calls]}" if calls else ""))
        return finish, calls, u


def answered(payload: dict, emit, gone=None) -> tuple["Call", str, list[dict], dict]:
    """Asks, and gives back the call with what came of it. Where he follows the newest model of a kind and that one is
    refused here (Claude Code is too old for it, or the plan does not have it), the one before it is asked."""
    while True:
        call = Call(payload)
        used = call.sess.model
        try:
            return (call, *call.run(emit, gone))
        except BridgeError as e:
            if not (NO_SUCH_MODEL.search(str(e)) and CHOSEN.refused(used)):
                raise
            log(f"{used} cannot be used here ({e}); {CHOSEN.now()[0]} is asked instead")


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
            return self._json(200, {"status": "ok", "model": model_name(), "effort": CHOSEN.now()[1], "via": "subscription", "tool": VIA,
                                    "first_ms": first_ms(),
                                    "key": bool(info.get("loggedIn")), "plan": str(info.get("plan") or ""),
                                    "requests": STATS["requests"], "equivalent_usd": round(STATS["equivalent_usd"], 4),
                                    "since": int(STATS["since"]), "conversations": len(SESSIONS)})
        if path == "/v1/models":
            return self._json(200, {"object": "list", "data": [{"id": model_name(), "object": "model", "owned_by": VIA}]})
        self._json(404, {"error": {"message": "not found"}})

    def _gone(self) -> bool:
        """Whether whoever asked has hung up."""
        try:
            return not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except BlockingIOError:
            return False
        except OSError:
            return True

    def _tool_call(self, sid: str, body: dict) -> None:
        """The MCP server passing on a tool call of Claude Code's: wait until Righthand has answered it."""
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
                return self._json(200, {"content": [{"type": "text", "text": "Righthand did not expect this tool call."}], "isError": True})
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
        if path == "/warm":  # the island has opened: a question with these instructions and tools is about to come
            system, _, tools = split(payload)
            LAST.update(system=system, tools=tools)
            _behind(get_ready, system, tools)
            _behind(login)
            return self._json(200, {"ok": True})
        if path != "/v1/chat/completions":
            return self._json(404, {"error": {"message": "only /v1/chat/completions is served here"}})
        info = login()
        if not info.get("loggedIn"):
            return self._error(401, SIGN_IN.get(VIA, "the tool is not signed in on this Mac"))
        created, made = int(time.time()), f"chatcmpl-{uuid.uuid4().hex[:24]}"
        if not payload.get("stream"):
            text: list[str] = []
            try:
                _, finish, calls, usage = answered(payload, text.append, self._gone)
            except ConnectionResetError:
                self.close_connection = True
                return
            except BridgeError as e:
                return self._error(e.status, str(e))
            except OSError as e:
                return self._error(502, f"could not start {VIA} ({BIN}): {e}")
            message: dict = {"role": "assistant", "content": "".join(text)}
            if calls:
                message["tool_calls"] = calls
            return self._json(200, {"id": made, "object": "chat.completion", "created": created, "model": model_name(),
                                    "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})

        def chunk(delta: dict | None, finish: str | None = None, usage: dict | None = None) -> None:
            obj: dict = {"id": made, "object": "chat.completion.chunk", "created": created, "model": model_name(),
                         "choices": [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if usage:
                obj["usage"] = usage
            self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
            self.wfile.flush()

        def begin() -> None:  # with the first word: a refusal before it is an ordinary answer that says no
            if not open_:
                open_.append(True)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                chunk({"role": "assistant", "content": ""})

        def say(text: str) -> None:
            begin()
            chunk({"content": text})

        open_: list = []
        try:
            _, finish, calls, usage = answered(payload, say, self._gone)
            begin()
            if calls:
                chunk({"tool_calls": calls})
            chunk({}, finish)
            chunk(None, usage=usage)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # Righthand stopped listening (the task was stopped or replaced); call.run has closed the conversation
        except (BridgeError, OSError) as e:
            why, status = (str(e), e.status) if isinstance(e, BridgeError) else (f"could not start {VIA} ({BIN}): {e}", 502)
            try:
                if not open_:
                    return self._error(status, why)
                log(f"error while answering: {why}")
                self.wfile.write(b"data: " + json.dumps({"error": {"message": why, "type": "claude_bridge_error"}}).encode() + b"\n\n")
            except OSError:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """Somebody hanging up in the middle is no fault; anything else is, and goes to the log."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


if __name__ == "__main__":
    shutil.rmtree(WORK, ignore_errors=True)  # folders of conversations a previous run did not get to close
    WORK.mkdir(parents=True, exist_ok=True)
    os.chmod(WORK, 0o700)
    info = login()
    log(f"listening on 127.0.0.1:{PORT}, model {CHOSEN.now()[0] or 'the usual one'}, effort {CHOSEN.now()[1]}, through {VIA} at {BIN}: "
        + (f"signed in ({info.get('how')}, {info.get('plan') or 'plan unknown'})" if info.get("loggedIn") else "NOT signed in"))
    threading.Thread(target=reaper, daemon=True).start()
    threading.Thread(target=watch_choice, daemon=True).start()
    threading.Thread(target=catalog.keep_up, kwargs={"claude": BIN if VIA == "claude-code" else "", "codex": BIN if VIA == "codex" else "",
                                                     "env": child_env(), "log": log}, daemon=True).start()
    Server(("127.0.0.1", PORT), Handler).serve_forever()

"""Righthand agent harness: a tool registry and a tool-calling loop on top of the local LLM (127.0.0.1:8750).

Tools are plain functions registered with @tool. Built-ins live in agent/tools/*.py; drop more into
~/.config/righthand/tools/*.py to extend the assistant without touching this repo. Each tool belongs to a group
(e.g. "github", "meetings", "mac"); callers pick the groups a run may use. Tools marked action=True change
something on the Mac and are only offered when the caller passes actions=True.
"""
from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import os
import queue
import re
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
CONFIG_DIR = Path.home() / ".config" / "righthand"
CONFIG_FILE = CONFIG_DIR / "config.json"
USER_TOOLS_DIR = CONFIG_DIR / "tools"
LLM_URL = os.environ.get("RIGHTHAND_LLM_URL", "http://127.0.0.1:8750/v1/chat/completions")
# Ask Righthand (the island) may use another model than the rest (meeting notes, the copilot, other programs on this Mac
# keep the local one): set to the adapter's address when a paid model is chosen for it (llm/claude_bridge.py, llm/plan_bridge.py).
LLM_CLOUD_URL = os.environ.get("RIGHTHAND_LLM_CLOUD_URL", "").strip()  # instead of a model on this Mac, for everything
ASSISTANT_LLM_URL = os.environ.get("RIGHTHAND_ASSISTANT_URL", "").strip()
_run_state = threading.local()  # per request thread: which model address this run uses (a meeting's requests and
                                # the island's can be in progress at the same moment and must not mix)
MAX_RESULT_CHARS = 6000

DEFAULT_CONFIG = {"github_account": "", "owner": ""}  # github_account: empty = whoever `gh` is signed in as
ROLE = os.environ.get("RIGHTHAND_ROLE", "hub")  # "hub": this machine runs the LLM. "node": only offers its tools to a hub.
PLATFORM = ("android" if os.environ.get("PREFIX", "").startswith("/data/data/com.termux")
            else "darwin" if sys.platform == "darwin" else "linux")
SHARED_GROUPS = {"notes"}  # a node's tools in these groups join the same group on the hub (others get the node's name)


THEY = re.compile(r"\b(He|he|Him|him|His|his)\b")


def by_name(text: str) -> str:
    """Righthand's own instructions call its owner "he". Before a model reads them the owner's name goes in his place,
    so they are right whoever that is. Only for text written here: never for what a screen, a note or a person said."""
    name = owner()
    return THEY.sub(lambda m: name + "'s" if m.group(1).lower() == "his" else name, text)


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def owner() -> str:
    """What to call the person this Mac belongs to: "owner" in config.json, else the first name of the macOS account."""
    name = str(config().get("owner") or "").strip()
    if not name:
        try:
            import pwd
            name = (pwd.getpwuid(os.getuid()).pw_gecos or "").split(",")[0].split()[0]
        except (KeyError, IndexError, OSError):
            name = ""
    return name or "the user"


def config() -> dict:
    try:
        return {**DEFAULT_CONFIG, **json.loads(CONFIG_FILE.read_text())}
    except (OSError, ValueError):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not CONFIG_FILE.exists():
            CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
        return dict(DEFAULT_CONFIG)


@dataclass
class Tool:
    name: str
    group: str
    description: str
    params: dict
    required: list[str]
    fn: Callable[..., str]
    action: bool = False
    own: bool = True  # described by Righthand itself, so "he" in it is the owner; in someone's own tool it may be anyone

    def schema(self) -> dict:
        name_it = by_name if self.own else str
        params = {k: {**p, "description": name_it(p["description"])} if isinstance(p, dict) and "description" in p else p for k, p in self.params.items()}
        return {"type": "function", "function": {
            "name": self.name, "description": name_it(self.description),
            "parameters": {"type": "object", "properties": params, "required": self.required},
        }}


TOOLS: dict[str, Tool] = {}


def tool(*, group: str, description: str, params: dict | None = None, required: list[str] | None = None,
         action: bool = False, name: str | None = None, own: bool | None = None):
    """Register a function as a tool. `params` maps argument name -> JSON-schema property."""
    def deco(fn):
        here = own if own is not None else Path(fn.__code__.co_filename).resolve().is_relative_to(HERE)
        t = Tool(name or fn.__name__, group, description, params or {}, required or [], fn, action, here)
        TOOLS[t.name] = t
        return fn
    return deco


def _wanted(f: Path) -> bool:
    """A tool file may start with `# righthand: platform=linux role=node`; it is only loaded where that matches."""
    try:
        head = f.read_text(errors="replace")[:400]
    except OSError:
        return False
    m = re.search(r"^# righthand:(.*)$", head, flags=re.M)
    want = dict(kv.split("=", 1) for kv in m.group(1).split() if "=" in kv) if m else {}
    return want.get("platform", PLATFORM) == PLATFORM and want.get("role", ROLE) == ROLE


class NotConfigured(Exception):
    """Raised by a tool file while it loads when what it works with is not set up on this Mac (no GitHub login, no
    notes vault...). Its tools are then simply not offered, with one line in the log saying why."""


LOADED: set[str] = set()  # tool files that are in: load_tools may be called again to bring in the ones that were off


def unload_tools(stem: str) -> None:
    """Take a tool file's tools away again (its source was disconnected); load_tools brings them back."""
    for path in [p for p in LOADED if Path(p).stem == stem]:
        LOADED.discard(path)
    mod = f"righthand_tools_{stem}"
    for name in [n for n, t in TOOLS.items() if getattr(t.fn, "__module__", "") == mod]:
        TOOLS.pop(name, None)
    sys.modules.pop(mod, None)


def load_tools() -> None:
    for d in (HERE / "tools", USER_TOOLS_DIR):
        for f in sorted(d.glob("*.py")) if d.is_dir() else []:
            if f.name.startswith("_") or not _wanted(f) or str(f) in LOADED:
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"righthand_tools_{f.stem}", f)
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
                LOADED.add(str(f))
            except NotConfigured as e:
                log(f"tools: {f.stem} is off ({e})")
            except Exception:  # noqa: BLE001
                log(f"tool file {f} failed to load:\n{traceback.format_exc()}")
    log(f"tools: {', '.join(sorted(TOOLS))}")


# ---------------------------------------------------------------------------------------------- other devices
# A node is the same service running on another device (laptop, phone) in node role: it has no LLM, it just
# offers that device's tools over HTTP. The hub lists them in config.json under "nodes" and mirrors each
# node tool as a local tool named "<node>_<tool>", so the model can act on any of the user's devices.

NODES: dict[str, dict] = {}  # name -> {"url", "token", "label", "online", "tools": [names]}


def save_config(update: dict) -> None:
    cfg = {**config(), **update}
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    # his own eyes only: this holds the keys of his other devices, and the folder holds names and his profile
    os.chmod(CONFIG_DIR, 0o700)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(cfg, indent=2) + "\n")
    os.replace(tmp, CONFIG_FILE)


def keep_private() -> None:
    """Settings made before save_config took care of this, or carried over from elsewhere, may be readable by other
    accounts on this Mac. They hold the keys of his other devices, his profile and names: closed at every start."""
    for path, mode in [(CONFIG_DIR, 0o700)] + [(f, 0o600) for f in CONFIG_DIR.glob("*") if f.is_file()]:
        try:
            now = path.stat().st_mode & 0o777
            if now & 0o077:
                os.chmod(path, now & mode)
        except OSError:
            continue


def node_request(node: dict, path: str, body: dict | None = None, timeout: int = 60):
    req = urllib.request.Request(node["url"].rstrip("/") + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {node.get('token', '')}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def refresh_nodes() -> None:
    """Fetch every configured node's tool list and mirror it locally; drop the tools of nodes that are offline."""
    for cfg in config().get("nodes") or []:
        name = cfg["name"]
        node = NODES.setdefault(name, {"online": False, "tools": []})
        node.update(url=cfg["url"], token=cfg.get("token", ""), label=cfg.get("label") or name)
        try:
            remote = node_request(node, "/tools", timeout=6)
        except Exception:  # noqa: BLE001
            if node["online"]:
                log(f"node {name}: offline")
            for t in node["tools"]:
                TOOLS.pop(t, None)
            node.update(online=False, tools=[])
            continue
        names = []
        for t in remote:
            local = f"{name}_{t['name']}"
            group = t["group"] if t["group"] in SHARED_GROUPS else name

            def call(_node=node, _tool=t["name"], **args) -> str:
                return str(node_request(_node, "/tool", {"name": _tool, "args": args}).get("result", ""))

            TOOLS[local] = Tool(local, group, f"[On {node['label']}] {t['description']}", t.get("params") or {},
                                t.get("required") or [], call, bool(t.get("action")))
            names.append(local)
        for t in set(node["tools"]) - set(names):
            TOOLS.pop(t, None)
        if not node["online"]:
            log(f"node {name}: online with {len(names)} tools")
        node.update(online=True, tools=names)
    for gone in set(NODES) - {c["name"] for c in config().get("nodes") or []}:
        for t in NODES.pop(gone)["tools"]:
            TOOLS.pop(t, None)


def devices_note(device: str | None) -> str:
    """Tells the model which devices exist and which one the user is on."""
    lines = ["Devices you can act on: mac_* tools act on his MacBook (where you run)."]
    lines += [f"{n}_* tools act on {d['label']}." for n, d in NODES.items() if d["online"]]
    off = [d["label"] for d in NODES.values() if not d["online"]]
    if off:
        lines.append(f"Currently unreachable: {', '.join(off)}.")
    here = "his MacBook" if not device or device == "mac" else NODES.get(device, {}).get("label", device)
    lines.append(f"He is talking to you from {here}. When he says 'here', or names no device, act on that one; "
                 "use another device's tools when he names it.")
    return " ".join(lines)


def call_tool(name: str, args: dict, limit: int | None = MAX_RESULT_CHARS) -> str:
    t = TOOLS.get(name)
    if not t:
        return f"error: no tool named {name}"
    try:
        out = t.fn(**{k: v for k, v in (args or {}).items() if k in t.params})
    except TypeError as e:
        return f"error: bad arguments for {name}: {e}"
    except Exception as e:  # noqa: BLE001
        if type(e) in (RuntimeError, NotConfigured) or type(e).__name__ == "HandsDown":
            # said on purpose (a permission not granted, nothing by that name on screen): the sentence is the whole story
            log(f"tool {name}: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
        else:
            log(f"tool {name} failed:\n{traceback.format_exc()}")
        return f"error: {e}"
    out = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    return out if limit is None or len(out) <= limit else out[:limit] + "\n…(truncated)"


class NoAnswer(RuntimeError):
    """The model did not answer; the message says why, in words for him. reached: its server was there and said so."""

    def __init__(self, why: str, reached: bool = True) -> None:
        super().__init__(why)
        self.reached = reached


class HungUp(Exception):
    """Whoever asked no longer listens: he stopped the run, or closed the island. Raised by on_event, and no OSError
    on purpose: a model that refuses or cannot be reached is one, and until 2026-12-23 was taken for him stopping."""


def said_by(e: urllib.error.HTTPError) -> str:
    """What a model's server gave as its reason for refusing, in its own words where it has any."""
    try:
        got = json.loads(e.read(20_000)).get("error")
        got = got.get("message") if isinstance(got, dict) else got
    except (OSError, ValueError, AttributeError):
        got = ""
    return f"The model did not answer: {str(got or f'error {e.code}').strip()[:300]}"


def chat(messages: list[dict], tools: list[dict] | None, max_tokens: int, temperature: float = 0.2, timeout: int = 300,
         on_delta: Callable[[str], None] | None = None) -> dict:
    """One LLM turn, as _chat; what keeps the model from answering comes out as NoAnswer."""
    line = Line(getattr(_run_state, "gone", None))
    try:
        return _chat(messages, tools, max_tokens, temperature, getattr(_run_state, "patience", 0) or timeout, on_delta, line)
    except Exception as e:
        if line.cut:
            raise HungUp from e
        if isinstance(e, urllib.error.HTTPError):
            raise NoAnswer(said_by(e)) from e
        if isinstance(e, socket.timeout):  # TimeoutError by another name before Python 3.10
            raise NoAnswer("The model took too long to answer.") from e
        if isinstance(e, (OSError, http.client.HTTPException)):
            raise NoAnswer("The model could not be reached. It may be starting: try again in a moment.", reached=False) from e
        raise
    finally:
        line.done.set()


class Line:
    """The connection to the model's server on this Mac, cut as soon as whoever asked has hung up. (That was noticed only with
    the model's next words. While he speaks, every pause starts a question that the next one replaces, and those went on
    thinking for up to half a minute, on his plan.)"""

    def __init__(self, gone: Callable[[], bool] | None) -> None:
        self.gone, self.cut, self.done, self.sock = gone, False, threading.Event(), None

    def open(self, req: urllib.request.Request, timeout: float):
        if not self.gone or req.type != "http":
            return urllib.request.urlopen(req, timeout=timeout)
        line = self

        class Kept(http.client.HTTPConnection):
            def connect(self) -> None:
                super().connect()
                line.sock = self.sock

        class Handler(urllib.request.HTTPHandler):
            def http_open(self, r):
                return self.do_open(Kept, r)

        threading.Thread(target=self._watch, daemon=True).start()
        return urllib.request.build_opener(Handler).open(req, timeout=timeout)

    def _watch(self) -> None:
        while not self.done.wait(0.1):
            if self.sock is not None and self.gone():
                self.cut = True
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # it has just ended by itself
                return


def _chat(messages: list[dict], tools: list[dict] | None, max_tokens: int, temperature: float = 0.2, timeout: int = 300,
         on_delta: Callable[[str], None] | None = None, line: Line | None = None) -> dict:
    """One LLM turn. With on_delta the reply is streamed and each piece of text is passed on as it is generated."""
    body = {"model": "local", "messages": messages, "max_tokens": max_tokens, "temperature": temperature,
            "chat_template_kwargs": {"enable_thinking": False}}
    if tools:
        body["tools"] = tools
    if on_delta:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
    req = urllib.request.Request((getattr(_run_state, "url", "") or LLM_URL), data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.time()
    with (line or Line(None)).open(req, timeout) as r:
        if not on_delta:
            return json.load(r)["choices"][0]["message"]
        content, calls, first, usage, ended = "", [], None, {}, False
        for raw in r:
            said = raw.decode("utf-8", "replace").strip()
            if not said.startswith("data:"):
                continue
            if said[5:].strip() == "[DONE]":
                ended = True
                continue
            try:
                obj = json.loads(said[5:])
                if obj.get("error"):  # it stopped in the middle, and says why
                    why = obj["error"].get("message") if isinstance(obj["error"], dict) else obj["error"]
                    raise NoAnswer(f"The model stopped answering: {str(why).strip()[:300]}")
                usage = obj.get("usage") or usage
                choice = (obj["choices"] or [{}])[0]
                ended = ended or bool(choice.get("finish_reason"))
                delta = choice.get("delta") or {}
            except (ValueError, KeyError, IndexError, AttributeError):
                continue
            if first is None and (delta.get("content") or delta.get("tool_calls")):
                first = time.time() - t0
            if delta.get("content"):
                content += delta["content"]
                on_delta(delta["content"])
            calls += delta.get("tool_calls") or []
        if not ended:
            raise NoAnswer("The model stopped in the middle of its answer.")
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        STATS.update(ttft=round((first or 0) * 1000), prompt=usage.get("prompt_tokens"), cached=cached, out=usage.get("completion_tokens"))
        return {"content": content, "tool_calls": calls}


TYPES = re.compile(r"^(\s*>?\s*(?:type|write)\s*:?\s)(.*)$", re.I | re.S)


def unsaid(step: str) -> str:
    """A step as the log keeps it: of what is typed (a password, a card number) only how long it was."""
    return TYPES.sub(lambda m: f"{m.group(1)}[{len(m.group(2))} characters]", step)


def asked_for(prompt: str) -> str:
    """His question as the log keeps it."""
    if re.search(r"\b(?:pass(?:word|code|phrase)|pin|cvv|otp|card number)\b|كلمة (?:ال)?(?:سر|مرور)", prompt, re.I):
        return f"[{len(prompt)} characters about a password or a card]"
    return unsaid(prompt)


def unsaid_args(args: dict) -> dict:
    """The same for a tool's arguments."""
    do = args.get("do")
    out = {k: f"[{len(v)} characters]" if k == "text" and isinstance(v, str) else v for k, v in args.items()}
    if isinstance(do, (list, str)):
        out["do"] = [unsaid(str(s)) for s in ([do] if isinstance(do, str) else do)]
    return out


class Stopped(Exception):
    """A run nobody waits for has made way for something else."""


DRAWING_ON = ("(These are being drawn. Go straight on with the next five or six shapes. Once all he asked for is there, reply with one short line "
              "for him instead; you are then shown the canvas.)")
ONE_SHAPE_ONLY = re.compile(r"is not on the drawing area|needs (?:a position|at least two|two opposite)|has no tool called")  # the others can still be drawn
REFUSED = "This action was not allowed: the answer was no."  # what the model is told when he presses Don't Allow
STATS: dict = {}  # timing of the last streamed LLM turn, for the log
QUESTION = re.compile(r"\?|\b(tell me|what|how many|how much|which|who|whose|when|where|why|is there|are there|does|do i|"
                      r"read|list|summar|explain|describe|check|find out|count)\b", re.I)


class ActionLines:
    """The island's fast path. The model writes what to do as plain lines starting with ">" ("> click Documents"),
    and each one is carried out the moment its line is complete, while the model is still writing the next.
    Writing a tool call instead costs about 40 tokens (0.4 s) before anything can start. Text on other lines is
    the reply to him and is passed on as it is written."""

    def __init__(self, do: Callable[[str], str], say: Callable[[str], None], hold_text: bool, unseen: Callable[[], bool] = lambda: False):
        self.do, self.say, self.hold_text, self.unseen = do, say, hold_text, unseen
        self.mode = "start"          # start of a line | action | text
        self.line = ""
        self.steps: list[tuple[str, str]] = []   # (step, result)
        self.failed = False
        self.text = ""

    def feed(self, chunk: str) -> None:
        for ch in chunk:
            if self.mode == "start":
                if ch in " \t\r\n`":
                    if ch == "\n" and self.text:
                        self._text(ch)
                    continue
                self.mode = "action" if ch == ">" else "text"
                if self.mode == "text":
                    self._text(ch)
            elif ch == "\n":
                if self.mode == "action":
                    self._run()
                else:
                    self._text(ch)
                self.mode, self.line = "start", ""
            elif self.mode == "action":
                self.line += ch
            else:
                self._text(ch)

    def end(self) -> None:
        if self.mode == "action":
            self._run()
        self.mode, self.line = "start", ""

    def _text(self, ch: str) -> None:
        self.text += ch
        hold = self.hold_text() if callable(self.hold_text) else self.hold_text
        if not ((self.steps or self.unseen()) and hold) and not self.failed:
            self.say(ch)

    VERBS = {"click", "doubleclick", "double-click", "rightclick", "right-click", "tap", "type", "write", "key", "press",
             "hotkey", "scroll", "open", "launch", "switch", "go", "goto", "visit", "browse", "menu", "wait",
             "drag", "draw", "hover", "point", "circle", "box", "arrow", "note", "trace", "clear", "tripleclick", "triple-click", "shiftclick", "shift-click", "cmdclick",
             "cmd-click", "commandclick", "command-click", "optclick", "opt-click", "optionclick", "option-click",
             "altclick", "alt-click", "ctrlclick", "ctrl-click", "controlclick", "control-click"}

    def _run(self) -> None:
        step = self.line.strip().strip("`").strip()
        if not step:
            return
        if step.split()[0].lower().rstrip(":") not in self.VERBS:  # a quoted line in an answer, not an action
            for ch in ">" + self.line + "\n":
                self._text(ch)
            return
        if self.failed:
            self.steps.append((step, "not run: an earlier step failed"))
            return
        result = self.do(step)
        self.steps.append((step, result))
        self.failed = result.startswith(("error", REFUSED))


class Ahead:
    """Shapes on a drawing area (tools/gui.py: "draw ..."), drawn in their order while the model already writes the next ones.
    A shape takes about as long to draw as to write, and until 2026-12-26 each waited for the other."""

    def __init__(self) -> None:
        self.todo: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self.closed = False
        self.ended: BaseException | None = None  # he stopped it, in the middle of a shape
        self.broken = ""    # why no further shape can be drawn (another app is in front, ...)
        self.unseen = 0     # shapes the model has not been shown yet
        self.bad: list[str] = []  # those of them that could not be drawn, with the reason

    def add(self, draw: Callable[[], None]) -> None:
        if self.ended:
            raise self.ended
        if not self.thread:
            self.thread = threading.Thread(target=self._work, args=(dict(_run_state.__dict__),), daemon=True)
            self.thread.start()
        self.unseen += 1
        self.todo.put(draw)

    def _work(self, state: dict) -> None:
        _run_state.__dict__.update(state)  # whose request this is
        while True:
            draw = self.todo.get()
            try:
                if draw is None:
                    return
                if not self.ended:
                    draw()
            except BaseException as e:  # noqa: BLE001  raised where the run itself goes on
                self.ended = e
            finally:
                self.todo.task_done()

    def wait(self) -> None:
        self.todo.join()
        if self.ended:
            raise self.ended

    def seen(self) -> list[str]:
        """The model is told now what has become of them. -> those that could not be drawn"""
        bad, self.unseen, self.bad, self.broken = self.bad, 0, [], ""
        return bad

    def close(self) -> None:
        self.ended = self.ended or Stopped()  # the run is over: what is still waiting is not drawn any more
        if self.thread:
            self.todo.put(None)
            self.thread.join(5)  # the shape in hand is finished, or its last word would come after the end of the reply
        self.closed = True


# Words that mean a mark on the screen was asked for, and words in a reply that announce more work instead of reporting it done
MARK_ASKED = re.compile(r"\b(box|circle|ring|arrow|highlight|underline|mark|draw|point (at|to|out)|show me (where|how))\b", re.I)
GOING_ON = re.compile(r"\b(first\b|let me\b|I'll\b|I will\b|I'm going to\b|so I'm\b|next,? I\b|and then I\b)", re.I)

NOTICE: dict = {"emit": None}  # where a tool can tell him something while it is still running (set by run)


def notice(text: str) -> None:
    emit = NOTICE.get("emit")
    if emit:
        try:
            emit({"notice": text})
        except Exception:  # noqa: BLE001  he closed the island
            pass


def working(text: str) -> None:
    """What a tool that takes a while is doing right now: shown on its step, where a notice is shown as a trouble."""
    emit = NOTICE.get("emit")
    if emit:
        try:
            emit({"working": text})
        except Exception:  # noqa: BLE001  he closed the island
            pass


def user_profile() -> str:
    try:
        return (CONFIG_DIR / "copilot-context.md").read_text().strip()
    except OSError:
        return ""


def remembered() -> str:
    """What he has asked Righthand to remember (agent/memory.py), as a part of the instructions; empty when nothing is."""
    if ROLE != "hub":
        return ""
    import memory
    kept = memory.for_prompt()
    return f"\n\nWhat {owner()} has asked you to remember:\n{kept}" if kept else ""


ASSISTANT_PROMPT = """You are Righthand, {owner}'s private assistant running entirely on his Mac. It is {now}.

Use your tools whenever they would give a better answer than guessing: look things up instead of assuming, and \
do what he asks instead of describing how. Never invent issue numbers, statuses, file names or results. After \
acting, say what you did in one short sentence. Answer briefly and directly, in plain text without markdown \
tables, in the language he used.

{devices}

About {owner}:
{profile}"""


IMAGE_MARK = re.compile(r"\n?\[\[image:(.+?)\]\]")


def own_picture(path: str) -> bytes | None:
    """A screenshot that Righthand took itself (tools/gui.py), or None. The mark that names it travels in the text of an
    answer, and that text may come from a page, a mail or a note: written there, it must not get any other file read."""
    p = Path(path)
    try:
        if p.resolve().parent != (Path(tempfile.gettempdir()) / "righthand-screen").resolve():
            return None
        data = p.read_bytes()
    except (OSError, ValueError):
        return None
    return data if data.startswith((b"\xff\xd8", b"\x89PNG")) else None


def image_message(path: str) -> dict | None:
    """A user message carrying a screenshot a tool took (the model reads images)."""
    picture = own_picture(path)
    if picture is None:
        return None
    data = base64.b64encode(picture).decode()
    return {"role": "user", "content": [{"type": "text", "text": "The screenshot:"},
                                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}]}


def drop_old_images(messages: list[dict]) -> None:
    """Keep only the newest screenshot in the conversation: old ones are stale and large."""
    for m in messages:
        if isinstance(m.get("content"), list):
            text = "\n".join(p.get("text", "") for p in m["content"] if p.get("type") == "text" and p.get("text") != "The screenshot:")
            m["content"] = (text + "\n" if text else "") + "(a screenshot was here; it is no longer current)"


SCREEN_PROMPT = """

He summoned you from the notch while working in another app. The first message describes what is on his screen \
right now (the app and window in front, its controls and texts by name, sometimes a screenshot); then comes what \
he asks. Use the screen to understand "this", "here", "it". When he asks you to write, rewrite, translate, reply \
or fix text, answer with ONLY the finished text, no preamble and no quotes, so it can be inserted into his app.

Be fast: he is waiting. Use as few tool calls as possible and never narrate before acting.

Doing things on the Mac: write action lines. Each is a line of its own that starts with ">" and is carried \
out the instant you finish writing it:
> open Notes
> open ~/Downloads        (a folder or file, by its path)
> click Documents
> doubleclick Report        (in Finder, a file or folder in the window opens with this; those in its sidebar with a click)
> click Search Wikipedia
> type hello there
> key return
> key cmd+n        (a new document, window or note; cmd+t a new tab)
> menu File > New
> go wikipedia.org        (opens in a tab of its own: no cmd+t before it)
> scroll down
> drag Report.pdf to Trash        (pick something up and drop it somewhere; also sliders and window edges)
> drag @200,300 to @450,500        (on a drawing area or a picture: press, move, release. More points draw a line through them)
> shift-click Chapter 3        (also cmd-click, option-click, tripleclick)
> hover Share        (rest the pointer on it, for menus and tips that open that way)
> point Share: Click here to send it        (you can draw on his screen, over any app: this puts a ring round Share with your words beside it)
> box Total: This is the amount due        (a box around it; also 'box @120,300 to @480,420: words' for an area without a name)
> arrow Save to Share: First save, then share        (an arrow from one thing to another)
> note Subject: Keep it under ten words        (words beside it, no ring)
> trace @200,300 @260,340 @320,300        (a freehand line through positions on the screen)
> clear        (takes your marks away; they also go when he clicks the marked thing or leaves the app)
Draw when he asks to be shown where something is or how to do something by hand, when he asks which of several \
things match (mark each one), or when he asks you to draw or highlight. Several marks in one reply are fine; number \
your words ("1. ...", "2. ...") for steps in order. Marking changes nothing in the app.
A whole reply to "open my Documents folder" is these two lines and nothing else:
> click Documents
Opened Documents.
Name what to click by the words written on it and nothing more ("> click Documents", not "> click Documents in \
the sidebar"), or describe it in two or three words if it has no words on it; Righthand finds it. Click a field by \
its name before typing into it. Write the lines you are sure of at once, with nothing before them; only use \
names you were shown or that he gave you, never guess at controls, and never change settings he did not ask \
about. Then: \
if the lines complete what he asked, ALWAYS end the same reply with one very short line for him without ">" \
("Opened Documents."); that finishes the job at once. If he asked a question, or you need to see what happened before going on, write ONLY the \
fewest action lines that bring it on screen and stop: you will then be shown what is in front, and you answer \
or continue from that. If what you are shown is not what you expected, do something different; never repeat \
the same lines. Use skill_* and the \
other tools when one does the job directly (notes, reminders, calendar, browser tabs, GitHub, meetings). \
gui_read gives the full text of the window or web page and gui_look a screenshot, when the description is not \
enough. Do not send, post, buy, delete or submit anything unless he asked for exactly that.

When he asks to open or show something, open it on screen; reading it to yourself is not opening it. Do every \
part of what he asked, in order. Do not search for the same thing twice. If you do not know what a name refers \
to, ask one short question instead of trying things.

Be strictly truthful. What you are shown after your actions ("[Now] ...") states which app and window are in \
front, what the focused field contains, and the names new on screen (gui_read lists them all): rely on that, and quote it exactly when he asks what something says. A result starting with "error" means \
that step did NOT happen: never report it as done; say plainly what did not work and why."""


def system_prompt(device: str | None = None, screen: bool = False) -> str:
    """The assistant's instructions. For the island (screen=True) they hold only the date, not the time, so the
    model server can reuse its reading of them (and of the tool list) from one request to the next."""
    now = time.strftime("%A %d %B %Y") if screen else time.strftime("%A %d %B %Y, %H:%M")
    # which other devices are reachable changes from minute to minute: for the island that goes with the question
    devices = "mac_* and ui tools act on his MacBook, where you run. Other devices, if any, are listed with his message." \
        if screen else devices_note(device)
    s = by_name(ASSISTANT_PROMPT).format(now=now, devices=by_name(devices), owner=owner(),
                                         profile=(user_profile() or "(no profile yet)") + remembered())
    if os.environ.get("RIGHTHAND_LLM_CLOUD_URL") or (screen and ASSISTANT_LLM_URL):
        s = s.replace(by_name("private assistant running entirely on his Mac"), by_name("assistant on his Mac"), 1)  # it would not be true
    return s + by_name(SCREEN_PROMPT) if screen else s


def offered(groups: list[str] | None, actions: bool, only: list[str] | None = None) -> list[Tool]:
    """Tools a run may use: by group, or an explicit list of names (`only`). The "internal" group is for
    services, never for the model."""
    ok = [t for t in TOOLS.values() if t.group != "internal" and (groups is None or t.group in groups)
          and (only is None or t.name in only) and (actions or not t.action)
          and not ((t.group == "find" or t.name.startswith("storage_")) and getattr(_run_state, "remote", False))]
    # (his texts are searched, and his disks measured and cleared, from this Mac only)
    # Other devices' tools come and go with those devices. Listed last, their coming and going leaves the model
    # server's reading of everything before them (instructions, this Mac's tools) reusable.
    remote = {name for d in NODES.values() for name in d["tools"]}
    return [t for t in ok if t.name not in remote] + sorted((t for t in ok if t.name in remote), key=lambda t: t.name)


def prewarm(system: str, groups: list[str] | None = None, actions: bool = False, only: list[str] | None = None,
            screen: bool = False, device: str | None = None, observation: str | None = None, here: bool = False) -> int:
    """Have the LLM read a system prompt (and its tools) now, so the next run with the same ones answers at once.
    With observation (what is on screen as the island opens) the model reads that too, ahead of the question.

    The model server reuses its reading of a prompt only when the next prompt continues it exactly. So the one
    token generated here is kept (ACK) and run() puts it back as an assistant message after the observation:
    the question then extends this very prompt and only the question itself is new (first token in about
    0.2 s instead of 0.35 s).

    here: the model on this Mac, also where another one answers on the island (it gets the easy orders first, quick.py)."""
    t0 = time.time()
    _run_state.url = ""
    cloud = bool(os.environ.get("RIGHTHAND_LLM_CLOUD_URL"))
    paid = (ASSISTANT_LLM_URL or LLM_CLOUD_URL) if screen and not here else ""
    if cloud and not re.match(r"http://(127\.0\.0\.1|localhost)[:/]", paid):
        return 0  # nothing to warm on someone else's server, and every token there is paid for
    system = system or system_prompt(device, screen)
    first = screen_message(observation) if observation else {"role": "user", "content": "."}
    avail = offered(groups, actions, only)
    if screen and not only and actions and "ui_step" in TOOLS:
        avail = [t for t in avail if t.name not in ISLAND_HIDDEN and t.group != "mcpfs"]  # as run() offers them (no service named yet)
    if paid:
        # Nothing is asked and nothing paid for: the adapter on this Mac has the tool started that will answer, with these
        # instructions and tools. (It took about a second, and began only when he had asked.)
        if re.match(r"http://(127\.0\.0\.1|localhost)[:/]", paid):
            try:
                body = json.dumps({"messages": [{"role": "system", "content": system}], "tools": [t.schema() for t in avail]}).encode()
                urllib.request.urlopen(urllib.request.Request(paid.split("/v1")[0] + "/warm", data=body, headers={"Content-Type": "application/json"}), timeout=5).close()
            except OSError:
                pass  # an adapter that knows nothing of it, or none
        return round((time.time() - t0) * 1000)
    msg = chat([{"role": "system", "content": system}, first], [t.schema() for t in avail], max_tokens=1, temperature=0)
    ACK.clear()
    if observation and (msg.get("content") or "").strip() and not msg.get("tool_calls"):
        ACK.update(observation=observation, text=msg["content"], system=system)
    return round((time.time() - t0) * 1000)


# On the island an action line does these jobs at once ("> open Notes", "> go wikipedia.org"); offered as tools too,
# the model sometimes picks the tool, which costs a whole tool call (about 0.4 s) before anything starts.
def other_service_named(prompt: str) -> bool:
    """Does he name a service connected through the MCP mount (WhatsApp, ...) in what he asks?"""
    try:
        names = [n for n in json.loads((CONFIG_DIR / "mcpfs.json").read_text()).get("servers", {}) if n != "righthand"]
    except (OSError, ValueError, AttributeError):
        names = []
    return any(re.search(rf"\b{re.escape(n)}\b", prompt, re.I) for n in names) or bool(re.search(r"\bmcp\b", prompt, re.I))


ISLAND_HIDDEN = {"ui", "mac_open_app", "mac_open_url", "skill_browser_open_in_new_tab", "skill_finder_reveal", "gui_see"}
ACK: dict = {}  # the observation last pre-read by the model, and the token it answered with


def screen_message(observation: str) -> dict:
    """The first user message of an island run: what is on his screen (text, plus a screenshot if one was taken).
    Built the same way at prewarm and at ask time, so the model's reading of it can be reused."""
    shots = IMAGE_MARK.findall(observation)
    text = "On the screen right now:\n" + IMAGE_MARK.sub("", observation).strip()
    img = image_message(shots[-1]) if shots else None
    return {"role": "user", "content": [{"type": "text", "text": text}, img["content"][1]] if img else text}


def run(prompt: str, **kw) -> dict:
    """Run the tool loop: see _run."""
    ahead = Ahead()
    own = not getattr(_run_state, "began", 0)  # when this request began: the service says so, before anything is looked at
    if own:
        _run_state.began = time.time()
    try:
        return _run(prompt, ahead, **kw)
    finally:
        ahead.close()
        if ahead.thread and "gui_drawn" in TOOLS:
            call_tool("gui_drawn", {})  # also when he has stopped it: what was drawn can still be taken back
        if own:
            _run_state.began = 0


def _run(prompt: str, ahead: Ahead, *, context: str = "", system: str | None = None, groups: list[str] | None = None,
        actions: bool = False, max_steps: int = 6, max_tokens: int = 700, temperature: float = 0.2,
        on_event: Callable[[dict], None] | None = None, only: list[str] | None = None,
        history: list[dict] | None = None, device: str | None = None,
        confirm: Callable[[str, dict], bool] | None = None, screen: bool = False,
        observation: str | None = None, url: str = "", stop: Callable[[], bool] | None = None) -> dict:
    """Run the tool loop. Returns {"answer", "steps": [{"tool","args","result"}], "ms"}.

    With on_event the run is streamed: {"delta": text} as the answer is written, {"tool": name, "args": {...}}
    just before a tool runs.
    With confirm, every action=True tool waits for confirm(name, args) to return True before it runs; a refusal
    is reported to the model as the tool's result.
    """
    t0 = time.time()
    # the island's own requests go to the assistant's model when one is set; every other caller gets the local one, or the
    # one it names (url: a routine for which the paid model was chosen, agent/routines.py)
    _run_state.url = url or (ASSISTANT_LLM_URL if (screen and not system and ASSISTANT_LLM_URL) else "")
    if on_event:
        tell, one = on_event, threading.Lock()

        def on_event(e: dict) -> None:  # shapes are drawn by a thread of their own
            with one:
                if not ahead.closed:
                    tell(e)
    NOTICE["emit"] = on_event
    log(f"ask: {asked_for(prompt)[:300]!r}" + (" (with the screen)" if observation else ""))
    avail = offered(groups, actions, only)
    lines = screen and not system and actions and "ui_step" in TOOLS  # the island acts through streamed action lines
    if lines:
        avail = [t for t in avail if t.name not in ISLAND_HIDDEN]
        if not other_service_named(prompt):
            # A request about an app on screen ("go to the project chat") once went to WhatsApp instead and listed
            # his chats: other services' tools come in only when he names the service.
            avail = [t for t in avail if t.group != "mcpfs"]
    asks = bool(QUESTION.search(prompt))
    schemas = [t.schema() for t in avail]
    allowed = {t.name for t in avail}
    sys_prompt = system or system_prompt(device, screen)
    if screen and not system:
        online = ", ".join(f"{d['label']} ({n}_* tools)" for n, d in NODES.items() if d["online"])
        context = f"(It is {time.strftime('%H:%M')}.{' Also reachable: ' + online + '.' if online else ''})\n{context}".strip()
    # history: earlier turns of this conversation ([{"role": "user"|"assistant", "content"}]) so follow-ups make sense
    past = [{"role": h["role"], "content": str(h.get("content", ""))} for h in (history or [])
            if h.get("role") in ("user", "assistant") and h.get("content")]
    ask = f"{context}\n\n{prompt}".strip() if context else prompt
    if lines and observation and "gui_hint" in TOOLS:
        ask = f"{ask}\n\n{call_tool('gui_hint', {'prompt': prompt})}".strip()
    # what is on his screen goes first, in a message of its own that /prewarm has already had the model read
    seen = [screen_message(observation)] if observation and not past else []
    here = (_run_state.url or LLM_URL) == LLM_URL
    if seen and here and ACK.get("observation") == observation and ACK.get("system") == sys_prompt:
        seen.append({"role": "assistant", "content": ACK["text"]})  # continue the pre-read prompt exactly
    # a follow-up (or a change of course while it was working) starts from what is on screen now, after the earlier turns
    again = [screen_message(observation)] if observation and past else []
    messages = [{"role": "system", "content": sys_prompt}, *seen, *past, *again, {"role": "user", "content": ask}]
    steps: list[dict] = []
    images: list[str] = []
    calls_seen: dict[str, int] = {}
    acted = 0  # actions so far in this request: looking again after one is a new question, not a repeat
    typed_before: set[str] = set()  # action lines of the previous turn (typing the same text twice is always a mistake)
    repeats: dict[str, int] = {}
    stuck = 0  # rounds running in which every call was one it had already made
    repeats_total = 0          # calls refused as repeats in this request
    per_tool: dict[str, int] = {}  # how often each looking-up tool has been called in this request
    wants_mark = bool(MARK_ASKED.search(prompt))  # he asked for something to be marked on screen
    marked = nudged = False
    failed: list[dict] = []  # tool calls that did not work: shown to him as they are, whatever the model says
    answer = ""
    for step in range(max_steps + 1):
        if stop and stop():
            raise Stopped
        last = step == max_steps or stuck >= 2  # going round in circles: no more tools, say where things stand
        if last:  # out of tool budget: make it answer with what it has
            messages.append({"role": "user", "content": "Stop using tools now and give your final answer."})
        t1 = time.time()
        actor = None
        if lines and on_event and not last:
            drawn: list[dict] = []  # by this reply

            def draw(step_text: str, did: dict) -> None:
                if ahead.broken:
                    did["result"] = "not drawn: the one before it could not be"
                    ahead.bad.append(f"{step_text}: {did['result']}")
                    return
                on_event({"tool": "ui", "args": did["args"]})
                t2 = time.time()
                did["result"] = r = call_tool("ui_step", {"step": step_text})
                log(f"> {unsaid(step_text)} -> {r[:120]!r} in {round((time.time() - t2) * 1000)} ms (at {round((time.time() - t0) * 1000)} ms)")
                why = ""
                if r.startswith("error"):
                    why = f"{step_text}: {r.removeprefix('error: ')[:260]}"
                    failed.append({"tool": "ui", "error": why})
                    ahead.bad.append(why)
                    if not ONE_SHAPE_ONLY.search(r):
                        ahead.broken = r
                on_event({"result": {"tool": "ui", "ok": not why, "error": why}})

            def do(step_text: str) -> str:
                nonlocal acted
                refused = False
                # (where he is asked before every step, nothing is done behind the question)
                if not url and not getattr(confirm, "every", False) and "gui_shape" in TOOLS and call_tool("gui_shape", {"step": step_text}) == "yes":
                    if ahead.broken:
                        return ahead.broken
                    refused = bool(confirm) and not confirm("ui", {"do": [step_text]})
                    if not refused:
                        did = {"tool": "ui", "args": {"do": [step_text]}, "result": ""}
                        steps.append(did)
                        drawn.append(did)
                        acted += 1
                        ahead.add(lambda: draw(step_text, did))
                        return "being drawn"
                ahead.wait()
                if ahead.broken:  # what comes next was meant for the drawing: "cmd+a, delete" once went on to another app
                    return ahead.broken
                on_event({"tool": "ui", "args": {"do": [step_text]}})
                verb = step_text.split()[0].lower().rstrip(":")
                if repeats.get(step_text, 0) >= 2 and ("@" in step_text or verb in ("point", "hover")):  # the same spot a third time
                    r = ("error: you have done exactly this in your last two turns and it did not get you further. Do "
                         "something different (gui_look shows the screen), or say what you could not do.")
                elif step_text.lower().startswith(("type ", "write ")) and step_text in typed_before:
                    r = ("error: you typed exactly this in your last turn. Typing it again would duplicate it: read what "
                         "the field contains now and continue from there.")
                elif refused or (confirm and not confirm("ui", {"do": [step_text]})):
                    r = REFUSED
                else:
                    t2 = time.time()
                    r = call_tool("ui_step", {"step": step_text})
                    acted += 1
                    log(f"> {unsaid(step_text)} -> {r[:120]!r} in {round((time.time() - t2) * 1000)} ms (at {round((time.time() - t1) * 1000)} ms of the round)")
                ok = not r.startswith(("error", REFUSED))
                if not ok:
                    failed.append({"tool": "ui", "error": f"{step_text}: {r.removeprefix('error: ')[:260]}"})
                on_event({"result": {"tool": "ui", "ok": ok, "error": "" if ok else failed[-1]["error"]}})
                steps.append({"tool": "ui", "args": {"do": [step_text]}, "result": r})
                return r
            # what it says after its lines is a guess until it has seen the result, when he asked a question or
            # when it drew something (a drawing can only be checked by looking at it)
            drew = lambda: bool(call_tool("gui_drew", {})) if "gui_drew" in TOOLS else False  # noqa: E731
            actor = ActionLines(do, lambda d: on_event({"delta": d}), hold_text=lambda: asks or ahead.unseen or drew(), unseen=lambda: bool(ahead.unseen))
        msg = chat(messages, None if last else schemas, max_tokens, temperature,
                   on_delta=(actor.feed if actor else (lambda d: on_event({"delta": d}))) if on_event else None)
        if actor:
            actor.end()
        log(f"llm round {step + 1}: {round((time.time() - t1) * 1000)} ms" + (
            f" (first token {STATS.get('ttft')} ms; read {STATS.get('prompt')} tokens, {STATS.get('cached')} cached; wrote {STATS.get('out')})"
            if on_event else ""))
        calls = msg.get("tool_calls") or []
        answer = re.sub(r"<think>.*?</think>", "", msg.get("content") or "", flags=re.S).strip()
        if actor:
            typed_before = {st for st, _ in actor.steps}
            repeats = {st: repeats.get(st, 0) + 1 for st in typed_before}  # how many turns running each line has been written
        if ahead.unseen and not calls:
            wrote = "\n".join(f"> {st}" for st, _ in actor.steps) if actor else ""
            if actor and actor.steps and actor.steps[-1][1] == "being drawn" and not actor.failed and not actor.text.strip():
                # the next ones can be written meanwhile. (Their places are known: a picture of these is not needed for that.)
                messages += [{"role": "assistant", "content": wrote}, {"role": "user", "content": DRAWING_ON}]
                continue
            ahead.wait()  # it says that this is all: now it is shown what has become of it
            seen_now = call_tool("ui_after", {"brief": not asks}, limit=None)
            shots = IMAGE_MARK.findall(seen_now)
            bad = ahead.seen() + [f"{st}: {r}" for st, r in (actor.steps if actor else []) if r.startswith(("error", "not run", REFUSED))]
            body = IMAGE_MARK.sub("", seen_now).strip() + ("\nNot drawn:\n" + "\n".join(f"> {b}" for b in bad) if bad else "")
            messages.append({"role": "assistant", "content": wrote or answer or "Done."})
            drop_old_images(messages) if shots else None
            img = image_message(shots[-1]) if shots else None
            messages.append({"role": "user", "content": [{"type": "text", "text": body}, img["content"][1]] if img else body})
            if not last:
                answer = ""
                continue
        if actor and actor.steps:
            answer = actor.text.strip()
            if not calls:
                marked = marked or any(st.split()[0].lower().rstrip(":") in ("point", "circle", "box", "arrow", "note", "trace")
                                       and not r.startswith("error") for st, r in actor.steps)
                unfinished = (wants_mark and not marked) or bool(GOING_ON.search(answer))
                if unfinished and not nudged and not actor.failed:
                    nudged = True  # once: its lines prepared the screen, and its words say (or the request shows) there is more
                    answer = ""
                elif answer and not actor.failed and not asks and not drew():
                    break  # the lines did the job and it has told him so: no further round
                if not actor.failed and all(st.split()[0].lower().rstrip(":") in ("point", "circle", "box", "arrow", "note", "trace", "clear")
                                            for st, _ in actor.steps):
                    # it only marked things on his screen: nothing changed that it would need to see
                    answer = answer or "I've marked it on your screen."
                    break
                # otherwise show it what happened and let it answer or continue. Only its action lines are kept:
                # an answer it wrote before seeing the result is a guess, and left in place it repeats it.
                messages.append({"role": "assistant", "content": "\n".join(f"> {st}" for st, _ in actor.steps)})
                seen_now = "" if actor.failed else call_tool("ui_after", {"brief": not asks}, limit=None)
                shots = IMAGE_MARK.findall(seen_now)
                if actor.failed:  # say which step failed and why; when all went through, what is in front says it all
                    happened = "\n".join(f"> {st}: {r}" for st, r in actor.steps)
                    body = f"[What happened]\n{happened}"
                else:
                    # every word of this costs the model about 2.5 ms before it can act (measured in the model
                    # server, 2026-12-19): only the facts, no wrapping
                    body = f"[Now] {IMAGE_MARK.sub('', seen_now).removeprefix('In front: ')}".strip()
                drop_old_images(messages) if shots else None
                img = image_message(shots[-1]) if shots else None
                messages.append({"role": "user", "content": [{"type": "text", "text": body}, img["content"][1]] if img else body})
                answer = ""
                continue
        if not calls:
            break
        if ahead.unseen:
            ahead.wait()
            ahead.seen()
            done = iter(drawn if actor else [])
            if actor:
                actor.steps = [(st, next(done)["result"] if r == "being drawn" else r) for st, r in actor.steps]
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        round_ok, say = True, None
        repeated = 0
        for c in calls:
            fn = c.get("function", {})
            name = fn.get("name", "")
            try:
                args = fn.get("arguments") or {}
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                args = {}
            if actor and name in ActionLines.VERBS and name not in allowed and isinstance(args, dict) and len(args) == 1:
                # an action line written as if it were a tool, doubleclick({"Beta": ""}): what is meant is plain
                word, value = next(iter(args.items()))
                result = do(f"{name} {value if isinstance(value, str) and value else word}")
                if not result.startswith(("error", REFUSED)):
                    result += "\n" + IMAGE_MARK.sub("", call_tool("ui_after", {"brief": not asks}, limit=None))
                else:
                    round_ok = False
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""), "name": name, "content": result})
                continue
            if on_event:
                on_event({"tool": name, "args": args})
            key = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
            if name in TOOLS and not TOOLS[name].action:
                # A tool that only looks or reads may be asked the same thing again once something has been done:
                # the screen is different then. (Without this the second gui_look of a request was always refused,
                # and the model reported from a picture taken before its own clicks. Found on a second Mac.)
                key += f"@{acted}"
            calls_seen[key] = calls_seen.get(key, 0) + 1
            if name in TOOLS and not TOOLS[name].action:
                per_tool[name] = per_tool.get(name, 0) + 1
            if name not in allowed:
                result = f"error: tool {name} is not available here"
            elif per_tool.get(name, 0) > 5 and name in ("mac_find_files", "mcpfs_search", "notes_search", "github_search", "github_code_search", "web_lookup"):
                # the sixth search in one request: searching again with other words is not getting anywhere
                result = (f"error: you have searched with {name} five times in this request. Stop searching: act on "
                          "what is on screen, or say what you could not find.")
                repeated += 1
                repeats_total += 1
            elif calls_seen[key] > 1 and not TOOLS[name].action and name.startswith("gui_"):
                # a second look with nothing done in between: not a failure to show him, just nothing new to see
                result = ("Nothing on screen has changed since you last looked: use what you were shown then, and "
                          "act on it or answer.")
                repeated += 1
            elif calls_seen[key] > 2 or (calls_seen[key] > 1 and not TOOLS[name].action):
                result = ("error: you already ran exactly this and the result will not change. Use the result you have, "
                          "try something different, or say what you could not find.")
                repeated += 1
                repeats_total += 1
            elif confirm and TOOLS[name].action and not confirm(name, args):
                result = REFUSED + " Do not retry it. Say in a few words that you left it alone."
            else:
                t1 = time.time()
                result = call_tool(name, args)
                acted += 1 if TOOLS[name].action else 0
            log(f"tool {name}({json.dumps(unsaid_args(args), ensure_ascii=False)[:200]}) -> {len(result)} chars in {round((time.time() - t1) * 1000)} ms")
            if (lines and name in TOOLS and TOOLS[name].action and TOOLS[name].group in ("skills", "mac")
                    and not result.startswith(("error", REFUSED))):
                # what a skill reports and what is now in front can differ: show the model the facts
                result += "\n" + call_tool("ui_after", {"settle": 0.4}, limit=None)
            shots = IMAGE_MARK.findall(result)
            result = IMAGE_MARK.sub("", result)
            ok = not result.startswith(("error", REFUSED))
            if not ok:
                failed.append({"tool": name, "error": result.removeprefix("error: ").split("\n")[0][:300]})
            if on_event:
                on_event({"result": {"tool": name, "ok": ok, "error": "" if ok else failed[-1]["error"]}})
            steps.append({"tool": name, "args": args, "result": result})
            messages.append({"role": "tool", "tool_call_id": c.get("id", ""), "name": name, "content": result})
            if shots:
                images.append(shots[-1])
            round_ok = round_ok and ok
            say = args.get("say") if ok and name in TOOLS and "say" in TOOLS[name].params else None
        stuck = stuck + 1 if calls and repeated == len(calls) else 0
        if repeats_total >= 4:
            stuck = 2  # it keeps coming back to things it has already asked: stop it
        if actor and actor.steps:
            # Its reply had action lines as well as tool calls. The tools have answered above; it also has to be told
            # what its lines did and what is in front now. (Without this it opened an app with a line, was never told
            # so, and spent 14 rounds searching the disk for the app it had just opened.)
            happened = "\n".join(f"> {st}: {r}" for st, r in actor.steps)
            seen_now = "" if actor.failed else call_tool("ui_after", {"brief": not asks}, limit=None)
            shots = IMAGE_MARK.findall(seen_now)
            body = f"[Your action lines]\n{happened}" + (f"\n[Now] {IMAGE_MARK.sub('', seen_now).removeprefix('In front: ')}" if seen_now else "")
            if shots:
                images.append(shots[-1])
            messages.append({"role": "user", "content": body.strip()})
        if round_ok and isinstance(say, str) and say.strip():
            # the model said these steps finish the job, and every one of them worked: no further round needed
            answer = say.strip()
            if on_event:
                on_event({"delta": answer})
            break
        if images:  # after all tool results of this round, so tool messages stay together
            drop_old_images(messages)
            img = image_message(images[-1])
            if img:
                messages.append(img)
            images.clear()
    log(f"answer ({round((time.time() - t0) * 1000)} ms, {len(steps)} steps, {len(failed)} failed): {answer[:300]!r}")
    return {"answer": answer, "steps": steps, "failed": failed, "ms": round((time.time() - t0) * 1000)}

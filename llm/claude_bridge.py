"""Claude for Ask Righthand: a small local server that speaks OpenAI-style chat completions and answers with Claude.

The assistant (agent/core.py) sends the island's requests here when RIGHTHAND_ASSISTANT_URL points at it; everything
else on the Mac that uses the local model (meeting notes, the copilot, other tools on 127.0.0.1:8750) is untouched.
Requests are translated to the Claude Messages API (official SDK) and the answers are sent back in the shape the
assistant expects, streamed as they are written.

    127.0.0.1:8757   POST /v1/chat/completions   GET /v1/models   GET /health

Listens on this Mac only. What it is sent leaves the Mac: the question, what is on screen when he asks, pictures of
the screen, and what the assistant's tools returned. The Anthropic key is read from ~/.config/righthand/anthropic-api-key
(or $ANTHROPIC_API_KEY). Settings (environment, from ~/.config/righthand/machine.env): RIGHTHAND_ASSISTANT_MODEL,
RIGHTHAND_ASSISTANT_EFFORT, RIGHTHAND_ASSISTANT_PORT. Started by launchd as app.righthand.assistant when RIGHTHAND_ASSISTANT_VIA is anthropic-key
(scripts/services.py); log in ~/Library/Logs/righthand/assistant.log.

First written and run on a second Mac by the agent working there, 2026-12-19; taken in here on 2026-12-21.
The same thing on a subscription instead of a key (Claude Code, Codex): plan_bridge.py.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator

import anthropic

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's folder
import catalog  # noqa: E402

PORT = int(os.environ.get("RIGHTHAND_ASSISTANT_PORT", "8757"))
CHOSEN = catalog.Chosen("anthropic-key")  # .now(): the model and the effort, as machine.env has them for this question
CLOUD_MODEL = os.environ.get("RIGHTHAND_LLM_CLOUD_MODEL", "")  # what the front door calls it (llm/proxy.py): not a wish of anybody's
# Thinking is always on for this model and counts toward max_tokens, and Righthand asks for limits sized for a small
# local model (16-1500), so every request gets room on top of what was asked for.
HEADROOM = 6000
KEY_FILES = [Path.home() / ".config" / "righthand" / "anthropic-api-key"]
FALLBACK_BETA = "server-side-fallback-2026-07-01"
NO_FALLBACK: set[str] = set()   # models that have said so

_client: anthropic.Anthropic | None = None


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, file=sys.stderr, flush=True)


def api_key() -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return key
    for f in KEY_FILES:
        try:
            text = f.read_text()
        except OSError:
            continue
        m = re.search(r"^\s*(?:export\s+)?ANTHROPIC_API_KEY\s*=\s*['\"]?([^'\"\s]+)", text, flags=re.M)
        if m:
            return m.group(1)
        if text.strip().startswith("sk-ant-") and "\n" not in text.strip():
            return text.strip()
    return ""


_client_key = ""


def client() -> anthropic.Anthropic:
    """With the key as it is now: he may have typed in another one since."""
    global _client, _client_key
    key = api_key()
    if _client is None or key != _client_key:
        _client, _client_key = anthropic.Anthropic(api_key=key, max_retries=1, timeout=180.0), key
    return _client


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
            elif url.startswith(("http://", "https://")):
                out.append({"type": "image", "source": {"type": "url", "url": url}})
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


# Measured 2026-12-19 on Righthand's own instructions: in 14 of 50 first steps this model wrote no action lines and
# called a tool only to be given another turn (4 times a made-up one, mac_run_shortcut "__noop__", which Righthand
# then showed as a failed step). With this sentence added: 0 of 25.
ISLAND_NOTE = ("\n\nEnding a reply after your action lines does not end the task: you are always shown what happened "
               "and can continue. Never call a tool only to get another turn, and never call a tool that does nothing.")
# (2026-12-19, on Righthand a78ba97: this wording 50 of 50 first steps with action lines. Two longer wordings that
# also explained when words end the task did worse: 3 do-nothing calls in 50, and 1 in 25.)


def from_this_mac(headers) -> bool:
    """False for a request that a web page sent through his browser: one that names where it came from (Origin),
    or one that reached us under another name than this Mac's (a site whose name was pointed at 127.0.0.1)."""
    host = (headers.get("Host") or "").strip().lower()
    name = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0] if ":" in host else host
    return not headers.get("Origin") and name in ("127.0.0.1", "localhost", "::1")


def to_claude(payload: dict) -> dict:
    """OpenAI chat-completions request -> keyword arguments for the Messages API."""
    tools = []
    for t in payload.get("tools") or []:
        fn = t.get("function") or {}
        schema = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        tools.append({"name": str(fn.get("name", "")), "description": str(fn.get("description", "")),
                      "input_schema": {"type": "object", "properties": {}, **schema}})
    # Righthand's last round of a task comes without tools while earlier tool calls are still in the conversation.
    # The API wants tools declared for those, so in that case they are written out as plain text instead.
    as_text = not tools

    system: list[str] = []
    msgs: list[dict] = []
    pending: list[str] = []  # tool_use ids of the last assistant turn that still wait for a result

    def push(role: str, block: dict) -> None:
        if msgs and msgs[-1]["role"] == role:  # the API wants alternating turns; tool results of one turn share one message
            msgs[-1]["content"].append(block)
        else:
            msgs.append({"role": role, "content": [block]})

    for m in payload.get("messages") or []:
        role = m.get("role")
        if role in ("system", "developer"):
            if _text(m.get("content")).strip():
                system.append(_text(m.get("content")).strip())
        elif role == "assistant":
            text = re.sub(r"<think>.*?</think>", "", _text(m.get("content")), flags=re.S).strip()
            if text:
                push("assistant", {"type": "text", "text": text})
            pending = []
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                cid = str(c.get("id") or f"call_{uuid.uuid4().hex[:20]}")
                if as_text:
                    push("assistant", {"type": "text", "text": f"[used {fn.get('name', '')} {json.dumps(_args(fn.get('arguments')), ensure_ascii=False)}]"})
                else:
                    pending.append(cid)
                    push("assistant", {"type": "tool_use", "id": cid, "name": str(fn.get("name", "")), "input": _args(fn.get("arguments"))})
        elif role == "tool":
            if as_text:
                push("user", {"type": "text", "text": f"[result] {_text(m.get('content')) or '(no output)'}"})
                continue
            cid = str(m.get("tool_call_id") or (pending[0] if pending else ""))
            if cid in pending:
                pending.remove(cid)
            result = _blocks(m.get("content")) or [{"type": "text", "text": "(no output)"}]
            push("user", {"type": "tool_result", "tool_use_id": cid, "content": result})
        else:
            for b in _blocks(m.get("content")):
                push("user", b)
    if not msgs or msgs[0]["role"] != "user":
        msgs.insert(0, {"role": "user", "content": [{"type": "text", "text": "(start)"}]})
    if msgs[-1]["role"] == "assistant":  # these models do not continue a half-written answer
        msgs.append({"role": "user", "content": [{"type": "text", "text": "(continue)"}]})

    try:
        asked = int(payload.get("max_tokens") or payload.get("max_completion_tokens") or 1500)
    except (TypeError, ValueError):
        asked = 1500
    model, (chosen, effort) = str(payload.get("model") or ""), CHOSEN.now()
    kw: dict = {"model": model if model.startswith("claude-") and model != CLOUD_MODEL else chosen,
                "max_tokens": min(max(asked, 256) + HEADROOM, 32000), "messages": msgs,
                "output_config": {"effort": effort},
                # the instructions and tools are the same from step to step: read once, reused for five minutes
                "cache_control": {"type": "ephemeral"}}
    if system:
        text = "\n\n".join(system)
        if tools and "action lines" in text:
            text += ISLAND_NOTE
        # A second mark after the instructions: each new question starts with a different screen, so without it
        # only the later steps of a task reused the reading (the first step of every question read all 5,000
        # tokens of tools and instructions again).
        # Kept for an hour: he asks now and then, not every five minutes, and reading the instructions and tools
        # afresh is most of what a first question costs (a one-hour mark costs more to write, once).
        kw["system"] = [{"type": "text", "text": text, "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    if tools:
        kw["tools"] = tools
    return kw


def _finish(stop_reason: str | None) -> str:
    return {"tool_use": "tool_calls", "max_tokens": "length"}.get(stop_reason or "", "stop")


def _tool_calls(message) -> list[dict]:
    return [{"index": i, "id": b.id, "type": "function", "function": {"name": b.name, "arguments": json.dumps(b.input)}}
            for i, b in enumerate(b for b in message.content if b.type == "tool_use")]


def _refusal_text(message) -> str:
    return "Claude declined to answer this request." if message.stop_reason == "refusal" else ""


# What has been spent, so it can be shown: dollars per million tokens (input, cache write, cache read, output).
# The prices come with the list of models (catalog.py).
SPENT = {"usd": 0.0, "requests": 0, "since": time.time()}


def _cost(model: str, u) -> float:
    p = catalog.price(model)
    read = getattr(u, "cache_read_input_tokens", 0) or 0
    wrote = getattr(u, "cache_creation_input_tokens", 0) or 0
    return ((u.input_tokens or 0) * p[0] + wrote * p[1] + read * p[2] + (u.output_tokens or 0) * p[3]) / 1e6


def _usage(u) -> dict:
    read = getattr(u, "cache_read_input_tokens", 0) or 0
    wrote = getattr(u, "cache_creation_input_tokens", 0) or 0
    prompt = (u.input_tokens or 0) + read + wrote
    return {"prompt_tokens": prompt, "completion_tokens": u.output_tokens or 0, "total_tokens": prompt + (u.output_tokens or 0),
            "prompt_tokens_details": {"cached_tokens": read}}


class Call:
    """One request to Claude. Opening it sends the request, so key, connection and request errors surface in
    __init__, before anything has been written to the caller."""

    def __init__(self, payload: dict) -> None:
        self.id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        self.kw = to_claude(payload)
        self.t0 = time.time()
        # A request the safety classifiers decline is re-run by the API on a fallback model inside the same call.
        # (Tool inputs are read from the finished message, not as they stream: they are a few words long, and read
        # that way the API has validated them, so eager input streaming is left off.)
        name = self.kw["model"]
        while True:
            if name.startswith("claude-haiku") or name in NO_FALLBACK:  # these have no server-side fallback
                self._cm = client().messages.stream(**self.kw)
            else:
                self._cm = client().beta.messages.stream(**self.kw, betas=[FALLBACK_BETA], fallbacks="default")
            try:
                self.stream = self._cm.__enter__()
                return
            except anthropic.BadRequestError as e:  # which model takes what is not in the list of models: it is found out once
                if "fallback" in str(e).lower() and name not in NO_FALLBACK and not name.startswith("claude-haiku"):
                    NO_FALLBACK.add(name)
                elif "effort" in str(e).lower() and "output_config" in self.kw:
                    del self.kw["output_config"]
                else:
                    raise

    def close(self) -> None:
        self._cm.__exit__(None, None, None)

    def _done(self, msg, first: float | None = None) -> None:
        u = _usage(msg.usage)
        SPENT["usd"] += _cost(msg.model, msg.usage)
        SPENT["requests"] += 1
        log(f"{msg.model} {(self.kw.get('output_config') or {}).get('effort', '')}: {round((time.time() - self.t0) * 1000)} ms"
            + (f", first text {round(first * 1000)} ms" if first is not None else "")
            + f", read {u['prompt_tokens']} ({u['prompt_tokens_details']['cached_tokens']} cached), wrote {u['completion_tokens']}, {msg.stop_reason}"
            + f", ${_cost(msg.model, msg.usage):.4f} (${SPENT['usd']:.3f} since start)")

    def result(self) -> dict:
        """The whole answer as one chat.completion object."""
        try:
            msg = self.stream.get_final_message()
        finally:
            self.close()
        self._done(msg)
        text = "".join(b.text for b in msg.content if b.type == "text") or _refusal_text(msg)
        message: dict = {"role": "assistant", "content": text}
        calls = _tool_calls(msg)
        if calls:
            message["tool_calls"] = calls
        return {"id": self.id, "object": "chat.completion", "created": int(time.time()), "model": msg.model,
                "choices": [{"index": 0, "message": message, "finish_reason": _finish(msg.stop_reason)}],
                "usage": _usage(msg.usage)}

    def events(self) -> Iterator[bytes]:
        """The answer as chat.completion.chunk server-sent events: text as it is written, tool calls at the end."""
        def chunk(delta: dict | None, finish: str | None = None, usage: dict | None = None) -> bytes:
            body: dict = {"id": self.id, "object": "chat.completion.chunk", "created": int(time.time()), "model": self.kw["model"],
                          "choices": [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if usage:
                body["usage"] = usage
            return b"data: " + json.dumps(body).encode() + b"\n\n"

        first = None
        try:
            yield chunk({"role": "assistant", "content": ""})
            for text in self.stream.text_stream:
                if text:
                    if first is None:
                        first = time.time() - self.t0
                    yield chunk({"content": text})
            msg = self.stream.get_final_message()
            self._done(msg, first)
            if _refusal_text(msg) and not any(b.type == "text" and b.text for b in msg.content):
                yield chunk({"content": _refusal_text(msg)})
            calls = _tool_calls(msg)
            if calls:
                yield chunk({"tool_calls": calls})
            yield chunk({}, _finish(msg.stop_reason))
            yield chunk(None, usage=_usage(msg.usage))
            yield b"data: [DONE]\n\n"
        finally:
            self.close()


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

    def do_GET(self) -> None:
        if not from_this_mac(self.headers):
            return self._json(403, {"error": {"message": "not allowed"}})
        path = self.path.split("?")[0]
        if path in ("/health", "/status"):
            return self._json(200, {"status": "ok", "model": CHOSEN.now()[0], "effort": CHOSEN.now()[1], "key": bool(api_key()),
                                    "spent_usd": round(SPENT["usd"], 4), "requests": SPENT["requests"], "since": int(SPENT["since"])})
        if path == "/v1/models":
            return self._json(200, {"object": "list", "data": [{"id": CHOSEN.now()[0], "object": "model", "owned_by": "anthropic"}]})
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not from_this_mac(self.headers):  # a web page must not be able to spend his key
            return self._json(403, {"error": {"message": "not allowed"}})
        if self.path.split("?")[0] != "/v1/chat/completions":
            return self._json(404, {"error": {"message": "only /v1/chat/completions is served here"}})
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return self._error(400, "the request is not valid JSON")
        if not api_key():
            return self._error(401, "no Anthropic key found (expected in ~/.config/righthand/anthropic-api-key)")
        try:
            while True:
                used = CHOSEN.now()[0]
                try:
                    call = Call(payload)
                    break
                except (anthropic.NotFoundError, anthropic.PermissionDeniedError) as e:
                    # the newest of its kind, and this key may not use it yet: the one before it
                    if "model" not in str(e).lower() or to_claude(payload)["model"] != used or not CHOSEN.refused(used):
                        raise
                    log(f"{used} cannot be used with this key; {CHOSEN.now()[0]} is asked instead")
        except anthropic.AuthenticationError as e:
            return self._error(401, f"Claude did not accept the key: {e}")
        except anthropic.RateLimitError as e:
            return self._error(429, f"Claude's request limit was reached: {e}")
        except anthropic.APIStatusError as e:
            return self._error(e.status_code, f"Claude refused the request: {e}")
        except anthropic.APIConnectionError as e:
            return self._error(502, f"could not reach Claude: {e}")
        over, cut = threading.Event(), threading.Event()
        try:
            if not payload.get("stream"):
                return self._json(200, call.result())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            threading.Thread(target=self._watch, args=(call, over, cut), daemon=True).start()
            for ev in call.events():
                self.wfile.write(ev)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # Righthand stopped listening (the task was stopped or replaced)
        except anthropic.APIError as e:
            log(f"error while answering: {e}")
            try:
                if not payload.get("stream"):
                    self._json(502, {"error": {"message": f"Claude stopped answering: {e}"}})
                else:
                    self.wfile.write(b"data: " + json.dumps({"error": {"message": str(e), "type": "claude_bridge_error"}}).encode() + b"\n\n")
            except OSError:
                pass
        except Exception:  # noqa: BLE001  the stream was closed under its reader
            if not cut.is_set():
                raise
        finally:
            over.set()

    def _watch(self, call: Call, over: threading.Event, cut: threading.Event) -> None:
        """Once whoever asked has hung up, the answer is paid for no longer. (While the model thinks nothing is written, so
        that was noticed only with its first word.)"""
        while not over.wait(0.2):
            try:
                gone = not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
            except BlockingIOError:
                continue
            except OSError:
                gone = True
            if gone:
                cut.set()
                call.stream.close()
                return


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """Somebody hanging up in the middle is no fault; anything else is, and goes to the log."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


if __name__ == "__main__":
    threading.Thread(target=catalog.keep_up, kwargs={"log": log}, daemon=True).start()
    log(f"listening on 127.0.0.1:{PORT}, model {CHOSEN.now()[0]}, effort {CHOSEN.now()[1]}, key {'found' if api_key() else 'MISSING'}")
    Server(("127.0.0.1", PORT), Handler).serve_forever()

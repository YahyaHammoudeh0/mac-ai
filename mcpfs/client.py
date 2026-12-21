"""Stdlib-only MCP (Model Context Protocol) JSON-RPC 2.0 clients for stdio and Streamable HTTP."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import urllib.error
import urllib.request
from typing import Any

PROTOCOL_VERSION = "2025-03-26"


class MCPError(RuntimeError):
    def __init__(self, message: str, code: int | None = None, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


class BaseMCPClient:
    def __init__(self) -> None:
        self._id = 0
        self._lock = threading.Lock()
        self.server_info: dict[str, Any] = {}
        self.capabilities: dict[str, Any] = {}

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60.0) -> Any:
        raise NotImplementedError

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def initialize(self) -> dict[str, Any]:
        res = self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "righthand-mcpfs", "version": "0.1.0"},
            },
        )
        self.server_info = res.get("serverInfo") or {}
        self.capabilities = res.get("capabilities") or {}
        self.notify("notifications/initialized", {})
        return res

    def _paginate(self, method: str, key: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(100):
            params = {"cursor": cursor} if cursor else {}
            res = self.request(method, params)
            batch = res.get(key) or []
            if isinstance(batch, list):
                items.extend(batch)
            cursor = res.get("nextCursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        return items

    def list_tools(self) -> list[dict[str, Any]]:
        if self.capabilities and "tools" not in self.capabilities:
            return []
        try:
            return self._paginate("tools/list", "tools")
        except MCPError as e:
            if e.code == -32601:  # method not found
                return []
            raise

    def list_resources(self) -> list[dict[str, Any]]:
        if self.capabilities and "resources" not in self.capabilities:
            return []
        try:
            return self._paginate("resources/list", "resources")
        except MCPError as e:
            if e.code == -32601:
                return []
            raise

    def read_resource(self, uri: str, timeout: float = 60.0) -> dict[str, Any]:
        return self.request("resources/read", {"uri": uri}, timeout=timeout)

    def call_tool(self, name: str, arguments: dict[str, Any], timeout: float = 180.0) -> dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)


class StdioMCPClient(BaseMCPClient):
    """Persistent stdio MCP server subprocess using newline-delimited JSON-RPC 2.0."""

    def __init__(self, command: list[str], env: dict[str, str] | None = None, cwd: str | None = None):
        super().__init__()
        self.command = list(command)
        self.env = env
        self.cwd = cwd
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_tail: list[str] = []
        self._start()

    def _start(self) -> None:
        merged_env = dict(os.environ)
        if self.env:
            merged_env.update(self.env)
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=merged_env,
            cwd=self.cwd,
        )
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _drain_stderr(self) -> None:
        proc = self._proc
        if not proc or not proc.stderr:
            return
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self._stderr_tail.append(line)
                if len(self._stderr_tail) > 30:
                    del self._stderr_tail[:10]

    def _ensure_alive(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            self._start()
            # Re-initialize on respawn (without recursive lock)
            self._send_raw(
                {
                    "jsonrpc": "2.0",
                    "id": self._next_id(),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "righthand-mcpfs", "version": "0.1.0"},
                    },
                }
            )
            self._read_response(self._id, timeout=30.0)
            self._send_raw({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def _send_raw(self, msg: dict[str, Any]) -> None:
        assert self._proc and self._proc.stdin
        data = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(data)
        self._proc.stdin.flush()

    def _read_response(self, expected_id: int, timeout: float) -> Any:
        assert self._proc and self._proc.stdout
        stdout = self._proc.stdout
        result_box: list[Any] = []
        err_box: list[BaseException] = []

        def reader() -> None:
            try:
                while True:
                    raw = stdout.readline()
                    if not raw:
                        tail = "\n".join(self._stderr_tail[-6:])
                        raise MCPError(f"MCP stdio server exited unexpectedly{': ' + tail if tail else ''}")
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("id") != expected_id:
                        continue
                    if "error" in msg and msg["error"] is not None:
                        err = msg["error"]
                        raise MCPError(err.get("message", "MCP error"), err.get("code"), err.get("data"))
                    result_box.append(msg.get("result"))
                    return
            except BaseException as e:  # noqa: BLE001
                err_box.append(e)

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        t.join(timeout=timeout)
        if t.is_alive():
            raise MCPError(f"MCP request timed out after {timeout:.0f}s")
        if err_box:
            raise err_box[0]
        return result_box[0] if result_box else None

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60.0) -> Any:
        with self._lock:
            if method != "initialize":
                self._ensure_alive()
            rid = self._next_id()
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                msg["params"] = params
            self._send_raw(msg)
            return self._read_response(rid, timeout=timeout)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
                if params is not None:
                    msg["params"] = params
                self._send_raw(msg)

    def close(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.close()
                except OSError:
                    pass
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
            self._proc = None


class HttpMCPClient(BaseMCPClient):
    """Streamable HTTP MCP client supporting JSON and request-scoped SSE replies."""

    def __init__(self, url: str, bearer_token: str | None = None):
        super().__init__()
        self.url = url
        self.bearer_token = bearer_token
        self.session_id: str | None = None

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.bearer_token:
            h["Authorization"] = f"Bearer {self.bearer_token}"
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def _parse_sse(self, raw: bytes, expected_id: int | None) -> Any:
        data_lines: list[str] = []
        last_msg: dict[str, Any] | None = None
        for line in raw.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line == "" and data_lines:
                payload = "\n".join(data_lines)
                data_lines.clear()
                try:
                    msg = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    last_msg = msg
                    if expected_id is not None and msg.get("id") == expected_id:
                        return msg
        if data_lines:
            try:
                msg = json.loads("\n".join(data_lines))
                if isinstance(msg, dict):
                    last_msg = msg
                    if expected_id is not None and msg.get("id") == expected_id:
                        return msg
            except ValueError:
                pass
        return last_msg

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60.0) -> Any:
        with self._lock:
            rid = self._next_id()
            body: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                body["params"] = params
            req = urllib.request.Request(
                self.url,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers=self._headers(),
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    sid = resp.headers.get("Mcp-Session-Id")
                    if sid:
                        self.session_id = sid
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    raw = resp.read()
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:400]
                raise MCPError(f"HTTP {e.code} from {self.url}: {detail}") from e
            except OSError as e:
                raise MCPError(f"HTTP connection error to {self.url}: {e}") from e

            if "text/event-stream" in ctype:
                msg = self._parse_sse(raw, rid)
            else:
                msg = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(msg, dict):
                raise MCPError("invalid JSON-RPC reply")
            if "error" in msg and msg["error"] is not None:
                err = msg["error"]
                raise MCPError(err.get("message", "MCP error"), err.get("code"), err.get("data"))
            return msg.get("result")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        with self._lock:
            body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                body["params"] = params
            req = urllib.request.Request(
                self.url,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers=self._headers(),
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=15):
                    pass
            except Exception:  # noqa: BLE001
                pass

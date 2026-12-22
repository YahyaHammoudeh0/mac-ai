"""Stdio MCP bridge for Righthand's agent tools (http://127.0.0.1:8753).

Exposes every tool registered on the Righthand hub (GitHub, meetings, Obsidian notes, Mac actions, and
online remote nodes such as a Linux laptop) as a standard MCP server so mcpfs (or any MCP client) can mount it.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

AGENT_URL = os.environ.get("RIGHTHAND_AGENT_URL", "http://127.0.0.1:8753").rstrip("/")
PROTOCOL_VERSION = "2025-03-26"


def _http(path: str, body: dict[str, Any] | None = None, timeout: float = 120.0) -> Any:
    req = urllib.request.Request(
        f"{AGENT_URL}{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _reply(rid: Any, result: Any = None, error: dict[str, Any] | None = None) -> None:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        rid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "notifications/initialized" or rid is None:
            continue
        if method == "initialize":
            _reply(rid, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "righthand-tools", "version": "0.1.0"},
            })
        elif method == "tools/list":
            try:
                raw_tools = _http("/tools", timeout=10.0)
            except Exception as e:  # noqa: BLE001
                _reply(rid, error={"code": -32000, "message": f"righthand agent unavailable: {e}"})
                continue
            tools = []
            for t in raw_tools:
                # the screen has a server of its own (agent/computer_mcp.py), and what is deleted for good he has to see first
                if t.get("group") in ("internal", "mcpfs", "gui") or t["name"] in ("storage_clear", "storage_trash"):
                    continue
                tools.append({
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "inputSchema": {
                        "type": "object",
                        "properties": t.get("params") or {},
                        "required": t.get("required") or [],
                    },
                })
            _reply(rid, {"tools": tools})
        elif method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            try:
                res = _http("/tool", {"name": name, "args": args}, timeout=120.0)
                text = str(res.get("result", ""))
                is_err = text.startswith("error:")
                _reply(rid, {"content": [{"type": "text", "text": text}], "isError": is_err})
            except Exception as e:  # noqa: BLE001
                _reply(rid, {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True})
        else:
            _reply(rid, error={"code": -32601, "message": f"method not found: {method}"})


if __name__ == "__main__":
    main()

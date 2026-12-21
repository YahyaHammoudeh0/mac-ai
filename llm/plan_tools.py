"""Righthand's tools, offered to Claude Code as an MCP server (stdio). Started by Claude Code itself, once per session
that llm/plan_bridge.py opens; not something to run by hand.

    plan_tools.py <tools.json> <call-url>

It runs nothing itself. A tool call is passed to the bridge (<call-url>), which hands it to Righthand's own loop as an
ordinary tool call and gives back what Righthand answered: so the checks Righthand makes before acting (his yes for
anything that sends or deletes, the dialogs it must not answer) stay where they are. Standard library only.
"""
import json
import sys
import threading
import urllib.request

TOOLS_FILE, CALL_URL = sys.argv[1], sys.argv[2]
_out = threading.Lock()


def send(obj: dict) -> None:
    with _out:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def tools() -> list[dict]:
    out = []
    for t in json.load(open(TOOLS_FILE)):
        fn = t.get("function") or {}
        schema = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        out.append({"name": str(fn.get("name", "")), "description": str(fn.get("description", "")),
                    "inputSchema": {"type": "object", "properties": {}, **schema}})
    return out


def call(rid, params: dict) -> None:
    body = json.dumps({"name": params.get("name", ""), "arguments": params.get("arguments") or {}}).encode()
    try:
        req = urllib.request.Request(CALL_URL, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3600) as r:  # Righthand may be waiting for his yes
            result = json.load(r)
    except Exception as e:  # noqa: BLE001
        result = {"content": [{"type": "text", "text": f"Righthand could not run this tool: {e}"}], "isError": True}
    send({"jsonrpc": "2.0", "id": rid, "result": result})


for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    rid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": version, "capabilities": {"tools": {}},
                                                       "serverInfo": {"name": "righthand", "version": "1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": tools()}})
    elif method == "tools/call":
        threading.Thread(target=call, args=(rid, msg.get("params") or {}), daemon=True).start()
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif rid is not None:  # a request for something this server does not have
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"not supported: {method}"}})

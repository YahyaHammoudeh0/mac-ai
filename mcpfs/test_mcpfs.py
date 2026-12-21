"""End-to-end tests for native macOS mcpfs (stdio + HTTP/SSE + multi-server + CLI UX)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from daemon import MountDaemon, ServerSpec, rpc_call  # noqa: E402

FAKE_STDIO_SERVER = r"""
import json, sys

COUNTER = {"n": 0}
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    rid = msg.get("id")
    m = msg.get("method")
    p = msg.get("params") or {}
    if rid is None:
        continue
    if m == "initialize":
        res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}, "resources": {}}, "serverInfo": {"name": "fake-stdio"}}
    elif m == "tools/list":
        res = {"tools": [
            {
                "name": "search",
                "description": "Search demo records",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query"},
                        "limit": {"type": "integer", "description": "Max items"},
                        "exact": {"type": "boolean"},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "bump",
                "description": "Increment counter (tests cache invalidation)",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "fail_me",
                "description": "Always returns a tool error",
                "inputSchema": {"type": "object", "properties": {}},
            },
        ]}
    elif m == "resources/list":
        res = {"resources": [
            {"uri": "demo://counter", "name": "counter", "description": "Live counter value"},
            {"uri": "skill://demo-skill/SKILL.md", "name": "demo-skill", "description": "Demo skill instructions"},
        ]}
    elif m == "resources/read":
        uri = p.get("uri")
        if uri == "demo://counter":
            res = {"contents": [{"uri": uri, "mimeType": "text/plain", "text": f"count={COUNTER['n']}\n"}]}
        elif uri == "skill://demo-skill/SKILL.md":
            res = {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": "# Demo Skill\nUse tools/search.\n"}]}
        else:
            res = {"contents": [{"uri": uri, "text": "unknown"}]}
    elif m == "tools/call":
        name = p.get("name")
        args = p.get("arguments") or {}
        if name == "search":
            res = {"structuredContent": {"q": args.get("query"), "limit": args.get("limit"), "exact": args.get("exact")}}
        elif name == "bump":
            COUNTER["n"] += 1
            res = {"content": [{"type": "text", "text": f"bumped to {COUNTER['n']}"}]}
        elif name == "fail_me":
            res = {"content": [{"type": "text", "text": "boom"}], "isError": True}
        else:
            res = {"content": [{"type": "text", "text": "unknown"}], "isError": True}
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}) + "\n")
    sys.stdout.flush()
"""


def _start_http_mcp():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            msg = json.loads(self.rfile.read(n).decode())
            rid = msg.get("id")
            m = msg.get("method")
            p = msg.get("params") or {}
            if rid is None:
                self.send_response(202)
                self.end_headers()
                return
            if m == "initialize":
                res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-http"}}
            elif m == "tools/list":
                res = {"tools": [{
                    "name": "search",  # deliberate collision with stdio server!
                    "description": "HTTP remote search over SSE",
                    "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
                }]}
            elif m == "tools/call":
                res = {"content": [{"type": "text", "text": f"http-hit:{(p.get('arguments') or {}).get('q', '')}"}]}
            else:
                res = {}
            # Return Streamable HTTP SSE frame
            sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': res})}\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Mcp-Session-Id", "sess-123")
            self.send_header("Content-Length", str(len(sse)))
            self.end_headers()
            self.wfile.write(sse)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def run_all() -> None:
    http_srv = _start_http_mcp()
    with tempfile.TemporaryDirectory() as td:
        mp = Path(td) / "mnt"
        specs = [
            ServerSpec(name="local", uri="stdio://", command=[sys.executable, "-c", FAKE_STDIO_SERVER]),
            ServerSpec(name="remote", uri=f"http://127.0.0.1:{http_srv.server_port}/mcp"),
        ]
        d = MountDaemon(mp, specs)
        d.start()
        t = threading.Thread(target=d._srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Collision prefixing on merged tools/, plus per-server namespaces
            assert (mp / "tools" / "local:search").exists()
            assert (mp / "tools" / "remote:search").exists()
            assert (mp / "tools" / "bump").exists()
            assert (mp / "local" / "tools" / "search").exists()
            assert (mp / "remote" / "tools" / "search").exists()

            # 2. Materialized resources & skills
            assert (mp / "resources" / "demo" / "counter").read_text() == "count=0\n"
            assert "Demo Skill" in (mp / "skills" / "demo-skill" / "SKILL.md").read_text()

            # 3. Local catalog search (zero RPC)
            s = subprocess.run([str(mp / "search"), "--tools", "SSE"], capture_output=True, text=True, check=True)
            assert s.stdout.strip() == "tools/remote:search"
            s2 = subprocess.run([str(mp / "search"), "--skills", "demo"], capture_output=True, text=True, check=True)
            assert s2.stdout.strip() == "skills/demo-skill/SKILL.md"

            # 4. --help prints embedded schema docs
            h = subprocess.run([str(mp / "tools" / "local:search"), "--help"], capture_output=True, text=True, check=True)
            assert "--query <string> (required)" in h.stdout and "--limit <integer>" in h.stdout

            # 5. Typed flag invocation (preserves leading zeroes on string, parses int & bool)
            r = subprocess.run(
                [str(mp / "tools" / "local:search"), "--query", "007", "--limit=5", "--exact"],
                capture_output=True, text=True, check=True,
            )
            assert json.loads(r.stdout) == {"q": "007", "limit": 5, "exact": True}

            # 6. JSON on stdin + --pretty
            r2 = subprocess.run(
                [str(mp / "tools" / "local:search"), "--pretty"],
                input='{"query":"hello","limit":2}', capture_output=True, text=True, check=True,
            )
            assert "\n  " in r2.stdout and json.loads(r2.stdout) == {"q": "hello", "limit": 2, "exact": None}

            # 7. HTTP SSE server invocation
            r3 = subprocess.run([str(mp / "tools" / "remote:search"), "--q", "streaming"], capture_output=True, text=True, check=True)
            assert r3.stdout.strip() == "http-hit:streaming"

            # 8. Tool error exits non-zero
            r4 = subprocess.run([str(mp / "tools" / "fail_me")], capture_output=True, text=True)
            assert r4.returncode == 1 and "boom" in r4.stderr

            # 9. Resource cache + invalidation after tool call
            c0 = subprocess.run([str(mp / "read-resource"), "--server", "local", "demo://counter"], capture_output=True, text=True, check=True)
            assert c0.stdout.strip() == "count=0"
            b = subprocess.run([str(mp / "tools" / "bump")], capture_output=True, text=True, check=True)
            assert b.stdout.strip() == "bumped to 1"
            c1 = subprocess.run([str(mp / "read-resource"), "--server", "local", "demo://counter"], capture_output=True, text=True, check=True)
            assert c1.stdout.strip() == "count=1"

            # 10. Status RPC
            st = rpc_call(mp / ".mcpfs" / "sock", {"op": "status"})
            assert st["ok"] and st["servers"]["local"]["tools"] == 3 and st["servers"]["remote"]["tools"] == 1
            print("ALL 10 MCPFS E2E ASSERTIONS PASSED!")
        finally:
            d._srv.shutdown()
            d.close()
            http_srv.shutdown()


if __name__ == "__main__":
    run_all()

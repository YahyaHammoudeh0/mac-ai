"""Native macOS mcpfs daemon: projects MCP servers as a read-only directory of tools, resources, skills & search."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import stat
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from client import BaseMCPClient, HttpMCPClient, MCPError, StdioMCPClient

HERE = Path(__file__).resolve().parent
CLI_PY = HERE / "cli.py"
RESERVED_NAMES = {"search", "tools", "resources", "skills", "read-resource"}
SAFE_SEG_RE = re.compile(r"[^A-Za-z0-9._-]")
CACHE_TTL_S = 30.0


@dataclass
class ServerSpec:
    name: str
    uri: str  # "stdio://" or "http(s)://..."
    command: list[str] | None = None
    bearer_token_env: str | None = None
    extra_resources: list[str] | None = None
    env: dict[str, str] | None = None
    cwd: str | None = None


def safe_segment(seg: str) -> str:
    if not seg:
        return "~empty"
    if seg in (".", ".."):
        return quote(seg, safe="")
    out = []
    for ch in seg:
        if ch in "%~/" or ord(ch) < 32 or ord(ch) > 126 or SAFE_SEG_RE.match(ch):
            out.append(f"%{ord(ch):02X}")
        else:
            out.append(ch)
    return "".join(out)[:180]


def uri_to_relpath(uri: str) -> Path:
    u = urlparse(uri)
    scheme = safe_segment(u.scheme or "resource")
    parts = [scheme]
    if u.netloc:
        parts.append(safe_segment(u.netloc))
    raw_path = (u.path or "").lstrip("/")
    if raw_path:
        parts.extend(safe_segment(p) for p in raw_path.split("/") if p)
    elif not u.netloc:
        parts.append("~opaque")
    if u.query or u.fragment:
        suffix = ""
        if u.query:
            suffix += "?" + u.query
        if u.fragment:
            suffix += "#" + u.fragment
        parts[-1] = f"{parts[-1]}~suffix_{safe_segment(suffix)}"
    return Path(*parts)


def _comment_block(text: str) -> str:
    return "\n".join(f"# {line}" if line else "#" for line in text.splitlines())


def render_tool_script(sock_path: Path, server_name: str, tool: dict[str, Any]) -> str:
    name = str(tool.get("name", ""))
    desc = str(tool.get("description") or "").strip()
    schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
    schema_pretty = json.dumps(schema, indent=2, ensure_ascii=False)
    if len(schema_pretty) > 16000:
        schema_pretty = schema_pretty[:16000] + "\n... (schema truncated)"
    header = [
        f"#!/bin/sh",
        f"# MCP Tool: {name} (server: {server_name})",
        "#",
    ]
    if desc:
        header.append(_comment_block(desc))
        header.append("#")
    header.append("# Input schema:")
    header.append(_comment_block(schema_pretty))
    header.append(
        f'exec {json.dumps(sys.executable)} -I {json.dumps(str(CLI_PY))} '
        f'_invoke {json.dumps(str(sock_path))} {json.dumps(server_name)} {json.dumps(name)} "$@"'
    )
    return "\n".join(header) + "\n"


def render_search_script(catalog_path: Path) -> str:
    return (
        "#!/bin/sh\n"
        "# Search mounted MCP tools, resources, and skills locally without making an MCP request.\n"
        f'exec {json.dumps(sys.executable)} -I {json.dumps(str(CLI_PY))} '
        f'_search {json.dumps(str(catalog_path))} "$@"\n'
    )


def render_read_resource_script(sock_path: Path) -> str:
    return (
        "#!/bin/sh\n"
        "# Read any resource URI from a mounted MCP server (useful for dynamic or template URIs).\n"
        f'exec {json.dumps(sys.executable)} -I {json.dumps(str(CLI_PY))} '
        f'_read {json.dumps(str(sock_path))} "$@"\n'
    )


def _decode_resource_contents(res: dict[str, Any]) -> bytes:
    contents = res.get("contents") or []
    if len(contents) == 1:
        item = contents[0]
        if "text" in item and item["text"] is not None:
            return str(item["text"]).encode("utf-8")
        if "blob" in item and item["blob"] is not None:
            return base64.b64decode(item["blob"])
    return (json.dumps(contents, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _write_readonly(path: Path, data: bytes, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        os.chmod(path, 0o600)
    path.write_bytes(data)
    os.chmod(path, 0o555 if executable else 0o444)


def _clean_tree(root: Path) -> None:
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        dp = Path(dirpath)
        for name in filenames:
            p = dp / name
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
            try:
                p.unlink()
            except OSError:
                pass
        for name in dirnames:
            p = dp / name
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass
            try:
                p.rmdir()
            except OSError:
                pass


class MountedServer:
    def __init__(self, spec: ServerSpec, client: BaseMCPClient):
        self.spec = spec
        self.client = client
        self.tools: dict[str, dict[str, Any]] = {}
        self.resources: dict[str, dict[str, Any]] = {}
        self.cache: dict[str, tuple[float, bytes]] = {}
        self.cache_lock = threading.Lock()

    def clear_cache(self) -> None:
        with self.cache_lock:
            self.cache.clear()

    def read_resource_bytes(self, uri: str) -> bytes:
        now = time.monotonic()
        with self.cache_lock:
            hit = self.cache.get(uri)
            if hit and now - hit[0] < CACHE_TTL_S:
                return hit[1]
        res = self.client.read_resource(uri)
        data = _decode_resource_contents(res)
        with self.cache_lock:
            if len(self.cache) >= 256:
                self.cache.clear()
            self.cache[uri] = (now, data)
        return data


class MountDaemon:
    def __init__(self, mountpoint: Path, specs: list[ServerSpec]):
        self.mountpoint = mountpoint.resolve()
        self.specs = specs
        self.meta_dir = self.mountpoint / ".mcpfs"
        self.sock_path = self.meta_dir / "sock"
        self.catalog_path = self.meta_dir / "catalog.json"
        self.pid_path = self.meta_dir / "pid"
        self.servers: dict[str, MountedServer] = {}
        self.started_at = time.time()
        self._srv: socketserver.ThreadingUnixStreamServer | None = None

    def _connect(self, spec: ServerSpec) -> BaseMCPClient:
        if spec.uri == "stdio://" or spec.uri.startswith("stdio://"):
            if not spec.command:
                raise ValueError(f"server {spec.name!r}: stdio:// requires a command")
            client: BaseMCPClient = StdioMCPClient(spec.command, env=spec.env, cwd=spec.cwd)
        elif spec.uri.startswith("http://") or spec.uri.startswith("https://"):
            token = os.environ.get(spec.bearer_token_env) if spec.bearer_token_env else None
            client = HttpMCPClient(spec.uri, bearer_token=token)
        else:
            raise ValueError(f"unsupported URI {spec.uri!r} (expected stdio://, http://, or https://)")
        client.initialize()
        return client

    def _project(self) -> dict[str, Any]:
        self.mountpoint.mkdir(parents=True, exist_ok=True)
        # Clean previous projected namespaces (keep .mcpfs intact until rebuilt)
        for child in list(self.mountpoint.iterdir()):
            if child.name == ".mcpfs":
                continue
            if child.is_dir():
                _clean_tree(child)
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    os.chmod(child, 0o600)
                except OSError:
                    pass
                child.unlink(missing_ok=True)

        self.meta_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.meta_dir, 0o700)

        multi = len(self.servers) > 1
        tool_counts: dict[str, int] = {}
        res_counts: dict[Path, int] = {}
        skill_counts: dict[str, int] = {}

        for srv in self.servers.values():
            for tname in srv.tools:
                tool_counts[tname] = tool_counts.get(tname, 0) + 1
            for uri in srv.resources:
                rel = uri_to_relpath(uri)
                res_counts[rel] = res_counts.get(rel, 0) + 1
                if uri.startswith("skill://"):
                    sname = urlparse(uri).netloc or "skill"
                    skill_counts[sname] = skill_counts.get(sname, 0) + 1

        catalog: dict[str, Any] = {
            "mountpoint": str(self.mountpoint),
            "sock": str(self.sock_path),
            "multi": multi,
            "servers": {},
            "entries": [],
        }

        for sname, srv in self.servers.items():
            ns_dir = f"~server-{sname}" if sname in RESERVED_NAMES else sname
            catalog["servers"][sname] = {
                "uri": srv.spec.uri,
                "tools": len(srv.tools),
                "resources": len(srv.resources),
                "tools_meta": {
                    tname: {
                        "description": str(t.get("description") or ""),
                        "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}},
                    }
                    for tname, t in srv.tools.items()
                },
            }

            # Tools
            for tname, tool in sorted(srv.tools.items()):
                script = render_tool_script(self.sock_path, sname, tool).encode("utf-8")
                safe_tname = safe_segment(tname)
                merged_name = f"{sname}:{safe_tname}" if (multi and tool_counts[tname] > 1) else safe_tname
                merged_rel = Path("tools") / merged_name
                _write_readonly(self.mountpoint / merged_rel, script, executable=True)
                if multi:
                    _write_readonly(self.mountpoint / ns_dir / "tools" / safe_tname, script, executable=True)
                catalog["entries"].append({
                    "kind": "tool",
                    "server": sname,
                    "name": tname,
                    "path": str(merged_rel),
                    "description": str(tool.get("description") or ""),
                })

            # Resources & Skills
            for uri, rmeta in sorted(srv.resources.items()):
                try:
                    data = srv.read_resource_bytes(uri)
                except Exception as e:  # noqa: BLE001
                    data = f"[error reading {uri}: {e}]\n".encode("utf-8")
                rel = uri_to_relpath(uri)
                merged_res_rel = Path("resources") / (Path(f"{sname}:{rel.parts[0]}", *rel.parts[1:]) if (multi and res_counts[rel] > 1) else rel)
                _write_readonly(self.mountpoint / merged_res_rel, data, executable=False)
                if multi:
                    _write_readonly(self.mountpoint / ns_dir / "resources" / rel, data, executable=False)
                catalog["entries"].append({
                    "kind": "resource",
                    "server": sname,
                    "name": str(rmeta.get("name") or uri),
                    "uri": uri,
                    "path": str(merged_res_rel),
                    "description": str(rmeta.get("description") or ""),
                })

                if uri.startswith("skill://"):
                    u = urlparse(uri)
                    skill_name = safe_segment(u.netloc or "skill")
                    sub = [safe_segment(p) for p in (u.path or "/SKILL.md").lstrip("/").split("/") if p] or ["SKILL.md"]
                    merged_skill = f"{sname}:{skill_name}" if (multi and skill_counts.get(skill_name, 0) > 1) else skill_name
                    skill_rel = Path("skills", merged_skill, *sub)
                    _write_readonly(self.mountpoint / skill_rel, data, executable=False)
                    if multi:
                        _write_readonly(self.mountpoint / ns_dir / "skills" / skill_name / Path(*sub), data, executable=False)
                    if sub[-1] == "SKILL.md":
                        catalog["entries"].append({
                            "kind": "skill",
                            "server": sname,
                            "name": skill_name,
                            "uri": uri,
                            "path": str(skill_rel),
                            "description": str(rmeta.get("description") or ""),
                        })

        self.catalog_path.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.chmod(self.catalog_path, 0o600)
        _write_readonly(self.mountpoint / "search", render_search_script(self.catalog_path).encode("utf-8"), executable=True)
        _write_readonly(self.mountpoint / "read-resource", render_read_resource_script(self.sock_path).encode("utf-8"), executable=True)
        return catalog

    def handle_rpc(self, req: dict[str, Any]) -> dict[str, Any]:
        op = req.get("op")
        if op == "status":
            return {
                "ok": True,
                "mountpoint": str(self.mountpoint),
                "pid": os.getpid(),
                "uptime_s": round(time.time() - self.started_at, 1),
                "servers": {
                    k: {"uri": v.spec.uri, "tools": len(v.tools), "resources": len(v.resources)}
                    for k, v in self.servers.items()
                },
            }
        if op == "call_tool":
            sname = str(req.get("server") or "")
            tname = str(req.get("name") or "")
            args = req.get("arguments") or {}
            srv = self.servers.get(sname)
            if not srv:
                return {"ok": False, "error": f"unknown server: {sname}"}
            try:
                res = srv.client.call_tool(tname, args)
                srv.clear_cache()  # matches openai/mcpfs: tool call invalidates server resource cache
                return {"ok": True, "result": res}
            except MCPError as e:
                return {"ok": False, "error": str(e), "code": e.code, "data": e.data}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": str(e)}
        if op == "read_resource":
            sname = str(req.get("server") or "")
            uri = str(req.get("uri") or "")
            if not sname and len(self.servers) == 1:
                sname = next(iter(self.servers))
            srv = self.servers.get(sname)
            if not srv:
                return {"ok": False, "error": f"unknown server: {sname}"}
            try:
                data = srv.read_resource_bytes(uri)
                return {"ok": True, "b64": base64.b64encode(data).decode("ascii")}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown op: {op}"}

    def start(self) -> None:
        for spec in self.specs:
            client = self._connect(spec)
            srv = MountedServer(spec, client)
            for t in client.list_tools():
                if t.get("name"):
                    srv.tools[t["name"]] = t
            for r in client.list_resources():
                if r.get("uri"):
                    srv.resources[r["uri"]] = r
            for extra_uri in spec.extra_resources or []:
                srv.resources.setdefault(extra_uri, {"uri": extra_uri, "name": extra_uri})
            self.servers[spec.name] = srv

        self._project()

        if self.sock_path.exists():
            self.sock_path.unlink()

        daemon = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                raw = self.rfile.readline()
                if not raw:
                    return
                try:
                    req = json.loads(raw.decode("utf-8"))
                    resp = daemon.handle_rpc(req)
                except Exception as e:  # noqa: BLE001
                    resp = {"ok": False, "error": str(e)}
                self.wfile.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()

        class UnixServer(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            allow_reuse_address = True

        self._srv = UnixServer(str(self.sock_path), Handler)
        os.chmod(self.sock_path, 0o600)
        self.pid_path.write_text(str(os.getpid()) + "\n", encoding="utf-8")

    def serve_forever(self) -> None:
        assert self._srv is not None
        stop_event = threading.Event()

        def _stop(*_):
            stop_event.set()
            if self._srv:
                threading.Thread(target=self._srv.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        try:
            self._srv.serve_forever()
        finally:
            self.close()

    def close(self) -> None:
        if self._srv:
            try:
                self._srv.server_close()
            except OSError:
                pass
            self._srv = None
        for srv in self.servers.values():
            try:
                srv.client.close()
            except Exception:  # noqa: BLE001
                pass
        self.sock_path.unlink(missing_ok=True)
        self.pid_path.unlink(missing_ok=True)


def rpc_call(sock_path: Path, payload: dict[str, Any], timeout: float = 180.0) -> dict[str, Any]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
            if b"\n" in b:
                break
        return json.loads(b"".join(chunks).decode("utf-8"))
    finally:
        s.close()

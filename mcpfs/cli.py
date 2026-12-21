"""CLI for native macOS mcpfs: mount, unmount, status, search, and tool invocation."""
from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from daemon import MountDaemon, ServerSpec, _clean_tree, rpc_call  # noqa: E402


def _parse_value(raw: str, prop_schema: dict[str, Any] | None) -> Any:
    ptype = (prop_schema or {}).get("type")
    if isinstance(ptype, list):
        non_null = [t for t in ptype if t != "null"]
        ptype = non_null[0] if len(non_null) == 1 else None
    if ptype == "string":
        return raw
    if ptype == "boolean":
        if raw.lower() in ("true", "1"):
            return True
        if raw.lower() in ("false", "0"):
            return False
        raise ValueError(f"expected boolean, got {raw!r}")
    if ptype == "integer":
        return int(raw)
    if ptype == "number":
        return float(raw)
    if ptype in ("array", "object", "null"):
        return json.loads(raw)
    # Untyped: valid JSON becomes JSON value, otherwise string (matches openai/mcpfs)
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _format_help(server: str, name: str, meta: dict[str, Any]) -> str:
    desc = (meta.get("description") or "").strip()
    schema = meta.get("inputSchema") or {}
    props = schema.get("properties") or {}
    req = set(schema.get("required") or [])
    lines = [f"Usage: {name} [OPTIONS] | JSON_OBJECT | -"]
    if desc:
        lines.extend(["", desc])
    lines.extend(["", "Global options:", "  --help       Show this help", "  --pretty     Pretty-print JSON output"])
    if props:
        lines.extend(["", "Tool parameters:"])
        for k, v in props.items():
            t = v.get("type", "any")
            mark = " (required)" if k in req else ""
            d = (v.get("description") or "").strip().replace("\n", " ")
            lines.append(f"  --{k} <{t}>{mark}" + (f"  {d}" if d else ""))
    return "\n".join(lines) + "\n"


def _parse_tool_argv(argv: list[str], schema: dict[str, Any]) -> tuple[dict[str, Any], bool, bool]:
    """Returns (arguments, pretty, show_help)."""
    props = schema.get("properties") or {}
    pretty = False
    after_dd = False
    args: dict[str, Any] = {}
    positional: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if not after_dd and tok == "--":
            after_dd = True
            i += 1
            continue
        if not after_dd and tok in ("-h", "--help"):
            return {}, pretty, True
        if not after_dd and tok == "--pretty":
            pretty = True
            i += 1
            continue
        if not after_dd and tok.startswith("--pretty="):
            pretty = tok.split("=", 1)[1].lower() not in ("false", "0")
            i += 1
            continue
        if tok.startswith("--") and len(tok) > 2:
            body = tok[2:]
            if "=" in body:
                key, val = body.split("=", 1)
                i += 1
            else:
                key = body
                p = props.get(key)
                if p and p.get("type") == "boolean" and (i + 1 >= len(argv) or argv[i + 1].startswith("--")):
                    val = "true"
                    i += 1
                elif i + 1 < len(argv):
                    val = argv[i + 1]
                    i += 2
                else:
                    raise ValueError(f"missing value for --{key}")
            args[key] = _parse_value(val, props.get(key))
            continue
        positional.append(tok)
        i += 1

    if positional:
        if len(positional) == 1 and positional[0] == "-":
            raw = sys.stdin.read()
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("stdin JSON must be an object")
            parsed.update(args)
            return parsed, pretty, False
        if len(positional) == 1:
            parsed = json.loads(positional[0])
            if not isinstance(parsed, dict):
                raise ValueError("positional JSON argument must be an object")
            parsed.update(args)
            return parsed, pretty, False
        raise ValueError(f"unexpected positional arguments: {positional!r}")

    if not args and not sys.stdin.isatty():
        raw = sys.stdin.read().strip()
        if raw:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("stdin JSON must be an object")
            return parsed, pretty, False

    return args, pretty, False


def _print_tool_result(res: dict[str, Any], pretty: bool) -> int:
    is_err = bool(res.get("isError"))
    stream = sys.stderr if is_err else sys.stdout
    indent = 2 if pretty else None
    if "structuredContent" in res:
        stream.write(json.dumps(res["structuredContent"], ensure_ascii=False, indent=indent) + "\n")
        return 1 if is_err else 0
    content = res.get("content") or []
    if len(content) == 1 and content[0].get("type") == "text" and not content[0].get("annotations"):
        text = str(content[0].get("text") or "")
        stream.write(text if text.endswith("\n") else text + "\n")
        return 1 if is_err else 0
    stream.write(json.dumps(content, ensure_ascii=False, indent=indent) + "\n")
    return 1 if is_err else 0


def cmd_invoke(argv: list[str]) -> int:
    sock_path = Path(argv[0])
    server, name, rest = argv[1], argv[2], argv[3:]
    catalog_path = sock_path.parent / "catalog.json"
    meta: dict[str, Any] = {}
    if catalog_path.exists():
        cat = json.loads(catalog_path.read_text(encoding="utf-8"))
        meta = (cat.get("servers", {}).get(server, {}).get("tools_meta") or {}).get(name) or {}
    schema = meta.get("inputSchema") or {}
    try:
        arguments, pretty, show_help = _parse_tool_argv(rest, schema)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(json.dumps({"error": str(e)}) + "\n")
        return 2
    if show_help:
        sys.stdout.write(_format_help(server, name, meta))
        return 0
    try:
        resp = rpc_call(sock_path, {"op": "call_tool", "server": server, "name": name, "arguments": arguments})
    except OSError as e:
        sys.stderr.write(json.dumps({"error": f"mcpfs daemon not running ({e})"}) + "\n")
        return 1
    if not resp.get("ok"):
        sys.stderr.write(json.dumps({"error": resp.get("error"), "code": resp.get("code")}) + "\n")
        return 1
    return _print_tool_result(resp["result"], pretty)


def cmd_search(argv: list[str]) -> int:
    catalog_path = Path(argv[0])
    rest = argv[1:]
    kinds: set[str] = set()
    terms: list[str] = []
    for tok in rest:
        if tok == "--tools":
            kinds.add("tool")
        elif tok == "--resources":
            kinds.add("resource")
        elif tok == "--skills":
            kinds.add("skill")
        elif tok in ("-h", "--help"):
            print("Usage: search [--tools] [--resources] [--skills] <query>")
            return 0
        else:
            terms.append(tok)
    if not kinds:
        kinds = {"tool", "resource", "skill"}
    query = " ".join(terms).lower()
    tokens = [w for w in query.split() if w]
    cat = json.loads(catalog_path.read_text(encoding="utf-8"))
    for entry in cat.get("entries") or []:
        if entry.get("kind") not in kinds:
            continue
        hay = f"{entry.get('server', '')} {entry.get('name', '')} {entry.get('path', '')} {entry.get('description', '')}".lower()
        if all(w in hay for w in tokens):
            print(entry["path"])
    return 0


def cmd_read(argv: list[str]) -> int:
    sock_path = Path(argv[0])
    rest = argv[1:]
    server = ""
    uri = ""
    i = 0
    while i < len(rest):
        if rest[i] == "--server" and i + 1 < len(rest):
            server = rest[i + 1]
            i += 2
        elif rest[i] in ("-h", "--help"):
            print("Usage: read-resource [--server NAME] <uri>")
            return 0
        else:
            uri = rest[i]
            i += 1
    if not uri:
        sys.stderr.write("Usage: read-resource [--server NAME] <uri>\n")
        return 2
    resp = rpc_call(sock_path, {"op": "read_resource", "server": server, "uri": uri})
    if not resp.get("ok"):
        sys.stderr.write(json.dumps({"error": resp.get("error")}) + "\n")
        return 1
    sys.stdout.buffer.write(base64.b64decode(resp["b64"]))
    return 0


def _load_config_specs(cfg_path: Path) -> list[ServerSpec]:
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    servers = raw.get("servers") or raw.get("mcpServers") or {}
    specs: list[ServerSpec] = []
    for name, cfg in servers.items():
        if cfg.get("disabled"):
            continue
        if "command" in cfg:
            cmd = cfg["command"]
            argv = [cmd, *(cfg.get("args") or [])] if isinstance(cmd, str) else list(cmd)
            specs.append(ServerSpec(
                name=name,
                uri="stdio://",
                command=argv,
                env=cfg.get("env"),
                cwd=cfg.get("cwd"),
                extra_resources=cfg.get("resources"),
            ))
        elif "url" in cfg or "uri" in cfg:
            specs.append(ServerSpec(
                name=name,
                uri=str(cfg.get("url") or cfg.get("uri")),
                bearer_token_env=cfg.get("bearer_token_env"),
                extra_resources=cfg.get("resources"),
            ))
    return specs


def _parse_mount_args(argv: list[str]) -> tuple[Path, list[ServerSpec], bool]:
    daemonize = False
    cfg_path: Path | None = None
    mountpoint: Path | None = None
    specs: list[ServerSpec] = []

    i = 0
    # Optional leading flags
    while i < len(argv) and argv[i] in ("--daemon", "-d", "--config"):
        if argv[i] in ("--daemon", "-d"):
            daemonize = True
            i += 1
        elif argv[i] == "--config":
            cfg_path = Path(argv[i + 1]).expanduser()
            i += 2

    if cfg_path is not None:
        if i >= len(argv):
            raise ValueError("missing mountpoint after --config")
        mountpoint = Path(argv[i]).expanduser()
        return mountpoint, _load_config_specs(cfg_path), daemonize

    # Multi-server mode: mount <mountpoint> --server NAME URI ...
    if i + 1 < len(argv) and argv[i + 1] == "--server":
        mountpoint = Path(argv[i]).expanduser()
        i += 1
        while i < len(argv):
            if argv[i] != "--server":
                raise ValueError(f"expected --server, got {argv[i]!r}")
            name, uri = argv[i + 1], argv[i + 2]
            i += 3
            bearer = None
            resources: list[str] = []
            cmd: list[str] | None = None
            while i < len(argv) and argv[i] != "--server":
                if argv[i] == "--bearer-token-env":
                    bearer = argv[i + 1]
                    i += 2
                elif argv[i] == "--resource":
                    resources.append(argv[i + 1])
                    i += 2
                elif argv[i] == "--command":
                    i += 1
                    cmd = []
                    while i < len(argv) and argv[i] != "--server":
                        cmd.append(argv[i])
                        i += 1
                else:
                    raise ValueError(f"unexpected option {argv[i]!r}")
            specs.append(ServerSpec(name=name, uri=uri, command=cmd, bearer_token_env=bearer, extra_resources=resources))
        return mountpoint, specs, daemonize

    # Single-server mode: mount <URI> <mountpoint> [--resource URI] [-- cmd...]
    if i + 1 >= len(argv):
        raise ValueError("Usage: mcpfs mount [--daemon] [--config FILE] <URI> <mountpoint> [-- cmd...]")
    uri = argv[i]
    mountpoint = Path(argv[i + 1]).expanduser()
    i += 2
    resources = []
    cmd = None
    while i < len(argv):
        if argv[i] == "--":
            cmd = argv[i + 1 :]
            break
        if argv[i] == "--resource":
            resources.append(argv[i + 1])
            i += 2
        else:
            raise ValueError(f"unexpected argument {argv[i]!r}")
    specs.append(ServerSpec(
        name="default",
        uri=uri,
        command=cmd,
        bearer_token_env="MCPFS_BEARER_TOKEN" if os.environ.get("MCPFS_BEARER_TOKEN") else None,
        extra_resources=resources,
    ))
    return mountpoint, specs, daemonize


def cmd_mount(argv: list[str]) -> int:
    mountpoint, specs, daemonize = _parse_mount_args(argv)
    if not specs:
        raise ValueError("no MCP servers configured to mount")
    if daemonize:
        # Relaunch without --daemon in background, wait until socket answers status
        fg_argv = [a for a in argv if a not in ("--daemon", "-d")]
        log_dir = Path.home() / "Library" / "Logs" / "righthand"
        log_dir.mkdir(parents=True, exist_ok=True)
        log = open(log_dir / "mcpfs.log", "ab")
        subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).resolve()), "mount", *fg_argv],
            stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
        )
        sock = mountpoint.resolve() / ".mcpfs" / "sock"
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if sock.exists():
                try:
                    st = rpc_call(sock, {"op": "status"}, timeout=2.0)
                    if st.get("ok"):
                        print(json.dumps(st))
                        return 0
                except OSError:
                    pass
            time.sleep(0.2)
        sys.stderr.write(f"mcpfs daemon failed to become ready (see {log_dir / 'mcpfs.log'})\n")
        return 1

    d = MountDaemon(mountpoint, specs)
    d.start()
    print(f"mounted {len(d.servers)} server(s) at {d.mountpoint}", file=sys.stderr, flush=True)
    d.serve_forever()
    return 0


def cmd_unmount(argv: list[str]) -> int:
    if not argv:
        sys.stderr.write("Usage: mcpfs unmount <mountpoint>\n")
        return 2
    mp = Path(argv[0]).expanduser().resolve()
    pid_file = mp / ".mcpfs" / "pid"
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, signal.SIGTERM)
            for _ in range(30):
                try:
                    os.kill(pid, 0)
                    time.sleep(0.1)
                except ProcessLookupError:
                    break
        except (ValueError, ProcessLookupError):
            pass
    _clean_tree(mp)
    print(f"unmounted {mp}")
    return 0


def cmd_status(argv: list[str]) -> int:
    if not argv:
        sys.stderr.write("Usage: mcpfs status <mountpoint>\n")
        return 2
    mp = Path(argv[0]).expanduser().resolve()
    sock = mp / ".mcpfs" / "sock"
    if not sock.exists():
        print(json.dumps({"ok": False, "mounted": False, "mountpoint": str(mp)}))
        return 1
    try:
        st = rpc_call(sock, {"op": "status"}, timeout=3.0)
        print(json.dumps(st, indent=2))
        return 0 if st.get("ok") else 1
    except OSError as e:
        print(json.dumps({"ok": False, "mounted": False, "error": str(e)}))
        return 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(
            "mcpfs — native macOS MCP filesystem projection\n\n"
            "Commands:\n"
            "  mcpfs mount [--daemon] <URI> <mountpoint> [-- cmd...]\n"
            "  mcpfs mount [--daemon] <mountpoint> --server NAME URI [--command cmd...] ...\n"
            "  mcpfs mount [--daemon] --config <config.json> <mountpoint>\n"
            "  mcpfs unmount <mountpoint>\n"
            "  mcpfs status <mountpoint>"
        )
        return 0
    cmd, rest = args[0], args[1:]
    if cmd == "_invoke":
        return cmd_invoke(rest)
    if cmd == "_search":
        return cmd_search(rest)
    if cmd == "_read":
        return cmd_read(rest)
    if cmd == "mount":
        return cmd_mount(rest)
    if cmd == "unmount":
        return cmd_unmount(rest)
    if cmd == "status":
        return cmd_status(rest)
    sys.stderr.write(f"unknown command: {cmd}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

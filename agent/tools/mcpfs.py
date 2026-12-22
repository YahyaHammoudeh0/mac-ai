"""Righthand agent tools for discovering and calling mounted mcpfs servers on demand (minimal prompt tokens)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from core import tool

MCPFS_DIR = Path(os.environ.get("RIGHTHAND_MCPFS_DIR", str(Path.home() / ".local" / "state" / "righthand" / "mcpfs")))


if not (Path.home() / ".config" / "righthand" / "mcpfs.json").exists():
    from core import NotConfigured
    raise NotConfigured("no ~/.config/righthand/mcpfs.json; see mcpfs/ to mount other MCP servers' tools")


def _catalog() -> dict | None:
    p = MCPFS_DIR / ".mcpfs" / "catalog.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _resolve_tool(tool_path: str) -> Path | None:
    rel = tool_path.strip().lstrip("/")
    if not rel.startswith("tools/"):
        rel = f"tools/{rel}"
    p = (MCPFS_DIR / rel).resolve()
    try:
        p.relative_to(MCPFS_DIR.resolve())
    except ValueError:
        return None
    return p if p.is_file() and os.access(p, os.X_OK) else None


@tool(
    group="mcpfs",
    description=(
        "Find a tool of ANOTHER service that is connected to this Mac (for example WhatsApp), by keyword. Not for "
        "apps, files, web pages or anything else on the Mac: apps are opened with an action line ('> open Notes'). "
        "Returns matching paths like tools/<name> with one-line descriptions."
    ),
    params={"query": {"type": "string", "description": "Case-insensitive keyword (or empty string to list all)."}},
)
def mcpfs_search(query: str = "") -> str:
    cat = _catalog()
    if not cat:
        return f"error: mcpfs is not mounted at {MCPFS_DIR}"
    tokens = [w for w in (query or "").strip().lower().split() if w]
    lines = []
    for e in cat.get("entries") or []:
        if e.get("server") == "righthand":
            continue  # his own tools, which the model already has: finding them here sent it round in circles
        hay = f"{e.get('server', '')} {e.get('name', '')} {e.get('path', '')} {e.get('description', '')}".lower()
        if all(w in hay for w in tokens):
            desc = (e.get("description") or "").splitlines()[0][:110]
            lines.append(f"{e['path']} — {desc}" if desc else e["path"])
    return "\n".join(lines[:40]) if lines else ("nothing mounted matches. This only searches tools of OTHER services (such "
                                                 "as WhatsApp); apps are opened with an action line ('> open Notes'), and "
                                                 "your own tools are called directly")


@tool(
    group="mcpfs",
    description="Show the parameters and usage (--help) of one mounted mcpfs tool before calling it.",
    params={"tool": {"type": "string", "description": "Tool path or name from mcpfs_search, e.g. 'tools/list_allowed_chats'."}},
    required=["tool"],
)
def mcpfs_help(tool: str) -> str:
    p = _resolve_tool(tool)
    if not p:
        return f"error: mounted tool not found: {tool}"
    r = subprocess.run([str(p), "--help"], capture_output=True, text=True, timeout=15)
    return (r.stdout or r.stderr).strip()


@tool(
    group="mcpfs",
    action=True,
    description="Invoke a mounted mcpfs tool with a JSON object of arguments.",
    params={
        "tool": {"type": "string", "description": "Tool path or name from mcpfs_search, e.g. 'tools/list_allowed_chats'."},
        "arguments": {"type": "object", "description": "JSON object of parameters matching mcpfs_help."},
    },
    required=["tool"],
)
def mcpfs_run(tool: str, arguments: dict | None = None) -> str:
    own = tool.strip().rstrip("/").rsplit("/", 1)[-1]  # however the path to it is written
    if any(e.get("server") == "righthand" and e.get("name") == own for e in (_catalog() or {}).get("entries") or []):
        return (f"error: {own} is one of your own tools, not another service's: call it directly, and to open an app "
                "write an action line ('> open Notes')")
    p = _resolve_tool(tool)
    if not p:
        return f"error: mounted tool not found: {tool}"
    payload = json.dumps(arguments or {}, ensure_ascii=False)
    r = subprocess.run([str(p), payload], capture_output=True, text=True, timeout=120)
    out = (r.stdout or "").strip()
    err = (r.stderr or "").strip()
    if r.returncode != 0:
        return f"error (exit {r.returncode}): {err or out}"
    return out or "(ok)"

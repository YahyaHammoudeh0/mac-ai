"""Notes: search and read the user's folders of Markdown notes (Obsidian vaults included). Read-only.

Vaults are the ones Obsidian knows on this Mac (its obsidian.json) plus any folders listed under "vaults" in
~/.config/righthand/config.json, e.g. a vault synced from another machine.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from core import config, tool

# Obsidian's own list of vaults: macOS, Linux, and the Linux Flatpak
OBSIDIAN_JSONS = [Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json",
                  Path.home() / ".config" / "obsidian" / "obsidian.json",
                  Path.home() / ".var" / "app" / "md.obsidian.Obsidian" / "config" / "obsidian" / "obsidian.json"]
SKIP_DIRS = {".obsidian", ".git", ".trash", "attachments", "node_modules"}
_cache: dict = {"at": 0.0, "notes": []}


def vaults() -> list[Path]:
    paths: list[str] = list(config().get("vaults") or [])
    for f in OBSIDIAN_JSONS:
        try:
            paths += [v["path"] for v in json.loads(f.read_text()).get("vaults", {}).values()]
        except (OSError, ValueError, KeyError):
            pass
    out: list[Path] = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir() and p not in out:
            out.append(p)
    return out


if not vaults():
    from core import NotConfigured
    raise NotConfigured("no note folders yet; add one in Settings > Connections")


def _notes() -> list[tuple[Path, Path, float]]:
    """(vault, note path, mtime) for every Markdown note; rescanned at most every 30 s."""
    if time.time() - _cache["at"] > 30:
        notes = []
        for v in vaults():
            stack = [v]
            while stack:
                d = stack.pop()
                try:
                    entries = list(d.iterdir())
                except OSError:
                    continue
                for e in entries:
                    if e.is_dir():
                        if e.name not in SKIP_DIRS and not e.name.startswith("."):
                            stack.append(e)
                    elif e.suffix == ".md":
                        try:
                            notes.append((v, e, e.stat().st_mtime))
                        except OSError:
                            pass
        _cache.update(at=time.time(), notes=notes)
    return _cache["notes"]


def _label(vault: Path, note: Path) -> str:
    return f"{vault.name}/{note.relative_to(vault).with_suffix('')}"


def _in_vault(vault_name: str, v: Path) -> bool:
    return not vault_name or vault_name.lower() in v.name.lower()


@tool(group="notes", description=(
    "Search his notes (Markdown files in the folders he connected: project homes, daily logs, spikes, decisions, knowledge bases) for words or a "
    "phrase. Returns the best-matching notes with the matching lines. Use for anything about his projects, "
    "plans, decisions or what he wrote down. Follow up with notes_read."),
    params={"query": {"type": "string", "description": "Words or phrase to look for"},
            "vault": {"type": "string", "description": "Optional: only this vault (part of its name)"}},
    required=["query"])
def notes_search(query: str, vault: str = "") -> str:
    words = [w for w in re.split(r"\W+", query.lower()) if len(w) > 1]
    if not words:
        return "Give some words to search for."
    scored = []
    for v, p, mtime in _notes():
        if not _in_vault(vault, v):
            continue
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        low, name = text.lower(), _label(v, p).lower()
        hits = {w: low.count(w) for w in words}
        found = sum(1 for w in words if hits[w] or w in name)
        if found < max(1, len(words) - 1):
            continue
        score = found * 100 + sum(min(c, 5) for c in hits.values()) + 40 * sum(w in name for w in words)
        score += 10 if time.time() - mtime < 14 * 86400 else 0
        lines = [l.strip() for l in text.splitlines() if l.strip() and any(w in l.lower() for w in words)]
        lines.sort(key=lambda l: -sum(w in l.lower() for w in words))
        scored.append((score, mtime, _label(v, p), lines[:3]))
    scored.sort(reverse=True)
    out = []
    for _, mtime, label, lines in scored[:8]:
        out.append(f"{label}  (modified {time.strftime('%Y-%m-%d', time.localtime(mtime))})")
        out += [f"  {l[:240]}" for l in lines]
    return "\n".join(out) or "No notes match."


@tool(group="notes", description="Read one of his notes. Long notes come in parts: pass `part` 2, 3… to continue.",
      params={"note": {"type": "string", "description": "Note name or path from notes_search / notes_recent (or part of it)"},
              "part": {"type": "integer", "description": "Which part of a long note, starting at 1"}},
      required=["note"])
def notes_read(note: str, part: int = 1) -> str:
    want = note.lower().removesuffix(".md").strip("/")
    cands = [(v, p) for v, p, _ in _notes() if want in _label(v, p).lower()]
    if not cands:
        return f"No note matches {note!r}."
    v, p = min(cands, key=lambda c: len(_label(*c)))  # closest name
    text = p.read_text(errors="replace")
    size, part = 5200, max(1, int(part))
    chunk = text[(part - 1) * size: part * size]
    parts = (len(text) + size - 1) // size
    head = f"{_label(v, p)}" + (f"  (part {part} of {parts})" if parts > 1 else "")
    return f"{head}\n\n{chunk}" if chunk else f"{head}: no part {part}."


@tool(group="notes", description=(
    "List his notes changed most recently, newest first. Use for 'what have I been working on', "
    "'what's new in my notes', or to find today's project logs."),
    params={"days": {"type": "integer", "description": "How many days back, default 7"},
            "vault": {"type": "string", "description": "Optional: only this vault (part of its name)"}})
def notes_recent(days: int = 7, vault: str = "") -> str:
    since = time.time() - max(1, int(days)) * 86400
    rows = sorted(((m, _label(v, p)) for v, p, m in _notes() if m >= since and _in_vault(vault, v)), reverse=True)
    if not rows:
        return f"No notes changed in the last {days} days. Vaults: {', '.join(v.name for v in vaults()) or 'none'}."
    return "\n".join(f"- {time.strftime('%Y-%m-%d %H:%M', time.localtime(m))}  {label}" for m, label in rows[:40])


@tool(group="notes", action=True, description=(
    "Open one of his notes on screen (in Obsidian if it is in an Obsidian vault, otherwise in the app that opens Markdown files). Use when he asks to open, show or go to a note."),
      params={"note": {"type": "string", "description": "Note name or path from notes_search / notes_recent (or part of it)"}},
      required=["note"])
def notes_open(note: str) -> str:
    import subprocess
    from urllib.parse import quote
    want = note.lower().removesuffix(".md").strip("/")
    cands = [(v, p) for v, p, _ in _notes() if want in _label(v, p).lower()]
    if not cands:
        return f"error: no note matches {note!r}. Find its name with notes_search first."
    v, p = min(cands, key=lambda c: len(_label(*c)))
    if (v / ".obsidian").is_dir():
        subprocess.run(["/usr/bin/open", f"obsidian://open?path={quote(str(p))}"], check=True, timeout=15)
        return f"Opened {_label(v, p)} in Obsidian."
    subprocess.run(["/usr/bin/open", str(p)], check=True, timeout=15)  # a plain folder of notes
    return f"Opened {_label(v, p)}."

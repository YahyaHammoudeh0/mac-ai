# righthand: platform=darwin role=hub
"""What takes up the disks, and clearing what is made again by itself (agent/storage.py), for the model."""
from __future__ import annotations

import os
import threading
import time

import core
import storage
from core import tool
from storage import gb, short

storage.start()


def _day(at: float) -> str:
    days = int((time.time() - at) / storage.DAY)
    return "today" if days < 1 else "yesterday" if days < 2 else f"{days} days ago" if days < 60 else f"{days // 30} months ago"


def _here_only() -> None:
    if getattr(core._run_state, "remote", False):
        raise RuntimeError("This is for the Mac itself, not for another device.")


def _inside(state: dict, folder: str) -> str:
    """One folder, from the measurement or, when that has nothing on it, measured now."""
    sizes, by_name = state["sizes"], "/" not in folder and folder != "~"
    folder = os.path.realpath(os.path.expanduser(folder)).rstrip("/") or "/"
    if by_name and folder not in sizes:
        named = sorted((p for p in sizes if os.path.basename(p).lower() == os.path.basename(folder).lower()), key=lambda p: -sizes[p])
        folder = named[0] if named else folder
    if folder in sizes:
        inside = storage.children(sizes, folder)
        whole = sizes[folder]
    elif folder == "/" or folder in {d["path"] for d in storage.mounts()}:
        return ""   # a whole disk is what the answer without a folder is about
    else:
        guarded = storage.would_ask(folder)
        parts: dict[str, int] = {}   # a folder that was measured in parts, as the home folder and its Library are
        for p, kb in sizes.items():
            if p.startswith(folder + "/") and not any(str(a) in sizes for a in storage.Path(p).parents):
                part = folder + "/" + p[len(folder) + 1:].split("/")[0]
                parts[part] = parts.get(part, 0) + kb
        if parts:
            inside = sorted(parts.items(), key=lambda x: -x[1])
            whole = sum(parts.values())
        elif guarded:
            return f"macOS keeps Righthand out of {short(guarded)}, so {short(folder)} cannot be measured."
        elif not os.path.isdir(folder):
            raise RuntimeError(f"There is no folder {short(folder)}. Use a path from the answer without `folder`.")
        else:
            found = storage.measure(storage.Path(folder), seconds=25)
            if not found or folder not in found:
                return (f"{short(folder)} has nothing large in it (less than {storage.LARGE} MB)." if found is not None else
                        f"{short(folder)} takes too long to measure by itself.")
            inside, whole = storage.children(found, folder), found[folder]
    rest = whole - sum(kb for _, kb in inside)
    out = [f"{short(folder)}: {gb(whole)}. In it:"] + [f"- {storage.called(p) or os.path.basename(p)}: {gb(kb)}" for p, kb in inside[:25]]
    if len(inside) > 25:
        out.append(f"- {len(inside) - 25} more like these, {gb(sum(kb for _, kb in inside[25:]))} together")
    if rest > 1e5:
        out.append(f"- everything else, each under {storage.LARGE} MB: {gb(rest)}")
    left = [p for p in state["left"] if p.startswith(folder + "/")]
    if left:
        out.append("- not measured, as macOS keeps Righthand out: " + ", ".join(os.path.basename(p) for p in left[:8]))
    return "\n".join(out)


@tool(group="mac", description=(
    "What takes up the room on his disks, this Mac's and those plugged in: how full each is, the largest folders, what has "
    "grown, what can be cleared safely and what is worth a look. Use it for anything about storage, disk space or a full "
    "disk, and never System Settings, which counts nearly every file as \"Documents\". Then tell him where the room goes and "
    "what he could do, largest first, with sizes."),
    params={"folder": {"type": "string", "description": "Only to look further into one folder: its path as an earlier answer gave it"},
            "models": {"type": "boolean", "description": "true for all AI models on this Mac: size, when each was downloaded and last opened, and which ones Righthand runs on"}})
def storage_look(folder: str = "", models: bool = False) -> str:
    _here_only()
    state = storage.current(tell=core.working)
    if models is True:
        return _models(state["sizes"])
    if folder.strip():
        one = _inside(state, folder.strip())
        if one:
            return one
    disks, sizes = storage.mounts(), state["sizes"]
    out = [f"Measured {time.strftime('%A %H:%M', time.localtime(state['at']))}." + (
        f" STILL MEASURING {len(state['missing'])} folders, so the sizes below are not all there is. Say so, and that he can ask again in a few "
        f"minutes: {', '.join(short(p) for p in state['missing'][:6])}." if state["missing"] else "")]
    for d in disks:
        used = d["size"] - d["free"]
        out.append(f"\n{d['name']} ({d['path']}): {d['free'] / storage.GB:.1f} GB free of {d['size'] / storage.GB:.0f} GB.")
        for path, kb in storage.tops(sizes, d["path"], disks)[:9]:
            at = storage.telling(sizes, path)
            inside = [f"{storage.called(p)} {gb(k)}" for p, k in storage.children(sizes, at)[:3] if k > 1e6 and storage.called(p)]
            out.append(f"- {short(at)}: {gb(kb)}" + (f" ({', '.join(inside)})" if inside else ""))
        left = [p for p in state["left"] if storage.disk_of(p, disks) == d["path"]]
        late = [p for p in state.get("late") or [] if storage.disk_of(p, disks) == d["path"]]
        if late:
            out.append(f"- took too long to measure this time, so their size is from before or missing: {', '.join(short(p) for p in late[:6])}")
        rest = used / 1024 - state["totals"].get(d["path"], 0)
        if left and rest > 5e6 and not state["missing"]:
            out.append(f"- not measured: about {gb(rest)}. That is macOS itself and what it keeps Righthand out of: "
                       + ", ".join(os.path.basename(p) for p in left[:8]) + ("" if len(left) <= 8 else " and others"))
    more = storage.grown(state)
    if more:
        out.append("\nGrown since " + time.strftime("%A %d %B", time.localtime(more[0][2])) + ": " + "; ".join(f"{short(p)} by {gb(kb)}" for p, kb, _ in more[:4]))
    clear = storage.clearable(sizes)
    if clear:
        total = sum(c["kb"] for c in clear)
        out.append(f"\nSafe to clear, {gb(total)} in all: results of building programs, made again at the next build (which then takes longer). "
                   "storage_clear deletes them once he says yes:")
        out += [f"- {short(c['path'])}: {gb(c['kb'])}, last built {_day(c['built'])}" for c in clear[:8]] + ([f"- and {len(clear) - 8} smaller"] if len(clear) > 8 else [])
    look = storage.worth_a_look(sizes)
    for what, title in (("models", "AI models (can be downloaded again)"), ("machines", "Disks of virtual machines (what is in them would be lost)"),
                        ("archives", "Archives and installers")):
        large = [x for x in look[what] if x[1] > 1e6][:6 if what == "models" else 4]
        if what == "models" and len(look[what]) > len(large):
            title += f", the largest of {len(look[what])}; storage_look with models=true lists them all"
        if large:
            out.append(f"\n{title}:")
            out += [f"- {short(p)}{' (' + storage.models_in(p) + ')' if what == 'models' and storage.models_in(p) else ''}: {gb(kb)}, last opened {_day(at)}{', RIGHTHAND ITSELF RUNS ON IT: to be kept' if what == 'models' and storage.ours(p) else ''}" for p, kb, at in large]
    if any(x[1] > 1e6 for v in look.values() for x in v):
        out.append("\nOnly he knows which of these he needs. What he tells you to delete, storage_trash moves to the Trash.")
    text = "\n".join(out)
    return text if len(text) < core.MAX_RESULT_CHARS else text[:core.MAX_RESULT_CHARS - 60].rsplit("\n", 1)[0] + "\n(More: ask for one folder.)"


def _models(sizes: dict[str, int]) -> str:
    out = ["AI models on this Mac, largest first:"]
    for p, kb, at in storage.worth_a_look(sizes)["models"]:
        try:
            made = time.strftime("%d %B %Y", time.localtime(os.stat(p).st_birthtime))
        except (OSError, AttributeError):
            made = "?"
        several = storage.models_in(p)
        out.append(f"- {short(p)}{' (' + several + ')' if several else ''}: {gb(kb)}, downloaded {made}, last opened {_day(at)}"
                   + (", RIGHTHAND ITSELF RUNS ON IT: to be kept" if storage.ours(p) else ""))
    if len(out) == 1:
        return "No AI models were found on this Mac's disks."
    return "\n".join(out[:40]) + ("\nWhen he speaks of old and new ones, go by the dates. storage_trash moves those he names to the Trash; if it is not "
                                 "clear which he means, ask, with their names.")


MOST = 20                      # folders on one card: more could not be read before saying yes
_agreed = threading.local()    # what he has said yes to, for the call that follows in the same thread and for no other


def chosen(folders: list[str] | None) -> list[dict]:
    """The folders he means, out of those that may be cleared; the largest of them when none is named."""
    can = storage.clearable(storage.known().get("sizes") or {})
    if folders is None:
        return can[:MOST]
    want = {os.path.realpath(os.path.expanduser(str(f).strip())) for f in ([folders] if isinstance(folders, str) else folders)}
    return [c for c in can if c["path"] in want][:MOST]


def _to_trash(items) -> tuple[list[str], list[str]]:
    """(the paths he may put in the Trash, why others may not). Only what a measurement found, by its whole path."""
    sizes, paths, left = storage.known().get("sizes") or {}, [], []
    for x in ([items] if isinstance(items, str) else items or [])[:MOST]:
        p = os.path.realpath(os.path.expanduser(str(x).strip())).rstrip("/")
        why = "is not among the large things that were measured" if p not in sizes else storage.may_go(p)
        if why:
            left.append(f"{short(p)} {why}")
        elif not any(p == q or p.startswith(q + "/") for q in paths):
            paths = [q for q in paths if not q.startswith(p + "/")] + [p]
    return paths, left


def preview(name: str, args: dict) -> str:
    """What the card says before anything goes: the folders themselves, whatever the model has told him. The call is held
    to those: args["card"], which is no argument of the tool's (service.py, risky_reason and agreed)."""
    if name == "storage_trash":
        paths, _ = _to_trash(args.get("items"))   # what may not go stays in the call, which says why
        args["card"] = paths
        sizes = storage.known().get("sizes") or {}
        return (f"This moves {gb(sum(sizes.get(p, 0) for p in paths))} to the Trash. The room comes free when you empty it.\n"
                + "\n".join(f"{short(p)}  {gb(sizes.get(p, 0))}" for p in paths)) if paths else ""
    which = chosen(args.get("folders") or None)
    args["folders"] = args["card"] = [c["path"] for c in which]
    if not which:
        return ""   # there is nothing to ask him about; the tool says so
    return (f"This deletes {gb(sum(c['kb'] for c in which))} of build results for good. They are made again when they are needed.\n"
            + "\n".join(f"{short(c['path'])}  {gb(c['kb'])}" for c in which))


def agreed(name: str, args: dict) -> None:
    _agreed.paths = (name, frozenset(args.get("card") or []))


def _yes(name: str) -> frozenset:
    """What he has said yes to for this very call. Used once."""
    said, _agreed.paths = getattr(_agreed, "paths", None), None
    return said[1] if said and said[0] == name else frozenset()


ASK_FIRST = "he has to see what goes and say yes first, which works only when he asks in the notch."


@tool(group="mac", action=True, description=(
    "Move large files or folders that he names (an old AI model, a disk image, an archive, a project he no longer needs) to the Trash. "
    "Use this for 'delete', 'remove' or 'throw away' of anything storage_look shows, never dragging. He sees what goes and "
    "says yes first, so call it at once with what he named. It answers with what was really moved: say that and nothing more, and "
    "that the room comes free when he empties the Trash."),
    params={"items": {"type": "array", "items": {"type": "string"}, "description": "Full paths as storage_look gave them"}}, required=["items"])
def storage_trash(items: list[str]) -> str:
    _here_only()
    yes = _yes("storage_trash")
    paths, left = _to_trash(items)
    if not paths:
        raise RuntimeError(f"Nothing was moved: {'; '.join(left) or 'no path was given'}.")
    paths = [p for p in paths if p in yes]
    if not paths:
        raise RuntimeError(f"Nothing was moved: {ASK_FIRST}")
    sizes = dict(storage.known().get("sizes") or {})
    done, more = storage.trash(paths, tell=core.working)
    left += more
    if not done:
        raise RuntimeError(f"Nothing was moved: {'; '.join(left)}.")
    return (f"Moved to the Trash ({gb(sum(sizes.get(p, 0) for p in done))}): {', '.join(short(p) for p in done)}. The room comes free when he empties the Trash."
            + (f" NOT moved: {'; '.join(left)}." if left else ""))


@tool(group="mac", action=True, description=(
    "Delete build results that storage_look lists as safe to clear, for good. Only when he has asked for it or agreed. He is "
    "shown what goes and says yes first."),
    params={"folders": {"type": "array", "items": {"type": "string"}, "description": "Paths from the \"Safe to clear\" list; leave out for all of them"}})
def storage_clear(folders: list[str] | None = None) -> str:
    _here_only()
    yes = _yes("storage_clear")
    which = chosen(folders or [])
    if not which:
        raise RuntimeError("None of those is on the list of what is safe to clear. Look with storage_look first; anything else he deletes himself in Finder.")
    which = [c for c in which if c["path"] in yes]
    if not which:
        raise RuntimeError(f"Nothing was deleted: {ASK_FIRST}")
    freed, done, left = storage.clear(which, tell=core.working)
    return ((f"Cleared {len(done)} folder{'' if len(done) == 1 else 's'}: {freed / storage.GB:.0f} GB came free." if done else "Nothing was cleared.")
            + (f" Left alone: {'; '.join(left[:6])}." if left else "")
            + "".join(f" {d['name']} now has {d['free'] / storage.GB:.0f} GB free." for d in storage.mounts() if done))

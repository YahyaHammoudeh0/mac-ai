"""What takes up the room on this Mac's disks, measured, and clearing away what is made again by itself.

System Settings lumps nearly every file under "Documents" and says nothing about other disks. So the disks are measured
here with du, several folders at a time, and what is large is kept (~/Library/Caches/righthand/storage.json), with a few
earlier measurements to say what has grown. It is measured when he asks, and once a day for two weeks after that, so that
the next answer is there at once.

macOS guards some folders (Documents, Photos, other apps' data) and would ask about each. Nothing here may make it ask:
a question on screen can hold up every service that runs from an external disk (docs/NOTES.md, The external-drive trap).
What macOS would ask about is left out, and the answer says so.

Only two kinds of folder are ever deleted for good, both made again by the tools that made them: what Rust's cargo
builds, and Xcode's. Only those that a measurement found, never one named by the model; each is looked at again just
before, and one that was used in the last day or is in use is left alone. Other large things he names (an old model, a
disk image) go to the Trash, from where he can take them back, unless Righthand or macOS needs them (may_go).
"""
from __future__ import annotations

import ctypes
import json
import os
import plistlib
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import core

HOME = Path.home()
FILE = HOME / "Library" / "Caches" / "righthand" / "storage.json"
REPO = Path(__file__).resolve().parent.parent
GB = 1e9             # as Finder and System Settings count
LARGE = 256          # MB: smaller things are not kept
AT_ONCE = 8          # folders measured at the same time
DAY = 86400
FRESH = 3600         # seconds for which an answer needs no new measurement
LOW = 5 * GB         # with less room than this he is told
KEPT = 8             # earlier measurements

_lock = threading.Lock()
_scan: "Scan | None" = None
_state: dict | None = None               # the newest measurement; in memory too, as the disk may be the one that is full
_gone: list[tuple[float, str]] = []      # (when, path) of what was cleared: a measurement begun before that still has it
_tried = 0.0                             # when it was last measured by itself
_warned: dict[str, float] = {}


# ---------------------------------------------------------------------------------------------- what macOS allows

def allowed(service: str) -> bool:
    """May this process read there without macOS asking? This looks the answer up and never asks. False when unsure."""
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        tcc = ctypes.CDLL("/System/Library/PrivateFrameworks/TCC.framework/TCC")
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        tcc.TCCAccessPreflight.restype = ctypes.c_int
        tcc.TCCAccessPreflight.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        name = cf.CFStringCreateWithCString(None, f"kTCCService{service}".encode(), 0x08000100)
        try:
            return tcc.TCCAccessPreflight(name, None) == 0
        finally:
            cf.CFRelease(name)
    except (OSError, AttributeError):
        return False


# Folders macOS asks about, and what it calls them. None: only Full Disk Access opens them.
GUARDED = {
    "Desktop": "SystemPolicyDesktopFolder", "Documents": "SystemPolicyDocumentsFolder", "Downloads": "SystemPolicyDownloadsFolder",
    "Pictures": None, "Movies": None, "Music": None, ".Trash": None,
    "Library/Containers": None, "Library/Group Containers": None, "Library/Daemon Containers": None, "Library/Mobile Documents": None,
    "Library/CloudStorage": None, "Library/Mail": None, "Library/Messages": None, "Library/Safari": None, "Library/Calendars": None,
    "Library/Photos": None, "Library/Application Support/AddressBook": None, "Library/Application Support/CallHistoryDB": None,
    "Library/Application Support/MobileSync": None, "Library/Application Support/CloudDocs": None,
    "Library/Application Support/FileProvider": None, "Library/Application Support/com.apple.TCC": None,
}


def _plain(path: str) -> str:
    """A path as macOS sees it: the same folder in other letters, or by its long way round, is the same folder."""
    p = path.casefold().rstrip("/") + "/"
    return p[len("/system/volumes/data"):] if p.startswith("/system/volumes/data/") else p


def would_ask(path: str) -> str:
    """The folder macOS would ask about if this one were measured: one that it is in, or that is in it. "" when none."""
    if allowed("SystemPolicyAllFiles"):
        return ""
    here = _plain(path)
    for at, service in GUARDED.items():
        there = _plain(str(HOME / at))
        if (here.startswith(there) or there.startswith(here)) and not (service and allowed(service)):
            return str(HOME / at)
    if here.startswith("/volumes/"):
        disk = next((d["path"] for d in mounts() if d["path"] != "/" and here.startswith(_plain(d["path"]))), "")
        if not disk or not allowed("SystemPolicyRemovableVolumes"):
            return "/".join(path.split("/")[:3])
    return ""


# ---------------------------------------------------------------------------------------------- the disks

def mounts() -> list[dict]:
    """This Mac's own disk and the ones plugged into it: [{"name", "path", "size", "free"}]. No servers, no disk images."""
    out = [{"name": "This Mac", "path": "/"}]
    try:
        table = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        table = ""
    for m in re.finditer(r"^/dev/\S+ on (/Volumes/.+) \((\w+), ([^)]*)\)$", table, flags=re.M):
        if "local" in m.group(3) and "read-only" not in m.group(3) and "nobrowse" not in m.group(3) and Path(m.group(1)).name != "Recovery":
            out.append({"name": Path(m.group(1)).name, "path": m.group(1)})
    for v in list(out):
        try:
            s = os.statvfs("/System/Volumes/Data" if v["path"] == "/" and os.path.isdir("/System/Volumes/Data") else v["path"])
        except OSError:
            out.remove(v)
            continue
        v.update(size=s.f_blocks * s.f_frsize, free=s.f_bavail * s.f_frsize)
    return out


def _inside(folder: Path) -> list[Path]:
    try:
        # a server's folder or another disk that shows up in here is not this disk's, and macOS may ask about it
        return sorted(Path(e.path) for e in os.scandir(folder) if not e.is_symlink() and not os.path.ismount(e.path))
    except OSError:
        return []


def places(disk: str) -> tuple[list[Path], list[str]]:
    """What to measure one by one on a disk, and what is left out because macOS would ask."""
    everything = allowed("SystemPolicyAllFiles")
    if disk != "/":
        return (_inside(Path(disk)), []) if everything or allowed("SystemPolicyRemovableVolumes") else ([], [disk])
    out, left = [], []

    def add(folder: Path, open_up: tuple = ()) -> None:
        for p in _inside(folder):
            at = str(p.relative_to(HOME))
            if at in GUARDED and not everything and not (GUARDED[at] and allowed(GUARDED[at])):
                left.append(str(p))
            elif at in open_up:
                add(p, open_up)
            else:
                out.append(p)

    add(HOME, ("Library", "Library/Application Support"))
    out += [p for p in map(Path, ("/Applications", "/Library", "/opt", "/usr/local", "/Users/Shared", "/private/var/folders",
                                  "/private/var/vm", "/private/tmp")) if p.is_dir() and not p.is_symlink()]
    return out, left


# ---------------------------------------------------------------------------------------------- measuring

class Scan:
    """One measurement of all disks. What is ready can be read while the rest is still being measured."""

    def __init__(self, gently: bool = False) -> None:
        self.at = time.time()
        self.gently = gently        # by itself in the background: it gives way to everything else
        self.sizes: dict[str, int] = {}   # path -> KB, of all that is large
        self.totals: dict[str, int] = {}  # measured on each disk, KB, small things included
        self.left: list[str] = []
        self.late: list[str] = []         # took too long: the size from the time before stands
        self.todo: dict[str, str] = {}    # still being measured: path -> disk
        self.ready = threading.Event()
        self.failed = ""

    def run(self) -> None:
        try:
            jobs = []
            for d in mounts():
                here, left = places(d["path"])
                self.left += left
                self.totals[d["path"]] = 0
                jobs += [(p, d["path"]) for p in here]
            self.todo = {str(p): disk for p, disk in jobs}
            with ThreadPoolExecutor(2 if self.gently else AT_ONCE) as pool:
                list(pool.map(lambda j: self._one(*j), jobs))
            keep(self)
        except Exception as e:  # noqa: BLE001
            self.failed = str(e)
            core.log(f"storage: not measured ({type(e).__name__}: {e})")
        finally:
            self.ready.set()

    def so_far(self) -> dict:
        with _lock:
            now = {"at": self.at, "sizes": dict(self.sizes), "totals": dict(self.totals), "left": list(self.left), "late": list(self.late), "missing": sorted(self.todo)}
        return without(now, [p for at, p in _gone if at > self.at])

    def _one(self, place: Path, disk: str) -> None:
        found = measure(place, self.gently, 4 * 3600 if self.gently else 3600)
        late = found is None
        if found is None:
            before = (_load().get("sizes") or {}).items()
            found = {p: kb for p, kb in before if p == str(place) or p.startswith(f"{place}/")}
        with _lock:
            self.late += [str(place)] if late else []
            self.sizes.update({p: kb for p, kb in found.items() if kb >= LARGE * 1024})
            self.totals[disk] += found.get(str(place), 0)
            self.todo.pop(str(place), None)


def _lines(cmd: list[str], seconds: float):
    """What a program says, line by line, without keeping it. TimeoutError when it takes longer than that."""
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 20) as p:
        late = threading.Event()
        clock = threading.Timer(seconds, lambda: (late.set(), p.kill()))
        clock.daemon = True
        clock.start()
        try:
            for line in p.stdout:
                yield line.rstrip(b"\n")
        finally:
            clock.cancel()
            p.kill()
    if late.is_set():
        raise TimeoutError


def measure(place: Path, gently: bool = False, seconds: float = 3600) -> dict[str, int] | None:
    """All that is large in a folder, at any depth, files too ({path: KB}); None when it took too long. A folder with
    nothing large in it has no entry."""
    cmd = (["/usr/sbin/taskpolicy", "-b"] if gently else []) + ["/usr/bin/du", "-xka", "-t", f"{LARGE}M", str(place)]
    top, found, least = os.fsencode(place), {}, LARGE * 1024
    try:
        for line in _lines(cmd, seconds):
            # macOS 15 takes no notice of -t and lists every file: what is small is dropped here, as it comes, not kept
            kb, _, path = line.partition(b"\t")
            if kb.isdigit() and int(kb) >= least and (path == top or path.startswith(top + b"/")):
                found[os.fsdecode(path)] = int(kb)
    except (OSError, TimeoutError):
        return None
    # A name can have a line break in it, and what follows then reads like a line of du's own. A folder is never smaller
    # than what is in it, so a line whose folder is not there, or is smaller, was not du's.
    return {p: kb for p, kb in found.items() if p == str(place) or found.get(os.path.dirname(p), 0) >= kb}


def _load() -> dict:
    """The newest measurement, or {}."""
    global _state
    if _state is None:
        try:
            d = json.loads(FILE.read_text())
            _state = d if isinstance(d.get("sizes"), dict) else {}
        except (OSError, ValueError, AttributeError):
            _state = {}
    return _state


def _save(state: dict) -> None:
    global _state
    _state = state
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_name(FILE.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.replace(tmp, FILE)
    except OSError as e:
        core.log(f"storage: kept in memory only ({e.strerror or e})")


def without(state: dict, gone: list[str]) -> dict:
    """A measurement without folders that have been deleted since; the folders around them are smaller by as much."""
    sizes, totals = dict(state["sizes"]), dict(state["totals"])
    for g in gone:
        kb = sizes.get(g)
        if kb is None:
            continue
        sizes = {p: n - kb if g.startswith(p + "/") else n for p, n in sizes.items() if p != g and not p.startswith(g + "/")}
        disk = max((d for d in totals if g.startswith(d.rstrip("/") + "/")), key=len, default="")
        if disk:
            totals[disk] -= kb
    return {**state, "sizes": sizes, "totals": totals}


def keep(scan: Scan) -> None:
    old = _load()
    before = old.get("before") or []
    if old.get("sizes") and (not before or old["at"] - before[-1]["at"] > DAY / 2):
        most = sorted(old["sizes"].items(), key=lambda kv: -kv[1])[:600]
        before = (before + [{"at": old["at"], "sizes": dict(most)}])[-KEPT:]
    _save({**scan.so_far(), "asked": old.get("asked", 0), "before": before})
    core.log(f"storage: measured in {time.time() - scan.at:.0f} s, {len(scan.sizes)} large things, {len(scan.left)} folders left out, {len(scan.late)} too slow")


def begin(gently: bool = False) -> Scan:
    """The measurement that is running, or a new one."""
    global _scan
    with _lock:
        if _scan is None or _scan.ready.is_set():
            _scan = Scan(gently)
            threading.Thread(target=_scan.run, name="storage", daemon=True).start()
        return _scan


def known() -> dict:
    """What has been measured, without measuring: the newest measurement, or what the first one has so far. {} for nothing."""
    state = _load() or (_scan.so_far() if _scan else {})
    return still_there(state) if state else {}


def still_there(state: dict) -> dict:
    """Without what he has moved or deleted himself since."""
    gone: list[str] = []
    for p in sorted(state["sizes"]):   # a folder comes before what is in it
        if not (gone and p.startswith(gone[-1] + "/")) and not os.path.lexists(p):
            gone.append(p)
    return without(state, gone) if gone else state


def current(wait: float = 45, tell=lambda words: None) -> dict:
    """The newest measurement, {"at", "sizes", "totals", "left", "before", "missing": what is still being measured}. One
    older than an hour is measured again meanwhile. Without any, what is ready after a while."""
    state = _load()
    if state:
        _save({**state, "asked": time.time()})
        if time.time() - state["at"] > FRESH:
            begin()
        return {**still_there(state), "missing": []}
    scan, until = begin(), time.time() + wait
    tell("Measuring the disks")
    while not scan.ready.wait(2) and time.time() < until:
        pass
    if scan.failed:
        raise RuntimeError(f"The disks could not be measured: {scan.failed}")
    if _load():   # it was finished meanwhile
        _save({**_load(), "asked": time.time()})
    return {**scan.so_far(), "before": []}


# ---------------------------------------------------------------------------------------------- understanding it

def disk_of(path: str, disks: list[dict]) -> str:
    return max((d["path"] for d in disks if d["path"] != "/" and (path + "/").startswith(d["path"] + "/")), key=len, default="/")


def children(sizes: dict[str, int], folder: str) -> list[tuple[str, int]]:
    """What is directly in a folder and large, largest first."""
    top = folder.rstrip("/") + "/"
    return sorted(((p, kb) for p, kb in sizes.items() if p.startswith(top) and "/" not in p[len(top):]), key=lambda x: -x[1])


CODE = re.compile(r"[0-9a-f]{2}|[0-9a-f]{16,}|[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}")


def called(path: str) -> str:
    """What to call a file or folder: its name, a simulated phone by its own; "" for one named by a code."""
    name = os.path.basename(path)
    if not CODE.fullmatch(name):
        return short(name)
    try:
        with open(os.path.join(path, "device.plist"), "rb") as f:
            phone = plistlib.load(f)
        return f"{phone['name']}, {str(phone['runtime']).rsplit('.', 1)[-1].replace('-', ' ', 1).replace('-', '.')}"
    except (OSError, ValueError, KeyError, plistlib.InvalidFileException):
        return ""


def telling(sizes: dict[str, int], path: str) -> str:
    """The folder worth naming: while one thing in it is nearly all of it, that one."""
    while True:
        inside = children(sizes, path)
        if not inside or inside[0][1] < 0.85 * sizes[path] or not os.path.isdir(inside[0][0]) or os.path.basename(inside[0][0]) in ("blobs", "T") \
                or not called(inside[0][0]):
            return path
        path = inside[0][0]


def tops(sizes: dict[str, int], disk: str, disks: list[dict]) -> list[tuple[str, int]]:
    """The places a disk's room goes to, largest first: the outermost measured ones."""
    here = {p: kb for p, kb in sizes.items() if disk_of(p, disks) == disk}
    return sorted(((p, kb) for p, kb in here.items() if not any(str(a) in here for a in Path(p).parents)), key=lambda x: -x[1])


def kind(path: str) -> str:
    """"rust" or "xcode" for a folder of build results that its tool makes again, else ""."""
    p = Path(path)
    try:
        if p.is_symlink() or not p.is_dir() or not path.isprintable() or "\\" in path:  # lsof writes such names in a way of its own
            return ""
        if p.parent == HOME / "Library" / "Developer" / "Xcode" / "DerivedData" and (p / "info.plist").is_file():
            return "xcode"
        # cargo marks its folder with both; a folder with a project in it is not one, whatever lies beside
        if (p / ".rustc_info.json").is_file() and (p / "CACHEDIR.TAG").is_file() and not any((p / f).exists() for f in (".git", "Cargo.toml", "src")):
            return "rust"
    except OSError:
        pass
    return ""


def _look_in(path: str) -> tuple[float, bool]:
    """When something in it was last written, and whether a project's own files (.git) lie in it: from the folder and two
    levels in it, as every file would take minutes."""
    newest, project, level = 0.0, False, [path]
    for _ in range(3):
        deeper = []
        for d in level:
            try:
                newest = max(newest, os.lstat(d).st_mtime)
                with os.scandir(d) as entries:
                    for e in entries:
                        newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                        project = project or e.name == ".git"
                        if e.is_dir(follow_symlinks=False):
                            deeper.append(e.path)
            except OSError:
                continue
        level = deeper
    return newest, project


def clearable(sizes: dict[str, int]) -> list[dict]:
    """Build results not written to for a day, largest first: [{"path", "kb", "kind", "built"}]."""
    out: list[dict] = []
    for path, kb in sorted(sizes.items(), key=lambda x: -x[1]):
        if any(path.startswith(c["path"] + "/") for c in out):
            continue
        what = kind(path)
        if what:
            built, project = _look_in(path)
            if not project:
                out.append({"path": path, "kb": kb, "kind": what, "built": built})
    return [c for c in out if time.time() - c["built"] > DAY]


MODEL = re.compile(r"\.(safetensors|gguf|ggml|onnx)$|/blobs/", re.I)
MACHINE = re.compile(r"/(_lima|vms?|\.docker|com\.docker\.docker|parallels|utm|avd)/|\.(qcow2|vmdk|vdi|raw|utm|pvm|sparseimage)$", re.I)
INSTALLER = re.compile(r"\.(dmg|iso|xip|pkg|ipsw|zip|tar|tgz|gz|7z|rar)$", re.I)


def worth_a_look(sizes: dict[str, int]) -> dict[str, list[tuple[str, int, float]]]:
    """Large things whose worth only he can tell: {"models" | "machines" | "archives": [(path, KB, last opened)]}."""
    out: dict[str, dict[str, list]] = {"models": {}, "machines": {}, "archives": {}}
    for path, kb in sizes.items():
        what = "models" if MODEL.search(path) else "machines" if MACHINE.search(path) else "archives" if INSTALLER.search(path) else ""
        if not what or os.path.isdir(path):
            continue
        named = path
        if what == "models" and kb < 1e5:
            continue
        if what == "models":
            hub = re.match(r"(.*/models--[^/]+)/", path) or re.match(r"(.*)/blobs/[0-9a-f]{2}/", path)  # or where all models share their files
            named = hub.group(1) if hub else str(Path(path).parent)
        try:
            opened = os.stat(path).st_atime
        except OSError:
            continue
        have = out[what].setdefault(named, [0, 0.0])
        have[0] += kb
        have[1] = max(have[1], opened)
    return {k: sorted(((p, kb, at) for p, (kb, at) in v.items()), key=lambda x: -x[1]) for k, v in out.items()}


def settings() -> dict[str, str]:
    """Righthand's own settings for this Mac (machine.env)."""
    try:
        lines = (core.CONFIG_DIR / "machine.env").read_text().splitlines()
    except OSError:
        return {}
    return {k.strip(): os.path.expanduser(v.strip().strip("\"'")) for k, _, v in (x.partition("=") for x in lines) if v and not k.lstrip().startswith("#")}


AROUND = {"HF_HUB_CACHE", "RIGHTHAND_HOME", "RIGHTHAND_OMLX_MODEL_DIR", "RIGHTHAND_OMLX_CACHE_DIR", "RIGHTHAND_MEETINGS_DIR"}  # folders that hold other things too


def needed() -> tuple[set[str], set[str]]:
    """What Righthand cannot do without: (things that stay whole, folders that must stay but hold other things too)."""
    whole, around = {str(REPO), str(core.CONFIG_DIR), os.path.realpath(__file__)}, {str(HOME)} | {os.path.realpath(HOME / f) for f in STAY}   # Downloads, say, may live on another disk
    conf = settings()
    for k, v in conf.items():
        for part in (v, os.path.realpath(v)) if v.startswith("/") else ():
            (around if k in AROUND else whole).add(part)
    names = [n.split("=")[-1].strip() for k in ("RIGHTHAND_LLM_LOCAL_MODEL", "RIGHTHAND_LLM_EXTRA_MODELS") for n in conf.get(k, "").split(",") if n.strip()]
    home = conf.get("RIGHTHAND_OMLX_MODEL_DIR") or str(HOME / "Library" / "Application Support" / "Righthand" / "models")
    for n in names:
        whole |= {os.path.join(home, n), os.path.realpath(os.path.join(home, n))}
    return whole, around


STAY = {"Applications", "Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures", "Public"}


def may_go(path: str) -> str:
    """Why this must not go to the Trash, or "" when he may put it there."""
    if not path.isprintable() or os.path.islink(path) or os.path.realpath(path) != path or not os.path.lexists(path):
        return "is not there under that name"
    whole, around = needed()
    if any(path == w or w.startswith(path + "/") or path.startswith(w + "/") for w in whole) or any(a == path or a.startswith(path + "/") for a in around):
        return "is needed by Righthand itself"
    if path.startswith(str(HOME) + "/"):
        first, *rest = path[len(str(HOME)) + 1:].split("/")
        if first.startswith(".") or (first in STAY and not rest) or (first == "Library" and rest[:1] != ["Caches"]) or (first == "Library" and len(rest) < 2):
            return "belongs to macOS or to a program, so he has to do it himself in Finder"
        return ""
    disk = disk_of(path, mounts())
    if disk == "/" or os.path.relpath(path, disk).startswith("."):
        return "belongs to macOS or to a program, so he has to do it himself in Finder"
    return ""


def trash(paths: list[str], tell=lambda words: None) -> tuple[list[str], list[str]]:
    """Moves these to the Trash, where he can take them back: (what is there now, what is not and why). Said to be moved
    only when it is gone from its place."""
    busy, done, left = in_use(paths), [], []
    for p in paths:
        why = may_go(p) or ("is open in a program" if p in busy else "")
        if why:
            left.append(f"{short(p)} {why}")
            continue
        tell(f"Moving {called(p) or short(p)} to the Trash")
        try:
            r = subprocess.run(["/usr/bin/trash", "--stopOnError", p], capture_output=True, text=True, timeout=120)
            why = (r.stderr.strip().splitlines() or ["macOS did not say why"])[-1][:160]
        except (OSError, subprocess.SubprocessError) as e:
            why = str(e)[:160]
        if os.path.lexists(p):
            left.append(f"{short(p)} could not be moved ({why})")
        else:
            done.append(p)
            _gone.append((time.time(), p))
    if _load() and done:
        _save(without(_load(), done))
    core.log(f"storage: {len(done)} moved to the Trash, {len(left)} not")
    return done, left


def ours(model: str) -> bool:
    """Is this one of the models that Righthand's own settings name?"""
    whole, _ = needed()
    return any(w == model or w.startswith(model + "/") for w in whole)


def grown(state: dict, days: float = 8) -> list[tuple[str, int, float]]:
    """What has grown by a gigabyte or more since the oldest measurement of the last days: [(path, KB more, since when)]."""
    olds = [b for b in state.get("before") or [] if state["at"] - b["at"] <= days * DAY]
    if not olds:
        return []
    was, since = olds[0]["sizes"], olds[0]["at"]
    more = {p: kb - was[p] for p, kb in state["sizes"].items() if p in was and kb - was[p] > 1e6}
    # the innermost folder that explains it, not every folder around it
    inner = [(p, kb, since) for p, kb in more.items() if not any(o.startswith(p + "/") and more[o] > 0.7 * kb for o in more)]
    return sorted(inner, key=lambda x: -x[1])


# ---------------------------------------------------------------------------------------------- clearing

def in_use(paths: list[str]) -> set[str]:
    """Which of these folders a running program has a file open in, runs from, or stands in."""
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-nP", "-w", "-Fn", "-u", str(os.getuid())], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=60, env={**os.environ, "LC_ALL": "en_US.UTF-8"}).stdout.decode("utf-8", "replace")  # else names are not in UTF-8
    except (OSError, subprocess.SubprocessError):
        return set(paths)  # it cannot be told: none of them is touched
    names = [line[1:] for line in out.splitlines() if line.startswith("n/")]
    if not names:
        return set(paths)
    return {p for p in paths if any(n == p or n.startswith(p + "/") for n in names)}


def clear(which: list[dict], tell=lambda words: None) -> tuple[int, list[str], list[str]]:
    """Deletes these (from clearable()) for good: (bytes that came free, what was deleted, what was left alone and why)."""
    busy = in_use([c["path"] for c in which])
    done, left = [], []
    before = mounts()
    for n, c in enumerate(which, 1):
        path, name = c["path"], short(c["path"])
        built, project = _look_in(path)
        if path in busy:
            left.append(f"{name} is in use")
        elif os.path.realpath(path) != path or kind(path) != c["kind"] or project:
            left.append(f"{name} is not what it was when it was measured")
        elif time.time() - built < DAY:
            left.append(f"{name} was built in the last day")
        else:
            tell(f"Clearing {n} of {len(which)}: {name}")
            shutil.rmtree(path, ignore_errors=True)
            if os.path.lexists(path):
                left.append(f"{name} could only be cleared in part")
            else:
                done.append(name)
                _gone.append((time.time(), path))
    if _load():
        _save(without(_load(), [c["path"] for c in which if not os.path.lexists(c["path"])]))
    # volumes that share one disk (APFS) all show the room that came free in any of them: it is counted once
    after = {d["path"]: d["free"] for d in mounts()}
    freed = sum({(d["size"], d["free"]): max(0, after.get(d["path"], d["free"]) - d["free"]) for d in before}.values())
    core.log(f"storage: cleared {len(done)} folders, {freed / GB:.1f} GB came free, {len(left)} left alone")
    return freed, done, left


# ---------------------------------------------------------------------------------------------- words

def gb(kb: float) -> str:
    n = kb * 1024 / GB
    return f"{n:.0f} GB" if n >= 9.5 else f"{n:.1f} GB"


def models_in(hub: str) -> str:
    """For a folder where models share their files: which models those are."""
    try:
        names = [e.name[8:].replace("--", "/") for e in os.scandir(hub) if e.name.startswith("models--")]
    except OSError:
        return ""
    return ", ".join(sorted(names)[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")


def short(path: str) -> str:
    path = "".join(c if c.isprintable() else "?" for c in path)   # a name can hold line breaks, or bytes that are no text
    return "~" + path[len(str(HOME)):] if (path + "/").startswith(str(HOME) + "/") else path


# ---------------------------------------------------------------------------------------------- by itself

def warn_if_low(now: float | None = None) -> list[str]:
    """Tells him, at most once a day, when a disk Righthand works on is nearly full: recordings and answers would fail."""
    import routines
    now, told = now or time.time(), []
    ours = {disk_of(str(p), mounts()) for p in (REPO, HOME)}
    for d in mounts():
        if d["path"] in ours and d["free"] < LOW and now - _warned.get(d["path"], -2 * DAY) > DAY:
            where = "This Mac" if d["path"] == "/" else f"The disk {d['name']}"
            routines.add("reminder", f"{where} has {d['free'] / GB:.1f} GB left. Ask me what is taking up the room.", in_minutes=1)
            _warned[d["path"]] = now   # only now: a full disk may have kept the reminder from being written
            told.append(d["path"])
    return told


def on_power() -> bool:
    try:
        return "AC Power" in subprocess.run(["/usr/bin/pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False


def measure_again(now: float | None = None) -> bool:
    """Once a day, for two weeks after he last asked, and not while the battery is in use."""
    global _tried
    now, state = now or time.time(), _load()
    if not state or now - max(state["at"], _tried) < DAY or now - state.get("asked", 0) > 14 * DAY or not on_power():
        return False
    _tried = now
    begin(gently=True)
    return True


def _watch() -> None:
    while True:
        time.sleep(600)
        for do in (warn_if_low, measure_again):
            try:
                do()
            except Exception as e:  # noqa: BLE001
                core.log(f"storage: {type(e).__name__}: {e}")


def start() -> None:
    if not any(t.name == "storage-watch" for t in threading.enumerate()):
        threading.Thread(target=_watch, name="storage-watch", daemon=True).start()

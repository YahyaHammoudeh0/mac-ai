#!/usr/bin/python3
"""Newer versions of Righthand, for Settings > General. Works with the Python 3.9 of Apple's command line tools.

    update.py version   {"version": "acbd25a"}: this copy, without any network
    update.py check     also looks for a newer one: {"new": ["what a newer version brings", ...], "from": "where"} or {"error": "..."}
    update.py apply     fetches the newer version and runs ./install.sh; says how it goes as JSON lines

Where new versions come from is in updates.json beside this file. With an address there, that is a folder on any web
server, filled by release.py: latest.json (what the newest version is and brings), its signature, and the version itself
in one file. Neither the server nor the way there has to be trusted: nothing is used unless it is signed with
Righthand's own key (release-signers; checked by macOS's ssh-keygen) and is newer than this copy. Without an address
they come from the branch this copy was cloned from, and it is that repository which is trusted.

Either way it only ever moves forward (git's --ff-only), and leaves a copy with changes of its own alone. It applies
nothing by itself: there is no address on this Mac that applies an update. The app looks once a day where he has
switched that on, and then only says that there is something newer.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# install.sh writes here which version it has installed. Fetching a version is not having it: if installing fails, the
# next try must install it, not find nothing newer.
INSTALLED = Path.home() / "Library" / "Application Support" / "Righthand" / "installed"
SEEN = INSTALLED.with_name("updates-seen.json")   # the highest number each address has handed out
ROOM = 500_000_000   # bytes that must be free: a version, the app built from it, and what the installer writes
SIGNERS = REPO / "scripts" / "release-signers"
SIGNED_AS, SIGNED_FOR = "righthand", "righthand-update"   # so a signature made with that key for anything else is no use here
MOST = 200_000_000   # bytes; a version is about 4 MB


class Refused(Exception):
    """It cannot be updated; the message says why, for the person at the Mac."""


def emit(**what) -> None:
    try:
        print(json.dumps(what), flush=True)
    except OSError:
        pass


def git(*args: str, seconds: int = 40) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -oBatchMode=yes"}  # never wait for a password
    try:
        p = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=seconds, env=env)
    except subprocess.TimeoutExpired:
        raise Refused("GitHub did not answer. Is this Mac online?") from None
    except OSError:
        raise Refused("git was not found on this Mac.") from None
    if p.returncode != 0:
        raise Refused((p.stderr.strip().splitlines() or ["git failed"])[-1][:200])
    return p.stdout.strip()


def version() -> str:
    return git("rev-parse", "--short", "HEAD")


def waiting() -> list:
    """What is here already and was never installed (an update that failed half way), newest first."""
    try:
        have = INSTALLED.read_text().strip()
        return [s for s in git("log", "--format=%s", f"{have}..HEAD").splitlines() if s] if re.fullmatch(r"[0-9a-f]{40}", have) else []
    except (OSError, Refused):  # never written, or a version this copy does not know
        return []


def address() -> str:
    """Where new versions are, ending in "/"; "" when they come from the repository this copy was cloned from."""
    at = os.environ.get("RIGHTHAND_UPDATES_FROM", "").strip()
    if not at:
        try:
            at = str(json.loads((REPO / "scripts" / "updates.json").read_text()).get("from") or "").strip()
        except (OSError, ValueError, AttributeError):
            at = ""
    if not at:
        return ""
    here = urllib.parse.urlsplit(at)
    if here.scheme != "https" and not (here.scheme == "http" and here.hostname in ("127.0.0.1", "localhost")):
        raise Refused("The address for updates in scripts/updates.json does not begin with https://.")
    return at.rstrip("/") + "/"


def source() -> str:
    """Where new versions come from, in words for Settings."""
    at = address()
    return urllib.parse.urlsplit(at).hostname or "" if at else "GitHub"


def fetch(url: str, to: Path, most: int, seconds: int) -> None:
    """With macOS's own curl: it uses the certificates and the proxy this Mac is set to, whatever Python runs this."""
    try:
        p = subprocess.run(["/usr/bin/curl", "-q", "-fsSL", "--proto", "=https,http", "--proto-redir", "=https", "--max-redirs", "3", "--connect-timeout", "15",
                            "--max-time", str(seconds), "--max-filesize", str(most), "-o", str(to), "--", url], capture_output=True, text=True, timeout=seconds + 10)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("The place updates come from did not answer. Is this Mac online?") from None
    if p.returncode in (5, 6, 7, 28):
        raise Refused("The place updates come from did not answer. Is this Mac online?")
    if p.returncode != 0:
        raise Refused(f"The update could not be fetched ({(p.stderr.strip().splitlines() or ['curl failed'])[-1][:120]}).")
    if not to.is_file() or to.stat().st_size > most:
        raise Refused("What came from the place updates come from is not an update.")


def signed(folder: Path, signers: Path = SIGNERS) -> dict:
    """What latest.json says, once its signature has been checked."""
    note = (folder / "latest.json").read_bytes()
    try:
        p = subprocess.run(["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", SIGNED_AS, "-n", SIGNED_FOR, "-s", str(folder / "latest.json.sig")],
                           input=note, capture_output=True, timeout=20)
        good = p.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        good = False
    if not good:
        raise Refused("What is offered as an update is not signed with Righthand's key, so it is not used.")
    try:
        d = json.loads(note)
        fine = (type(d["number"]) is int and re.fullmatch(r"\d{4}-\d\d-\d\d", d["date"]) and re.fullmatch(r"[0-9a-f]{40}", d["version"]) and re.fullmatch(r"righthand-\d+\.bundle", d["file"])
                and re.fullmatch(r"[0-9a-f]{64}", d["sha256"]) and all(re.fullmatch(r"[0-9a-f]{40}", c) and isinstance(w, str) for c, w in d["log"]))
    except (ValueError, KeyError, TypeError):
        fine = False
    if not fine:
        raise Refused("The newest version is described in a way this copy does not understand. In Terminal: righthand doctor.")
    return d


def has(commit: str) -> bool:
    """Is that version part of this copy already?"""
    try:
        git("merge-base", "--is-ancestor", commit, "HEAD")
        return True
    except Refused:
        return False


def not_older(note: dict) -> bool:
    """An old note, still signed, put back in place of the newest would keep this copy from hearing of what is newer."""
    try:
        seen = json.loads(SEEN.read_text())
        seen = seen if isinstance(seen, dict) else {}
    except (OSError, ValueError):
        seen = {}
    before = seen.get(address())
    if type(before) is int and note["number"] < before:
        return False
    if note["number"] != before:
        try:
            SEEN.parent.mkdir(parents=True, exist_ok=True)
            SEEN.write_text(json.dumps({**seen, address(): note["number"]}))
        except OSError:
            pass
    return True


def offered() -> tuple:
    """From the address: (what latest.json says, what is new in it for this copy, newest first)."""
    with tempfile.TemporaryDirectory(prefix="righthand-update-") as t:
        for name in ("latest.json", "latest.json.sig"):
            fetch(address() + name, Path(t) / name, 2_000_000, 20)
        note = signed(Path(t))
    if not not_older(note):
        raise Refused(f"The place updates come from hands out an older version ({note['date']}) than it did before, so it is not used. Try again later.")
    if has(note["version"]):
        return note, []
    here = git("rev-parse", "HEAD")
    known = [c for c, _ in note["log"]]
    if here not in known:
        if note["number"] <= len(known):   # the whole history is there, and this version is not in it
            raise Refused("This copy of Righthand has versions of its own, so it is left alone.")
        if note["number"] <= int(git("rev-list", "--count", "HEAD")):
            return note, []   # an old signed note put back in place of the newest is no way back to an old version
        return note, [w for _, w in note["log"]]
    return note, [w for _, w in note["log"][:known.index(here)]]


def bring(note: dict) -> None:
    """Fetches the version that latest.json names, and moves this copy forward to it."""
    with tempfile.TemporaryDirectory(prefix="righthand-update-") as t:
        file = Path(t) / note["file"]
        fetch(address() + note["file"], file, MOST, 600)
        if hashlib.sha256(file.read_bytes()).hexdigest() != note["sha256"]:
            raise Refused("The newer version did not arrive as it was sent, so it is not used. Try again.")
        git("fetch", "--quiet", "--no-tags", str(file), "+refs/heads/main:refs/righthand/new", seconds=120)
    if git("rev-parse", "refs/righthand/new") != note["version"]:
        raise Refused("The newer version is not the one that was announced, so it is not used.")
    forward("refs/righthand/new")


def forward(to: str) -> None:
    """Moves this copy to a newer version, or leaves it as it was. It has no changes of its own (see apply)."""
    try:
        git("merge-base", "--is-ancestor", "HEAD", to)
    except Refused:
        raise Refused("This copy of Righthand has versions of its own, so it is left alone.") from None
    added = [f for f in git("diff", "--name-only", "-z", "--no-renames", "--diff-filter=A", "HEAD", to).split("\0") if f]
    there = {f for f in added if os.path.lexists(REPO / f)}   # files of his where new ones would go: git refuses, and they stay
    try:
        git("merge", "--ff-only", "--no-verify-signatures", "--quiet", to, seconds=120)
    except Refused as e:   # half way, when the disk is full: back to how it was
        for f in added:
            if f not in there:
                try:
                    os.unlink(REPO / f)
                except OSError:
                    pass
        git("reset", "--quiet", "--hard", "HEAD", seconds=120)
        raise Refused(f"The newer version could not be put in place, so everything is as it was. {str(e)[:200]}") from None


def newer() -> list:
    """What the branch this copy follows has that this copy has not, newest first."""
    try:
        follows = git("rev-parse", "--abbrev-ref", "@{upstream}")
    except Refused:
        raise Refused("This copy follows no branch on GitHub, so it cannot be updated from here.") from None
    try:
        git("fetch", "--quiet", follows.split("/")[0])
    except Refused as e:
        raise Refused("GitHub could not be asked. Is this Mac online?" if "resolve host" in str(e).lower() else str(e)) from None
    return [s for s in git("log", "--format=%s", f"HEAD..{follows}").splitlines() if s]


def recording() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8752/status", timeout=3) as r:
            return bool(json.load(r).get("live"))
    except (OSError, ValueError):
        return False


def start_again() -> None:
    """After an install that failed: whatever of Righthand it had stopped is started again, the app too."""
    domain = f"gui/{os.getuid()}"
    for plist in sorted((Path.home() / "Library" / "LaunchAgents").glob("app.righthand.*.plist")):
        subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, check=False)


def still_down() -> list:
    """The services that do not answer a while after the install (none: all is well)."""
    if not (REPO / "scripts" / "model.py").exists():
        return []
    spec = importlib.util.spec_from_file_location("model", REPO / "scripts" / "model.py")
    model = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(model)
    return model.answering(model.machine_env(), 90)


def apply() -> int:
    if recording():
        raise Refused("A call is being recorded. Update after it: Righthand starts again for that.")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise Refused("This copy of Righthand has changes of its own, so it is left alone. In Terminal: git status in its folder.")
    free = shutil.disk_usage(REPO).free
    if free < ROOM:
        raise Refused(f"There is too little room on the disk Righthand is on: {free / 1e9:.1f} GB. An update needs {ROOM / 1e9:.1f} GB.")
    emit(step="Fetching the newer version")
    note, fresh = offered() if address() else (None, newer())
    if not fresh and not waiting() and INSTALLED.exists():   # fetched but never installed: a first install that broke off
        emit(done=True, version=version())
        return 0
    before = version()
    if fresh and note:
        bring(note)
    elif fresh:
        forward("@{upstream}")
    path = os.pathsep.join([str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin", os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")])
    # a session of its own: it restarts the app and every service on its way
    proc = subprocess.Popen(["/bin/zsh", str(REPO / "install.sh")], cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True, env={**os.environ, "PATH": path})
    tail = []
    for line in proc.stdout:
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).strip()
        if line.startswith("==> "):
            emit(step=line[4:])
        elif line:
            tail = (tail + [line])[-6:]
    if proc.wait() != 0:
        start_again()
        raise Refused(f"The newer version is here but could not be installed: {'; '.join(tail[-2:])[:300]}. Try again, or to go back, in "
                      f"Righthand's folder: git reset --keep {before} and ./install.sh")
    emit(step="Waiting for the services to answer")
    down = still_down()
    if down:
        raise Refused(f"Updated, but {' and '.join(down)} did not start. In Terminal, righthand doctor says more.")
    emit(done=True, version=version())
    return 0


def main() -> int:
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what not in ("version", "check", "apply"):
        sys.exit(__doc__)
    try:
        if what == "apply":
            return apply()
        out = {"version": version()}
        if what == "check":
            note, new = offered() if address() else ({}, newer())
            out.update(new=new + waiting(), date=note.get("date", ""))
            out["from"] = source()
        emit(**out)
        return 0
    except Refused as e:
        emit(error=str(e))
        return 0 if what != "apply" else 1


if __name__ == "__main__":
    sys.exit(main())

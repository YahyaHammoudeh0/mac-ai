#!/usr/bin/python3
"""Newer versions of Righthand, for Settings > General. Works with the Python 3.9 of Apple's command line tools.

    update.py version   {"version": "acbd25a"}: this copy, without any network
    update.py check     also asks GitHub: {"new": ["what a newer version brings", ...]} or {"error": "..."}
    update.py apply     fetches the newer version and runs ./install.sh; says how it goes as JSON lines

It only ever moves forward along the branch this copy was cloned from (git's --ff-only), and leaves a copy with changes
of its own alone. Nothing runs it but a person: there is no address that applies an update, and nothing looks by itself.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# install.sh writes here which version it has installed. Fetching a version is not having it: if installing fails, the
# next try must install it, not find nothing newer.
INSTALLED = Path.home() / "Library" / "Application Support" / "Righthand" / "installed"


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
    emit(step="Fetching the newer version")
    fresh = newer()
    if not fresh and not waiting():
        emit(done=True, version=version())
        return 0
    before = version()
    if fresh:
        git("merge", "--ff-only", "--quiet", "@{upstream}")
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
            out["new"] = newer() + waiting()
        emit(**out)
        return 0
    except Refused as e:
        emit(error=str(e))
        return 0 if what != "apply" else 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/python3
"""Puts out a new version of Righthand, for the copies that look for one (update.py). For whoever makes Righthand.

    release.py key                 once: makes the key that versions are signed with, and lets this copy's updates.json know it
    release.py make [--say TEXT]   makes the files of the version that is committed here, signs them, and checks them as a
                                   Mac that updates would. TEXT is what is new, in place of the commits' own first lines
    release.py put [--first]       the same, and then puts them where updates come from. --first: nothing is there yet
    release.py check               asks that address for its newest version, as a Mac would

The files go to ~/Library/Application Support/Righthand/release, which any web server can hand out as it is:

    latest.json, latest.json.sig   the newest version, what it brings, and the signature
    righthand-<number>.bundle      the version itself (a git bundle, about 4 MB); the last three are kept
    get.sh                         a first install:  curl -fsSL <address>/get.sh | zsh
    index.html, _headers           a page that says so, for whoever opens the address; what servers may keep a copy of

How they get there is one command in ~/.config/righthand/release-put, run in that folder, for example
    railway up --website --yes --ci        or        rsync -a --delete ./ me@example.org:/var/www/righthand/

The key is ~/.config/righthand/release-key. Whoever has it can put out versions that every copy accepts: it belongs in no
repository and on no server, and a second copy of it somewhere safe. Without it no copy can be updated any more.

A new key: keep the old one, add the new one's line to scripts/release-signers, and put out a version signed with the old
key. Copies that have that version know both; only then put the new key in the old one's place.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import update  # noqa: E402
from update import REPO, SIGNED_AS, SIGNED_FOR, SIGNERS, Refused, git  # noqa: E402

CONF = Path.home() / ".config" / "righthand"
KEY = CONF / "release-key"
PUT = CONF / "release-put"
OUT = Path.home() / "Library" / "Application Support" / "Righthand" / "release"
LOG = 300     # how many versions back latest.json tells what was new


def key() -> None:
    if KEY.exists():
        print(f"There is a key already: {KEY}")
    else:
        CONF.mkdir(parents=True, exist_ok=True)
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", SIGNED_AS, "-f", str(KEY)], check=True)
        KEY.chmod(0o600)
        print(f"Made {KEY}. Keep a second copy of it somewhere safe.")
    kind, public = KEY.with_name(KEY.name + ".pub").read_text().split()[:2]
    line = f'{SIGNED_AS} namespaces="{SIGNED_FOR}" {kind} {public}\n'
    have = SIGNERS.read_text() if SIGNERS.exists() else ""
    have += "\n" if have and not have.endswith("\n") else ""
    if line not in have:   # an earlier key stays: copies out there know only that one until they have been updated
        SIGNERS.write_text(have + line)
        print(f"Added it to {SIGNERS.relative_to(REPO)}: commit that.")


GET = r"""#!/bin/zsh
# Installs Righthand:  curl -fsSL __FROM__get.sh | zsh
# It goes to ~/Righthand (or RIGHTHAND_FOLDER). What is fetched is used only if it is signed with Righthand's key.
set -euo pipefail
from='__FROM__'
to=${RIGHTHAND_FOLDER:-$HOME/Righthand}
if [[ -e $to ]]; then
  if [[ -e "$HOME/Library/Application Support/Righthand/installed" ]]; then print -u2 "$to is there already. To update Righthand: Settings > General > Check for Updates."
  elif [[ -x $to/install.sh ]]; then print -u2 "Righthand was fetched before but not installed. To go on:  cd ${(q)to} && ./install.sh"
  else print -u2 "$to is there already, and is not Righthand. Choose another folder:  RIGHTHAND_FOLDER=... "; fi
  exit 1
fi
xcode-select -p >/dev/null 2>&1 || { xcode-select --install 2>/dev/null || true
  print -u2 "Apple's command line tools are needed. A window to install them has opened; run this again when it has finished."; exit 1; }
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
cat > "$t/signers" <<'END'
__SIGNERS__END
get() { /usr/bin/curl -q -fsSL --proto '__PROTO__' --max-filesize 200000000 -o "$t/$1" "$from$1"; }
get latest.json; get latest.json.sig
/usr/bin/ssh-keygen -Y verify -f "$t/signers" -I __AS__ -n __FOR__ -s "$t/latest.json.sig" < "$t/latest.json" >/dev/null 2>&1 \
  || { print -u2 "This is not signed with Righthand's key, so it is not used."; exit 1; }
said() { /usr/bin/python3 -Ic 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$t/latest.json" "$1"; }
file=$(said file) sum=$(said sha256) version=$(said version)
[[ $file == righthand-<->.bundle ]] || { print -u2 "The newest version is described in a way this does not understand."; exit 1; }
print "Fetching Righthand"
get "$file"
[[ $(shasum -a 256 "$t/$file" | cut -d' ' -f1) == $sum ]] || { print -u2 "It did not arrive as it was sent. Try again."; exit 1; }
git clone --quiet --origin origin --branch main "$t/$file" "$to"
[[ $(git -C "$to" rev-parse HEAD) == $version ]] || { rm -rf "$to"; print -u2 "This is not the version that was announced."; exit 1; }
git -C "$to" remote remove origin
[[ -z ${RIGHTHAND_ONLY_FETCH:-} ]] || exit 0
rm -rf "$t"
cd "$to" && exec ./install.sh "$@" </dev/tty
"""


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Righthand</title>
<style>:root{color-scheme:light dark}body{font:17px/1.55 -apple-system,system-ui,sans-serif;max-width:36rem;margin:14vh auto;padding:0 1.2rem}
code{display:block;padding:.9rem 1rem;border-radius:.6rem;background:#8882;overflow-x:auto;font:15px ui-monospace,monospace}</style></head>
<body><h1>Righthand</h1><p>A private assistant for the Mac's menu bar and notch. To install it, on a Mac with Apple silicon and macOS 15 or later, in Terminal:</p>
<code>curl -fsSL __FROM__get.sh | zsh</code>
<p>Copies that are installed find newer versions here: Settings &gt; General &gt; Check for Updates.</p><p><small>Newest: version __VERSION__, __DATE__</small></p></body></html>
"""
HEADERS = """/latest.json
  Cache-Control: no-cache
/latest.json.sig
  Cache-Control: no-cache
/get.sh
  Cache-Control: no-cache
  Content-Type: text/plain; charset=utf-8
"""


def published() -> dict:
    """The version made last on this Mac, or {}."""
    try:
        return update.signed(OUT)
    except (OSError, Refused):
        return {}


def committed(file: str, version: str = "HEAD") -> str:
    """A file as copies get it. What lies in the folder may not have been committed."""
    try:
        return git("show", f"{version}:{file}") + "\n"
    except Refused:
        return ""


def can_move_on(before: dict) -> None:
    if not update.has(before["version"]):
        raise Refused(f"The version put out last ({before['version'][:7]}) is not part of this one. Copies that have it could not move on to it.")


def check_signature(folder: Path, version: str, whose: str) -> None:
    """Would a copy of that version accept what is in the folder?"""
    signers = committed("scripts/release-signers", version)
    file = folder / "signers"
    file.write_text(signers)
    try:
        update.signed(folder, file)
    except Refused:
        raise Refused(f"{whose} would refuse this: scripts/release-signers {'as it knows it does not have this key' if signers else 'is not in it. Commit it'}.") from None


def make(say: str = "", before: dict | None = None) -> dict:
    if git("status", "--porcelain", "--untracked-files=no"):
        raise Refused("There are changes that are not committed: a version is what is committed.")
    version = git("rev-parse", "HEAD")
    if git("rev-parse", "refs/heads/main") != version:
        raise Refused("A version is put out from the branch main.")
    if not KEY.exists():
        raise Refused("There is no key to sign with: release.py key")
    olds = [b for b in (published(), before) if b]
    for old in olds:
        can_move_on(old)
    before = before or published()
    number = int(git("rev-list", "--count", "HEAD"))
    log = [line.split(" ", 1) for line in git("log", f"-{LOG}", "--format=%H %s").splitlines()]
    if say:
        log[0][1] = say.strip()
    OUT.mkdir(parents=True, exist_ok=True)
    file = OUT / f"righthand-{number}.bundle"
    git("bundle", "create", "--quiet", str(file), "refs/heads/main", seconds=300)
    note = {"righthand": 1, "number": number, "version": version, "date": time.strftime("%Y-%m-%d"), "file": file.name,
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(), "size": file.stat().st_size, "log": log}
    with tempfile.TemporaryDirectory(prefix="righthand-release-") as t:   # put in place only once it is signed
        draft = Path(t) / "latest.json"
        draft.write_text(json.dumps(note, indent=1, ensure_ascii=False) + "\n")
        p = subprocess.run(["/usr/bin/ssh-keygen", "-q", "-Y", "sign", "-f", str(KEY), "-n", SIGNED_FOR, str(draft)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            raise Refused(f"It could not be signed: {p.stderr.strip()[:200]}")
        check_signature(Path(t), "HEAD", "The copies that get this version")
        for old in olds:
            if committed("scripts/release-signers", old["version"]):
                check_signature(Path(t), old["version"], "The copies out there now")
        for name in ("latest.json", "latest.json.sig"):
            (OUT / name).write_bytes((Path(t) / name).read_bytes())
    at = update.address()
    if at:
        text = GET
        for mark, value in (("__FROM__", at), ("__SIGNERS__", committed("scripts/release-signers")), ("__AS__", SIGNED_AS), ("__FOR__", SIGNED_FOR),
                            ("__PROTO__", "=https" if at.startswith("https:") else "=http")):
            text = text.replace(mark, value)
        (OUT / "get.sh").write_text(text)
        (OUT / "index.html").write_text(PAGE.replace("__FROM__", at).replace("__VERSION__", version[:7]).replace("__DATE__", note["date"]))
        (OUT / "_headers").write_text(HEADERS)
    for old in sorted(OUT.glob("righthand-*.bundle"), key=lambda f: int(f.stem.split("-")[1]))[:-3]:
        old.unlink()
    print(f"Version {version[:7]} (number {number}), {note['size'] / 1e6:.1f} MB, signed, in {OUT}")
    for _, w in log[:next((i for i, (c, _) in enumerate(log) if c == before.get("version")), 1) or 1]:
        print(f"  {w}")
    return note


def put(say: str, first: bool) -> None:
    try:
        told = str(json.loads(committed("scripts/updates.json")).get("from") or "").strip().rstrip("/") + "/"
    except (ValueError, AttributeError):
        told = "/"
    if told == "/":
        raise Refused("Copies would not know where to look: put the address in scripts/updates.json and commit it.")
    if told != update.address():
        raise Refused(f"Copies would look at {told}, but here it is {update.address()}. Commit scripts/updates.json, and unset RIGHTHAND_UPDATES_FROM.")
    if not PUT.exists() or not PUT.read_text().strip():
        raise Refused(f"How do the files get there? Write that command into {PUT} (examples: release.py --help).")
    try:
        before = look()
    except Refused as e:
        if not first:
            raise Refused(f"What is out there now could not be read: {e} If nothing has ever been put there: release.py put --first") from None
        before = {}
    note = make(say, before)
    if subprocess.run(["/bin/zsh", "-c", PUT.read_text()], cwd=OUT).returncode != 0:
        raise Refused("They were made, but not put there: see above.")
    why = ""
    for n in range(12):   # a server may take a moment to hand out what is new
        time.sleep(5 if n else 0)
        try:
            if look()["version"] == note["version"]:
                print(f"Out: {update.address()}latest.json hands out {note['version'][:7]}.")
                return
            why = "it still hands out an older version"
        except Refused as e:
            why = str(e)
    raise Refused(f"They were put there, but not yet seen at {update.address()}: {why}")


def look() -> dict:
    if not update.address():
        raise Refused("There is no address yet: it goes into scripts/updates.json.")
    with tempfile.TemporaryDirectory(prefix="righthand-release-") as t:
        for name in ("latest.json", "latest.json.sig"):
            update.fetch(update.address() + name, Path(t) / name, 2_000_000, 20)
        return update.signed(Path(t))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["key", "make", "put", "check"])
    ap.add_argument("--say", default="")
    ap.add_argument("--first", action="store_true")
    a = ap.parse_args()
    try:
        if a.what == "key":
            key()
        elif a.what == "make":
            make(a.say)
        elif a.what == "put":
            put(a.say, a.first)
        else:
            d = look()
            print(f"{update.address()} hands out {d['version'][:7]} (number {d['number']}, {d['date']}): {d['log'][0][1]}")
        return 0
    except Refused as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    os.umask(0o022)
    sys.exit(main())

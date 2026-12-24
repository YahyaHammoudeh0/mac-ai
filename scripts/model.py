#!/usr/bin/python3
"""Which model Righthand uses on this Mac: says what is chosen and what each other choice needs, and applies a choice.
The Settings window runs this (app/UI.swift); it works from Terminal too. Works with the Python 3.9 that comes with
Apple's command line tools.

    model.py status [--look]
        one JSON object: the choice now, this Mac's memory, which models are downloaded, whether Claude Code and
        Codex are installed and signed in, whether an Anthropic key is stored, and which Claude and ChatGPT models there
        are (llm/catalog.py; --look asks for new ones, if that was not done in the last ten minutes).
    model.py apply --local qwen4-35b|qwen3.5-9b|none|keep --assistant local|claude-code|codex|anthropic-key|keep
                   [--claude-model opus|sonnet|haiku|fable|claude-opus-5-6|...] [--codex-model gpt-...|usual]
        --claude-model  a kind of model (always the newest of it) or exactly one
        --local      the model on this Mac ("none": everything goes to the paid model chosen with --assistant)
        --assistant  what Ask Righthand uses ("local": the same model as everything else)
        "keep" leaves that half as it is, also when it was set up by hand in a way this script does not know.
        Rewrites only its own lines in ~/.config/righthand/machine.env. Another Claude or ChatGPT model counts from the next
        question on, and nothing is started again. For another way to a paid model only the services that take part in
        it start again; for another model on this Mac ./install.sh --settings sets up what it needs (the model server, a
        download) and restarts them all. Progress is printed as JSON lines. If anything fails, the settings go back to
        what they were.

There is no way to do this over the network: nothing listens for it. A person runs it, or presses Apply in Settings.
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parent.parent
CONF = HOME / ".config" / "righthand"
ENV_FILE = CONF / "machine.env"
BACKUP = CONF / "machine.env.before-settings"
KEY_FILE = CONF / "anthropic-api-key"
DATA = HOME / "Library" / "Application Support" / "Righthand"
# the same two as install.sh offers
LOCAL = {"qwen4-35b": {"repo": "Jundot/Qwen4-35B-A3B-oQ3h-mtp", "name": "Qwen4 35B", "ram": 48, "gb": 31},
         "qwen3.5-9b": {"repo": "mlx-community/Qwen3.5-9B-4bit", "name": "Qwen3.5 9B", "ram": 16, "gb": 6}}
PAID = ("claude-code", "codex", "anthropic-key")
TOOL_DIRS = [HOME / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), HOME / ".claude" / "local",
             HOME / ".npm-global" / "bin", HOME / ".bun" / "bin", HOME / ".volta" / "bin"]


def part(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


catalog = part("catalog", REPO / "llm" / "catalog.py")
MODEL_ONLY = {"RIGHTHAND_ASSISTANT_MODEL", "RIGHTHAND_ASSISTANT_EFFORT"}  # read by the adapter for each question


class Refused(Exception):
    """The choice cannot be applied; the message says why, for the person at the Mac."""


def machine_env() -> dict:
    return part("services", Path(__file__).with_name("services.py")).machine_env()


def emit(**what) -> None:
    try:
        print(json.dumps(what), flush=True)
    except (BrokenPipeError, OSError):  # Settings was closed: carry on to the end without it
        pass


# ------------------------------------------------------------------------------------------ what is there now

def adapter(env: dict) -> str:
    return "http://127.0.0.1:" + env.get("RIGHTHAND_ASSISTANT_PORT", "8757")


def current(env: dict) -> dict:
    """-> {"local", "local_name", "assistant", "claude", "codex", "custom"}: the choice as the settings file has it."""
    via, cloud = env.get("RIGHTHAND_ASSISTANT_VIA", "").lower(), env.get("RIGHTHAND_LLM_CLOUD_URL", "")
    custom, name = "", ""
    if cloud:
        if cloud.startswith(adapter(env)) and via in PAID:
            local = "none"
        else:  # another service, or a program of the owner's own answering there
            local = "custom"
            host = re.sub(r"^https?://", "", cloud).split("/")[0]
            name = (env.get("RIGHTHAND_LLM_CLOUD_MODEL", "") + " at " + host).strip()
            custom = "The model is in the cloud at an address set up by hand."
    else:
        name = env.get("RIGHTHAND_LLM_LOCAL_MODEL", "")
        local = next((k for k, m in LOCAL.items() if m["repo"].split("/")[1] == name), "custom")
        if local == "custom":
            name = name or "a model set up by hand"
    if local == "none":
        assistant = via
    elif env.get("RIGHTHAND_ASSISTANT_URL"):
        assistant = via if via in PAID and env["RIGHTHAND_ASSISTANT_URL"].startswith(adapter(env)) else "custom"
    else:
        assistant = "local"
    model = env.get("RIGHTHAND_ASSISTANT_MODEL", "")
    claude = model if assistant in ("claude-code", "anthropic-key") else ""
    return {"local": local, "local_name": name, "assistant": assistant, "claude": claude or ("opus" if assistant == "claude-code" else ""),
            "codex": model if assistant == "codex" else "", "custom": custom}


def model_dir(env: dict) -> Path:
    return Path(env.get("RIGHTHAND_OMLX_MODEL_DIR") or DATA / "models")


def downloaded(folder: Path) -> bool:
    """The same test as install.sh: the settings file and every weights file it names."""
    if not (folder / "config.json").exists():
        return False
    try:
        files = set(json.loads((folder / "model.safetensors.index.json").read_text())["weight_map"].values())
    except (OSError, ValueError, KeyError):
        files = {"model.safetensors"}
    return all((folder / f).exists() for f in files)


def find_tool(name: str, chosen: str) -> str:
    if chosen and os.access(chosen, os.X_OK):
        return chosen
    found = shutil.which(name)
    if found:
        return found
    return next((str(d / name) for d in TOOL_DIRS if os.access(d / name, os.X_OK)), "")


def tool_env(env: dict) -> dict:
    out = {k: v for k, v in os.environ.items()
           if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDECODE", "OPENAI_", "CODEX_")) and k != "CLAUDE_CONFIG_DIR"}
    if env.get("RIGHTHAND_CLAUDE_CODE_CONFIG_DIR"):
        out["CLAUDE_CONFIG_DIR"] = env["RIGHTHAND_CLAUDE_CODE_CONFIG_DIR"]
    out.update(DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    return out


def signed_in(tool: str, path: str, env: dict) -> dict:
    """Asked of the tool itself, as llm/plan_bridge.py does. -> {"path", "signedIn", "plan"}"""
    info = {"path": path, "signedIn": False, "plan": ""}
    if not path:
        return info
    try:
        if tool == "codex":
            p = subprocess.run([path, "login", "status"], capture_output=True, text=True, timeout=15, env=tool_env(env))
            said = (p.stdout + p.stderr).lower()
            info.update(signedIn=p.returncode == 0 and "logged in" in said, plan="ChatGPT" if "chatgpt" in said else "")
        else:
            p = subprocess.run([path, "auth", "status"], capture_output=True, text=True, timeout=15, env=tool_env(env))
            d = json.loads(p.stdout or "{}")
            info.update(signedIn=bool(d.get("loggedIn")) and d.get("authMethod") == "claude.ai",
                        plan=("Claude " + str(d.get("subscriptionType") or "").capitalize()).strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return info


def recording() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8752/status", timeout=2) as r:
            return bool(json.load(r).get("live"))
    except (OSError, ValueError):
        return False


def status(look: bool = False) -> dict:
    env = machine_env()
    out = current(env)
    tools: dict = {}
    paths = {t: find_tool(t, env.get(k, "")) for t, k in (("claude", "RIGHTHAND_CLAUDE_CODE_BIN"), ("codex", "RIGHTHAND_CODEX_BIN"))}
    models: dict = {}
    jobs = [threading.Thread(target=lambda t=t, p=p: tools.__setitem__(t, signed_in(t, p, env))) for t, p in paths.items()]
    jobs.append(threading.Thread(target=lambda: models.update(
        catalog.look(paths["claude"], paths["codex"], tool_env(env), older_than=600) if look else catalog.known())))
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()
    out.update(
        installed=ENV_FILE.exists(),
        ram_gb=int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout or 0) // 2**30,
        models={k: {"name": m["name"], "ram": m["ram"], "gb": m["gb"],
                    "downloaded": downloaded(model_dir(env) / m["repo"].split("/")[1])} for k, m in LOCAL.items()},
        tools=tools,
        claude_models=[{k: m[k] for k in ("id", "name", "kind")} for m in models["claude"] if m["version"][0] >= 5],
        codex_models=models["codex"], looked=round(models["at"]),
        key=KEY_FILE.exists() and KEY_FILE.stat().st_size > 0,
        recording=recording(),
        downloads_off=bool(env.get("RIGHTHAND_SKIP_DOWNLOADS")))
    return out


# ------------------------------------------------------------------------------------------ a new choice

def wished(claude: str, among: list) -> str:
    """A Claude model as he may name it, checked: it goes into a command."""
    if claude in {m["kind"] for m in among} | set(catalog.KINDS) or catalog.model(claude):
        return claude
    raise Refused(f"{claude!r} is not a Claude model: name a kind (opus, sonnet, haiku, fable) or a model like {among[0]['id']}.")


def changes(env: dict, local: str, assistant: str, claude: str, codex: str = "") -> dict:
    """The lines to set (a value) or take out (None) for this choice. Raises Refused when it cannot work."""
    now = current(env)
    local = now["local"] if local == "keep" else local
    assistant = now["assistant"] if assistant == "keep" else assistant
    if local == "none" and assistant not in PAID:
        raise Refused("With no model on this Mac, Ask Righthand needs Claude or ChatGPT: choose one for it.")
    out: dict = {}
    if local in LOCAL and local != now["local"]:
        m = LOCAL[local]
        folder = model_dir(env) / m["repo"].split("/")[1]
        if not downloaded(folder):
            if env.get("RIGHTHAND_SKIP_DOWNLOADS"):
                raise Refused(f"{m['name']} is not on this Mac, and downloads are switched off here (RIGHTHAND_SKIP_DOWNLOADS in machine.env).")
            parent = folder
            while not parent.exists():
                parent = parent.parent
            free = shutil.disk_usage(parent).free // 10**9
            if free < m["gb"] + 5:
                raise Refused(f"{m['name']} is a {m['gb']} GB download and this disk has {free} GB free.")
        out.update(RIGHTHAND_LLM_HF_REPO=m["repo"], RIGHTHAND_LLM_LOCAL_MODEL=m["repo"].split("/")[1],
                   RIGHTHAND_LLM_CLOUD_URL=None, RIGHTHAND_LLM_CLOUD_MODEL=None)
        if "RIGHTHAND_OMLX_MODEL_DIR" not in env:
            out.update(RIGHTHAND_OMLX_MODEL_DIR=str(DATA / "models"))
        if "RIGHTHAND_OMLX_CACHE_DIR" not in env:
            out.update(RIGHTHAND_OMLX_CACHE_DIR=str(DATA / "kv-cache"))
        if "RIGHTHAND_LLM_IDLE_SECONDS" not in env:  # kept in memory where there is room to spare
            ram = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout or 0) // 2**30
            out.update(RIGHTHAND_LLM_IDLE_SECONDS="0" if ram >= 64 else "900")
    if assistant in PAID:
        foreign = env.get("RIGHTHAND_LLM_CLOUD_URL", "").startswith(adapter(env)) and env.get("RIGHTHAND_ASSISTANT_VIA", "").lower() not in PAID
        if foreign:  # a program of the owner's own answers where Righthand's adapter would listen
            raise Refused(f"Something set up by hand already answers at {adapter(env)}, where Righthand's own adapter would listen. "
                          "Stop it and take RIGHTHAND_LLM_CLOUD_URL out of machine.env, or give the adapter another port (RIGHTHAND_ASSISTANT_PORT).")
        if assistant == "codex":
            old = env.get("RIGHTHAND_ASSISTANT_MODEL", "") if now["assistant"] == "codex" else ""
            model = None if codex == "usual" else codex or old or None  # the plan's own default, unless one was named
            if model and not catalog.codex_id(model):
                raise Refused(f"{model!r} is not a model of ChatGPT.")
        else:
            old = env.get("RIGHTHAND_ASSISTANT_MODEL", "") if now["assistant"] in ("claude-code", "anthropic-key") else ""
            model = wished(claude or old or ("opus" if assistant == "claude-code" else "haiku"), catalog.known()["claude"])
        out.update(RIGHTHAND_ASSISTANT_VIA=assistant, RIGHTHAND_ASSISTANT_MODEL=model)
        for tool, key, which in (("claude", "RIGHTHAND_CLAUDE_CODE_BIN", "claude-code"), ("codex", "RIGHTHAND_CODEX_BIN", "codex")):
            if assistant == which:
                path = find_tool(tool, env.get(key, ""))
                if not path:
                    name, how = ("Claude Code", "claude, then /login") if tool == "claude" else ("Codex", "codex login")
                    raise Refused(f"{name} was not found on this Mac. Install it, sign in (in Terminal: {how}), and choose this again.")
                if key not in env and now["assistant"] != which:  # where it is, for the adapter; a path already chosen stays
                    out[key] = path
        if assistant == "anthropic-key" and not (KEY_FILE.exists() and KEY_FILE.stat().st_size > 0):
            raise Refused("No Anthropic key is stored yet. Type it in first.")
        if local == "none":  # it does everything: questions, dictation clean-up, meeting notes
            # (the lines for the model on this Mac stay: with a cloud address set they are not used, and they are
            # there again when he comes back to it)
            out.update(RIGHTHAND_LLM_CLOUD_URL=adapter(env) + "/v1", RIGHTHAND_LLM_CLOUD_MODEL="as-chosen",  # which one, the adapter knows
                      
                       RIGHTHAND_ASSISTANT_URL=None)
        else:
            out.update(RIGHTHAND_ASSISTANT_URL=adapter(env) + "/v1/chat/completions")
    elif assistant == "local":
        out.update(RIGHTHAND_ASSISTANT_VIA=None, RIGHTHAND_ASSISTANT_MODEL=None, RIGHTHAND_ASSISTANT_URL=None)
    return {k: v for k, v in out.items() if env.get(k) != v}


def rewrite(new: dict) -> None:
    """Sets and removes lines in machine.env. Every other line, comments included, stays as it is."""
    left, lines = dict(new), []
    for line in ENV_FILE.read_text().splitlines():
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)=", line)
        if not m or m.group(1) not in new:
            lines.append(line)
        elif m.group(1) in left:
            value = left.pop(m.group(1))
            if value is not None:
                lines.append(f'{m.group(1)}="{value}"')
    lines += [f'{k}="{v}"' for k, v in left.items() if v is not None]
    tmp = ENV_FILE.with_suffix(".env.new")
    tmp.write_text("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(ENV_FILE)


def folder_bytes(folder: Path) -> int:
    total = 0
    for root, _, files in os.walk(folder):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def install(watch: Path = None, gb: int = 0) -> tuple:
    """Runs ./install.sh --settings, passing on its steps. -> (exit status, last lines, whether services were touched)"""
    path = os.pathsep.join([str(HOME / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin", os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")])
    proc = subprocess.Popen(["/bin/zsh", str(REPO / "install.sh"), "--settings"], cwd=str(REPO), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True, env={**os.environ, "PATH": path})
    state = {"step": "", "restarting": False}

    def stop(*_):  # Cancel in Settings; once the services are being restarted it runs to the end
        if not state["restarting"]:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
    signal.signal(signal.SIGTERM, stop)

    def progress():
        while proc.poll() is None:
            if watch is not None and state["step"].startswith("Downloading"):
                emit(step=state["step"], bytes=folder_bytes(watch), gb=gb)
            time.sleep(2)
    threading.Thread(target=progress, daemon=True).start()
    tail: list = []
    for line in proc.stdout:
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).strip()
        if line.startswith("==> "):
            state["step"] = line[4:]
            state["restarting"] = state["restarting"] or state["step"].startswith("Starting the services")
            emit(step=state["step"], cancel=not state["restarting"])
        elif line:
            tail = (tail + [line])[-6:]
    return proc.wait(), tail, state["restarting"]


def labels(new: dict) -> list:
    """The services to start again for these changes; None: more than that (install.sh)."""
    if set(new) <= MODEL_ONLY:
        return []
    if any(not k.startswith("RIGHTHAND_ASSISTANT_") and k not in ("RIGHTHAND_CLAUDE_CODE_BIN", "RIGHTHAND_CODEX_BIN") for k in new):
        return None
    return ["app.righthand.assistant", "app.righthand.agent"]


def start_again(which: list) -> None:
    """Writes the launch agents anew and starts these services again. The model on this Mac stays loaded: starting that one
    again took most of the time, and has nothing to do with it."""
    domain = f"gui/{os.getuid()}"
    said = subprocess.run([sys.executable, str(REPO / "scripts" / "services.py"), "write"], capture_output=True, text=True, check=True).stdout.split()

    def one(label: str) -> None:
        subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True, check=False)
        until = time.time() + 20
        while time.time() < until and subprocess.run(["launchctl", "print", f"{domain}/{label}"], capture_output=True, check=False).returncode == 0:
            time.sleep(0.05)
        if label not in said:
            return  # nothing paid for any more
        for _ in range(5):
            p = subprocess.run(["launchctl", "bootstrap", domain, str(HOME / "Library" / "LaunchAgents" / f"{label}.plist")], capture_output=True, check=False)
            if p.returncode == 0:
                return
            time.sleep(0.5)
    jobs = [threading.Thread(target=one, args=(label,)) for label in which]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()


def answering(env: dict, wait: float = 60) -> list:
    """Waits for the restarted services to answer. -> the names of those that still do not (none: all is well)."""
    ports = {"the model's front door": 8750, "the assistant": 8753}
    if env.get("RIGHTHAND_ASSISTANT_VIA"):
        ports["the adapter for the paid model"] = int(env.get("RIGHTHAND_ASSISTANT_PORT", "8757"))
    until = time.time() + wait
    while True:
        down = []
        for name, port in ports.items():
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2).close()
            except urllib.error.HTTPError:
                pass  # it answered, which is all that is asked here
            except OSError:
                down.append(name)
        if not down or time.time() > until:
            return down
        time.sleep(0.15)


def apply(local: str, assistant: str, claude: str, codex: str = "") -> int:
    if not ENV_FILE.exists():
        raise Refused("Righthand is not set up on this Mac yet: run ./install.sh in its folder first.")
    env = machine_env()
    new = changes(env, local, assistant, claude, codex)
    if not new:
        emit(done=True, changed=False)
        return 0
    which = labels(new)
    if which == []:  # also during a call: nothing stops for it
        rewrite(new)
        emit(done=True, changed=True)
        return 0
    if recording():
        raise Refused("A call is being recorded. Changing the model restarts the assistant; do it after the call.")
    shutil.copy2(ENV_FILE, BACKUP)
    rewrite(new)
    after = machine_env()
    watch = model_dir(after) / after["RIGHTHAND_LLM_LOCAL_MODEL"] if after.get("RIGHTHAND_LLM_HF_REPO") else None
    gb = next((m["gb"] for m in LOCAL.values() if m["repo"] == after.get("RIGHTHAND_LLM_HF_REPO")), 0)
    if which is None:
        emit(step="Applying", cancel=True)
        code, tail, restarted = install(watch, gb)
    else:
        emit(step="Starting the assistant again", cancel=False)
        code, tail, restarted = 0, [], True
        try:
            start_again(which)
        except (OSError, subprocess.SubprocessError) as e:
            code, tail = 1, [f"the services could not be started again ({type(e).__name__})"]
    down: list = []
    if code == 0:
        emit(step="Waiting for the services to answer", cancel=False)
        down = answering(after)
        if not down:
            emit(done=True, changed=True)
            return 0
    shutil.copy2(BACKUP, ENV_FILE)  # back to what worked
    if restarted:
        emit(step="Going back to the settings from before", cancel=False)
        try:
            install() if which is None else start_again(which)
        except (OSError, subprocess.SubprocessError):
            tail.append("nor with the settings from before: run ./install.sh")
    if down:
        why = f"With the new choice {' and '.join(down)} did not start (see ~/Library/Logs/righthand)."
    elif code in (-signal.SIGTERM, 143):
        why = "Stopped."
    else:
        why = "; ".join(tail[-3:]) or f"install.sh ended with status {code}"
    emit(error=why + " The settings are as they were before.")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--look", action="store_true")
    a = sub.add_parser("apply")
    a.add_argument("--local", default="keep", choices=[*LOCAL, "none", "keep"])
    a.add_argument("--assistant", default="keep", choices=["local", *PAID, "keep"])
    a.add_argument("--claude-model", default="")
    a.add_argument("--codex-model", default="")
    args = ap.parse_args()
    if args.cmd == "status":
        print(json.dumps(status(args.look)))
        return 0
    try:
        return apply(args.local, args.assistant, args.claude_model, args.codex_model)
    except Refused as e:
        emit(error=str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())

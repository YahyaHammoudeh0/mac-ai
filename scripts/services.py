#!/usr/bin/python3
"""Writes Righthand's launchd agents (~/Library/LaunchAgents/app.righthand.*.plist) for this Mac.

Everything that differs from one Mac to another (which Python, where the models are, a cloud model) is read from
~/.config/righthand/machine.env, which install.sh writes. Run by install.sh; safe to run again at any time.
Works with the Python 3.9 that comes with Apple's command line tools.

    services.py write    write the plist files, print the labels to load (one per line)
    services.py labels   print every label Righthand may have installed
"""
import os
import plistlib
import sys
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parent.parent
ENV_FILE = HOME / ".config" / "righthand" / "machine.env"
LOGS = HOME / "Library" / "Logs" / "righthand"
AGENTS = HOME / "Library" / "LaunchAgents"
ALL = ["app.righthand.llm", "app.righthand.assistant", "app.righthand.speech", "app.righthand.agent", "app.righthand.mcpfs", "app.righthand.app"]
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def machine_env():
    env = {}
    try:
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                env[k.strip()] = os.path.expanduser(v)
    except OSError:
        pass
    return env


def service(label, args, env, log, interactive=True):
    d = {"Label": label, "ProgramArguments": [str(a) for a in args],
         "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "PATH": PATH, **env},
         "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 15,
         "StandardOutPath": str(LOGS / log), "StandardErrorPath": str(LOGS / log)}
    if interactive:
        d["ProcessType"] = "Interactive"
    return d


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "labels":
        print("\n".join(ALL))
        return
    env = machine_env()
    py = env.get("RIGHTHAND_PYTHON") or str(REPO / ".venv" / "bin" / "python")
    py_llm = env.get("RIGHTHAND_LLM_PYTHON") or py
    # what the services read from their environment: Righthand's own settings and where Hugging Face models are kept
    passed = {k: v for k, v in env.items() if k.startswith(("RIGHTHAND_", "HF_")) and k not in ("RIGHTHAND_PYTHON", "RIGHTHAND_LLM_PYTHON", "RIGHTHAND_SIGN_IDENTITY")}
    passed.setdefault("HF_HUB_OFFLINE", "1")  # models are downloaded by install.sh, never behind your back
    plists = {
        "app.righthand.llm": service("app.righthand.llm", [py_llm, "-I", REPO / "llm" / "proxy.py"], passed, "llm.log"),
        "app.righthand.speech": service("app.righthand.speech", [py, "-I", REPO / "asr" / "service.py"], passed, "speech.log"),
        "app.righthand.agent": service("app.righthand.agent", [py, "-I", REPO / "agent" / "service.py"], passed, "agent.log"),
        "app.righthand.app": {"Label": "app.righthand.app",
                          "ProgramArguments": [str(HOME / "Applications" / "Righthand.app" / "Contents" / "MacOS" / "Righthand")],
                          "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 10,
                          "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua"},
    }
    # Optional: a paid model for Ask Righthand. The adapter runs only where one has been chosen: with an Anthropic API
    # key (billed by use), or through a tool signed in to a subscription (Claude Code, Codex).
    via = env.get("RIGHTHAND_ASSISTANT_VIA", "").lower()
    if via:
        bridge = "claude_bridge.py" if via == "anthropic-key" else "plan_bridge.py"
        plists["app.righthand.assistant"] = service("app.righthand.assistant", [py, "-I", REPO / "llm" / bridge], passed, "assistant.log")
    # Optional: tools from other MCP servers as shell commands. Only where it has been set up.
    mcpfs_config = HOME / ".config" / "righthand" / "mcpfs.json"
    if mcpfs_config.exists():
        plists["app.righthand.mcpfs"] = service(
            "app.righthand.mcpfs", [py, "-I", REPO / "mcpfs" / "cli.py", "mount", "--config", mcpfs_config,
                                HOME / ".local" / "state" / "righthand" / "mcpfs"], passed, "mcpfs.log", interactive=False)
    LOGS.mkdir(parents=True, exist_ok=True)
    AGENTS.mkdir(parents=True, exist_ok=True)
    for label in ALL:
        path = AGENTS / (label + ".plist")
        if label in plists:
            with open(path, "wb") as f:
                plistlib.dump(plists[label], f)
            print(label)
        elif path.exists():
            path.unlink()


if __name__ == "__main__":
    main()

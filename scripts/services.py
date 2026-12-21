#!/usr/bin/python3
"""Writes MacAI's launchd agents (~/Library/LaunchAgents/app.macai.*.plist) for this Mac.

Everything that differs from one Mac to another (which Python, where the models are, a cloud model) is read from
~/.config/mac-ai/machine.env, which install.sh writes. Run by install.sh; safe to run again at any time.
Works with the Python 3.9 that comes with Apple's command line tools.

    services.py write    write the plist files, print the labels to load (one per line)
    services.py labels   print every label MacAI may have installed
"""
import os
import plistlib
import sys
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parent.parent
ENV_FILE = HOME / ".config" / "mac-ai" / "machine.env"
LOGS = HOME / "Library" / "Logs" / "mac-ai"
AGENTS = HOME / "Library" / "LaunchAgents"
ALL = ["app.macai.llm", "app.macai.claude", "app.macai.speech", "app.macai.agent", "app.macai.mcpfs", "app.macai.app"]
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
    py = env.get("MACAI_PYTHON") or str(REPO / ".venv" / "bin" / "python")
    py_llm = env.get("MACAI_LLM_PYTHON") or py
    # what the services read from their environment: MacAI's own settings and where Hugging Face models are kept
    passed = {k: v for k, v in env.items() if k.startswith(("MACAI_", "HF_")) and k not in ("MACAI_PYTHON", "MACAI_LLM_PYTHON", "MACAI_SIGN_IDENTITY")}
    passed.setdefault("HF_HUB_OFFLINE", "1")  # models are downloaded by install.sh, never behind your back
    plists = {
        "app.macai.llm": service("app.macai.llm", [py_llm, "-I", REPO / "llm" / "proxy.py"], passed, "llm.log"),
        "app.macai.speech": service("app.macai.speech", [py, "-I", REPO / "asr" / "service.py"], passed, "speech.log"),
        "app.macai.agent": service("app.macai.agent", [py, "-I", REPO / "agent" / "service.py"], passed, "agent.log"),
        "app.macai.app": {"Label": "app.macai.app",
                          "ProgramArguments": [str(HOME / "Applications" / "MacAI.app" / "Contents" / "MacOS" / "MacAI")],
                          "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 10,
                          "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua"},
    }
    # Optional: Ask MacAI on Claude. The adapter runs only where a Claude model has been chosen: with an Anthropic
    # API key (billed by use), or through Claude Code on a Claude subscription (MACAI_CLAUDE_VIA=subscription).
    if env.get("MACAI_CLAUDE_MODEL"):
        bridge = "claude_code_bridge.py" if env.get("MACAI_CLAUDE_VIA", "").lower() == "subscription" else "claude_bridge.py"
        plists["app.macai.claude"] = service("app.macai.claude", [py, "-I", REPO / "llm" / bridge], passed, "claude.log")
    # Optional: tools from other MCP servers as shell commands. Only where it has been set up.
    mcpfs_config = HOME / ".config" / "mac-ai" / "mcpfs.json"
    if mcpfs_config.exists():
        plists["app.macai.mcpfs"] = service(
            "app.macai.mcpfs", [py, "-I", REPO / "mcpfs" / "cli.py", "mount", "--config", mcpfs_config,
                                HOME / ".local" / "state" / "mac-ai" / "mcpfs"], passed, "mcpfs.log", interactive=False)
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

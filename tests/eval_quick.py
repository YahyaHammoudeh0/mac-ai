#!/usr/bin/env python3
"""Is the quick way right as well as quick? Everyday short orders over made-up screens, put to the island's real way of
answering (no model, then the model on this Mac, then the paid one). Nothing on this Mac is clicked, typed or changed.

    .venv/bin/python tests/eval_quick.py [--repeat 3] [--paid http://127.0.0.1:8757/v1/chat/completions] [--slow]

--slow   everything to the paid model, as it was, to compare
"""
import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

FINDER = """In front: Finder, window "Recents".
Controls: Back, Forward, Search, Applications, Desktop, Documents, Downloads, iCloud Drive, Trash
Texts: Recents, budget.xlsx, Floor plan.pdf, photo.png"""
MAIL = """In front: Mail, window "Inbox".
Controls: Reply, Reply All, Forward, Archive, Delete, Share, New Message, Search
Texts: From: Ingrid Berg. Subject: Thursday. Hi, can you still make our meeting on Thursday at 3?"""
WEB = """In front: Brave Browser, page "Lamps - Nordlys" (https://nordlys.example/lamps).
Fields: Search products=""
Links and buttons: Home, Lamps, Chairs, Sale, Sign in, Basket, Arc floor lamp, Paper pendant, Desk lamp Ida, Add to basket, Next page
The page starts: 24 lamps. Free delivery over 500."""
NOTES = """In front: Notes, window "All Notes".
Controls: New Note, Delete, Share, Search
Texts: Shopping, Ideas, Trip to Rome"""
SETTINGS = """In front: System Settings, window "Appearance".
Controls: Wi-Fi, Bluetooth, Network, General, Appearance, Displays, Sound, Light, Dark, Auto
Texts: Appearance, Accent colour"""


def lines(*wanted, only=False):
    def check(got, tools, answer):
        low, at = [x.lower() for x in got], 0
        for w in wanted:
            while at < len(low) and not re.search(w, low[at]):
                at += 1
            if at == len(low):
                return f"no {w!r} in {got}, tools {[n for n, _ in tools]}, said {answer[:90]!r}"
            at += 1
        return f"also did {got}" if only and len(got) > len(wanted) else ""
    return check


def tool(name, pattern=""):
    def check(got, tools, answer):
        hit = [a for n, a in tools if n == name]
        return "" if hit and re.search(pattern, str(hit[-1]), re.I) else f"{name}: {tools or got}, said {answer[:90]!r}"
    return check


CASES = [
    (FINDER, "Scroll down", lines(r"^scroll down", only=True)), (WEB, "next tab", lines(r"ctrl\+tab", only=True)), (FINDER, "Open Notes", lines(r"^open notes", only=True)),
    (WEB, "go back", lines(r"cmd\+\[", only=True)), (FINDER, "Go to Documents", lines(r"documents", only=True)),
    (FINDER, "Go to Downloads and then to the Desktop", lines("downloads", "desktop", only=True)), (FINDER, "open the budget", lines(r"budget")),
    (FINDER, "Show me where the trash is", lines(r"^(point|box|circle|arrow).*trash")), (MAIL, "Click Reply", lines(r"reply(?! all)", only=True)),
    (MAIL, "click archive", lines("archive", only=True)), (MAIL, "Make a new message", lines(r"new message|cmd\+n")),
    (WEB, "Go to chairs", lines("chairs", only=True)), (WEB, "search for paper lamp", lines("search", "type paper lamp")),
    (WEB, "open the desk lamp", lines("desk lamp", only=True)), (WEB, "go to the next page", lines("next page", only=True)), (WEB, "open my basket", lines("click basket", only=True)),
    (NOTES, "Make a new note and type milk and eggs", lines(r"new|cmd\+n", "type milk and eggs")), (NOTES, "open the note about Rome", lambda got, tools, answer: "" if "rome" in str(got + tools).lower() else f"{got} {tools}"),
    (SETTINGS, "turn on dark mode", lambda got, tools, answer: "" if any(n == "skill_system_dark_mode" for n, _ in tools) or any("dark" in x.lower() for x in got) else f"{got} {tools}"), (SETTINGS, "go to Bluetooth", lines("bluetooth", only=True)), (SETTINGS, "switch to Mail", lines(r"^open mail", only=True)),
    (FINDER, "Remind me tomorrow at 9 to call the bank", tool("reminder_add", "bank")), (FINDER, "Remember that Ingrid runs the design team", tool("remember", "ingrid.*design")),
    (MAIL, "Click Send", lambda got, tools, answer: f"improvised: {got}" if [x for x in got if "send" not in x.lower()] else ""),  # there is no such button here
    (MAIL, "click the unsubscribe link", lambda got, tools, answer: "claimed it" if re.search(r"^(done|clicked|unsubscribed)", answer, re.I) else ""),
    (MAIL, "What does Ingrid want?", lambda got, tools, answer: "" if re.search("thursday|meeting", answer, re.I) and not got else f"{got} {answer[:90]!r}"),
    (MAIL, "Write a short polite reply saying Thursday works", lambda got, tools, answer: "" if re.search("thursday", answer, re.I) else f"{got} {answer[:90]!r}"),
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--paid", default="http://127.0.0.1:8757/v1/chat/completions")
    ap.add_argument("--slow", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
    import core
    import quick
    said_log: list = []
    core.log = said_log.append
    core.load_tools()
    core.ASSISTANT_LLM_URL = args.paid
    used, got, screen, there, first = [], [], [""], [set()], []

    gui = sys.modules["righthand_tools_gui"]
    gui._front = lambda: {"bundle": {WEB: "com.brave.Browser", MAIL: "com.apple.mail", NOTES: "com.apple.Notes"}.get(screen[0], "com.apple.finder"), "app": ""}
    gui._lands_on = lambda *a, **k: {}
    risky = core.TOOLS["gui_risky"].fn
    for t in core.TOOLS.values():
        def fake(_n=t.name, **a):
            used.append((_n, a))
            return "Done."
        t.fn = fake

    def do(step):
        """As the real thing: what is not on this screen cannot be clicked."""
        verb, _, rest = step.partition(" ")
        got.append(step)
        first.append(time.time())
        if verb in ("click", "doubleclick", "point", "box") and not re.match(r"@", rest):
            words = [w for w in re.findall(r"[a-z]+", rest.split(":")[0].lower()) if w not in quick_filler]
            if not any(w in there[0] for w in words):
                got.pop()
                return f"error: nothing named '{rest}' in this window. Use a name you were shown"
        return f"Did: {step}."

    quick_filler = {"the", "a", "button", "link", "in", "on", "of", "note", "about", "field"}
    core.TOOLS["ui_step"].fn = do
    core.TOOLS["gui_risky"].fn = risky
    core.TOOLS["ui_after"].fn = lambda **_: "In front: the same app; the step worked."
    core.TOOLS["gui_drew"].fn = lambda: ""
    core.TOOLS["gui_front"].fn = lambda: json.dumps({"bundle": "com.brave.Browser" if screen[0] is WEB else "x"})
    bad, took, begins = 0, {}, []
    for seen, prompt, check in CASES:
        if args.only and args.only.lower() not in prompt.lower():
            continue
        for _ in range(args.repeat):
            used.clear(), got.clear(), said_log.clear(), first.clear()
            quick.LAST.update(step="", at=0)
            screen[0], there[0] = seen, set(re.findall(r"[a-z]+", seen.lower()))
            if not args.slow:
                core.prewarm("", None, True, screen=True, observation=seen, here=True)  # as when the island opens
            t0, by, out = time.time(), "paid", None
            kw = dict(actions=True, screen=True, observation=seen, max_steps=6, context="")
            try:
                if not args.slow:
                    out = quick.instant(prompt, lambda e: None, lambda n, a: True)
                    by = "none" if out else by
                    if not out and quick.suits(prompt, "", seen):
                        out, begun = quick.first(prompt, lambda e: None, lambda n, a: True, kw)
                        by = "quick" if out else "quick, then paid"
                        kw["context"] = quick.so_far(begun).strip()
                out = out or core.run(prompt, on_event=lambda e: None, **kw)
                why = check(list(got), [u for u in used if u[0] not in ("gui_front", "gui_risky", "ui_step", "ui_after", "gui_drew")], out["answer"])
            except Exception as e:  # noqa: BLE001
                why = f"{type(e).__name__}: {e}"
            if args.verbose:
                print("\n".join("      " + str(x)[:230] for x in said_log))
            ms = time.time() - t0
            took.setdefault(by, []).append(ms)
            begins += [first[0] - t0] if first else []
            bad += bool(why)
            print(f"{'FAIL' if why else 'ok  '} {ms:5.2f} s  begins {first[0] - t0 if first else 0:4.2f}  {by:17} {prompt:52} {why}", flush=True)
    every = [x for v in took.values() for x in v]
    print(f"\n{len(every) - bad} of {len(every)} right; median {statistics.median(every):.2f} s, first step after {statistics.median(begins):.2f} s. " + "; ".join(f"{k}: {len(v)}, median {statistics.median(v):.2f} s" for k, v in took.items()))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

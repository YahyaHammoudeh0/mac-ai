"""What the island can answer faster than its paid model does.

Two ways, each with a switch of its own in Settings > Ask Righthand > Speed. A caller that does not ask for them
(`"instant": true`, `"quick": true` in /ask) gets neither.

  instant   "scroll down", "next tab", "open Safari": what can only mean one thing is done as it stands, with no model.
            Everything else goes on to one. A phrase that merely begins like a command ("open Safari and find...",
            "scroll down to the price") is not one.
  quick     "click Reply", "go to Documents and then Downloads", "remind me at 5 to call": short orders of the kind the
            model on this Mac gets right go to that one first. It answers in a third of the time. Where it gets stuck the
            paid model takes over, and is told what has been done.

Neither goes round a check: every step is an ordinary step (gui.py), and what sends, deletes or pays is shown to him
first, as always.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from collections.abc import Callable

import core

# ---------------------------------------------------------------------------------------------- without a model

BROWSERS = {"com.brave.Browser", "com.google.Chrome", "com.apple.Safari", "company.thebrowser.Browser", "com.microsoft.edgemac",
            "org.mozilla.firefox", "com.vivaldi.Vivaldi", "com.operasoftware.Opera"}
FINDER = "com.apple.finder"
AGAIN_S = 15  # "more" belongs to a scroll that was no longer ago than this
LAST: dict = {"step": "", "at": 0.0}  # the last scroll done here

_BEFORE = re.compile(r"^(?:(?:please|hey righthand|righthand|ok|okay|now|can you|could you|would you|just)[,\s]+)+", re.I)
_AFTER = re.compile(r"[,\s]+(?:please|for me|now|thanks|thank you)$", re.I)
_A_LITTLE = r"(?P<little>\s+(?:a\s+)?(?:little|bit|little bit|tad)(?:\s+more)?)"
_SCROLL = re.compile(rf"^(?:scroll|go|move)\s+(?P<way>up|down|left|right)(?:{_A_LITTLE}|(?P<lot>\s+a\s+lot)|(?P<more>\s+(?:more|again)))?$")
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_NAMED_KEYS = {"enter": "return", "return": "return", "escape": "escape", "esc": "escape", "tab": "tab", "space": "space", "spacebar": "space",
               "delete": "delete", "backspace": "delete", "up": "up", "down": "down", "left": "left", "right": "right", "home": "home",
               "end": "end", "page up": "pageup", "page down": "pagedown"}
_MODS = {"command": "cmd", "cmd": "cmd", "control": "ctrl", "ctrl": "ctrl", "option": "option", "alt": "option", "shift": "shift"}

# (what he says, the step, what he is told, where it is meant: "" anywhere, "web" a browser, "web finder" also the Finder)
# In other apps the same keys mean something else: cmd+r answers a mail, cmd+[ moves a line of code.
_SAID: list[tuple[re.Pattern, str, str, str]] = [(re.compile(rf"^(?:{said})$"), step, tell, where) for said, step, tell, where in (
    (r"(?:scroll |go )?(?:all the way )?(?:back )?to the (?:very )?top(?: of the page)?|scroll to top", "key cmd+up", "At the top.", "web"),
    (r"(?:scroll |go )?(?:all the way )?(?:down )?to the (?:very )?(?:bottom|end)(?: of the page)?|scroll to bottom", "key cmd+down", "At the bottom.", "web"),
    (r"(?:scroll )?(?:down )?(?:a|one) (?:page|screen)(?: down)?|page down|next page down", "key pagedown", "A page down.", ""),
    (r"(?:scroll )?(?:up )(?:a|one) (?:page|screen)|(?:a|one) (?:page|screen) up|page up", "key pageup", "A page up.", ""),
    (r"(?:go to |switch to )?(?:the )?next tab", "key ctrl+tab", "Next tab.", ""),
    (r"(?:go to |switch to )?(?:the )?(?:previous|last|prior) tab", "key ctrl+shift+tab", "Previous tab.", ""),
    (r"(?:open )?(?:a )?new tab", "key cmd+t", "New tab.", "web"),
    (r"close (?:this |the )?tab", "key cmd+w", "Closed the tab.", "web"),
    (r"(?:re-?open|bring back|restore) (?:the |that |my )?(?:last |closed )+tab", "key cmd+shift+t", "Brought the tab back.", "web"),
    (r"(?:go )?back(?: a page)?|(?:go to )?(?:the )?previous page", "key cmd+[", "Back.", "web finder"),
    (r"go forward(?: a page)?", "key cmd+]", "Forward.", "web finder"),
    (r"(?:reload|refresh)(?: (?:the|this) (?:page|tab|site))?", "key cmd+r", "Reloaded.", "web"),
    (r"zoom in", "key cmd+=", "Zoomed in.", ""),
    (r"zoom out", "key cmd+-", "Zoomed out.", ""),
    (r"(?:reset (?:the )?zoom|actual size)", "key cmd+0", "Back to normal size.", ""),
    (r"undo(?: (?:that|this|it))?", "key cmd+z", "Undone.", ""),
    (r"redo(?: (?:that|this|it))?", "key cmd+shift+z", "Redone.", ""),
    (r"select (?:all|everything)", "key cmd+a", "All selected.", ""),
    (r"(?:رجوع|ارجع)(?: (?:لورا|للخلف|خطوة))?", "key cmd+[", "رجعت.", "web finder"),
    (r"(?:حد[ّ]?ث|تحديث)(?: الصفحة)?", "key cmd+r", "تم.", "web"),
)]
_ARABIC_SCROLL = {"down": re.compile(r"^(?:(?:انزل|مرر|سكرول)\s+(?:لتحت|تحت|للأسفل|للاسفل|لأسفل|لاسفل|داون)|انزل\s+شوي)$"),
                  "up": re.compile(r"^(?:(?:اطلع|مرر|سكرول|ارفع)\s+(?:لفوق|فوق|للأعلى|للاعلى|لأعلى|لاعلى|اب)|اطلع\s+شوي)$")}
_FOLDERS = {"downloads": "~/Downloads", "documents": "~/Documents", "desktop": "~/Desktop", "pictures": "~/Pictures", "movies": "~/Movies",
            "applications": "/Applications", "home": "~"}
# endings that are nearly always a web address when he names one. Left out on purpose: what is also the ending of a file
# (readme.md, build.sh, main.py, movie.mov, notes.pages, notes.app, logo.ai)
_SITE = re.compile(r"^(?:https?://)?(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:com|org|net|io|dev|co|edu|gov|me|tv|info|eu|uk|de|fr|jo|sa|ae|eg|us|ca|gg|xyz)"
                   r"(?::\d{2,5})?(?:/[^\s]*)?$", re.I)
_OPEN = re.compile(r"^(?:open|launch|start|switch to|go to|bring up|افتح|شغ[ّ]?ل)\s+(.+)$", re.I)


def plain(text: str) -> str:
    """What he said without the courtesies and the full stop dictation puts at its end."""
    s = " ".join(unicodedata.normalize("NFC", text).replace("’", "'").split())
    s = _BEFORE.sub("", s).rstrip(" .!,;")
    return _AFTER.sub("", s).rstrip(" .!,;")


def _keys(said: str) -> str:
    """"command shift t" or "cmd+t" as the step's keys; "" unless every part is a key and just one is not a modifier."""
    s = re.sub(r"^the\s+|\s+keys?$", "", said.strip().lower())
    if s in _NAMED_KEYS:
        return _NAMED_KEYS[s]
    parts = [p for p in re.split(r"\s*\+\s*|\s+", s) if p and p != "and"]
    mods: list[str] = []
    while parts and parts[0] in _MODS:
        mods.append(_MODS[parts.pop(0)])
    last = " ".join(parts)
    key = _NAMED_KEYS.get(last) or (last if re.fullmatch(r"[a-z0-9]|f(?:[1-9]|1[0-2])", last) else "")
    if not key or not mods and len(key) == 1:  # "press a": the letter, or a button called A? not certain
        return ""
    return "+".join([*dict.fromkeys(mods), key])


def _app(name: str) -> str:
    """The app that is called just that, or "". Never the nearest one: a guess is the model's to make, which sees the screen."""
    import sys
    mac = sys.modules.get("righthand_tools_mac")
    if mac is None:
        return ""
    want = mac._squash(name)
    if not want:
        return ""
    want = mac.APP_ALIASES.get(want, want)
    hits = [a for a in mac.installed_apps() if want in (mac._squash(a), mac._squash(re.sub(r"\s*\([^)]*\)", "", a)))]
    return hits[0] if len(hits) == 1 else ""


def match(prompt: str, front: Callable[[], str], now: float | None = None) -> tuple[str, str] | None:
    """(the step, what he is told) for what can only mean one thing, else None. front() says which app is in front, by its
    bundle; it is asked only where that matters."""
    if len(prompt) > 90 or "\n" in prompt.strip():
        return None
    said, now = plain(prompt), time.time() if now is None else now
    low = said.lower()
    if not low:
        return None
    if m := _SCROLL.match(low):
        if m["way"] in ("left", "right") and not low.startswith("scroll"):
            return None  # "go right"
        n = 2 if m["little"] else 20 if m["lot"] else 6
        return f"scroll {m['way']} {n}", f"Scrolled {m['way']}."
    for way, rx in _ARABIC_SCROLL.items():
        if rx.match(said):
            return f"scroll {way} {2 if 'شوي' in said else 6}", "تم."
    if LAST["step"] and now - LAST["at"] < AGAIN_S:
        if re.fullmatch(r"(?:(?:and )?again|(?:some )?more|once more|keep (?:going|scrolling)|further|كمان|كمان شوي)", low):
            return LAST["step"], "Scrolled on."
        if re.fullmatch(r"(?:a )?(?:little|bit|little bit) more", low):
            return re.sub(r"\d+$", "2", LAST["step"]), "Scrolled on."
    for rx, step, tell, where in _SAID:
        if rx.match(low):
            at = front() if where else ""
            return (step, tell) if not where or at in BROWSERS or ("finder" in where and at == FINDER) else None
    if m := re.match(r"^(?:press|hit)\s+(.+)$", low):
        keys = _keys(m[1])
        return (f"key {keys}", f"Pressed {keys}.") if keys else None
    if m := _OPEN.match(said):
        what = m[1].strip().strip("\"'“”")
        if _SITE.match(what):
            return f"go {what}", f"Opened {re.sub(r'^https?://', '', what)}."
        name = re.sub(r"^(?:the|my)\s+|\s+(?:app|application)$", "", what, flags=re.I)
        app = "" if low.startswith("go to") and name == what.strip() else _app(name)  # "go to Messages" may be a part of what is in front
        if app:
            return f"open {app}", f"Opened {app}."
        folder = re.sub(r"\s+folder$", "", name, flags=re.I).lower()
        if folder in _FOLDERS and (folder != name.lower() or low.startswith(("open", "افتح"))):  # "go to Documents" may be a tab in what is in front
            return f"open {_FOLDERS[folder]}", f"Opened {folder.capitalize()}."
    return None


def front() -> str:
    try:
        return str(json.loads(core.call_tool("gui_front", {}) or "{}").get("bundle") or "")
    except ValueError:
        return ""


def instant(prompt: str, emit: Callable[[dict], None], confirm: Callable[[str, dict], bool]) -> dict | None:
    """Do it if it is one of these. None: it is not, or did not work, and is a model's to answer."""
    if "ui_step" not in core.TOOLS:
        return None
    t0 = time.time()
    hit = match(prompt, front)
    if not hit:
        return None
    step, tell = hit
    emit({"tool": "ui", "args": {"do": [step]}})
    if not confirm("ui", {"do": [step]}):
        emit({"result": {"tool": "ui", "ok": False, "error": core.REFUSED}})
        return {"answer": "I left it alone.", "steps": [{"tool": "ui", "args": {"do": [step]}, "result": core.REFUSED}], "failed": [], "ms": _ms(t0)}
    r = core.call_tool("ui_step", {"step": step})
    core.log(f"instant: > {core.unsaid(step)} -> {'did not work: ' + r[:120] if r.startswith('error') else 'done'} in {_ms(t0)} ms")
    if r.startswith("error"):
        return None
    LAST.update(step=step if step.startswith("scroll ") else "", at=time.time())
    emit({"result": {"tool": "ui", "ok": True, "error": ""}})
    return {"answer": tell, "steps": [{"tool": "ui", "args": {"do": [step]}, "result": r}], "failed": [], "ms": _ms(t0)}


def _ms(t0: float) -> int:
    return round((time.time() - t0) * 1000)


# --------------------------------------------------------------------------------------- the model on this Mac first

WORDS = 16         # an order longer than this has something in it to think about
PATIENCE = 2.5     # seconds without a word from it (it is busy with a meeting, or still being loaded): the other one is asked
AT_MOST = 12.0     # seconds for all of it

_DOES = re.compile(r"^(?:click|tap|press|hit|open|launch|close|go|switch|scroll|show me where|point|select|choose|pick|type|play|pause|"
                   r"search (?:for|wikipedia|youtube|google)|minimi[sz]e|make a new|create a new|new|turn (?:on|off)|expand|collapse|hide|focus)\b", re.I)
_NOTES_IT = re.compile(r"^(?:remind me\b|remember (?:that|my|the|i)\b|what(?:'s| is) (?:on )?my (?:day|schedule)\b|brief me$|what did i promise\b|(?:show|list) my to-?dos\b)", re.I)
# What asks for judgement, for words of its own, for the web, or for care
_THINKS = re.compile(r"\b(?:write|writing|reply|answer|draft|compose|rewrite|fix|explain|summar\w*|translate|why|how|compare|research|find out|look up|draw|"
                     r"all|every\w*|each|until|unless|if|when|whenever|except|instead|best|better|cheapest|rename|organi[sz]e|sort|clean|code|debug|check|"
                     r"delete|remove|erase|trash|pay|buy|order|book|send|post|publish|transfer|install|uninstall|format|chart|table|"
                     r"cancel|forward|share|merge|approve|authori[sz]e|confirm|agree|sign|log|run|push|commit|deploy|reset|restart|shut|block|report|invite|leave|"
                     r"call|text|tell|message (?!window)|account|subscription|password|passcode|factor|security|billing|terminal|command)\b|\?", re.I)
# "click Reply": the name of a button may be any of those words
_NAMES_IT = re.compile(r"^(?:click|tap|press|hit)\s+(?:on\s+)?(?:the\s+)?(?!(?:cheapest|best|better|right one)\b)(?:[^\s?]+\s*){1,4}$", re.I)
_GAVE_UP = re.compile(r"\b(?:can(?:no|')t|could(?: ?n[o']t)|unable|not able|did(?: ?n[o']t) (?:find|see|work)|do(?:es)?(?: ?n[o']t) (?:see|find|exist|appear|seem)|"
                      r"no (?:such|button|control|item|element)|not (?:sure|found|visible|there|on screen)|which (?:one|app|of)|sorry|unfortunately|"
                      r"do you mean)\b", re.I)


# "Play the next song" is a button; "play Never Gonna Give You Up" takes knowing where that is to be found
_PLAYS = re.compile(r"\bplay\s+(?!(?:(?:the|my|some|this|that|a)\s+)?(?:music|songs?|tracks?|videos?|playlist|it|this|that|next|previous|last|again)\b)(.+?)(?=\s+(?:and|then|in|on)\b|[.,;]|$)", re.I)


def suits(prompt: str, context: str = "", observation: str | None = None) -> bool:
    """Whether the model on this Mac gets this first. Only where another one answers otherwise, and only what it was seen to
    get right (tests/eval_island.py)."""
    said = plain(prompt)
    if not core.ASSISTANT_LLM_URL or core.LLM_CLOUD_URL or not observation or core.IMAGE_MARK.search(observation):
        return False  # the only model there is; or a window it would have to judge by a picture
    if len(said.split()) > WORDS or "\n" in prompt.strip() or "Selected text:" in context or core.other_service_named(prompt):
        return False
    named = _PLAYS.search(said)
    if named and named[1].lower() not in observation.lower():
        return False  # it is not on the screen. (A second went by before the other one was asked, 2026-12-26)
    if len([x for x in re.split(r"[.;!]\s+", prompt.strip()) if x.strip(" .;!")]) > 2:
        return False  # three sentences are three things to do
    if _NOTES_IT.match(said):
        return not re.search(r"\b(?:every|each|weekdays?|daily|weekly)\b", said, re.I)  # a routine is set up once and then runs unseen
    if re.match(r"^show me where\b", said, re.I) and not re.search(r"\band\b", said, re.I):
        return True  # it draws a ring, and touches nothing
    if _NAMES_IT.match(said) and not re.search(r"\b(?:and|then|if|all|every\w*)\b", said, re.I):
        return True
    return bool(_DOES.match(said)) and not _THINKS.search(said) and len(re.findall(r"\bthen\b|,|\band\b", said)) <= 2


# The only tools with which it may change anything. The others write in his name, run his scripts or delete.
MAY = {"ui", "remember", "reminder_add", "skill_system_dark_mode", "skill_music_control", "mac_set_volume", "notes_open", "meetings_open", "skill_finder_reveal"}


class Leash(core.Stopped):
    """The small model was about to do something nobody asked for."""


class Reached(core.Stopped):
    """What he asked for is in front: nothing more to do, and no need to ask a model whether it is."""


_GOES = re.compile(r"^(?:open|go (?:to|into)|switch to|bring up)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:folder|app|application|window|section|settings|pane|tab|view))?$", re.I)
CHANGES_S = 0.6  # within this a window shows that a step did something


def where_to(prompt: str) -> str:
    """The one place he wants to be ("Beta" of "open the Beta folder"), or "" if it is not as plain as that."""
    m = _GOES.match(plain(prompt))
    return m[1] if m and not re.search(r"\b(?:and|then|in|on|from|with|of|about|next|first|second|last|new)\b|,", m[1], re.I) else ""


def words_of(now: str) -> set[str]:
    """The app and the window in front, of the line the app gives (not what is written in a field there)."""
    return set(re.findall(r"\w+", now.split(". The focused")[0].removeprefix("In front:").lower()))


def look_now(since: str = "", wait: float = 0) -> dict:
    try:
        return json.loads(core.call_tool("gui_now", {"since": since, "wait": wait}) or "{}") if "gui_now" in core.TOOLS else {}
    except ValueError:
        return {}


# Keys it may press without being told to. (Asked to open a folder it once changed how the folder is shown as well.)
KEYS = {"return", "enter", "escape", "tab", "up", "down", "left", "right", "pageup", "pagedown", "space", "cmd+n", "cmd+t", "cmd+f", "cmd+l", "cmd+o", "cmd+[", "cmd+]",
        "cmd+up", "cmd+down"}


_EMPTY = {"the", "a", "an", "in", "of", "on", "at", "to", "and", "for", "with", "my", "show", "open", "button", "link", "tab", "window", "menu", "file", "view", "edit"}


def _named(what: str, said: str) -> bool:
    """Whether he spoke of this: one of its words is one of his, or begins like it ("budget.xlsx" for "the budget")."""
    his = [w for w in said.split() if w not in _EMPTY]
    its = [w for w in re.findall(r"\w+", what.split(":")[0].lower()) if w not in _EMPTY] or re.findall(r"\w+", what.lower())
    return any(a == b or min(len(a), len(b)) >= 4 and (a.startswith(b[:5]) or b.startswith(a[:5])) for a in its for b in his or said.split())


def strays(prompt: str, name: str, args: dict) -> str:
    """Why the model on this Mac may not do this, or "". Asked to click a Send button that was not there, it opened a reply,
    typed "Yes" and pressed the keys that send it (2026-12-26, on a made-up screen). So: it types only what he said, and what
    sends, deletes or pays only where he has named it."""
    said = " ".join(re.findall(r"\w+", prompt.lower()))
    if name not in MAY:
        return f"{name} is not for it"
    for step in args.get("do") or [] if name == "ui" else []:
        typed = core.TYPES.match(step)
        if typed:
            words = re.findall(r"\w+", typed.group(2).replace("\\n", " ").lower())
            if not words or f" {' '.join(words)} " not in f" {said} ":
                return "it would type what he did not say"
            if re.search(r"\\n|[\n\r]", typed.group(2)) and not re.search(r"\b(?:enter|return|line|search|go)\b", said):
                return "it would press Return, which nobody asked for"
        elif re.search(r"@\s*\d", step):
            return "it would click at a place it has not seen"
        elif re.match(r"(?:key|press|hotkey)\b", step, re.I) and not {k.replace("command", "cmd") for k in step.lower().split()[1:]} <= KEYS:
            return "it would press a key nobody asked for"
        elif why := core.call_tool("gui_risky", {"step": step}) if "gui_risky" in core.TOOLS else "":
            rest = re.findall(r"\w+", step.partition(" ")[2].lower())
            if not rest or not set(rest) <= set(said.split()):
                return f"nobody asked for this step ({why})"
        elif not re.match(r"(?:key|press|hotkey|scroll|wait)\b", step, re.I) and not _named(step.partition(" ")[2], said):
            return "nobody spoke of what it would click"
    return ""


def fell_short(out: dict) -> str:
    """Why the paid model should have a go after all, or "". He said no: then nobody tries again."""
    if any(str(s.get("result", "")).startswith(core.REFUSED) for s in out["steps"]):
        return ""
    if not out["steps"]:
        return "it only talked"
    if str(out["steps"][-1].get("result", "")).startswith("error"):
        return "its last step did not work"
    if not out["answer"] or _GAVE_UP.search(out["answer"]):
        return "it gave up"
    return ""


def so_far(out: dict | None) -> str:
    """For the paid model, which goes on from there: what has been done, so that it is not done twice."""
    did = [f"- {' '.join(s['args'].get('do') or []) or s['tool']}: {'did not work' if str(s.get('result', '')).startswith('error') else 'done'}"
           for s in (out or {}).get("steps", [])]
    return ("\n\n(A quicker model has begun this and got stuck. What it did:\n" + "\n".join(did) + "\nGo on from what is on screen now. "
            "Do not do again what is done.)") if did else ""


def first(prompt: str, emit: Callable[[dict], None], confirm: Callable[[str, dict], bool], kw: dict) -> tuple[dict | None, dict | None]:
    """(the answer, None) from the model on this Mac, or (None, how far it got) where the other one has to take over."""
    t0, did, waited, no = time.time(), [], [0.0], []
    goal = where_to(prompt)
    goes = bool(re.match(r"(?:open|go|switch)\b", plain(prompt), re.I))
    at = look_now() if goes else {}

    def moved_on() -> None:
        """After a click that was to lead somewhere: did it? The window says so, not the model. (It selected a folder, went
        back, and reported having been in it.) Pages in a browser take their time, and are looked at anyway."""
        step = str((did[-1]["args"].get("do") or [""])[0])
        if not at.get("now") or at.get("bundle") in BROWSERS or not re.match(r"(?:double-?)?(?:click|open)\b", step, re.I):
            return
        since, until = at["now"], time.time() + CHANGES_S
        while True:  # the keyboard may move first, and the window a moment later
            now = look_now(since, max(0.05, until - time.time()))
            if not now.get("now"):
                return
            if words_of(now["now"]) != words_of(at["now"]) or time.time() >= until:
                break
            since = now["now"]
        if words_of(now["now"]) == words_of(at["now"]):
            did[-1]["result"] = "error"
            raise Leash("the step changed nothing")
        at.update(now)
        if goal and set(re.findall(r"\w+", goal.lower())) <= words_of(now["now"]):
            raise Reached(goal)

    def asked(name: str, args: dict) -> bool:
        if why := strays(prompt, name, args):
            raise Leash(why)
        before = [d for d in did[:-1] if d["result"] == "ok" and d["args"] == args and d["tool"] == name]
        if before and not re.search(r"\b(?:twice|times|again|double)\b", prompt, re.I) and not str((args.get("do") or [""])[0]).startswith(("scroll", "key ")):
            raise Leash("it repeats itself")
        t = time.time()
        yes = confirm(name, args)
        waited[0] += time.time() - t  # what he takes to decide is not its time
        if not yes:
            no.append(name)
        return yes

    def tell(e: dict) -> None:
        if "delta" in e:
            return  # its words are shown once it is known that they are the answer
        if "tool" in e and goes and e["tool"] in ("gui_look", "gui_read", "gui_see"):
            raise Leash("it looks around instead of going there")  # what is in front it has been told
        if "tool" in e:
            did.append({"tool": e["tool"], "args": e.get("args") or {}, "result": ""})
        if "result" in e:
            ok = bool(e["result"].get("ok"))
            if did:
                did[-1]["result"] = "ok" if ok else "error"
            if not ok and not no:
                raise Leash("a step did not work")  # the other one looks for another way; this one would try anything
        t = time.time()
        emit(e)  # may wait until he has let go of the key: not its time either
        waited[0] += time.time() - t
        if goes and "result" in e and did and did[-1]["tool"] == "ui":
            moved_on()

    core._run_state.patience = PATIENCE
    # Nothing that could make macOS ask him something: it once reached for a script to open a folder it had in front of it, and
    # "Righthand wants access to control Finder" then lay over everything.
    core._run_state.alone = True
    try:
        out = core.run(prompt, on_event=tell, confirm=asked, url=core.LLM_URL, stop=lambda: time.time() - t0 - waited[0] > AT_MOST,
                       **{**kw, "max_steps": 6})
        why = fell_short(out)
    except Reached as e:
        out, why = {"steps": did, "answer": f"Opened {e}.", "failed": [], "ms": _ms(t0)}, ""
    except (core.NoAnswer, core.Stopped) as e:
        out, why = {"steps": did, "answer": "", "failed": []}, (str(e) if isinstance(e, Leash) else "it took too long" if isinstance(e, core.Stopped)
                                                                  else "no answer from it")
        if isinstance(e, Leash) and did and not did[-1]["result"]:
            did.pop()  # announced, and then not done
    finally:
        core._run_state.patience = 0
        core._run_state.alone = False
    if no and why:  # he said no: nobody tries again
        out, why = {**out, "answer": out["answer"] or "I left it alone.", "ms": _ms(t0)}, ""
    core.log(f"quick: {'the other model takes over: ' + why if why else 'answered here'} ({_ms(t0)} ms, {len(out['steps'])} steps)")
    return (None, out) if why else (out, None)

"""Ask Righthand on a Linux laptop: a small window behind a keyboard shortcut. Python 3, GTK 4 and libadwaita (GNOME).

What is typed goes to the Mac (/ask on the hub) and the answer is shown as it is written; follow-ups go on with the
conversation. The window also says when a call is being recorded, with the copilot's suggestions, and has the open
to-dos of the meeting notes, to tick. It runs as a user service that keeps the window ready, so that the shortcut only
has to show it. Esc puts it away; while it is away nothing is looked up on the Mac.

  ask_linux.py              keep the window ready (what righthand-ask.service runs)
  ask_linux.py --install    the shortcut and an entry among the apps (the node's installer runs this)
  ask_linux.py --remove     takes both away again, and the service

Environment: RIGHTHAND_HUB (hub base URL), RIGHTHAND_NODE_NAME (this device's name on the hub).
"""
from __future__ import annotations

import ast
import html
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

HUB = os.environ.get("RIGHTHAND_HUB", "").rstrip("/")  # the Mac that runs Righthand, e.g. http://my-mac.my-tailnet.ts.net
DEVICE = re.sub(r"[^a-z0-9]", "", os.environ.get("RIGHTHAND_NODE_NAME", "").lower())  # as the hub writes it
APP = "app.righthand.Ask"
DRAFT = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "righthand" / "ask-draft"
STREAM_S = 200  # the Mac can be silent this long and still be at work: it waits 180 s for his yes to a step
KEPT = 12       # earlier messages that go along with a follow-up
LABELS = {"answer": ("Say", "accent"), "ask": ("Ask", "dim-label"), "point": ("Raise", "dim-label"),
          "risk": ("Check", "warning"), "note": ("Note", "dim-label"), "ref": ("GitHub", "success")}


# ---------------------------------------------------------------------------------------------- the Mac

class Away(OSError):
    """Righthand on the Mac was not reached, so it cannot have got the question either: it is safe to ask again."""


class Hub:
    def __init__(self, url: str) -> None:
        u = urlparse(url)
        self.host, self.port, self.https = u.hostname, u.port, u.scheme == "https"

    def connect(self, silence: float) -> http.client.HTTPConnection:
        conn = (http.client.HTTPSConnection if self.https else http.client.HTTPConnection)(self.host, self.port, timeout=6)
        try:
            conn.connect()
        except OSError as e:
            raise Away(str(e)) from None
        conn.sock.settimeout(silence)
        # A laptop closed in the middle of an answer wakes up with a dead connection: this notices in half a minute.
        conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for name, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 4)):
            if hasattr(socket, name):
                conn.sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
        return conn

    def send(self, conn: http.client.HTTPConnection, method: str, path: str, obj: dict | None = None) -> http.client.HTTPResponse:
        """The answer, still to be read. Righthand says in JSON why something failed; an error that does not is from
        Tailscale, which answers for the Mac while Righthand is not running there."""
        conn.request(method, path, None if obj is None else json.dumps(obj).encode(), {"Content-Type": "application/json"})
        r = conn.getresponse()
        if r.status != 200:
            try:
                raise RuntimeError(str(json.loads(r.read())["error"]))
            except (ValueError, KeyError, TypeError):
                raise Away(f"HTTP {r.status}") from None
        return r

    def call(self, method: str, path: str, obj: dict | None = None) -> dict:
        conn = self.connect(15)
        try:
            return json.loads(self.send(conn, method, path, obj).read())
        except (http.client.HTTPException, ValueError) as e:
            raise OSError(str(e)) from None
        finally:
            conn.close()


# ---------------------------------------------------------------------------------------------- the conversation

class Turn:
    """One question and what has come of it so far. The window draws it afresh whenever it changes."""

    def __init__(self, question: str) -> None:
        self.question, self.text, self.step = question, "", ""
        self.state = "asking"  # then waiting (until the Mac answers), done, stopped, broken or failed
        self.problems: list[str] = []
        self.card: dict | None = None  # a step that waits for his yes
        self.sock = self.view = None

    @property
    def busy(self) -> bool:
        return self.state in ("asking", "waiting")

    def take(self, ev: dict) -> None:
        """One line of the Mac's answer (service.py, POST /ask)."""
        if "delta" in ev:
            self.text, self.step = self.text + ev["delta"], ""
        elif "tool" in ev:  # what it said before using a tool was not the answer yet
            self.text, self.step = "", f"Using {ev['tool'].replace('_', ' ')}…"
        elif "confirm" in ev or "result" in ev:
            self.card = ev.get("confirm")
        elif "notice" in ev:
            self.problems.append(ev["notice"])
        elif "done" in ev:
            self.state, self.card, self.step = "done", None, ""
            self.text = ev["done"].get("answer") or self.text or "(no answer)"
            # what did not work is said as it was, whatever the answer makes of it; a step he refused is no news to him
            self.problems += [f"Did not work: {f['tool'].replace('_', ' ')}. {f['error']}" for f in ev["done"].get("failed") or []
                              if "the answer was no" not in f["error"]]
        elif "error" in ev:
            self.state, self.card = "failed", None
            self.problems.append(f"Something went wrong on the Mac: {ev['error']}")

    def doing(self) -> str:
        """The quiet line under a question that has no answer yet, or where the answer stops short."""
        if self.state == "asking":
            return "" if self.text or self.card else self.step or "Thinking…"
        return {"stopped": "Stopped.", "broken": "The connection broke off here. It is not asked again by itself, "
                                                 "as the Mac may have done it."}.get(self.state, "")


class Talk:
    """The conversation. show(turn) is called, from any thread, whenever something about a turn is new."""

    def __init__(self, hub: Hub, show) -> None:
        self.hub, self.show = hub, show
        self.turns: list[Turn] = []
        self.retry = threading.Event()  # set when it is worth trying the Mac again at once

    def history(self) -> list[dict]:
        return [{"role": who, "content": text} for t in self.turns if t.text
                for who, text in (("user", t.question), ("assistant", t.text))][-KEPT:]

    def unsent(self) -> str:
        """The question that the Mac has not got yet."""
        return self.turns[-1].question if self.turns and self.turns[-1].state == "waiting" else ""

    def ask(self, question: str) -> Turn:
        """A question that is still being answered is stopped: new words change what it is doing, as on the Mac."""
        self.stop()
        body = {"prompt": question, "history": self.history(), "actions": True, "stream": True, "confirm": "risky"}
        if DEVICE:
            body["device"] = DEVICE
        t = Turn(question)
        self.turns.append(t)
        self.retry.clear()
        threading.Thread(target=self._run, args=(t, body), daemon=True).start()
        return t

    def _run(self, t: Turn, body: dict) -> None:
        tries = 0
        while t.busy:
            conn = None
            try:
                conn = self.hub.connect(STREAM_S)
                t.sock = conn.sock
                lines = self.hub.send(conn, "POST", "/ask", body)
                if t.state == "waiting":
                    t.state = "asking"
                    self.show(t)
                for line in lines:
                    if not t.busy:
                        break
                    t.take(json.loads(line))
                    self.show(t)
                if t.busy:
                    raise OSError("the answer stopped before its end")
            except Away:
                if t.busy:
                    t.state, tries = "waiting", tries + 1
                    self.show(t)
                    self.retry.wait(min(30, 3 * tries))
                    self.retry.clear()
            except RuntimeError as e:
                t.take({"error": e})
            except (OSError, http.client.HTTPException, ValueError, LookupError, TypeError):
                if t.busy:  # the Mac may have got it, and done it: so it is not asked again by itself
                    t.state, t.card = "broken", None
            finally:
                if conn:
                    conn.close()
        self.show(t)

    def stop(self) -> None:
        t = self.turns[-1] if self.turns else None
        if t and t.busy:
            t.state, t.card = "stopped", None
            self.retry.set()
            try:
                t.sock.shutdown(socket.SHUT_RDWR)  # the Mac ends the run when it finds nobody listening
            except (OSError, AttributeError):
                pass
            self.show(t)

    def answer(self, t: Turn, allow: bool) -> None:
        """His yes or no to the step on the card."""
        card, t.card = t.card, None
        if not card:  # pressed twice
            return
        self.show(t)

        def send() -> None:
            try:
                if not self.hub.call("POST", "/confirm", {"id": card["id"], "allow": allow}).get("ok"):
                    t.problems.append("The question had waited too long, so the step was not done.")
            except (OSError, RuntimeError):
                t.card = card if t.busy else None  # not said yet: he can press again
            self.show(t)
        threading.Thread(target=send, daemon=True).start()


# ---------------------------------------------------------------------------------------------- words for the window

ATOM = re.compile(r"`([^`\n]+)`|(https?://[^\s<>\"`*]*[^\s<>\"`*.,;:!?)\]'])")


def markup(text: str) -> str:
    """An answer as Pango markup: the bits of Markdown the model likes (bold, code, headings, lists) and links."""
    out = []
    for n, part in enumerate(re.split(r"(?m)^[ \t]*```.*\n?", text.replace("\0", ""))):
        if n % 2:  # between two fences (or after the last one, while it is still being written)
            out.append(f"<tt>{html.escape(part, quote=False)}</tt>")
            continue
        atoms: list[str] = []

        def keep(m: re.Match) -> str:  # code and links are set aside, so that nothing in them is taken for Markdown
            inner = html.escape(m[1] or m[2])
            atoms.append(f"<tt>{inner}</tt>" if m[1] else f'<a href="{inner}">{inner}</a>')
            return f"\0{len(atoms) - 1}\0"
        part = html.escape(ATOM.sub(keep, part), quote=False)
        part = re.sub(r"(?m)\*\*([^*\n]+)\*\*|^#{1,4} +(.+)$", lambda m: f"<b>{m[1] or m[2]}</b>", part)
        part = re.sub(r"(?m)^(\s*)[-*] +", r"\1• ", part)
        out.append(re.sub(r"\0(\d+)\0", lambda m: atoms[int(m[1])], part))
    return "".join(out).strip()


def call_line(live: dict) -> str:
    """ "Recording Teams on this laptop, 12:04" """
    s, where = int(live.get("elapsed") or 0), live.get("device") or "mac"
    where = "this laptop" if where == DEVICE else "your Mac" if where == "mac" else where
    return f"Recording {live.get('app') or 'a call'} on {where}, {s // 60}:{s % 60:02}"


def card_text(card: dict) -> str:
    """What exactly would be done: he says yes to this, so all of it is shown."""
    return "\n".join([card["tool"].replace("_", " ")] + [
        f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in (card.get("args") or {}).items()])


def by_meeting(todos: list[dict]) -> list[tuple[str, str, list[dict]]]:
    """His own to-dos, under the meeting each is from: (meeting, day, to-dos)."""
    notes: dict[str, tuple[str, str, list[dict]]] = {}
    for t in todos:
        if t["mine"]:
            notes.setdefault(t["note"], (t["meeting"], t["day"], []))[2].append(t)
    return list(notes.values())


def draft(text: str | None = None) -> str:
    """What was typed and not sent outlives a restart. Only his account can read the file; it goes once all is sent."""
    try:
        if text is None:
            return DRAFT.read_text(encoding="utf-8")
        if text:
            DRAFT.parent.mkdir(parents=True, exist_ok=True)
            with open(os.open(DRAFT, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                f.write(text)
        else:
            DRAFT.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
    return text or ""


# ---------------------------------------------------------------------------------------------- the window

CSS = b"""
.asked { background: alpha(currentColor, .08); border-radius: 14px; padding: 7px 12px; }
.typing { background: alpha(currentColor, .07); border-radius: 19px; }
.typing textview, .typing text { background: none; }
.call { background: alpha(currentColor, .05); padding: 9px 16px; }
.step { padding: 12px; }
"""


def side(text: str) -> int:
    """Where text belongs: at the right edge when it begins in Arabic, else at the left."""
    return int(Pango.find_base_dir(text, -1) == Pango.Direction.RTL)


def label(text: str, *classes: str, **more):
    return Gtk.Label(**{"label": text, "xalign": side(text), "wrap": True, "wrap_mode": Pango.WrapMode.WORD_CHAR,
                        "css_classes": list(classes), **more})


def middle(text: str, *classes: str, **more):
    return label(text, "dim-label", *classes, xalign=0.5, justify=Gtk.Justification.CENTER, **more)


def fill(box, *children):
    """Puts these in a box, in place of what was in it."""
    while box.get_first_child():
        box.remove(box.get_first_child())
    for c in children:
        box.append(c)
    return box


def row(*children, **more):
    return fill(Gtk.Box(**{"spacing": 8, **more}), *children)


def column(*children, **more):
    return row(*children, orientation=Gtk.Orientation.VERTICAL, **more)


def scrolled(child, **more):
    return Gtk.ScrolledWindow(child=child, hscrollbar_policy=Gtk.PolicyType.NEVER, **more)


class Window:
    def __init__(self, app) -> None:
        self.hub = Hub(HUB)
        self.talk = Talk(self.hub, lambda t: GLib.idle_add(self.draw, t))
        self.shown, self.away, self.follow, self.hint = False, False, True, ""
        self.wake = threading.Event()  # the window was opened, or its other page: look things up now
        style = Gtk.CssProvider()
        style.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.pages = Gtk.Stack(vexpand=True)
        self.pages.connect("notify::visible-child-name", lambda *_: self.wake.set())
        self.new = Gio.SimpleAction(name="new", enabled=False)
        self.new.connect("activate", lambda *_: self.start_over())
        app.add_action(self.new)
        app.set_accels_for_action("app.new", ["<Control>n"])  # by GTK, so that it works in the Arabic layout too
        head = Adw.HeaderBar(title_widget=Gtk.StackSwitcher(stack=self.pages), css_classes=["flat"])
        head.pack_start(Gtk.Button(icon_name="list-add-symbolic", tooltip_text="New conversation (Ctrl+N)", action_name="app.new"))
        self.call = column(spacing=5, css_classes=["call"], visible=False)

        self.empty = middle("Ask, or tell it to do something.\nThe answer comes from your Mac.", vexpand=True)
        self.said = column(self.empty, margin_top=8, margin_bottom=12, margin_start=18, margin_end=18)
        scroll = scrolled(self.said, vexpand=True)
        place = scroll.get_vadjustment()  # goes down with the answer as it is written, unless he has scrolled up to read
        place.connect("value-changed", lambda a: setattr(self, "follow", a.get_value() >= a.get_upper() - a.get_page_size() - 30))
        # not at once: GTK is laying the page out when it says so, and would not notice
        place.connect("changed", lambda a: self.follow and GLib.idle_add(lambda: a.set_value(a.get_upper())) and None)

        self.box = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, top_margin=9, bottom_margin=9,
                                left_margin=15, right_margin=8)
        self.box.update_property([Gtk.AccessibleProperty.LABEL], ["Your question"])
        self.words = self.box.get_buffer()
        self.words.connect("changed", lambda _: self.typed())
        self.prompt = label("Ask Righthand", "dim-label", can_target=False, margin_start=15, valign=Gtk.Align.CENTER)
        typing = Gtk.Overlay(hexpand=True, child=scrolled(self.box, propagate_natural_height=True, max_content_height=130,
                                                          vscrollbar_policy=Gtk.PolicyType.EXTERNAL, css_classes=["typing"]))
        typing.add_overlay(self.prompt)
        self.go = Gtk.Button(valign=Gtk.Align.END, margin_bottom=2)
        self.go.connect("clicked", lambda _: (self.send() if self.text() else self.talk.stop(), self.box.grab_focus()))
        bar = row(typing, self.go, margin_start=14, margin_end=14, margin_bottom=14)
        self.todos = column(spacing=4, margin_bottom=16, margin_start=18, margin_end=18)
        self.pages.add_titled(column(scroll, bar, spacing=0), "ask", "Ask")
        self.pages.add_titled(scrolled(self.todos), "todos", "To-dos")
        self.status = middle("", "caption", margin_start=16, margin_end=16, margin_bottom=10, visible=False)

        self.win = Adw.ApplicationWindow(application=app, title="Ask Righthand", icon_name=APP, default_width=500, default_height=500,
                                         content=column(head, self.call, self.pages, self.status, spacing=0))
        self.win.set_size_request(340, 300)
        self.win.connect("close-request", lambda _: self.put_away() or True)
        pressed = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        pressed.connect("key-pressed", self.pressed)
        self.win.add_controller(pressed)
        self.kept = draft()
        self.words.set_text(self.kept)
        self.typed()
        threading.Thread(target=self.look_up, daemon=True).start()

    # ---- opening, typing, putting away

    def summon(self) -> None:
        """The shortcut: shows the window. Pressed again with the window in front, puts it away."""
        if self.win.is_active():
            return self.put_away()
        if self.shown:
            self.win.set_visible(False)  # it was behind something: shown afresh, it comes to the front
        self.shown, self.hint = True, ""
        self.pages.set_visible_child_name("ask")
        self.win.present()
        self.box.grab_focus()
        self.talk.retry.set()
        self.wake.set()

    def put_away(self) -> None:
        self.shown = False
        self.win.set_visible(False)
        self.show_call({})  # what it says about a call would be old by the next time

    def pressed(self, _, key: int, code: int, mods) -> bool:
        if key == Gdk.KEY_Escape:
            self.put_away()
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and self.box.has_focus() and not mods & Gdk.ModifierType.SHIFT_MASK:
            self.send()
        else:
            return False
        return True

    def text(self) -> str:
        return self.words.get_property("text").strip()

    def typed(self) -> None:
        text, turns = self.text(), self.talk.turns
        stop = not text and bool(turns) and turns[-1].busy
        self.prompt.set_visible(not self.words.get_char_count())
        self.go.set_icon_name("media-playback-stop-symbolic" if stop else "go-up-symbolic")
        self.go.set_tooltip_text("Stop" if stop else "Ask")
        self.go.set_sensitive(stop or bool(text))
        self.go.set_css_classes(["circular", "suggested-action"] if text else ["circular"])
        unsent = "\n\n".join(filter(None, [self.talk.unsent(), text]))
        if unsent != self.kept:
            self.kept = draft(unsent)

    # ---- the conversation

    def send(self) -> None:
        q = self.text()
        if not q:
            return
        self.hint, self.follow = "", True
        self.empty.set_visible(False)
        t = self.talk.ask(q)
        t.view = (label("", selectable=True), label("", "dim-label"), label("", "caption", "warning", selectable=True), column())
        for part in (label(q, "asked", selectable=True, halign=Gtk.Align.END, margin_start=60, margin_top=8), *t.view):
            self.said.append(part)
        self.words.set_text("")
        self.draw(t)

    def draw(self, t: Turn) -> None:
        if t not in self.talk.turns or not t.view:  # its conversation has been cleared away
            return
        *lines, card = t.view
        for line, text in zip(lines, (markup(t.text), html.escape(t.doing()), html.escape("\n".join(t.problems)))):
            line.set_markup(text)
            line.set_xalign(side(line.get_text()))
            line.set_visible(bool(text))
        fill(card, *([self.card(t)] if t.card else [])).set_visible(bool(t.card))
        if t.state == "broken" and not self.text():
            self.words.set_text(t.question)
        if t.state == "waiting" or t.text or t.step:
            self.away = t.state == "waiting"
        self.new.set_enabled(True)
        self.typed()
        self.say(self.hint)

    def card(self, t: Turn):
        buttons = row(halign=Gtk.Align.END)
        for words, allow in (("Don't Allow", False), ("Allow", True)):
            b = Gtk.Button(label=words)
            b.connect("clicked", lambda _, allow: (self.talk.answer(t, allow), self.box.grab_focus()), allow)
            buttons.append(b)
        return column(label("Allow this step?", "heading"), label(t.card.get("summary") or ""),
                      label(card_text(t.card), "caption", "dim-label", selectable=True), buttons, css_classes=["card", "step"])

    def start_over(self) -> None:
        self.talk.stop()
        self.talk.turns = []
        fill(self.said, self.empty)
        self.empty.set_visible(True)
        self.new.set_enabled(False)
        self.typed()
        self.say("")
        self.box.grab_focus()

    def say(self, hint: str) -> None:
        """The one line at the bottom."""
        self.hint = hint
        if self.away:
            hint = "Your Mac does not answer. " + ("Your question is kept, and asked as soon as it does." if self.talk.unsent() else "Trying again…")
        self.status.set_label(hint)
        self.status.set_visible(bool(hint))

    # ---- the call and the to-dos: looked up while the window is open

    def look_up(self) -> None:
        while True:
            opened = self.wake.wait(2 if self.shown else None)
            self.wake.clear()
            live = todos = None
            try:
                if not self.shown:
                    continue
                live = self.hub.call("GET", "/speech/live")
                if opened or self.away:
                    todos = self.hub.call("GET", "/todos?days=21")["todos"]
            except Away:
                pass
            except (OSError, RuntimeError, LookupError):  # it is there, but cannot tell just now
                live = live or {}
            GLib.idle_add(self.found, live, todos)

    def found(self, live: dict | None, todos: list[dict] | None) -> None:
        if self.away and live is not None:
            self.talk.retry.set()
        self.away = live is None
        self.say(self.hint)
        self.show_call(live or {})
        if todos is not None:
            self.show_todos(todos)

    def show_call(self, live: dict) -> None:
        on = bool(live.get("active")) and self.shown
        self.call.set_visible(on)
        if on:
            fill(self.call, row(label("●", "error", "caption"), label(call_line(live), "caption-heading")))
            for s in (live.get("suggestions") or [])[:3]:  # the newest come first
                word, colour = LABELS.get(s.get("kind"), LABELS["note"])
                self.call.append(row(label(word, "caption-heading", colour, width_chars=6, valign=Gtk.Align.START, margin_top=2),
                                     label(s["text"], hexpand=True)))

    def show_todos(self, todos: list[dict]) -> None:
        lines = []
        for meeting, day, items in by_meeting(todos):
            lines += [label(meeting, "heading", margin_top=12), label(day, "caption", "dim-label", margin_bottom=2)]
            for t in items:
                lines.append(Gtk.CheckButton(child=label(t["text"] + (f"  ({t['due']})" if t["due"] else ""))))
                lines[-1].connect("toggled", self.tick, t)
        fill(self.todos, *lines or [middle("Nothing open.\nWhat you take on in meetings shows up here.", vexpand=True)])

    def tick(self, button, t: dict) -> None:
        state = "done" if button.get_active() else "open"
        if state == t["state"]:  # put back below
            return

        def send() -> None:
            try:
                self.hub.call("POST", "/todos", {"id": t["id"], "state": state})
                t["state"], problem = state, ""
            except RuntimeError as e:
                problem = f"Not changed: {e}"
            except OSError:
                problem = "Not changed: your Mac does not answer."
            GLib.idle_add(done, problem)

        def done(problem: str) -> None:
            button.set_active(t["state"] == "done")
            button.get_child().set_opacity(0.5 if t["state"] == "done" else 1)
            self.say(problem)
        threading.Thread(target=send, daemon=True).start()


# ---------------------------------------------------------------------------------------------- shortcut and app entry

SHARE = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
UNIT = Path.home() / ".config" / "systemd" / "user" / "righthand-ask.service"  # written by the node's installer
OPEN = f"gapplication launch {APP}"
FILES = {
    SHARE / "applications" / f"{APP}.desktop": f"""[Desktop Entry]
Type=Application
Name=Ask Righthand
Comment=Ask the assistant on your Mac
Exec={OPEN}
Icon={APP}
Categories=Utility;
""",
    SHARE / "icons" / "hicolor" / "scalable" / "apps" / f"{APP}.svg": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
<rect width="100" height="100" rx="22.5" fill="#0E1114"/><g fill="none" stroke-width="10.5" stroke-linecap="round" stroke-linejoin="round">
<path d="M17 33H38L60 69H83" stroke="#F5F1E9"/><path d="M61 33H83" stroke="#FFD11A"/></g></svg>
""",  # docs/brand/mark.svg
}
MEDIA = "org.gnome.settings-daemon.plugins.media-keys"
SLOT = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/righthand-ask/"
MINE = f"{MEDIA}.custom-keybinding:{SLOT}"
WANTED = ("<Super>r", "<Super>slash", "<Control><Alt>r")  # the first that nothing else uses


def run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def others() -> list[str] | None:
    """The custom shortcuts he has besides this one; None where they cannot be read, so that they are not written over."""
    said = run("gsettings", "get", MEDIA, "custom-keybindings").replace("@as ", "")
    return [p for p in ast.literal_eval(said) if p != SLOT] if said else None


def keys(accelerator: str) -> frozenset:
    return frozenset({"primary": "control", "ctrl": "control"}.get(k, k) for k in re.findall(r"\w+", accelerator.lower()))


def taken(his: list[str]) -> set[frozenset]:
    """Every shortcut that GNOME, its extensions or he himself have given a meaning."""
    said = [run("gsettings", "list-recursively"), run("dconf", "dump", "/org/gnome/shell/extensions/")]
    said += [run("gsettings", "get", f"{MEDIA}.custom-keybinding:{p}", "binding") for p in his]
    for d in (SHARE, Path("/usr/share")):
        said += [html.unescape(f.read_text(errors="replace")) for f in d.glob("gnome-shell/extensions/*/schemas/*.xml")]
    return {keys(a) for a in re.findall(r"(?:<\w+>)+\w+", "\n".join(said))}


def install() -> None:
    for path, text in FILES.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    undo, his = f"To take it away again: python3 {Path(__file__).resolve()} --remove", others()
    if his is None:
        return print(f"Ask Righthand is among your apps. For a shortcut, have your desktop run: {OPEN}\n{undo}")
    now = run("gsettings", "get", MINE, "binding").strip("'")
    if not now:  # one that he has changed in Settings since is left as he wants it
        used = taken(his)
        now = next((k for k in WANTED if keys(k) not in used), "")
        for key, value in (("name", "Ask Righthand"), ("command", OPEN), ("binding", now)):
            run("gsettings", "set", MINE, key, value)
    run("gsettings", "set", MEDIA, "custom-keybindings", str([*his, SLOT]))
    print(f"Ask Righthand: press {now.replace('<', '').replace('>', '+').title()}." if now else "Ask Righthand: no free shortcut was found.",
          f"It is in Settings > Keyboard > Custom Shortcuts, to change.\n{undo}")


def remove() -> None:
    his = others()
    if his is not None:
        run("gsettings", "set", MEDIA, "custom-keybindings", str(his))
        run("gsettings", "reset-recursively", MINE)
    run("systemctl", "--user", "disable", "--now", UNIT.name)
    for path in (*FILES, UNIT, DRAFT):
        path.unlink(missing_ok=True)
    run("systemctl", "--user", "daemon-reload")
    print("Ask Righthand is gone from this device: the shortcut, the entry among the apps and the service.")


def main() -> None:
    if "--install" in sys.argv or "--remove" in sys.argv:
        return install() if "--install" in sys.argv else remove()
    if not HUB:
        sys.exit("RIGHTHAND_HUB is not set: which Mac should be asked?")
    global Adw, Gdk, Gio, GLib, Gtk, Pango  # only here, so that the tests need neither GTK nor a display
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango
    app, window = Adw.Application(application_id=APP, flags=Gio.ApplicationFlags.IS_SERVICE), []
    app.connect("startup", lambda a: (a.hold(), window.append(Window(a))))
    app.connect("activate", lambda _: window[0].summon())
    sys.exit(app.run(None))


if __name__ == "__main__":
    main()

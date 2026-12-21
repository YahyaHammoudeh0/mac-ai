"""Floating macOS-style Dictation HUD pill for Linux.

Prefers the native GNOME Shell extension (D-Bus `app.righthand.Hud`, which tracks
`Main.layoutManager.currentMonitor` natively on Wayland). Until that extension is
loaded (e.g. before the next login), falls back to non-focusing, click-through
GTK3+Cairo XWayland POPUP pills placed bottom-center on every connected monitor so
the HUD always appears on whichever display the user is looking at.

Reads phase commands on stdin, one per line: "listening", "transcribing", "hide", "quit".
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import threading
import time

os.environ["GDK_BACKEND"] = "x11"

import cairo  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

PILL_W, PILL_H = 158, 38
PAD = 14
WIN_W, WIN_H = PILL_W + PAD * 2, PILL_H + PAD * 2


def _try_gnome_hud(phase: str) -> bool:
    """If the native GNOME Shell righthand-hud extension is loaded, drive it over D-Bus."""
    try:
        p = subprocess.run(
            [
                "gdbus", "call", "--session",
                "--dest", "org.gnome.Shell",
                "--object-path", "/app/righthand/Hud",
                "--method", "app.righthand.Hud.SetPhase",
                phase,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=0.5,
        )
        return p.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class PillWindow(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(type=Gtk.WindowType.POPUP)
        self.phase = "hide"
        self.t0 = time.monotonic()

        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_keep_above(True)
        self.set_default_size(WIN_W, WIN_H)
        self.set_size_request(WIN_W, WIN_H)
        self.stick()

        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        self.area = Gtk.DrawingArea()
        self.area.set_size_request(WIN_W, WIN_H)
        self.area.connect("draw", self.on_draw)
        self.add(self.area)
        self.connect("realize", self._on_realize)

    def _on_realize(self, *_args) -> None:
        self.input_shape_combine_region(cairo.Region())
        gdk_win = self.get_window()
        if gdk_win:
            gdk_win.set_pass_through(True)

    def place_on(self, geo) -> None:
        x = geo.x + (geo.width - WIN_W) // 2
        y = geo.y + geo.height - WIN_H - 58
        self.move(x, y)

    def on_draw(self, _widget, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        r = PILL_H / 2.0
        for i in range(6, 0, -1):
            alpha = 0.045 * (7 - i) / 6.0
            rounded_rect(cr, PAD - i * 0.9, PAD + 2 - i * 0.5, PILL_W + i * 1.8, PILL_H + i * 1.8, r + i * 0.9)
            cr.set_source_rgba(0, 0, 0, alpha)
            cr.fill()

        rounded_rect(cr, PAD, PAD, PILL_W, PILL_H, r)
        cr.set_source_rgba(0.11, 0.11, 0.13, 0.92)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.15)
        cr.set_line_width(1.0)
        cr.stroke()

        t = time.monotonic() - self.t0
        cy = PAD + PILL_H / 2.0

        if self.phase == "listening":
            base_x = PAD + 20.0
            heights = [0.45, 0.85, 1.0, 0.75, 0.5]
            phases = [0.0, 1.1, 2.2, 3.3, 4.4]
            cr.set_source_rgba(0.04, 0.52, 1.0, 1.0)
            for idx, (h_max, ph) in enumerate(zip(heights, phases)):
                amp = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 7.5 + ph))
                bh = max(4.0, 16.0 * h_max * amp)
                bx = base_x + idx * 4.5
                rounded_rect(cr, bx, cy - bh / 2.0, 2.6, bh, 1.3)
                cr.fill()
            label = "Listening"
            text_x = PAD + 50.0
        else:
            base_x = PAD + 21.0
            for idx in range(3):
                a = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 6.0 - idx * 1.1))
                cr.set_source_rgba(0.75, 0.78, 0.84, a)
                cr.arc(base_x + idx * 7.5, cy, 2.4, 0, 2 * math.pi)
                cr.fill()
            label = "Transcribing"
            text_x = PAD + 48.0

        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(13.0)
        ext = cr.text_extents(label)
        cr.set_source_rgba(0.96, 0.96, 0.98, 0.96)
        cr.move_to(text_x, cy - (ext.height / 2.0 + ext.y_bearing))
        cr.show_text(label)
        return False


class HUDController:
    def __init__(self) -> None:
        self.windows: list[PillWindow] = []
        self.phase = "hide"
        self._tick_id: int | None = None

    def _sync_monitors(self) -> list:
        display = Gdk.Display.get_default()
        geos = []
        if display:
            for i in range(display.get_n_monitors()):
                m = display.get_monitor(i)
                if m:
                    geos.append(m.get_workarea())
        while len(self.windows) < len(geos):
            self.windows.append(PillWindow())
        while len(self.windows) > len(geos):
            self.windows.pop().destroy()
        return geos

    def set_phase(self, phase: str) -> bool:
        self.phase = phase
        if _try_gnome_hud(phase):
            for w in self.windows:
                w.hide()
            if self._tick_id is not None:
                GLib.source_remove(self._tick_id)
                self._tick_id = None
            return False

        if phase in ("listening", "transcribing"):
            geos = self._sync_monitors()
            now = time.monotonic()
            for w, geo in zip(self.windows, geos):
                w.phase = phase
                w.t0 = now
                w.place_on(geo)
                w.show_all()
                w.place_on(geo)
                w.area.queue_draw()
            if self._tick_id is None:
                self._tick_id = GLib.timeout_add(33, self._tick)
        else:
            if self._tick_id is not None:
                GLib.source_remove(self._tick_id)
                self._tick_id = None
            for w in self.windows:
                w.hide()
        return False

    def _tick(self) -> bool:
        if self.phase not in ("listening", "transcribing"):
            self._tick_id = None
            return False
        for w in self.windows:
            w.area.queue_draw()
        return True


def main() -> None:
    ctrl = HUDController()

    def stdin_loop() -> None:
        for raw in sys.stdin:
            cmd = raw.strip().lower()
            if cmd == "quit":
                GLib.idle_add(Gtk.main_quit)
                return
            if cmd in ("listening", "transcribing", "hide"):
                GLib.idle_add(ctrl.set_phase, cmd)
        GLib.idle_add(Gtk.main_quit)

    threading.Thread(target=stdin_loop, daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()

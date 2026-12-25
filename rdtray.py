"""rdtray — the tray (menu bar) icon. It only reads the service's status and
passes on requests; see rdcontrol.py.

Windows and macOS use pystray; Linux talks to the desktop's AppIndicator
support directly (GNOME needs its AppIndicator extension for that).
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys

import rdcontrol
import rdservice

ICONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
if not os.path.isdir(ICONS):  # a source checkout
    ICONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "packaging", "icons")


class Model:
    """What the icon shows, and what its menu does. No toolkit code."""

    def __init__(self, app, args):
        self.app, self.args = app, args
        self.cfg = app.Config.load(args.config)
        self.ctl = rdcontrol.Control(self.cfg.state_dir)
        self.program = app._program_stamp()
        self.known, self.had_held = None, False
        self.parent = _Parent(args.parent) if args.parent else None
        self.st = self.ctl.status()

    def refresh(self) -> list[str]:
        """Read the status again; returns notifications to show."""
        self.st = st = self.ctl.status()
        notes = []
        pending = set(st["pending"])
        for name in sorted(pending - (self.known or set())):
            notes.append(f"“{name}” is waiting for your approval.")
        self.known = pending
        if st["held"] and not self.had_held:
            notes.append(f"{len(st['held'])} deletions are on hold until you confirm them.")
        self.had_held = bool(st["held"])
        return notes

    def finished(self) -> bool:
        if self.parent:
            return not self.parent.alive()
        try:
            if not self.app.Config.load(self.args.config).tray:
                return True
        except (OSError, ValueError):  # being edited
            pass
        return platform.system() == "Linux" and not rdservice.installed()

    def updated(self) -> bool:
        """Only matters without a parent, which restarts us otherwise."""
        now = self.app._program_stamp()
        return not self.parent and now is not None and now != self.program

    @property
    def icon(self) -> str:
        if self.st["state"] == "ok":
            return "attention" if self.st["pending"] or self.st["held"] else "normal"
        return "off" if self.st["state"] in ("paused", "stopped", "starting") else "attention"

    @property
    def title(self) -> str:
        return "rustdesk-sync: " + rdcontrol.describe(self.st)[:100]

    def menu(self):
        """(label, action or None if greyed out) or None for a line. The first
        action is what a click on the icon itself does, where that exists."""
        state = self.st["state"]
        off, paused = state == "stopped", self.ctl.paused
        text = rdcontrol.describe(self.st)
        items = [(text if len(text) < 60 else text[:59] + "…", None),
                 ("Open rustdesk-sync", lambda: self.open("status"))]
        for name in self.st["pending"]:
            items.append((f"Approve “{name}”…", lambda: self.open("approve")))
        if self.st["held"]:
            items.append((f"Review {len(self.st['held'])} deletions…", lambda: self.open("status")))
        items.append(None)
        if off:
            items.append(("Start syncing", rdservice.start))
        else:
            items.append(("Sync now", None if paused else lambda: self.ctl.request(sync=True)))
            items.append(("Resume", self.resume) if paused else ("Pause", self.pause))
        items += [None, ("Approve a PC…", lambda: self.open("approve")),
                  ("Settings…", lambda: self.open("settings")), None,
                  ("Quit until next login", self.quit)]
        return items

    def open(self, page):
        rdservice.spawn(rdservice.program(self.app._custom_config(self.args), "gui", "--page", page))

    def pause(self):
        self.ctl.paused = True

    def resume(self):
        self.ctl.paused = False

    def quit(self):
        self.quitting = True
        if self.st["state"] != "stopped":
            rdservice.stop()

    quitting = False


class _Parent:
    """The service that started us. If it dies, the icon should go too."""

    def __init__(self, pid):
        self.pid = pid
        if os.name == "nt":
            import ctypes
            self.k = ctypes.WinDLL("kernel32")
            self.k.OpenProcess.restype = ctypes.c_void_p
            self.k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            self.h = self.k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE

    def alive(self) -> bool:
        if os.name == "nt":
            return bool(self.h) and self.k.WaitForSingleObject(self.h, 0) == 0x102  # timeout
        return os.getppid() == self.pid


def _guard(model, action):
    """Run a menu action; a failure must not take the icon down."""
    try:
        action()
    except Exception as e:
        print(f"tray: {e}", file=sys.stderr)


def _appindicator(model):
    import gi
    gi.require_version("Gtk", "3.0")
    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            break
        except ValueError:
            continue
    else:
        raise RuntimeError("no tray icon: the AppIndicator library isn't installed")
    from gi.repository import GLib, Gtk
    Indicator = getattr(__import__("gi.repository", fromlist=[name]), name)
    ok = Gtk.init_check(None)
    if not (ok[0] if isinstance(ok, tuple) else ok):
        raise RuntimeError("no tray icon: no desktop here")

    ind = Indicator.Indicator.new(rdservice.NAME, os.path.join(ICONS, "off.png"),
                                  Indicator.IndicatorCategory.APPLICATION_STATUS)
    ind.set_status(Indicator.IndicatorStatus.ACTIVE)
    ind.set_title("rustdesk-sync")
    shown = {}

    def tick():
        for note in model.refresh():
            try:
                subprocess.Popen(["notify-send", "-a", "rustdesk-sync", "-i",
                                  os.path.join(ICONS, "normal.png"), "rustdesk-sync", note])
            except OSError:
                pass
        if model.quitting or model.finished():
            Gtk.main_quit()
            return False
        if model.updated():
            os.execv(sys.executable, [sys.executable, *sys.argv])
        if shown.get("icon") != model.icon:
            shown["icon"] = model.icon
            ind.set_icon_full(os.path.join(ICONS, model.icon + ".png"), model.title)
        items = model.menu()
        labels = [i and (i[0], bool(i[1])) for i in items]
        if shown.get("menu") != labels:  # replacing an open menu would close it
            shown["menu"] = labels
            menu = Gtk.Menu()
            for item in items:
                if item is None:
                    menu.append(Gtk.SeparatorMenuItem())
                    continue
                w = Gtk.MenuItem(label=item[0])
                w.set_sensitive(bool(item[1]))
                if item[1]:
                    w.connect("activate", lambda _w, a=item[1]: _guard(model, a))
                menu.append(w)
            menu.show_all()
            ind.set_menu(menu)
        return True

    tick()
    GLib.timeout_add(1000, tick)
    Gtk.main()


def _pystray(model):
    import threading
    import pystray
    from PIL import Image
    images = {n: Image.open(os.path.join(ICONS, n + ".png")).convert("RGBA")
              for n in ("normal", "attention", "off")}
    mac = platform.system() == "Darwin"
    if not mac:
        from pystray._util import win32
        call = win32.Shell_NotifyIcon

        def checked(code, data):  # pystray ignores the answer
            if not call(code, data) and code == win32.NIM_ADD:
                raise OSError("Windows didn't take the icon")
        win32.Shell_NotifyIcon = checked

    def items():
        default = True
        for item in model.menu():
            if item is None:
                yield pystray.Menu.SEPARATOR
                continue
            label, action = item
            yield pystray.MenuItem(label.replace("&", "&&") if not mac else label,
                                   (lambda a: lambda _i, _m: _guard(model, a))(action) if action else None,
                                   enabled=bool(action), default=bool(action) and default)
            default = default and not action

    icon = pystray.Icon(rdservice.NAME, images["off"], "rustdesk-sync", pystray.Menu(items))
    shown, done = {}, threading.Event()

    def tick():
        for note in model.refresh():
            icon.notify(note, "rustdesk-sync")
        if model.quitting or model.finished():
            done.set()
            icon.stop()
            return
        if shown.get("icon") != model.icon:
            shown["icon"] = model.icon
            icon.icon = images[model.icon]
        if shown.get("title") != model.title:
            shown["title"] = model.title
            icon.title = model.title
        labels = [i and (i[0], bool(i[1])) for i in model.menu()]
        if shown.get("menu") != labels:
            shown["menu"] = labels
            icon.update_menu()

    if mac:
        import AppKit
        from Foundation import NSObject
        from PyObjCTools import AppHelper

        class Delegate(NSObject):  # opening the app again while only the icon is showing
            def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _visible):
                _guard(model, lambda: model.open("status"))
                return False

        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(1)  # no Dock icon
        delegate = Delegate.alloc().init()
        app.setDelegate_(delegate)

    def show():
        icon.visible = True

    def loop(_icon):
        if mac:
            show()
        while not done.wait(1):
            if not icon.visible:  # at login, the Windows taskbar may not be there yet
                _guard(model, show)
            if mac:  # AppKit may only be used from the main thread
                AppHelper.callAfter(_guard, model, tick)
            else:
                _guard(model, tick)

    icon.run(setup=loop)


def run(app, args) -> int:
    model = Model(app, args)
    lock = model.ctl.acquire("tray", wait=5)
    if not lock:
        return 0
    if platform.system() == "Linux":
        _appindicator(model)
    else:
        _pystray(model)
    return 0

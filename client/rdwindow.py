"""rdwindow — the window: connect this PC, see how syncing goes, let other PCs
in, change settings. Everything it does is also a command (rustdesk_sync.py).

Anything that may wait for the network or the keychain runs in a thread; only
the main thread touches the widgets.
"""

from __future__ import annotations

import os
import platform
import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import font as tkfont
from tkinter import messagebox, ttk

import rdcontrol
import rdkeychain
import rdservice
import rdvault

PAD = 12
WIDTH = 460  # where text wraps


class Window:
    def font(self, name, size=None, weight="normal"):
        """A system font in another size. (In a tuple, Tk takes only real family names,
        and silently uses another font for the likes of TkFixedFont.)"""
        f = tkfont.nametofont(name, root=self.root).copy()
        f.configure(weight=weight, **({"size": size} if size else {}))
        self.fonts.append(f)  # Tk forgets it when Python does
        return f

    def __init__(self, root, app, args):
        self.fonts = []
        self.root, self.app, self.args = root, app, args
        self.cfg = app.Config.load(args.config)
        self.ctl = rdcontrol.Control(self.cfg.state_dir)
        self.results = queue.Queue()
        self.page = args.page
        self.service_on = None  # not known yet
        self.closed = False
        root.title("rustdesk-sync")
        root.protocol("WM_DELETE_WINDOW", self.close)
        icons = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
        self.logo = tk.PhotoImage(master=root, file=os.path.join(icons, "normal.png"))
        root.iconphoto(True, self.logo)
        style = ttk.Style(root)
        if platform.system() == "Linux":
            style.theme_use("clam")  # the default one looks thirty years old
            bg, line = "#f7f7f8", "#c9ccd1"
            style.configure(".", background=bg, bordercolor=line, lightcolor=bg, darkcolor=bg)
            style.configure("TButton", background="#ffffff", padding=(10, 5))
            style.map("TButton", background=[("disabled", bg), ("active", "#e8eefc")])
            style.configure("TNotebook.Tab", padding=(12, 6), background="#e9eaed")
            style.map("TNotebook.Tab", background=[("selected", bg)])
            style.map("TCheckbutton", background=[("active", bg)])
            root.configure(background=bg)
        style.configure("Big.TLabel", font=self.font("TkDefaultFont", 15, "bold"))
        style.configure("Bold.TLabel", font=self.font("TkDefaultFont", None, "bold"))
        style.configure("Bad.TLabel", foreground="#b3261e")
        self.box = ttk.Frame(root, padding=PAD)
        self.box.pack(fill="both", expand=True)
        root.minsize(WIDTH + 4 * PAD, 420)
        self.show_loading()
        self.start()
        self.pump()
        self.tick()

    # -- plumbing -----------------------------------------------------------
    def close(self):
        self.closed = True
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()

    def background(self, work, then, button=None, fail=None):
        """Run work() in a thread, then then(result) here. Errors go to fail(message)."""
        if button is not None:
            button.state(["disabled"])

        def job():
            try:
                out = (True, work())
            except Exception as e:
                out = (False, str(e) or type(e).__name__)
            self.results.put((out, then, button, fail))
        threading.Thread(target=job, daemon=True).start()

    def pump(self):
        while not self.closed:
            try:
                (ok, value), then, button, fail = self.results.get_nowait()
            except queue.Empty:
                break
            if button is not None and button.winfo_exists():
                button.state(["!disabled"])
            if ok:
                then(value)
            elif fail:
                fail(value)
            else:
                messagebox.showerror("rustdesk-sync", value, parent=self.root)
        if not self.closed:
            self.root.after(80, self.pump)

    def vault(self):
        be = self.app._vault(self.app.Config.load(self.args.config))
        be.log = lambda m: None
        be.auto_rotate = False  # leave that to the service
        return be

    def clear(self):
        for w in self.box.winfo_children():
            w.destroy()
        self.main = None

    def text(self, parent, text="", style="TLabel", **pack):
        w = ttk.Label(parent, text=text, style=style, wraplength=WIDTH, justify="left")
        w.pack(anchor="w", **{"pady": (0, 8), **pack})
        return w

    def copyable(self, parent, text, font):
        """A value that can be selected but not changed, and a Copy button for it."""
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=8)
        e = ttk.Entry(row, font=font, width=len(text) + 2)
        e.insert(0, text)
        e.state(["readonly"])

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(e.get())
            b["text"] = "Copied"
        b = e.copy_button = ttk.Button(row, text="Copy", command=copy)
        b.pack(side="right", padx=(8, 0))
        e.pack(side="left", fill="x", expand=True)
        return e

    def raise_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        if platform.system() == "Darwin":
            try:
                import AppKit
                ns = AppKit.NSApplication.sharedApplication()
                ns.setActivationPolicy_(0)  # show in the Dock while the window is open
                ns.activateIgnoringOtherApps_(True)
            except ImportError:
                pass

    # -- what to show -------------------------------------------------------
    def show_loading(self):
        self.clear()
        self.text(self.box, "One moment…")

    def start(self):
        def find_out():
            be = self.vault()
            try:
                ident = be.id
            except rdvault.KeyMissing as e:
                return "setup", str(e)
            if not ident:
                return "setup", ""
            return ("main", "") if ident.get("key") else ("waiting", "")

        def go(found):
            view, why = found
            {"setup": lambda: self.show_setup(why), "main": self.show_main,
             "waiting": self.show_waiting}[view]()

        def failed(why):
            self.clear()
            self.text(self.box, "Can't open this PC's keys", "Big.TLabel")
            self.text(self.box, why)
            ttk.Button(self.box, text="Try again", command=self.start).pack(anchor="w")
        self.background(find_out, go, fail=failed)

    # -- connecting ---------------------------------------------------------
    def show_setup(self, why="", server="", cancel=False):
        self.clear()
        self.text(self.box, "Connect this PC", "Big.TLabel")
        if why:
            self.text(self.box, why, "Bad.TLabel")
        self.text(self.box, "Enter the address of your rustdesk-sync server. In its dashboard, create a "
                            "machine token for this PC and paste it here.")
        self.text(self.box, "Server address", pady=0)
        self.server = ttk.Entry(self.box)
        self.server.insert(0, server or "https://")
        self.server.pack(fill="x", pady=(0, 8))
        self.text(self.box, "Machine token", pady=0)
        self.token = ttk.Entry(self.box, show="•")
        self.token.pack(fill="x", pady=(0, 8))
        self.token.bind("<Return>", lambda _e: self.connect_button.invoke())
        row = ttk.Frame(self.box)
        row.pack(fill="x", pady=(4, 8))
        self.connect_button = ttk.Button(row, text="Connect", command=self.connect)
        self.connect_button.pack(side="left")
        ttk.Button(row, text="Open dashboard", command=lambda: self.browse(self.address())).pack(
            side="left", padx=8)
        if cancel:
            ttk.Button(row, text="Cancel", command=self.show_main).pack(side="right")
        self.problem = self.text(self.box, "", "Bad.TLabel")
        self.server.focus_set()
        self.server.icursor("end")

    def address(self):
        s = self.server.get().strip().rstrip("/")
        return s if "://" in s else "https://" + s

    def browse(self, url):
        if url.startswith(("https://", "http://localhost")) and len(url) > 8:
            webbrowser.open(url)

    def connect(self):
        server, token = self.address(), self.token.get().strip()
        if len(server) <= 8 or not token:
            self.problem["text"] = "Fill in both the address and the token."
            return
        self.problem["text"] = ""

        def done(result):
            self.first = result[1] == "first"
            self.show_waiting() if result[1] == "waiting" else self.show_main()
            if self.first:
                self.offer_recovery_key()
        self.background(lambda: rdvault.join(self.vault(), server, token), done, self.connect_button,
                        lambda why: self.problem.configure(text=why))

    def show_waiting(self):
        self.clear()
        view = self.waiting = object()  # so an old check can't act on a newer view
        self.text(self.box, "Approve this PC", "Big.TLabel")
        self.text(self.box, "On a PC that already syncs, open rustdesk-sync, choose “Approve a PC” and "
                            "enter this code:")
        self.code = self.copyable(self.box, "", self.font("TkFixedFont", 15, "bold"))
        self.code["width"] = 26
        self.code.copy_button.state(["disabled"])  # until there is a code
        self.note = self.text(self.box, "Waiting for approval…")
        row = ttk.Frame(self.box)
        row.pack(fill="x", pady=8)
        ttk.Button(row, text="Use the recovery key…", command=self.use_recovery_key).pack(side="left")
        ttk.Button(row, text="Start over", command=self.show_setup).pack(side="left", padx=8)

        def check():
            be = self.vault()
            code = rdvault.format_code(be.id["code"]) if be.id.get("code") else ""
            try:
                be.refresh()
                return True, code
            except rdvault.NotApproved:
                return False, code

        def result(r):
            if self.waiting is not view or not self.code.winfo_exists():
                return
            approved, code = r
            if approved:
                self.show_main()
                return
            if self.code.get() != code:  # rewriting it would undo the user's selection
                self.code.state(["!readonly"])
                self.code.delete(0, "end")
                self.code.insert(0, code)
                self.code.state(["readonly"])
                self.code.copy_button["text"] = "Copy"
                self.code.copy_button.state(["!disabled" if code else "disabled"])
            self.note["text"] = "Waiting for approval…"
            self.root.after(3000, again)

        def problem(why):
            if self.waiting is view and self.note.winfo_exists():
                self.note["text"] = why
                self.root.after(5000, again)

        def again():
            if self.waiting is view and self.code.winfo_exists():
                self.background(check, result, fail=problem)
        again()

    def use_recovery_key(self):
        d, body = self.dialog("Recovery key")
        self.text(body, "Enter the recovery key you stored offline. Use this if none of your other "
                        "PCs can approve this one.")
        entry = self.recovery_entry = ttk.Entry(body, width=52)
        entry.pack(fill="x", pady=(0, 8))
        bad = self.text(body, "", "Bad.TLabel")

        def done(_):
            d.destroy()
            self.show_main()
        b = self.recover_button = ttk.Button(body, text="Let this PC in")

        def go():
            code = entry.get()
            self.background(lambda: rdvault.recover(self.vault(), code), done, b,
                            lambda why: bad.configure(text=why))
        b["command"] = go
        b.pack(anchor="w")
        entry.focus_set()

    def dialog(self, title):
        d = tk.Toplevel(self.root)
        d.title(title)
        d.transient(self.root)
        d.resizable(False, False)
        d.bind("<Escape>", lambda _e: d.destroy())
        body = ttk.Frame(d, padding=PAD)
        body.pack(fill="both", expand=True)
        d.lift()
        return d, body

    # -- the main view ------------------------------------------------------
    def show_main(self):
        self.clear()
        self.main = ttk.Notebook(self.box)
        self.main.pack(fill="both", expand=True)
        self.pages = {}
        for name, title, build in (("status", "Status", self.build_status),
                                   ("approve", "Approve a PC", self.build_approve),
                                   ("settings", "Settings", self.build_settings)):
            f = self.pages[name] = ttk.Frame(self.main, padding=PAD)
            self.main.add(f, text=title)
            build(f)
        self.main.select(self.pages[self.page])
        self.server_url = ""
        self.background(lambda: self.vault().id["server"], self.set_server)
        self.check_service()
        self.update_status()

    def set_server(self, url):
        self.server_url = url
        if self.main:
            self.connected["text"] = f"Connected to {url}"

    def build_status(self, f):
        self.state = self.text(f, "", "Big.TLabel")
        self.connected = self.text(f, "", pady=0)
        self.last = self.text(f)
        self.pending = ttk.Frame(f)
        self.pending.pack(fill="x")
        self.held = ttk.Frame(f)
        self.held.pack(fill="x")
        self.shown = {}
        row = ttk.Frame(f)
        row.pack(fill="x", pady=8)
        self.sync_button = ttk.Button(row, text="Sync now", command=lambda: self.ctl.request(sync=True))
        self.sync_button.pack(side="left")
        self.pause_button = ttk.Button(row, text="Pause", command=self.toggle_pause)
        self.pause_button.pack(side="left", padx=8)
        ttk.Separator(f).pack(fill="x", pady=8)
        self.service_text = self.text(f)
        self.service_button = ttk.Button(f, text="Turn on", command=self.toggle_service)
        self.service_button.pack(anchor="w")

    def tick(self):
        if self.closed:
            return
        page = self.ctl.take_show()
        if page is not None:
            self.raise_window()
            if self.main and page in self.pages:
                self.main.select(self.pages[page])
            else:
                self.page = page if page in ("status", "approve", "settings") else "status"
        if self.main:
            self.update_status()
        self.root.after(1000, self.tick)

    def update_status(self):
        st = self.ctl.status()
        running, paused = st["state"] != "stopped", self.ctl.paused
        self.state["text"] = rdcontrol.describe(st)
        self.state["style"] = "Bad.TLabel" if st["state"] == "error" else "Big.TLabel"
        self.last["text"] = "Last synced: " + rdcontrol.ago(st["synced"])
        self.sync_button.state(["!disabled" if running and not paused else "disabled"])
        self.pause_button["text"] = "Resume" if paused else "Pause"
        self.pause_button.state(["!disabled" if running else "disabled"])
        if self.shown.get("pending") != st["pending"]:
            self.shown["pending"] = st["pending"]
            for frame in (self.pending, self.names):
                for w in frame.winfo_children():
                    w.destroy()
            for name in st["pending"]:
                self.text(self.names, f"“{name}” is waiting.", "Bold.TLabel")
                row = ttk.Frame(self.pending)
                row.pack(fill="x", pady=4)
                ttk.Label(row, text=f"“{name}” is waiting for approval.", style="Bold.TLabel").pack(side="left")
                ttk.Button(row, text="Approve…", command=lambda: self.main.select(
                    self.pages["approve"])).pack(side="right")
        if self.shown.get("held") != st["held"]:
            self.shown["held"] = st["held"]
            for w in self.held.winfo_children():
                w.destroy()
            if st["held"]:
                ttk.Label(self.held, text=f"{len(st['held'])} deletions are on hold.",
                          style="Bold.TLabel").pack(side="left", pady=4)
                self.review_button = ttk.Button(self.held, text="Review…", command=self.review_deletions)
                self.review_button.pack(side="right")
        self.service_text["text"] = {
            None: "", False: "Background sync is off. Turn it on to keep this PC in sync, starting at login.",
            True: "Background sync is on, and starts when you log in." if running else
                  "Background sync isn't running right now."}[self.service_on]
        self.service_button["text"] = {None: "Turn on", False: "Turn on",
                                       True: "Turn off" if running else "Start"}[self.service_on]

    def toggle_pause(self):
        self.ctl.paused = not self.ctl.paused
        self.update_status()

    def check_service(self):
        def known(on):
            self.service_on = on
            if self.main:
                self.update_status()
        self.background(rdservice.installed, known, fail=lambda _why: known(False))

    def toggle_service(self):
        config = self.app._custom_config(self.args)
        if not self.service_on:
            def preview():
                be = self.vault()
                s = self.app.Syncer(self.app.Config.load(self.args.config), be, dry_run=True)
                return s.reconcile()

            def confirm(n):
                parts = [f"• {count} {what}" for count, what in (
                    (n["push"], "to share from this PC with your other PCs"),
                    (n["pull"], "to add or update on this PC"),
                    (n["delete_local"], "to delete on this PC"),
                    (n["tombstone"], "to delete on your other PCs"),
                    (n["skip_delete"], "deletions on hold until you confirm them")) if count]
                if messagebox.askokcancel("Turn on background sync", parent=self.root, message="\n".join(
                        ["Peers in the first sync:"] + parts if parts else ["Everything is already in sync."])):
                    self.background(lambda: rdservice.install(config), lambda _log: self.check_service(),
                                    self.service_button)
            self.background(preview, confirm, self.service_button)
        elif self.ctl.running("service"):
            if messagebox.askokcancel("Turn off background sync", "This PC will stop syncing, also after you "
                                      "log in again. Its peers stay as they are.", parent=self.root):
                self.background(rdservice.remove, lambda _: self.check_service(), self.service_button)
        else:
            self.background(rdservice.start, lambda _: self.check_service(), self.service_button)

    def review_deletions(self):
        held = self.ctl.status()["held"]
        d, body = self.dialog("Deletions on hold")
        self.review = d
        self.text(body, "So many peers disappeared at once that this may be a mistake. Nothing is deleted "
                        "until you confirm it here.")
        frame = ttk.Frame(body)
        frame.pack(fill="both", expand=True, pady=(0, 8))
        listing = tk.Listbox(frame, height=min(12, len(held)), width=60)
        bar = ttk.Scrollbar(frame, command=listing.yview)
        listing.configure(yscrollcommand=bar.set)
        listing.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        for h in held:
            listing.insert("end", f"{h['peer']}   (delete {'on this PC' if h['here'] else 'on your other PCs'})")

        def go():
            self.ctl.request(allow_deletes=[h["peer"] for h in held])
            d.destroy()
        ttk.Button(body, text="Keep on hold", command=d.destroy).pack(side="left")
        self.delete_button = ttk.Button(body, text=f"Delete these {len(held)}", command=go)
        self.delete_button.pack(side="right")

    # -- approving ----------------------------------------------------------
    def build_approve(self, f):
        self.text(f, "Let another PC in", "Big.TLabel")
        self.text(f, "Connect the new PC to the same server first. It then shows a code; enter that here. "
                     "The PC gets every synced login, so only approve your own.")
        self.names = ttk.Frame(f)
        self.names.pack(fill="x")
        self.text(f, "Code from the new PC", pady=0)
        self.approve_entry = ttk.Entry(f, font=self.font("TkFixedFont", 13))
        self.approve_entry.pack(fill="x", pady=(0, 8))
        self.approve_entry.bind("<Return>", lambda _e: self.approve_button.invoke())
        self.approve_button = ttk.Button(f, text="Approve", command=self.approve)
        self.approve_button.pack(anchor="w", pady=(0, 8))
        self.approved = self.text(f)

    def approve(self):
        code = self.approve_entry.get()

        def done(name):
            self.approve_entry.delete(0, "end")
            self.approved.configure(text=f"“{name}” is approved and will start syncing.", style="TLabel")
            self.ctl.request(sync=True)
        self.background(lambda: rdvault.approve(self.vault(), code), done, self.approve_button,
                        lambda why: self.approved.configure(text=why, style="Bad.TLabel"))

    # -- settings -----------------------------------------------------------
    def build_settings(self, f):
        cfg = self.app.Config.load(self.args.config)
        self.vars = {
            "sync_settings": tk.BooleanVar(self.root, cfg.sync_settings),
            "allow_delete": tk.BooleanVar(self.root, cfg.allow_delete),
            "tray": tk.BooleanVar(self.root, cfg.tray),
            "server.keychain": tk.BooleanVar(self.root, bool(cfg.server.get("keychain", True))),
            "pull_seconds": tk.StringVar(self.root, str(cfg.pull_seconds)),
            "max_delete_per_cycle": tk.StringVar(self.root, str(cfg.max_delete_per_cycle))}
        for name, label in (("sync_settings", "Sync view style, image quality and similar settings too"),
                            ("allow_delete", "Deleting a peer on one PC deletes it on the others"),
                            ("server.keychain", "Protect this PC's keys with the system keychain"),
                            ("tray", "Show the tray icon")):
            ttk.Checkbutton(f, text=label, variable=self.vars[name]).pack(anchor="w", pady=2)
        for name, label, low, high in (
                ("max_delete_per_cycle", "Ask first when more than this many would be deleted", 0, 1000),
                ("pull_seconds", "Look for changes from other PCs every … seconds", 10, 86400)):
            row = ttk.Frame(f)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=label).pack(side="left")
            ttk.Spinbox(row, from_=low, to=high, width=7, textvariable=self.vars[name]).pack(side="right")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=8)
        self.save_button = ttk.Button(row, text="Save", command=self.save)
        self.save_button.pack(side="left")
        self.saved = ttk.Label(row)
        self.saved.pack(side="left", padx=8)
        ttk.Separator(f).pack(fill="x", pady=8)
        row = ttk.Frame(f)
        row.pack(fill="x")
        self.recovery_button = ttk.Button(row, text="Create recovery key…", command=self.new_recovery_key)
        self.recovery_button.pack(side="left")
        ttk.Button(row, text="Open dashboard", command=lambda: self.browse(self.server_url)).pack(
            side="left", padx=8)
        ttk.Button(row, text="Change server or token…", command=lambda: self.show_setup(
            server=self.server_url, cancel=True)).pack(side="left")

    def save(self):
        values = {}
        for name, var in self.vars.items():
            v = var.get()
            if isinstance(v, str):
                low = 10 if name == "pull_seconds" else 0
                if not v.strip().isdigit() or int(v) < low:
                    self.saved.configure(text=f"Use whole numbers ({low} or more).", style="Bad.TLabel")
                    return
                v = int(v)
            values[name] = v
        try:
            rdcontrol.set_config(self.args.config, values)
        except (OSError, ValueError) as e:
            self.saved.configure(text=str(e), style="Bad.TLabel")
            return
        self.saved.configure(text="Saved.", style="TLabel")

    def offer_recovery_key(self):
        if messagebox.askyesno("rustdesk-sync", "This is the first PC, so it created the sync key.\n\nCreate a "
                               "recovery key now? It's the only way back in if you lose every PC.",
                               parent=self.root):
            self.make_recovery_key()

    def new_recovery_key(self):
        if messagebox.askokcancel("Create a recovery key", "A new recovery key replaces any earlier one, which "
                                  "stops working.", parent=self.root):
            self.make_recovery_key()

    def make_recovery_key(self):
        def show(code):
            d, body = self.dialog("Recovery key")
            self.recovery_dialog = d
            self.text(body, "Write this down or print it, and keep it offline. It is shown only once. "
                            "Together with a machine token, it can unlock every synced login.")
            self.recovery_code = self.copyable(body, code, self.font("TkFixedFont", 12))
            ttk.Button(body, text="I've stored it", command=d.destroy).pack(side="right")
        self.background(lambda: rdvault.create_recovery_key(self.vault()), show, self.recovery_button)


def run(app, args) -> int:
    ctl = rdcontrol.Control(app.Config.load(args.config).state_dir)
    lock = ctl.acquire("window")
    if not lock:  # already open: bring it to the front
        ctl.show(args.page)
        return 0
    ctl.take_show()  # left over from a window that's gone
    rdkeychain.may_prompt = True
    if platform.system() == "Windows":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    try:
        root = tk.Tk(className="rustdesk-sync")
    except tk.TclError as e:
        raise RuntimeError(f"can't open a window here: {e}") from None
    w = Window(root, app, args)
    w.raise_window()
    root.mainloop()
    return 0

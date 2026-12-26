"""Uses the real window against a real server. Needs Tk and a display (on Linux,
a virtual one will do: xvfb-run). SHOTS=folder saves pictures (needs Pillow)."""
import gc
import os
import shutil
import tempfile
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import PC, LiveServer, rdvault, rustdesk_sync
import rdcontrol
import rdservice
import rdwindow

SHOTS = os.environ.get("SHOTS")


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.s = LiveServer(os.path.join(self.root, "srv", "db"))
        self.addCleanup(self.s.stop)
        self.a, self.b = PC(self.root, "a"), PC(self.root, "b")
        for name in ("askokcancel", "askyesno"):
            p = mock.patch.object(rdwindow.messagebox, name, return_value=True)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        p = mock.patch.object(rdwindow.messagebox, "showerror", side_effect=AssertionError)
        p.start()
        self.addCleanup(p.stop)
        self.installed = False
        for name, fn in (("installed", lambda: self.installed), ("install", self.install),
                         ("remove", mock.Mock()), ("start", mock.Mock())):
            p = mock.patch.object(rdservice, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def install(self, config):
        self.installed = True
        self.installed_with = config
        return "log"

    def config(self, pc):
        path = os.path.join(pc.dir, "c.toml")
        if not os.path.exists(path):
            with open(path, "w") as fh:
                fh.write(f"rustdesk_config = '{pc.cfg.rustdesk_config}'\nstate_dir = '{pc.cfg.state_dir}'\n"
                         f"local_id = '{pc.mid}'\n")
        return path

    def open(self, pc, page="status"):
        root = tk.Tk()
        w = rdwindow.Window(root, rustdesk_sync, SimpleNamespace(config=self.config(pc), page=page))
        self.addCleanup(self.shut, w)
        return w

    def shut(self, w):
        w.closed or w.close()
        w.__dict__.clear()  # Tk objects must be freed in this thread
        w.closed = True
        gc.collect()

    def until(self, w, cond, seconds=15):
        end = time.time() + seconds
        while True:
            w.root.update()
            if cond():
                return
            self.assertLess(time.time(), end, "the window didn't get there")
            time.sleep(0.02)

    def shot(self, w, name):
        if SHOTS:
            from PIL import ImageGrab
            tops = [w.root] + [c for c in w.root.winfo_children() if isinstance(c, tk.Toplevel)]
            for t in tops:
                t.attributes("-topmost", True)
                t.lift()
            for _ in range(30):
                w.root.update()
                time.sleep(0.03)
            for t in tops[1:]:
                t.geometry(f"+{w.root.winfo_x() + 40}+{w.root.winfo_y() + 70}")
            for _ in range(10):
                w.root.update()
                time.sleep(0.03)
            pic = ImageGrab.grab()
            f = pic.width / w.root.winfo_screenwidth()  # more than 1 on a high density screen
            box = (min(t.winfo_rootx() for t in tops), min(t.winfo_y() for t in tops),
                   max(t.winfo_rootx() + t.winfo_width() for t in tops),
                   max(t.winfo_rooty() + t.winfo_height() for t in tops))
            box = [max(0, int(v * f)) for v in box]
            pic.crop((*box[:2], min(box[2], pic.width), min(box[3], pic.height))).save(f"{SHOTS}/{name}.png")
            for t in tops:
                t.attributes("-topmost", False)

    def test_connect_approve_and_turn_on(self):
        self.a.write("office", b"1" * 32)
        # First PC: connect, get a recovery key, turn syncing on.
        w = self.open(self.a)
        self.until(w, lambda: hasattr(w, "server"))
        w.connect_button.invoke()
        self.assertIn("Fill in both", w.problem["text"])
        w.server.delete(0, "end")
        w.server.insert(0, self.s.url)
        w.token.insert(0, "wrong")
        w.connect_button.invoke()
        self.until(w, lambda: "not valid" in w.problem["text"])
        self.shot(w, "1-connect")
        w.token.delete(0, "end")
        w.token.insert(0, self.s.token("a"))
        w.connect_button.invoke()
        self.until(w, lambda: hasattr(w, "recovery_code"))
        self.recovery = w.recovery_code.get()
        self.assertGreater(len(self.recovery), 40)
        w.root.update()
        self.assertEqual(w.recovery_code.xview(), (0.0, 1.0))  # all of it can be read
        self.shot(w, "2-recovery")
        w.recovery_dialog.destroy()
        self.until(w, lambda: w.service_on is False and self.s.url in w.connected["text"])
        w.service_button.invoke()
        self.until(w, lambda: w.service_on is True)
        self.assertIn("1 to share from this PC", self.askokcancel.call_args[1]["message"])
        self.assertEqual(self.installed_with, self.config(self.a))
        self.assertIsNone(self.s.db.one("SELECT * FROM records"))  # that was only a preview
        self.a.sync()
        # Second PC: shows a code, which the first one enters.
        v = self.open(self.b)
        self.until(v, lambda: hasattr(v, "server"))
        v.server.delete(0, "end")
        v.server.insert(0, self.s.url)
        v.token.insert(0, self.s.token("b"))
        v.connect_button.invoke()
        self.until(v, lambda: hasattr(v, "code") and v.code.get())
        code = v.code.get()
        v.root.update()
        self.assertEqual(v.code.xview(), (0.0, 1.0))  # all of it can be read
        # It can be selected, and stays selected while the window checks for approval, but not changed.
        checks = []
        refresh = rdvault.ServerBackend.refresh
        with mock.patch.object(rdvault.ServerBackend, "refresh", autospec=True,
                               side_effect=lambda be: (checks.append(1), refresh(be))[1]):
            v.code.selection_range(0, "end")
            self.until(v, lambda: len(checks) > 1)
        self.assertEqual(v.code.selection_get(), code)
        v.code.insert(0, "x")
        self.assertEqual(v.code.get(), code)
        v.code.copy_button.invoke()
        self.assertEqual(v.root.clipboard_get(), code)
        self.assertEqual(v.code.copy_button["text"], "Copied")
        self.shot(v, "3-waiting")
        w.main.select(w.pages["approve"])
        w.approve_entry.insert(0, "nonsense")
        w.approve_button.invoke()
        self.until(w, lambda: "characters" in w.approved["text"])
        w.approve_entry.delete(0, "end")
        w.approve_entry.insert(0, code.lower())
        w.approve_button.invoke()
        self.until(w, lambda: "“b” is approved" in w.approved["text"])
        self.shot(w, "4-approve")
        self.until(v, lambda: v.main is not None)
        self.assertEqual(self.b.sync(), {"pull": 1})

    def test_recovery_key(self):
        self.a.connect(self.s.url, self.s.token("a"))
        code = rdvault.create_recovery_key(self.a.vault)
        self.b.connect(self.s.url, self.s.token("b"))
        w = self.open(self.b)
        self.until(w, lambda: hasattr(w, "code") and w.code.get())
        w.use_recovery_key()
        w.recovery_entry.insert(0, code)
        w.recover_button.invoke()
        self.until(w, lambda: w.main is not None)
        self.assertEqual(self.b.vault.key, self.a.vault.key)

    def test_status_deletions_and_settings(self):
        self.a.connect(self.s.url, self.s.token("a"))
        self.installed = True
        ctl = rdcontrol.Control(self.a.cfg.state_dir)
        lock = ctl.acquire("service")
        self.addCleanup(lock.close)
        held = [{"peer": f"{n}23456789", "here": True} for n in range(1, 8)]
        ctl.write_status(state="ok", message="", synced=time.time() - 130, peers=16,
                         pending=["laptop"], held=held)
        w = self.open(self.a)
        self.until(w, lambda: w.main and w.service_on and w.shown.get("held") and w.connected["text"])
        self.assertEqual((w.state["text"], w.last["text"]), ("Up to date, 16 peers", "Last synced: 2 minutes ago"))
        self.shot(w, "5-status")
        w.review_button.invoke()
        self.shot(w, "6-deletions")
        w.delete_button.invoke()
        self.assertEqual(ctl.take_request(), {"allow_deletes": [h["peer"] for h in held]})
        w.sync_button.invoke()
        self.assertEqual(ctl.take_request(), {"sync": True})
        w.pause_button.invoke()
        self.assertTrue(ctl.paused)
        self.assertTrue(w.sync_button.instate(["disabled"]))
        # Starting the app again asks this window to come forward.
        first = ctl.acquire("window")
        self.addCleanup(first.close)
        rdwindow.run(rustdesk_sync, SimpleNamespace(config=self.config(self.a), page="settings"))
        self.until(w, lambda: w.main.select() == str(w.pages["settings"]))
        self.shot(w, "7-settings")
        w.vars["tray"].set(False)
        w.vars["pull_seconds"].set("abc")
        w.save_button.invoke()
        self.assertIn("whole numbers", w.saved["text"])
        w.vars["pull_seconds"].set("120")
        w.save_button.invoke()
        self.assertEqual(w.saved["text"], "Saved.")
        cfg = rustdesk_sync.Config.load(self.config(self.a))
        self.assertEqual((cfg.tray, cfg.pull_seconds, cfg.local_id), (False, 120, self.a.mid))


if __name__ == "__main__":
    unittest.main()

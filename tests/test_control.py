"""The background service as the tray icon and window see it. No toolkit needed."""
import os
import shutil
import tempfile
import threading
import time
import tomllib
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import PC, quiet, rustdesk_sync
import rdcontrol
import rdservice
import rdtray


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.pc = PC(self.root, "a")
        self.state = self.pc.cfg.state_dir
        os.makedirs(self.state)
        self.config = os.path.join(self.root, "c.toml")
        with open(self.config, "w") as fh:
            fh.write(f"# mine\nbackend = 'file'\nrustdesk_config = '{self.pc.cfg.rustdesk_config}'\n"
                     f"state_dir = '{self.state}'\nlocal_id = '{self.pc.mid}'\npoll_seconds = 3600\n"
                     f"pull_seconds = 3600\n\n[file]\ndir = '{self.root}/store'\n")
        self.ctl = rdcontrol.Control(self.state)
        self.args = SimpleNamespace(config=self.config, tray=False, parent=None)

    def wait(self, cond, seconds=15):
        end = time.time() + seconds
        while not cond():
            self.assertLess(time.time(), end, self.ctl.status())
            time.sleep(0.05)

    def serve(self):
        lock = self.ctl.acquire("service")
        self.addCleanup(lock.close)
        with quiet():
            d = rustdesk_sync.Daemon(self.args)
        t = threading.Thread(target=d.run, daemon=True)
        t.start()

        def stop():
            d.stopping = True
            t.join()
        self.addCleanup(stop)
        return d

    def stored(self, pid):
        return os.path.exists(os.path.join(self.root, "store", pid + ".json"))

    def test_service_takes_requests(self):
        self.assertEqual(self.ctl.status()["state"], "stopped")
        self.pc.write("p1", b"1" * 32)
        self.serve()
        self.wait(lambda: self.ctl.status()["state"] == "ok")
        self.assertEqual(rdcontrol.describe(self.ctl.status()), "Up to date, 1 peer")
        # Sync now, long before the next poll.
        self.pc.write("p2", None)
        self.ctl.request(sync=True)
        self.wait(lambda: self.stored("p2"))
        # Paused: nothing moves, not even when asked.
        self.ctl.paused = True
        self.wait(lambda: self.ctl.status()["state"] == "paused")
        self.pc.write("p3", None)
        self.ctl.request(sync=True)
        self.wait(lambda: not os.path.exists(self.ctl.path("request.json")))
        time.sleep(1)
        self.assertFalse(self.stored("p3"))
        self.ctl.paused = False
        self.wait(lambda: self.stored("p3"))
        # Settings are picked up; broken ones are reported and survived.
        rdcontrol.set_config(self.config, {"max_delete_per_cycle": 0})
        time.sleep(1.5)
        self.pc.delete("p1", "p2")
        self.ctl.request(sync=True)
        self.wait(lambda: len(self.ctl.status()["held"]) == 2)
        with open(self.config) as fh:
            good = fh.read()
        with open(self.config, "w") as fh:
            fh.write("oops")
        self.wait(lambda: self.ctl.status()["state"] == "error")
        with open(self.config, "w") as fh:
            fh.write(good)
        self.wait(lambda: self.ctl.status()["state"] == "ok")
        # Only the deletions someone looked at are allowed.
        self.pc.delete("p3")
        self.ctl.request(allow_deletes=["p1", "p2"])
        self.wait(lambda: len(self.ctl.status()["held"]) == 3)
        self.ctl.request(allow_deletes=["p1", "p2", "p3"])
        self.wait(lambda: not self.ctl.status()["held"])

    def test_one_at_a_time(self):
        a = self.ctl.acquire("window")
        self.assertTrue(self.ctl.running("window"))
        self.assertIsNone(self.ctl.acquire("window"))
        a.close()
        self.assertFalse(self.ctl.running("window"))

    def test_set_config_keeps_the_rest(self):
        with open(self.config, "w") as fh:
            fh.write("# top\npoll_seconds = 5  # fast\n[server]\nca_file = '/x # y'\n\n[file]\nkeychain = 1\n")
        rdcontrol.set_config(self.config, {"poll_seconds": 9, "tray": False, "server.keychain": False})
        with open(self.config) as fh:
            text = fh.read()
        self.assertIn("poll_seconds = 9  # fast\n", text)
        self.assertEqual(tomllib.loads(text), {
            "poll_seconds": 9, "tray": False, "server": {"ca_file": "/x # y", "keychain": False},
            "file": {"keychain": 1}})
        new = os.path.join(self.root, "new", "c.toml")
        rdcontrol.set_config(new, {"server.keychain": True, "tray": True})
        with open(new, "rb") as fh:
            self.assertEqual(tomllib.load(fh), {"tray": True, "server": {"keychain": True}})

    def test_tray_menu(self):
        m = rdtray.Model(rustdesk_sync, self.args)
        labels = lambda: [i[0] for i in m.menu() if i]  # noqa: E731
        m.refresh()
        self.assertEqual((m.icon, "Start syncing" in labels(), "Sync now" in labels()), ("off", True, False))
        lock = self.ctl.acquire("service")
        self.addCleanup(lock.close)
        say = lambda **kw: self.ctl.write_status(  # noqa: E731
            **{"state": "ok", "message": "", "synced": 1, "peers": 2, "pending": [], "held": [], **kw})
        say()
        self.assertEqual((m.refresh(), m.icon), ([], "normal"))
        say(pending=["laptop"], held=[{"peer": "p", "here": True}] * 6)
        self.assertEqual(len(m.refresh()), 2)
        self.assertEqual(m.refresh(), [])  # tells you once
        self.assertEqual(m.icon, "attention")
        self.assertIn("Approve “laptop”…", labels())
        self.assertIn("Review 6 deletions…", labels())
        dict(i for i in m.menu() if i)["Pause"]()
        self.assertTrue(self.ctl.paused)
        with mock.patch.object(rdservice, "spawn") as spawn:
            dict(i for i in m.menu() if i)["Approve a PC…"]()
        self.assertEqual(spawn.call_args[0][0][-3:], ["gui", "--page", "approve"])
        self.assertIn("--config", spawn.call_args[0][0])


if __name__ == "__main__":
    unittest.main()

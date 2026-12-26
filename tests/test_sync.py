"""Merge engine, using the file backend. Needs only libsodium."""
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from unittest import mock

from helpers import PC, WIN, quiet, rustdesk_sync
import rdcontrol

H1, H2, H3 = b"1" * 32, b"2" * 32, b"3" * 32


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        opts = {"backend": "file", "file": {"dir": os.path.join(self.root, "store")}}
        self.a, self.b = PC(self.root, "a", **opts), PC(self.root, "b", **opts)

    def settle(self):
        for pc in (self.a, self.b, self.a, self.b):
            pc.sync()
        self.assertEqual((self.a.sync(), self.b.sync()), ({}, {}), "should be stable")

    def test_all_peers_sync_with_and_without_passwords(self):
        self.a.write("p1", H1, view_style="adaptive", custom_image_quality=[50])
        self.a.write("p2", None, view_style="original")
        self.assertEqual(self.a.sync(), {"push": 2})
        self.assertEqual(self.b.sync(), {"pull": 2})
        h, d = self.b.read("p1")
        self.assertEqual((h, d["view_style"], d["custom_image_quality"]), (H1, "adaptive", [50]))
        h, d = self.b.read("p2")
        self.assertEqual((h, d["view_style"]), (None, "original"))
        self.assertEqual(d["info"], WIN)  # RustDesk deletes peers without a platform
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(self.b.path("p1")).st_mode), 0o600)
        self.settle()

    def test_file_times_sync(self):
        """RustDesk sorts its list by them."""
        def times(pc, *pids):
            return [os.path.getmtime(pc.path(p)) for p in pids]
        self.a.write("old", H1, age=90000)
        self.a.write("older", None, age=200000)
        self.a.write("ahead", H1, age=-90000)  # a's clock is wrong
        self.settle()
        for x, y in zip(times(self.a, "old", "older"), times(self.b, "old", "older")):
            self.assertAlmostEqual(x, y, delta=0.01)
        self.assertLessEqual(times(self.b, "ahead")[0], time.time() + 1)
        # an edit brings its own time along ...
        self.a.write("old", H2, age=500)
        self.settle()
        self.assertAlmostEqual(times(self.b, "old")[0], times(self.a, "old")[0], delta=0.01)
        # ... but doesn't move down a peer that was used here since
        self.b.write("old", H2, age=10)
        self.a.write("old", H3, age=300)
        used = times(self.b, "old")
        self.settle()
        self.assertEqual(self.b.read("old")[0], H3)
        self.assertAlmostEqual(times(self.b, "old")[0], used[0], delta=0.01)

    def use(self, pc, pid, age):
        """Connecting: RustDesk writes the file again."""
        t = time.time() - age
        os.utime(pc.path(pid), (t, t))
        return t

    def assertTimes(self, pid, t):
        for pc in (self.a, self.b):
            self.assertAlmostEqual(os.path.getmtime(pc.path(pid)), t, delta=0.01)

    def test_recent_use_syncs(self):
        self.a.write("p1", H1, age=90000)
        self.a.write("p2", H1, age=80000)
        self.settle()
        for pc, age in ((self.a, 5000), (self.b, 3000), (self.a, 1000)):
            t = self.use(pc, "p1", age)
            self.settle()
            self.assertTimes("p1", t)
        self.assertEqual(self.b.read("p1")[0], H1)
        # both used it: the latest counts
        self.use(self.a, "p2", 500)
        t = self.use(self.b, "p2", 200)
        self.settle()
        self.assertTimes("p2", t)
        # too small a difference to send
        self.use(self.a, "p2", 170)
        self.a.sync()
        self.assertNotIn("was used", self.a.out)

    def test_use_is_not_an_edit(self):
        self.a.write("p1", H1, age=90000)
        self.a.write("p2", H1, age=90000)
        self.settle()
        self.a.write("p1", H2, age=600)  # an edit, not synced yet
        t = self.use(self.b, "p1", 100)  # used elsewhere after that
        self.use(self.b, "p2", 100)
        self.a.delete("p2")
        self.b.sync()
        self.settle()
        self.assertEqual((self.a.read("p1")[0], self.b.read("p1")[0]), (H2, H2))
        self.assertTimes("p1", t)
        self.assertIsNone(self.b.read("p2"))

    def test_updating_does_not_send_sync_dates(self):
        self.a.write("p1", H1, age=90000)
        self.settle()
        for pc in (self.a, self.b):  # as 0.4.0 left them
            path = os.path.join(pc.cfg.state_dir, "state.json")
            with open(path) as fh:
                state = json.load(fh)
            del state["p1"]["mtime"]
            with open(path, "w") as fh:
                json.dump(state, fh)
        synced = self.use(self.b, "p1", 5000)
        self.settle()
        self.assertAlmostEqual(os.path.getmtime(self.a.path("p1")), time.time() - 90000, delta=5)
        self.assertAlmostEqual(os.path.getmtime(self.b.path("p1")), synced, delta=0.01)
        t = self.use(self.a, "p1", 10)
        self.settle()
        self.assertTimes("p1", t)

    def test_peer_without_platform_is_not_created(self):
        self.a.write("p1", H1, info={})
        self.a.sync()
        self.assertEqual(self.b.sync(), {})
        self.assertIsNone(self.b.read("p1"))

    def test_edits_go_both_ways_regardless_of_clock(self):
        self.a.write("p1", H1)
        self.settle()
        self.b.write("p1", H2, age=99999)  # b's clock is far behind
        self.settle()
        self.assertEqual(self.a.read("p1")[0], H2)
        self.a.write("p1", H3, age=-99999)
        self.settle()
        self.assertEqual(self.b.read("p1")[0], H3)
        self.b.write("p1", H1)
        self.settle()
        self.assertEqual(self.a.read("p1")[0], H1)

    def test_forgetting_a_password_syncs(self):
        self.a.write("p1", H1)
        self.settle()
        self.b.write("p1", None)
        self.settle()
        self.assertIsNone(self.a.read("p1")[0])

    def test_joining_never_erases_a_saved_password(self):
        self.a.write("p1", H1, age=5000)
        self.a.write("p2", None)
        self.b.write("p1", None)           # newer, but no password
        self.b.write("p2", H2, age=5000)   # older, has the password
        self.settle()
        for pc in (self.a, self.b):
            self.assertEqual((pc.read("p1")[0], pc.read("p2")[0]), (H1, H2))

    def test_real_conflict_newest_wins(self):
        self.a.write("p1", H1)
        self.settle()
        self.a.write("p1", H2, age=50)
        self.b.write("p1", H3, age=10)
        self.settle()
        self.assertEqual((self.a.read("p1")[0], self.b.read("p1")[0]), (H3, H3))

    def test_deletion_mirrors_and_edit_beats_deletion(self):
        for p in ("p1", "p2"):
            self.a.write(p, H1)
        self.settle()
        self.a.delete("p1", "p2")
        self.b.write("p2", H2, age=9999)
        self.settle()
        self.assertIsNone(self.b.read("p1"))
        self.assertEqual(self.a.read("p2")[0], H2)
        self.a.write("p1", H3)  # added again later
        self.settle()
        self.assertEqual(self.b.read("p1")[0], H3)

    def test_mass_deletion_is_held_back(self):
        pids = [f"p{i}" for i in range(8)]
        for p in pids:
            self.a.write(p, H1)
        self.settle()
        self.a.delete(*pids)
        self.assertEqual(self.a.sync(), {"skip_delete": 8})
        self.assertEqual(self.a.sync(allow_deletes=True), {"tombstone": 8})
        self.assertEqual(self.b.sync(), {"skip_delete": 8})
        self.assertIsNotNone(self.b.read("p0"))

    def test_missing_folder_is_not_a_deletion(self):
        self.a.write("p1", H1)
        self.settle()
        shutil.rmtree(self.a.peers)
        with self.assertRaisesRegex(RuntimeError, "missing"):
            self.a.sync()

    def test_two_processes_on_one_pc(self):
        """`once` while the service runs: neither works from an old state."""
        def syncer():
            return rustdesk_sync.Syncer(self.a.cfg, rustdesk_sync.make_backend(self.a.cfg))
        with quiet():
            service, once = syncer(), syncer()
            service.reconcile()
            self.a.write("p1", H1)
            once.reconcile()
            self.b.sync()
            self.b.delete("p1")
            self.b.sync()
            service.reconcile()
            self.assertIsNone(self.a.read("p1"))
            lock = rdcontrol.Control(self.a.cfg.state_dir).acquire("sync")
            with lock, mock.patch.object(rdcontrol.Control, "acquire", return_value=None), \
                    self.assertRaisesRegex(RuntimeError, "another sync"):
                service.reconcile()

    def test_unreadable_state_is_not_a_first_sync(self):
        self.a.write("p1", H1)
        self.settle()
        self.a.delete("p1")
        with mock.patch("rustdesk_sync.open", side_effect=PermissionError, create=True), \
                self.assertRaises(PermissionError):
            self.a.sync()
        self.assertEqual(self.a.sync(), {"tombstone": 1})

    def test_unreadable_files_are_left_alone(self):
        self.a.write("p1", H1)
        self.settle()
        def raw(pc):
            with open(pc.path("p1"), "rb") as fh:
                return fh.read()
        for bad in (b"password = [\n 4", b"\xff\xfe", raw(self.b)):  # last: another PC's file
            with open(self.a.path("p1"), "wb") as fh:
                fh.write(bad)
            self.assertEqual((self.a.sync(), self.b.sync()), ({}, {}))
            self.assertEqual(raw(self.a), bad)

    def test_pcs_syncing_different_settings_dont_fight(self):
        self.b.cfg.sync_fields = ("view_style",)
        self.a.write("p1", H1, view_style="adaptive", keyboard_mode="map")
        self.settle()
        self.assertNotIn("keyboard_mode", self.b.read("p1")[1])
        self.b.write("p1", H2, view_style="original")
        self.settle()
        h, d = self.a.read("p1")
        self.assertEqual((h, d["view_style"], d["keyboard_mode"]), (H2, "original", "map"))

    def test_dry_run_changes_nothing(self):
        self.a.write("p1", H1)
        self.a.sync(dry_run=True)
        self.assertEqual(self.b.sync(), {})
        self.assertEqual(self.a.sync(), {"push": 1})


if __name__ == "__main__":
    unittest.main()

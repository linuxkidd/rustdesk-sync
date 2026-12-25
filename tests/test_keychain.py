"""How identity.json is protected; smoke_build.py uses the real keychain."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from helpers import KEYCHAIN, PC, LiveServer, rdkeychain, rdvault

H = b"1" * 32


class KeychainTest(unittest.TestCase):
    def setUp(self):
        KEYCHAIN.clear()
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.s = LiveServer(os.path.join(self.root, "srv", "db"))
        self.addCleanup(self.s.stop)
        self.a = PC(self.root, "a")
        self.a.write("p1", H)

    def file(self):
        with open(self.a.vault.path) as fh:
            return fh.read()

    def join(self):
        self.a.connect(self.s.url, self.s.token("a"))

    def locked(self):
        return mock.patch.object(rdkeychain, "get", side_effect=rdkeychain.Unavailable("locked"))

    def none(self):
        return mock.patch.object(rdkeychain, "set", side_effect=rdkeychain.Unavailable("no keychain"))

    def test_nothing_secret_in_the_file(self):
        real, seen = os.fdopen, []

        def spy(*a, **k):
            fh = real(*a, **k)
            write = fh.write
            fh.write = lambda d: (seen.append(d), write(d))[1]
            return fh
        with mock.patch("os.fdopen", spy):
            self.join()
        ident = self.a.vault.id
        self.assertEqual(self.a.sync(), {"push": 1})
        self.assertEqual(set(json.loads(self.file())), {"keychain", "sealed"})
        self.assertEqual(len(KEYCHAIN), 1)
        for field in ("token", "sk", "key"):
            self.assertNotIn(ident[field], self.file() + "".join(seen))

    def test_locked_then_unlocked(self):
        self.join()
        before, vault = self.file(), self.a.vault
        with self.locked():
            for act in (vault.list, lambda: rdvault.connect(vault, self.s.url, "x")):
                with self.assertRaisesRegex(rdvault.VaultError, "locked"):
                    act()
        self.assertEqual(self.file(), before)
        vault.list()  # the same running client recovers by itself

    def test_lost_entry_or_damaged_file(self):
        self.join()
        self.a.sync()
        d = json.loads(self.file())
        with open(self.a.vault.path, "w") as fh:
            json.dump({**d, "sealed": d["sealed"][:-8] + "AAAAAAA="}, fh)
        with self.assertRaisesRegex(rdvault.KeyMissing, "damaged"):
            self.a.sync()
        KEYCHAIN.clear()
        with self.assertRaisesRegex(rdvault.KeyMissing, "no longer"):
            self.a.sync()
        self.assertIsNotNone(self.a.connect(self.s.url, self.s.token("a2")))  # pairs afresh

    def test_old_file_is_converted(self):
        self.a.cfg.server["keychain"] = False
        self.join()
        self.assertIn("token", json.loads(self.file()))
        self.a.cfg.server["keychain"] = True
        dry = self.a.vault
        dry.auto_rotate = False  # what `once -n` sets
        dry.list()
        self.assertIn("token", json.loads(self.file()))
        self.a.sync()
        self.assertIn("sealed", json.loads(self.file()))
        self.a.cfg.server["keychain"] = False
        self.a.sync()
        self.assertIn("token", json.loads(self.file()))
        self.assertEqual(self.a.sync(), {})

    def test_no_keychain_warns(self):
        with self.none():
            out = self.a.run(rdvault.connect, rdvault.ServerBackend(self.a.cfg.state_dir),
                             self.s.url, self.s.token("a"), wait=False)
            self.assertEqual(out.count("stored unencrypted"), 1)
            self.assertEqual(self.a.sync(), {"push": 1})
        if os.name == "posix":
            self.assertEqual(os.stat(self.a.vault.path).st_mode & 0o777, 0o600)

    def test_secret_tool_answers(self):
        def answer(rc, out="", err=""):
            return mock.patch.object(rdkeychain, "_run", return_value=subprocess.CompletedProcess([], rc, out, err))
        ss = rdkeychain._SecretService()
        with mock.patch("sys.stdin", None):
            with answer(0, "[/org/x/1]\nlabel = rustdesk-sync\nsecret = abc123\n"):
                self.assertEqual(ss.get("n"), "abc123")
            with answer(0, "[/org/x/1]\nlabel = rustdesk-sync\n"), self.assertRaisesRegex(
                    rdkeychain.Unavailable, "locked"):
                ss.get("n")
            with answer(0):
                self.assertIsNone(ss.get("n"))
            with answer(1, "", "Cannot autolaunch D-Bus"), self.assertRaises(rdkeychain.Unavailable):
                ss.get("n")


if __name__ == "__main__":
    unittest.main()

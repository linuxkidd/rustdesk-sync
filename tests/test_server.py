"""Real clients against a real server, including a dishonest one."""
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace

from helpers import PC, SODIUM, LiveServer, rdvault

H1, H2 = b"1" * 32, b"2" * 32
V = rdvault


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.s = LiveServer(os.path.join(self.root, "srv", "rustdesk-sync.db"))
        self.addCleanup(self.s.stop)
        self.db = self.s.db
        self.a, self.b, self.c = (PC(self.root, n) for n in "abc")

    def join(self, pc, by=None):
        code = pc.connect(self.s.url, self.s.token(pc.name))
        if by:
            by.approve(code)
        return code

    def test_recent_use_syncs(self):
        self.join(self.a)
        self.join(self.b, by=self.a)
        self.a.write("p1", b"1" * 32, age=90000)
        self.a.sync()
        self.b.sync()
        t = time.time() - 500
        os.utime(self.b.path("p1"), (t, t))
        self.b.sync()
        self.a.run(V.cmd_rotate, self.a.vault, None)
        self.a.sync()
        self.assertAlmostEqual(os.path.getmtime(self.a.path("p1")), t, delta=0.01)
        self.join(self.c, by=self.a)
        self.c.sync()
        self.assertAlmostEqual(os.path.getmtime(self.c.path("p1")), t, delta=0.01)

    def test_activity_log_cannot_be_flooded(self):
        self.join(self.a)
        for _ in range(1200):
            self.db.audit("unknown", "sign-in failed", "", "192.0.2.1")
        kinds = {r["event"]: r["n"] for r in self.db.all("SELECT event, COUNT(*) n FROM audit GROUP BY event")}
        self.assertEqual((kinds["sign-in failed"], kinds["sync key created"]), (500, 1))

    def test_history_is_kept_on_the_pc(self):
        self.join(self.a)
        self.join(self.b, by=self.a)
        self.a.run(V.cmd_recovery_key, self.a.vault, None)
        self.a.run(V.cmd_rotate, self.a.vault, None)
        path = os.path.join(self.a.cfg.state_dir, "history.log")
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("approved 'b'", lines[1])
        if os.name == "posix":
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_broken_answers_are_explained(self):
        chunked = b"Transfer-Encoding: chunked\r\n\r\n64\r\n{"
        for answer in (b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{", b"HTTP/1.1 200 OK\r\n" + chunked,
                       b"HTTP/1.1 502 Bad\r\n" + chunked, b"nonsense\r\n\r\n", b""):
            with socket.create_server(("127.0.0.1", 0)) as srv:
                def serve():
                    c, _ = srv.accept()
                    with c:
                        c.recv(65536)
                        c.sendall(answer)
                t = threading.Thread(target=serve)
                t.start()
                with self.assertRaisesRegex(V.VaultError, "cut off|returned 502|can't reach"):
                    V.Api(f"http://127.0.0.1:{srv.getsockname()[1]}", "x")("GET", "/state")
                t.join()

    def revoke(self, name):  # what the dashboard does; tested there
        m = self.db.one("SELECT id FROM machines WHERE name=?", name)["id"]
        self.db.set("rotate", True)
        self.db.run("DELETE FROM envelopes WHERE machine_id=?", m)
        self.db.run("UPDATE machines SET revoked=1, token_hash=NULL, enrolled=0, attest=NULL WHERE id=?", m)

    def dump(self):
        return "\n".join(str(tuple(r)) for t in ("machines", "envelopes", "records", "audit", "meta")
                         for r in self.db.all(f"SELECT * FROM {t}"))

    def test_pair_and_sync_everything(self):
        self.assertIsNone(self.join(self.a))
        self.a.write("peer-one", H1, view_style="adaptive")
        self.a.write("peer-two", None)
        self.assertEqual(self.a.sync(), {"push": 2})
        code = self.join(self.b)
        with self.assertRaisesRegex(V.VaultError, "waiting for approval"):
            self.b.sync()
        self.a.approve(code.lower().replace("-", " "))
        self.assertEqual(self.b.sync(), {"pull": 2})
        self.assertEqual((self.b.read("peer-one")[0], self.b.read("peer-two")[0]), (H1, None))
        self.b.delete("peer-two")
        self.b.sync()
        self.assertEqual(self.a.sync(), {"delete_local": 1})
        self.assertEqual((self.a.sync(), self.b.sync()), ({}, {}))
        dump = self.dump()
        for secret in ("peer-one", "peer-two", "adaptive", H1.hex(), self.a.vault.id["key"],
                       self.a.vault.id["token"], self.b.vault.id["sk"], code, code.replace("-", "")):
            self.assertNotIn(secret, dump)
        if os.name == "posix":
            self.assertEqual(os.stat(self.a.vault.path).st_mode & 0o777, 0o600)

    def test_revocation_changes_the_key(self):
        self.join(self.a); self.join(self.b, self.a); self.join(self.c, self.a)
        self.a.write("p1", H1); self.a.sync(); self.b.sync(); self.c.sync()
        old = self.b.vault.id
        self.revoke("b")
        with self.assertRaisesRegex(V.VaultError, "not valid"):
            self.b.sync()
        self.a.sync()  # performs the key change
        self.assertFalse(self.db.get("rotate"))
        self.assertEqual(self.c.sync(), {})
        self.assertEqual(self.a.vault.key, self.c.vault.key)
        self.assertNotEqual(self.a.vault.id["key"], old["key"])
        r = self.db.one("SELECT * FROM records")
        self.assertIsNone(V.decrypt_record(SODIUM, V.unb64(old["key"]), r["epoch"], r["id"], r["blob"]))
        self.c.write("p1", H2); self.c.sync(); self.a.sync()
        self.assertEqual(self.a.read("p1")[0], H2)

    def test_offline_pc_catches_up_over_several_key_changes(self):
        self.join(self.a); self.join(self.b, self.a)
        for _ in range(3):
            self.a.run(V.cmd_rotate, self.a.vault, None)
        self.a.write("p1", H1); self.a.sync()
        self.assertEqual(self.b.sync(), {"pull": 1})

    def test_simultaneous_writes(self):
        self.join(self.a); self.join(self.b, self.a)
        self.a.write("p1", H1); self.a.sync(); self.b.sync()
        va, vb = self.a.vault, self.b.vault
        ra, rb = va.list()["p1"], vb.list()["p1"]
        va.put(dict(ra, ver=2))
        with self.assertRaises(V.Conflict):
            vb.put(dict(rb, ver=2))
        self.a.run(V.cmd_rotate, self.a.vault, None)
        with self.assertRaises(V.Conflict):  # sealed under the old key
            va.put(dict(ra, ver=3))

    def test_recovery_key(self):
        self.join(self.a)
        self.a.write("p1", H1); self.a.sync()
        def new_key():
            out = self.a.run(V.cmd_recovery_key, self.a.vault, None)
            return next(l.strip() for l in out.splitlines() if l.startswith("    "))
        old, code = new_key(), new_key()
        self.a.sync()                                   # key change drops the old one
        self.a.run(V.cmd_rotate, self.a.vault, None)    # and it survives another
        self.revoke("a")
        self.join(self.b)
        def recover(c):
            os.environ["RUSTDESK_SYNC_RECOVERY_KEY"] = c
            try:
                self.b.run(V.cmd_recover, self.b.vault, None)
            finally:
                del os.environ["RUSTDESK_SYNC_RECOVERY_KEY"]
        with self.assertRaisesRegex(V.VaultError, "not the current"):
            recover(old)
        recover(code)
        self.assertEqual(self.b.sync(), {"pull": 1})
        self.assertEqual(self.b.read("p1")[0], H1)

    def test_new_token_keeps_approval_and_stolen_token_is_useless(self):
        from rustdesk_sync_server.db import sha
        self.join(self.a); self.join(self.b, self.a)
        self.a.write("p1", H1); self.a.sync()
        self.db.run("UPDATE machines SET token_hash=? WHERE name='b'", sha("rds_new"))
        self.assertIsNone(self.b.connect(self.s.url, "rds_new"))
        self.assertEqual(self.b.sync(), {"pull": 1})
        with self.assertRaisesRegex(V.VaultError, "another installation"):
            self.c.connect(self.s.url, "rds_new")
        # an unapproved token sees and changes nothing
        api = V.Api(self.s.url, self.s.token("x"))
        self.assertEqual(api("GET", "/state")["records"], [])
        for m, p, b in (("GET", "/pending", None), ("GET", "/roster", None), ("POST", "/rotate", {}),
                        ("PUT", "/records/" + "0" * 64, {"base_rev": 0, "epoch": 1, "blob": "AAAA"})):
            with self.assertRaisesRegex(V.VaultError, "not been approved"):
                api(m, p, b)
        with self.assertRaisesRegex(V.VaultError, "expired"):
            V.Api(self.s.url, self.s.token("old", time.time() - 1))("GET", "/state")

    def test_token_cannot_reach_dashboard(self):
        t = self.s.token("x")
        for method, origin, want in (("GET", None, 401), ("POST", None, 403), ("POST", self.s.url, 401)):
            req = urllib.request.Request(self.s.url + ("/dash/state" if method == "GET" else "/dash/machines"),
                                         method=method, data=b"{}" if method == "POST" else None,
                                         headers={"Authorization": "Bearer " + t, "Content-Type": "application/json",
                                                  **({"Origin": origin} if origin else {})})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, want)
            e.exception.close()

    # -- a dishonest server --------------------------------------------------
    def test_server_cannot_get_its_own_pc_approved(self):
        self.join(self.a)
        code = self.join(self.b)
        pk, _ = SODIUM.box_keypair()
        self.db.run("UPDATE machines SET public_key=? WHERE name='b'", V.b64(pk))
        with self.assertRaisesRegex(V.VaultError, "no waiting PC"):
            self.a.approve(code)

    def test_server_cannot_hand_out_its_own_key(self):
        self.join(self.a)
        self.join(self.b)
        pk, evil = V.unb64(self.b.vault.id["pk"]), b"E" * 32
        env = V.make_envelope(SODIUM, evil, 1, pk, "pair", evil)
        self.db.run("INSERT INTO envelopes SELECT id,1,? FROM machines WHERE name='b'", json.dumps(env))
        self.db.run("UPDATE machines SET enrolled=1 WHERE name='b'")
        with self.assertRaisesRegex(V.VaultError, "not authentic"):
            self.b.sync()
        self.assertIsNone(self.b.vault.key)
        # ...nor push a fake key change to an approved PC
        env = V.make_envelope(SODIUM, evil, 2, V.unb64(self.a.vault.id["pk"]), "link", evil)
        self.db.run("INSERT INTO envelopes SELECT id,2,? FROM machines WHERE name='a'", json.dumps(env))
        self.db.set("epoch", 2)
        with self.assertRaisesRegex(V.VaultError, "not authentic"):
            self.a.sync()

    def test_server_cannot_slip_a_pc_into_a_key_change(self):
        self.join(self.a)
        pk, _ = SODIUM.box_keypair()
        self.db.run("INSERT INTO machines (id,name,created,public_key,attest,enrolled) VALUES (?,?,?,?,?,1)",
                    "f" * 32, "evil", 0, V.b64(pk), "0" * 64)
        self.a.run(V.cmd_rotate, self.a.vault, None)
        self.assertIsNone(self.db.one("SELECT 1 FROM envelopes WHERE machine_id=?", "f" * 32))
        self.assertEqual(self.db.one("SELECT enrolled FROM machines WHERE name='evil'")[0], 0)

    def test_tampering_and_rollback(self):
        self.join(self.a); self.join(self.b, self.a)
        self.a.write("p1", H1); self.a.write("p2", H1); self.a.sync(); self.b.sync()
        old = [tuple(r) for r in self.db.all("SELECT * FROM records")]
        # swapped ciphertexts are ignored and nothing is deleted or overwritten
        self.db.run("UPDATE records SET blob=? WHERE id=?", old[0][3], old[1][0])
        self.assertEqual(self.b.sync(), {})
        self.assertIn("not written by an approved PC", self.b.out)
        self.db.run("UPDATE records SET blob=? WHERE id=?", old[1][3], old[1][0])
        # replaying an older version doesn't bring the old password back
        self.a.write("p1", H2); self.a.sync(); self.b.sync()
        for rid, rev, epoch, blob in old:
            self.db.run("UPDATE records SET rev=rev+100, blob=? WHERE id=?", blob, rid)
        self.assertEqual(self.b.sync(), {"push": 1})
        self.a.sync()
        self.assertEqual((self.a.read("p1")[0], self.b.read("p1")[0]), (H2, H2))
        # losing records entirely doesn't delete local files either
        self.db.run("DELETE FROM records")
        self.assertEqual(self.b.sync(), {"push": 2})

    def test_reset_vault_and_pair_again(self):
        self.join(self.a); self.join(self.b, self.a)
        self.a.write("p1", H1); self.a.sync(); self.b.sync()
        ta, tb = self.a.vault.id["token"], self.b.vault.id["token"]
        self.db.reset_vault()
        with self.assertRaisesRegex(V.VaultError, "older than"):
            self.a.sync()
        self.a.connect(self.s.url, ta)
        self.a.approve(self.b.connect(self.s.url, tb))
        self.a.write("p2", None)
        self.a.sync(); self.b.sync(); self.a.sync(); self.b.sync()
        self.assertEqual(self.b.read("p1")[0], H1)
        self.assertIsNotNone(self.b.read("p2"))

    def test_bad_requests_and_addresses(self):
        self.join(self.a)
        api = self.a.vault.api
        for m, p, b in (("PUT", "/records/x", {}), ("PUT", "/records/" + "0" * 64, {"base_rev": True}),
                        ("POST", "/enroll", {"public_key": "AAAA"}), ("POST", "/enroll", []),
                        ("POST", "/rotate", {"epoch": 2}), ("PUT", "/records/" + "0" * 64, {"blob": "A" * 70000})):
            with self.assertRaises(V.ApiError) as e:
                api(m, p, b)
            self.assertIn(e.exception.status, (400, 413))
        for url in ("http://rustdesk-sync.example.com", "ftp://localhost", "rustdesk-sync.example.com"):
            with self.assertRaisesRegex(V.VaultError, "https"):
                V.Api(url, "t")
        for pid in ("../x", "a/b", "a\\b", ".hidden", "", "c:x", "a\n"):
            self.assertFalse(V.valid_peer_id(pid), pid)
        for pid in ("123456789", "192.0.2.14", "base64_MTI3LjAuMC4xOjgw"):
            self.assertTrue(V.valid_peer_id(pid), pid)


if __name__ == "__main__":
    unittest.main()

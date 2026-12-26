"""SQLite storage. Secrets (tokens, sessions, setup codes) are kept only as
SHA-256 hashes; they are random and long, so a plain hash is enough."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS passkeys (
  id INTEGER PRIMARY KEY, cred_id BLOB UNIQUE NOT NULL, public_key BLOB NOT NULL,
  sign_count INTEGER NOT NULL, name TEXT NOT NULL, created REAL NOT NULL, last_used REAL);
CREATE TABLE IF NOT EXISTS setup_codes (hash TEXT PRIMARY KEY, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  hash TEXT PRIMARY KEY, passkey_id INTEGER NOT NULL REFERENCES passkeys(id) ON DELETE CASCADE,
  created REAL NOT NULL, last_seen REAL NOT NULL);
-- kind 'recovery' is the offline recovery key: a key holder with no token.
CREATE TABLE IF NOT EXISTS machines (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'pc', name TEXT NOT NULL,
  token_hash TEXT UNIQUE, created REAL NOT NULL, expires REAL, last_used REAL, last_ip TEXT,
  revoked REAL, public_key TEXT, pair_proof TEXT, attest TEXT, enrolled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS envelopes (
  machine_id TEXT NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
  epoch INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY (machine_id, epoch));
CREATE TABLE IF NOT EXISTS records (
  id TEXT PRIMARY KEY, rev INTEGER NOT NULL, epoch INTEGER NOT NULL, blob TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL,
  detail TEXT NOT NULL, ip TEXT);
"""
AUDIT_KEEP = 500  # of each kind, so that many of one (failed sign-ins) can't push out the others


def sha(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class DB:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.c = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON;"
            "PRAGMA secure_delete=ON;" + SCHEMA)

    @contextlib.contextmanager
    def tx(self):
        self.c.execute("BEGIN IMMEDIATE")
        try:
            yield self.c
        except BaseException:
            self.c.execute("ROLLBACK")
            raise
        self.c.execute("COMMIT")

    def one(self, sql, *args):
        return self.c.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.c.execute(sql, args).fetchall()

    def run(self, sql, *args) -> int:
        return self.c.execute(sql, args).rowcount

    def get(self, key, default=None):
        row = self.one("SELECT value FROM meta WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set(self, key, value):
        self.run("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 key, json.dumps(value))

    def next_rev(self) -> int:
        rev = self.get("rev", 0) + 1
        self.set("rev", rev)
        return rev

    def audit(self, actor, event, detail="", ip=None):
        self.run("INSERT INTO audit (at,actor,event,detail,ip) VALUES (?,?,?,?,?)",
                 time.time(), actor, event, detail, ip)
        self.run("DELETE FROM audit WHERE event=? AND id <= (SELECT id FROM audit WHERE event=? "
                 "ORDER BY id DESC LIMIT 1 OFFSET ?)", event, event, AUDIT_KEEP)

    # -- things shared by the web app and the command line ------------------
    def new_setup_code(self, minutes=15) -> str:
        code = secrets.token_urlsafe(24)
        with self.tx():
            self.run("DELETE FROM setup_codes")
            self.run("INSERT INTO setup_codes VALUES (?,?)", sha(code), time.time() + minutes * 60)
            self.audit("server", "setup link created")
        return code

    def reset_vault(self):
        """Forget all records and keys. PCs keep their tokens but must pair again."""
        with self.tx():
            self.run("DELETE FROM records")
            self.run("DELETE FROM envelopes")
            self.run("DELETE FROM machines WHERE kind='recovery'")
            self.run("UPDATE machines SET enrolled=0, attest=NULL, pair_proof=NULL")
            self.run("DELETE FROM meta WHERE key IN ('epoch','rotate','proof_hash')")
            self.audit("server", "vault reset")

#!/usr/bin/env python3
"""rdsync — sync saved RustDesk peer logins across your PCs.

What it syncs
-------------
RustDesk stores each saved peer password as SHA-256(password + remote_salt),
obfuscated with the local machine-id (see rdcore.py). That hash is
machine-neutral and is all RustDesk needs to authenticate. rdsync watches the
local peers/ directory, and for each peer stores a canonical, machine-neutral
record in a shared backend:

    { peer_id, password_hash (hex), fields{portable settings},
      updated_at, origin, deleted }

On every other PC it re-encrypts that hash with *that* machine's id and writes
the peer file. The encrypted blobs never leave each machine; only the hash +
whitelisted settings traverse the backend.

Backends
--------
  file      : one <id>.json per peer in a directory (e.g. a Syncthing/NFS
              folder). No extra deps; used for testing too.

Conflict policy: last-writer-wins by `updated_at`; deletions mirror (a peer
removed on one PC is removed elsewhere), guarded by max_delete_per_cycle.

Commands
--------
  rdsync.py run      [--config FILE]   run the sync daemon (poll loop)
  rdsync.py once     [--config FILE]   one reconcile pass, then exit
  rdsync.py status   [--config FILE]   show local/remote/state summary
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import signal
import sys
import time
import tomllib

import rdcore

RECORD_V = 1


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

_LOGFILE = None  # set from config; when set, log lines are also appended there


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    if _LOGFILE:
        try:
            os.makedirs(os.path.dirname(_LOGFILE), exist_ok=True)
            with open(_LOGFILE, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def _set_logfile(cfg) -> None:
    global _LOGFILE
    _LOGFILE = os.path.expanduser(cfg.log_file) if cfg.log_file else None


def state_home() -> str:
    env = os.environ.get("RDSYNC_HOME")
    if env:
        return env
    osn = platform.system().lower()
    if osn == "darwin":
        return os.path.expanduser("~/Library/Application Support/rdsync")
    if osn == "windows":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "rdsync")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "rdsync")


def atomic_write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def fingerprint(password_hash_hex, fields: dict) -> str:
    payload = json.dumps({"h": password_hash_hex, "f": fields}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

class Config:
    def __init__(self, d: dict):
        self.backend = d.get("backend", "file")
        self.poll_seconds = int(d.get("poll_seconds", 30))
        self.pull_seconds = int(d.get("pull_seconds", 60))
        self.rustdesk_config = d.get("rustdesk_config") or rdcore.rustdesk_config_dir()
        self.sync_fields = tuple(d.get("sync_fields") or rdcore.DEFAULT_SYNC_FIELDS)
        self.sync_settings = bool(d.get("sync_settings", True))
        self.allow_delete = bool(d.get("allow_delete", True))
        self.max_delete_per_cycle = int(d.get("max_delete_per_cycle", 5))
        self.state_dir = d.get("state_dir") or state_home()
        self.log_file = d.get("log_file")  # optional; services without a console
        self.local_id = d.get("local_id")  # advanced override
        self.file = d.get("file", {})           # FileBackend opts

    @classmethod
    def load(cls, path: str | None):
        if path and os.path.exists(path):
            with open(path, "rb") as fh:
                return cls(tomllib.load(fh))
        return cls({})


# ---------------------------------------------------------------------------
# backends
# ---------------------------------------------------------------------------

class FileBackend:
    """Stores one <peer_id>.json per record in a directory."""

    def __init__(self, cfg: Config):
        self.dir = os.path.expanduser(cfg.file.get("dir") or os.path.join(cfg.state_dir, "store"))
        os.makedirs(self.dir, exist_ok=True)

    def list(self) -> dict:
        out = {}
        for fn in os.listdir(self.dir):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(self.dir, fn), encoding="utf-8") as fh:
                    rec = json.load(fh)
                out[rec["peer_id"]] = rec
            except (OSError, ValueError, KeyError):
                continue
        return out

    def put(self, rec: dict) -> None:
        atomic_write(os.path.join(self.dir, f"{rec['peer_id']}.json"),
                     json.dumps(rec, sort_keys=True, indent=2))


def make_backend(cfg: Config):
    if cfg.backend == "file":
        return FileBackend(cfg)
    raise RuntimeError(f"unknown backend: {cfg.backend!r}")


# ---------------------------------------------------------------------------
# sync engine
# ---------------------------------------------------------------------------

class Syncer:
    def __init__(self, cfg: Config, backend, dry_run=False):
        self.cfg = cfg
        self.backend = backend
        self.dry_run = dry_run
        self.sodium = rdcore.load_sodium()
        self.config_dir = os.path.expanduser(cfg.rustdesk_config)
        self.peers_dir = rdcore.peers_dir(self.config_dir)
        self.local_id = cfg.local_id or rdcore.detect_machine_id()
        self.enc_key = rdcore.derive_key(self.local_id)
        self.dec_keys = [self.enc_key]
        pk = rdcore.read_pubkey_fallback(self.config_dir)
        if pk:
            self.dec_keys.append(pk)
        self.fields = cfg.sync_fields if cfg.sync_settings else ()
        self.state_path = os.path.join(cfg.state_dir, "state.json")
        self.state = self._load_state()

    # -- state --------------------------------------------------------------
    def _load_state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def _save_state(self):
        if not self.dry_run:
            atomic_write(self.state_path, json.dumps(self.state, sort_keys=True, indent=2))

    # -- local scan ---------------------------------------------------------
    def scan_local(self) -> dict:
        """Readable local peers. Files that exist but can't be parsed or
        decrypted go in self.unreadable, so they aren't mistaken for deletions
        or for peers without a password."""
        out = {}
        self.unreadable = set()
        if not os.path.isdir(self.peers_dir):
            return out
        for fn in os.listdir(self.peers_dir):
            if not fn.endswith(".toml"):
                continue
            path = os.path.join(self.peers_dir, fn)
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    text = fh.read()
                data = tomllib.loads(text)
                mtime = os.path.getmtime(path)
            except FileNotFoundError:
                continue  # really gone
            except (OSError, ValueError):  # includes TOML and UTF-8 errors
                self.unreadable.add(rdcore.peer_id_from_path(path))
                continue
            pw = data.get("password")
            h = rdcore.decode_password_field(self.sodium, pw, self.dec_keys) if pw else None
            if pw and h is None:
                self.unreadable.add(rdcore.peer_id_from_path(path))
                continue
            fields = rdcore.read_sync_fields(data, self.fields)
            hhex = h.hex() if h else None
            out[rdcore.peer_id_from_path(path)] = {
                "hash": hhex, "fields": fields,
                "fp": fingerprint(hhex, fields), "mtime": mtime,
            }
        return out

    # -- apply remote -> local ---------------------------------------------
    def _write_local(self, peer_id: str, rec: dict):
        path = os.path.join(self.peers_dir, f"{peer_id}.toml")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        else:
            text = rdcore.minimal_peer_toml(peer_id)
        if rec.get("password_hash"):
            nb = rdcore.encode_password_field(
                self.sodium, bytes.fromhex(rec["password_hash"]), self.enc_key)
            text = rdcore.rewrite_password(text, nb)
        for k, v in (rec.get("fields") or {}).items():
            text = rdcore.set_top_level_field(text, k, v)
        if not self.dry_run:
            os.makedirs(self.peers_dir, exist_ok=True)
            atomic_write(path, text)

    def _delete_local(self, peer_id: str):
        path = os.path.join(self.peers_dir, f"{peer_id}.toml")
        if os.path.exists(path) and not self.dry_run:
            os.remove(path)

    def _make_record(self, peer_id, local, ts, deleted=False) -> dict:
        return {
            "v": RECORD_V, "peer_id": peer_id,
            "password_hash": None if deleted else local["hash"],
            "fields": {} if deleted else local["fields"],
            "updated_at": ts, "origin": rdcore.hostname(), "deleted": deleted,
        }

    # -- one reconcile pass -------------------------------------------------
    def reconcile(self) -> dict:
        remote = self.backend.list()
        local = self.scan_local()
        now = time.time()
        counts = {"push": 0, "pull": 0, "delete_local": 0, "tombstone": 0, "skip_delete": 0}

        # guard against mass-delete from a bad tombstone flood
        would_delete = [
            pid for pid, r in remote.items()
            if r.get("deleted") and pid in local
            and r["updated_at"] > self._local_ts(pid, local, now)
        ]
        delete_blocked = (self.cfg.allow_delete
                          and len(would_delete) > self.cfg.max_delete_per_cycle)
        if delete_blocked:
            log(f"WARNING: {len(would_delete)} local deletions requested "
                f"(> max_delete_per_cycle={self.cfg.max_delete_per_cycle}); "
                "skipping deletions this cycle")

        for pid in sorted(self.unreadable):
            log(f"skip {pid}: peer file unreadable or not decryptable on this PC")
        for pid in sorted((set(remote) | set(local)) - self.unreadable):
            r = remote.get(pid)
            l = local.get(pid)
            st = self.state.get(pid, {})

            if l is not None:
                changed = l["fp"] != st.get("fingerprint")
                local_ts = l["mtime"] if changed else st.get("updated_at", l["mtime"])
                local_present, local_deleted = True, False
            elif st and not st.get("deleted"):
                # file vanished since last sync -> local deletion
                local_present, local_deleted, local_ts, changed = False, True, now, True
            else:
                local_present, local_deleted, local_ts, changed = False, False, 0.0, False

            remote_ts = r["updated_at"] if r else -1.0
            remote_deleted = bool(r and r.get("deleted"))

            # choose winner by timestamp (tie -> remote, then origin)
            if r and (not local_present and not local_deleted):
                remote_wins = True
            elif not r:
                remote_wins = False
            else:
                remote_wins = remote_ts >= local_ts

            if remote_wins:
                if not r:
                    continue
                if remote_deleted:
                    if local_present:
                        if not self.cfg.allow_delete or delete_blocked:
                            counts["skip_delete"] += 1
                            continue
                        log(f"pull: delete {pid} (tombstone from {r.get('origin')})")
                        self._delete_local(pid)
                        counts["delete_local"] += 1
                    self.state[pid] = {"updated_at": r["updated_at"],
                                       "fingerprint": None, "deleted": True}
                else:
                    rfp = fingerprint(r.get("password_hash"), r.get("fields") or {})
                    if l is None or l["fp"] != rfp:
                        log(f"pull: write {pid} (from {r.get('origin')})")
                        self._write_local(pid, r)
                        counts["pull"] += 1
                    self.state[pid] = {"updated_at": r["updated_at"],
                                       "fingerprint": rfp, "deleted": False}
            else:
                # local wins
                if local_deleted:
                    if r and remote_deleted:
                        self.state[pid] = {"updated_at": remote_ts, "fingerprint": None, "deleted": True}
                        continue
                    rec = self._make_record(pid, None, local_ts, deleted=True)
                    log(f"push: tombstone {pid}")
                    if not self.dry_run:
                        self.backend.put(rec)
                    counts["tombstone"] += 1
                    self.state[pid] = {"updated_at": local_ts, "fingerprint": None, "deleted": True}
                else:
                    rfp = fingerprint(r.get("password_hash"), r.get("fields") or {}) if r else None
                    if r is None or rfp != l["fp"]:
                        rec = self._make_record(pid, l, local_ts)
                        log(f"push: {pid}")
                        if not self.dry_run:
                            self.backend.put(rec)
                        counts["push"] += 1
                    self.state[pid] = {"updated_at": local_ts, "fingerprint": l["fp"], "deleted": False}

        self._save_state()
        return counts

    def _local_ts(self, pid, local, now):
        l = local.get(pid)
        st = self.state.get(pid, {})
        if l is None:
            return now if (st and not st.get("deleted")) else 0.0
        changed = l["fp"] != st.get("fingerprint")
        return l["mtime"] if changed else st.get("updated_at", l["mtime"])

    # -- signature for cheap change detection -------------------------------
    def local_signature(self):
        return tuple(sorted((pid, v["fp"]) for pid, v in self.scan_local().items()))


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_once(args) -> int:
    cfg = Config.load(args.config)
    _set_logfile(cfg)
    syncer = Syncer(cfg, make_backend(cfg), dry_run=args.dry_run)
    counts = syncer.reconcile()
    log(f"done: {counts}")
    return 0


def cmd_run(args) -> int:
    cfg = Config.load(args.config)
    _set_logfile(cfg)
    syncer = Syncer(cfg, make_backend(cfg))
    stop = {"flag": False}

    def _sig(_s, _f):
        stop["flag"] = True
        log("stopping…")
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    log(f"rdsync running: backend={cfg.backend} peers={syncer.peers_dir} "
        f"poll={cfg.poll_seconds}s pull={cfg.pull_seconds}s")
    last_sig = None
    last_pull = 0.0
    while not stop["flag"]:
        try:
            sig = syncer.local_signature()
            due_pull = (time.time() - last_pull) >= cfg.pull_seconds
            if sig != last_sig or due_pull:
                counts = syncer.reconcile()
                if any(counts.values()):
                    log(f"reconcile: {counts}")
                last_sig = syncer.local_signature()
                last_pull = time.time()
        except Exception as e:  # keep the daemon alive
            log(f"error: {e}")
        for _ in range(cfg.poll_seconds):
            if stop["flag"]:
                break
            time.sleep(1)
    return 0


def cmd_status(args) -> int:
    cfg = Config.load(args.config)
    syncer = Syncer(cfg, make_backend(cfg))
    local = syncer.scan_local()
    remote = syncer.backend.list()
    print(f"backend      : {cfg.backend}")
    print(f"peers dir    : {syncer.peers_dir}")
    print(f"machine-id   : {syncer.local_id}")
    print(f"local peers  : {len(local)}   remote records: {len(remote)}   "
          f"state entries: {len(syncer.state)}")
    print("-" * 64)
    for pid in sorted(set(local) | set(remote)):
        l = "L" if pid in local else "-"
        r = remote.get(pid)
        rmark = ("D" if r and r.get("deleted") else "R") if r else "-"
        print(f"  {l}{rmark}  {pid}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rdsync.py",
                                description="Sync saved RustDesk peer logins across PCs.")
    p.add_argument("--config", "-c", default=os.path.join(state_home(), "rdsync.toml"),
                   help="config TOML (default: %(default)s)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("run", help="run the sync daemon")
    sp.set_defaults(func=cmd_run)
    sp = sub.add_parser("once", help="one reconcile pass then exit")
    sp.add_argument("--dry-run", "-n", action="store_true")
    sp.set_defaults(func=cmd_once)
    sp = sub.add_parser("status", help="show local/remote/state summary")
    sp.set_defaults(func=cmd_status)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

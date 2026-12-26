#!/usr/bin/env python3
"""rustdesk-sync — sync saved RustDesk peers across your PCs.

Every peer syncs, with or without a saved password. RustDesk stores a saved
password as SHA-256(password + remote_salt), obfuscated with the local
machine-id (see rdcore.py). rustdesk-sync turns each peer into a machine-neutral
record and shares it through a backend; every other PC re-obfuscates the hash
with its own machine-id and writes its own peer file.

Backends
--------
  server : a self-hosted rustdesk-sync server. Records are encrypted on this PC
           before upload; the server never has the key (see rdvault.py).
  file   : one JSON file per peer in a directory you share some other way.
           NOT encrypted: the hashes in it can be used to log in.

Merging: each record has a version. A PC only overrides what it has already
seen, so clocks matter only when two PCs changed the same peer at once: then
the newer edit wins, and an edit beats a deletion.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import signal
import subprocess
import sys
import time
import tomllib

# In a source checkout, the shared modules are in ../lib. Installed, they are
# next to this file or inside the program.
_lib = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")
if os.path.exists(os.path.join(_lib, "rdcore.py")):
    sys.path.insert(1, _lib)

import rdcontrol
import rdcore
import rdservice
import rdvault
from rdcontrol import atomic_write

VERSION = "0.4.4"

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
    path = cfg.log_file
    if not path and sys.stdout is None:  # Windows background process
        path = os.path.join(cfg.state_dir, "rustdesk-sync.log")
    _LOGFILE = os.path.abspath(os.path.expanduser(path)) if path else None
    if _LOGFILE and os.path.exists(_LOGFILE) and os.path.getsize(_LOGFILE) > 1_000_000:
        os.replace(_LOGFILE, _LOGFILE + ".1")


def state_home() -> str:
    env = os.environ.get("RUSTDESK_SYNC_HOME")
    if env:
        return env
    osn = platform.system().lower()
    if osn == "darwin":
        return os.path.expanduser("~/Library/Application Support/rustdesk-sync")
    if osn == "windows":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "rustdesk-sync")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "rustdesk-sync")


def fingerprint(password_hash_hex, fields: dict) -> str:
    payload = json.dumps({"h": password_hash_hex, "f": fields}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def record_fingerprint(rec: dict):
    if rec.get("deleted"):
        return None
    return fingerprint(rec.get("password_hash"), rec.get("fields") or {})


USED_SLACK = 60  # seconds; RustDesk may write a peer's file often while connected


def last_used(rec: dict) -> float:
    """The time a peer file made from this record should have. RustDesk writes
    the file on each connection, and lists the most recent ones first."""
    return min(max(rec["updated_at"], rec.get("used_at") or 0), time.time())


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

class Config:
    def __init__(self, d: dict):
        self.backend = d.get("backend", "server")
        self.poll_seconds = int(d.get("poll_seconds", 30))
        self.pull_seconds = int(d.get("pull_seconds", 60))
        self.rustdesk_config = d.get("rustdesk_config") or rdcore.rustdesk_config_dir()
        self.sync_fields = tuple(d.get("sync_fields") or rdcore.DEFAULT_SYNC_FIELDS)
        self.sync_settings = bool(d.get("sync_settings", True))
        self.allow_delete = bool(d.get("allow_delete", True))
        self.max_delete_per_cycle = int(d.get("max_delete_per_cycle", 5))
        self.state_dir = os.path.expanduser(d.get("state_dir") or state_home())
        self.log_file = d.get("log_file")  # optional; services without a console
        self.tray = bool(d.get("tray", True))
        self.local_id = d.get("local_id")  # advanced override
        self.file = d.get("file", {})
        self.server = d.get("server", {})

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

    def unusable(self, _peer_id: str) -> bool:
        return False

    def put(self, rec: dict) -> None:
        atomic_write(os.path.join(self.dir, f"{rec['peer_id']}.json"),
                     json.dumps(rec, sort_keys=True, indent=2))


def make_backend(cfg: Config):
    if cfg.backend == "server":
        return rdvault.ServerBackend(cfg.state_dir, log=log, ca_file=cfg.server.get("ca_file"),
                                     keychain=bool(cfg.server.get("keychain", True)))
    if cfg.backend == "file":
        return FileBackend(cfg)
    raise RuntimeError(f"unknown backend: {cfg.backend!r}")


# ---------------------------------------------------------------------------
# sync engine
# ---------------------------------------------------------------------------

class Syncer:
    def __init__(self, cfg: Config, backend, dry_run=False, allow_deletes=False):
        self.cfg = cfg
        self.allow_deletes = allow_deletes  # True, or the peer ids that may be deleted
        self.held = []  # deletions held back by the last pass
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
        self.state = {}  # read again for each pass

    # -- state --------------------------------------------------------------
    def _load_state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (FileNotFoundError, ValueError):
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
            local = self._describe(data)
            if local is None:
                self.unreadable.add(rdcore.peer_id_from_path(path))
                continue
            local["mtime"] = mtime
            out[rdcore.peer_id_from_path(path)] = local
        return out

    def _describe(self, data: dict):
        """Machine-neutral view of a parsed peer file; None if the saved
        password can't be decrypted on this PC."""
        pw = data.get("password")
        h = rdcore.decode_password_field(self.sodium, pw, self.dec_keys) if pw else None
        if pw and h is None:
            return None
        fields = rdcore.read_sync_fields(data, self.fields)
        hhex = h.hex() if h else None
        return {"hash": hhex, "fields": fields, "info": rdcore.read_info(data),
                "fp": fingerprint(hhex, fields)}

    # -- apply remote -> local ---------------------------------------------
    def _write_local(self, peer_id: str, rec: dict, used: float = 0) -> str:
        """Write a record as this PC's peer file; returns its fingerprint.
        used: the current file's time, if there is one."""
        path = os.path.join(self.peers_dir, f"{peer_id}.toml")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except FileNotFoundError:
            text = rdcore.minimal_peer_toml(rec.get("info"))
        h = rec.get("password_hash")
        text = rdcore.rewrite_password(text, rdcore.encode_password_field(
            self.sodium, bytes.fromhex(h), self.enc_key) if h else [])
        for k, v in (rec.get("fields") or {}).items():
            if k in self.fields:  # never let a record set anything else
                text = rdcore.set_top_level_field(text, k, v)
        written = self._describe(tomllib.loads(text))  # also proves it parses
        if not self.dry_run:
            atomic_write(path, text, mtime=max(last_used(rec), min(used, time.time())))
        return written["fp"]

    def _set_time(self, peer_id: str, l: dict, when: float):
        """Another PC used this peer more recently."""
        path = os.path.join(self.peers_dir, f"{peer_id}.toml")
        try:
            if when > l["mtime"] + 1 and os.path.getmtime(path) == l["mtime"] and not self.dry_run:
                os.utime(path, (when, when))
        except OSError as e:  # only the order of the list
            log(f"can't set the date of {peer_id}: {e}")

    def _delete_local(self, peer_id: str):
        path = os.path.join(self.peers_dir, f"{peer_id}.toml")
        if os.path.exists(path) and not self.dry_run:
            os.remove(path)

    # -- deciding -----------------------------------------------------------
    def _decide(self, l, r, st) -> str:
        """'push', 'pull', 'adopt' (already equal), 'used' (only its date is
        newer here) or 'none' for one peer.
        l: local file, r: remote record, st: what this PC last synced."""
        gone = l is None
        local_changed = bool(st and not st["deleted"]) if gone else (
            not st or st["deleted"] or l["fp"] != st["fingerprint"])
        if r is None:
            return "none" if gone else "push"
        r_gone = bool(r.get("deleted"))
        if st and r["ver"] < st["ver"]:
            return "push"  # server is behind us, e.g. restored from a backup
        r_fp = record_fingerprint(r)
        if st and r_fp == st["remote_fp"]:  # at most used on another PC, which is no edit
            if local_changed:
                return "push"
            if not gone and l["mtime"] > max(st["mtime"], last_used(r)) + USED_SLACK:
                return "used"
            return "none" if r["ver"] == st["ver"] else "adopt"
        if (gone and r_gone) or (not gone and not r_gone and l["fp"] == r_fp):
            return "adopt"
        if not local_changed:
            return "pull"
        # Both sides changed.
        if st and gone != r_gone:
            return "pull" if gone else "push"      # an edit beats a deletion
        if not st and not r_gone:
            # First sync of a peer both sides already had: never let the side
            # without a saved password erase the other's.
            if bool(l["hash"]) != bool(r.get("password_hash")):
                return "push" if l["hash"] else "pull"
        return "pull" if r["updated_at"] >= l["mtime"] else "push"

    # -- one reconcile pass -------------------------------------------------
    def reconcile(self) -> dict:
        """One pass. Only one process at a time, each starting from what the
        last one saved: with an old state, a deleted peer could come back."""
        if self.dry_run:
            return self._reconcile()
        lock = rdcontrol.Control(self.cfg.state_dir).acquire("sync", wait=60)
        if not lock:
            raise RuntimeError("another sync is still running on this PC")
        with lock:
            return self._reconcile()

    def _reconcile(self) -> dict:
        self.state = self._load_state()
        remote = self.backend.list()
        if not os.path.isdir(self.peers_dir) and any(
                not st["deleted"] for st in self.state.values()):
            raise RuntimeError(f"{self.peers_dir} is missing; not treating that as "
                               "deleting every peer")
        local = self.scan_local()
        for pid in sorted(self.unreadable):
            log(f"skip {pid}: peer file unreadable or not decryptable on this PC")
        for pid, st in self.state.items():
            # Synced by a version before 0.4.2: its date may only be that of the
            # sync, so just later ones count as use.
            st.setdefault("mtime", local[pid]["mtime"] if pid in local else 0)
        plan = {}
        for pid in sorted((set(remote) | set(local) | set(self.state)) - self.unreadable):
            if self.backend.unusable(pid):
                continue
            action = self._decide(local.get(pid), remote.get(pid), self.state.get(pid))
            if action == "push" and pid not in local:
                action = "tombstone"
            elif action == "pull" and remote[pid].get("deleted"):
                action = "delete_local"
            plan[pid] = action

        counts = {"push": 0, "pull": 0, "delete_local": 0, "tombstone": 0, "skip_delete": 0}
        blocked = set()
        self.held = []
        for kind in ("delete_local", "tombstone"):
            which = [pid for pid, a in plan.items() if a == kind]
            n = len(which)
            allowed = self.allow_deletes is True or (
                self.allow_deletes and set(which) <= set(self.allow_deletes))
            if not self.cfg.allow_delete:
                blocked.add(kind)
            elif n > self.cfg.max_delete_per_cycle and not allowed:
                blocked.add(kind)
                self.held += [{"peer": pid, "here": kind == "delete_local"} for pid in which]
                where = "on this PC" if kind == "delete_local" else "on your other PCs"
                log(f"WARNING: holding back {n} deletions {where} (limit "
                    f"{self.cfg.max_delete_per_cycle}); if intended, run `once --allow-deletes`")
        try:
            for pid, action in plan.items():
                if action in blocked:
                    counts["skip_delete"] += 1
                elif action != "none":
                    self._apply(pid, action, local.get(pid), remote.get(pid), counts)
        finally:
            self._save_state()  # keep what succeeded even if a later step failed
        return counts

    def _apply(self, pid, action, l, r, counts):
        st = self.state.get(pid)
        if action in ("push", "tombstone", "used"):
            deleted = action == "tombstone"
            rec = {**r, "ver": r["ver"] + 1, "used_at": min(l["mtime"], time.time())} if action == "used" else {
                "v": RECORD_V, "peer_id": pid, "deleted": deleted,
                "ver": max(r["ver"] if r else 0, st["ver"] if st else 0) + 1,
                "updated_at": time.time() if deleted else l["mtime"],
                "origin": rdcore.hostname(), "password_hash": None, "fields": {}, "info": {},
            }
            if action == "push":
                keep = {} if not r else {k: v for k, v in (r.get("fields") or {}).items()
                                         if k not in self.fields}
                info = l["info"]
                if not info["platform"] and r and r.get("info"):
                    info = r["info"]
                rec.update(password_hash=l["hash"], fields={**keep, **l["fields"]}, info=info,
                           used_at=last_used(r) if r and not r.get("deleted") else 0)
            log(f"push: {'delete ' if deleted else ''}{pid}{' was used' if action == 'used' else ''}")
            if not self.dry_run:
                try:
                    self.backend.put(rec)
                except rdvault.Conflict:
                    log(f"{pid} was changed by another PC just now; will merge next cycle")
                    return
            fp = None if deleted else l["fp"]
            mtime = 0 if deleted else l["mtime"]
            if not deleted:
                self._set_time(pid, l, last_used(rec))
        else:
            rec, deleted = r, bool(r.get("deleted"))
            if action == "delete_local":
                log(f"pull: delete {pid} (deleted on {r.get('origin')})")
                self._delete_local(pid)
                fp = None
            elif action == "pull":
                if l is None and not (r.get("info") or {}).get("platform"):
                    log(f"skip {pid}: no platform recorded yet, RustDesk would discard it")
                    return
                log(f"pull: write {pid} (from {r.get('origin')})")
                fp = self._write_local(pid, r, l["mtime"] if l else 0)
            else:  # adopt
                fp = None if deleted else l["fp"]
                if l and not deleted:
                    self._set_time(pid, l, last_used(r))
            # A use on this PC that isn't shared yet still counts next time.
            mtime = 0 if deleted else st["mtime"] if st and l else l["mtime"] if l else last_used(r)
        if action in counts:
            counts[action] += 1
        self.state[pid] = {"ver": rec["ver"], "deleted": deleted, "fingerprint": fp,
                           "remote_fp": record_fingerprint(rec), "mtime": mtime}

    # -- signature for cheap change detection -------------------------------
    def local_signature(self):
        return tuple(sorted((pid, v["fp"]) for pid, v in self.scan_local().items()))


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_once(args) -> int:
    cfg = Config.load(args.config)
    _set_logfile(cfg)
    syncer = Syncer(cfg, make_backend(cfg), dry_run=args.dry_run,
                    allow_deletes=args.allow_deletes)
    syncer.backend.auto_rotate = not args.dry_run
    counts = syncer.reconcile()
    log(f"done: {counts}")
    return 0


UPDATED = 3  # an exit code the service managers treat as "start me again"


def _program_stamp():
    """Changes when an update replaces the program; None if it's gone."""
    return _file_stamp(sys.executable if getattr(sys, "frozen", False) else __file__)


def _file_stamp(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


class Daemon:
    """The background service: syncs, says how it's going, takes requests."""

    def __init__(self, args):
        self.args, self.stopping = args, False
        self.load()
        self.ctl = rdcontrol.Control(self.cfg.state_dir)
        self.synced = self.ctl.status()["synced"]
        self.said = None

    def _settings_stamp(self):
        return _file_stamp(self.args.config), _file_stamp(
            os.path.join(self.cfg.state_dir, "identity.json"))

    def load(self):
        self.cfg = Config.load(self.args.config)
        self.stamp = self._settings_stamp()
        self.syncer = Syncer(self.cfg, make_backend(self.cfg))
        self.last_sig, self.last_pull = None, 0.0

    def say(self, state, message="", peers=None):
        """Tell the tray icon and the window; log problems once, not every time."""
        if message and message != self.said:
            log(f"error: {message}")
        self.said = message
        self.ctl.write_status(state=state, message=message, synced=self.synced,
                              peers=self.peers if peers is None else peers,
                              pending=getattr(self.syncer.backend, "pending", []),
                              held=self.syncer.held)

    @property
    def peers(self):
        try:
            return sum(f.endswith(".toml") for f in os.listdir(self.syncer.peers_dir))
        except OSError:
            return 0

    def sync(self, request=None):
        try:
            sig = self.syncer.local_signature()
            due = time.time() - self.last_pull >= self.cfg.pull_seconds
            if sig == self.last_sig and not due and request is None:
                return
            self.syncer.allow_deletes = (request or {}).get("allow_deletes") or False
            counts = self.syncer.reconcile()
            if any(counts.values()):
                log(f"reconcile: {counts}")
            self.last_sig = self.syncer.local_signature()
            self.last_pull = self.synced = time.time()
            self.say("ok")
        except rdvault.NotConnected as e:
            self.say("disconnected", str(e))
        except rdvault.NotApproved as e:
            self.say("waiting", str(e))
        except Exception as e:  # keep the daemon alive
            self.say("error", str(e))

    def run(self) -> int:
        tray = _TrayProcess(self.args) if self.args.tray else None
        program = seen = _program_stamp()
        next_check, paused = 0.0, None
        try:
            while not self.stopping:
                due = time.monotonic() >= next_check
                if due:
                    now = _program_stamp()
                    if now != program and now == seen:  # changed, and no longer changing
                        log("the program was " + ("updated; restarting" if now else "removed; stopping"))
                        return UPDATED if now else 0
                    seen = now
                if self._settings_stamp() != self.stamp:
                    due = True
                    try:
                        self.load()
                        log("settings changed")
                    except Exception as e:  # e.g. half-edited; keep the old ones
                        self.stamp = self._settings_stamp()
                        self.say("error", f"can't use the changed settings: {e}")
                request = self.ctl.take_request()
                if self.ctl.paused != paused:
                    paused, due = self.ctl.paused, True
                    if paused:
                        self.say("paused")
                if not paused and (due or request is not None):
                    self.sync(request)
                if due:
                    next_check = time.monotonic() + self.cfg.poll_seconds
                if tray:
                    tray.check(self.cfg.tray)
                time.sleep(0.5)
        finally:
            if tray:
                tray.stop()
        return 0


class _TrayProcess:
    """Keeps the tray icon running beside the service, but doesn't insist."""

    def __init__(self, args):
        self.cmd = rdservice.program(_custom_config(args), "tray", "--parent", str(os.getpid()))
        self.p, self.tries, self.started = None, 0, 0.0

    def check(self, wanted):
        if not wanted:
            self.stop()
            self.tries = 0
        elif self.p is None or self.p.poll() not in (None, 0):
            if self.tries < 3 and time.monotonic() - self.started > 10 * bool(self.tries):
                self.tries, self.started = self.tries + 1, time.monotonic()
                try:
                    self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError as e:
                    log(f"no tray icon: {e}")
            elif self.tries == 3 and self.p and time.monotonic() - self.started > 10:
                self.tries += 1
                log("the tray icon keeps failing; carrying on without it")

    def stop(self):
        if self.p and self.p.poll() is None:
            self.p.terminate()
        self.p = None


def cmd_run(args) -> int:
    cfg = Config.load(args.config)
    _set_logfile(cfg)
    lock = rdcontrol.Control(cfg.state_dir).acquire("service", wait=15)
    if not lock:
        raise RuntimeError("rustdesk-sync is already running in the background")
    daemon = Daemon(args)

    def _sig(_s, _f):
        daemon.stopping = True
        log("stopping…")
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    log(f"rustdesk-sync running: backend={cfg.backend} peers={daemon.syncer.peers_dir} "
        f"poll={cfg.poll_seconds}s pull={cfg.pull_seconds}s")
    return daemon.run()


def cmd_status(args) -> int:
    cfg = Config.load(args.config)
    syncer = Syncer(cfg, make_backend(cfg))
    local = syncer.scan_local()
    remote = syncer.backend.list()
    print(f"backend      : {cfg.backend}")
    print(f"peers dir    : {syncer.peers_dir}")
    print(f"machine-id   : {syncer.local_id}")
    print(f"local peers  : {len(local)}   remote records: {len(remote)}   "
          f"state entries: {len(syncer._load_state())}")
    print("L = on this PC, R = synced, D = deleted; * = no saved password")
    print("-" * 64)
    for pid in sorted(set(local) | set(remote)):
        l = "L" if pid in local else "-"
        r = remote.get(pid)
        rmark = ("D" if r and r.get("deleted") else "R") if r else "-"
        saved = local[pid]["hash"] if pid in local else r and r.get("password_hash")
        host = (local.get(pid) or r or {}).get("info", {}).get("hostname", "")
        print(f"  {l}{rmark}{' ' if saved or rmark == 'D' else '*'} {pid:<22} {host}")
    return 0


def cmd_connect(args) -> int:
    cfg = Config.load(args.config)
    token = os.environ.get("RUSTDESK_SYNC_TOKEN")
    if not token:
        import getpass
        token = getpass.getpass("Machine token from the dashboard: ")
    return rdvault.connect(_vault(cfg), args.server, token.strip(), wait=not args.no_wait)


def _vault(cfg):
    if cfg.backend != "server":
        raise RuntimeError('this command needs backend = "server" in the config')
    return make_backend(cfg)


def _custom_config(args):
    """The config path, if it isn't where we'd look anyway."""
    default = os.path.join(state_home(), "rustdesk-sync.toml")
    return args.config if os.path.abspath(args.config) != os.path.abspath(default) else None


def _install_service(args):
    print("installed and started;", rdservice.install(_custom_config(args)))


def cmd_setup(args) -> int:
    """Everything a new PC needs, one question at a time."""
    cfg = Config.load(args.config)
    be = _vault(cfg)
    try:
        server = be.id and be.id["server"]
    except rdvault.KeyMissing:
        server = None
    print("rustdesk-sync setup\n")
    if server:
        print(f"This PC is already connected to {server}.")
    else:
        print("Create a machine token for this PC in your server's dashboard first.\n")
        server = input("Server address: ").strip()
        args.server = server if "://" in server else "https://" + server
        args.no_wait = False
        cmd_connect(args)
        be = _vault(cfg)
    print("\nWhat a sync would do now (nothing is changed yet):")
    be.auto_rotate = False
    counts = Syncer(cfg, be, dry_run=True).reconcile()
    if not any(counts.values()):
        print("nothing; everything is in sync")
    if input("\nSync in the background from now on? [Y/n] ").strip().lower() in ("", "y", "yes"):
        _install_service(args)
    else:
        print(f"OK. To turn it on later: {rdcore.command()} service install")
    return 0


def _opened_as_app() -> bool:
    """Started by a double click rather than from a terminal."""
    if not getattr(sys, "frozen", False) or len(sys.argv) != 1:
        return False
    if platform.system() == "Windows":  # the program without a console
        return os.path.basename(sys.executable).lower() == "rustdesk-syncw.exe"
    return not (sys.stdin and sys.stdin.isatty())


def cmd_gui(args) -> int:
    try:
        import rdwindow
    except ImportError as e:
        raise RuntimeError(f"the window needs Tk for Python ({e}); on Fedora: "
                           "python3-tkinter, on Debian and Ubuntu: python3-tk") from None
    return rdwindow.run(sys.modules[__name__], args)


def cmd_tray(args) -> int:
    import rdtray
    return rdtray.run(sys.modules[__name__], args)


def cmd_service(args) -> int:
    if args.action == "install":
        _install_service(args)
    elif args.action == "uninstall":
        rdservice.remove()
        print("removed")
    else:
        print(rdservice.status())
    return 0


def cmd_vault(args) -> int:
    return args.action(_vault(Config.load(args.config)), args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rustdesk-sync",
                                description="Sync saved RustDesk peer logins across PCs.")
    p.add_argument("--config", "-c", default=os.path.join(state_home(), "rustdesk-sync.toml"),
                   help="config TOML (default: %(default)s)")
    p.add_argument("--version", action="version", version=f"rustdesk-sync {VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("setup", help="connect this PC, step by step")
    sp.set_defaults(func=cmd_setup)
    sp = sub.add_parser("service", help="run in the background, starting at login")
    sp.add_argument("action", choices=("install", "uninstall", "status"))
    sp.set_defaults(func=cmd_service)
    sp = sub.add_parser("gui", help="open the window")
    sp.add_argument("--page", choices=("status", "approve", "settings"), default="status")
    sp.set_defaults(func=cmd_gui)
    sp = sub.add_parser("tray", help="show the tray icon (the service does this for you)")
    sp.add_argument("--parent", type=int, help="quit when this process does")
    sp.set_defaults(func=cmd_tray)
    sp = sub.add_parser("run", help="run the sync daemon")
    sp.add_argument("--tray", action="store_true", help="with the tray icon")
    sp.set_defaults(func=cmd_run)
    sp = sub.add_parser("once", help="one reconcile pass then exit")
    sp.add_argument("--dry-run", "-n", action="store_true")
    sp.add_argument("--allow-deletes", action="store_true",
                    help="ignore max_delete_per_cycle for this pass")
    sp.set_defaults(func=cmd_once)
    sp = sub.add_parser("status", help="show local/remote/state summary")
    sp.set_defaults(func=cmd_status)
    sp = sub.add_parser("connect", help="connect this PC to a rustdesk-sync server")
    sp.add_argument("server", help="server address, e.g. https://rustdesk-sync.example.com")
    sp.add_argument("--no-wait", action="store_true", help="don't wait to be approved")
    sp.set_defaults(func=cmd_connect)
    sp = sub.add_parser("approve", help="let a new PC in, using the code it shows")
    sp.add_argument("code", nargs="?", help="pairing code (prompted for if omitted)")
    sp.set_defaults(func=cmd_vault, action=rdvault.cmd_approve)
    sp = sub.add_parser("recovery-key", help="create (or replace) the offline recovery key")
    sp.set_defaults(func=cmd_vault, action=rdvault.cmd_recovery_key)
    sp = sub.add_parser("recover", help="use the recovery key to let this PC in")
    sp.set_defaults(func=cmd_vault, action=rdvault.cmd_recover)
    sp = sub.add_parser("rotate-key", help="re-encrypt everything under a new key now")
    sp.set_defaults(func=cmd_vault, action=rdvault.cmd_rotate)
    return p


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # None without a console
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if argv is None and _opened_as_app():
        argv = ["gui"]
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print()
        return 130
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

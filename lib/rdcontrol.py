"""rdcontrol — how the background service, the tray icon and the window talk.

They are separate processes, so that a problem in one can't stop syncing. They
share small files in the config folder, which only you can write to:

  status.json   what the service is doing (peer ids, but never logins)
  request.json  one-off requests to it: sync now, allow these deletions
  paused        exists while syncing is paused
  *.lock        locked while the service, tray or window is running
  *.show        written to bring an open window to the front, on a given page
"""

from __future__ import annotations

import json
import os
import re
import time
import tomllib


def atomic_write(path: str, text: str, mtime: float | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if mtime is not None:
        os.utime(tmp, (mtime, mtime))
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: someone is reading it right now
            if attempt == 19:
                raise
            time.sleep(0.05)


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _lock(fh) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class Control:
    def __init__(self, folder: str):
        self.folder = folder

    def path(self, name: str) -> str:
        return os.path.join(self.folder, name)

    # -- who is running -----------------------------------------------------
    def acquire(self, name: str, wait: float = 0):
        """Claim to be the service, tray or window. Returns a file to keep for
        as long as that's true, or None if another process already is."""
        os.makedirs(self.folder, exist_ok=True)
        fh = open(self.path(name + ".lock"), "a+b")
        end = time.monotonic() + wait
        while not _lock(fh):
            if time.monotonic() >= end:
                fh.close()
                return None
            time.sleep(0.1)
        return fh

    def running(self, name: str) -> bool:
        if not os.path.exists(self.path(name + ".lock")):
            return False
        fh = self.acquire(name)
        if fh:
            fh.close()
        return fh is None

    # -- service -> others --------------------------------------------------
    def write_status(self, **status):
        atomic_write(self.path("status.json"), json.dumps(status))

    def status(self) -> dict:
        """The service's own words, or state 'stopped' if it isn't running."""
        d = _read(self.path("status.json"))
        if not self.running("service"):
            d["state"] = "stopped"
        return {"state": "starting", "message": "", "synced": None, "peers": 0,
                "pending": [], "held": [], **d}

    # -- others -> service --------------------------------------------------
    def request(self, **what):
        atomic_write(self.path("request.json"), json.dumps(what))

    def take_request(self) -> dict | None:
        d = _read(self.path("request.json"))
        if not d:
            return None
        os.remove(self.path("request.json"))
        return d

    @property
    def paused(self) -> bool:
        return os.path.exists(self.path("paused"))

    @paused.setter
    def paused(self, on: bool):
        if on:
            atomic_write(self.path("paused"), "")
        elif self.paused:
            os.remove(self.path("paused"))

    # -- the one window -----------------------------------------------------
    def show(self, page: str):
        atomic_write(self.path("window.show"), json.dumps({"page": page}))

    def take_show(self) -> str | None:
        d = _read(self.path("window.show"))
        if not d:
            return None
        os.remove(self.path("window.show"))
        return str(d.get("page") or "")


# ---------------------------------------------------------------------------
# settings file
# ---------------------------------------------------------------------------

def _toml(v) -> str:
    return ("true" if v else "false") if isinstance(v, bool) else str(int(v))


def set_config(path: str, values: dict) -> None:
    """Change true/false and whole-number settings in the config file, leaving
    everything else in it as it is. A name like 'server.keychain' is in a section."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        lines = []
    for name, value in values.items():
        section, _, key = name.rpartition(".")
        start = 0
        if section:
            heads = [i for i, l in enumerate(lines)
                     if re.match(rf"\s*\[\s*{re.escape(section)}\s*\]", l)]
            if not heads:
                lines += [""] * bool(lines) + [f"[{section}]"]
                heads = [len(lines) - 1]
            start = heads[0] + 1
        end = next((i for i in range(start, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
        for i in range(start, end):
            m = re.match(rf"(\s*{re.escape(key)}\s*=\s*)[^#]*?(\s*#.*)?$", lines[i])
            if m:
                lines[i] = m.group(1) + _toml(value) + (m.group(2) or "")
                break
        else:
            while end > start and not lines[end - 1].strip():
                end -= 1
            lines.insert(end, f"{key} = {_toml(value)}")
    text = "\n".join(lines) + "\n"
    now = tomllib.loads(text)  # never leave a broken file behind
    for name, value in values.items():
        section, _, key = name.rpartition(".")
        if (now.get(section, {}) if section else now).get(key) != value:
            raise ValueError(f"couldn't change {name} in {path}")
    atomic_write(path, text)


# ---------------------------------------------------------------------------
# wording shared by the tray icon and the window
# ---------------------------------------------------------------------------

def describe(st: dict) -> str:
    peers = f"{st['peers']} peer" + "s" * (st["peers"] != 1)
    return {"ok": f"Up to date, {peers}", "paused": "Paused", "starting": "Starting…",
            "stopped": "Background sync is off", "disconnected": "This PC isn't connected yet",
            "waiting": "Waiting for another PC to approve this one",
            "error": st["message"] or "Something went wrong"}.get(st["state"], st["state"])


def ago(then: float | None) -> str:
    if not then:
        return "never"
    s = max(0, time.time() - then)
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            n = int(s // size)
            return f"{n} {name}{'s' * (n != 1)} ago"
    return "just now"

import contextlib
import io
import os
import secrets
import sys
import threading
import time
import tomllib
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("client", "lib", "server")]
import rdcore  # noqa: E402
import rustdesk_sync  # noqa: E402
import rdkeychain  # noqa: E402
import rdvault  # noqa: E402

# Tests in this process never touch the real keychain.
KEYCHAIN, real_keychain_delete = {}, rdkeychain.delete
rdkeychain.get, rdkeychain.set = KEYCHAIN.get, KEYCHAIN.__setitem__
rdkeychain.delete = lambda name: KEYCHAIN.pop(name, None)

SODIUM = rdcore.load_sodium()
WIN = {"username": "me", "hostname": "box", "platform": "Windows"}


class PC:
    """A simulated computer: its own machine-id, peers folder and state."""

    def __init__(self, root, name, **cfg):
        self.name, self.dir = name, os.path.join(root, name)
        self.mid = secrets.token_hex(16)
        self.peers = os.path.join(self.dir, "rd", "peers")
        os.makedirs(self.peers)
        self.cfg = rustdesk_sync.Config({
            "rustdesk_config": os.path.join(self.dir, "rd"), "local_id": self.mid,
            "state_dir": os.path.join(self.dir, "state"), **cfg})

    def path(self, pid):
        return os.path.join(self.peers, pid + ".toml")

    def write(self, pid, pw=None, age=0, info=WIN, **fields):
        """Create or edit a peer the way RustDesk would. pw: bytes, or None."""
        text = rdcore.minimal_peer_toml(info)
        text = rdcore.rewrite_password(text, rdcore.encode_password_field(
            SODIUM, pw, rdcore.derive_key(self.mid)) if pw else [])
        for k, v in fields.items():
            text = rdcore.set_top_level_field(text, k, v)
        with open(self.path(pid), "w") as fh:
            fh.write(text)
        t = time.time() - age
        os.utime(self.path(pid), (t, t))

    def read(self, pid):
        """(password hash or None, parsed file), or None if there's no file."""
        try:
            with open(self.path(pid), "rb") as fh:
                d = tomllib.load(fh)
        except FileNotFoundError:
            return None
        h = rdcore.decode_password_field(SODIUM, d["password"], [rdcore.derive_key(self.mid)]) \
            if d["password"] else None
        return h, d

    def delete(self, *pids):
        for pid in pids:
            os.remove(self.path(pid))

    def sync(self, **kw):
        with quiet() as out:
            c = rustdesk_sync.Syncer(self.cfg, rustdesk_sync.make_backend(self.cfg), **kw).reconcile()
        self.out = out.getvalue()
        return {k: v for k, v in c.items() if v}

    # server backend only
    @property
    def vault(self):
        return rdvault.ServerBackend(self.cfg.state_dir, log=lambda m: None,
                                     keychain=self.cfg.server.get("keychain", True))

    def run(self, fn, *args, **kw):
        with quiet() as out:
            fn(*args, **kw)
        return out.getvalue()

    def connect(self, url, token):
        out = self.run(rdvault.connect, self.vault, url, token, wait=False)
        return next((w.split()[-1] for w in out.splitlines() if "approve " in w), None)

    def approve(self, code):
        return self.run(rdvault.cmd_approve, self.vault, SimpleNamespace(code=code))


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


class LiveServer:
    def __init__(self, path):
        import uvicorn
        from rustdesk_sync_server.app import create_app
        from rustdesk_sync_server.db import DB
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        socks = [sock]
        try:  # Windows tries ::1 first, and takes two seconds to give up on it
            six = socket.socket(socket.AF_INET6)
            six.bind(("::1", port))
            socks.append(six)
        except OSError:
            pass
        self.url = f"http://localhost:{port}"
        self.db = DB(path)
        self.app = create_app(self.db, self.url)
        self.uv = uvicorn.Server(uvicorn.Config(self.app, log_level="error"))
        self.thread = threading.Thread(target=self.uv.run, kwargs={"sockets": socks}, daemon=True)
        self.thread.start()
        while not self.uv.started:
            time.sleep(0.01)

    def stop(self):
        self.uv.should_exit = True
        self.thread.join()
        self.db.c.close()

    def token(self, name, expires=None):
        from rustdesk_sync_server.db import sha
        t = "rds_" + secrets.token_urlsafe(32)
        self.db.run("INSERT INTO machines (id,name,token_hash,created,expires) VALUES (?,?,?,?,?)",
                    secrets.token_hex(16), name, sha(t), time.time(), expires)
        return t

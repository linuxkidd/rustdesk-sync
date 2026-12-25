"""Check a built program on the OS it was built for.

    python tests/smoke_build.py [--service]

--service also installs and removes the real background service; it is meant
for throwaway build machines.
"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile

from helpers import PC, LiveServer, rdcore, real_keychain_delete

root = tempfile.mkdtemp()
with zipfile.ZipFile(glob.glob(os.path.join(os.path.dirname(__file__), "..", "dist", "*.zip"))[0]) as z:
    z.extractall(root)
exe = glob.glob(os.path.join(root, "rustdesk-sync-*", "rustdesk-sync.exe" if os.name == "nt" else "rustdesk-sync"))[0]
os.chmod(exe, 0o755)


def run(*args, ok=True, **env):
    p = subprocess.run([exe, *args], capture_output=True, text=True, timeout=120, env={**os.environ, **env})
    print("$ rustdesk-sync", *args, "\n" + p.stdout + p.stderr)
    assert not ok or p.returncode == 0, p.returncode
    return p.stdout + p.stderr


def config(pc, detect):
    """detect: let the program find this machine's real id, and match it."""
    path = os.path.join(pc.dir, "rustdesk-sync.toml")
    if detect:
        pc.mid = rdcore.detect_machine_id()
    with open(path, "w") as fh:
        fh.write(f"backend='file'\nrustdesk_config='{pc.cfg.rustdesk_config}'\nstate_dir='{pc.cfg.state_dir}'\n"
                 "poll_seconds=1\npull_seconds=1\n"
                 + ("" if detect else f"local_id='{pc.mid}'\n") + f"[file]\ndir='{root}/store'\n")
    return path


def self_signed_server():
    """An HTTPS server on this machine that nobody should trust."""
    import datetime
    import http.server
    import ssl
    import threading
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
            .sign(key, hashes.SHA256()))
    pem = os.path.join(root, "cert.pem")
    with open(pem, "wb") as fh:
        fh.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                   serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.handle_error = lambda *a: None  # the refused handshake is expected
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"https://localhost:{srv.server_port}"


def service():
    """Install the real background service for c and let it sync a new peer."""
    c.write("p4", b"4" * 32)
    run("-c", cc, "service", "install")
    try:
        for _ in range(60):
            if server.db.one("SELECT count(*) n FROM records")["n"] == 2:
                break
            time.sleep(1)
        else:
            log = os.path.join(c.cfg.state_dir, "rustdesk-sync.log")
            raise SystemExit("service did not sync: " + run("service", "status") +
                             (open(log).read() if os.path.exists(log) else "no log"))
        assert run("service", "status").strip().lower() in ("running", "active")
        run("-c", cc, "service", "install")  # updating in place works
    finally:
        run("service", "uninstall")
    assert "not installed" in run("service", "status")


run("--version")
a, b = PC(root, "a"), PC(root, "b")
ca, cb = config(a, True), config(b, False)
a.write("p1", b"1" * 32, view_style="adaptive")
a.write("p2", None)
run("-c", ca, "once")
run("-c", cb, "once")
assert b.read("p1")[0] == b"1" * 32 and b.read("p2")[0] is None, "sync failed"

# HTTPS must verify against the OS certificate store (and reject bad ones).
# example.com isn't a rustdesk-sync server, so an HTTP-level complaint is success.
home = {"RUSTDESK_SYNC_HOME": os.path.join(root, "home"), "RUSTDESK_SYNC_TOKEN": "not-a-real-token"}
out = run("connect", "https://example.com", ok=False, **home)
assert "can't reach" not in out and ("server returned" in out or "isn't JSON" in out), out
out = run("connect", self_signed_server(), ok=False, **home)
assert "can't reach" in out and "certificate" in out.lower(), out

# The real system keychain, and the background service using it.
server = LiveServer(os.path.join(root, "srv", "rustdesk-sync.db"))
c = PC(root, "c")
cc = config(c, False)
with open(cc) as fh:
    text = fh.read().replace("backend='file'", "backend='server'")
with open(cc, "w") as fh:
    fh.write(text)
token = server.token("c")
entry = None
try:
    out = run("-c", cc, "connect", server.url, RUSTDESK_SYNC_TOKEN=token)
    with open(os.path.join(c.cfg.state_dir, "identity.json")) as fh:
        text = fh.read()
    assert "sealed" in text and token not in text, "keychain not used: " + out
    entry = json.loads(text)["keychain"]
    c.write("p3", b"3" * 32)
    run("-c", cc, "once")
    assert server.db.one("SELECT count(*) n FROM records")["n"] == 1
    if "--service" in sys.argv:
        service()
finally:
    if entry:
        real_keychain_delete(entry)
out = run("-c", cc, "once", ok=False)
assert "no longer in the system keychain" in out, out
server.stop()
print("OK")

"""Install what build.py made, use it, update it and remove it.

    python tests/smoke_build.py                    this OS. INSTALLS THE PROGRAM and the
                                                   background service: for build machines.
                                                   (Linux: runs the files unpackaged.)
    python tests/smoke_build.py --container IMAGE  the .deb or .rpm, in a container

SHOTS=folder saves pictures of the whole screen (needs Pillow).
"""
import atexit
import glob
import json
import os
import subprocess
import sys
import tempfile
import time

from helpers import ROOT, PC, LiveServer, rdcore, real_keychain_delete
import rdcontrol
import rdservice

NAME = "rustdesk-sync"
WINDOWS, MAC = os.name == "nt", sys.platform == "darwin"
IMAGE = sys.argv[2] if sys.argv[1:2] == ["--container"] else None
root = tempfile.mkdtemp()
exe, box = None, None


def sh(*cmd, ok=True):
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    assert not ok or p.returncode == 0, (cmd, p.returncode, p.stdout[-2000:], p.stderr[-2000:])
    return p


def shot(name):
    if os.environ.get("SHOTS"):
        from PIL import ImageGrab
        ImageGrab.grab().save(os.path.join(os.environ["SHOTS"], name + ".png"))


def dist(pattern):
    found = glob.glob(os.path.join(ROOT, "dist", pattern))
    assert len(found) == 1, found
    return found[0]


def msiexec(action, msi):
    log = os.path.join(root, "msi.log")
    p = sh("msiexec", action, msi, "/qn", "/norestart", "/l*v", log, ok=False)
    if p.returncode:
        with open(log, encoding="utf-16", errors="replace") as fh:
            print(fh.read()[-6000:])
        raise SystemExit(f"msiexec {action} failed: {p.returncode}")


def user_path():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
        return winreg.QueryValueEx(k, "Path")[0]


def copy_app(src):
    """Drag the app into Applications, replacing any older one."""
    sh("rm", "-rf", f"/Applications/{NAME}.app")
    sh("ditto", src, f"/Applications/{NAME}.app")


if IMAGE:
    box = sh("podman", "run", "-d", "--rm", "--network", "host", "--security-opt", "label=disable",
             "-v", f"{root}:{root}", "-v", f"{ROOT}/dist:/dist:ro", IMAGE, "sleep", "900").stdout.strip()
    atexit.register(sh, "podman", "rm", "-f", "-t", "0", box, ok=False)
    deb = sh("podman", "exec", box, "sh", "-c", "command -v apt-get", ok=False).returncode == 0
    sh("podman", "exec", box, "sh", "-c", "apt-get update -q && apt-get install -qy /dist/*.deb" if deb
       else "dnf install -qy --setopt=install_weak_deps=True /dist/*.rpm")
    exe = [NAME]
elif WINDOWS:
    msi = dist("*.msi")
    msiexec("/i", msi)
    folder = os.path.join(os.environ["LOCALAPPDATA"], "Programs", NAME)
    exe = [os.path.join(folder, NAME + ".exe")]
    assert folder.lower() in user_path().lower(), user_path()
    assert os.path.exists(os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu",
                                       "Programs", NAME + ".lnk"))
elif MAC:
    sh("hdiutil", "attach", "-nobrowse", dist("*.dmg"))
    volume = f"/Volumes/{NAME}"
    assert os.readlink(volume + "/Applications") == "/Applications"
    p = sh(f"{volume}/{NAME}.app/Contents/MacOS/{NAME}", "service", "install", ok=False)
    assert "drag rustdesk-sync into Applications" in p.stderr, p
    copy_app(f"{volume}/{NAME}.app")
    sh("ditto", f"{volume}/{NAME}.app", f"{root}/newer.app")
    sh("hdiutil", "detach", volume)
    sh("codesign", "--verify", "--deep", "--strict", f"/Applications/{NAME}.app")
    os.symlink(f"/Applications/{NAME}.app/Contents/MacOS/{NAME}", f"{root}/{NAME}")
    exe = [f"{root}/{NAME}"]  # through a link, as if put on the PATH
else:
    script = os.path.join(ROOT, "build", "root", "usr", "lib", NAME, "rustdesk_sync.py")
    exe = ["/usr/bin/python3", script]


def run(*args, ok=True, stdin=None, **env):
    cmd = [*exe, *args]
    if box:
        cmd = ["podman", "exec", "-i", *(f"-e{k}={v}" for k, v in env.items()), box, *cmd]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, input=stdin or "",
                       env={**os.environ, **env})
    print("$ rustdesk-sync", *args, "\n" + p.stdout + p.stderr, flush=True)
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


def records(n):
    """Wait until the background service has uploaded n records."""
    for _ in range(90):
        if server.db.one("SELECT count(*) n FROM records")["n"] == n:
            return
        time.sleep(1)
    log = os.path.expanduser(f"~/Library/Logs/{NAME}.log") if MAC else \
        os.path.join(c.cfg.state_dir, NAME + ".log")
    raise SystemExit("service did not sync: " + run("service", "status") +
                     (open(log).read() if os.path.exists(log) else "no log"))


def running():
    assert run("service", "status").strip().lower() in ("running", "active")


def until(cond, what, seconds=40):
    for _ in range(seconds * 4):
        if cond():
            return
        time.sleep(0.25)
    raise SystemExit("waited in vain: " + what)


def window(ctl):
    """Open the window; opening it again must reach the first one, not add another."""
    cmd = [exe[0].replace(".exe", "w.exe")] if WINDOWS else exe
    first = subprocess.Popen([*cmd, "-c", cc, "gui"])
    try:
        until(lambda: ctl.running("window") or first.poll() is not None, "window")
        time.sleep(3)
        assert first.poll() is None, "the window closed by itself"
        shot("installed-window")
        assert subprocess.run([*cmd, "-c", cc, "gui", "--page", "settings"], timeout=30).returncode == 0
        until(lambda: not os.path.exists(ctl.path("window.show")), "first window to answer")
        assert first.poll() is None
    finally:
        first.kill()
        first.wait()
    until(lambda: not ctl.running("window"), "window to go")


def survives_the_task():
    """A window opened from the tray icon must outlive the scheduled task."""
    mark = os.path.join(root, "alive")
    child = os.path.join(root, "child.py")
    with open(child, "w") as fh:
        fh.write(f"import time\nfor i in range(60):\n    open({mark!r}, 'w').write(str(i))\n    time.sleep(.5)\n")
    parent = os.path.join(root, "parent.py")
    with open(parent, "w") as fh:
        fh.write(f"import sys, time\nsys.path.insert(0, {ROOT!r})\nimport rdservice\n"
                 f"rdservice.spawn([sys.executable, {child!r}])\ntime.sleep(60)\n")
    rdservice._powershell(rdservice.PS_INSTALL, RUSTDESK_SYNC_EXE=sys.executable, RUSTDESK_SYNC_ARGS=f'"{parent}"')
    until(lambda: os.path.exists(mark), "child of the task")
    rdservice.stop()
    time.sleep(3)
    os.remove(mark)
    until(lambda: os.path.exists(mark), "child to survive the task")
    rdservice.remove()


UIA = r"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]; $S = [System.Windows.Automation.TreeScope]
$all = [System.Windows.Automation.Condition]::TrueCondition
foreach ($w in $A::RootElement.FindAll($S::Children, $all)) {
  if ($w.Current.ClassName -in 'Shell_TrayWnd', 'TopLevelWindowForOverflowXamlIsland') {
    foreach ($e in $w.FindAll($S::Descendants, $all)) {
      $r = $e.Current.BoundingRectangle
      if ($r.Width -gt 0 -and $r.Width -lt 200) {
        "$([int]($r.X + $r.Width / 2))|$([int]($r.Y + $r.Height / 2))|$($e.Current.Name -replace '\s+', ' ')"
      }
    }
  }
}
"""


def tray_on_windows():
    """Find the icon in the taskbar and use its menu, with the mouse."""
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32")
    user.FindWindowW.restype = user.SendMessageW.restype = ctypes.c_void_p
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.SendMessageW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    user.GetMenuItemCount.argtypes = [ctypes.c_void_p]
    user.GetMenuStringW.argtypes = [ctypes.c_void_p, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]

    def find(text):
        out = sh("powershell", "-NoProfile", "-Command", UIA).stdout.splitlines()
        print("taskbar:", ascii([line.split("|", 2)[2] for line in out]), flush=True)
        for line in out:
            x, y, name = line.split("|", 2)
            if text.lower() in name.lower():
                return int(x), int(y)

    def click(at, down, up):
        user.SetCursorPos(*at)
        time.sleep(0.5)
        user.mouse_event(down, 0, 0, 0, 0)
        user.mouse_event(up, 0, 0, 0, 0)
        time.sleep(2)
    at = find(NAME)
    if not at:  # Windows 11 puts new icons behind an arrow
        arrow = find("hidden icons")
        assert arrow, "neither the icon nor the arrow is in the taskbar"
        click(arrow, 2, 4)
        shot("tray-hidden-icons")
        at = find(NAME)
    assert at, "the icon isn't in the taskbar"
    click(at, 8, 16)
    shot("tray-menu")
    popup = user.FindWindowW("#32768", None)
    assert popup, "a right click on the icon opened no menu"
    menu, labels = user.SendMessageW(popup, 0x1E1, 0, 0), []  # MN_GETHMENU
    for i in range(user.GetMenuItemCount(menu)):
        text = ctypes.create_unicode_buffer(200)
        user.GetMenuStringW(menu, i, text, 200, 0x400)
        labels.append(text.value)
    print("tray menu:", ascii(labels), flush=True)
    assert "Sync now" in labels, labels
    rect = wintypes.RECT()
    user.GetMenuItemRect(None, ctypes.c_void_p(menu), labels.index("Pause"), ctypes.byref(rect))
    click(((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2), 2, 4)
    ctl = rdcontrol.Control(c.cfg.state_dir)
    until(lambda: ctl.paused, "Pause in the menu to work", 10)
    ctl.paused = False
    until(lambda: ctl.status()["state"] == "ok", "the service to continue")


def service():
    """Install the real background service for c, and update the program under it."""
    ctl = rdcontrol.Control(c.cfg.state_dir)
    window(ctl)
    if WINDOWS:
        survives_the_task()
    c.write("p4", b"4" * 32)
    run("-c", cc, "service", "install")
    try:
        records(2)
        running()
        assert ctl.status()["state"] == "ok", ctl.status()
        until(lambda: ctl.running("tray"), "tray icon")
        for _ in range(40):  # and it stays
            time.sleep(0.2)
            assert ctl.running("tray"), "the tray icon failed"
        shot("tray")
        if WINDOWS:
            tray_on_windows()
        if MAC:  # opening the app again, now that its tray icon is already running
            sh("open", f"/Applications/{NAME}.app")
            until(lambda: ctl.running("window"), "window from opening the app again")
            sh("pkill", "-f", "--", "--page status", ok=False)
        run("-c", cc, "service", "install")  # installing again works
        if WINDOWS:
            sys.path.insert(0, ROOT)
            os.chdir(ROOT)
            import build
            newer = os.path.join(root, "newer.msi")
            build.msi("99.0.0", newer)
            msiexec("/i", newer)
        elif MAC:
            copy_app(f"{root}/newer.app")
        else:
            os.utime(script)
        time.sleep(5)  # the old program notices and makes way
        c.write("p5", b"5" * 32)
        records(3)
        running()
    finally:
        run("service", "uninstall")
    assert "not installed" in run("service", "status")
    until(lambda: not ctl.running("tray"), "tray icon to go")


run("--version")
a, b = PC(root, "a"), PC(root, "b")
ca, cb = config(a, not box), config(b, False)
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
    c.write("p0", None)
    out = run("-c", cc, "setup", stdin=server.url + "\nn\n", RUSTDESK_SYNC_TOKEN=token)
    assert "push: p0" in out and "To turn it on later" in out, out
    assert server.db.one("SELECT count(*) n FROM records")["n"] == 0, "the preview changed something"
    c.delete("p0")
    with open(os.path.join(c.cfg.state_dir, "identity.json")) as fh:
        text = fh.read()
    if box:  # no keychain in a container
        assert "stored unencrypted" in out and "isn't installed" not in out, out
    else:
        assert "sealed" in text and token not in text, "keychain not used: " + out
        entry = json.loads(text)["keychain"]
    c.write("p3", b"3" * 32)
    run("-c", cc, "once")
    assert server.db.one("SELECT count(*) n FROM records")["n"] == 1
    if not box:
        service()
finally:
    if entry:
        real_keychain_delete(entry)
if not box:
    out = run("-c", cc, "once", ok=False)
    assert "no longer in the system keychain" in out, out

if box:  # the window and tray icon have what they need, except a desktop
    assert "can't open a window here" in run("gui", ok=False)
    assert "no desktop here" in run("tray", ok=False)
    sh("podman", "exec", box, "sh", "-c", f"apt-get remove -qy {NAME}" if deb else f"dnf remove -qy {NAME}")
    assert sh("podman", "exec", box, "sh", "-c", f"command -v {NAME}; ls -d /usr/lib/{NAME}", ok=False).stdout == ""
elif WINDOWS:
    run("-c", cc, "service", "install")
    msiexec("/x", os.path.join(root, "newer.msi"))
    assert not os.path.exists(exe[0]) and folder.lower() not in user_path().lower()
    assert sh("schtasks", "/Query", "/TN", NAME, ok=False).returncode != 0, "task left behind"
elif MAC:
    # Opening the app for the first time shows the window.
    ctl = rdcontrol.Control(os.path.expanduser(f"~/Library/Application Support/{NAME}"))
    sh("open", f"/Applications/{NAME}.app")
    until(lambda: ctl.running("window"), "window from opening the app")
    time.sleep(3)
    assert ctl.running("window"), "the window closed by itself"
    sh("pkill", "-f", f"{NAME}.app/Contents/MacOS", ok=False)
    sh("rm", "-rf", f"/Applications/{NAME}.app")
server.stop()
print("OK")

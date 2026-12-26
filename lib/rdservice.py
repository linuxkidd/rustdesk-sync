"""rdservice — run `rustdesk-sync run` in the background, starting at login.

Linux: systemd user unit. macOS: LaunchAgent. Windows: Scheduled Task.
All run as you, not as an administrator. Works for the standalone program and
for a source checkout.
"""

from __future__ import annotations

import os
import platform
import plistlib
import subprocess
import sys

LABEL = "com.linuxkidd.rustdesk-sync"  # macOS
NAME = "rustdesk-sync"
AUTOSTART = LABEL + ".tray.desktop"  # Linux: shows the tray icon at login
PACKAGE = "/usr/lib/rustdesk-sync"  # where the rpm and deb put these files

# Paths are passed as environment variables, so they need no PowerShell quoting.
PS_INSTALL = r"""
$ErrorActionPreference = 'Stop'
$me = "$env:USERDOMAIN\$env:USERNAME"
if (Get-ScheduledTask -TaskName rustdesk-sync -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName rustdesk-sync }
$action = New-ScheduledTaskAction -Execute $env:RUSTDESK_SYNC_EXE -Argument $env:RUSTDESK_SYNC_ARGS
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $me
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName rustdesk-sync -Action $action -Trigger $trigger -Settings $settings `
  -Principal $principal -Description 'RustDesk peer sync' -Force | Out-Null
Start-ScheduledTask -TaskName rustdesk-sync
"""
PS_REMOVE = r"""
$ErrorActionPreference = 'Stop'
if (Get-ScheduledTask -TaskName rustdesk-sync -ErrorAction SilentlyContinue) {
  Stop-ScheduledTask -TaskName rustdesk-sync
  Unregister-ScheduledTask -TaskName rustdesk-sync -Confirm:$false
}
"""
PS_STATUS = r"""
$t = Get-ScheduledTask -TaskName rustdesk-sync -ErrorAction SilentlyContinue
if ($t) { "$($t.State)" } else { 'not installed'; exit 3 }
"""


def program(config=None, *what) -> list[str]:
    """The command for the service (the default), 'tray' or 'gui'."""
    exe = os.path.abspath(sys.executable)
    windows = platform.system() == "Windows"
    here = os.path.dirname(os.path.abspath(__file__))
    if getattr(sys, "frozen", False):
        if windows:  # the build without a console window
            exe = os.path.join(os.path.dirname(exe), "rustdesk-syncw.exe")
        cmd = [exe]
    elif here == PACKAGE:
        cmd = ["/usr/bin/rustdesk-sync"]
    else:
        if windows:
            w = os.path.join(os.path.dirname(exe), "pythonw.exe")
            exe = w if os.path.exists(w) else exe
        script = os.path.join(here, "rustdesk_sync.py")
        if not os.path.exists(script):
            script = os.path.join(os.path.dirname(here), "client", "rustdesk_sync.py")
        cmd = [exe, script]
    if config:
        cmd += ["--config", os.path.abspath(config)]
    if what:
        return cmd + list(what)
    # On Windows and macOS the service brings its own tray icon along. On Linux
    # it starts before the desktop does, so the desktop starts that.
    return cmd + ["run"] + ["--tray"] * (platform.system() != "Linux")


def systemd_unit(cmd) -> str:
    quoted = " ".join('"' + c.replace("\\", "\\\\").replace('"', '\\"')
                      .replace("%", "%%").replace("$", "$$") + '"' for c in cmd)
    return ("[Unit]\nDescription=RustDesk peer sync\n\n"
            f"[Service]\nExecStart={quoted}\nRestart=on-failure\nRestartSec=10\n\n"
            "[Install]\nWantedBy=default.target\n")


def launchd_plist(cmd, log: str) -> bytes:
    return plistlib.dumps({
        "Label": LABEL, "ProgramArguments": cmd, "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 10,
        "ProcessType": "Interactive", "StandardOutPath": log, "StandardErrorPath": log})


def _run(cmd, check=True, env=None) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # no console pops up
                       env=dict(os.environ, **(env or {})))
    if check and p.returncode != 0:
        raise RuntimeError(f"{os.path.basename(cmd[0])} failed: {(p.stderr or p.stdout).strip()}")
    return p


def _powershell(script, check=True, **env):
    return _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], check, env)


def _write(path: str, data: bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def _paths():
    home = os.path.expanduser("~")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return (os.path.join(base, "systemd", "user", NAME + ".service"),
            os.path.join(home, "Library", "LaunchAgents", LABEL + ".plist"),
            os.path.join(home, "Library", "Logs", NAME + ".log"))


def install(config=None) -> str:
    """Install (or update) and start. Returns how to see the log."""
    unit, plist, log = _paths()
    cmd, osn = program(config), platform.system()
    if osn == "Windows":
        _powershell(PS_INSTALL, RUSTDESK_SYNC_EXE=cmd[0], RUSTDESK_SYNC_ARGS=subprocess.list2cmdline(cmd[1:]))
        return "log: rustdesk-sync.log in %APPDATA%\\rustdesk-sync, unless log_file is set"
    if osn == "Darwin":
        if cmd[0].startswith("/Volumes/") or "/AppTranslocation/" in cmd[0]:
            raise RuntimeError("first drag rustdesk-sync into Applications, then open it from there")
        _write(plist, launchd_plist(cmd, log))
        os.makedirs(os.path.dirname(log), exist_ok=True)
        domain = f"gui/{os.getuid()}"
        if _run(["launchctl", "bootout", f"{domain}/{LABEL}"], check=False).returncode == 0:
            _wait_unloaded(f"{domain}/{LABEL}")
        _run(["launchctl", "bootstrap", domain, plist])
        return f"log: {log}"
    _write(unit, systemd_unit(cmd).encode())
    _run(["systemctl", "--user", "daemon-reload"])
    _run(["systemctl", "--user", "enable", NAME])
    _run(["systemctl", "--user", "restart", NAME])
    _write(_autostart(), desktop_entry(program(config, "tray")).encode())
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        spawn(program(config, "tray"))
    return f"log: journalctl --user -u {NAME}"


def _autostart() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "autostart", AUTOSTART)


def desktop_entry(cmd) -> str:
    def quote(c):
        for ch in '\\"`$':
            c = c.replace(ch, "\\" + ch)
        return '"' + c.replace("\\", "\\\\").replace("%", "%%") + '"'
    return ("[Desktop Entry]\nType=Application\nName=rustdesk-sync tray icon\n"
            f"Exec={' '.join(quote(c) for c in cmd)}\nIcon={NAME}\nNoDisplay=true\n")


def spawn(cmd) -> None:
    """Start a program that outlives this one, and the service if we're in it."""
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if platform.system() != "Windows":
        subprocess.Popen(cmd, start_new_session=True, **kw)
        return
    detached, breakaway = 0x00000008, 0x01000000  # breakaway: out of the task's job
    try:
        subprocess.Popen(cmd, creationflags=detached | breakaway, **kw)
    except OSError:  # this job doesn't allow that
        subprocess.Popen(cmd, creationflags=detached, **kw)


def installed() -> bool:
    unit, plist, _log = _paths()
    osn = platform.system()
    if osn == "Windows":
        return status() != "not installed"
    return os.path.exists(plist if osn == "Darwin" else unit)


def start() -> None:
    osn = platform.system()
    if osn == "Windows":
        _powershell("Start-ScheduledTask -TaskName rustdesk-sync -ErrorAction Stop")
    elif osn == "Darwin":
        _run(["launchctl", "bootstrap", f"gui/{os.getuid()}", _paths()[1]])
    else:
        _run(["systemctl", "--user", "start", NAME])


def stop() -> None:
    """Until the next login, or start()."""
    osn = platform.system()
    if osn == "Windows":
        _powershell("Stop-ScheduledTask -TaskName rustdesk-sync -ErrorAction Stop")
    elif osn == "Darwin":
        _run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"])
        _wait_unloaded(f"gui/{os.getuid()}/{LABEL}")
    else:
        _run(["systemctl", "--user", "stop", NAME])


def _wait_unloaded(target):
    import time
    for _ in range(50):  # bootout returns before the job is really gone
        if _run(["launchctl", "print", target], check=False).returncode != 0:
            return
        time.sleep(0.2)


def remove() -> None:
    unit, plist, _log = _paths()
    osn = platform.system()
    if osn == "Windows":
        _powershell(PS_REMOVE)
        return
    if osn == "Darwin":
        _run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], check=False)
        _wait_unloaded(f"gui/{os.getuid()}/{LABEL}")
        path = plist
    else:
        _run(["systemctl", "--user", "disable", "--now", NAME], check=False)
        path = unit
    for p in (path, _autostart()):  # the tray icon goes away when its file does
        if os.path.exists(p):
            os.remove(p)
    if osn == "Linux":
        _run(["systemctl", "--user", "daemon-reload"])


def status() -> str:
    osn = platform.system()
    if osn == "Windows":
        return _powershell(PS_STATUS, check=False).stdout.strip()
    if osn == "Darwin":
        p = _run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], check=False)
        if p.returncode != 0:
            return "not installed"
        return next((line.split("=")[1].strip() for line in p.stdout.splitlines()
                     if line.strip().startswith("state =")), "unknown")
    if not os.path.exists(_paths()[0]):
        return "not installed"
    return _run(["systemctl", "--user", "is-active", NAME], check=False).stdout.strip()

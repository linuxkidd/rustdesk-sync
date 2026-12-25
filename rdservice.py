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


def program(config=None) -> list[str]:
    """The command the service should run."""
    exe = os.path.abspath(sys.executable)
    windows = platform.system() == "Windows"
    if getattr(sys, "frozen", False):
        if windows:  # the build without a console window
            exe = os.path.join(os.path.dirname(exe), "rustdesk-syncw.exe")
        cmd = [exe]
    else:
        if windows:
            w = os.path.join(os.path.dirname(exe), "pythonw.exe")
            exe = w if os.path.exists(w) else exe
        cmd = [exe, os.path.join(os.path.dirname(os.path.abspath(__file__)), "rustdesk_sync.py")]
    if config:
        cmd += ["--config", os.path.abspath(config)]
    return cmd + ["run"]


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
        "ProcessType": "Background", "StandardOutPath": log, "StandardErrorPath": log})


def system_env(extra=None) -> dict:
    """The environment for running the system's own tools."""
    env = dict(os.environ, **(extra or {}))
    if getattr(sys, "frozen", False) and platform.system() == "Linux":
        # Don't make system tools load our bundled libraries.
        env.pop("LD_LIBRARY_PATH", None)
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    return env


def _run(cmd, check=True, env=None) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", env=system_env(env))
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
    return f"log: journalctl --user -u {NAME}"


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
        path = plist
    else:
        _run(["systemctl", "--user", "disable", "--now", NAME], check=False)
        path = unit
    if os.path.exists(path):
        os.remove(path)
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

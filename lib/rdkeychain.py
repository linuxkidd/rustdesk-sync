"""rdkeychain — keep one small secret per identity in the system keychain.

Linux: the Secret Service (GNOME Keyring, KWallet, ...) through secret-tool.
macOS: the login keychain through /usr/bin/security. Windows: Credential
Manager. Nothing here puts a secret on a command line, where other programs
could see it.
"""

from __future__ import annotations

import platform
import re
import subprocess
import sys

SERVICE = "com.linuxkidd.rustdesk-sync"
TIMEOUT = 60
may_prompt = False  # set by the window; commands in a terminal may too


class Unavailable(RuntimeError):
    """No keychain here, or it's locked."""


def _run(cmd, stdin=None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, errors="replace",
                              timeout=TIMEOUT)
    except FileNotFoundError:
        hint = " (package libsecret or libsecret-tools)" if cmd[0] == "secret-tool" else ""
        raise Unavailable(f"{cmd[0]} isn't installed{hint}") from None
    except subprocess.TimeoutExpired:
        raise Unavailable("the keychain didn't answer; is it locked?") from None


def _why(p) -> str:
    return (p.stderr or p.stdout).strip() or f"exit code {p.returncode}"


class _SecretService:
    def get(self, name):
        # `search` never pops up an unlock prompt; `lookup` does.
        p = _run(["secret-tool", "search", "service", SERVICE, "account", name])
        found = re.search(r"(?m)^secret = (\S+)$", p.stdout)
        if found:
            return found.group(1)
        if re.search(r"(?m)^\[.+\]$", p.stdout):
            if may_prompt or sys.stdin is not None and sys.stdin.isatty():
                p = _run(["secret-tool", "lookup", "service", SERVICE, "account", name])
                if p.returncode == 0 and p.stdout.strip():
                    return p.stdout.strip()
            raise Unavailable("the keychain is locked")
        if p.stderr.strip():
            raise Unavailable(_why(p))
        return None

    def set(self, name, secret):
        p = _run(["secret-tool", "store", "--label=rustdesk-sync", "service", SERVICE,
                  "account", name], secret)
        if p.returncode != 0:
            raise Unavailable(_why(p))

    def delete(self, name):
        _run(["secret-tool", "clear", "service", SERVICE, "account", name])


class _MacKeychain:
    NOT_FOUND = 44

    def get(self, name):
        p = _run(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", name, "-w"])
        if p.returncode == self.NOT_FOUND:
            return None
        if p.returncode != 0:
            raise Unavailable(_why(p))
        return p.stdout.strip()

    def set(self, name, secret):
        # -i reads the command from stdin; set() below checks that it worked.
        p = _run(["/usr/bin/security", "-i"], f"add-generic-password -U -s {SERVICE} -a {name} "
                                              f"-l rustdesk-sync -w {secret}\n")
        if p.returncode != 0:
            raise Unavailable(_why(p).replace(secret, "…"))

    def delete(self, name):
        _run(["/usr/bin/security", "delete-generic-password", "-s", SERVICE, "-a", name])


class _WindowsCredentials:
    GENERIC, LOCAL_MACHINE, NOT_FOUND = 1, 2, 1168

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        class Credential(ctypes.Structure):
            _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
                        ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
                        ("BlobSize", w.DWORD), ("Blob", ctypes.c_void_p), ("Persist", w.DWORD),
                        ("AttributeCount", w.DWORD), ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]
        self.ct, self.Credential = ctypes, Credential
        self.api = ctypes.WinDLL("advapi32", use_last_error=True)
        p = ctypes.POINTER(Credential)
        for fn, args, res in (("CredReadW", [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(p)], w.BOOL),
                              ("CredWriteW", [p, w.DWORD], w.BOOL),
                              ("CredDeleteW", [w.LPCWSTR, w.DWORD, w.DWORD], w.BOOL),
                              ("CredFree", [ctypes.c_void_p], None)):
            getattr(self.api, fn).argtypes, getattr(self.api, fn).restype = args, res
        self.pointer = p

    def _error(self):
        return Unavailable(str(self.ct.WinError(self.ct.get_last_error())))

    def get(self, name):
        out = self.pointer()
        if not self.api.CredReadW(f"{SERVICE}/{name}", self.GENERIC, 0, self.ct.byref(out)):
            if self.ct.get_last_error() == self.NOT_FOUND:
                return None
            raise self._error()
        try:
            c = out.contents
            return self.ct.string_at(c.Blob, c.BlobSize).decode("ascii", "replace")
        finally:
            self.api.CredFree(out)

    def set(self, name, secret):
        blob = self.ct.create_string_buffer(secret.encode("ascii"), len(secret))
        c = self.Credential(Type=self.GENERIC, TargetName=f"{SERVICE}/{name}", BlobSize=len(secret),
                            Blob=self.ct.cast(blob, self.ct.c_void_p), Persist=self.LOCAL_MACHINE,
                            UserName="rustdesk-sync")
        if not self.api.CredWriteW(self.ct.byref(c), 0):
            raise self._error()

    def delete(self, name):
        self.api.CredDeleteW(f"{SERVICE}/{name}", self.GENERIC, 0)


def _backend():
    return {"Windows": _WindowsCredentials, "Darwin": _MacKeychain}.get(
        platform.system(), _SecretService)()


def get(name: str) -> str | None:
    """The secret, or None if there is no such entry."""
    return _backend().get(name)


def set(name: str, secret: str) -> None:
    """Store letters and digits under a name of letters and digits."""
    if not re.fullmatch(r"[A-Za-z0-9]+", name) or not re.fullmatch(r"[A-Za-z0-9]+", secret):
        raise ValueError("only letters and digits")
    b = _backend()
    b.set(name, secret)
    if b.get(name) != secret:
        raise Unavailable("the keychain didn't keep the entry")


def delete(name: str) -> None:
    _backend().delete(name)

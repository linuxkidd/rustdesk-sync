"""rdcore — RustDesk peer-config primitives.

Key facts this module encapsulates:

  * A saved peer password in peers/<id>.toml is SHA-256(password + remote_salt)
    (a one-way hash), obfuscated with libsodium secretbox under a key derived
    from the machine's machine-id (get_uuid()), zero-padded/truncated to 32 B.
  * Two on-disk payload formats share the string prefix "00":
        legacy  : zero nonce,  blob = MAC(16) || ciphertext
        FORMAT_V1: first byte 0x01, then nonce(24) || (MAC||ct)
    We always *write* legacy (read by every RustDesk version; a newer client
    transparently re-wraps it on load).
  * The decrypted hash is machine-neutral — that is what we store/sync.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tomllib

KEYBYTES = 32
MACBYTES = 16
NONCEBYTES = 24
SEALBYTES = 48
FORMAT_V1 = 1
VERSION_PREFIX = "00"


def command() -> str:
    """How to call rustdesk-sync on this PC, for messages people copy."""
    if shutil.which("rustdesk-sync"):
        return "rustdesk-sync"
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"' if " " in sys.executable else sys.executable
    return "python3 client/rustdesk_sync.py"


# Portable per-peer settings that are safe to sync across machines/OSes.
# Deliberately excludes machine-specific items: window geometry, local/remote
# dir paths, failure counters, display scale, transfer jobs, [info] block.
DEFAULT_SYNC_FIELDS = (
    "view_style", "scroll_style", "image_quality", "custom_image_quality",
    "keyboard_mode", "view_only", "show_remote_cursor", "show_my_cursor",
    "disable_audio", "disable_clipboard", "enable-file-copy-paste",
    "follow_remote_cursor", "follow_remote_window", "privacy_mode",
    "allow_swap_key", "lock_after_session_end", "show_quality_monitor",
    "sync-init-clipboard", "trackpad-speed", "terminal-persistent",
)

# ---------------------------------------------------------------------------
# libsodium secretbox backend (PyNaCl if present, else ctypes)
# ---------------------------------------------------------------------------


def _need(b: bytes, n: int) -> None:
    if len(b) != n:  # libsodium reads a fixed length, so check before calling
        raise ValueError(f"expected {n} bytes, got {len(b)}")


class _SodiumCtypes:
    _NAMES = (
        "libsodium.so.26", "libsodium.so.23", "libsodium.so",
        "libsodium.dylib", "libsodium.0.dylib",
        "libsodium.dll", "sodium.dll", "sodium",
    )

    def __init__(self):
        import ctypes
        import ctypes.util
        self.ctypes = ctypes
        lib = None
        for n in self._NAMES:
            try:
                lib = ctypes.CDLL(n)
                break
            except OSError:
                continue
        if lib is None:
            found = ctypes.util.find_library("sodium")
            if found:
                lib = ctypes.CDLL(found)
        if lib is None:
            raise RuntimeError("libsodium not found (install libsodium or PyNaCl)")
        lib.sodium_init()
        c = ctypes
        lib.crypto_secretbox_easy.restype = c.c_int
        lib.crypto_secretbox_easy.argtypes = [c.c_char_p, c.c_char_p, c.c_ulonglong, c.c_char_p, c.c_char_p]
        lib.crypto_secretbox_open_easy.restype = c.c_int
        lib.crypto_secretbox_open_easy.argtypes = [c.c_char_p, c.c_char_p, c.c_ulonglong, c.c_char_p, c.c_char_p]
        P, N = c.c_char_p, c.c_ulonglong
        for name, args in {
            "crypto_box_keypair": [P, P],
            "crypto_box_seed_keypair": [P, P, P],
            "crypto_box_seal": [P, P, N, P],
            "crypto_box_seal_open": [P, P, N, P, P],
            "crypto_aead_xchacha20poly1305_ietf_encrypt": [P, P, P, N, P, N, P, P, P],
            "crypto_aead_xchacha20poly1305_ietf_decrypt": [P, P, P, P, N, P, N, P, P],
        }.items():
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = c.c_int, args
        self.lib = lib

    # X25519 sealed boxes and XChaCha20-Poly1305, used by rdvault
    def box_keypair(self):
        pk, sk = (self.ctypes.create_string_buffer(32) for _ in range(2))
        if self.lib.crypto_box_keypair(pk, sk) != 0:
            raise RuntimeError("key generation failed")
        return pk.raw, sk.raw

    def box_seed_keypair(self, seed: bytes):
        _need(seed, 32)
        pk, sk = (self.ctypes.create_string_buffer(32) for _ in range(2))
        if self.lib.crypto_box_seed_keypair(pk, sk, seed) != 0:
            raise RuntimeError("key generation failed")
        return pk.raw, sk.raw

    def box_seal(self, msg: bytes, pk: bytes) -> bytes:
        _need(pk, 32)
        buf = self.ctypes.create_string_buffer(len(msg) + SEALBYTES)
        if self.lib.crypto_box_seal(buf, msg, len(msg), pk) != 0:
            raise RuntimeError("box seal failed")
        return buf.raw

    def box_seal_open(self, box: bytes, pk: bytes, sk: bytes):
        _need(pk, 32), _need(sk, 32)
        if len(box) <= SEALBYTES:
            return None
        buf = self.ctypes.create_string_buffer(len(box) - SEALBYTES)
        rc = self.lib.crypto_box_seal_open(buf, box, len(box), pk, sk)
        return buf.raw if rc == 0 else None

    def aead_encrypt(self, msg: bytes, aad: bytes, nonce: bytes, key: bytes) -> bytes:
        _need(nonce, NONCEBYTES), _need(key, KEYBYTES)
        buf = self.ctypes.create_string_buffer(len(msg) + MACBYTES)
        if self.lib.crypto_aead_xchacha20poly1305_ietf_encrypt(
                buf, None, msg, len(msg), aad, len(aad), None, nonce, key) != 0:
            raise RuntimeError("encryption failed")
        return buf.raw

    def aead_decrypt(self, box: bytes, aad: bytes, nonce: bytes, key: bytes):
        _need(nonce, NONCEBYTES), _need(key, KEYBYTES)
        if len(box) <= MACBYTES:
            return None
        buf = self.ctypes.create_string_buffer(len(box) - MACBYTES)
        rc = self.lib.crypto_aead_xchacha20poly1305_ietf_decrypt(
            buf, None, None, box, len(box), aad, len(aad), nonce, key)
        return buf.raw if rc == 0 else None

    def seal(self, msg: bytes, nonce: bytes, key: bytes) -> bytes:
        buf = self.ctypes.create_string_buffer(len(msg) + MACBYTES)
        if self.lib.crypto_secretbox_easy(buf, msg, len(msg), nonce, key) != 0:
            raise RuntimeError("secretbox seal failed")
        return buf.raw

    def open(self, box: bytes, nonce: bytes, key: bytes):
        if len(box) < MACBYTES:
            return None
        buf = self.ctypes.create_string_buffer(len(box) - MACBYTES)
        rc = self.lib.crypto_secretbox_open_easy(buf, box, len(box), nonce, key)
        return buf.raw if rc == 0 else None


class _SodiumPyNaCl:
    def __init__(self):
        from nacl import bindings
        self.b = bindings

    def seal(self, msg: bytes, nonce: bytes, key: bytes) -> bytes:
        return self.b.crypto_secretbox(msg, nonce, key)

    def open(self, box: bytes, nonce: bytes, key: bytes):
        try:
            return self.b.crypto_secretbox_open(box, nonce, key)
        except Exception:
            return None

    def box_keypair(self):
        return self.b.crypto_box_keypair()

    def box_seed_keypair(self, seed: bytes):
        return self.b.crypto_box_seed_keypair(seed)

    def box_seal(self, msg: bytes, pk: bytes) -> bytes:
        return self.b.crypto_box_seal(msg, pk)

    def box_seal_open(self, box: bytes, pk: bytes, sk: bytes):
        try:
            return self.b.crypto_box_seal_open(box, pk, sk)
        except Exception:
            return None

    def aead_encrypt(self, msg: bytes, aad: bytes, nonce: bytes, key: bytes) -> bytes:
        return self.b.crypto_aead_xchacha20poly1305_ietf_encrypt(msg, aad, nonce, key)

    def aead_decrypt(self, box: bytes, aad: bytes, nonce: bytes, key: bytes):
        try:
            return self.b.crypto_aead_xchacha20poly1305_ietf_decrypt(box, aad, nonce, key)
        except Exception:
            return None


def load_sodium():
    try:
        return _SodiumPyNaCl()
    except Exception:
        return _SodiumCtypes()


# ---------------------------------------------------------------------------
# machine-id (mirrors the Rust `machine_uid` crate per OS) & key derivation
# ---------------------------------------------------------------------------


def detect_machine_id(osname: str | None = None) -> str:
    osname = (osname or platform.system()).lower()
    if osname == "linux":
        for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                with open(p) as fh:
                    v = fh.read().strip()
                if v:
                    return v
            except OSError:
                continue
        raise RuntimeError("could not read machine-id")
    if osname in ("darwin", "macos", "mac"):
        out = subprocess.check_output(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], text=True)
        m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
        if not m:
            raise RuntimeError("could not parse IOPlatformUUID")
        return m.group(1).strip()
    if osname in ("windows", "win", "win32"):
        import winreg  # type: ignore
        access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography", 0, access) as k:
            val, _ = winreg.QueryValueEx(k, "MachineGuid")
        return str(val).strip()
    raise RuntimeError(f"unsupported OS: {osname!r}")


def derive_key(machine_id: str) -> bytes:
    """Key = raw machine-id string bytes, zero-padded/truncated to 32 bytes."""
    kb = machine_id.encode("utf-8")
    return kb[:KEYBYTES].ljust(KEYBYTES, b"\x00")


# ---------------------------------------------------------------------------
# RustDesk config locations
# ---------------------------------------------------------------------------


def rustdesk_config_dir(osname: str | None = None) -> str:
    env = os.environ.get("RUSTDESK_CONFIG")
    if env:
        return env
    osname = (osname or platform.system()).lower()
    if osname == "linux":
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        return os.path.join(base, "rustdesk")
    if osname in ("darwin", "macos", "mac"):
        return os.path.expanduser("~/Library/Preferences/com.carriez.RustDesk")
    if osname in ("windows", "win", "win32"):
        appdata = os.environ.get("APPDATA") or os.path.expanduser(r"~\AppData\Roaming")
        return os.path.join(appdata, "RustDesk", "config")
    raise RuntimeError(f"unsupported OS: {osname!r}")


def peers_dir(config_dir: str) -> str:
    return os.path.join(config_dir, "peers")


def read_pubkey_fallback(config_dir: str):
    """RustDesk falls back to key_pair[1] (public key) as the secretbox key
    when machine_uid is unavailable; useful as a decrypt fallback."""
    for name in ("RustDesk.toml", "RustDesk2.toml"):
        try:
            with open(os.path.join(config_dir, name), "rb") as fh:
                data = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        kp = data.get("key_pair")
        if isinstance(kp, list) and len(kp) >= 2 and isinstance(kp[1], list):
            return bytes(kp[1])[:KEYBYTES].ljust(KEYBYTES, b"\x00")
    return None


# ---------------------------------------------------------------------------
# password field encode / decode  ("00" + base64(payload))
# ---------------------------------------------------------------------------


def decrypt_blob(sodium, blob: bytes, keys):
    for key in keys:
        if blob and blob[0] == FORMAT_V1 and len(blob) >= 1 + NONCEBYTES + MACBYTES:
            pt = sodium.open(blob[1 + NONCEBYTES:], blob[1:1 + NONCEBYTES], key)
            if pt is not None:
                return pt
        pt = sodium.open(blob, b"\x00" * NONCEBYTES, key)
        if pt is not None:
            return pt
    return None


def decode_password_field(sodium, byte_list, keys):
    """peer `password` byte array -> decrypted hash bytes, or None."""
    s = bytes(byte_list).decode("utf-8", "replace")
    if not s.startswith(VERSION_PREFIX):
        return None
    try:
        blob = base64.b64decode(s[len(VERSION_PREFIX):])
    except Exception:
        return None
    return decrypt_blob(sodium, blob, keys)


def encode_password_field(sodium, plaintext: bytes, key: bytes):
    """Re-encrypt (legacy zero-nonce format) -> toml byte-array (list[int])."""
    sealed = sodium.seal(plaintext, b"\x00" * NONCEBYTES, key)
    s = VERSION_PREFIX + base64.b64encode(sealed).decode("ascii")
    return list(s.encode("ascii"))


# ---------------------------------------------------------------------------
# peer .toml editing (surgical: preserve every field we don't touch)
# ---------------------------------------------------------------------------

_PW_ARRAY_RE = re.compile(r"^password = \[.*?\]", re.MULTILINE | re.DOTALL)


def _fmt_password_array(byte_list) -> str:
    body = "\n".join(f"    {b}," for b in byte_list)
    return f"password = [\n{body}\n]"


def rewrite_password(text: str, new_bytes) -> str:
    """Replace the saved password; an empty list clears it."""
    array = _fmt_password_array(new_bytes) if new_bytes else "password = []"
    new_text, n = _PW_ARRAY_RE.subn(array, text, count=1)
    return new_text if n else array + "\n" + text


def _basic_string(v: str) -> str:
    return json.dumps("".join(c for c in v if c.isprintable()), ensure_ascii=False)


def _fmt_scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(str(int(x)) for x in v) + "]"
    if isinstance(v, str):
        if "'" not in v and "\n" not in v:
            return f"'{v}'"
        return _basic_string(v)
    raise TypeError(f"unsupported toml value: {v!r}")


def _split_preamble(text: str):
    m = re.search(r"(?m)^\[", text)
    if m:
        return text[:m.start()], text[m.start():]
    return text, ""


def set_top_level_field(text: str, key: str, value) -> str:
    """Set/insert a top-level scalar/int-array key, only in the pre-section
    region so a same-named key inside [options]/[info] is never touched."""
    pre, rest = _split_preamble(text)
    line = f"{key} = {_fmt_scalar(value)}"
    pat = re.compile(rf"(?m)^{re.escape(key)} = .*$")
    if pat.search(pre):
        pre = pat.sub(lambda _m: line, pre, count=1)
    else:
        if not pre.endswith("\n"):
            pre += "\n"
        pre += line + "\n"
    return pre + rest


def peer_id_from_path(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def read_sync_fields(data: dict, fields) -> dict:
    """Pull the syncable top-level fields that exist in a parsed peer dict."""
    out = {}
    for k in fields:
        if k in data and not isinstance(data[k], dict):
            out[k] = data[k]
    return out


def hostname() -> str:
    return socket.gethostname()


INFO_KEYS = ("username", "hostname", "platform")


def read_info(data: dict) -> dict:
    info = data.get("info")
    info = info if isinstance(info, dict) else {}
    return {k: str(info.get(k) or "") for k in INFO_KEYS}


def minimal_peer_toml(info: dict | None = None) -> str:
    """A fresh peer file. RustDesk deletes peer files whose info.platform is
    empty when it lists peers, so callers must supply a real platform."""
    info = info or {}
    lines = [f"{k} = {_basic_string(str(info.get(k) or ''))}" for k in INFO_KEYS]
    return "password = []\n\n[info]\n" + "\n".join(lines) + "\n"

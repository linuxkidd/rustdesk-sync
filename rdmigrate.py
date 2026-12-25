#!/usr/bin/env python3
"""rustdesk-migrator — move saved RustDesk peer logins to another PC.

RustDesk does NOT store the plaintext password you typed for a saved peer; it
stores SHA-256(password + remote_salt) and obfuscates that hash with a key
derived from the machine's machine-id. So the original passwords are NOT
recoverable, but the saved logins ARE portable — the hash just has to be
re-encrypted for the target machine's id. See rdcore.py for the details.

  id    detect this OS and print its RustDesk machine-id.
  pack  re-encrypt the local peer hashes for a target machine-id and build a
        zip of ready-to-drop peers/*.toml for the new PC.

Usage:
  python3 rdmigrate.py id                                  # on the NEW PC
  python3 rdmigrate.py pack --machine-id <TARGET_ID>       # on the OLD PC
  python3 rdmigrate.py pack --machine-id <TARGET_ID> -n    # preview only
"""

from __future__ import annotations

import argparse
import datetime as _dt
import glob
import os
import platform
import sys
import tomllib
import zipfile

import rdcore


def cmd_id(args) -> int:
    mid = rdcore.detect_machine_id()
    print(f"OS           : {platform.system()} ({platform.platform()})")
    print(f"machine-id   : {mid}")
    print(f"id length    : {len(mid)} chars -> {len(mid.encode())} bytes "
          f"(key uses first {rdcore.KEYBYTES}, zero-padded if shorter)")
    print()
    print("Run this on the OLD PC to build the migration zip:")
    print(f"    python3 rdmigrate.py pack --machine-id {mid}")
    return 0


def cmd_pack(args) -> int:
    sodium = rdcore.load_sodium()
    config_dir = os.path.abspath(os.path.expanduser(args.source or rdcore.rustdesk_config_dir()))
    pdir = rdcore.peers_dir(config_dir)
    if not os.path.isdir(pdir):
        print(f"error: no peers directory at {pdir}", file=sys.stderr)
        return 2

    local_id = args.local_id or rdcore.detect_machine_id()
    dec_keys = [rdcore.derive_key(local_id)]
    pk = rdcore.read_pubkey_fallback(config_dir)
    if pk:
        dec_keys.append(pk)
    enc_key = rdcore.derive_key(args.machine_id)

    print(f"source config : {config_dir}")
    print(f"local id      : {local_id}")
    print(f"target id     : {args.machine_id}")
    print(f"re-encode fmt : legacy (max compatibility)")
    print("-" * 72)

    staged, manifest, skipped, n_pw = [], [], [], 0
    for f in sorted(glob.glob(os.path.join(pdir, "*.toml"))):
        name = os.path.basename(f)
        with open(f, "r", encoding="utf-8") as fh:
            text = fh.read()
        data = tomllib.loads(text)
        info = data.get("info", {}) or {}
        label = info.get("hostname") or info.get("username") or ""
        pw = data.get("password")

        if not pw:
            staged.append((f"peers/{name}", text))
            manifest.append(f"{name:<24} {label:<24} (no saved password, copied as-is)")
            print(f"  copy    {name:<22} {label}")
            continue

        plaintext = rdcore.decode_password_field(sodium, pw, dec_keys)
        if plaintext is None:
            skipped.append(name)
            print(f"  SKIP    {name:<22} {label}  <- could not decrypt with local id")
            continue

        new_bytes = rdcore.encode_password_field(sodium, plaintext, enc_key)
        check = rdcore.decode_password_field(sodium, new_bytes, [enc_key])
        ok = check == plaintext
        staged.append((f"peers/{name}", rdcore.rewrite_password(text, new_bytes)))
        n_pw += 1
        manifest.append(f"{name:<24} {label:<24} re-encoded ({'verified' if ok else 'CHECK FAILED'})")
        print(f"  encode  {name:<22} {label}  [{'verified' if ok else 'CHECK FAILED'}]")
        if not ok:
            print(f"error: round-trip verification failed for {name}", file=sys.stderr)
            return 3

    print("-" * 72)
    print(f"re-encoded {n_pw} password(s); {len(staged) - n_pw} file(s) copied; "
          f"{len(skipped)} skipped")

    if args.dry_run:
        print("\n(dry run — no zip written)")
        return 0

    out = os.path.abspath(os.path.expanduser(args.out or os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        f"rustdesk-migration-{_dt.date.today().isoformat()}.zip")))
    readme = _README.format(target_id=args.machine_id)
    manifest_txt = ("RustDesk migration manifest\n"
                    f"generated : {_dt.datetime.now().isoformat(timespec='seconds')}\n"
                    f"target id : {args.machine_id}\n\n" + "\n".join(manifest) + "\n")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for arcname, content in staged:
            z.writestr(arcname, content)
        z.writestr("README.txt", readme)
        z.writestr("MANIFEST.txt", manifest_txt)

    print(f"\nwrote {out}")
    if skipped:
        print("note: skipped (undecryptable on this machine): " + ", ".join(skipped))
    return 0


_README = """\
RustDesk saved-login migration
==============================

These peers/*.toml files hold your saved RustDesk connections, with each
password re-encrypted for THIS target machine (machine-id: {target_id}).

RustDesk never stores the plaintext password you typed -- each saved password
is SHA-256(password + remote_salt), a one-way hash that is all RustDesk needs
to authenticate and stays valid while the remote's password/salt is unchanged.

Install
-------
1. Close RustDesk completely on this PC.
2. Copy the `peers/` folder into your RustDesk config dir, merging with any
   existing peers (overwrite duplicates to take the migrated password):

     Linux  : ~/.config/rustdesk/peers/
     Windows: %APPDATA%\\RustDesk\\config\\peers\\
     macOS  : ~/Library/Preferences/com.carriez.RustDesk/peers/

3. Start RustDesk. Saved peers should connect without a password prompt.

If a connection still prompts, that remote's password/salt changed since it
was saved -- enter it once and RustDesk re-saves it.
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rdmigrate.py",
                                description="Migrate saved RustDesk peer logins to another PC.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp_id = sub.add_parser("id", help="detect this OS and print its RustDesk machine-id")
    sp_id.set_defaults(func=cmd_id)
    sp = sub.add_parser("pack", help="re-encrypt local peers for a target machine-id and build a zip")
    sp.add_argument("--machine-id", "-m", required=True, help="target PC machine-id (from `id` on that PC)")
    sp.add_argument("--out", "-o", help="output zip path (default: dated zip next to this script)")
    sp.add_argument("--source", "-s", help="RustDesk config dir (default: OS default or $RUSTDESK_CONFIG)")
    sp.add_argument("--local-id", help="override this machine's id used to decrypt (advanced)")
    sp.add_argument("--dry-run", "-n", action="store_true", help="preview without writing a zip")
    sp.set_defaults(func=cmd_pack)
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

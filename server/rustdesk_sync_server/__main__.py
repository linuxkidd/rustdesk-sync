"""Command line: python -m rustdesk_sync_server <command>

Settings come from the environment:
  RUSTDESK_SYNC_ORIGIN         public address, e.g. https://rustdesk-sync.example.com
  RUSTDESK_SYNC_DB             database file (default /data/rustdesk-sync.db)
  RUSTDESK_SYNC_HOST/_PORT     listen address (default 127.0.0.1:8080)
  RUSTDESK_SYNC_TRUSTED_PROXY  proxy IPs/networks whose X-Forwarded-For to believe
"""

import argparse
import os
import sys

from .db import DB


def main() -> int:
    p = argparse.ArgumentParser(prog="rustdesk_sync_server")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the server")
    sub.add_parser("setup-link", help="print a one-time link for adding a passkey "
                                      "(first sign-in, or if you lost yours)")
    sp = sub.add_parser("remove-passkeys", help="remove all passkeys and sign everyone out")
    sp.add_argument("--yes", action="store_true", required=True)
    sp = sub.add_parser("reset-vault", help="delete all synced records and keys; PCs must pair again")
    sp.add_argument("--yes", action="store_true", required=True)
    sp = sub.add_parser("backup", help="write a consistent copy of the database")
    sp.add_argument("file")
    a = p.parse_args()

    origin = os.environ.get("RUSTDESK_SYNC_ORIGIN", "").rstrip("/")
    if a.cmd in ("serve", "setup-link") and not origin:
        print("set RUSTDESK_SYNC_ORIGIN, e.g. https://rustdesk-sync.example.com", file=sys.stderr)
        return 2
    os.umask(0o077)
    db = DB(os.environ.get("RUSTDESK_SYNC_DB", "/data/rustdesk-sync.db"))
    if a.cmd == "serve":
        import uvicorn
        from .app import create_app
        proxies = os.environ.get("RUSTDESK_SYNC_TRUSTED_PROXY", "")
        uvicorn.run(create_app(db, origin), host=os.environ.get("RUSTDESK_SYNC_HOST", "127.0.0.1"),
                    port=int(os.environ.get("RUSTDESK_SYNC_PORT", "8080")), server_header=False,
                    proxy_headers=bool(proxies), forwarded_allow_ips=proxies or None,
                    workers=1)  # sign-in challenges live in memory
    elif a.cmd == "setup-link":
        print(f"Open this within 15 minutes (works once):\n\n  {origin}/setup#{db.new_setup_code()}\n")
    elif a.cmd == "remove-passkeys":
        with db.tx():
            db.run("DELETE FROM passkeys")
            db.audit("server", "all passkeys removed")
        print("done; run setup-link to add a new one")
    elif a.cmd == "reset-vault":
        db.reset_vault()
        print("done; run `rustdesk-sync connect` on each PC")
    elif a.cmd == "backup":
        os.close(os.open(a.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        os.unlink(a.file)
        db.run("VACUUM INTO ?", a.file)
        print(f"wrote {a.file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

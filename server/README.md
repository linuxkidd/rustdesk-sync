# rustdesk-sync server

Stores encrypted peer records and decides which PCs may sync. One user, one
container, one SQLite file. It never has the key to the records.

## Install

You need a hostname with a valid HTTPS certificate. Choose it for good:
passkeys are tied to it, and changing it means setting them up again.

```
podman build -t rustdesk-sync-server server/
```

Copy `deploy/rustdesk-sync-server.container` to `/etc/containers/systemd/`, set
`RUSTDESK_SYNC_ORIGIN` to your address, and put `deploy/nginx.conf` (or your own HTTPS
proxy) in front. Then:

```
systemctl daemon-reload && systemctl start rustdesk-sync-server
podman exec rustdesk-sync-server python -m rustdesk_sync_server setup-link
```

Open the link it prints, create a passkey, then add a second one on another
device. Nobody can register through the web without such a link.

If the proxy runs in a container too, `127.0.0.1` is the wrong address for it:
put both on one podman network and proxy to `http://rustdesk-sync-server:8080`.

## Look after it

All with `podman exec rustdesk-sync-server python -m rustdesk_sync_server …`:

| Command | Use |
|---|---|
| `setup-link` | Lost your passkeys: prints a new one-time link |
| `remove-passkeys --yes` | A passkey may be compromised: removes them all, ends all sessions |
| `backup /data/backup.db` | Consistent copy of the database (won't overwrite) |
| `reset-vault --yes` | Delete all records and keys; every PC pairs again |

After restoring a backup made *before* the last key change, PCs refuse to sync:
run `reset-vault --yes`, then `connect` on each PC. No logins are lost, as
every PC has its own copy.

To update, pull the code, rebuild the image and restart. Rebuild now and then
anyway to pick up security fixes.

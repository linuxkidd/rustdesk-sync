# rustdesk-migrator

Move your saved **RustDesk** peer logins from one PC to another, without
re-typing passwords.

## Important: these are hashes, not plaintext

RustDesk never stores the plaintext password you typed. For each "remember
password" peer it stores `SHA-256(password + remote_salt)` — a one-way hash —
then obfuscates it with libsodium secretbox using a key derived from the
machine's **machine-id**. So:

- The original passwords **cannot** be recovered (SHA-256 is one-way).
- The stored hash **is** what RustDesk sends to authenticate and stays valid
  while each remote's password/salt is unchanged, so logins are portable.
- The obfuscation is keyed to the machine-id, so peer files can't just be
  copied — they must be **re-encrypted for the target PC's id**. That's what
  this tool does.

## Usage

Requires Python 3.11+ and libsodium (PyNaCl is used if installed, otherwise
`libsodium.so`/`.dylib`/`.dll` via ctypes). The `id` command needs neither.

**1. On the NEW PC** — get its machine-id:

```
python3 rdmigrate.py id
```

**2. On the OLD PC** (the one with the saved connections) — build the zip:

```
python3 rdmigrate.py pack --machine-id <TARGET_ID>
python3 rdmigrate.py pack --machine-id <TARGET_ID> --dry-run   # preview first
```

Options: `--out <zip>`, `--source <rustdesk config dir>` (default
`~/.config/rustdesk` or `$RUSTDESK_CONFIG`), `--local-id <id>` (advanced).

**3.** Send the zip to the new PC, close RustDesk there, and extract the
`peers/` folder into its config dir (see `README.txt` inside the zip for the
exact path per OS). Start RustDesk — saved peers connect without a prompt.

If a peer still prompts, that remote's password/salt changed since it was
saved; enter it once and RustDesk re-saves it.

## machine-id per OS

- Linux: `/etc/machine-id`
- Windows: `HKLM\SOFTWARE\Microsoft\Cryptography\MachineGuid`
- macOS: `IOPlatformUUID` (from `ioreg`)

The key is the raw id string's bytes, truncated/zero-padded to 32 bytes —
matching RustDesk's `get_uuid()` + secretbox key derivation.

---

# rdsync — continuous multi-PC sync

Where `rdmigrate` is a one-shot copy, `rdsync.py` is a daemon that keeps saved
peer logins in sync across all your machines through a shared backend.

## How it works

RustDesk's peer password is `SHA-256(password + remote_salt)` obfuscated with
the local machine-id. That hash is machine-neutral, so rdsync stores a
**canonical record per peer** in the backend:

```
{ peer_id, password_hash (hex), fields{portable settings},
  updated_at, origin, deleted }
```

Each PC watches its own `peers/` dir, pushes changes as records, and on pull
**re-encrypts the hash with its own machine-id** before writing the peer file.
The machine-encrypted blobs never leave each machine — only the hash and a
whitelist of portable settings cross the backend. Conflicts resolve
last-writer-wins by `updated_at`; deletions mirror (guarded by
`max_delete_per_cycle`).

Shared code with the migrator lives in `rdcore.py`.

## Backends

- **file** — one `<id>.json` per peer in a directory you share by other means
  (Syncthing, NFS, …). No dependencies; also used by the test suite.

## Running

```
python3 rdsync.py once      # single reconcile pass (great for testing / cron)
python3 rdsync.py run       # daemon: poll loop
python3 rdsync.py status    # show local peers / remote records / sync state
python3 rdsync.py once -n   # dry run: log actions, change nothing
```

**Linux service:** edit the path in `systemd/rdsync.service`, then:

```
cp systemd/rdsync.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now rdsync.service
journalctl --user -u rdsync -f
```

**macOS service (launchd):**

```
./launchd/install-macos.sh            # install + start (runs as your user)
./launchd/install-macos.sh uninstall  # stop + remove
tail -f ~/Library/Logs/rdsync.log
```

It fills `launchd/com.rustdesk.rdsync.plist` with your `python3` path and loads
it as a LaunchAgent (`com.rustdesk.rdsync`), restarting on crash.

**Windows service (Task Scheduler):**

```
powershell -ExecutionPolicy Bypass -File windows\install-rdsync.ps1
powershell -ExecutionPolicy Bypass -File windows\install-rdsync.ps1 -Uninstall
```

Registers a task `rdsync` that runs `rdsync.py run` at logon via `pythonw.exe`
(no console window) and restarts on failure, as the current user. Because
`pythonw` has no console, set `log_file` in `rdsync.toml` to capture output.

## Notes & caveats

- **Clock skew** drives last-writer-wins — keep the PCs on NTP.
- Writing peer files while RustDesk is running is fine (it reads them on
  connect), but RustDesk may rewrite a file on exit; rdsync compares the
  *decrypted* hash + settings, not raw bytes, so this doesn't cause loops.
- Only the whitelisted settings in `rdcore.DEFAULT_SYNC_FIELDS` sync; extend
  the list via `sync_fields` in the config.
- `max_delete_per_cycle` aborts a cycle that would delete too many peers at
  once — a safety net against a backend glitch wiping your fleet.
- It still can't recover plaintext passwords — same one-way-hash reason as the
  migrator.


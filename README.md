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

# rdsync — keep peers in sync across PCs

`rdsync.py` runs on each PC and syncs every RustDesk peer, with or without a
saved password, through a small server you host ([server/](server/README.md)).
Peers are encrypted on your PCs. The server can't read them.

## Set up

Each PC needs Python 3.11+ and libsodium. Most Linux systems have it; on
Windows and macOS run `python -m pip install pynacl`, using the same Python that
will run the service.

1. Install the [server](server/README.md) and sign in to its dashboard.
2. For each PC, create a machine token there, then on that PC run

   ```
   python3 rdsync.py connect https://rdsync.example.com
   ```

   The first PC creates the sync key. Each later one shows a pairing code: enter
   it on a PC that's already approved with `python3 rdsync.py approve`.
3. On one PC, run `python3 rdsync.py recovery-key` and store the key offline. It
   is the only way back in if you lose every PC.
4. Check with `python3 rdsync.py once -n` (changes nothing), then install the
   service below.

## Commands

```
rdsync.py once [-n]      one sync pass (-n: only show what it would do)
rdsync.py run            keep syncing; this is what the service runs
rdsync.py status         list peers on this PC and on the server
rdsync.py connect URL    connect this PC, or give it a new token
rdsync.py approve        let a waiting PC in
rdsync.py recovery-key   create or replace the recovery key
rdsync.py recover        after connect: let this PC in with the recovery key
rdsync.py rotate-key     change the sync key now
```

## Security

- **Sync key.** Shared by the approved PCs, never sent to the server. Records
  are encrypted with it and filed under scrambled ids.
- **Machine token.** Lets a PC talk to the server. By itself it can't decrypt
  anything; approval gives the PC the sync key. The pairing code lets the two PCs
  verify each other, so even a hacked server can't slip in a PC or a key.
- **Revoking.** The token stops working at once, and the next approved PC to sync
  replaces the sync key. **A revoked PC keeps the logins it already has.** If it
  was stolen, change the RustDesk passwords on the machines it could reach.
- **What the server can see.** Your PCs' names and addresses, when they sync, and
  how many peers you have. A hacked server could also delete or withhold records;
  your PCs would put back what they have.
- **On each PC**, `identity.json` in the rdsync config folder holds the token and
  keys, readable only by you. Anyone who can read it can read your RustDesk
  config too.

## How changes merge

A change made on one PC overrides what that PC had already seen, whatever the
clocks say. If two PCs change the same peer before syncing, the newer edit wins,
and an edit beats a deletion. When a PC first joins, a peer with a saved password
is never replaced by one without. Files that can't be read are left alone.

The `file` backend syncs through a shared folder instead of a server. It is
**not encrypted**, and the hashes in it are enough to log in.

## Run as a service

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

## Tests

```
python3 tests/test_sync.py                      # merge rules, no dependencies
pip install -r tests/requirements.txt           # for the other two
python3 tests/test_server.py
python3 tests/test_dashboard.py
```

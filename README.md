# rustdesk-sync

Two tools for your saved RustDesk connections: `rdmigrate` copies them to another
PC once, and [`rustdesk-sync`](#rustdesk-sync--keep-peers-in-sync-across-pcs) keeps them in sync
across all your PCs.

# rdmigrate — one-time copy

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

# rustdesk-sync — keep peers in sync across PCs

`rustdesk_sync.py` runs on each PC and syncs every RustDesk peer, with or without a
saved password, through a small server you host ([server/](server/README.md)).
Peers are encrypted on your PCs. The server can't read them.

## Set up

**Windows and macOS:** use the standalone program, which needs nothing else
installed ([how to build it](#building-the-standalone-program)). Unzip it
somewhere permanent, and follow the README inside about the "unknown publisher"
warning.

**Linux, or running from source:** needs Python 3.11+ and libsodium, which most
Linux systems have. Elsewhere: `python -m pip install pynacl truststore`.

Below, `rustdesk-sync` stands for `.\rustdesk-sync.exe` on Windows, `./rustdesk-sync` on macOS, or
`python3 rustdesk_sync.py` from source.

1. Install the [server](server/README.md) and sign in to its dashboard.
2. For each PC, create a machine token there, then on that PC run

   ```
   rustdesk-sync connect https://rustdesk-sync.example.com
   ```

   The first PC creates the sync key. Each later one shows a pairing code: enter
   it on a PC that's already approved with `rustdesk-sync approve`.
3. On one PC, run `rustdesk-sync recovery-key` and store the key offline. It
   is the only way back in if you lose every PC.
4. Check with `rustdesk-sync once -n` (changes nothing), then run
   `rustdesk-sync service install` to keep it running in the background.

## Commands

```
rustdesk-sync connect URL       connect this PC, or give it a new token
rustdesk-sync approve           let a waiting PC in
rustdesk-sync once [-n]         one sync pass (-n: only show what it would do)
rustdesk-sync status            list peers on this PC and on the server
rustdesk-sync service install   sync in the background, starting at login
                         (also: service uninstall, service status)
rustdesk-sync recovery-key      create or replace the recovery key
rustdesk-sync recover           after connect: let this PC in with the recovery key
rustdesk-sync rotate-key        change the sync key now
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
- **On each PC**, `identity.json` in the rustdesk-sync config folder holds the token and
  keys, readable only by you. Anyone who can read it can read your RustDesk
  config too.

## How changes merge

A change made on one PC overrides what that PC had already seen, whatever the
clocks say. If two PCs change the same peer before syncing, the newer edit wins,
and an edit beats a deletion. When a PC first joins, a peer with a saved password
is never replaced by one without. Files that can't be read are left alone.

The `file` backend syncs through a shared folder instead of a server. It is
**not encrypted**, and the hashes in it are enough to log in.

## The background service

`rustdesk-sync service install` runs it as you, not as an administrator: a systemd user
service (`rustdesk-sync`) on Linux, a LaunchAgent (`com.linuxkidd.rustdesk-sync`) on
macOS, a Scheduled Task (`rustdesk-sync`) on Windows. It runs
from wherever the program is, so run it again if you move the folder.

Logs: `journalctl --user -u rustdesk-sync` (Linux), `~/Library/Logs/rustdesk-sync.log` (macOS),
`%APPDATA%\rustdesk-sync\rustdesk-sync.log` (Windows).

## Building the standalone program

It has to be built on the OS it's for. Either:

- **GitHub Actions:** push this repository to GitHub and run the *build* workflow
  from the Actions tab. It builds and tests Windows (x64) and macOS (Apple
  silicon and Intel). Pushing a tag such as `v0.1.0` also publishes a release.
- **By hand,** on a Windows PC or Mac with Python:

  ```
  python -m pip install -r build-requirements.txt
  python build.py
  ```

The programs aren't code-signed, so Windows and macOS warn about them. Avoiding
that takes a paid certificate (Windows) or Apple Developer account (macOS).

## Tests

```
python3 tests/test_sync.py                      # no dependencies
python3 tests/test_service.py
pip install -r tests/requirements.txt           # for the other two
python3 tests/test_server.py
python3 tests/test_dashboard.py
```

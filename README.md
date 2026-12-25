# rustdesk-sync

`rustdesk_sync.py` runs on each PC and syncs every RustDesk peer, with or without a
saved password, through a small server you host ([server/](server/README.md)).
Peers are encrypted on your PCs. The server can't read them.

## Set up

Install the program from the [releases page](https://github.com/linuxkidd/rustdesk-sync/releases):

- **Windows:** open the `.msi`. It needs no administrator rights. The window opens
  by itself, and is in the Start menu.
- **macOS:** open the `.dmg`, drag rustdesk-sync onto Applications, and open it
  there. To use the commands below in Terminal: `sudo ln -s
  /Applications/rustdesk-sync.app/Contents/MacOS/rustdesk-sync /usr/local/bin/`
- **Fedora:** `sudo dnf install ./rustdesk-sync-*.rpm`
- **Debian 12+, Ubuntu 24.04+:** `sudo apt install ./rustdesk-sync_*.deb`

The programs aren't code-signed. If Windows says it protected your PC, choose
*More info*, *Run anyway*. If macOS refuses to open the app, choose *Done*, then
*Open Anyway* in System Settings > Privacy & Security.

From source, use `python3 rustdesk_sync.py` for `rustdesk-sync` below. It needs
Python 3.11+ and libsodium, or `python -m pip install pynacl truststore`.

### With the window

Install the [server](server/README.md) first. Then, on each PC:

1. In the server's dashboard, create a machine token for the PC.
2. Open rustdesk-sync, and enter the server's address and the token.
3. The first PC offers to create a recovery key: store it offline. Every later PC
   shows a code to enter on a PC that already syncs, under *Approve a PC*.
4. Under *Status*, turn on background sync. It first says what it will do.

### With commands

`rustdesk-sync setup` asks for what it needs and does steps 2 and 4 below.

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

## Window and tray icon

While background sync is on, an icon in the tray (menu bar on macOS) shows how
it's going: blue is fine, grey is paused or off, an orange dot needs a look. Its
menu can sync now, pause, approve a PC and open the window. Opening rustdesk-sync
again always shows the window. *Quit* stops syncing until you next log in.

A notification appears when a PC is waiting for approval, or when deletions are on
hold because more than a few peers disappeared at once.

On Linux, the window needs Tk for Python, and the icon needs AppIndicator; the
packages bring both along. GNOME shows such icons only with the
[AppIndicator extension](https://extensions.gnome.org/extension/615/appindicator-support/).
Everything also works without a desktop, using the commands.

## Commands

```
rustdesk-sync gui               open the window
rustdesk-sync setup             connect this PC, step by step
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
  keys. It's encrypted with a random key kept in the system keychain: Windows
  Credential Manager, the macOS login keychain, or GNOME Keyring/KWallet through
  `secret-tool`. A copied file or backup is useless without it. Programs running
  as you can still get at the keys, and at RustDesk's own files.
  Without a usable keychain, the file is stored unencrypted, readable only by
  you, and the client says so. While the keychain is locked, syncing waits.
  `keychain = false` in the [settings](rustdesk-sync.example.toml) turns this off.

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
macOS, a Scheduled Task (`rustdesk-sync`) on Windows.

To update, install the new version over the old one; the service restarts itself.
Before removing the program on Linux or macOS, run `rustdesk-sync service
uninstall`. The Windows uninstaller does that for you. Your settings and
`identity.json` are left in the config folder.

Logs: `journalctl --user -u rustdesk-sync` (Linux), `~/Library/Logs/rustdesk-sync.log` (macOS),
`%APPDATA%\rustdesk-sync\rustdesk-sync.log` (Windows).

## Building the installers

Each has to be built on the OS it's for. The *build* workflow on GitHub Actions
builds and tests all of them; pushing a tag such as `v0.3.0` also publishes a
release. By hand, `build.py` says what it needs.

## Tests

```
python3 tests/test_sync.py                      # no dependencies
python3 tests/test_service.py
python3 tests/test_control.py
pip install -r tests/requirements.txt           # for the others
python3 tests/test_server.py
python3 tests/test_keychain.py
python3 tests/test_window.py                    # opens windows
python3 tests/test_dashboard.py
```

# rustdesk-sync

Keeps the peers of every RustDesk client you use in sync, with or without a saved
password, through a small server you host. Peers are encrypted on your PCs. The
server can't read them.

**New here? [GETTING-STARTED.md](GETTING-STARTED.md) sets up the server and two
PCs, step by step, with screenshots.**

## Set up

Install the program from the [releases page](https://github.com/linuxkidd/rustdesk-sync/releases):

- **Windows:** open the `.msi`. It needs no administrator rights. The window opens
  by itself, and is in the Start menu.
- **macOS** (Apple silicon): open the `.dmg`, drag rustdesk-sync onto Applications, and open it
  there. If you'd like to easily use the command line interface (instead of the GUI), run the
  following in the Terminal: `sudo ln -s /Applications/rustdesk-sync.app/Contents/MacOS/rustdesk-sync /usr/local/bin/`
- **Fedora:** `sudo dnf install ./rustdesk-sync-*.rpm`
- **Debian 12+, Ubuntu 24.04+:** `sudo apt install ./rustdesk-sync_*.deb`

The programs aren't code-signed. If Windows says it protected your PC, choose
*More info*, *Run anyway*. If macOS refuses to open the app, choose *Done*, then
*Open Anyway* in System Settings > Privacy & Security.

From source, use `python3 client/rustdesk_sync.py` for `rustdesk-sync` below. It needs
Python 3.11+ and libsodium, or `python -m pip install pynacl truststore`.

### With commands instead of the window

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

Windows 11 puts new icons behind the `^` in the taskbar; drag it out to always see it.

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
- **What the server can see.** Your PCs' names and addresses, when they sync,
  how many peers you have, and when one was changed or used, but not which. A hacked server could also delete or withhold records;
  your PCs would put back what they have.
- **On each PC**, `identity.json` in the rustdesk-sync config folder holds the token and
  keys. It's encrypted with a random key kept in the system keychain: Windows
  Credential Manager, the macOS login keychain, or GNOME Keyring/KWallet through
  `secret-tool`. A copied file or backup is useless without it. Programs running
  as you can still get at the keys, and at RustDesk's own files.
  Without a usable keychain, the file is stored unencrypted, readable only by
  you, and the client says so. While the keychain is locked, syncing waits.
  `keychain = false` in the [settings](client/rustdesk-sync.example.toml) turns this off.

## How changes merge

A change made on one PC overrides what that PC had already seen, whatever the
clocks say. If two PCs change the same peer before syncing, the newer edit wins,
and an edit beats a deletion. When a PC first joins, a peer with a saved password
is never replaced by one without. Files
that can't be read are left alone.

RustDesk lists the peers you used last first. Those dates sync too, so the order
is about the same on every PC. Using a peer never overrides a change to it.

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
`%APPDATA%\rustdesk-sync\rustdesk-sync.log` (Windows). `history.log`, next to
`identity.json`, records approvals and key changes made on this PC.

## What's where

| Folder | Contents |
|---|---|
| `client/` | The program, its window and tray icon, and what builds the installers |
| `lib/` | Modules those share: encryption, keychain, background service, talking to the server |
| `server/` | The server and its dashboard. It shares no code with the client |
| `docs/` | The screenshots, and the script that takes them |
| `tests/` | Tests, also for the installers |

## Building the installers

Each has to be built on the OS it's for. The *build* workflow on GitHub Actions
builds and tests all of them; pushing a tag such as `v0.4.0` also publishes a
release. By hand, `client/build.py` says what it needs.

## Tests

```
pip install -r tests/requirements.txt
python3 tests/all.py --dashboard     # all suites; opens windows
```

If the window or dashboard changes, retake the screenshots with `docs/screenshots.py`.

## License

[AGPL-3.0](LICENSE). You may use, change and share it. If you share a changed
version, or let others use one over a network, you must offer them its source.

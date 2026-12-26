**New in this version:** RustDesk lists the peers you used last first, and that order now follows you between PCs. Connecting to a peer on one PC moves it up on the others within a minute or two. Dates from before the update stay as they are, so the order settles as you use your peers.

Install it on every PC; the server needs no update. The server can now tell when a peer was used, but not which one.

| PC | Download | Install |
|---|---|---|
| Windows | [rustdesk-sync-@VERSION@-windows-x64.msi](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync-@VERSION@-windows-x64.msi) | Open it. No administrator rights needed. |
| Mac, Apple silicon | [rustdesk-sync-@VERSION@-macos-arm64.dmg](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync-@VERSION@-macos-arm64.dmg) | Open it and drag rustdesk-sync onto Applications, then open it there. |
| Mac, Intel | [rustdesk-sync-@VERSION@-macos-x64.dmg](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync-@VERSION@-macos-x64.dmg) | The same. |
| Fedora | [rustdesk-sync-@VERSION@-1.noarch.rpm](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync-@VERSION@-1.noarch.rpm) | `sudo dnf install ./rustdesk-sync-*.rpm` |
| Debian 12+, Ubuntu 24.04+ | [rustdesk-sync_@VERSION@-1_all.deb](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync_@VERSION@-1_all.deb) | `sudo apt install ./rustdesk-sync_*.deb` |

Then open rustdesk-sync and enter your server's address and a machine token from its dashboard. On a PC without a desktop, run `rustdesk-sync setup`.

The programs aren't code-signed, so the first time:
- **Windows** may show "Windows protected your PC": choose *More info*, then *Run anyway*.
- **macOS** refuses to open the app: choose *Done*, then *Open Anyway* in System Settings > Privacy & Security.

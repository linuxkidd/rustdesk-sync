**New in this version:** fixes from a code review.

- A deleted peer could come back if you ran `rustdesk-sync once` while background sync was on, or if the saved state couldn't be read for a moment.
- Clearer messages when the server's answer is cut off or garbled.
- Each PC now keeps a `history.log` of the approvals and key changes made on it.
- **Server:** many failed sign-ins can no longer push other entries out of the activity log. Update the server to get this; old and new versions work together.

There is no installer for Intel Macs. The last one is in [0.4.2](https://github.com/linuxkidd/rustdesk-sync/releases/tag/v0.4.2).

| PC | Download | Install |
|---|---|---|
| Windows | [rustdesk-sync-@VERSION@-windows-x64.msi](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync-@VERSION@-windows-x64.msi) | Open it. No administrator rights needed. |
| Mac, Apple silicon | [rustdesk-sync-@VERSION@-macos-arm64.dmg](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync-@VERSION@-macos-arm64.dmg) | Open it and drag rustdesk-sync onto Applications, then open it there. |
| Fedora | [rustdesk-sync-@VERSION@-1.noarch.rpm](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync-@VERSION@-1.noarch.rpm) | `sudo dnf install ./rustdesk-sync-*.rpm` |
| Debian 12+, Ubuntu 24.04+ | [rustdesk-sync_@VERSION@-1_all.deb](https://github.com/linuxkidd/rustdesk-sync/releases/download/v@VERSION@/rustdesk-sync_@VERSION@-1_all.deb) | `sudo apt install ./rustdesk-sync_*.deb` |

Then open rustdesk-sync and enter your server's address and a machine token from its dashboard. On a PC without a desktop, run `rustdesk-sync setup`.

The programs aren't code-signed, so the first time:
- **Windows** may show "Windows protected your PC": choose *More info*, then *Run anyway*.
- **macOS** refuses to open the app: choose *Done*, then *Open Anyway* in System Settings > Privacy & Security.

**New in this version:** rustdesk-sync is now licensed under the [AGPL-3.0](https://github.com/linuxkidd/rustdesk-sync/blob/main/LICENSE), and each installer includes the license. The program works the same as 0.4.2, so there's no need to hurry with this update.

There is no longer an installer for Intel Macs. On those, stay on [0.4.2](https://github.com/linuxkidd/rustdesk-sync/releases/tag/v0.4.2).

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

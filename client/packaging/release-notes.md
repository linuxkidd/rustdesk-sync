**New in this version:** a newly synced peer keeps the date it had on the PC that shared it, so RustDesk's list is sorted the same way there. Peers that were already synced keep their current dates. Install it on every PC; the server needs no update.

| PC | Download | Install |
|---|---|---|
| Windows | `.msi` | Open it. No administrator rights needed. |
| Mac, Apple silicon | `macos-arm64.dmg` | Open it and drag rustdesk-sync onto Applications, then open it there. |
| Mac, Intel | `macos-x64.dmg` | The same. |
| Fedora | `.rpm` | `sudo dnf install ./rustdesk-sync-*.rpm` |
| Debian 12+, Ubuntu 24.04+ | `.deb` | `sudo apt install ./rustdesk-sync_*.deb` |

Then open rustdesk-sync and enter your server's address and a machine token from its dashboard. On a PC without a desktop, run `rustdesk-sync setup`.

The programs aren't code-signed, so the first time:
- **Windows** may show "Windows protected your PC": choose *More info*, then *Run anyway*.
- **macOS** refuses to open the app: choose *Done*, then *Open Anyway* in System Settings > Privacy & Security.

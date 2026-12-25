| PC | Download | Install |
|---|---|---|
| Windows | `.msi` | Open it. No administrator rights needed. |
| Mac, Apple silicon | `macos-arm64.dmg` | Open it and drag rustdesk-sync onto Applications, then open it there. |
| Mac, Intel | `macos-x64.dmg` | The same. |
| Fedora | `.rpm` | `sudo dnf install ./rustdesk-sync-*.rpm` |
| Debian 12+, Ubuntu 24.04+ | `.deb` | `sudo apt install ./rustdesk-sync_*.deb` |

Then follow the setup window (Windows, Mac), or run `rustdesk-sync setup` (Linux).

The programs aren't code-signed, so the first time:
- **Windows** may show "Windows protected your PC": choose *More info*, then *Run anyway*.
- **macOS** refuses to open the app: choose *Done*, then *Open Anyway* in System Settings > Privacy & Security.

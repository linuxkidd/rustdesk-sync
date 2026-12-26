# Getting started

This guide sets up the server and two PCs, so that both have the same RustDesk
peers and saved logins. It uses a Windows PC and a Mac. Linux works the same way:
only the [install command](#linux) differs.

1. [Install the server](#1-install-the-server)
2. [Sign in to the dashboard](#2-sign-in-to-the-dashboard)
3. [Set up the first PC](#3-set-up-the-first-pc)
4. [Set up the second PC](#4-set-up-the-second-pc)
5. [Check that it works](#5-check-that-it-works)

**You need**

- A Linux server with [Podman](https://podman.io) 4.4 or newer, and nginx or
  another HTTPS proxy.
- A hostname for it with a valid certificate. This guide uses
  `rustdesk-sync.example.com`: put your own in its place everywhere. Choose it for
  good, because your passkeys only work with that name.
- RustDesk on both PCs, opened at least once.

## 1. Install the server

Run these on the server.

1. Get the code and build the image:

   ```
   git clone https://github.com/linuxkidd/rustdesk-sync.git
   cd rustdesk-sync
   sudo podman build -t rustdesk-sync-server server/
   ```

2. Install the service, with your address filled in:

   ```
   sudo cp server/deploy/rustdesk-sync-server.container /etc/containers/systemd/
   sudo sed -i 's/rustdesk-sync.example.com/YOUR.HOSTNAME/' /etc/containers/systemd/rustdesk-sync-server.container
   sudo systemctl daemon-reload
   sudo systemctl start rustdesk-sync-server
   ```

   It also starts by itself after a reboot.

3. Check that it runs. This should print `{"ok":true}`:

   ```
   curl http://127.0.0.1:8080/healthz
   ```

4. Put HTTPS in front. For nginx, copy
   [`server/deploy/nginx.conf`](server/deploy/nginx.conf) to
   `/etc/nginx/conf.d/rustdesk-sync.conf`, and set `server_name` and the two
   certificate paths in it. Then:

   ```
   sudo nginx -t && sudo systemctl reload nginx
   curl https://rustdesk-sync.example.com/healthz
   ```

   The answer should be `{"ok":true}` again. If it's a 502 error on Fedora, RHEL
   or similar, let nginx make connections: `sudo setsebool -P
   httpd_can_network_connect 1`.

If nginx runs in a container too, see the [server notes](server/README.md#install).

## 2. Sign in to the dashboard

You sign in with a passkey: your fingerprint, face, PIN or a security key. There
is no password.

1. On the server, ask for a setup link:

   ```
   sudo podman exec rustdesk-sync-server python -m rustdesk_sync_server setup-link
   ```

2. Open the link in your browser within 15 minutes. Name the passkey, choose
   **Create passkey**, and follow your browser's steps.

   <img src="docs/images/dashboard-1-passkey.png" width="600" alt="The page for creating a passkey, with a name field and a Create passkey button">

3. You're now in the dashboard. Choose **Add passkey** to add a second one, on
   another device if you can, so that losing one doesn't lock you out.

   <img src="docs/images/dashboard-2-empty.png" width="600" alt="The dashboard, with no machines yet and one passkey">

## 3. Set up the first PC

Start with the PC that has the most saved peers.

### Create its token

1. In the dashboard, choose **New machine token**. Name it after the PC, and
   choose **Create token**.

   <img src="docs/images/dashboard-3-new-machine.png" width="600" alt="Creating a machine token named office-pc">

2. Choose **Copy token**. It's shown only once. You can ignore the command below
   it: that's for setting up without the window.

   <img src="docs/images/dashboard-4-token.png" width="600" alt="The new token, with a Copy token button">

### Install and connect

1. On the PC, download the `.msi` from the
   [releases page](https://github.com/linuxkidd/rustdesk-sync/releases) and open
   it. If Windows says it protected your PC, choose **More info**, then **Run
   anyway**: the program isn't code-signed.

2. The rustdesk-sync window opens. Enter your server's address, paste the token,
   and choose **Connect**.

   <img src="docs/images/windows-1-connect.png" width="450" alt="The Connect this PC page, with the server address and token filled in">

3. The first PC gets a recovery key. **Write it down or print it, and keep it
   offline.** It's the only way back in if you lose all your PCs. Then choose
   **I've stored it**.

   <img src="docs/images/windows-2-recovery-key.png" width="450" alt="The recovery key, shown once">

4. Under **Status**, choose **Turn on**. It says what the first sync will do:
   choose **OK**.

   <img src="docs/images/windows-3-off.png" width="450" alt="The Status page while background sync is off, with a Turn on button">

5. After a few seconds it says *Up to date*. You can close the window: syncing
   goes on in the background, and starts when you log in.

   <img src="docs/images/windows-4-on.png" width="450" alt="The Status page, up to date with 12 peers">

The tray icon shows how it's going. Windows 11 hides it behind the `^`: drag it
onto the taskbar to always see it. Right-click it for the menu.

<img src="docs/images/windows-tray.png" width="207" alt="The tray icon's menu, with Sync now, Pause, Approve a PC, Settings and Quit until next login">

## 4. Set up the second PC

### Install and connect

1. In the dashboard, create a second token, named after this PC. Every PC needs
   its own.

2. On the Mac, download the `.dmg` from the
   [releases page](https://github.com/linuxkidd/rustdesk-sync/releases):
   it needs a Mac with Apple silicon (M1 or newer). Open it, and drag
   rustdesk-sync onto Applications.

   <img src="docs/images/mac-0-dmg.png" width="450" alt="The disk image, with an arrow from rustdesk-sync to the Applications folder">

3. Open rustdesk-sync from Applications. macOS refuses the first time, because the
   app isn't code-signed. Choose **Done**, then **Open Anyway** in System Settings >
   Privacy & Security.

4. Enter the same server address and this PC's token, and choose **Connect**.

   <img src="docs/images/mac-1-connect.png" width="450" alt="The Connect this PC page on the Mac">

5. This time it shows a code, which you can select or copy with the **Copy** button.
   Leave the window open.

   <img src="docs/images/mac-2-code.png" width="450" alt="The Approve this PC page, showing a pairing code">

### Approve it from the first PC

The new PC has no access to your logins until a PC that's already set up lets it
in. The dashboard can't do this. The code proves to both PCs that they're
talking to each other, and not to someone in between.

1. On the first PC, you get a notification, and the window shows who is waiting.
   Choose **Approve…**. If it doesn't show yet, open the **Approve a PC** tab.

   <img src="docs/images/windows-5-waiting.png" width="450" alt="The Status page, saying macbook is waiting for approval">

2. Check that it's the name of your new PC. Enter the code it shows, and choose
   **Approve**.

   <img src="docs/images/windows-6-approve.png" width="450" alt="The Approve a PC page, with the code filled in">

3. It confirms that the PC is approved.

   <img src="docs/images/windows-7-approved.png" width="450" alt="The Approve a PC page, saying macbook is approved and will start syncing">

### Turn on syncing

Within a few seconds, the new PC's window moves on by itself. Under **Status**,
choose **Turn on**, then **OK**. The icon is in the menu bar, at the top of the
screen.

<img src="docs/images/mac-3-on.png" width="450" alt="The Status page on the Mac, up to date with 12 peers">

The dashboard now shows both PCs as approved.

<img src="docs/images/dashboard-6-approved.png" width="600" alt="The dashboard, with both machines approved">

## 5. Check that it works

1. On the second PC, open RustDesk. The first PC's peers should be in its list. If
   they aren't, quit RustDesk and open it again.
2. Connect to one that has a saved password. It should log in without asking.

From now on, a peer you add, change or delete on one PC follows on the other
within a minute or two. Peers whose password isn't saved sync too, but still ask
for it.

For more PCs, repeat step 4. Any PC that's already set up can approve the next.

## Linux

Download the package from the
[releases page](https://github.com/linuxkidd/rustdesk-sync/releases), then:

| | |
|---|---|
| Fedora | `sudo dnf install ./rustdesk-sync-*.rpm` |
| Debian 12+, Ubuntu 24.04+ | `sudo apt install ./rustdesk-sync_*.deb` |

Open rustdesk-sync from the app menu, and go on as above. GNOME shows the tray icon
only with the
[AppIndicator extension](https://extensions.gnome.org/extension/615/appindicator-support/).
Without a desktop, run `rustdesk-sync setup`.

## If something goes wrong

| Problem | What to do |
|---|---|
| *this machine token is not valid* | Create a new one with **New token** next to the PC in the dashboard, and paste all of it. |
| *can't reach the server* | Open the server's address in a browser on that PC. If that fails too, check DNS, the VPN and the certificate. |
| The setup link doesn't work | It works once, for 15 minutes. Run `setup-link` again. |
| You lost your passkeys | Run `setup-link` on the server to add a new one. |
| A PC is lost or stolen | Choose **Revoke** next to it in the dashboard. It keeps the logins it already has, so change the passwords of the machines it could reach. |
| No other PC can approve the new one | Choose **Use the recovery key…** under the code. |
| Deletions are on hold | More than five peers disappeared at once. Check the list under **Review…** before you confirm. |

The [README](README.md) explains the commands, the settings and how your logins
are protected. The [server notes](server/README.md) cover backups and updates.

#!/usr/bin/env python3
"""Take the screenshots for GETTING-STARTED.md, with made-up data.

    SHOTS=folder python docs/screenshots.py server    the dashboard (needs Playwright)
    SHOTS=folder python docs/screenshots.py client    the window, looking as it does on
                                                      this OS (needs Tk, Pillow, a screen)

The build workflow runs the second one on Windows and macOS: see its
screenshots-* files. Nothing on this PC is connected or changed.
"""
import glob
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
SHOTS = os.environ["SHOTS"]
ADDRESS = "https://rustdesk-sync.example.com"
FIRST, SECOND = "office-pc", "macbook"
# Samples, so that the pictures agree with each other and hold no real codes.
TOKEN = "rds_EXAMPLE-copy-the-one-you-see-on-your-screen"
PAIRING = "H4TK-9QWM-2XZB-7PDR-5CVN"
RECOVERY = "EXAM-PLE0-0000-1111-2222-3333-4444-5555-6666-7777"


def server():
    import test_dashboard
    from helpers import PC, rdvault
    from playwright.sync_api import expect

    class Dashboard(test_dashboard.DashboardTest):
        def setUp(self):
            super().setUp()
            self.page = self.browser.new_page(viewport={"width": 900, "height": 640}, device_scale_factor=1.5)
            self.add_device()

        def shot(self, name):
            self.page.screenshot(path=os.path.join(SHOTS, f"dashboard-{name}.png"))

        def add_machine(self, name, shots=False):
            p = self.page
            p.get_by_role("button", name="New machine token").click()
            p.get_by_label("Name", exact=False).last.fill(name)
            if shots:
                self.shot("3-new-machine")
            p.get_by_role("button", name="Create token").click()
            expect(p.locator("#token-dialog")).to_be_visible()
            token = p.locator("#token").inner_text()
            if shots:
                p.evaluate("([t, c]) => { document.querySelector('#token').textContent = t;"
                           "document.querySelector('#command').textContent = c }",
                           [TOKEN, f"rustdesk-sync connect {ADDRESS}"])
                self.shot("4-token")
            p.get_by_role("button", name="Done").click()
            return token

        def test_pictures(self):
            p = self.page
            p.goto(f"{self.s.url}/setup#{self.s.db.new_setup_code()}")
            p.get_by_label("Name this passkey").fill("Phone")
            self.shot("1-passkey")
            p.get_by_role("button", name="Create passkey").click()
            expect(p.get_by_role("heading", name="Machines")).to_be_visible()
            self.shot("2-empty")
            a, b = PC(self.root, "a"), PC(self.root, "b")
            for n in range(12):
                a.write(f"1234567{n:02}", b"1" * 32)
            a.connect(self.s.url, self.add_machine(FIRST, True))
            rdvault.create_recovery_key(a.vault)
            a.sync()
            code = b.connect(self.s.url, self.add_machine(SECOND))
            p.reload()
            expect(self.machine(SECOND)).to_contain_text("Waiting")
            self.shot("5-waiting")
            a.approve(code)
            b.sync()
            p.reload()
            expect(self.machine(SECOND)).to_contain_text("Approved")
            self.shot("6-approved")
    return Dashboard


def client():
    if sys.platform == "darwin":
        for dmg in glob.glob(os.path.join(ROOT, "dist", "*.dmg")):
            from PIL import ImageGrab
            subprocess.run(["open", dmg], check=True)
            time.sleep(8)
            ImageGrab.grab().save(os.path.join(SHOTS, "guide-0-dmg.png"))
            subprocess.run(["hdiutil", "detach", "/Volumes/rustdesk-sync"], check=False)
    import test_window  # makes the next one importable
    import rdcontrol
    test_window.SHOTS = SHOTS

    class Client(test_window.WindowTest):
        def picture(self, w, name):
            self.shot(w, "guide-" + name)

        def fill(self, w, name):
            """Show the sample address, then connect to the real one."""
            self.until(w, lambda: hasattr(w, "server"))
            for text, token in ((ADDRESS, TOKEN), (self.s.url, self.s.token(name))):
                w.server.delete(0, "end")
                w.server.insert(0, text)
                w.token.delete(0, "end")
                w.token.insert(0, token)
                if text == ADDRESS:
                    self.picture(w, name + "-1-connect")
            w.connect_button.invoke()

        def show_address(self, w):
            self.until(w, lambda: w.connected["text"] and w.service_on is not None)
            w.connected["text"] = f"Connected to {ADDRESS}"

        def test_pictures(self):
            for n in range(12):
                self.a.write(f"1234567{n:02}", b"1" * 32)
            w = self.open(self.a)
            self.fill(w, FIRST)
            self.until(w, lambda: hasattr(w, "recovery_code"))
            self.show_address(w)
            e = w.recovery_code
            e.state(["!readonly"])
            e.delete(0, "end")
            e.insert(0, RECOVERY)
            e.state(["readonly"])
            size = w.root.geometry().split("+")[0]
            w.root.geometry("680x451")  # so that nothing else shows beside the dialog
            self.picture(w, FIRST + "-2-recovery-key")
            w.root.geometry(size)
            w.recovery_dialog.destroy()
            self.picture(w, FIRST + "-3-off")
            self.a.sync()
            self.turned_on(w, self.a)
            self.picture(w, FIRST + "-4-on")

            v = self.open(self.b)
            with mock.patch("rdvault.format_code", return_value=PAIRING):  # the window keeps refreshing it
                self.fill(v, SECOND)
                self.until(v, lambda: hasattr(v, "code") and v.code["text"])
                self.picture(v, SECOND + "-2-code")
            code = self.b.vault.id["code"]

            self.ctl.write_status(state="ok", message="", synced=time.time(), peers=12, pending=[SECOND], held=[])
            self.until(w, lambda: w.shown.get("pending"))
            self.picture(w, FIRST + "-5-waiting")
            w.main.select(w.pages["approve"])
            w.approve_entry.insert(0, PAIRING)
            self.picture(w, FIRST + "-6-approve")
            w.approve_entry.delete(0, "end")
            w.approve_entry.insert(0, code)
            w.approve_button.invoke()
            self.until(w, lambda: "approved" in w.approved["text"])
            self.picture(w, FIRST + "-7-approved")
            self.until(v, lambda: v.main is not None)
            self.b.sync()
            self.turned_on(v, self.b)
            self.show_address(v)
            self.picture(v, SECOND + "-3-on")

        def turned_on(self, w, pc):
            self.installed = True
            self.ctl = rdcontrol.Control(pc.cfg.state_dir)
            lock = self.ctl.acquire("service")
            self.addCleanup(lock.close)
            self.ctl.write_status(state="ok", message="", synced=time.time(), peers=12, pending=[], held=[])
            w.check_service()
            self.until(w, lambda: w.service_on and "starts when" in w.service_text["text"])
    return Client


if __name__ == "__main__":
    case = {"server": server, "client": client}[sys.argv[1]]()
    result = unittest.TextTestRunner().run(case("test_pictures"))
    sys.exit(not result.wasSuccessful())

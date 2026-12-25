"""The dashboard in headless Chromium with a virtual passkey device.
Needs: pip install playwright && playwright install chromium-headless-shell"""
import os
import shutil
import tempfile
import time
import unittest

from helpers import PC, LiveServer, rdvault

from playwright.sync_api import expect, sync_playwright

SHOTS = os.environ.get("SCREENSHOTS")
H1 = b"1" * 32


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.s = LiveServer(os.path.join(self.root, "rustdesk-sync.db"))
        self.addCleanup(self.s.stop)
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        self.browser = pw.chromium.launch()
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page(viewport={"width": 1100, "height": 900})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("console", lambda m: self.errors.append(m.text)
                     if "Content Security" in m.text else None)
        self.add_device()

    def add_device(self, verified=True):
        cdp = self.page.context.new_cdp_session(self.page)
        cdp.send("WebAuthn.enable")
        dev = cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
            "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
            "hasUserVerification": True, "isUserVerified": verified,
            "automaticPresenceSimulation": True}})["authenticatorId"]
        self.cdp = cdp
        return dev

    def shot(self, name):
        if SHOTS:
            self.page.screenshot(path=os.path.join(SHOTS, name + ".png"), full_page=True)

    def setup_passkey(self, name="Laptop"):
        self.page.goto("about:blank")
        self.page.goto(f"{self.s.url}/setup#{self.s.db.new_setup_code()}")
        self.page.get_by_label("Name this passkey").fill(name)
        self.page.get_by_role("button", name="Create passkey").click()

    def new_token(self, name, expires=None):
        p = self.page
        p.get_by_role("button", name="New machine token").click()
        p.get_by_label("Name", exact=False).last.fill(name)
        if expires:
            p.get_by_label("Token expires").select_option(label=expires)
        p.get_by_role("button", name="Create token").click()
        expect(p.locator("#token-dialog")).to_be_visible()
        token = p.locator("#token").inner_text()
        self.shot("token")
        p.get_by_role("button", name="Done").click()
        return token

    def machine(self, name):
        return self.page.locator("#machines tr", has_text=name)

    def test_whole_flow(self):
        p, db = self.page, self.s.db
        p.goto(self.s.url)
        expect(p.get_by_role("button", name="Sign in with a passkey")).to_be_visible()
        self.shot("signin")
        self.setup_passkey()
        expect(p.get_by_role("heading", name="Machines")).to_be_visible()
        self.assertEqual(p.url, self.s.url + "/")

        a, b = PC(self.root, "a"), PC(self.root, "b")
        a.connect(self.s.url, self.new_token("desktop"))
        code = b.connect(self.s.url, self.new_token("laptop", "In 90 days"))
        a.write("p1", H1)
        a.sync()
        p.reload()
        expect(self.machine("laptop")).to_contain_text("Waiting for approval")
        self.shot("dashboard")
        a.approve(code)
        b.sync()
        p.reload()
        expect(self.machine("laptop")).to_contain_text("Approved")

        # sensitive actions ask for the passkey again once the sign-in is old
        db.run("UPDATE sessions SET created=created-3000")
        self.machine("laptop").get_by_role("button", name="New token").click()
        p.get_by_role("button", name="Replace token").click()
        expect(p.locator("#token-dialog")).to_be_visible()
        new = p.locator("#token").inner_text()
        p.get_by_role("button", name="Done").click()
        expect(p.locator("#token")).to_have_text("")
        with self.assertRaisesRegex(rdvault.VaultError, "not valid"):
            b.sync()
        b.connect(self.s.url, new)
        self.assertEqual(b.sync(), {})

        # revoke
        self.machine("laptop").get_by_role("button", name="Revoke").click()
        self.shot("revoke")
        p.locator("#form-dialog").get_by_role("button", name="Revoke").click()
        expect(self.machine("laptop")).to_contain_text("Revoked")
        expect(p.locator("#notices")).to_contain_text("will change the sync key")
        with self.assertRaisesRegex(rdvault.VaultError, "not valid"):
            b.sync()
        old = a.vault.key
        a.sync()
        self.assertNotEqual(a.vault.key, old)
        p.reload()
        expect(p.locator("#notices")).not_to_contain_text("will change the sync key")
        self.machine("laptop").get_by_role("button", name="Remove from list").click()
        expect(self.machine("laptop").filter(has_text="Revoked")).to_have_count(0)

        # sign out and back in
        p.get_by_role("button", name="Sign out", exact=True).click()
        p.get_by_role("button", name="Sign in with a passkey").click()
        expect(p.get_by_role("heading", name="Machines")).to_be_visible()
        p.set_viewport_size({"width": 390, "height": 800})
        self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), 390)
        box = self.machine("desktop").get_by_role("button", name="Revoke").bounding_box()
        self.assertLessEqual(box["x"] + box["width"], 390)
        self.shot("phone")
        self.assertEqual(self.errors, [])

    def test_passkeys(self):
        p = self.page
        self.setup_passkey("one")
        expect(p.locator("#passkeys tr")).to_have_count(1)
        expect(p.locator("#passkeys button")).to_have_count(0)  # can't remove the only one
        # a second device
        self.cdp.send("WebAuthn.disable")
        self.add_device()
        p.get_by_role("button", name="Add passkey").click()
        p.get_by_label("Name", exact=False).last.fill("two <b>x</b>")
        p.get_by_role("button", name="Continue").click()
        expect(p.locator("#passkeys tr")).to_have_count(2)
        expect(p.locator("#passkeys")).to_contain_text("two <b>x</b>")
        # removing the one that signed in ends the session
        p.locator("#passkeys tr", has_text="this session").get_by_role("button").click()
        p.locator("#form-dialog").get_by_role("button", name="Remove").click()
        expect(p.get_by_role("button", name="Sign in with a passkey")).to_be_visible()
        p.get_by_role("button", name="Sign in with a passkey").click()
        expect(p.locator("#passkeys tr")).to_have_count(1)

    def test_rejections(self):
        p, db = self.page, self.s.db
        # setup links: wrong, used, expired
        p.goto(self.s.url + "/setup#wrong")
        p.get_by_label("Name this passkey").fill("x")
        p.get_by_role("button", name="Create passkey").click()
        expect(p.locator("#gate .error")).to_contain_text("invalid, used or expired")
        self.setup_passkey()
        expect(p.get_by_role("heading", name="Machines")).to_be_visible()
        self.assertEqual(db.one("SELECT COUNT(*) n FROM setup_codes")["n"], 0)
        # an expired session is refused
        db.run("UPDATE sessions SET last_seen=?", time.time() - 3 * 3600)
        p.reload()
        expect(p.get_by_role("button", name="Sign in with a passkey")).to_be_visible()
        # a removed passkey is refused
        db.run("UPDATE passkeys SET cred_id=x'00'")
        p.get_by_role("button", name="Sign in with a passkey").click()
        expect(p.locator("#gate .error")).to_contain_text("not accepted")

    def test_challenges_are_single_use(self):
        self.setup_passkey()
        expect(self.page.get_by_role("heading", name="Machines")).to_be_visible()
        self.page.get_by_role("button", name="Sign out", exact=True).click()
        # Garbage sent straight to the server.
        res = self.page.evaluate("""async () => {
          const o = (await call("/auth/login/begin", {}));
          const r = await fetch("/auth/login/finish", {method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({challenge_id: o.challenge_id, credential: {}})});
          const again = await fetch("/auth/login/finish", {method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({challenge_id: o.challenge_id, credential: {}})});
          return [r.status, again.status, o.options.userVerification]; }""")
        self.assertEqual(res, [401, 400, "required"])  # bad credential; challenge is single use


if __name__ == "__main__":
    unittest.main()

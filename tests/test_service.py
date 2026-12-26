"""What the service files say; smoke_build.py --service really installs them."""
import glob
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import helpers
import rdservice


class ServiceTest(unittest.TestCase):
    def test_program(self):
        exe, conf = os.path.abspath("/opt/x/rustdesk-sync"), os.path.abspath("/c.toml")
        with mock.patch.object(sys, "executable", exe), \
                mock.patch.object(sys, "frozen", True, create=True):
            with mock.patch("platform.system", return_value="Linux"):
                self.assertEqual(rdservice.program(), [exe, "run"])
                self.assertEqual(rdservice.program(conf), [exe, "--config", conf, "run"])
            with mock.patch("platform.system", return_value="Windows"):
                self.assertEqual(rdservice.program(),
                                 [os.path.join(os.path.dirname(exe), "rustdesk-syncw.exe"), "run", "--tray"])
        self.assertTrue(os.path.samefile(rdservice.program()[1],
                                         os.path.join(helpers.ROOT, "client", "rustdesk_sync.py")))

        with mock.patch.object(rdservice, "PACKAGE", os.path.dirname(os.path.abspath(rdservice.__file__))), \
                mock.patch("platform.system", return_value="Linux"):
            self.assertEqual(rdservice.program(), ["/usr/bin/rustdesk-sync", "run"])

    def test_desktop_entry(self):
        entry = rdservice.desktop_entry(['/a b/p"y$', "tray"])
        self.assertIn('Exec="/a b/p\\\\"y\\\\$" "tray"\n', entry)

    def test_not_from_the_disk_image(self):
        for folder in ("/Volumes/rustdesk-sync", "/private/var/x/AppTranslocation/y/d"):
            with mock.patch("platform.system", return_value="Darwin"), \
                    mock.patch.object(rdservice, "program", return_value=[folder + "/x", "run"]), \
                    self.assertRaisesRegex(RuntimeError, "Applications"):
                rdservice.install()

    def test_stops_when_updated_or_removed(self):
        for change, code, word in (("update", 3, b"restarting"), ("remove", 0, b"stopping")):
            with tempfile.TemporaryDirectory() as d:
                for f in glob.glob(os.path.join(helpers.ROOT, "client", "rustdesk_sync.py")) + \
                        glob.glob(os.path.join(helpers.ROOT, "lib", "*.py")):  # as the packages have them
                    shutil.copy(f, d)
                os.mkdir(os.path.join(d, "peers"))
                with open(os.path.join(d, "c.toml"), "w") as fh:
                    fh.write(f"backend='file'\nrustdesk_config='{d}'\nstate_dir='{d}'\nlocal_id='x'\npoll_seconds=1\n")
                script = os.path.join(d, "rustdesk_sync.py")
                p = subprocess.Popen([sys.executable, script, "-c", os.path.join(d, "c.toml"), "run"],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                try:
                    self.assertIn(b"running", p.stdout.readline())
                    time.sleep(1.5)
                    os.utime(script) if change == "update" else os.remove(script)
                    out = p.communicate(timeout=20)[0]
                finally:
                    p.kill()
                self.assertEqual((p.returncode, word in out), (code, True), out)

    def test_awkward_paths(self):
        cmd = ['/a b/r"s%h$X', "run"]
        self.assertIn('ExecStart="/a b/r\\"s%%h$$X" "run"\n', rdservice.systemd_unit(cmd))
        plist = plistlib.loads(rdservice.launchd_plist(["/a & <b>", "run"], "/l"))
        self.assertEqual(plist["ProgramArguments"], ["/a & <b>", "run"])
        self.assertEqual(plist["Label"], "com.linuxkidd.rustdesk-sync")


if __name__ == "__main__":
    unittest.main()

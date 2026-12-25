"""What the service files say; smoke_build.py --service really installs them."""
import os
import plistlib
import sys
import unittest
from unittest import mock

import helpers  # noqa: F401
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
                                 [os.path.join(os.path.dirname(exe), "rustdesk-syncw.exe"), "run"])
        self.assertTrue(rdservice.program()[1].endswith("rustdesk_sync.py"))

    def test_awkward_paths(self):
        cmd = ['/a b/r"s%h$X', "run"]
        self.assertIn('ExecStart="/a b/r\\"s%%h$$X" "run"\n', rdservice.systemd_unit(cmd))
        plist = plistlib.loads(rdservice.launchd_plist(["/a & <b>", "run"], "/l"))
        self.assertEqual(plist["ProgramArguments"], ["/a & <b>", "run"])
        self.assertEqual(plist["Label"], "com.linuxkidd.rustdesk-sync")


if __name__ == "__main__":
    unittest.main()

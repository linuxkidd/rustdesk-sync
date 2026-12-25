"""What the service files say; smoke_build.py --service really installs them."""
import plistlib
import sys
import unittest
from unittest import mock

import helpers  # noqa: F401
import rdservice


class ServiceTest(unittest.TestCase):
    def test_program(self):
        with mock.patch.object(sys, "executable", "/opt/x/rdsync"), \
                mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(rdservice.program(), ["/opt/x/rdsync", "run"])
            self.assertEqual(rdservice.program("/c.toml")[1:], ["--config", "/c.toml", "run"])
            with mock.patch("platform.system", return_value="Windows"):
                self.assertTrue(rdservice.program()[0].endswith("rdsyncw.exe"))
        self.assertTrue(rdservice.program()[1].endswith("rdsync.py"))

    def test_awkward_paths(self):
        cmd = ['/a b/r"s%h$X', "run"]
        self.assertIn('ExecStart="/a b/r\\"s%%h$$X" "run"\n', rdservice.systemd_unit(cmd))
        plist = plistlib.loads(rdservice.launchd_plist(["/a & <b>", "run"], "/l"))
        self.assertEqual(plist["ProgramArguments"], ["/a & <b>", "run"])
        self.assertEqual(plist["Label"], "com.linuxkidd.rustdesk-sync")


if __name__ == "__main__":
    unittest.main()

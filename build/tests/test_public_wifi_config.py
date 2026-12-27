#!/usr/bin/env python3
"""Regression test for the public Wi-Fi profile (#482).

A wireless LibreEcho in Wi-Fi power save only answers ARP from peers it has
recently talked to, so an idle device looks unreachable until it initiates
contact itself. The public profile must therefore switch power save off
explicitly; wpa_supplicant defaults to power save on.
"""

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "build/prepare-public-wifi-config.sh"


class PublicWifiConfigTest(unittest.TestCase):
    def generate(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "wifi.conf"
        rc = subprocess.run([str(SCRIPT), str(out)], capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0, rc.stderr)
        self.assertIn("PUBLIC_WIFI_CONFIG_READY=", rc.stdout)
        return out.read_text()

    def test_power_save_is_off(self):
        text = self.generate()
        self.assertIn("power_save=0\n", text)

    def test_profile_stays_credential_free(self):
        text = self.generate()
        self.assertIn("ctrl_interface=/tmp/wpa_ctrl\n", text)
        for line in text.splitlines():
            self.assertNotIn("ssid", line.split("=")[0].lower())
            self.assertNotIn("psk", line.split("=")[0].lower())

    def test_refuses_to_overwrite(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "wifi.conf"
        out.write_text("existing\n")
        rc = subprocess.run([str(SCRIPT), str(out)], capture_output=True, text=True)
        self.assertNotEqual(rc.returncode, 0)


if __name__ == "__main__":
    unittest.main()

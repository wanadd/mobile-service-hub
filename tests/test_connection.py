import subprocess
import unittest
from unittest.mock import patch
from msh.connection import APPLE, BRANDS, Status, steps, probe, can_finish


class ConnectionTests(unittest.TestCase):
    def android(self, listing):
        with patch("msh.connection.shutil.which", return_value="/mock/adb"), patch("msh.connection.run", return_value=listing):
            return probe("Samsung")

    def test_every_brand_has_guide(self):
        for brand in BRANDS:
            self.assertGreaterEqual(len(steps(brand)), 3)

    def test_ios_no_developer_mode_needed(self):
        self.assertEqual(len(steps(APPLE)), 3)
        self.assertIn("не нужен", steps(APPLE)[-1].hint)

    def test_vendor_guides(self):
        self.assertIn("Сведения о ПО", steps("Samsung")[0].detail)
        self.assertIn("HyperOS", steps("Xiaomi / Redmi / POCO")[0].detail)

    def test_android_ready(self):
        result = self.android("List of devices attached\nABC device usb:1 model:SM_G998B")
        self.assertEqual(result.code, "ready")
        self.assertEqual(result.model, "SM G998B")

    def test_android_pending(self):
        self.assertEqual(self.android("ABC unauthorized usb:1").code, "authorize")

    def test_android_offline(self):
        self.assertEqual(self.android("ABC offline usb:1").code, "offline")

    def test_missing_device(self):
        self.assertEqual(self.android("List of devices attached").code, "waiting")

    def test_wireless_and_emulator_excluded(self):
        self.assertEqual(self.android("emulator-1234 device usb:1\n1.2.3.4:5555 device\nwireless device model:Pixel").code, "waiting")

    def test_multiple_devices(self):
        self.assertEqual(self.android("ABC device usb:1\nDEF unauthorized usb:2").code, "multiple")

    def test_missing_tools(self):
        with patch("msh.connection.shutil.which", return_value=None):
            self.assertEqual(probe(APPLE).code, "missing_tools")

    def test_error(self):
        with patch("msh.connection.shutil.which", return_value="/mock/tool"), patch("msh.connection.run", side_effect=subprocess.TimeoutExpired("test", 1)):
            self.assertEqual(probe(APPLE).code, "error")

    def test_ios_trust_pending(self):
        with patch("msh.connection.shutil.which", return_value="/mock/tool"), patch("msh.connection.run", side_effect=["12345678-ABC", subprocess.CalledProcessError(1, "test")]):
            self.assertEqual(probe(APPLE).code, "trust")

    def test_ios_ready(self):
        with patch("msh.connection.shutil.which", return_value="/mock/tool"), patch("msh.connection.run", side_effect=["12345678-ABC", "iPhone17,1", "27.2.1"]):
            self.assertEqual(probe(APPLE).code, "ready")

    def test_finish_requires_last_step_and_consent(self):
        status = Status("ready", "", "", "local-id")
        self.assertFalse(can_finish(status, False, True))
        self.assertFalse(can_finish(status, True, False))
        self.assertTrue(can_finish(status, True, True))
        self.assertFalse(can_finish(Status("waiting", "", ""), True, True))


if __name__ == "__main__":
    unittest.main()

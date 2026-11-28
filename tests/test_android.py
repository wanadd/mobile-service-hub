import hashlib
import tempfile
import unittest
from pathlib import Path

from msh.android import Android, AndroidError


class FakeDevice:
    def __init__(self):
        self.calls = []
        self.installed = False
        self.authorized = True
        self.install_result = "Success"
        self.version = 42
        self.signature_valid = True

    def __call__(self, args, timeout=30):
        self.calls.append(args)
        if args[0] == "apksigner":
            if not self.signature_valid:
                raise AndroidError("bad signature")
            return ""
        if args[0] == "apkanalyzer":
            return "org.example.demo" if args[2] == "application-id" else "42"
        assert args[:3] == ["adb", "-s", "test-device"]
        if args[3:] == ["get-state"]:
            return "device" if self.authorized else "unauthorized"
        if args[3:6] == ["shell", "pm", "list"]:
            return ("package:org.example.demo versionCode:" + str(self.version)
                    if self.installed else "")
        if args[3] == "install":
            self.installed = True
            return self.install_result
        if args[3:5] == ["shell", "getprop"]:
            return "example"
        raise AssertionError(args)


class AndroidTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.apk = Path(self.directory.name) / "demo.apk"
        self.apk.write_bytes(b"synthetic test package")
        self.sha = hashlib.sha256(self.apk.read_bytes()).hexdigest()
        self.runner = FakeDevice()
        self.device = Android("test-device", self.runner)

    def install(self, **kwargs):
        return self.device.install(self.apk, self.sha, owner_confirmed=True, **kwargs)

    def test_install_and_verify(self):
        result = self.install()
        self.assertEqual(result["version_code"], 42)
        self.assertTrue(result["installation_verified"])
        self.assertFalse(result["launch_verified"])
        command = next(c for c in self.runner.calls if c[:4] == ["adb", "-s", "test-device", "install"])
        self.assertIn("-R", command)

    def test_expected_metadata_mismatch(self):
        with self.assertRaises(AndroidError):
            self.install(expected_package="org.example.other")
        self.assertFalse(self.runner.installed)

    def test_missing_consent(self):
        with self.assertRaises(AndroidError):
            self.device.install(self.apk, self.sha)
        self.assertEqual(self.runner.calls, [])

    def test_hash_mismatch(self):
        with self.assertRaises(AndroidError):
            self.device.install(self.apk, "0"*64, owner_confirmed=True)
        self.assertEqual(self.runner.calls, [])

    def test_signature_failure(self):
        self.runner.signature_valid = False
        with self.assertRaises(AndroidError):
            self.install()
        self.assertFalse(self.runner.installed)

    def test_existing_package_no_update(self):
        self.runner.installed = True
        with self.assertRaises(AndroidError):
            self.install()
        self.assertFalse(any(c[:4] == ["adb", "-s", "test-device", "install"]
                             for c in self.runner.calls))

    def test_wrong_version_after_install(self):
        self.runner.version = 43
        with self.assertRaisesRegex(AndroidError, "version not confirmed"):
            self.install()

    def test_unconfirmed_result(self):
        self.runner.install_result = "Failure"
        with self.assertRaisesRegex(AndroidError, "result not confirmed"):
            self.install()

    def test_unauthorized(self):
        self.runner.authorized = False
        with self.assertRaises(AndroidError):
            self.install()
        self.assertFalse(self.runner.installed)

    def test_invalid_device(self):
        with self.assertRaises(AndroidError):
            Android("test;command", self.runner)

    def test_info(self):
        self.assertEqual(self.device.info()["model"], "example")


if __name__ == "__main__":
    unittest.main()

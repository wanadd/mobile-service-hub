import hashlib
import shlex
import tempfile
import unittest
from pathlib import Path

from msh.android import Android, AndroidError
from msh.android_media import BASE, SharedStorage, battery_fields, storage_fields, checked_path


class FakeStorage:
    def __init__(self):
        self.data = b"synthetic media"
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.calls = []
        self.bad_hash = False
        self.redirect = False
        self.file = str(BASE / "DCIM" / "photo ' example.jpg")
        self.parent = str(BASE / "DCIM")

    def __call__(self, args, timeout=30):
        self.calls.append(args)
        assert args[:3] == ["adb", "-s", "sample"]
        tail = args[3:]
        if tail == ["get-state"]:
            return "device"
        if tail[0] == "pull":
            assert tail[1] == self.file
            Path(tail[2]).write_bytes(b"wrong" if self.bad_hash else self.data)
            return "1 file pulled"
        command = shlex.split(tail[1])
        if command[0] == "realpath":
            return "/data/private" if self.redirect else command[1]
        if command[0] == "test":
            return ""
        if command[0] == "sha256sum":
            assert command[1] == self.file
            return self.digest + "  " + self.file
        if command[0] == "find":
            assert command[1] == self.parent
            return self.file + "\0" if command[-2] == "f" else self.parent + "/Camera\0"
        raise AssertionError(args)


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeStorage()
        self.media = SharedStorage(Android("sample", self.fake))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = Path(self.tmp.name) / "photo.jpg"

    def test_battery_current_state(self):
        raw = "  level: 50\n  scale: 100\n  temperature: 247\n  health: 2\n[Log]\n  level: 90"
        result = battery_fields(raw)
        self.assertEqual(result["charge_percent"], 50)
        self.assertEqual(result["temperature_c"], 24.7)
        self.assertIsNone(result["capacity_health_percent"])

    def test_invalid_battery_scale(self):
        self.assertIsNone(battery_fields("level: 30\nscale: 0")["charge_percent"])

    def test_storage(self):
        result = storage_fields("Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/fuse 1000 200 700 23% /storage/emulated")
        self.assertEqual(result["available_bytes"], 716800)

    def test_invalid_storage(self):
        with self.assertRaises(AndroidError):
            storage_fields("unavailable")

    def test_invalid_paths(self):
        for path in ("/data/data", "/storage/emulated/0/Android/data",
                     "/storage/emulated/0/DCIM/../Pictures",
                     "/storage/emulated/0/DCIM//a", "/storage/emulated/0/DCIM/a\nb"):
            with self.subTest(path=path), self.assertRaises(AndroidError):
                checked_path(path)

    def test_consent(self):
        with self.assertRaises(AndroidError):
            self.media.list_files(self.fake.parent)
        with self.assertRaises(AndroidError):
            self.media.export(self.fake.file, self.dest)
        self.assertEqual(self.fake.calls, [])

    def test_roots(self):
        self.assertTrue(self.media.roots()["DCIM"])

    def test_listing(self):
        items = self.media.list_files(self.fake.parent, owner_confirmed=True)
        self.assertEqual([i["kind"] for i in items], ["directory", "file"])
        self.assertEqual(items[1]["path"], self.fake.file)

    def test_redirect(self):
        self.fake.redirect = True
        with self.assertRaises(AndroidError):
            self.media.export(self.fake.file, self.dest, owner_confirmed=True)
        self.assertFalse(self.dest.exists())

    def test_verified_export(self):
        result = self.media.export(self.fake.file, self.dest, owner_confirmed=True)
        self.assertTrue(result["verified"])
        self.assertEqual(self.dest.read_bytes(), self.fake.data)
        self.assertEqual(len(list(Path(self.tmp.name).iterdir())), 1)

    def test_hash_mismatch(self):
        self.fake.bad_hash = True
        with self.assertRaises(AndroidError):
            self.media.export(self.fake.file, self.dest, owner_confirmed=True)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_no_overwrite(self):
        self.dest.write_bytes(b"existing")
        with self.assertRaises(AndroidError):
            self.media.export(self.fake.file, self.dest, owner_confirmed=True)
        self.assertEqual(self.dest.read_bytes(), b"existing")


if __name__ == "__main__":
    unittest.main()

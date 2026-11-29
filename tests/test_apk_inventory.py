import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from msh.android import AndroidError
from msh.apk_inventory import inventory


class InventoryTests(unittest.TestCase):
    def fixture(self, root):
        folder = root/"local"
        folder.mkdir(mode=0o700)
        payload = b"synthetic APK bytes"
        digest = hashlib.sha256(payload).hexdigest()
        apk = folder/f"org.example.app-1-{digest}.apk"
        apk.write_bytes(payload)
        data = {"package": "org.example.app", "version_code": 1,
                "version_name": "1", "min_sdk": 23, "sha256": digest,
                "bytes": len(payload), "observed_signers_sha256": ["a"*64],
                "approved": True, "publisher_pin_verified": True,
                "redistribution_authorized": True, "source": "private URL"}
        apk.with_suffix(".json").write_text(json.dumps(data))
        return apk, data

    def test_missing_archive_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()/"absent"
            self.assertEqual(inventory(root)["requested"], 0)
            self.assertFalse(root.exists())

    def test_hash_does_not_grant_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            apk, _ = self.fixture(root)
            before = apk.with_suffix(".json").read_bytes()
            row = inventory(root)["results"][0]
            self.assertEqual(row["status"], "hash_verified")
            self.assertFalse(row["approved"] or row["publisher_pin_verified"] or row["redistribution_authorized"])
            self.assertNotIn("private URL", str(row))
            self.assertEqual(apk.with_suffix(".json").read_bytes(), before)

    def test_reinspection_and_signer_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _, data = self.fixture(root)
            self.assertEqual(inventory(root, verify=lambda p, pkg: data)["results"][0]["status"], "signature_reverified")
            self.assertEqual(inventory(root, verify=lambda p, pkg: dict(data, observed_signers_sha256=["b"*64]))["verified"], 0)

    def test_changed_or_missing_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            apk, _ = self.fixture(root)
            apk.write_bytes(b"tampered")
            self.assertEqual(inventory(root)["verified"], 0)
            apk.with_suffix(".json").unlink()
            self.assertEqual(inventory(root)["verified"], 0)

    def test_symlink_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/"linked").symlink_to(root, target_is_directory=True)
            with self.assertRaises(AndroidError):
                inventory(root)

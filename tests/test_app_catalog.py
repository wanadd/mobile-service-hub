import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from msh.android import AndroidError
from msh.app_catalog import load_catalog, preflight, install_batch
from msh.batch import Job


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.apk=self.root/"demo.apk"
        self.apk.write_bytes(b"synthetic APK")
        self.path=self.root/"android.json"
        self.row={"name":"Demo", "package":"org.example.demo","version":42,
                  "apk":"demo.apk","sha256":hashlib.sha256(self.apk.read_bytes()).hexdigest(),
                  "source":"Authorized test fixture","approved":True}
        self.write([self.row])
        self.device=Mock()
        self.device.info.return_value={"sdk":"35"}
        self.device.packages.return_value={}
        self.device.run.side_effect=lambda args,**kw: (
            {"application-id":"org.example.demo","version-code":"42","min-sdk":"23"}[args[2]]
            if args[0]=="apkanalyzer" else "")
        self.device.install.return_value={"package":"org.example.demo","version_code":42,"installation_verified":True}
        self.verify=Mock()

    def write(self,rows):
        self.path.write_text(json.dumps({"schema":1,"apps":rows}))

    def apps(self):
        return load_catalog(self.path)

    def check(self):
        return preflight(self.device,self.apps(),self.verify)[0]

    def test_catalog_ready(self):
        self.assertEqual(self.check().status,"ready")

    def test_reject_unapproved(self):
        self.row["approved"]=False
        self.write([self.row])
        with self.assertRaises(AndroidError): self.apps()

    def test_reject_outside_path(self):
        self.row["apk"]="../demo.apk"
        self.write([self.row])
        with self.assertRaises(AndroidError): self.apps()

    def test_reject_duplicate_package(self):
        self.write([self.row,self.row])
        with self.assertRaises(AndroidError): self.apps()

    def test_hash_changed(self):
        self.apk.write_bytes(b"changed")
        self.assertEqual(self.check().status,"hash")
        self.device.run.assert_not_called()

    def test_signature_failure(self):
        self.device.run.side_effect=AndroidError("signature")
        self.assertEqual(self.check().status,"invalid")

    def test_min_sdk(self):
        self.device.info.return_value={"sdk":"22"}
        self.assertEqual(self.check().status,"incompatible")

    def test_metadata_mismatch(self):
        self.row["version"]=43
        self.write([self.row])
        self.assertEqual(self.check().status,"metadata")

    def test_already_installed(self):
        self.device.packages.return_value={"org.example.demo":41}
        r=install_batch(self.device,self.apps(),Job(),self.verify,owner_confirmed=True)
        self.assertEqual(r.outcomes[0].status,"existing")
        self.device.install.assert_not_called()

    def test_install_verified(self):
        r=install_batch(self.device,self.apps(),Job(),self.verify,owner_confirmed=True)
        self.assertEqual(r.installed,1)
        self.assertEqual(self.device.install.call_args.kwargs["expected_package"],"org.example.demo")

    def test_no_consent(self):
        with self.assertRaises(AndroidError):
            install_batch(self.device,self.apps(),Job(),self.verify)
        self.device.install.assert_not_called()

    def test_cancel(self):
        job=Job()
        job.cancel.set()
        r=install_batch(self.device,self.apps(),job,self.verify,owner_confirmed=True)
        self.assertEqual(r.outcomes[0].status,"pending")
        self.device.install.assert_not_called()

    def test_uncertain_no_retry(self):
        self.device.install.side_effect=AndroidError("timeout")
        r=install_batch(self.device,self.apps(),Job(),self.verify,owner_confirmed=True)
        self.assertEqual(r.outcomes[0].status,"uncertain")
        self.device.install.assert_called_once()

    def test_disconnect(self):
        self.verify.side_effect=RuntimeError("disconnected")
        r=install_batch(self.device,self.apps(),Job(),self.verify,owner_confirmed=True)
        self.assertTrue(r.disconnected)
        self.device.install.assert_not_called()

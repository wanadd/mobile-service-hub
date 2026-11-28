import tempfile
import unittest
from pathlib import Path
from dataclasses import replace

from msh.android import AndroidError
from msh.android_media import BASE
from msh.batch import prepare, copy_batch, Job
from msh.connection import APPLE
from msh.migration import from_export, check_ios_handoff, transfer
from test_migration import VerifiedSource
from test_import_batch import FakePhone


class ToIPhoneTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage=VerifiedSource()
        self.verify=lambda:None
        self.plan=prepare(self.storage,((str(BASE/"DCIM"),"directory"),),self.verify,owner_confirmed=True)
        self.report=copy_batch(self.storage,self.plan,self.tmp.name,Job(),self.verify,owner_confirmed=True)
        self.package=from_export("old",self.plan,self.report,"ios")

    def check(self,brand=APPLE,target="new",consent=True,job=None):
        return check_ios_handoff(self.package,brand,target,job or Job(),self.verify,owner_confirmed=consent)

    def test_verified_local(self):
        r=self.check()
        self.assertEqual(r.checked,r.total)
        self.assertEqual(r.changed,0)
        self.assertEqual(r.size,self.package.plan.bytes)
        self.assertEqual(self.package.target_platform,"ios")

    def test_changed(self):
        p=Path(self.package.plan.entries[0].source)
        p.write_bytes(b"changed")
        self.assertEqual(self.check().changed,1)

    def test_missing(self):
        Path(self.package.plan.entries[0].source).unlink()
        self.assertEqual(self.check().changed,1)

    def test_wrong_target(self):
        with self.assertRaises(AndroidError): self.check(brand="Samsung")
        with self.assertRaises(AndroidError): self.check(target="old")

    def test_consent(self):
        with self.assertRaises(AndroidError): self.check(consent=False)

    def test_cancel(self):
        job=Job();job.cancel.set()
        r=self.check(job=job)
        self.assertTrue(r.cancelled)
        self.assertEqual(r.checked,0)

    def test_wrong_import_adapter(self):
        with self.assertRaises(AndroidError):
            transfer(self.package,APPLE,"new",FakePhone(),Job(),self.verify,owner_confirmed=True)

    def test_incomplete(self):
        with self.assertRaises(AndroidError):
            from_export("old",self.plan,replace(self.report,disconnected=True),"ios")

    def test_symlink(self):
        p=Path(self.package.plan.entries[0].source)
        outside=Path(self.tmp.name)/"external"
        outside.write_bytes(p.read_bytes())
        p.unlink();p.symlink_to(outside)
        self.assertEqual(self.check().changed,1)

import tempfile
import unittest
from pathlib import Path, PurePosixPath
from dataclasses import replace

from msh.android import AndroidError
from msh.android_media import BASE
from msh.batch import Job
from msh.connection import APPLE
from msh.ios_media import scan, copy, MediaReport, MediaOutcome
from msh.migration import from_ios_export, transfer
from test_ios_media import FakeAFC
from test_import_batch import FakePhone


class CrossMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.afc=FakeAFC()
        self.phone=FakePhone()
        self.phone.dirs.add(BASE/"Download")
        self.verify=lambda:None
        self.selected=scan(self.afc,self.verify,owner_confirmed=True)

    def export(self):
        return copy(self.afc,self.selected,self.tmp.name,Job(),self.verify,owner_confirmed=True)

    def package(self):
        return from_ios_export("old-iphone",self.selected,self.export())

    def move(self,package,brand="Samsung",target="new-android",consent=True,job=None):
        return transfer(package,brand,target,self.phone,job or Job(),self.verify,owner_confirmed=consent)

    def test_end_to_end(self):
        package=self.package()
        self.assertEqual(package.source_platform,"ios")
        report=self.move(package)
        self.assertEqual(report.copied,len(self.selected))
        for entry in package.plan.entries:
            self.assertEqual(self.phone.files[PurePosixPath(report.root)/entry.relative],self.afc.files[entry.relative])
            self.assertEqual(Path(entry.source).read_bytes(),self.afc.files[entry.relative])
        self.assertEqual(len(self.afc.files),4)

    def test_partial_export(self):
        report=self.export()
        partial=replace(report,outcomes=(MediaOutcome(self.selected[0],"failed"),)+report.outcomes[1:])
        with self.assertRaises(AndroidError): from_ios_export("old",self.selected,partial)

    def test_disconnected_export(self):
        with self.assertRaises(AndroidError): from_ios_export("old",self.selected,replace(self.export(),disconnected=True))

    def test_missing_digest(self):
        report=self.export()
        report=replace(report,outcomes=(replace(report.outcomes[0],sha256=""),)+report.outcomes[1:])
        with self.assertRaises(AndroidError): from_ios_export("old",self.selected,report)

    def test_selection_mismatch(self):
        with self.assertRaises(AndroidError): from_ios_export("old",self.selected[:1],self.export())

    def test_wrong_path(self):
        report=self.export()
        bad=replace(self.selected[0],path="Documents/sample.jpg")
        selected=(bad,)+self.selected[1:]
        report=replace(report,outcomes=(replace(report.outcomes[0],entry=bad),)+report.outcomes[1:])
        with self.assertRaises(AndroidError): from_ios_export("old",selected,report)

    def test_new_consent(self):
        with self.assertRaises(AndroidError): self.move(self.package(),consent=False)
        self.assertFalse(self.phone.pushes)

    def test_wrong_target(self):
        package=self.package()
        for brand,target in ((APPLE,"new-iphone"),("Samsung","old-iphone")):
            with self.assertRaises(AndroidError): self.move(package,brand,target)
        self.assertFalse(self.phone.pushes)

    def test_tampered_intermediate(self):
        package=self.package()
        entry=package.plan.entries[0]
        Path(entry.source).write_bytes(b"x"*entry.size)
        report=self.move(package)
        self.assertEqual(report.copied,len(self.selected)-1)
        self.assertEqual(report.outcomes[0].reason,"changed")
        self.assertFalse(any(str(p).endswith(entry.relative) for p in self.phone.files))

    def test_cancel_before_target(self):
        package=self.package()
        job=Job();job.cancel.set()
        report=self.move(package,job=job)
        self.assertEqual(report.copied,0)
        self.assertFalse(self.phone.pushes)
        self.assertTrue(Path(package.root).exists())

    def test_corrupt_target_not_counted(self):
        package=self.package()
        self.phone.corrupt=True
        report=self.move(package)
        self.assertEqual(report.copied,0)
        self.assertTrue(all(o.status=="failed" for o in report.outcomes))

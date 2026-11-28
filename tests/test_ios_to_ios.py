import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from msh.android import AndroidError
from msh.batch import Job
from msh.connection import APPLE
from msh.ios_media import scan, copy
from msh.migration import from_ios_export, check_ios_handoff, verify_ios_presence
from test_ios_media import FakeAFC


class IOSMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source=FakeAFC()
        self.verify=lambda:None
        self.entries=scan(self.source,self.verify,owner_confirmed=True)
        self.report=copy(self.source,self.entries,self.tmp.name,Job(),self.verify,owner_confirmed=True)
        self.package=from_ios_export("old-iphone",self.entries,self.report,"ios")
        self.target=FakeAFC()

    def presence(self,entries=None,job=None,consent=True,target="new-iphone"):
        if entries is None:
            entries=scan(self.target,self.verify,owner_confirmed=True)
        return verify_ios_presence(self.package,APPLE,target,self.target,entries,job or Job(),self.verify,owner_confirmed=consent)

    def test_handoff_verified(self):
        r=check_ios_handoff(self.package,APPLE,"new-iphone",Job(),self.verify,owner_confirmed=True)
        self.assertEqual(r.checked,r.total)
        self.assertEqual(self.package.target_platform,"ios")

    def test_same_device_denied(self):
        with self.assertRaises(AndroidError): self.presence(target="old-iphone")
        self.assertFalse(self.target.reads)

    def test_wrong_platform(self):
        with self.assertRaises(AndroidError): self.package.check_target("Samsung","new-android")

    def test_partial_export(self):
        with self.assertRaises(AndroidError):
            from_ios_export("old-iphone",self.entries,replace(self.report,disconnected=True),"ios")

    def test_matching_content(self):
        r=self.presence()
        self.assertEqual(r.matched,r.expected)
        self.assertEqual(r.examined,3)
        self.assertEqual(r.unreadable,0)

    def test_same_size_wrong_content(self):
        p=self.entries[0].path
        self.target.files[p]=b"x"*self.entries[0].size
        self.assertEqual(self.presence().matched,2)

    def test_renamed_file_matches(self):
        p=self.entries[0].path
        self.target.files["DCIM/100APPLE/RENAMED.AAE"]=self.target.files.pop(p)
        self.assertEqual(self.presence().matched,3)

    def test_only_selected_read(self):
        r=self.presence(self.entries[:1])
        self.assertEqual(r.matched,1)
        self.assertEqual(set(self.target.reads),{self.entries[0].path})

    def test_no_consent(self):
        with self.assertRaises(AndroidError): self.presence(consent=False)
        self.assertFalse(self.target.reads)

    def test_cancel(self):
        job=Job();job.cancel.set()
        r=self.presence(job=job)
        self.assertTrue(r.cancelled)
        self.assertEqual(r.matched,0)
        self.assertFalse(self.target.reads)

    def test_duplicate_candidate_denied(self):
        with self.assertRaises(AndroidError): self.presence((self.entries[0],self.entries[0]))

    def test_duplicate_content_not_overcounted(self):
        p=self.entries[0].path
        self.target.files["DCIM/100APPLE/DUPLICATE.HEIC"]=self.target.files[p]
        self.assertEqual(self.presence().matched,3)

    def test_changed_after_scan(self):
        self.target.files.pop(self.entries[0].path)
        r=self.presence(self.entries)
        self.assertEqual(r.matched,2)
        self.assertEqual(r.unreadable,1)

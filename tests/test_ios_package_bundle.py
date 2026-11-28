import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from msh.ios_package_manager import assess,import_approved
from msh.ios_install_monitor import event,read_event,progress_file,staging_record,pending_staging
from msh.ios_native_transport import cleanup_verified,transfer
from msh.ios_install import Package
from msh.ipa import IPAError

class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.data=b"synthetic test"
        self.digest=hashlib.sha256(self.data).hexdigest()
        self.p=Package("Test","org.example.demo","1","42","adhoc_test","Synthetic",self.digest)
        (self.root/(self.digest+".ipa")).write_bytes(self.data)
        self.report=SimpleNamespace(minimum_os="15.0",hash_check="matches_reference",catalog_check="match",
            bundle=self.p.bundle,version=self.p.version,build=self.p.build,os_check="meets_minimum",
            family_check="declared",signature="local_pass",device_check="listed",profile="decoded_untrusted",profile_scope="development_or_adhoc")
        self.verify=Mock();self.inspector=Mock(return_value=self.report)
    def check(self,**kw):
        opts=dict(owner_confirmed=True,vault=self.root,catalog=lambda:(self.p,),inspector=self.inspector,history=lambda p:())
        opts.update(kw)
        return assess((self.p,),"synthetic-device","15.8.8","iPhone9,3",self.verify,**opts)[0]
    def test_never_guarantees_install(self):
        r=self.check();self.assertEqual(r.state,"preflight_required");self.assertEqual(r.observation,"untested")
    def test_os_and_family(self):
        self.report.os_check="too_old";self.assertEqual(self.check().state,"incompatible")
        self.report.os_check="meets_minimum";self.report.family_check="not_declared";self.assertEqual(self.check().state,"incompatible")
    def test_unknown_is_not_compatible(self):
        self.report.family_check="unknown";self.assertEqual(self.check().state,"unknown")
    def test_hash_mismatch(self):
        self.report.hash_check="calculated_only";self.assertEqual(self.check().state,"invalid_archive")
    def test_exact_history_only_and_conflicts(self):
        def row(product,ios,status):
            return SimpleNamespace(product=product,ios=ios,status=status,method="adhoc_test")
        self.assertEqual(self.check(history=lambda p:[row("iPhone9,3","16.0","launch_reported_ok")]).observation,"untested")
        self.assertEqual(self.check(history=lambda p:[row("iPhone9,3","15.8.8","launch_reported_ok"),row("iPhone9,3","15.8.8","launch_reported_failed")]).observation,"conflicting_reports")
    def test_approval_and_consent(self):
        for kw in ({"owner_confirmed":False},{"catalog":lambda:()}):
            with self.assertRaises(IPAError):self.check(**kw)
        self.inspector.assert_not_called()
    def test_missing_archive(self):
        (self.root/(self.digest+".ipa")).unlink()
        self.assertEqual(self.check().state,"missing_archive")
        self.inspector.assert_not_called()
    def test_manual_archive_not_executable(self):
        self.p=replace(self.p,method="library")
        self.assertEqual(self.check().state,"archive_metadata_only")
        self.assertEqual(self.check().channel,"manual")
    def test_import_needs_catalog(self):
        with patch("msh.ios_package_manager.store_package") as store:
            with self.assertRaises(IPAError):import_approved("x",self.root,self.p,owner_confirmed=True,catalog=lambda:())
            store.assert_not_called()
            import_approved("x",self.root,self.p,owner_confirmed=True,catalog=lambda:(self.p,))
            store.assert_called_once_with("x",self.root,self.p,owner_confirmed=True)

class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.remote="PublicStaging/msh-"+"a"*32
        self.digest="a"*64
        self.t=Mock();self.t.digest.return_value=(5,self.digest);self.t.cleanup.return_value=True
        self.context=Mock();self.context.__enter__=Mock(return_value=self.t);self.context.__exit__=Mock(return_value=False)
        self.factory=Mock(return_value=self.context);self.verify=Mock();self.present=Mock(return_value=True);self.journal=Mock()
    def clean(self,remote=None):
        return cleanup_verified(remote or self.remote,"synthetic-device",self.digest,5,self.verify,self.present,factory=self.factory,journal=self.journal)
    def test_progress_roundtrip(self):
        p=self.root/"event.json";progress_file(p)("upload",50,100)
        self.assertEqual(read_event(p),event("upload",50,100))
        with self.assertRaises(IPAError):event("upload",101,100)
        with self.assertRaises(IPAError):event("install",1,1)
        p.write_text('{"phase":"fake","done":0,"total":0}')
        self.assertIsNone(read_event(p))
    def test_journal_private(self):
        p=staging_record(self.remote,"synthetic-private-device",self.digest,"created",directory=self.root)
        raw=p.read_text();self.assertNotIn("synthetic-private-device",raw)
        self.assertEqual(json.loads(raw)["state"],"created")
        staging_record(self.remote,"synthetic-private-device",self.digest,"install_requested",directory=self.root)
        self.assertEqual(json.loads(p.read_text())["state"],"install_requested")
    def test_pending_only_same_target_and_not_cleaned(self):
        staging_record(self.remote,"synthetic-device",self.digest,"install_requested",directory=self.root)
        self.assertEqual(pending_staging("other-device",directory=self.root),())
        self.assertEqual(pending_staging("synthetic-device",directory=self.root)[0][:2],(self.remote,"install_requested"))
        staging_record(self.remote,"synthetic-device",self.digest,"cleaned",directory=self.root)
        self.assertEqual(pending_staging("synthetic-device",directory=self.root),())
    def test_cleanup_exact_only(self):
        self.assertTrue(self.clean());self.assertEqual([c.args[0] for c in self.t.cleanup.call_args_list],[self.remote+"/package.ipa",self.remote])
        self.journal.assert_called_with(self.remote,"synthetic-device",self.digest,"cleaned")
    def test_cleanup_wrong_path(self):
        with self.assertRaises(IPAError):self.clean("DCIM")
        self.factory.assert_not_called()
    def test_cleanup_wrong_hash(self):
        self.t.digest.return_value=(5,"b"*64)
        self.assertFalse(self.clean());self.t.cleanup.assert_not_called()
    def test_cleanup_missing_app(self):
        self.present.return_value=False
        self.assertFalse(self.clean());self.factory.assert_not_called()
    def test_cleanup_device_changed(self):
        self.verify.side_effect=[None,IPAError("changed")]
        self.assertFalse(self.clean());self.t.cleanup.assert_not_called()
    def test_cleanup_partial_retained(self):
        self.t.cleanup.side_effect=[True,False]
        self.assertFalse(self.clean());self.journal.assert_called_with(self.remote,"synthetic-device",self.digest,"retained")
    def test_journal_before_mutation(self):
        p=self.root/"test.ipa";p.write_bytes(b"abc")
        self.journal.side_effect=OSError("disk full")
        with self.assertRaises(OSError):transfer(p,"synthetic-device",self.digest,self.verify,lambda:True,factory=self.factory,journal=self.journal)
        self.t.create.assert_not_called()

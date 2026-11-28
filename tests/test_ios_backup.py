import json
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

from msh.ios_backup import create, check_local, catalog, metadata, encryption, BackupError, PREFIX, INDEX
from msh.batch import Job
from msh.ios import DISK


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent=Path(self.temp.name)
        self.device=Mock()
        self.device.local_id="synthetic-device"
        self.device.key.side_effect=lambda key,domain: {
            "WillEncrypt":"true","TotalDataCapacity":"1000000000",
            "TotalDataAvailable":"900000000"}[key]
        self.verify=Mock()

    def fixture(self,root,*,encrypted=True,finished=True,local_id=None):
        d=root/(local_id or self.device.local_id)
        d.mkdir()
        (d/"Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted":encrypted}))
        (d/"Status.plist").write_bytes(plistlib.dumps({"SnapshotState":"finished" if finished else "new"}))
        (d/"Info.plist").write_bytes(plistlib.dumps({"Product Type":"iPhone16,2","Product Version":"18.5","Device Name":"synthetic private name"}))
        (d/"Manifest.db").write_bytes(b"synthetic encrypted manifest")
        (d/"aa").mkdir()
        (d/"aa"/"sample").write_bytes(b"synthetic content")
        return d

    def spawn(self,*,encrypted=True,finished=True,returncode=0):
        def run(args,**kwargs):
            self.assertEqual(args[:5],["idevicebackup2","-u",self.device.local_id,"backup","--full"])
            self.assertNotIn("BACKUP_PASSWORD",kwargs["env"])
            self.assertNotIn("BACKUP_PASSWORD_NEW",kwargs["env"])
            self.fixture(Path(args[-1]),encrypted=encrypted,finished=finished)
            return Mock(returncode=returncode,poll=Mock(return_value=returncode))
        return Mock(side_effect=run)

    def make(self,spawn=None,job=None):
        return create(self.device,self.parent,job or Job(),self.verify,owner_confirmed=True,spawn=spawn or self.spawn())

    def test_create_and_verify(self):
        with patch.dict(os.environ,{"BACKUP_PASSWORD":"synthetic","BACKUP_PASSWORD_NEW":"synthetic"}):
            report=self.make()
        self.assertEqual(report.status,"baseline_created")
        self.assertEqual(report.files,5)
        self.assertEqual(report.model,"iPhone16,2")
        self.assertNotIn("synthetic private name",repr(report))
        check=check_local(report.root,owner_confirmed=True,local_id=self.device.local_id)
        self.assertEqual(check.status,"integrity_ok")
        self.assertEqual(report.size,check.size)
        self.assertEqual(Path(report.root).stat().st_mode&0o777,0o700)

    def test_consent(self):
        spawn=Mock()
        with self.assertRaises(BackupError):
            create(self.device,self.parent,Job(),self.verify,spawn=spawn)
        spawn.assert_not_called()

    def test_encryption_unknown_and_false(self):
        for value in ("false",None):
            self.device.key.side_effect=None
            self.device.key.return_value=value
            spawn=Mock()
            with self.assertRaises(BackupError): self.make(spawn)
            spawn.assert_not_called()
        self.assertFalse(list(self.parent.iterdir()))

    def test_recheck_encryption(self):
        self.device.key.side_effect=["true","1000000000","900000000","false"]
        spawn=Mock()
        with self.assertRaises(BackupError): self.make(spawn)
        spawn.assert_not_called()

    def test_insufficient_space(self):
        with patch("msh.ios_backup.shutil.disk_usage",return_value=SimpleNamespace(free=1)):
            with self.assertRaises(BackupError): self.make()
        self.assertFalse(list(self.parent.iterdir()))

    def test_unencrypted_output_not_success(self):
        r=self.make(self.spawn(encrypted=False))
        self.assertEqual(r.status,"incomplete")
        self.assertFalse((Path(r.root)/INDEX).exists())

    def test_incomplete_output(self):
        r=self.make(self.spawn(finished=False))
        self.assertEqual(r.status,"incomplete")
        self.assertFalse((Path(r.root)/INDEX).exists())

    def test_nonzero_exit_not_success(self):
        r=self.make(self.spawn(returncode=1))
        self.assertEqual(r.status,"incomplete")
        self.assertFalse((Path(r.root)/INDEX).exists())

    def test_tampered_file(self):
        r=self.make()
        p=Path(r.root)/self.device.local_id/"aa"/"sample"
        p.write_bytes(b"modified content!")
        self.assertEqual(check_local(r.root,owner_confirmed=True).status,"integrity_mismatch")

    def test_extra_file_detected(self):
        r=self.make()
        (Path(r.root)/self.device.local_id/"extra").write_bytes(b"extra")
        self.assertEqual(check_local(r.root,owner_confirmed=True).status,"integrity_mismatch")

    def test_missing_file_detected(self):
        r=self.make()
        (Path(r.root)/self.device.local_id/"aa"/"sample").unlink()
        self.assertEqual(check_local(r.root,owner_confirmed=True).status,"integrity_mismatch")

    def test_symlink_rejected(self):
        r=self.make()
        (Path(r.root)/self.device.local_id/"link").symlink_to("/etc/passwd")
        with self.assertRaises(BackupError): check_local(r.root,owner_confirmed=True)

    def test_cancel_before_start(self):
        job=Job();job.cancel.set()
        spawn=Mock()
        self.assertEqual(self.make(spawn,job).status,"cancelled")
        spawn.assert_not_called()

    def test_cancel_running(self):
        job=Job()
        process=Mock()
        process.poll.return_value=None
        def terminate():
            process.poll.return_value=-15
        process.terminate.side_effect=terminate
        def spawn(*args,**kwargs):
            job.cancel.set()
            return process
        r=self.make(spawn,job)
        self.assertEqual(r.status,"cancelled")
        process.terminate.assert_called_once()
        self.assertFalse((Path(r.root)/INDEX).exists())

    def test_catalog_scoped_to_device(self):
        first=self.make()
        other=self.parent/(PREFIX+"other");other.mkdir()
        self.fixture(other,local_id="other-device")
        result=catalog(self.parent,self.device.local_id,owner_confirmed=True)
        self.assertEqual([x.root for x in result],[first.root])
        self.assertEqual(result[0].status,"baseline_present")

    def test_wrong_device_verification(self):
        r=self.make()
        with self.assertRaises(BackupError):
            check_local(r.root,owner_confirmed=True,local_id="other-device")

    def test_no_overwrite(self):
        a=self.make()
        b=self.make()
        self.assertNotEqual(a.root,b.root)
        self.assertEqual(check_local(a.root,owner_confirmed=True).status,"integrity_ok")

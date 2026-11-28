import hashlib
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import Mock

from msh.android import AndroidError
from msh.android_media import BASE
from msh.batch import prepare, copy_batch, Job, Outcome, Report
from msh.connection import APPLE
from msh.migration import from_export, transfer
from test_batch import FakeStorage
from test_import_batch import FakePhone


class VerifiedSource(FakeStorage):
    def export(self, source, destination, *, owner_confirmed):
        result = super().export(source, destination, owner_confirmed=owner_confirmed)
        result["sha256"] = hashlib.sha256(self.files[source]).hexdigest()
        return result


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = VerifiedSource()
        self.verify = lambda: None
        self.phone = FakePhone()
        self.phone.dirs.add(BASE / "Download")
        self.plan = prepare(self.source, ((str(BASE / "DCIM"), "directory"),), self.verify, owner_confirmed=True)

    def backup(self):
        return copy_batch(self.source, self.plan, self.temp.name, Job(), self.verify, owner_confirmed=True)

    def package(self):
        return from_export("old", self.plan, self.backup())

    def move(self, package, target="new", brand="Samsung", consent=True):
        return transfer(package, brand, target, self.phone, Job(), self.verify, owner_confirmed=consent)

    def test_round_trip(self):
        package = self.package()
        result = self.move(package)
        self.assertEqual(result.copied, len(self.plan.entries))
        for entry in package.plan.entries:
            remote = PurePosixPath(result.root) / entry.relative
            self.assertEqual(self.phone.files[remote], self.source.files[str(BASE / entry.relative)])
        self.assertTrue(Path(package.root).exists())

    def test_same_phone_denied(self):
        with self.assertRaises(AndroidError):
            self.move(self.package(), target="old")
        self.assertFalse(self.phone.pushes)

    def test_ios_denied(self):
        with self.assertRaises(AndroidError):
            self.move(self.package(), brand=APPLE)

    def test_fresh_consent(self):
        with self.assertRaises(AndroidError):
            self.move(self.package(), consent=False)
        self.assertFalse(self.phone.pushes)

    def test_partial_backup_denied(self):
        self.source.fail.add(self.plan.entries[0].source)
        with self.assertRaises(AndroidError):
            from_export("old", self.plan, self.backup())

    def test_unverified_digest_denied(self):
        report = self.backup()
        report = Report(report.root, tuple(Outcome(o.entry, "copied") for o in report.outcomes))
        with self.assertRaises(AndroidError):
            from_export("old", self.plan, report)

    def test_report_mismatch_denied(self):
        report = self.backup()
        report = Report(report.root, (report.outcomes[0],)*len(self.plan.entries))
        with self.assertRaises(AndroidError):
            from_export("old", self.plan, report)

    def test_changed_backup_not_transferred(self):
        package = self.package()
        entry = package.plan.entries[0]
        Path(entry.source).write_bytes(b"x"*entry.size)
        report = self.move(package)
        self.assertEqual(report.copied, len(self.plan.entries)-1)
        self.assertEqual(report.outcomes[0].reason, "changed")

    def test_backup_symlink_rejected(self):
        package = self.package()
        path = Path(package.plan.entries[0].source)
        path.unlink()
        path.symlink_to(Path(package.plan.entries[1].source))
        with self.assertRaises(AndroidError):
            self.move(package)
        self.assertFalse(self.phone.pushes)

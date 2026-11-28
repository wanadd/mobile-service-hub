import hashlib
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import patch
from msh.android import AndroidError
from msh.android_media import BASE
from msh.batch import Job
from msh.import_batch import prepare_import, import_batch


class FakePhone:
    def __init__(self):
        self.device = self
        self.dirs = {BASE / "Pictures"}
        self.files = {}
        self.pushes = []
        self.free = 10**10
        self.corrupt = False
        self.on_push = lambda: None

    def checked_remote(self, path, kind):
        path = PurePosixPath(path)
        if path not in (self.dirs if kind == "-d" else self.files):
            raise AndroidError("Missing path")
        return path

    def shell(self, *args, **kwargs):
        command = args[0]
        path = PurePosixPath(args[-1])
        if command == "df":
            return f"Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/fuse {self.free//1024+1} 1 {self.free//1024} 1% /storage"
        if command == "mkdir":
            if path in self.dirs or path in self.files:
                raise AndroidError("Already exists")
            self.dirs.add(path)
        elif command == "test":
            if path in self.dirs or path in self.files:
                raise AndroidError("Already exists")
        elif command == "mv":
            assert args[1:3] == ("-n", "-T")
            source = PurePosixPath(args[-2])
            if path not in self.files and path not in self.dirs:
                self.files[path] = self.files.pop(source)
        else:
            raise AssertionError(args)
        return ""

    def adb(self, *args, **kwargs):
        assert args[0] == "push"
        dest = PurePosixPath(args[2])
        assert dest not in self.files
        self.pushes.append(dest)
        self.files[dest] = b"bad" if self.corrupt else Path(args[1]).read_bytes()
        self.on_push()
        return "OK"

    def remote_hash(self, path):
        return hashlib.sha256(self.files[PurePosixPath(path)]).hexdigest()


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "photos"
        self.source.mkdir()
        (self.source / "a.jpg").write_bytes(b"one")
        (self.source / "sub").mkdir()
        (self.source / "sub" / "b.jpg").write_bytes(b"two")
        self.phone = FakePhone()
        self.verify = lambda: None

    def plan(self):
        return prepare_import([str(self.source)], owner_confirmed=True)

    def transfer(self, plan=None, job=None, category="Pictures"):
        return import_batch(self.phone, plan or self.plan(), category, job or Job(), self.verify,
                            owner_confirmed=True)

    def test_recursive_plan(self):
        p = self.plan()
        self.assertEqual([x.relative for x in p.entries], ["photos/a.jpg", "photos/sub/b.jpg"])
        self.assertEqual(p.bytes, 6)

    def test_consent_before_read(self):
        with self.assertRaises(AndroidError):
            prepare_import(["/missing"])
        with self.assertRaises(AndroidError):
            import_batch(self.phone, self.plan(), "Pictures", Job(), self.verify)
        self.assertFalse(self.phone.pushes)

    def test_reject_symlink(self):
        (self.source / "link").symlink_to(self.source / "a.jpg")
        with self.assertRaises(AndroidError):
            self.plan()

    def test_case_collision(self):
        (self.source / "sub" / "B.JPG").write_bytes(b"other")
        # On case-insensitive hosts create collision using two source roots.
        other = self.root / "other"
        other.mkdir()
        a = self.source / "a.jpg"
        b = other / "A.JPG"
        b.write_bytes(b"other")
        with self.assertRaises(AndroidError):
            prepare_import([str(a), str(b)], owner_confirmed=True)

    def test_success_verified_and_preserves_structure(self):
        job = Job()
        r = self.transfer(job=job)
        root = PurePosixPath(r.root)
        self.assertEqual(r.copied, 2)
        self.assertEqual(self.phone.files[root / "photos/a.jpg"], b"one")
        self.assertEqual(self.phone.files[root / "photos/sub/b.jpg"], b"two")
        self.assertEqual(len(self.phone.files), 2)
        self.assertEqual((self.source / "a.jpg").read_bytes(), b"one")
        progress = []
        while not job.progress.empty():
            progress.append(job.progress.get_nowait())
        self.assertEqual(progress[-1], (2, 2, 2, 6, 6))

    def test_phone_space_preflight(self):
        self.phone.free = 1
        with self.assertRaisesRegex(AndroidError, "space on phone"):
            self.transfer()
        self.assertEqual(len(self.phone.dirs), 1)

    def test_local_space_preflight(self):
        with patch("msh.import_batch.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(AndroidError, "local staging"):
                self.transfer()
        self.assertFalse(self.phone.pushes)

    def test_local_changed_same_size(self):
        plan = self.plan()
        (self.source / "a.jpg").write_bytes(b"new")
        r = self.transfer(plan=plan)
        self.assertEqual(r.copied, 1)
        self.assertEqual(r.outcomes[0].reason, "changed")
        self.assertEqual(len(self.phone.pushes), 1)

    def test_corruption_never_published(self):
        self.phone.corrupt = True
        r = self.transfer()
        self.assertEqual(r.copied, 0)
        self.assertTrue(all(p.name.endswith(".partial") for p in self.phone.files))
        self.assertTrue(all(o.reason == "inspect" for o in r.outcomes))

    def test_stop_between_files(self):
        job = Job()
        self.phone.on_push = job.cancel.set
        r = self.transfer(job=job)
        self.assertEqual(r.copied, 1)
        self.assertEqual(r.outcomes[1].status, "pending")

    def test_disconnect_during_push(self):
        def verify():
            if self.phone.pushes:
                raise RuntimeError("disconnected")
        self.verify = verify
        r = self.transfer()
        self.assertTrue(r.disconnected)
        self.assertEqual(r.copied, 0)
        self.assertEqual(len(self.phone.pushes), 1)

    def test_cancel_before_write(self):
        job = Job()
        job.cancel.set()
        r = self.transfer(job=job)
        self.assertEqual(r.root, "")
        self.assertEqual(len(self.phone.dirs), 1)

    def test_target_allowlist(self):
        with self.assertRaises(AndroidError):
            self.transfer(category="Android/data")

    def test_existing_phone_files_untouched(self):
        existing = BASE / "Pictures" / "a.jpg"
        self.phone.files[existing] = b"existing"
        self.transfer()
        self.assertEqual(self.phone.files[existing], b"existing")

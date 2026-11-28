import tempfile
import unittest
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import patch

from msh.android import AndroidError
from msh.android_media import BASE
from msh.batch import Entry, Plan, Job, prepare, copy_batch


class FakeStorage:
    def __init__(self):
        self.files = {str(BASE / "DCIM" / "Camera" / "a.jpg"): b"sample-a",
                      str(BASE / "DCIM" / "Camera" / "b.jpg"): b"sample-b",
                      str(BASE / "DCIM" / "c.mp4"): b"sample-c"}
        self.fail = set()
        self.calls = []
        self.on_export = lambda: None

    def checked_remote(self, path, kind):
        if path not in self.files or kind != "-f":
            raise AndroidError("Missing source")
        return PurePosixPath(path)

    def shell(self, *args):
        assert args[:3] == ("stat", "-c", "%s")
        return str(len(self.files[args[3]]))

    def list_files(self, folder, *, owner_confirmed):
        assert owner_confirmed
        result = {}
        for file in self.files:
            p = PurePosixPath(file)
            parent = PurePosixPath(folder)
            if not p.is_relative_to(parent):
                continue
            relative = p.relative_to(parent)
            if not relative.parts:
                continue
            child = str(parent / relative.parts[0])
            result[child] = {"path": child, "kind": "directory" if len(relative.parts)>1 else "file"}
        return list(result.values())

    def export(self, source, destination, *, owner_confirmed):
        assert owner_confirmed
        self.calls.append(source)
        if source in self.fail:
            raise AndroidError("Synthetic failure")
        data = self.files[source]
        with Path(destination).open("xb") as f:
            f.write(data)
        self.on_export()
        return {"verified": True, "bytes": len(data)}


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.storage = FakeStorage()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = self.tmp.name
        self.verify = lambda: None

    def plan(self):
        return prepare(self.storage, ((str(BASE / "DCIM"), "directory"),),
                       self.verify, owner_confirmed=True)

    def copy(self, plan, job=None, retry_root=None):
        return copy_batch(self.storage, plan, self.directory, job or Job(),
                          self.verify, owner_confirmed=True, retry_root=retry_root)

    def test_recursive_plan_and_dedup(self):
        folder = str(BASE / "DCIM")
        source = next(iter(self.storage.files))
        plan = prepare(self.storage, ((folder, "directory"), (source, "file")),
                       self.verify, owner_confirmed=True)
        self.assertEqual(len(plan.entries), 3)
        self.assertEqual(plan.bytes, 24)

    def test_plan_consent(self):
        with self.assertRaises(AndroidError):
            prepare(self.storage, ((str(BASE / "DCIM"), "directory"),), self.verify)

    def test_copy_consent(self):
        with self.assertRaises(AndroidError):
            copy_batch(self.storage, self.plan(), self.directory, Job(), self.verify)

    def test_path_outside_shared_storage(self):
        with self.assertRaises(AndroidError):
            prepare(self.storage, (("/data/private", "file"),), self.verify,
                    owner_confirmed=True)

    def test_case_collision(self):
        self.storage.files[str(BASE / "DCIM" / "camera" / "z.jpg")] = b"x"
        with self.assertRaisesRegex(AndroidError, "Conflicting"):
            self.plan()

    def test_file_count_limit(self):
        with patch("msh.batch.MAX_FILES", 2):
            with self.assertRaises(AndroidError):
                self.plan()

    def test_copy_preserves_structure_and_bytes(self):
        plan = self.plan()
        job = Job()
        result = self.copy(plan, job)
        self.assertEqual(result.copied, 3)
        self.assertFalse(result.remaining.entries)
        for e in plan.entries:
            local = Path(result.root) / PurePosixPath(e.source).relative_to(BASE)
            self.assertEqual(local.read_bytes(), self.storage.files[e.source])
        progress = []
        while not job.progress.empty():
            progress.append(job.progress.get_nowait())
        self.assertEqual(progress[-1], (3, 3, 3, 24, 24))

    def test_low_space_no_output(self):
        with patch("msh.batch.shutil.disk_usage", return_value=SimpleNamespace(free=1)):
            with self.assertRaisesRegex(AndroidError, "free space"):
                self.copy(self.plan())
        self.assertFalse(list(Path(self.directory).iterdir()))

    def test_failed_only_retry(self):
        plan = self.plan()
        failing = plan.entries[1].source
        self.storage.fail.add(failing)
        result = self.copy(plan)
        self.assertEqual(result.copied, 2)
        self.assertEqual([e.source for e in result.remaining.entries], [failing])
        self.storage.fail.clear()
        self.storage.calls.clear()
        retry = self.copy(result.remaining, retry_root=result.root)
        self.assertEqual(retry.copied, 1)
        self.assertEqual(self.storage.calls, [failing])

    def test_cancellation_between_files(self):
        job = Job()
        self.storage.on_export = job.cancel.set
        result = self.copy(self.plan(), job)
        self.assertEqual(result.copied, 1)
        self.assertEqual([o.status for o in result.outcomes], ["copied", "pending", "pending"])

    def test_disconnect_preserves_verified_result(self):
        plan = self.plan()
        def verify():
            if self.storage.calls:
                raise RuntimeError("disconnected")
        self.verify = verify
        result = self.copy(plan)
        self.assertTrue(result.disconnected)
        self.assertEqual(result.copied, 1)
        self.assertEqual(len(result.remaining.entries), 2)

    def test_no_overwrite_on_retry(self):
        plan = self.plan()
        first = self.copy(plan)
        local = Path(first.root) / PurePosixPath(plan.entries[0].source).relative_to(BASE)
        local.write_bytes(b"existing")
        again = self.copy(Plan((plan.entries[0],)), retry_root=first.root)
        self.assertEqual(again.copied, 0)
        self.assertEqual(local.read_bytes(), b"existing")

    def test_size_changed(self):
        plan = self.plan()
        self.storage.files[plan.entries[0].source] = b"changed length"
        result = self.copy(plan)
        self.assertEqual(result.outcomes[0].status, "failed")
        self.assertEqual(result.copied, 2)

    def test_retry_root_outside_destination(self):
        with self.assertRaises(AndroidError):
            self.copy(self.plan(), retry_root="/tmp/MobileServiceHub-other")

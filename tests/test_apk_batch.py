import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from msh.apk_batch import run_batch,import_batch,import_folder,AndroidError
from msh.apk_intake import SOURCES

def result(source):
    return None,{"package":SOURCES[source][1],"version_code":2,"version_name":"2","min_sdk":23,"sha256":"a"*64,"bytes":10}

class BatchTests(unittest.TestCase):
    def test_mixed_batch(self):
        def loader(key,*a,**kw):
            if key=="telegram":raise OSError("private-url")
            return result(key)
        with tempfile.TemporaryDirectory() as t:
            r=run_batch(["rustore","telegram","fdroid"],Path(t).resolve(),confirmed=True,loader=loader,cache=lambda *a:None)
            self.assertEqual(r["verified"],2)
            self.assertEqual(r["requested"],3)
            self.assertEqual(r["results"][1]["status"],"not_verified")
            self.assertNotIn("private-url",str(r))
            self.assertFalse(any(x["approved"] for x in r["results"]))
    def test_batch_confirmation_and_duplicate(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve()
            with self.assertRaises(AndroidError):run_batch(["rustore"],root)
            with self.assertRaises(AndroidError):run_batch(["rustore","rustore"],root,confirmed=True)
            with self.assertRaises(AndroidError):run_batch(["rustore"],root,confirmed=True,workers=5)
    def test_cached(self):
        with tempfile.TemporaryDirectory() as t:
            q=Mock()
            r=run_batch(["rustore"],Path(t).resolve(),confirmed=True,cache=lambda k,*a:result(k),loader=q)
            q.assert_not_called();self.assertEqual(r["results"][0]["status"],"cached_verified")
    def test_local_batch(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();raw=b"synthetic";digest=hashlib.sha256(raw).hexdigest()
            (root/"a.apk").write_bytes(raw);(root/"b.apk").write_bytes(raw)
            manifest=root/"batch.json";manifest.write_text(json.dumps({"schema":1,"apps":[{"file":"a.apk","package":"a.test","sha256":digest},{"file":"b.apk","package":"b.test","sha256":"a"*64}]}))
            def verify(p,pkg):return {"package":pkg,"version_code":1,"sha256":hashlib.sha256(p.read_bytes()).hexdigest(),"approved":True}
            report=import_batch(manifest,root/"archive",confirmed=True,verifier=verify)
            self.assertEqual(report["verified"],1)
            files=list((root/"archive"/"local").glob("*.apk"));self.assertEqual(len(files),1)
            r=json.loads(files[0].with_suffix(".json").read_text())
            self.assertFalse(r["approved"]);self.assertFalse(r["redistribution_authorized"])
    def test_traversal(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();m=root/"batch.json"
            m.write_text(json.dumps({"schema":1,"apps":[{"file":"../bad.apk","package":"a.test","sha256":"a"*64}]}))
            with self.assertRaises(AndroidError):import_batch(m,root/"archive",confirmed=True)
    def test_folder_discovery_without_manifest(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();source=root/"incoming";source.mkdir()
            (source/"one app.apk").write_bytes(b"one")
            (source/"two.apk").write_bytes(b"two")
            (source/"ignore.txt").write_text("ignored")
            def verify(p,pkg):
                self.assertIsNone(pkg)
                return {"package":"org.example."+p.read_bytes().decode(),"version_code":1,"sha256":hashlib.sha256(p.read_bytes()).hexdigest()}
            r=import_folder(source,root/"archive",confirmed=True,verifier=verify)
            self.assertEqual(r["verified"],2)
            self.assertEqual(len(list((root/"archive"/"local").glob("*.apk"))),2)
            self.assertFalse(any(x["approved"] for x in r["results"]))
    def test_folder_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();source=root/"incoming";source.mkdir()
            target=root/"real.apk";target.write_bytes(b"test")
            try:(source/"link.apk").symlink_to(target)
            except OSError:self.skipTest("Symlinks unavailable")
            with self.assertRaises(AndroidError):import_folder(source,root/"archive",confirmed=True)

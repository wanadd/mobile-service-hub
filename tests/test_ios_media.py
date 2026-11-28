import hashlib
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import Mock, patch
from types import SimpleNamespace

from msh.ios_media import scan, copy, checked, MediaError
from msh.batch import Job
from msh.ios_install import user_inventory
from msh.ipa import IPAError
import plistlib


class FakeAFC:
    def __init__(self):
        self.files={"DCIM/100APPLE/IMG_001.HEIC":b"image","DCIM/100APPLE/IMG_001.MOV":b"video",
                    "DCIM/100APPLE/IMG_002.AAE":b"edit","DCIM/100APPLE/ignored.txt":b"ignore"}
        self.dirs={"DCIM","DCIM/100APPLE"}
        self.links={"DCIM/link"}
        self.reads={}
        self.corrupt=False
        self.on_read=lambda:None

    def info(self,path):
        if path in self.dirs: return {"st_ifmt":"S_IFDIR"}
        if path in self.links: return {"st_ifmt":"S_IFLNK"}
        if path in self.files:
            return {"st_ifmt":"S_IFREG","st_size":str(len(self.files[path])),"st_mtime":"1"}
        raise MediaError("missing")

    def list(self,path):
        return [".",".."]+[Path(p).name for p in sorted(set(self.files)|self.dirs|self.links) if str(Path(p).parent)==path]

    @contextmanager
    def reader(self,path):
        self.reads[path]=self.reads.get(path,0)+1
        data=self.files[path]
        if self.corrupt and self.reads[path]==2:
            data=b"x"*len(data)
        self.on_read()
        chunks=iter([data,b""])
        yield lambda:next(chunks,b"")


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.afc=FakeAFC()
        self.verify=Mock()

    def plan(self):
        return scan(self.afc,self.verify,owner_confirmed=True)

    def export(self,plan=None,job=None):
        return copy(self.afc,plan if plan is not None else self.plan(),self.tmp.name,job or Job(),self.verify,owner_confirmed=True)

    def test_scan_media_only(self):
        plan=self.plan()
        self.assertEqual(len(plan),3)
        self.assertFalse(self.afc.reads)
        self.assertTrue(all(e.path.startswith("DCIM/100APPLE/") for e in plan))

    def test_scan_consent(self):
        with self.assertRaises(MediaError):
            scan(self.afc,self.verify)
        self.verify.assert_not_called()

    def test_copy_consent(self):
        with self.assertRaises(MediaError):
            copy(self.afc,self.plan(),self.tmp.name,Job(),self.verify)
        self.assertFalse(self.afc.reads)

    def test_paths(self):
        for name in ("../DCIM","DCIM/../secret","/DCIM/a.jpg","Documents/a.jpg","DCIM//a.jpg","DCIM/CON.jpg"):
            with self.subTest(name=name),self.assertRaises(MediaError):
                checked(name)

    def test_verified_copy(self):
        r=self.export()
        self.assertEqual(r.copied,3)
        for o in r.outcomes:
            content=self.afc.files[o.entry.path]
            self.assertEqual((Path(r.root)/o.entry.path).read_bytes(),content)
            self.assertEqual(o.sha256,hashlib.sha256(content).hexdigest())
            self.assertEqual(self.afc.reads[o.entry.path],2)

    def test_second_read_mismatch(self):
        self.afc.corrupt=True
        r=self.export()
        self.assertEqual(r.copied,0)
        self.assertFalse(any(p.is_file() for p in Path(r.root).rglob("*")))

    def test_changed_size(self):
        plan=self.plan()
        self.afc.files[plan[0].path]=b"changed contents"
        r=self.export(plan)
        self.assertEqual(r.outcomes[0].status,"failed")
        self.assertEqual(r.copied,2)

    def test_cancellation(self):
        job=Job()
        self.afc.on_read=job.cancel.set
        r=self.export(job=job)
        self.assertEqual(r.copied,1)
        self.assertEqual(sum(o.status=="pending" for o in r.outcomes),2)

    def test_disconnect(self):
        plan=self.plan()
        self.afc.on_read=lambda: setattr(self.verify,"side_effect",RuntimeError("Disconnected"))
        r=self.export(plan)
        self.assertTrue(r.disconnected)
        self.assertEqual(r.copied,0)

    def test_insufficient_space(self):
        plan=self.plan()
        with patch("msh.ios_media.shutil.disk_usage",return_value=SimpleNamespace(free=1)):
            with self.assertRaises(MediaError): self.export(plan)
        self.assertFalse(list(Path(self.tmp.name).iterdir()))

    def test_existing_destination_never_replaced(self):
        first=self.export()
        second=self.export()
        self.assertNotEqual(first.root,second.root)
        self.assertEqual(first.copied,second.copied)

    def test_name_collision(self):
        self.afc.files["DCIM/100APPLE/img_001.heic"]=b"duplicate"
        with self.assertRaises(MediaError): self.plan()

    def test_directory_changed(self):
        plan=self.plan()
        self.afc.dirs.remove("DCIM/100APPLE")
        self.afc.links.add("DCIM/100APPLE")
        r=self.export(plan)
        self.assertEqual(r.copied,0)


class InventoryTests(unittest.TestCase):
    def test_user_inventory(self):
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=plistlib.dumps([
            {"CFBundleIdentifier":"org.example.app","CFBundleDisplayName":"Demo","CFBundleVersion":"42"}])))
        self.assertEqual(user_inventory("synthetic-device",owner_confirmed=True,runner=runner),
                         (("org.example.app","Demo",None,"42"),))
        args=runner.call_args.args[0]
        self.assertIn("--user",args)
        self.assertNotIn("install",args)

    def test_consent(self):
        runner=Mock()
        with self.assertRaises(IPAError): user_inventory("synthetic-device",runner=runner)
        runner.assert_not_called()

    def test_invalid_response(self):
        runner=Mock(return_value=SimpleNamespace(returncode=1,stdout=b""))
        with self.assertRaises(IPAError): user_inventory("synthetic-device",owner_confirmed=True,runner=runner)

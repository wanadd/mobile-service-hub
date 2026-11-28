import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from msh.connection import APPLE
from msh.contacts import parse,ContactError
from msh.contact_migration import prepare,verified_book,compare
from msh.android import AndroidError
from msh.formats import classify,convert

CARD=b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Test\r\nTEL:+12345678901\r\nEND:VCARD\r\n"
OTHER=CARD.replace(b"FN:Test",b"FN:Other")

class ContactsHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def package(self,source="Samsung",target="ios",clean=False):
        return prepare(parse(CARD+CARD+OTHER),self.root/"transfer.vcf","old",source,target,owner_confirmed=True,remove_exact=clean)

    def test_all_four_routes(self):
        for source in (APPLE,"Samsung"):
            for target,brand in (("ios",APPLE),("android","Samsung")):
                with self.subTest(source=source,target=target):
                    p=self.package(source,target)
                    self.assertEqual(len(verified_book(p,brand,"new",owner_confirmed=True).cards),3)
                    Path(p.path).unlink()

    def test_clean_only_exact(self):
        p=self.package(clean=True)
        self.assertEqual((p.count,p.removed),(2,1))
        self.assertEqual(Path(p.path).read_bytes(),CARD+OTHER)

    def test_wrong_phone_and_consent(self):
        p=self.package()
        with self.assertRaises(AndroidError): verified_book(p,APPLE,"old",owner_confirmed=True)
        with self.assertRaises(AndroidError): verified_book(p,"Samsung","new",owner_confirmed=True)
        with self.assertRaises(ContactError): verified_book(p,APPLE,"new")

    def test_modified_file(self):
        p=self.package()
        Path(p.path).write_bytes(CARD+CARD+OTHER.replace(b"Other",b"Alter"))
        with self.assertRaises(ContactError): verified_book(p,APPLE,"new",owner_confirmed=True)

    def test_line_ending_change_detected(self):
        p=self.package()
        Path(p.path).write_bytes(Path(p.path).read_bytes().replace(b"\r\n",b"\n"))
        with self.assertRaises(ContactError): verified_book(p,APPLE,"new",owner_confirmed=True)

    def test_comparison_multiplicity(self):
        p=self.package()
        dest=self.root/"target.vcf";dest.write_bytes(CARD)
        r=compare(p,dest,APPLE,"new",owner_confirmed=True)
        self.assertEqual((r.source,r.target,r.exact,r.phone_candidates),(3,1,1,3))

    def test_same_source_not_target(self):
        p=self.package()
        with self.assertRaises(ContactError):
            compare(p,p.path,APPLE,"new",owner_confirmed=True)

    def test_no_overwrite(self):
        p=self.package()
        with self.assertRaises(ContactError): self.package()
        self.assertEqual(Path(p.path).read_bytes(),CARD+CARD+OTHER)


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_advisory(self):
        self.assertEqual(classify("x.HEIC","android").status,"review")
        self.assertEqual(classify("x.mp4","ios").status,"review")
        self.assertEqual(classify("x.vcf","ios").kind,"contacts")

    def test_consent(self):
        with self.assertRaises(ValueError): convert(self.root/"x.png",self.root/"x.jpg")

    def test_unsupported(self):
        with self.assertRaises(ValueError): convert(self.root/"x.dng",self.root/"x.jpg",owner_confirmed=True)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe") and Path("/usr/bin/sips").exists(),"Mac media tools")
    def test_real_image_conversion(self):
        src=self.root/"synthetic.png";dst=self.root/"converted.jpg"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=c=red:s=64x64","-frames:v","1",str(src)],check=True,timeout=20)
        original=src.read_bytes()
        r=convert(src,dst,owner_confirmed=True)
        self.assertEqual(src.read_bytes(),original)
        self.assertEqual(r.sha256,hashlib.sha256(dst.read_bytes()).hexdigest())
        with self.assertRaises(ValueError): convert(src,dst,owner_confirmed=True)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg")
    def test_real_video_conversion(self):
        src=self.root/"synthetic.mov";dst=self.root/"converted.mp4"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=c=blue:s=64x64:r=10","-t","1","-c:v","libx264",str(src)],check=True,timeout=20)
        original=src.read_bytes()
        r=convert(src,dst,owner_confirmed=True)
        self.assertEqual(r.kind,"video")
        self.assertEqual(src.read_bytes(),original)
        self.assertEqual(r.sha256,hashlib.sha256(dst.read_bytes()).hexdigest())

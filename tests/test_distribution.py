import base64
import datetime as dt
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
from msh.release import VERSION,canonical,verify_manifest,check,stage,ReleaseError
from msh.station_config import Settings,validate,save,load,diagnostics,atomic_text

URL="https://updates.example.test/release.json"

class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.key=Ed25519PrivateKey.generate()
        self.public=self.key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
        self.data=b"synthetic installer, not executable"
        self.now=dt.datetime.now(dt.timezone.utc)
        self.m={"schema":1,"version":"0.9.1","target":"windows-x64","url":"https://updates.example.test/setup.exe",
                "size":len(self.data),"sha256":hashlib.sha256(self.data).hexdigest(),
                "expires":(self.now+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    def raw(self,m=None):
        m=self.m if m is None else m
        return canonical({"manifest":m,"signature":base64.b64encode(self.key.sign(canonical(m))).decode()})
    def verify(self,m=None,**kw):
        return verify_manifest(self.raw(m),self.public,URL,now=self.now,**kw)
    def test_valid_manifest(self):
        r=self.verify();self.assertEqual(r.version,"0.9.1")
        self.assertEqual(check(URL,self.public,opener=lambda _:io.BytesIO(self.raw())),r)
    def test_wrong_key(self):
        with self.assertRaises(ReleaseError): verify_manifest(self.raw(),b"0"*32,URL)
    def test_tamper(self):
        raw=json.loads(self.raw());raw["manifest"]["size"]+=1
        with self.assertRaises(ReleaseError): verify_manifest(canonical(raw),self.public,URL)
    def test_duplicate_key(self):
        raw=self.raw().replace(b'"schema":1',b'"schema":1,"schema":1')
        with self.assertRaises(ReleaseError): verify_manifest(raw,self.public,URL)
    def test_wrong_target(self):
        with self.assertRaises(ReleaseError): self.verify({**self.m,"target":"macos-arm64"})
    def test_rollback(self):
        with self.assertRaises(ReleaseError): self.verify({**self.m,"version":"0.8.8"})
        with self.assertRaises(ReleaseError): self.verify(minimum="0.9.2")
    def test_expired(self):
        with self.assertRaises(ReleaseError): self.verify({**self.m,"expires":"2000-01-01T00:00:00Z"})
    def test_origin_and_http(self):
        for address in ("https://other.example.test/a.exe","http://updates.example.test/a.exe","https://user@updates.example.test/a.exe"):
            with self.subTest(address=address),self.assertRaises(ReleaseError):
                self.verify({**self.m,"url":address})
    def test_size_bool(self):
        with self.assertRaises(ReleaseError): self.verify({**self.m,"size":True})
    def test_stage_verified(self):
        r=self.verify()
        p=stage(r,self.root,owner_confirmed=True,opener=lambda _:io.BytesIO(self.data))
        self.assertEqual(p.read_bytes(),self.data)
        with self.assertRaises(FileExistsError):
            stage(r,self.root,owner_confirmed=True,opener=lambda _:io.BytesIO(self.data))
    def test_bad_download_not_published(self):
        with self.assertRaises(ReleaseError):
            stage(self.verify(),self.root,owner_confirmed=True,opener=lambda _:io.BytesIO(b"x"*len(self.data)))
        self.assertFalse(list(self.root.iterdir()))
    def test_extra_bytes(self):
        with self.assertRaises(ReleaseError):
            stage(self.verify(),self.root,owner_confirmed=True,opener=lambda _:io.BytesIO(self.data+b"x"))
        self.assertFalse(list(self.root.iterdir()))
    def test_confirmation(self):
        opener=Mock()
        with self.assertRaises(ReleaseError): stage(self.verify(),self.root,opener=opener)
        opener.assert_not_called()
    def test_no_equal_version_download(self):
        r=self.verify({**self.m,"version":VERSION})
        with self.assertRaises(ReleaseError): stage(r,self.root,owner_confirmed=True)

class SettingsTests(unittest.TestCase):
    def test_settings_no_secrets(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/"station.json"
            self.assertEqual(load(p),Settings())
            s=validate("commercial","https://service.example.test/")
            save(p,s)
            self.assertEqual(load(p),s)
            self.assertEqual(set(json.loads(p.read_text())),{"mode","url"})
    def test_insecure_remote(self):
        with self.assertRaises(ValueError): validate("commercial","http://example.test")
    def test_tool_report_no_paths(self):
        r=diagnostics(lambda n:"/private/example/"+n,"win32")
        self.assertNotIn("/private",repr(r));self.assertTrue(all(r["tools"].values()))
        self.assertTrue(r["mac_only"])
    def test_windows_adapter_block(self):
        from msh.workbench import ServiceSession,ServiceUnavailable
        from msh.connection import APPLE
        checker=Mock()
        with patch("msh.workbench.sys.platform","win32"):
            with self.assertRaises(ServiceUnavailable):
                ServiceSession(APPLE,"synthetic").run("ios_media_scan",(True,),checker=checker)
        checker.assert_not_called()

    def test_launcher_standalone_no_token_saved(self):
        from PySide6.QtWidgets import QApplication
        from msh.launcher import Setup
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as t:
            w=Setup(Path(t))
            w.token.setText("synthetic-private-token")
            w.mode.setCurrentIndex(w.mode.findData("standalone"))
            self.assertEqual(w.token.text(),"")
            w.start_session()
            self.assertEqual(load(Path(t)/"station.json").mode,"standalone")
            self.assertNotIn("synthetic-private-token",(Path(t)/"station.json").read_text())
            self.assertIsNone(w.billing)

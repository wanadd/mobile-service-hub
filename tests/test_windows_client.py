import datetime as dt
import hashlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from msh import windows_usb,windows_signature
from msh.connection import wired_android
from msh.release import Release,ReleaseError,stage,stage_verified,TARGET

class WindowsClientTests(unittest.TestCase):
    def test_pnp_aggregate(self):
        d={"apple_interfaces":2,"apple_problem":1,"adb_interfaces":1,"adb_problem":0,"apple_service":"running"}
        result=windows_usb.scan(platform="win32",query=lambda _:d)
        self.assertEqual(result["status"],"observed")
        self.assertEqual(result["apple_problem"],1)
        self.assertIn("не подтверждение",windows_usb.guidance(result))
    def test_invalid_pnp_rejected(self):
        for d in ({"serial":"private"}, {"apple_interfaces":0,"apple_problem":1,"adb_interfaces":0,"adb_problem":0,"apple_service":"running"}):
            self.assertEqual(windows_usb.scan(platform="win32",query=lambda _:d),{"status":"unknown"})
    def test_query_failure(self):
        q=Mock(side_effect=subprocess.TimeoutExpired("powershell",1))
        self.assertEqual(windows_usb.scan(platform="win32",query=q),{"status":"unknown"})
        q.reset_mock()
        self.assertEqual(windows_usb.scan(platform="darwin",query=q),{"status":"unsupported"})
        q.assert_not_called()
    def test_wired_fallback(self):
        q=Mock(return_value="usb:1-2")
        self.assertTrue(wired_android(["serial","device"],platform="win32",runner=q))
        q.assert_called_once_with(["adb","-s","serial","get-devpath"])
        self.assertFalse(wired_android(["serial","device"],platform="darwin",runner=q))
        self.assertFalse(wired_android(["emulator-5554","device","usb:1"],platform="win32",runner=q))
        self.assertFalse(wired_android(["serial","device"],platform="win32",runner=lambda _:"unknown"))
        self.assertFalse(wired_android(["serial","unauthorized"],platform="win32",runner=q))
    def test_signature_pin(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/"test.exe";p.write_bytes(b"synthetic")
            pin="a"*64
            self.assertTrue(windows_signature.verify(p,pin,platform="win32",query=lambda *a,**k:{"status":"Valid","signer_sha256":pin}))
            for d in ({"status":"NotSigned","signer_sha256":pin},{"status":"Valid","signer_sha256":"b"*64}):
                with self.assertRaises(ReleaseError):windows_signature.verify(p,pin,platform="win32",query=lambda *a,**k:d)
            with self.assertRaises(ReleaseError):windows_signature.verify(p,pin,platform="darwin")
    def test_signed_update_refresh(self):
        raw=b"synthetic installer"
        release=Release("0.9.1","https://example.invalid/setup.exe",len(raw),hashlib.sha256(raw).hexdigest(),(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),TARGET)
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(ReleaseError):
                stage_verified(release,t,manifest_url="https://example.invalid/manifest",public_key=b"a"*32,signer_pin="a"*64,owner_confirmed=True,checker=lambda *a,**k:None)
            def staged(r,d,**kw):return stage(r,d,opener=lambda _:io.BytesIO(raw),**kw)
            with self.assertRaises(ReleaseError):
                stage_verified(release,t,manifest_url="https://example.invalid/manifest",public_key=b"a"*32,signer_pin="a"*64,owner_confirmed=True,checker=lambda *a,**k:release,stager=staged,signature=lambda *a:False)
            self.assertEqual(list(Path(t).iterdir()),[])
            path=stage_verified(release,t,manifest_url="https://example.invalid/manifest",public_key=b"a"*32,signer_pin="a"*64,owner_confirmed=True,checker=lambda *a,**k:release,stager=staged,signature=lambda *a:True)
            self.assertEqual(path.read_bytes(),raw)
    def test_signature_reader_cannot_modify_archive(self):
        raw=b"test"
        r=Release("0.9.1","https://example.invalid/setup.exe",len(raw),hashlib.sha256(raw).hexdigest(),(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),TARGET)
        def modify(p):
            p.write_bytes(b"fake")
            return True
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(ReleaseError):stage(r,t,owner_confirmed=True,opener=lambda _:io.BytesIO(raw),verify_file=modify)
            self.assertEqual(list(Path(t).iterdir()),[])

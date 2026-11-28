import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
from msh.apk_intake import intake,allowed,inspect,AndroidError

DATA=b"abcdefghij"
TAG='"test-release"'
class Reply(io.BytesIO):
    def __init__(self,data=b"",status=200,headers=None):
        super().__init__(data);self.status=status;self.headers=headers or {}

def fetch(source,method="GET",headers=None):
    if method=="HEAD":return Reply(headers={"ETag":TAG,"Content-Length":str(len(DATA))})
    a,b=map(int,headers["Range"][6:].split("-"))
    if headers["If-Match"]!=TAG:raise AssertionError
    return Reply(DATA[a:b+1],206,{"ETag":TAG,"Content-Range":f"bytes {a}-{b}/{len(DATA)}"})

def inspector(path,package):
    assert path.read_bytes()==DATA
    return {"package":package,"version_code":1,"bytes":len(DATA),"sha256":hashlib.sha256(DATA).hexdigest(),"approved":True}

class IntakeTests(unittest.TestCase):
    def test_source_allowlist(self):
        self.assertTrue(allowed("rustore","https://static.rustore.ru/release/RuStore.apk"))
        self.assertTrue(allowed("telegram","https://cdn4.telesco.pe/file/Telegram.apk?token=temporary"))
        for url in ("http://telegram.org/dl/android/apk","https://cdn4.telesco.pe.evil.test/file/Telegram.apk","https://telegram.org:8443/dl/android/apk","https://user@telegram.org/dl/android/apk"):
            self.assertFalse(allowed("telegram",url))
    def test_confirmation(self):
        with tempfile.TemporaryDirectory() as t:
            q=Mock()
            with self.assertRaises(AndroidError):intake("rustore",Path(t),fetch=q)
            q.assert_not_called()
    @patch("msh.apk_intake.CHUNK",4)
    def test_resume_and_archive(self):
        calls=[]
        def interrupted(source,method="GET",headers=None):
            if headers:
                calls.append(headers["Range"])
                if headers["Range"]=="bytes=4-7":raise OSError("network")
            return fetch(source,method,headers)
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve()
            with self.assertRaises(OSError):intake("telegram",root,confirmed=True,fetch=interrupted,inspector=inspector)
            self.assertEqual(next((root/"telegram").glob("*.partial")).read_bytes(),DATA[:4])
            self.assertFalse((root/"telegram"/"download.lock").exists())
            calls.clear()
            def resumed(source,method="GET",headers=None):
                if headers:calls.append(headers["Range"])
                return fetch(source,method,headers)
            dest,r=intake("telegram",root,confirmed=True,fetch=resumed,inspector=inspector)
            self.assertEqual(calls,["bytes=4-7","bytes=8-9"])
            self.assertEqual(dest.read_bytes(),DATA)
            self.assertFalse(r["approved"])
            self.assertFalse(r["redistribution_authorized"])
            self.assertFalse(r["publisher_pin_verified"])
            self.assertTrue(dest.with_suffix(".json").is_file())
            self.assertFalse(list((root/"telegram").glob("*.partial")))
    @patch("msh.apk_intake.CHUNK",4)
    def test_wrong_range_not_written(self):
        def wrong(source,method="GET",headers=None):
            if method=="HEAD":return fetch(source,method,headers)
            return Reply(DATA,200,{"ETag":TAG})
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();q=Mock()
            with self.assertRaises(AndroidError):intake("telegram",root,confirmed=True,fetch=wrong,inspector=q)
            self.assertEqual(next((root/"telegram").glob("*.partial")).stat().st_size,0)
            q.assert_not_called()
    def test_inspect_signer_and_metadata(self):
        def runner(args,timeout):
            if args[0]=="apksigner":return "Signer #1 certificate SHA-256 digest: "+"a"*64
            return {"application-id":"ru.vk.store","version-code":"2","version-name":"2.0","min-sdk":"26"}[args[2]]
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/"test.apk";p.write_bytes(DATA)
            r=inspect(p,"ru.vk.store",runner)
            self.assertEqual(r["observed_signers_sha256"],["a"*64])
            with self.assertRaises(AndroidError):inspect(p,"wrong.package",runner)

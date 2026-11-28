import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from msh.package_manifest import sign,verify
from msh.server_metrics import Metrics,ready
from msh.admin import Admin
from msh.postgres_rehearsal import rehearsal
from msh.core import Denied

class InfrastructureTests(unittest.TestCase):
    def setUp(self):
        self.key=Ed25519PrivateKey.generate()
        self.pin=self.key.public_key().public_bytes_raw()
        self.row={"id":"a"*32,"app":"org.example.app","platform":"android","version":"1","build":"42","method":"apk","sha256":"b"*64,"size":123}
        self.expiry=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    def test_signature_bound_to_release(self):
        env=sign(self.row,self.key,self.expiry)
        self.assertEqual(verify(env,self.row,self.pin),self.row)
        with self.assertRaises(ValueError):verify(env,{**self.row,"size":124},self.pin)
        env["manifest"]["release"]["sha256"]="c"*64
        with self.assertRaises(ValueError):verify(env,{**self.row,"sha256":"c"*64},self.pin)
    def test_expired_manifest(self):
        env=sign(self.row,self.key,self.expiry)
        with self.assertRaises(ValueError):verify(env,self.row,self.pin,now=dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=2))
    def test_metrics_no_raw_paths(self):
        m=Metrics();m.observe("/v2/start",200,.023);m.observe("/secret/customer-token",404,.1);m.overload()
        r=m.snapshot()
        self.assertEqual(r["overload_dropped"],1)
        self.assertEqual(sum(x["count"] for x in r["responses"]),2)
        self.assertNotIn("customer-token",str(r))
    def test_readiness(self):
        with tempfile.TemporaryDirectory() as t:
            a=Admin(Path(t)/"db")
            self.assertTrue(ready(a))
    def test_pg_requires_isolation(self):
        with self.assertRaises(Denied):rehearsal("not-read",Mock(),"public",confirmed=True)
        with self.assertRaises(Denied):rehearsal("not-read",Mock(),"msh_rehearsal_0123456789ab")

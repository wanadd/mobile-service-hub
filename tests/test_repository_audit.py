import datetime as dt
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch

from msh import distribution,repository_audit,package_manifest
from msh.admin import Admin
from msh.core import Conflict,Denied


class RepositoryAuditTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name).resolve()
        self.raw=b"synthetic repository bytes"
        self.sha=hashlib.sha256(self.raw).hexdigest()
        self.row=dict(id="a"*32,app="org.example.audit",platform="android",version="1",build="1",method="apk",sha256=self.sha,size=len(self.raw),source="Legacy",active=1)
        self.blob=self.folder/(self.sha+".apk");self.blob.write_bytes(self.raw)

    def audit(self,**kw):return repository_audit.audit(self.folder,[self.row],**kw)

    def test_integrity_and_legacy_are_separate(self):
        report=self.audit();self.assertEqual(report["hash_verified"],1)
        self.assertEqual(report["legacy_active"],1)
        self.assertEqual(report["results"][0]["manifest"],"not_checked_no_pin")
        self.assertNotIn(str(self.folder),json.dumps(report))
        self.blob.write_bytes(b"x"*len(self.raw));self.assertEqual(self.audit()["results"][0]["blob"],"hash_mismatch")
        self.blob.write_bytes(b"x");self.assertEqual(self.audit()["results"][0]["blob"],"size_mismatch")
        self.blob.unlink();self.assertEqual(self.audit()["results"][0]["blob"],"missing")

    def test_budget_and_unsafe_files(self):
        self.assertEqual(self.audit(byte_limit=1)["results"][0]["blob"],"not_checked_budget")
        self.assertEqual(self.audit(seconds=-1)["results"][0]["blob"],"not_checked_timeout")
        target=self.folder/"other";target.write_bytes(self.raw);self.blob.unlink();self.blob.symlink_to(target)
        self.assertEqual(self.audit()["results"][0]["blob"],"unsafe_file")
        self.row["sha256"]="../escape";self.assertEqual(self.audit()["results"][0]["blob"],"invalid_metadata")

    def test_signed_manifest_requires_independent_pin(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key=Ed25519PrivateKey.generate();pin=key.public_key().public_bytes_raw()
        expires=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        side=self.folder/(self.row["id"]+".manifest.json")
        self.assertEqual(self.audit(pin=pin)["results"][0]["manifest"],"missing_or_invalid")
        side.write_text(json.dumps(package_manifest.sign(self.row,key,expires)))
        self.assertEqual(self.audit(pin=pin)["results"][0]["manifest"],"signature_verified")
        wrong=Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        self.assertEqual(self.audit(pin=wrong)["results"][0]["manifest"],"missing_or_invalid")

    def test_admin_and_offline_read_only(self):
        core=Admin(self.folder/"repo.db");org=core.org("One","internal")
        core.catalog_app(self.row["app"],"Audit","android","Synthetic")
        apk=self.folder/"test.apk";apk.write_bytes(self.raw)
        rid=distribution.import_release(core,apk,self.row["app"],"1","1","apk",self.sha,"Legacy",confirmed=True,validator=Mock())
        core.create_user("owner","Synthetic password 123!","owner")
        core.create_user("manager","Synthetic password 123!","manager",org)
        t=core.login("owner","Synthetic password 123!");m=core.login("manager","Synthetic password 123!")
        csrf=core.dashboard(t)["actor"]["csrf"];mcsrf=core.dashboard(m)["actor"]["csrf"]
        core.mutate(t,csrf,"release_state",dict(release=rid,active=1,confirmed=True))
        with self.assertRaises(Denied):core.repository_check(m,mcsrf,rid)
        with self.assertRaises(Denied):core.repository_check(t,"bad",rid)
        self.assertEqual(core.repository_check(t,csrf,rid)["hash_verified"],1)
        path=distribution.root(core)/(self.sha+".apk");path.unlink()
        before=core.path.read_bytes()
        self.assertEqual(repository_audit.offline(core.path)["results"][0]["blob"],"missing")
        self.assertEqual(core.path.read_bytes(),before)
        self.assertEqual(core.repository_check(t,csrf,rid)["results"][0]["blob"],"missing")
        self.assertEqual(core.dashboard(t)["distribution"]["releases"][0]["active"],1)
        def changed(*a,**kw):
            core.mutate(t,csrf,"release_withdraw",dict(release=rid,reason="integrity",confirmed=True))
            return {"results":[]}
        with patch("msh.repository_audit.audit",side_effect=changed),self.assertRaises(Conflict):core.repository_check(t,csrf,rid)

    def test_old_schema_never_migrated(self):
        import sqlite3
        path=self.folder/"legacy.db"
        with sqlite3.connect(path) as db:db.execute("CREATE TABLE legacy(id INTEGER)")
        before=path.read_bytes()
        with self.assertRaisesRegex(ValueError,"schema absent"):repository_audit.offline(path)
        self.assertEqual(path.read_bytes(),before)

    def test_real_http_owner_only(self):
        import http.client
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.parse import urlencode
        from msh.admin_web import handler,COOKIE
        core=Admin(self.folder/"http.db");org=core.org("One","internal")
        core.catalog_app(self.row["app"],"Audit","android","Synthetic")
        apk=self.folder/"http.apk";apk.write_bytes(self.raw)
        rid=distribution.import_release(core,apk,self.row["app"],"1","1","apk",self.sha,"Legacy",confirmed=True,validator=Mock())
        core.create_user("owner","Synthetic password 123!","owner")
        core.create_user("manager","Synthetic password 123!","manager",org)
        owner=core.login("owner","Synthetic password 123!");manager=core.login("manager","Synthetic password 123!")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(core,"http://127.0.0.1:0"));host=f"127.0.0.1:{server.server_port}"
        server.RequestHandlerClass=handler(core,"http://"+host)
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def post(token,csrf,origin=None):
            c=http.client.HTTPConnection(host,timeout=10)
            try:
                c.request("POST","/action",urlencode(dict(action="repository_check",csrf=csrf,release=rid)),headers={"Cookie":COOKIE+"="+token,"Origin":origin or "http://"+host,"Content-Type":"application/x-www-form-urlencoded"})
                res=c.getresponse();return res.status,res.read().decode()
            finally:c.close()
        csrf=core.dashboard(owner)["actor"]["csrf"]
        self.assertEqual(post(manager,core.dashboard(manager)["actor"]["csrf"])[0],403)
        self.assertEqual(post(owner,"bad")[0],403)
        self.assertEqual(post(owner,csrf,"http://evil.test")[0],403)
        status,body=post(owner,csrf);self.assertEqual(status,200);self.assertIn("SHA-256 совпадает",body)
        self.assertNotIn(str(self.folder),body)

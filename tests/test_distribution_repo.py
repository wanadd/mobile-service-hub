import hashlib
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from unittest.mock import Mock
from msh.admin import Admin
from msh.core import Denied,Conflict
from msh import distribution as repo,distribution_client as client
from msh.server import BoundedServer,handler
from msh.client import Client

class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.a=Admin(self.root/"repo.db")
        self.org=self.a.org("One","internal");self.other=self.a.org("Two","wallet")
        self.station=self.a.station(self.org,"S","E","PC");self.token=self.station["token"]
        self.other_token=self.a.station(self.other,"S","E","PC")["token"]
        self.a.create_user("root","Synthetic password 123!","owner")
        self.t=self.a.login("root","Synthetic password 123!")
        self.csrf=self.a.dashboard(self.t)["actor"]["csrf"]
        self.a.catalog_app("org.example.demo","Demo","android","Synthetic")
        self.path=self.root/"test.apk";self.raw=b"synthetic archive"*(repo.CHUNK//17+10);self.path.write_bytes(self.raw)
        self.digest=hashlib.sha256(self.raw).hexdigest()
        self.r=self.import_version()
    def import_version(self,**kw):
        args=dict(source=self.path,app="org.example.demo",version="1.0",build="42",method="apk",digest=self.digest,provenance="Synthetic",confirmed=True,validator=Mock())
        args.update(kw);return repo.import_release(self.a,**args)
    def act(self,action,**kw):
        return self.a.mutate(self.t,self.csrf,action,dict(confirmed=True,**kw))
    def enable(self,r=None,org=None):
        r=r or self.r;org=org or self.org
        self.act("release_state",release=r,active=1);self.act("release_grant",release=r,org=org,active=1)
    def test_disabled_default_and_tenant_scope(self):
        self.assertEqual(repo.catalog(self.a,self.token)["releases"],[])
        self.enable()
        self.assertEqual(repo.catalog(self.a,self.token)["releases"][0]["id"],self.r)
        self.assertEqual(repo.catalog(self.a,self.other_token)["releases"],[])
        with self.assertRaises(Denied):repo.download(self.a,self.other_token,self.r,0)
    def test_idempotence_and_version_conflict(self):
        self.assertEqual(self.import_version(),self.r)
        with self.assertRaises(Conflict):self.import_version(provenance="Changed")
        self.assertNotEqual(self.import_version(version="2.0",build="43"),self.r)
    def test_wrong_hash_and_no_consent(self):
        with self.assertRaises(ValueError):self.import_version(digest="0"*64)
        with self.assertRaises(Denied):self.import_version(confirmed=False)
    def test_revoke_and_disable(self):
        self.enable();repo.download(self.a,self.token,self.r,0)
        self.act("release_grant",release=self.r,org=self.org,active=0)
        with self.assertRaises(Denied):repo.download(self.a,self.token,self.r,0)
        self.enable();self.act("app_state",id="org.example.demo",status="disabled")
        self.assertEqual(repo.catalog(self.a,self.token)["releases"],[])
    def test_station_revocation(self):
        self.enable();self.a.revoke(self.station["id"])
        with self.assertRaises(Denied):repo.download(self.a,self.token,self.r,0)
    def test_manager_cannot_grant(self):
        self.a.create_user("manager","Synthetic password 123!","manager",self.org)
        t=self.a.login("manager","Synthetic password 123!");csrf=self.a.dashboard(t)["actor"]["csrf"]
        with self.assertRaises(Denied):self.a.mutate(t,csrf,"release_state",{"release":self.r,"active":1,"confirmed":True})
        self.assertEqual(self.a.dashboard(t)["distribution"]["releases"],[])
    def test_download_real_http(self):
        self.enable()
        server=BoundedServer(("127.0.0.1",0),handler(self.a));thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        c=Client(f"http://127.0.0.1:{server.server_port}",self.token)
        rows=client.sync(c);self.assertEqual(len(rows),1)
        dest=self.root/"downloads";dest.mkdir()
        path=client.download(c,rows[0],dest,owner_confirmed=True)
        self.assertEqual(path.read_bytes(),self.raw)
        with self.assertRaises(FileExistsError):client.download(c,rows[0],dest,owner_confirmed=True)
    def test_tampered_download_not_published(self):
        self.enable();row=repo.catalog(self.a,self.token)["releases"][0]
        p=repo.root(self.a)/(self.digest+".apk");p.write_bytes(b"x"*len(self.raw))
        c=Mock()
        c.req.side_effect=lambda path,data=None:repo.catalog(self.a,self.token) if data is None else repo.download(self.a,self.token,**data)
        dest=self.root/"downloads";dest.mkdir()
        with self.assertRaises(ValueError):client.download(c,row,dest,owner_confirmed=True)
        self.assertEqual(list(dest.iterdir()),[])
    def test_ios_internal_only_and_observations(self):
        self.a.catalog_app("org.example.ios","iOS","ios","Synthetic")
        path=self.root/"test.ipa";path.write_bytes(self.raw)
        r=self.import_version(source=path,app="org.example.ios",method="adhoc_test")
        with self.assertRaises(Denied):self.act("release_grant",release=r,org=self.other,active=1)
        self.enable(r)
        for _ in range(2):repo.observe(self.a,self.token,r,"iPhone9,3","15.8.8","launch_reported_ok",True)
        self.assertEqual(self.a.dashboard(self.t)["distribution"]["observations"][0]["reports"],1)
        with self.assertRaises(Denied):repo.observe(self.a,self.other_token,r,"iPhone9,3","15.8.8","launch_reported_ok",True)
        self.assertEqual(self.a.dashboard(self.t,self.other)["distribution"]["observations"],[])
        with self.assertRaises(Denied):self.import_version(source=path,app="org.example.ios",method="library")
    def test_invalid_chunk(self):
        self.enable()
        with self.assertRaises(ValueError):repo.download(self.a,self.token,self.r,1)
        with self.assertRaises(ValueError):repo.download(self.a,self.token,self.r,repo.CHUNK*10)

    def test_server_snapshot_and_corruption(self):
        from msh.server_backup import snapshot
        from msh.db_safety import DatabaseError
        out=self.root/"backups";out.mkdir()
        sidecar=self.r+".manifest.json"
        (repo.root(self.a)/sidecar).write_bytes(b'{"synthetic":"manifest"}')
        report=snapshot(self.a.path,out)
        target=Path(report["directory"])
        self.assertTrue((target/"COMPLETE.json").is_file())
        self.assertEqual((target/"commercial.sqlite3.packages"/(self.digest+".apk")).read_bytes(),self.raw)
        self.assertEqual((target/"commercial.sqlite3.packages"/sidecar).read_bytes(),b'{"synthetic":"manifest"}')
        self.assertEqual(Admin(target/"commercial.sqlite3").dashboard(self.t)["distribution"]["releases"][0]["id"],self.r)
        (repo.root(self.a)/(self.digest+".apk")).write_bytes(b"x"*len(self.raw))
        with self.assertRaises(DatabaseError):snapshot(self.a.path,out)
        self.assertEqual(len(list(out.glob("*/COMPLETE.json"))),1)

    def test_revocation_during_download(self):
        self.enable();row=repo.catalog(self.a,self.token)["releases"][0]
        c=Mock()
        def req(path,data=None):
            if data is None:return repo.catalog(self.a,self.token)
            response=repo.download(self.a,self.token,**data)
            self.act("release_grant",release=self.r,org=self.org,active=0)
            return response
        c.req.side_effect=req
        dest=self.root/"downloads";dest.mkdir()
        with self.assertRaises(Denied):client.download(c,row,dest,owner_confirmed=True)
        self.assertEqual(list(dest.iterdir()),[])

    def test_signed_manifest_http(self):
        import datetime as dt
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from msh.package_manifest import sign
        self.enable();row=repo.catalog(self.a,self.token)["releases"][0]
        key=Ed25519PrivateKey.generate()
        expires=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        envelope=sign(row,key,expires)
        import json
        (repo.root(self.a)/(self.r+".manifest.json")).write_text(json.dumps(envelope))
        server=BoundedServer(("127.0.0.1",0),handler(self.a));thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        c=Client(f"http://127.0.0.1:{server.server_port}",self.token)
        dest=self.root/"signed";dest.mkdir()
        with self.assertRaises(ValueError):client.download(c,row,dest,owner_confirmed=True,pin=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        self.assertEqual(list(dest.iterdir()),[])
        result=client.download(c,row,dest,owner_confirmed=True,pin=key.public_key().public_bytes_raw())
        self.assertEqual(result.read_bytes(),self.raw)
        with self.assertRaises(Denied):repo.manifest(self.a,self.other_token,self.r)

    def test_resume_interrupted_transfer(self):
        from urllib.error import URLError
        self.enable();row=repo.catalog(self.a,self.token)["releases"][0]
        c=Mock();c.url="http://127.0.0.1:8770"
        offsets=[];fail=[True]
        def req(path,data=None):
            if data is None:return repo.catalog(self.a,self.token)
            offsets.append(data["offset"])
            if fail[0] and data["offset"]==repo.CHUNK:raise URLError("synthetic interruption")
            return repo.download(self.a,self.token,**data)
        c.req.side_effect=req
        dest=self.root/"resume";dest.mkdir()
        with self.assertRaises(URLError):client.resume_download(c,row,dest,scope="seller-a",owner_confirmed=True)
        prefix=next(dest.glob(".msh-resume-*/prefix"));self.assertEqual(prefix.stat().st_size,repo.CHUNK)
        fail[0]=False;offsets.clear()
        result=client.resume_download(c,row,dest,scope="seller-a",owner_confirmed=True)
        self.assertEqual(offsets[0],repo.CHUNK)
        self.assertEqual(result.read_bytes(),self.raw)
        self.assertEqual(list(dest.iterdir()),[result])

    def test_resume_rejects_corrupted_prefix(self):
        from urllib.error import URLError
        self.enable();row=repo.catalog(self.a,self.token)["releases"][0]
        c=Mock();c.url="http://127.0.0.1:8770"
        fail=[True]
        def req(path,data=None):
            if data is None:return repo.catalog(self.a,self.token)
            if fail[0] and data["offset"]==repo.CHUNK:raise URLError("interrupt")
            return repo.download(self.a,self.token,**data)
        c.req.side_effect=req
        dest=self.root/"resume";dest.mkdir()
        with self.assertRaises(URLError):client.resume_download(c,row,dest,scope="seller-a",owner_confirmed=True)
        prefix=next(dest.glob(".msh-resume-*/prefix"));prefix.write_bytes(b"x"*repo.CHUNK)
        fail[0]=False
        with self.assertRaises(ValueError):client.resume_download(c,row,dest,scope="seller-a",owner_confirmed=True)
        self.assertEqual(list(dest.iterdir()),[])

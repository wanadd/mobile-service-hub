import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch

from msh import distribution,release_lifecycle
from msh.admin import Admin
from msh.admin_web import dashboard
from msh.core import Conflict,Denied


class ReleaseLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name).resolve();self.core=Admin(self.path/"repo.db")
        self.org=self.core.org("One","internal");self.other=self.core.org("Two","internal")
        self.station=self.core.station(self.org,"S","E","PC")["token"]
        self.core.create_user("owner","Synthetic password 123!","owner")
        self.t=self.core.login("owner","Synthetic password 123!");self.csrf=self.core.dashboard(self.t)["actor"]["csrf"]
        self.package="org.example.lifecycle";self.core.catalog_app(self.package,"Test","android","Synthetic")
        self.apk=self.path/"test.apk";self.apk.write_bytes(b"synthetic archive")
        self.sha=hashlib.sha256(self.apk.read_bytes()).hexdigest()
        self.review={"schema":1,"package":self.package,"version":"1.0","build":"7","sha256":self.sha,
            "signers":["a"*64],"publisher_ref":"PUB-001","rights_ref":"RIGHTS-001","scope":"repository_distribution"}
        self.actual={"package":self.package,"version_name":"1.0","version_code":7,"sha256":self.sha,"observed_signers_sha256":["a"*64]}
        self.args=dict(source=self.apk,app=self.package,version="1.0",build="7",method="apk",digest=self.sha,provenance="Synthetic",confirmed=True,validator=Mock())
        self.r=distribution.import_release(self.core,**self.args)
        self.act("release_state",active=1)
        for org in (self.org,self.other):self.act("release_grant",active=1,org=org)

    def act(self,action,**data):
        return self.core.mutate(self.t,self.csrf,action,dict(release=self.r,confirmed=True,**data))

    def withdraw(self):self.act("release_withdraw",reason="rights")

    def test_withdrawal_revokes_all_and_blocks_old_controls(self):
        self.withdraw()
        self.assertEqual(distribution.catalog(self.core,self.station)["releases"],[])
        for call in (lambda:distribution.download(self.core,self.station,self.r,0),lambda:distribution.manifest(self.core,self.station,self.r),lambda:self.act("release_state",active=1),lambda:self.act("release_state",active=0),lambda:self.act("release_grant",active=1,org=self.other)):
            with self.assertRaises(Denied):call()
        d=self.core.dashboard(self.t);self.assertEqual(d["distribution"]["releases"][0]["lifecycle"],"withdrawn")
        self.assertTrue(all(r["active"]==0 for r in d["distribution"]["grants"]))
        self.assertIn("Отозвана",dashboard(d));self.assertIn("release_withdraw_rights",[x["action"] for x in d["audit"]])
        self.assertEqual(distribution.import_release(self.core,**self.args),self.r)
        self.assertEqual(distribution.catalog(self.core,self.station)["releases"],[])

    def test_owner_confirmation_and_reason(self):
        with self.assertRaises(ValueError):self.act("release_withdraw",reason="unknown")
        with self.assertRaises(Denied):self.core.mutate(self.t,self.csrf,"release_withdraw",{"release":self.r,"reason":"rights","confirmed":False})
        self.core.create_user("manager","Synthetic password 123!","manager",self.org)
        token=self.core.login("manager","Synthetic password 123!");csrf=self.core.dashboard(token)["actor"]["csrf"]
        with self.assertRaises(Denied):self.core.mutate(token,csrf,"release_withdraw",{"release":self.r,"reason":"rights","confirmed":True})
        self.assertEqual(len(distribution.catalog(self.core,self.station)["releases"]),1)

    def test_reopen_requires_fresh_review_and_new_grants(self):
        self.withdraw()
        with patch("msh.apk_intake.inspect",return_value=self.actual):
            result=release_lifecycle.reopen(self.core,self.r,self.review,confirmed=True)
        self.assertEqual(result["state"],"inactive");self.assertFalse(result["grants_restored"])
        self.act("release_state",active=1)
        self.assertEqual(distribution.catalog(self.core,self.station)["releases"],[])
        self.act("release_grant",active=1,org=self.org)
        self.assertEqual(len(distribution.catalog(self.core,self.station)["releases"]),1)
        self.withdraw()
        with self.assertRaises(Denied):release_lifecycle.reopen(self.core,self.r,self.review,confirmed=True)
        with patch("msh.apk_intake.inspect",return_value=self.actual):
            release_lifecycle.reopen(self.core,self.r,dict(self.review,rights_ref="RIGHTS-002"),confirmed=True)
        self.assertEqual(distribution.catalog(self.core,self.station)["releases"],[])

    def test_tampered_blob_and_wrong_signer_stay_withdrawn(self):
        self.withdraw()
        with patch("msh.apk_intake.inspect",return_value=dict(self.actual,observed_signers_sha256=["b"*64])):
            with self.assertRaises(Denied):release_lifecycle.reopen(self.core,self.r,self.review,confirmed=True)
        blob=distribution.root(self.core)/(self.sha+".apk");blob.write_bytes(b"x"*len(self.apk.read_bytes()))
        with self.assertRaises(Conflict):release_lifecycle.reopen(self.core,self.r,self.review,confirmed=True)
        self.assertEqual(self.core.dashboard(self.t)["distribution"]["releases"][0]["lifecycle"],"withdrawn")

    def test_concurrent_new_withdrawal_invalidates_review(self):
        self.withdraw()
        def inspect(*_):
            self.act("release_withdraw",reason="signer")
            return self.actual
        with patch("msh.apk_intake.inspect",side_effect=inspect),self.assertRaises(Conflict):
            release_lifecycle.reopen(self.core,self.r,self.review,confirmed=True)
        self.assertEqual(distribution.catalog(self.core,self.station)["releases"],[])

    def test_newest_android_build_advisory(self):
        from msh.distribution_client import newest_android_ids
        def row(i,app,build,platform="android"):
            return dict(id=i,app=app,build=build,platform=platform)
        rows=[row("a","one","9"),row("b","one","10"),row("c","two","3"),row("d","two","03"),row("e","three","x"),row("f","three","7"),row("g","ios","99","ios")]
        self.assertEqual(newest_android_ids(rows),frozenset({"b"}))

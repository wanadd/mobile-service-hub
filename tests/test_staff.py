import tempfile
import unittest
import uuid
import json
from pathlib import Path
from threading import Thread
from unittest.mock import Mock
from msh.admin import Admin
from msh.core import Denied,Conflict
from msh import staff,staff_client
from msh.server import BoundedServer,handler
from msh.client import Client
from msh.billing import Billing
from msh.db_safety import inspect

class StaffTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.a=Admin(self.root/"db.sqlite3")
        self.org=self.a.org("Network","internal")
        self.other=self.a.org("Other","internal")
        self.station=self.a.station(self.org,"Shop","Alice","PC")
        self.bob=self.a.add_employee(self.station["store"],"Bob")
        self.otherstation=self.a.station(self.other,"Other shop","Other seller","PC")
        self.a.create_user("owner","Synthetic password 123!","owner")
        self.admin=self.a.login("owner","Synthetic password 123!")
        self.csrf=self.a.dashboard(self.admin)["actor"]["csrf"]
        self.a.catalog_app("org.example.demo","Demo","android","Synthetic")
    def code(self,e):
        return self.a.mutate(self.admin,self.csrf,"issue_seller_code",{"id":e,"confirmed":True})["seller_code"]
    def login(self,code):
        return staff.login(self.a,self.station["token"],code)
    def start(self,token,request=None):
        return self.a.start(token,request or uuid.uuid4().hex,"app.install","android","apk_verified",1,{"plan":"internal","price":14900,"units":1},"org.example.demo")
    def test_required_code_and_attribution(self):
        legacy=self.start(self.station["token"])
        code=self.code(self.bob)
        self.assertEqual(len(code),12)
        with self.assertRaises(Denied):self.start(self.station["token"])
        s=self.login(code)
        r=self.start(s["session"])
        self.assertEqual(r["employee"],self.bob)
        self.assertEqual(self.a.overview(s["session"])["employee"],"Bob")
        self.a.submit(s["session"],r["id"],{"kind":"apk","outcome":"complete","expected":1,"verified_count":1})
        self.a.review(r["id"],"succeeded","admin",confirmed=True)
        report=self.a.dashboard(self.admin,self.org)["staff"]
        b=next(x for x in report["employees"] if x["id"]==self.bob)
        self.assertEqual((b["success"],b["reference"],report["unattributed_legacy"]),(1,14900,1))
        self.assertTrue(inspect(self.a.path)["ok"])
    def test_switch_blocks_old_and_cross_seller_history(self):
        ca=self.code(self.station["employee"]);cb=self.code(self.bob)
        a=self.login(ca);r=self.start(a["session"])
        b=self.login(cb)
        with self.assertRaises(Denied):self.a.overview(a["session"])
        self.assertEqual(self.a.history(b["session"]),[])
        with self.assertRaises(Denied):self.a.lookup(b["session"],r["request"])
        with self.assertRaises(Conflict):self.start(b["session"],r["request"])
        with self.assertRaises(Denied):self.a.submit(b["session"],r["id"],{"kind":"apk","outcome":"complete","expected":1,"verified_count":1})
        a2=self.login(ca)
        self.assertEqual(self.a.lookup(a2["session"],r["request"])["id"],r["id"])
    def test_store_scope_and_rotation(self):
        code=self.code(self.bob)
        with self.assertRaises(Denied):staff.login(self.a,self.otherstation["token"],code)
        a=self.login(code)
        new=self.code(self.bob)
        with self.assertRaises(Denied):self.a.overview(a["session"])
        with self.assertRaises(Denied):self.login(code)
        self.assertEqual(self.login(new)["employee_id"],self.bob)
    def test_station_token_rotation(self):
        code=self.code(self.bob);a=self.login(code)
        self.a.mutate(self.admin,self.csrf,"rotate_station",{"id":self.station["id"]})
        with self.assertRaises(Denied):self.a.overview(a["session"])
    def test_rate_limit_commits_failures(self):
        code=self.code(self.bob)
        for _ in range(5):
            with self.assertRaises(Denied):staff.login(self.a,self.station["token"],"invalid",clock=lambda:900)
        with self.assertRaises(Denied):staff.login(self.a,self.station["token"],code,clock=lambda:900)
        self.assertEqual(staff.login(self.a,self.station["token"],code,clock=lambda:1800)["employee_id"],self.bob)
    def test_logout_and_deactivate(self):
        code=self.code(self.bob);a=self.login(code)
        staff.logout(self.a,a["session"])
        with self.assertRaises(Denied):self.a.overview(a["session"])
        a=self.login(code);self.a.deactivate_employee(self.bob)
        with self.assertRaises(Denied):self.a.overview(a["session"])
    def test_manager_scope_and_no_raw_secret(self):
        self.a.create_user("manager","Synthetic password 123!","manager",self.org)
        t=self.a.login("manager","Synthetic password 123!");csrf=self.a.dashboard(t)["actor"]["csrf"]
        with self.assertRaises(Denied):self.a.mutate(t,csrf,"issue_seller_code",{"id":self.otherstation["employee"],"confirmed":True})
        code=self.a.mutate(t,csrf,"issue_seller_code",{"id":self.bob,"confirmed":True})["seller_code"]
        s=self.login(code)
        d=json.dumps(self.a.dashboard(t))
        self.assertNotIn(code,d);self.assertNotIn(s["session"],d)
        self.assertNotIn(code.encode(),self.a.path.read_bytes())
    def test_activity_report_not_sales(self):
        s=self.login(self.code(self.bob))["session"]
        a=staff.activity_start(self.a,s,uuid.uuid4().hex,"diagnostics")
        staff.activity_finish(self.a,s,a["id"],"returned")
        staff.activity_finish(self.a,s,a["id"],"returned")
        with self.assertRaises(Conflict):staff.activity_finish(self.a,s,a["id"],"error")
        b=next(x for x in self.a.dashboard(self.admin,self.org)["staff"]["employees"] if x["id"]==self.bob)
        self.assertEqual((b["activity"],b["returned"],b["success"]),(1,1,0))
    def test_expiry(self):
        s=self.login(self.code(self.bob))["session"]
        with self.a.tx() as db:db.execute("UPDATE staff_session SET expires=0")
        with self.assertRaises(Denied):self.a.overview(s)
    def test_presence_recent_and_logout(self):
        s=self.login(self.code(self.bob))["session"]
        self.assertTrue(staff.heartbeat(self.a,s)["seen"]>0)
        p=self.a.dashboard(self.admin,self.org)["staff"]["presence"]
        self.assertEqual(p[0]["state"],"recent")
        self.assertEqual(p[0]["employee"],"Bob")
        staff.logout(self.a,s)
        self.assertEqual(self.a.dashboard(self.admin,self.org)["staff"]["presence"][0]["state"],"stale")
    def test_http_login_and_reconcile_identity(self):
        code=self.code(self.bob)
        server=BoundedServer(("127.0.0.1",0),handler(self.a))
        t=Thread(target=server.serve_forever,daemon=True);t.start()
        self.addCleanup(t.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        url=f"http://127.0.0.1:{server.server_port}"
        s=staff_client.login(url,self.station["token"],code)
        b=Billing(url,s.pop("session"),self.root/"journal.db",seller=s)
        b.journal.begin("synthetic")
        s2=staff_client.login(url,self.station["token"],code)
        b2=Billing(url,s2.pop("session"),self.root/"journal.db",seller=s2)
        self.assertEqual(b2.journal.get()[0],"synthetic")
        self.assertEqual(b2.overview()["account"]["employee"],"Bob")
        b2.logout()
    def test_provision_only_station_secret(self):
        staff_client.provision(self.root,"http://127.0.0.1:8770",self.station["token"])
        self.assertEqual(staff_client.configured(self.root)[1],self.station["token"])
        self.assertEqual((self.root/"station-credential.json").stat().st_mode&0o777,0o600)

import tempfile
import unittest
import uuid
from pathlib import Path
from msh.admin import Admin
from msh import staff,business
from msh.core import Denied,Conflict
from msh.admin_web import dashboard,money

class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.a=Admin(Path(self.tmp.name)/"business.db")
        self.org=self.a.org("Network","internal")
        self.other=self.a.org("Other","internal")
        self.st=self.a.station(self.org,"Shop","Seller","PC")
        self.a.create_user("root","Synthetic password 123!","owner")
        self.token=self.a.login("root","Synthetic password 123!")
        self.csrf=self.a.dashboard(self.token)["actor"]["csrf"]
        code=self.act("issue_seller_code",id=self.st["employee"])["seller_code"]
        self.s=staff.login(self.a,self.st["token"],code)["session"]
        self.a.catalog_app("org.example.test","App","android","Synthetic")
    def act(self,action,**kw):
        kw.setdefault("confirmed",True)
        return self.a.mutate(self.token,self.csrf,action,kw)
    def operation(self,confirmed=True):
        r=self.a.start(self.s,uuid.uuid4().hex,"app.install","android","apk_verified",1,{"plan":"internal","price":14900,"units":1},"org.example.test")
        if confirmed:
            self.a.submit(self.s,r["id"],{"kind":"apk","outcome":"complete","expected":1,"verified_count":1})
            self.a.review(r["id"],"succeeded","admin",confirmed=True)
        return r["id"]
    def report(self):
        return self.a.dashboard(self.token,self.org)["business"]
    def test_actual_not_reference_or_wallet(self):
        op=self.operation()
        self.assertEqual(self.report()["pending_count"],1)
        self.assertEqual(self.report()["totals"]["revenue"],0)
        self.act("retail_record",op=op,amount=120000,cost=30000)
        b=self.report()
        self.assertEqual(b["totals"],{"units":1,"revenue":120000,"cost":30000,"margin":90000})
        self.assertEqual(b["pending_count"],0)
        self.assertEqual(self.a.dashboard(self.token,self.org)["summary"]["charged"],0)
    def test_no_pending_or_unattributed_record(self):
        with self.assertRaises(Denied):self.act("retail_record",op=self.operation(False),amount=100,cost=0)
    def test_idempotence_and_correction(self):
        op=self.operation()
        r=self.act("retail_record",op=op,amount=1000,cost=200)["target"]
        self.assertEqual(self.act("retail_record",op=op,amount=1000,cost=200)["target"],r)
        with self.assertRaises(Conflict):self.act("retail_record",op=op,amount=1500,cost=200)
        self.act("retail_void",id=r,reason="correction")
        self.assertEqual(self.report()["pending_count"],1)
        self.act("retail_record",op=op,amount=1500,cost=200)
        self.assertEqual(self.report()["totals"]["revenue"],1500)
        self.assertEqual(len(self.report()["records"]),2)
    def test_refund_closed(self):
        op=self.operation();r=self.act("retail_record",op=op,amount=1000,cost=100)["target"]
        self.act("retail_void",id=r,reason="refund")
        self.assertEqual(self.report()["totals"]["revenue"],0)
        self.assertEqual(self.report()["pending_count"],0)
        with self.assertRaises(Denied):self.act("retail_record",op=op,amount=1000,cost=100)
    def test_plan_bonus_and_period(self):
        self.act("retail_record",op=self.operation(),amount=100000,cost=20000)
        self.act("business_goal",kind="employee",target=self.st["employee"],month=business.current_month(),units=10,revenue=200000,bonus_bps=1500)
        self.act("business_goal",kind="store",target=self.st["store"],month=business.current_month(),units=20,revenue=400000,bonus_bps=0)
        g=next(r for r in self.report()["goals"] if r["kind"]=="employee")
        self.assertEqual((g["actual"]["units"],g["revenue_pct"],g["estimated_bonus"]),(1,50,12000))
        self.assertEqual(self.a.dashboard(self.token,self.org,30,"2001-01")["business"]["goals"],[])
    def test_negative_margin_bonus_zero(self):
        self.act("retail_record",op=self.operation(),amount=100,cost=500)
        self.act("business_goal",kind="employee",target=self.st["employee"],month=business.current_month(),units=1,revenue=0,bonus_bps=1000)
        self.assertEqual(self.report()["goals"][0]["estimated_bonus"],0)
        self.assertEqual(money(-400),"-4.00 ₽")
    def test_scope_and_readonly(self):
        op=self.operation()
        self.a.create_user("manager","Synthetic password 123!","manager",self.other)
        t=self.a.login("manager","Synthetic password 123!");csrf=self.a.dashboard(t)["actor"]["csrf"]
        with self.assertRaises(Denied):self.a.mutate(t,csrf,"retail_record",{"op":op,"amount":1000,"cost":0,"confirmed":True})
        self.assertEqual(self.a.dashboard(t)["business"]["pending_count"],0)
        with self.assertRaises(Denied):self.a.dashboard(t,self.org)
        self.a.create_user("viewer","Synthetic password 123!","viewer",self.org)
        v=self.a.login("viewer","Synthetic password 123!");csrf=self.a.dashboard(v)["actor"]["csrf"]
        with self.assertRaises(Denied):self.a.mutate(v,csrf,"retail_record",{"op":op,"amount":1000,"cost":0,"confirmed":True})
    def test_tariff_does_not_invent_revenue(self):
        self.act("business_tariff",org=self.org,service="app.install",price=100000,cost=25000)
        self.operation()
        r=self.report()
        self.assertEqual(r["pending"][0]["suggested_price"],100000)
        self.assertEqual(r["totals"]["revenue"],0)
    def test_amount_and_confirmation(self):
        self.assertEqual(business.hundredths("123,45"),12345)
        for bad in ("-1","1.123","1e6","NaN","1000000000"):
            with self.assertRaises(ValueError):business.hundredths(bad)
        with self.assertRaises(Denied):self.act("retail_record",op=self.operation(),amount=1,cost=0,confirmed=False)
        with self.assertRaises(ValueError):self.act("business_goal",kind="store",target=self.st["store"],month="2026-11",units=1,revenue=1,bonus_bps=1)
    def test_csv_sanitized_and_html(self):
        self.act("retail_record",op=self.operation(),amount=100,cost=500)
        report=self.report()
        report["groups"]["employee"][0]["name"]="=1+1"
        self.assertIn("'=1+1",business.csv_report(report))
        self.assertIn("Продажи, планы и мотивация",dashboard(self.a.dashboard(self.token)))
        self.assertIn("/business.csv",dashboard(self.a.dashboard(self.token)))
    def test_authenticated_csv(self):
        from threading import Thread
        from http.client import HTTPConnection
        from http.server import ThreadingHTTPServer
        from msh.admin_web import handler
        self.act("retail_record",op=self.operation(),amount=1000,cost=300)
        self.a.create_user("manager","Synthetic password 123!","manager",self.org)
        t=self.a.login("manager","Synthetic password 123!")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.a,"http://127.0.0.1:0"))
        host=f"127.0.0.1:{server.server_port}"
        server.RequestHandlerClass=handler(self.a,"http://"+host)
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def get(path,cookie=None):
            c=HTTPConnection(host,timeout=10)
            try:
                c.request("GET",path,headers={"Host":host,**({"Cookie":"msh_admin="+cookie} if cookie else {})})
                r=c.getresponse();return r.status,dict(r.getheaders()),r.read().decode("utf-8")
            finally:c.close()
        self.assertEqual(get("/business.csv")[0],303)
        status,headers,body=get("/business.csv?days=7",t)
        self.assertEqual(status,200)
        self.assertIn("attachment",headers["Content-Disposition"])
        self.assertIn("Seller",body);self.assertIn("1000;300;700",body)
        self.assertNotIn("Other",body)
        self.assertEqual(get("/business.csv?org="+self.other,t)[0],403)
    def test_retail_integrity_check(self):
        from msh.db_safety import inspect
        self.act("retail_record",op=self.operation(),amount=1000,cost=300)
        self.assertTrue(inspect(self.a.path)["ok"])
        with self.a.tx() as db:db.execute("UPDATE retail_record SET org=?",(self.other,))
        self.assertEqual(inspect(self.a.path)["checks"]["retail_scope_mismatch"],1)

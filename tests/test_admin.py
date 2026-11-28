import tempfile
import unittest
import uuid
import json
import http.client
from pathlib import Path
from threading import Thread
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode
from msh.admin import Admin
from msh.admin_web import handler, dashboard
from msh.core import Denied, Conflict

PASSWORD="Synthetic test password 123!"


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"admin.db"
        self.a=Admin(self.path,sandbox=True)
        self.o=self.a.org("Test organization","wallet")
        self.other=self.a.org("Other private organization","credits")
        self.a.create_user("root",PASSWORD,"owner")
        self.a.create_user("manager",PASSWORD,"manager",self.o)
        self.a.create_user("viewer",PASSWORD,"viewer",self.o)
        self.token=self.a.login("root",PASSWORD)
        self.csrf=self.a.dashboard(self.token)["actor"]["csrf"]

    def act(self,action,**data):
        return self.a.mutate(self.token,self.csrf,action,data)

    def user(self,login):
        token=self.a.login(login,PASSWORD)
        return token,self.a.dashboard(token)["actor"]["csrf"]

    def test_password_storage(self):
        with self.a.tx() as db:
            rows=db.execute("SELECT salt,digest FROM admin_user").fetchall()
            self.assertEqual(len({r["salt"] for r in rows}),3)
            self.assertNotIn(PASSWORD,repr([tuple(r) for r in rows]))
        with self.assertRaises(Denied): self.a.login("root","wrong")

    def test_session_rotation_logout(self):
        new=self.a.login("root",PASSWORD)
        with self.assertRaises(Denied): self.a.dashboard(self.token)
        csrf=self.a.dashboard(new)["actor"]["csrf"]
        self.a.logout(new,csrf)
        with self.assertRaises(Denied): self.a.dashboard(new)

    def test_scope_and_read_only(self):
        t,c=self.user("manager")
        d=self.a.dashboard(t)
        self.assertEqual([x["id"] for x in d["orgs"]],[self.o])
        self.assertNotIn("Other private organization",json.dumps(d))
        with self.assertRaises(Denied): self.a.dashboard(t,self.other)
        with self.assertRaises(Denied): self.a.mutate(t,c,"store",{"org":self.other,"name":"bad"})
        t,c=self.user("viewer")
        with self.assertRaises(Denied): self.a.mutate(t,c,"store",{"org":self.o,"name":"bad"})

    def test_csrf_and_station_token(self):
        with self.assertRaises(Denied): self.a.mutate(self.token,"bad","store",{"org":self.o,"name":"bad"})
        station=self.a.station(self.o,"S","E","PC")
        with self.assertRaises(Denied): self.a.dashboard(station["token"])

    def test_network_and_audit(self):
        store=self.act("store",org=self.o,name="S")["target"]
        employee=self.act("employee",store=store,name="E")["target"]
        station=self.act("station",store=store,employee=employee,name="PC")
        secret=station["station_token"]
        self.assertEqual(self.a.overview(secret)["store"],"S")
        d=self.a.dashboard(self.token)
        self.assertNotIn(secret,json.dumps(d))
        rotated=self.act("rotate_station",id=station["target"])["station_token"]
        with self.assertRaises(Denied): self.a.overview(secret)
        self.assertEqual(self.a.overview(rotated)["employee"],"E")
        self.act("revoke_station",id=station["target"])
        with self.assertRaises(Denied): self.a.overview(rotated)
        self.assertIn("rotate_station",{r["action"] for r in self.a.dashboard(self.token)["audit"]})

    def test_cross_store_employee(self):
        a=self.act("store",org=self.o,name="S")["target"]
        b=self.act("store",org=self.other,name="S")["target"]
        e=self.act("employee",store=b,name="E")["target"]
        with self.assertRaises(Denied): self.act("station",store=a,employee=e,name="bad")

    def test_admin_revoke(self):
        t,c=self.user("manager")
        self.a.revoke_user("manager")
        with self.assertRaises(Denied): self.a.dashboard(t)

    def test_expiry(self):
        with self.a.tx() as db: db.execute("UPDATE admin_session SET expires=0")
        with self.assertRaises(Denied): self.a.dashboard(self.token)

    def test_sandbox_idempotency(self):
        p=uuid.uuid4().hex
        self.act("payment_create",id=p,org=self.o,unit="wallet",amount=10000)
        self.act("payment_create",id=p,org=self.o,unit="wallet",amount=10000)
        self.act("payment_finish",id=p,decision="paid")
        self.act("payment_finish",id=p,decision="paid")
        d=self.a.dashboard(self.token,self.o)
        self.assertEqual(d["orgs"][0]["wallet"],10000)
        self.assertEqual(len(d["ledger"]),1)
        with self.assertRaises(Conflict): self.act("payment_finish",id=p,decision="failed")

    def test_sandbox_failed(self):
        p=uuid.uuid4().hex
        self.act("payment_create",id=p,org=self.o,unit="wallet",amount=10000)
        self.act("payment_finish",id=p,decision="failed")
        self.assertEqual(self.a.dashboard(self.token,self.o)["orgs"][0]["wallet"],0)

    def test_sandbox_separation(self):
        with self.assertRaises(Denied): Admin(self.path,sandbox=False)
        normal=Admin(Path(self.tmp.name)/"normal.db")
        org=normal.org("N","wallet")
        with self.assertRaises(Denied): Admin(normal.path,sandbox=True)
        normal.create_user("root",PASSWORD,"owner")
        token=normal.login("root",PASSWORD)
        csrf=normal.dashboard(token)["actor"]["csrf"]
        with self.assertRaises(Denied):
            normal.mutate(token,csrf,"payment_create",{"id":uuid.uuid4().hex,"org":org,"unit":"wallet","amount":100})

    def test_catalog_pricing_manager_denied(self):
        self.act("app",id="org.example.app",name="App",platform="android",source="Synthetic")
        self.act("price",service="app.install",price=18000,units=2)
        t,c=self.user("manager")
        with self.assertRaises(Denied):
            self.a.mutate(t,c,"price",{"service":"app.install","price":1,"units":0})

    def test_disabled_app_blocks_new_reserve_not_old(self):
        t=self.a.station(self.o,"S","E","PC")["token"]
        self.a.topup(self.o,"wallet",30000,"test")
        self.act("app",id="org.example.app",name="A",platform="android",source="synthetic")
        args={"token":t,"request":uuid.uuid4().hex,"service":"app.install","platform":"android","method":"apk_verified","expected_count":1,"quote":{"plan":"wallet","price":14900,"units":1},"app":"org.example.app"}
        old=self.a.start(**args)
        self.act("app_state",id="org.example.app",status="disabled")
        self.assertEqual(self.a.start(**args),old)
        with self.assertRaises(ValueError): self.a.start(**{**args,"request":uuid.uuid4().hex})
        self.assertEqual(self.a.dashboard(self.token,self.o)["groups"]["app"][0]["total"],1)

    def test_review_requires_complete_evidence(self):
        t=self.a.station(self.o,"S","E","PC")["token"]
        self.a.topup(self.o,"wallet",20000,"test")
        self.a.catalog_app("org.example.app","A","android","synthetic")
        op=self.a.start(t,uuid.uuid4().hex,"app.install","android","apk_verified",1,{"plan":"wallet","price":14900,"units":1},"org.example.app")
        with self.assertRaises(Denied): self.act("review",op=op["id"],decision="succeeded",confirmed=True)
        self.a.submit(t,op["id"],{"kind":"apk","expected":1,"verified_count":1,"outcome":"complete"})
        self.act("review",op=op["id"],decision="succeeded",confirmed=True)
        self.act("review",op=op["id"],decision="succeeded",confirmed=True)
        self.assertEqual(self.a.dashboard(self.token,self.o)["summary"]["charged"],14900)
        self.assertEqual(self.a.balance(t)["wallet"],5100)

    def test_html_escaping(self):
        self.act("store",org=self.o,name="<script>alert(1)</script>")
        output=dashboard(self.a.dashboard(self.token))
        self.assertIn("&lt;script&gt;",output)
        self.assertNotIn("<script>alert",output)

    def test_http_security(self):
        # Bind first, then construct handler for its exact origin.
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.a,"http://127.0.0.1:0"))
        host=f"127.0.0.1:{server.server_port}"
        origin="http://"+host
        server.RequestHandlerClass=handler(self.a,origin)
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def req(method,path,form=None,headers=None):
            conn=http.client.HTTPConnection(host,timeout=10)
            try:
                h={"Host":host,**(headers or {})}
                body=None
                if form is not None:
                    body=urlencode(form)
                    h["Content-Type"]="application/x-www-form-urlencoded"
                conn.request(method,path,body,headers=h)
                res=conn.getresponse()
                return res.status,dict(res.getheaders()),res.read().decode()
            finally: conn.close()
        self.assertEqual(req("GET","/")[0],303)
        self.assertEqual(req("GET","/",headers={"Host":"evil.test"})[0],403)
        self.assertEqual(req("POST","/login",{"login":"root","password":PASSWORD})[0],403)
        status,headers,_=req("POST","/login",{"login":"root","password":PASSWORD},{"Origin":origin})
        self.assertEqual(status,303)
        cookie=headers["Set-Cookie"]
        self.assertIn("HttpOnly",cookie);self.assertIn("SameSite=Strict",cookie)
        auth={"Cookie":cookie.split(";")[0]}
        status,headers,body=req("GET","/",headers=auth)
        self.assertEqual(status,200)
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertIn("Центральная панель",body)
        self.assertNotIn(PASSWORD,body)
        status,_,body=req("GET","/report",headers=auth)
        self.assertEqual(status,200)
        self.assertNotIn("csrf",json.loads(body))
        self.assertEqual(req("POST","/action",{"action":"store","org":self.o,"name":"bad","csrf":"bad"},{**auth,"Origin":origin})[0],403)

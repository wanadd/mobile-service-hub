import tempfile
import unittest
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from msh.commercial import Commercial
from msh.core import Core,Denied,Conflict
from msh.billing import Billing, BillingError, Journal, evidence
from msh.batch import Job
from msh.app_catalog import App, Check, Report
from types import SimpleNamespace
from unittest.mock import Mock
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from msh.server import handler
from msh.client import Client


class CommercialTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"commercial.db"
        self.c=Commercial(self.path)
        self.o=self.c.org("Test","wallet")
        self.t=self.c.station(self.o,"S","E","PC")["token"]
        self.c.topup(self.o,"wallet",50000,"synthetic")
        self.c.catalog_app("org.example.demo","Demo","android","test only")
        self.quote={"plan":"wallet","price":14900,"units":1}

    def start(self,request=None,token=None,quote=None):
        return self.c.start(token or self.t,request or uuid.uuid4().hex,"app.install","android","apk_verified",1,quote or self.quote,"org.example.demo")

    def ev(self,outcome="complete",count=1):
        return {"kind":"apk","outcome":outcome,"expected":1,"verified_count":count}

    def test_reservation_then_review(self):
        r=self.start()
        self.assertEqual(self.c.balance(self.t)["wallet"],35100)
        self.assertEqual(self.c.stats(self.o)["summary"]["charged_kopecks"],0)
        self.assertEqual(self.c.submit(self.t,r["id"],self.ev())["status"],"reserved")
        self.assertEqual(self.c.overview(self.t)["reserved"]["wallet"],14900)
        result=self.c.review(r["id"],"succeeded","admin",confirmed=True)
        self.assertEqual(result["status"],"succeeded")
        self.assertEqual(self.c.stats(self.o)["summary"]["charged_kopecks"],14900)
        self.assertEqual(self.c.review(r["id"],"succeeded","admin",confirmed=True),result)
        self.assertEqual(self.c.balance(self.t)["wallet"],35100)
        self.assertEqual(len(self.c.ledger_report(self.o)["reviews"]),1)

    def test_station_cannot_capture_even_legacy(self):
        r=self.start()
        self.c.submit(self.t,r["id"],self.ev())
        with self.assertRaises(Denied): self.c.finish(self.t,r["id"],"succeeded",True)
        with self.assertRaises(Denied): Core(self.path).finish(self.t,r["id"],"succeeded",True)

    def test_failure_release_idempotent(self):
        r=self.start()
        for _ in range(2): self.c.submit(self.t,r["id"],self.ev("failed",0))
        self.assertEqual(self.c.balance(self.t)["wallet"],50000)
        self.assertEqual(self.c.stats(self.o)["summary"]["charged_kopecks"],0)

    def test_uncertain_never_captured(self):
        r=self.start();self.c.submit(self.t,r["id"],self.ev("uncertain",1))
        with self.assertRaises(Denied): self.c.review(r["id"],"succeeded","admin",confirmed=True)
        self.c.review(r["id"],"cancelled","admin",confirmed=True)
        self.assertEqual(self.c.balance(self.t)["wallet"],50000)

    def test_review_requires_evidence(self):
        r=self.start()
        with self.assertRaises(Denied): self.c.review(r["id"],"succeeded","admin",confirmed=True)
        with self.assertRaises(ValueError): self.c.review(r["id"],"cancelled","admin")

    def test_false_complete(self):
        r=self.start()
        with self.assertRaises(ValueError): self.c.submit(self.t,r["id"],self.ev("complete",0))

    def test_price_changed_and_idempotency(self):
        key=uuid.uuid4().hex
        r=self.start(key)
        self.c.configure_service("app.install",15900,2)
        self.assertEqual(self.start(key),r)
        with self.assertRaises(Conflict): self.start()
        with self.assertRaises(Conflict): self.start(key,quote={"plan":"wallet","price":15900,"units":2})

    def test_cross_tenant_and_station_scope(self):
        r=self.start()
        a=self.c.org("Other","internal")
        t=self.c.station(a,"S","E","PC")["token"]
        self.assertEqual(self.c.history(t),[])
        self.assertIsNone(self.c.lookup(t,r["request"]))
        with self.assertRaises(Denied): self.c.submit(t,r["id"],self.ev())
        self.assertEqual(self.c.tenant_stats(t)["summary"]["total"],0)

    def test_concurrent_reserves(self):
        def attempt(_):
            try: self.start();return 1
            except Denied:return 0
        with ThreadPoolExecutor(max_workers=8) as p:
            self.assertEqual(sum(p.map(attempt,range(10))),3)

    def test_partial_migration(self):
        r=self.c.start(self.t,uuid.uuid4().hex,"data.migrate","cross","ios_android_hash_copy",3,
                       {"plan":"wallet","price":49900,"units":1})
        self.c.submit(self.t,r["id"],{"kind":"files","expected":3,"verified_count":2,"outcome":"partial"})
        self.assertEqual(self.c.balance(self.t)["wallet"],50000)
        self.assertEqual(self.c.stats(self.o)["summary"]["success"],0)

    def test_four_plans(self):
        for plan in ("internal","credits","unlimited"):
            o=self.c.org(plan,plan,30 if plan=="unlimited" else None)
            t=self.c.station(o,"S","E","PC")["token"]
            if plan=="credits": self.c.topup(o,"credits",2,"synthetic")
            r=self.start(token=t,quote={"plan":plan,"price":14900,"units":1})
            self.c.submit(t,r["id"],self.ev())
            self.c.review(r["id"],"succeeded","admin",confirmed=True)
            stats=self.c.stats(o)["summary"]
            self.assertEqual(stats["reference_kopecks"],14900)
            self.assertEqual(stats["charged_kopecks"],0)
            self.assertEqual(stats["consumed_credits"],int(plan=="credits"))

    def test_manage_access(self):
        s=self.c.add_store(self.o,"Other shop");e=self.c.add_employee(s,"New operator")
        t=self.c.add_station(s,e,"Other PC")["token"]
        self.assertEqual(self.c.overview(t)["store"],"Other shop")
        self.c.deactivate_employee(e)
        with self.assertRaises(Denied): self.c.overview(t)

    def test_reject_unimplemented_ios_install(self):
        with self.assertRaises(ValueError):
            self.c.start(self.t,uuid.uuid4().hex,"app.install","ios","apk_verified",1,self.quote,"org.example.demo")

    def test_evidence_conflict(self):
        r=self.start();self.c.submit(self.t,r["id"],self.ev())
        with self.assertRaises(Conflict): self.c.submit(self.t,r["id"],self.ev("failed",0))

    def test_http_and_desktop(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.c))
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        url=f"http://127.0.0.1:{server.server_port}"
        b=Billing(url,self.t,Path(self.tmp.name)/"journal.db")
        app=App("Demo","org.example.demo",1,"private-path","a"*64,"private-source")
        result=Report((Check(app,"installed"),))
        fn=Mock(return_value=result)
        self.assertEqual(b.overview()["account"]["wallet"],50000)
        receipt=b.execute("apps_install",((app,),Job(),True),"Samsung",self.quote,fn)
        self.assertIs(receipt.result,result)
        fn.assert_called_once()
        self.assertIsNone(b.journal.get())
        rows=b.overview()["history"]
        self.assertEqual(rows[0]["status"],"reserved")
        self.assertNotIn("private-path",repr(rows))
        self.assertNotIn("private-source",repr(rows))
        with self.assertRaises(HTTPError) as err:
            Client(url,self.t).req("/v1/operations/finish",{"op":rows[0]["id"],"status":"succeeded","verified":True})
        self.assertEqual(err.exception.code,403)

    def test_network_failure_before_start_no_device_operation(self):
        b=Billing("http://127.0.0.1:8770",self.t,Path(self.tmp.name)/"journal.db")
        b.client.req=Mock(side_effect=OSError("offline"))
        app=App("Demo","org.example.demo",1,"path","a"*64,"source")
        fn=Mock()
        with self.assertRaises(BillingError): b.execute("apps_install",((app,),Job(),True),"Samsung",self.quote,fn)
        fn.assert_not_called()
        self.assertIsNotNone(b.journal.get())
        with self.assertRaises(BillingError): b.execute("apps_install",((app,),Job(),True),"Samsung",self.quote,fn)
        fn.assert_not_called()

    def test_lost_evidence_response_reconcile_without_replay(self):
        b=Billing("http://127.0.0.1:8770",self.t,Path(self.tmp.name)/"journal.db")
        def request(path,data=None):
            if path=="/v2/start": return self.c.start(self.t,**data)
            if path=="/v2/evidence": raise OSError("lost")
            if path=="/v2/lookup": return self.c.lookup(self.t,data["request"])
        b.client.req=request
        app=App("Demo","org.example.demo",1,"path","a"*64,"source")
        fn=Mock(return_value=Report((Check(app,"installed"),)))
        b.execute("apps_install",((app,),Job(),True),"Samsung",self.quote,fn)
        self.assertIsNotNone(b.journal.get())
        def recovered(path,data=None):
            if path=="/v2/evidence": return self.c.submit(self.t,**data)
            return request(path,data)
        b.client.req=recovered
        b.reconcile()
        self.assertIsNone(b.journal.get())
        fn.assert_called_once()
        self.assertEqual(self.c.history(self.t)[0]["evidence"]["outcome"],"complete")

import http.client
import json
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from unittest.mock import Mock
import uuid
from msh.core import Core,Denied
from msh.commercial import Commercial
from msh.admin import Admin
from msh.server import BoundedServer,handler
from msh.client import Client
from msh.billing import Billing,BillingError
from msh.db_safety import inspect,backup,DatabaseError
from msh.acceptance import evaluate,REQUIRED
from msh.release import VERSION

class RCSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"db.sqlite3"
        self.c=Commercial(self.path)
        self.o=self.c.org("Synthetic","wallet")
        self.token=self.c.station(self.o,"Shop","Operator","PC")["token"]
        self.c.topup(self.o,"wallet",50000,"test")
        self.c.catalog_app("org.example.app","App","android","synthetic")

    def operation(self):
        return self.c.start(self.token,uuid.uuid4().hex,"app.install","android","apk_verified",1,
              {"plan":"wallet","price":14900,"units":1},"org.example.app")

    def test_sandbox_rejected_by_normal_server(self):
        p=self.root/"sandbox.sqlite3"
        Admin(p,sandbox=True)
        for constructor in (Commercial,Core,Admin):
            with self.assertRaises(Denied):constructor(p)

    def test_normal_rejected_as_sandbox(self):
        with self.assertRaises(Denied): Admin(self.path,sandbox=True)

    def test_duration_bounded(self):
        with self.assertRaises(ValueError): self.c.org("Invalid","unlimited",1000000)

    def test_integrity_after_capture_release(self):
        r=self.operation()
        self.c.submit(self.token,r["id"],{"kind":"apk","outcome":"complete","expected":1,"verified_count":1})
        self.c.review(r["id"],"succeeded","admin",confirmed=True)
        r=self.operation()
        self.c.submit(self.token,r["id"],{"kind":"apk","outcome":"failed","expected":1,"verified_count":0})
        self.assertTrue(inspect(self.path)["ok"])
        self.assertEqual(self.c.balance(self.token)["wallet"],35100)

    def test_backup_reopen_and_no_overwrite(self):
        p=self.root/"copy.sqlite3"
        self.assertTrue(backup(self.path,p)["ok"])
        restored=Commercial(p)
        self.assertEqual(restored.balance(self.token),self.c.balance(self.token))
        with self.assertRaises(DatabaseError):backup(self.path,p)

    def test_corrupt_balance_blocks_backup(self):
        with self.c.tx() as db:db.execute("UPDATE org SET wallet=wallet+1")
        self.assertEqual(inspect(self.path)["checks"]["balance_mismatch"],1)
        p=self.root/"copy.sqlite3"
        with self.assertRaises(DatabaseError):backup(self.path,p)
        self.assertFalse(p.exists())

    def test_unsafe_url_and_token(self):
        for address in ("https://example.com\\evil"," https://example.com","https://example.com:0","https://example.com:99999"):
            with self.subTest(address=address),self.assertRaises(ValueError):Client(address,"test")
        with self.assertRaises(ValueError):Client("https://example.com","bad\nsecret")

    def test_bad_receipt_preserves_journal(self):
        b=Billing("http://127.0.0.1:8770",self.token,self.root/"journal.db")
        request=uuid.uuid4().hex
        r=self.c.start(self.token,request,"app.install","android","apk_verified",1,{"plan":"wallet","price":14900,"units":1},"org.example.app")
        ev={"kind":"apk","outcome":"complete","expected":1,"verified_count":1}
        b.journal.begin(request);b.journal.record(request,r["id"],ev)
        b.client.req=Mock(side_effect=[self.c.lookup(self.token,request),{"status":"reserved","id":"wrong","evidence":ev}])
        with self.assertRaises(BillingError):b.reconcile()
        self.assertIsNotNone(b.journal.get())

    def test_conflicting_server_evidence_preserves_journal(self):
        b=Billing("http://127.0.0.1:8770",self.token,self.root/"journal.db")
        r=self.operation()
        ev={"kind":"apk","outcome":"complete","expected":1,"verified_count":1}
        b.journal.begin(r["request"]);b.journal.record(r["request"],r["id"],ev)
        self.c.submit(self.token,r["id"],{"kind":"apk","outcome":"failed","expected":1,"verified_count":0})
        b.client.req=Mock(return_value=self.c.lookup(self.token,r["request"]))
        with self.assertRaises(BillingError):b.reconcile()
        self.assertIsNotNone(b.journal.get())

    def test_http_duplicate_json_and_type(self):
        server=BoundedServer(("127.0.0.1",0),handler(self.c))
        t=Thread(target=server.serve_forever,daemon=True);t.start()
        self.addCleanup(t.join,5);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def post(body,content_type):
            c=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            try:
                c.request("POST","/v2/lookup",body,headers={"Authorization":"Bearer "+self.token,"Content-Type":content_type})
                r=c.getresponse();r.read();return r.status
            finally:c.close()
        self.assertEqual(post('{"request":"x","request":"y"}',"application/json"),400)
        self.assertEqual(post('{"request":"x"}',"text/plain"),400)
        self.assertEqual(post('{"request":"x"}',"application/json"),200)

class AcceptanceTests(unittest.TestCase):
    def document(self):
        return {"schema":1,"version":VERSION,"checks":[{"id":k,"status":"passed","evidence":"synthetic test"} for k in sorted(REQUIRED)]}

    def test_all_required(self):
        self.assertTrue(evaluate(self.document())["ready"])

    def test_blocked(self):
        doc=self.document()
        doc["checks"][0]["status"]="blocked"
        self.assertFalse(evaluate(doc)["ready"])

    def test_missing_or_duplicate(self):
        doc=self.document()
        doc["checks"].pop()
        with self.assertRaises(ValueError):evaluate(doc)
        doc=self.document()
        doc["checks"].append(doc["checks"][0])
        with self.assertRaises(ValueError):evaluate(doc)

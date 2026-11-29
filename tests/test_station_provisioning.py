import json
import ssl
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError,URLError
from unittest.mock import Mock,patch

from msh.admin import Admin
from msh import staff_client,staff
from msh.server import BoundedServer,handler
from msh.client import Client


class StationProvisioningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.a=Admin(self.root/"db.sqlite3");self.org=self.a.org("Network","internal");self.station=self.a.station(self.org,"Shop","Seller","PC")
        self.a.create_user("owner","Synthetic password 123!","owner");self.owner=self.a.login("owner","Synthetic password 123!");self.csrf=self.a.dashboard(self.owner)["actor"]["csrf"]
        self.server=BoundedServer(("127.0.0.1",0),handler(self.a));t=Thread(target=self.server.serve_forever,daemon=True);t.start()
        self.addCleanup(t.join,5);self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
        self.url=f"http://127.0.0.1:{self.server.server_port}"

    def test_read_only_and_rotation(self):
        code=self.a.mutate(self.owner,self.csrf,"issue_seller_code",{"id":self.station["employee"],"confirmed":True})["seller_code"]
        session=staff.login(self.a,self.station["token"],code)["session"]
        before=self.a.path.read_bytes();r=staff_client.check_station(self.url,self.station["token"])
        self.assertEqual(r["status"],"authorized");self.assertEqual(r["identity"]["station_id"],self.station["id"])
        self.assertNotIn(self.station["token"],json.dumps(r));self.assertEqual(before,self.a.path.read_bytes())
        self.assertEqual(staff_client.check_station(self.url,session),{"status":"invalid"})
        with self.assertRaises(HTTPError):Client(self.url,session).req("/v2/station/check")
        self.assertEqual(staff_client.check_station(self.url,"a"*40),{"status":"denied"})
        self.assertEqual(self.a.overview(session)["employee"],"Seller")
        new=self.a.mutate(self.owner,self.csrf,"rotate_station",{"id":self.station["id"],"confirmed":True})["station_token"]
        self.assertEqual(staff_client.check_station(self.url,self.station["token"]),{"status":"denied"})
        self.assertEqual(staff_client.check_station(self.url,new)["status"],"authorized")
        self.a.revoke(self.station["id"]);self.assertEqual(staff_client.check_station(self.url,new),{"status":"denied"})

    def test_sanitized_errors(self):
        for exc,status in ((URLError(ssl.SSLCertVerificationError("secret")),"tls_error"),(URLError("secret"),"unreachable"),(TimeoutError("secret"),"timeout"),(HTTPError(self.url,404,"secret",{},None),"unsupported")):
            factory=Mock();factory.return_value.req.side_effect=exc
            self.assertEqual(staff_client.check_station(self.url,"a"*40,factory=factory),{"status":status})
        factory=Mock();factory.return_value.req.return_value={"schema":True,"station_id":"a"*32,"organization":"Network","store":"Shop","station":"PC"}
        self.assertEqual(staff_client.check_station(self.url,"a"*40,factory=factory),{"status":"invalid"})

    def test_launcher_verified_save_and_replace(self):
        from PySide6.QtWidgets import QApplication,QMessageBox
        from msh.launcher import Setup
        app=QApplication.instance() or QApplication([])
        root=self.root/"client";root.mkdir(mode=0o700)
        from shiboken6 import delete,isValid
        w=Setup(root,enable_updates=False)
        def cleanup():
            if isValid(w):
                if w.pending:
                    try:w.pending[1].result(timeout=10)
                    except Exception:pass
                    w.poll()
                w.close();delete(w)
        self.addCleanup(cleanup)
        def finish():
            w.pending[1].result(timeout=10);w.poll()
        w.url.setText(self.url);w.token.setText("a"*40);w.provision_station();finish()
        self.assertIsNone(staff_client.configured(root));self.assertEqual(w.station_report,{"status":"denied"})
        w.token.setText(self.station["token"]);w.check_connection();finish();self.assertEqual(w.station_report,{"status":"authorized"})
        self.assertIsNone(staff_client.configured(root))
        with patch.object(QMessageBox,"exec",return_value=QMessageBox.StandardButton.No):w.provision_station();finish()
        self.assertIsNone(staff_client.configured(root))
        with patch.object(QMessageBox,"exec",return_value=QMessageBox.StandardButton.Yes):w.provision_station();finish()
        self.assertEqual(staff_client.configured(root),(self.url,self.station["token"]))
        new=self.a.mutate(self.owner,self.csrf,"rotate_station",{"id":self.station["id"],"confirmed":True})["station_token"]
        w.replace_station();self.assertFalse(w.start.isEnabled());w.token.setText("b"*40);w.provision_station();finish()
        self.assertEqual(staff_client.configured(root)[1],self.station["token"])
        w.token.setText(new)
        with patch.object(QMessageBox,"exec",return_value=QMessageBox.StandardButton.Yes):w.provision_station();finish()
        self.assertEqual(staff_client.configured(root)[1],new);self.assertTrue(w.start.isEnabled());self.assertEqual(w.token.text(),"")

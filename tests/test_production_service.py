import unittest
import http.client
import json
import threading
from unittest.mock import Mock,patch
from types import SimpleNamespace
from msh import production_service as service
from msh.core import Denied


class ProductionServiceTests(unittest.TestCase):
    def test_start_gate_precedes_connection(self):
        with patch("sys.argv",["msh.production_service","api","config","acceptance","--confirmed-start"]),patch.object(service,"read_document",return_value={}),patch.object(service,"evaluate",return_value={"ready":False}),patch.object(service,"ProductionCandidate") as candidate,patch.object(service,"create_server") as server:
            with self.assertRaises(SystemExit):service.main()
            candidate.assert_not_called();server.assert_not_called()

    def test_loopback_and_role(self):
        core=Mock();core.kind="api";core.config=SimpleNamespace(api_origin="https://api.example.test")
        with self.assertRaises(Denied):service.create_server(core,"admin",port=0)
        s=service.create_server(core,"api",port=0)
        try:self.assertEqual(s.server_address[0],"127.0.0.1");self.assertFalse(s.daemon_threads)
        finally:s.server_close()

    def test_private_health_and_database_failure(self):
        core=Mock();core.kind="api";core.config=SimpleNamespace(api_origin="https://api.example.test")
        core.readiness.return_value=True
        server=service.create_server(core,"api",port=0);t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            def req(path,host=None):
                c=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                try:
                    c.request("GET",path,headers={"Host":host} if host else {})
                    r=c.getresponse();return r.status,json.loads(r.read())
                finally:c.close()
            self.assertEqual(req("/internal/health/live"),(200,{"ok":True}))
            self.assertEqual(req("/internal/health/ready"),(200,{"ok":True}))
            core.readiness.side_effect=RuntimeError("private credentials")
            self.assertEqual(req("/internal/health/ready"),(503,{"ok":False}))
            self.assertEqual(req("/internal/health/ready","api.example.test"),(404,{"ok":False}))
        finally:server.shutdown();server.server_close();t.join(5)

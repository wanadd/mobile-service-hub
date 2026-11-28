import tempfile,unittest,threading,urllib.error
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from msh.core import Core
from msh.server import handler
from msh.client import Client
from msh.devices import scan_android,scan_ios
class API(unittest.TestCase):
    def test_http_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            c=Core(Path(d)/'core.db'); o=c.org('Pilot','credits'); token=c.station(o,'S','E','P')['token']; c.topup(o,'credits',5,'test'); c.catalog_app('test.app','Test','android','synthetic')
            server=ThreadingHTTPServer(('127.0.0.1',0),handler(c)); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
            try:
                url=f'http://127.0.0.1:{server.server_port}'; client=Client(url,token); self.assertEqual(client.req('/v1/balance')['credits'],5)
                args={'request':'1','service':'app.install','platform':'android','app':'test.app'}; op=client.req('/v1/operations/start',args); self.assertEqual(client.req('/v1/operations/start',args),op)
                client.req('/v1/operations/finish',{'op':op['id'],'status':'succeeded','verified':True}); self.assertEqual(client.req('/v1/balance')['credits'],4)
                with self.assertRaises(urllib.error.HTTPError) as e: Client(url,'invalid').req('/v1/balance')
                self.assertEqual(e.exception.code,403)
                with self.assertRaises(urllib.error.HTTPError) as e: client.req('/v1/stats')
                self.assertEqual(e.exception.code,404)
            finally: server.shutdown(); server.server_close(); thread.join()
    def test_no_tools(self):
        with patch('msh.devices.shutil.which',return_value=None):
            self.assertFalse(scan_android()['available']); self.assertFalse(scan_ios()['available'])
    def test_android_scan_mock(self):
        with patch('msh.devices.shutil.which',return_value='/mock/adb'),patch('msh.devices.run',side_effect=['List of devices attached\nABC device product:test\nXYZ unauthorized','Test Model','15','Test OEM']):
            r=scan_android(); self.assertEqual(r['devices'][0]['os'],'15'); self.assertEqual(r['devices'][1]['state'],'unauthorized'); self.assertNotIn('os',r['devices'][1])
    def test_ios_scan_mock(self):
        with patch('msh.devices.shutil.which',return_value='/mock/tool'),patch('msh.devices.run',side_effect=['12345678-ABC','iPhone99,1','27.0']): self.assertEqual(scan_ios()['devices'][0]['state'],'readable')
    def test_http_only_local(self):
        with self.assertRaises(ValueError): Client('http://example.com','token')

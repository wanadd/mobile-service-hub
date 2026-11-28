import tempfile,unittest,concurrent.futures,datetime
from pathlib import Path
from msh.core import Core,Conflict,Denied
class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.c=Core(Path(self.tmp.name)/'db.sqlite'); self.o=self.c.org('Test','credits'); self.a=self.c.station(self.o,'Store','Operator','PC'); self.t=self.a['token']; self.c.topup(self.o,'credits',2,'payment-1'); self.c.catalog_app('app.test','Test App','ios','Synthetic test only')
    def tearDown(self): self.tmp.cleanup()
    def start(self,key='k',token=None): return self.c.start(token or self.t,key,'app.install','ios',app='app.test')
    def test_reserve_capture_retry(self):
        x=self.start(); self.assertEqual(self.c.balance(self.t)['credits'],1); self.assertEqual(x,self.start()); self.c.finish(self.t,x['id'],'succeeded',True); self.c.finish(self.t,x['id'],'succeeded',True); self.assertEqual(self.c.balance(self.t)['credits'],1); self.assertEqual(self.c.stats(self.o)['summary']['consumed_credits'],1)
    def test_release_retry(self):
        x=self.start(); self.c.finish(self.t,x['id'],'failed',reason='installer'); self.c.finish(self.t,x['id'],'failed'); self.assertEqual(self.c.balance(self.t)['credits'],2)
    def test_conflicting_finish(self):
        x=self.start(); self.c.finish(self.t,x['id'],'failed'); self.assertRaises(Conflict,self.c.finish,self.t,x['id'],'succeeded',True)
    def test_unverified(self):
        x=self.start(); self.assertRaises(ValueError,self.c.finish,self.t,x['id'],'succeeded'); self.assertEqual(self.c.stats()['summary']['pending'],1)
    def test_tenant_isolation(self):
        x=self.start(); other=self.c.org('Other','internal'); token=self.c.station(other,'S','E','P')['token']; self.assertRaises(Denied,self.c.finish,token,x['id'],'succeeded',True); self.assertEqual(self.c.tenant_stats(token)['summary']['total'],0)
    def test_topup_idempotency(self):
        self.c.topup(self.o,'credits',2,'payment-1'); self.assertEqual(self.c.balance(self.t)['credits'],2); self.assertRaises(Conflict,self.c.topup,self.o,'credits',3,'payment-1')
    def test_concurrent_overspend(self):
        def attempt(i):
            try: self.start(str(i)); return 1
            except Denied: return 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as e: self.assertEqual(sum(e.map(attempt,range(10))),2)
        self.assertEqual(self.c.balance(self.t)['credits'],0)
    def test_internal(self):
        o=self.c.org('Internal','internal'); t=self.c.station(o,'S','E','P')['token']; x=self.start('int',t); self.c.finish(t,x['id'],'succeeded',True); s=self.c.stats(o)['summary']; self.assertEqual(s['reference_kopecks'],14900); self.assertEqual(s['charged_kopecks'],0)
    def test_wallet(self):
        o=self.c.org('Wallet','wallet'); t=self.c.station(o,'S','E','P')['token']; self.c.topup(o,'wallet',15000,'p'); x=self.start('w',t); self.c.finish(t,x['id'],'succeeded',True); self.assertEqual(self.c.balance(t)['wallet'],100); self.assertEqual(self.c.stats(o)['summary']['charged_kopecks'],14900)
    def test_unlimited(self):
        o=self.c.org('Unlimited','unlimited',30); t=self.c.station(o,'S','E','P')['token']; self.assertEqual(self.start('u',t)['amount'],0)
        with self.c.tx() as db: db.execute('UPDATE org SET expires=? WHERE id=?',('2000-01-01T00:00:00+00:00',o))
        self.assertRaises(Denied,self.start,'new',t)
    def test_revoke(self):
        self.c.revoke(self.a['id']); self.assertRaises(Denied,self.start)
    def test_key_mismatch(self):
        self.start(); self.assertRaises(Conflict,self.c.start,self.t,'k','device.diagnose','ios')
    def test_price_snapshot(self):
        x=self.start(); self.c.configure_service('app.install',9900,2); self.c.finish(self.t,x['id'],'failed'); self.assertEqual(self.c.balance(self.t)['credits'],2); self.assertEqual(self.start('new')['amount'],2)
    def test_admin_reconciliation(self):
        x=self.start(); self.c.cancel_pending(x['id']); self.assertEqual(self.c.balance(self.t)['credits'],2)
if __name__=='__main__': unittest.main()

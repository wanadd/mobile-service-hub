import argparse,json,os,sqlite3,threading,socket,time
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from .core import Core,Denied,Conflict
from .commercial import Commercial
from . import distribution
from . import staff
from .server_metrics import Metrics,ready

def unique_pairs(pairs):
    out={}
    for k,v in pairs:
        if k in out: raise ValueError('Duplicate JSON key')
        out[k]=v
    return out

class BoundedServer(ThreadingHTTPServer):
    """Bound concurrent local requests; reject overload instead of queueing workers."""
    daemon_threads=True
    def __init__(self,*args,**kwargs):
        self.slots=threading.BoundedSemaphore(16)
        self.metrics=Metrics()
        super().__init__(*args,**kwargs)
    def process_request(self,request,address):
        if not self.slots.acquire(blocking=False):
            self.metrics.overload()
            self.shutdown_request(request)
            return
        try: super().process_request(request,address)
        except BaseException:
            self.slots.release()
            raise
    def process_request_thread(self,request,address):
        try: super().process_request_thread(request,address)
        finally: self.slots.release()

def handler(core):
    class API(BaseHTTPRequestHandler):
        def setup(self):
            super().setup(); self.connection.settimeout(10)
        def log_message(self,*args): pass
        def reply(self,status,data):
            if not self.path.startswith("/health/") and hasattr(self.server,"metrics"):
                self.server.metrics.observe(self.path,status,time.monotonic()-getattr(self,"started",time.monotonic()))
            b=json.dumps(data,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
        def dispatch(self,post):
            self.started=time.monotonic()
            try:
                auth=self.headers.get('Authorization',''); token=auth[7:] if auth.startswith('Bearer ') else ''
                if not post:
                    if self.path in ("/health/live","/health/ready","/health/metrics"):
                        if self.client_address[0] not in ("127.0.0.1","::1"):return self.reply(404,{"error":"Not found"})
                        if self.path=="/health/live":return self.reply(200,{"live":True})
                        if self.path=="/health/metrics":return self.reply(200,self.server.metrics.snapshot())
                        ok=ready(core)
                        return self.reply(200 if ok else 503,{"ready":ok})
                    elif self.path=='/v1/services': result=core.services(token)
                    elif self.path=='/v1/balance': result=core.balance(token)
                    elif isinstance(core,Commercial) and self.path=='/v2/station/check': result=staff.station_check(core,token)
                    elif isinstance(core,Commercial) and self.path=='/v2/overview': result=core.overview(token)
                    elif isinstance(core,Commercial) and self.path=='/v2/history': result=core.history(token)
                    elif isinstance(core,Commercial) and self.path=='/v2/packages/catalog': result=distribution.catalog(core,token)
                    else: return self.reply(404,{'error':'Not found'})
                else:
                    if self.headers.get('Transfer-Encoding') or self.headers.get_content_type()!='application/json' or len(self.headers.get_all('Content-Length',[]))!=1: raise ValueError('Invalid body framing')
                    length=int(self.headers.get('Content-Length','0'))
                    if not 0<length<=8192: raise ValueError('Invalid body size')
                    raw=self.rfile.read(length)
                    if len(raw)!=length: raise ValueError('Incomplete body')
                    data=json.loads(raw,object_pairs_hook=unique_pairs,parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Invalid number')))
                    if not isinstance(data,dict): raise ValueError('Object required')
                    if isinstance(core,Commercial) and self.path=='/v2/start': result=core.start(token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/staff/login': result=staff.login(core,token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/staff/logout':
                        if data:raise ValueError("Empty object required")
                        result=staff.logout(core,token)
                    elif isinstance(core,Commercial) and self.path=='/v2/staff/heartbeat':
                        if data:raise ValueError("Empty object required")
                        result=staff.heartbeat(core,token)
                    elif isinstance(core,Commercial) and self.path=='/v2/staff/activity/start': result=staff.activity_start(core,token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/staff/activity/finish': result=staff.activity_finish(core,token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/evidence': result=core.submit(token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/lookup': result=core.lookup(token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/packages/download': result=distribution.download(core,token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/packages/manifest': result=distribution.manifest(core,token,**data)
                    elif isinstance(core,Commercial) and self.path=='/v2/packages/observe': result=distribution.observe(core,token,**data)
                    elif isinstance(core,Commercial) and self.path.startswith('/v1/operations/'): raise Denied('Legacy billing disabled')
                    elif self.path=='/v1/operations/start': result=core.start(token,**data)
                    elif self.path=='/v1/operations/finish': result=core.finish(token,**data)
                    else: return self.reply(404,{'error':'Not found'})
                self.reply(200,result)
            except Denied as e: self.reply(403,{'error':str(e)})
            except Conflict as e: self.reply(409,{'error':str(e)})
            except (ValueError,TypeError,KeyError,OverflowError,RecursionError,sqlite3.IntegrityError): self.reply(400,{'error':'Invalid request'})
            except (socket.timeout,ConnectionError): return
            except (sqlite3.Error,OSError): self.reply(503,{'error':'Service unavailable'})
        def do_GET(self): self.dispatch(False)
        def do_POST(self): self.dispatch(True)
    return API

def main():
    p=argparse.ArgumentParser(); p.add_argument('--legacy-demo',action='store_true'); p.add_argument('--db',default=os.getenv('MSH_DB')); sub=p.add_subparsers(dest='cmd',required=True)
    a=sub.add_parser('serve'); a.add_argument('--port',type=int,default=8770)
    a=sub.add_parser('org'); a.add_argument('name'); a.add_argument('plan',choices=['internal','wallet','credits','unlimited']); a.add_argument('--days',type=int)
    a=sub.add_parser('station'); a.add_argument('org'); a.add_argument('store'); a.add_argument('employee'); a.add_argument('name')
    a=sub.add_parser('add-station'); a.add_argument('store'); a.add_argument('employee'); a.add_argument('name')
    a=sub.add_parser('topup'); a.add_argument('org'); a.add_argument('unit',choices=['wallet','credits']); a.add_argument('amount',type=int); a.add_argument('reference')
    a=sub.add_parser('app'); a.add_argument('id'); a.add_argument('name'); a.add_argument('platform'); a.add_argument('source')
    a=sub.add_parser('price'); a.add_argument('service'); a.add_argument('price',type=int); a.add_argument('units',type=int)
    a=sub.add_parser('stats'); a.add_argument('--org')
    a=sub.add_parser('revoke'); a.add_argument('station')
    a=sub.add_parser('cancel-pending'); a.add_argument('op'); a.add_argument('--confirmed-no-success',action='store_true',required=True)
    a=sub.add_parser('add-store'); a.add_argument('org'); a.add_argument('name')
    a=sub.add_parser('add-employee'); a.add_argument('store'); a.add_argument('name')
    a=sub.add_parser('renew'); a.add_argument('org'); a.add_argument('days',type=int)
    a=sub.add_parser('pending'); a.add_argument('--org')
    a=sub.add_parser('review'); a.add_argument('op'); a.add_argument('decision',choices=['succeeded','cancelled']); a.add_argument('reviewer'); a.add_argument('--confirmed',action='store_true',required=True)
    a=sub.add_parser('deactivate-employee'); a.add_argument('employee')
    a=sub.add_parser('deactivate-org'); a.add_argument('org')
    a=sub.add_parser('ledger'); a.add_argument('org')
    a=p.parse_args(); os.umask(0o077)
    c=(Core if a.legacy_demo else Commercial)(a.db or ('data/core.sqlite3' if a.legacy_demo else 'data/commercial.sqlite3'))
    if a.legacy_demo:
        with c.tx() as db:
            if db.execute('SELECT 1 FROM commercial_intent LIMIT 1').fetchone() or db.execute("SELECT 1 FROM sqlite_master WHERE name='admin_user'").fetchone(): raise Denied('Legacy demo cannot use a commercial database')
    if a.cmd=='serve': BoundedServer(('127.0.0.1',a.port),handler(c)).serve_forever(); return
    result={'org':lambda:c.org(a.name,a.plan,a.days),'station':lambda:c.station(a.org,a.store,a.employee,a.name),'add-station':lambda:c.add_station(a.store,a.employee,a.name),'topup':lambda:c.topup(a.org,a.unit,a.amount,a.reference),'app':lambda:c.catalog_app(a.id,a.name,a.platform,a.source),'price':lambda:c.configure_service(a.service,a.price,a.units),'stats':lambda:c.stats(a.org),'revoke':lambda:c.revoke(a.station),'cancel-pending':lambda:c.cancel_pending(a.op),'add-store':lambda:c.add_store(a.org,a.name),'add-employee':lambda:c.add_employee(a.store,a.name),'renew':lambda:c.renew(a.org,a.days),'pending':lambda:c.pending(a.org),'review':lambda:c.review(a.op,a.decision,a.reviewer,confirmed=a.confirmed),'deactivate-employee':lambda:c.deactivate_employee(a.employee),'deactivate-org':lambda:c.deactivate_org(a.org),'ledger':lambda:c.ledger_report(a.org)}[a.cmd]()
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=='__main__': main()

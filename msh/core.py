"""Local pilot: tenant-scoped operations and transactional billing."""
import sqlite3, secrets, hashlib, uuid, datetime, json, os
from contextlib import contextmanager
from pathlib import Path

SERVICES = [('app.install','Установка приложения',14900,1),('data.migrate','Перенос данных',49900,1),('backup.create','Резервная копия',19900,1),('backup.restore','Восстановление',29900,1),('contacts.manage','Контакты',0,0),('media.manage','Фото и видео',0,0),('device.diagnose','Диагностика',0,0),('android.manage','Управление Android',0,0)]
class Conflict(ValueError): pass
class Denied(ValueError): pass

def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds')
def ident(): return uuid.uuid4().hex
def hashed(s): return hashlib.sha256(s.encode()).hexdigest()
def checked(s,limit=100):
    if not isinstance(s,str) or not s.strip() or len(s)>limit or any(ord(c)<32 for c in s): raise ValueError('Invalid text')
    return s.strip()
def integer(n,low=0):
    if type(n) is not int or not low<=n<=10**10: raise ValueError('Invalid amount')
    return n

class Core:
    def __init__(self,path,*,sandbox=False):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        if self.path.is_symlink(): raise Denied('Unsafe database path')
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|getattr(os,'O_NOFOLLOW',0),0o600)
        os.close(fd)
        with self.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS admin_mode(id INTEGER PRIMARY KEY CHECK(id=1),sandbox INTEGER NOT NULL)')
            mode=db.execute('SELECT sandbox FROM admin_mode WHERE id=1').fetchone()
            if mode is None:
                if sandbox and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='org'").fetchone() and db.execute('SELECT 1 FROM org LIMIT 1').fetchone():
                    raise Denied('Sandbox needs a new database')
                db.execute('INSERT INTO admin_mode VALUES(1,?)',(int(sandbox),))
            elif mode['sandbox']!=int(sandbox):
                raise Denied('Database mode mismatch')
        with self.tx() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS org(id TEXT PRIMARY KEY,name TEXT NOT NULL,plan TEXT NOT NULL CHECK(plan IN ('internal','wallet','credits','unlimited')),expires TEXT,wallet INTEGER NOT NULL DEFAULT 0 CHECK(wallet>=0),credits INTEGER NOT NULL DEFAULT 0 CHECK(credits>=0),active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS store(id TEXT PRIMARY KEY,org TEXT NOT NULL REFERENCES org(id),name TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS employee(id TEXT PRIMARY KEY,store TEXT NOT NULL REFERENCES store(id),name TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS station(id TEXT PRIMARY KEY,store TEXT NOT NULL REFERENCES store(id),employee TEXT NOT NULL REFERENCES employee(id),name TEXT NOT NULL,token TEXT UNIQUE NOT NULL,active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS service(id TEXT PRIMARY KEY,name TEXT NOT NULL,price INTEGER NOT NULL CHECK(price>=0),units INTEGER NOT NULL CHECK(units>=0),active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS app(id TEXT PRIMARY KEY,name TEXT NOT NULL,platform TEXT NOT NULL,source TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'unverified');
            CREATE TABLE IF NOT EXISTS operation(id TEXT PRIMARY KEY,org TEXT NOT NULL REFERENCES org(id),store TEXT NOT NULL REFERENCES store(id),station TEXT NOT NULL REFERENCES station(id),employee TEXT NOT NULL REFERENCES employee(id),request TEXT NOT NULL,service TEXT NOT NULL REFERENCES service(id),app TEXT REFERENCES app(id),platform TEXT NOT NULL,os TEXT NOT NULL,model TEXT NOT NULL,method TEXT NOT NULL,plan TEXT NOT NULL,unit TEXT NOT NULL,amount INTEGER NOT NULL,reference_price INTEGER NOT NULL,status TEXT NOT NULL CHECK(status IN ('reserved','succeeded','failed','cancelled')),created TEXT NOT NULL,finished TEXT,reason TEXT,UNIQUE(station,request));
            CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY,org TEXT NOT NULL REFERENCES org(id),op TEXT REFERENCES operation(id),at TEXT NOT NULL,kind TEXT NOT NULL,unit TEXT NOT NULL,delta INTEGER NOT NULL,reference TEXT NOT NULL,UNIQUE(org,kind,reference));
            CREATE INDEX IF NOT EXISTS ops_org_date ON operation(org,created);
            CREATE INDEX IF NOT EXISTS ops_status ON operation(status);
            CREATE TABLE IF NOT EXISTS commercial_intent(op TEXT PRIMARY KEY REFERENCES operation(id),expected_count INTEGER NOT NULL CHECK(expected_count>0),quote TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commercial_evidence(op TEXT PRIMARY KEY REFERENCES commercial_intent(op),payload TEXT NOT NULL,submitted TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commercial_review(op TEXT PRIMARY KEY REFERENCES commercial_intent(op),decision TEXT NOT NULL,reviewer TEXT NOT NULL,at TEXT NOT NULL);
            ''')
            db.executemany('INSERT OR IGNORE INTO service(id,name,price,units) VALUES(?,?,?,?)',SERVICES)
            from .distribution import schema
            schema(db)
            from .staff import schema as staff_schema
            staff_schema(db)
            from .business import schema as business_schema
            business_schema(db)
    @contextmanager
    def tx(self):
        db=sqlite3.connect(self.path,timeout=15,isolation_level=None); db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON'); db.execute('PRAGMA busy_timeout=15000')
        try:
            db.execute('BEGIN IMMEDIATE'); yield db; db.commit()
        except BaseException: db.rollback(); raise
        finally: db.close()
    def org(self,name,plan,days=None):
        if plan not in ('internal','wallet','credits','unlimited'): raise ValueError('Invalid plan')
        expires=None
        if plan=='unlimited':
            integer(days,1)
            if days>3660: raise ValueError('Invalid duration')
            expires=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=days)).isoformat()
        elif days is not None: raise ValueError('Expiry only for unlimited')
        i=ident()
        with self.tx() as db: db.execute('INSERT INTO org(id,name,plan,expires) VALUES(?,?,?,?)',(i,checked(name),plan,expires))
        return i
    def station(self,org,store,employee,name):
        # Pilot registration creates a store and assigned operator; later use independent employee login.
        s,e,i,t=ident(),ident(),ident(),secrets.token_urlsafe(32)
        with self.tx() as db:
            db.execute('INSERT INTO store VALUES(?,?,?)',(s,org,checked(store)))
            db.execute('INSERT INTO employee(id,store,name) VALUES(?,?,?)',(e,s,checked(employee)))
            db.execute('INSERT INTO station(id,store,employee,name,token) VALUES(?,?,?,?,?)',(i,s,e,checked(name),hashed(t)))
        return {'id':i,'store':s,'employee':e,'token':t}
    def add_station(self,store,employee,name):
        i,t=ident(),secrets.token_urlsafe(32)
        with self.tx() as db:
            if not db.execute('SELECT 1 FROM employee WHERE id=? AND store=? AND active=1',(employee,store)).fetchone(): raise Denied('Operator not in store')
            db.execute('INSERT INTO station(id,store,employee,name,token) VALUES(?,?,?,?,?)',(i,store,employee,checked(name),hashed(t)))
        return {'id':i,'token':t}
    def auth(self,db,token):
        if not isinstance(token,str) or not token or len(token)>200: raise Denied('Unauthorized')
        from .staff import authenticate,required
        if token.startswith('staff_'): return authenticate(db,token)
        a=db.execute('''SELECT station.id,station.store,station.employee,store.org FROM station JOIN store ON store.id=station.store JOIN employee ON employee.id=station.employee JOIN org ON org.id=store.org WHERE station.token=? AND station.active=1 AND employee.active=1 AND org.active=1''',(hashed(token),)).fetchone()
        if not a: raise Denied('Unauthorized')
        if required(db,a['org']): raise Denied('Seller code login required')
        return a
    def revoke(self,station):
        with self.tx() as db: db.execute('UPDATE station SET active=0 WHERE id=?',(station,))
    def topup(self,org,unit,amount,reference):
        if unit not in ('wallet','credits'): raise ValueError('Invalid unit')
        integer(amount,1); checked(reference)
        with self.tx() as db:
            old=db.execute("SELECT unit,delta FROM ledger WHERE org=? AND kind='topup' AND reference=?",(org,reference)).fetchone()
            if old:
                if (old['unit'],old['delta'])!=(unit,amount): raise Conflict('Topup reference conflict')
                return
            db.execute(f'UPDATE org SET {unit}={unit}+? WHERE id=?',(amount,org))
            self.log(db,org,None,'topup',unit,amount,reference)
    def log(self,db,org,op,kind,unit,delta,ref):
        db.execute('INSERT INTO ledger(org,op,at,kind,unit,delta,reference) VALUES(?,?,?,?,?,?,?)',(org,op,now(),kind,unit,delta,ref))
    def catalog_app(self,app_id,name,platform,source):
        if platform not in ('ios','android'): raise ValueError('Invalid platform')
        with self.tx() as db: db.execute('INSERT INTO app(id,name,platform,source) VALUES(?,?,?,?)',(checked(app_id),checked(name),platform,checked(source,500)))
    def services(self,token):
        with self.tx() as db:
            self.auth(db,token); return [dict(r) for r in db.execute('SELECT * FROM service WHERE active=1 ORDER BY id')]
    def configure_service(self,service,price,units):
        integer(price); integer(units)
        with self.tx() as db:
            if not db.execute('UPDATE service SET price=?,units=? WHERE id=?',(price,units,service)).rowcount: raise ValueError('Unknown service')
    def balance(self,token):
        with self.tx() as db:
            a=self.auth(db,token); return dict(db.execute('SELECT plan,expires,wallet,credits FROM org WHERE id=?',(a['org'],)).fetchone())
    def start(self,token,request,service,platform,os='',model='',method='',app=None,*,expected_count=None,quote=None):
        request=checked(request); service=checked(service)
        if platform not in ('ios','android','cross'): raise ValueError('Invalid platform')
        # These are coarse technical fields, not personal identifiers. Never pass UDIDs, paths or phone numbers.
        fields=tuple(checked(x) if x else '' for x in (os,model,method))
        if app is not None: app=checked(app)
        with self.tx() as db:
            a=self.auth(db,token)
            old=db.execute('SELECT * FROM operation WHERE station=? AND request=?',(a['id'],request)).fetchone()
            if old:
                if old['employee']!=a['employee']: raise Conflict('Request belongs to another seller')
                if tuple(old[k] for k in ('service','platform','os','model','method','app'))!=(service,platform,*fields,app): raise Conflict('Request key reused with different parameters')
                intent=db.execute('SELECT expected_count,quote FROM commercial_intent WHERE op=?',(old['id'],)).fetchone()
                if expected_count is not None and (not intent or intent['expected_count']!=expected_count or json.loads(intent['quote'])!=quote):
                    raise Conflict('Request quote conflict')
                return dict(old)
            svc=db.execute('SELECT * FROM service WHERE id=? AND active=1',(service,)).fetchone()
            if not svc: raise ValueError('Unknown service')
            if service=='app.install' and not app: raise ValueError('App ID required')
            if app:
                entry=db.execute('SELECT platform,status FROM app WHERE id=?',(app,)).fetchone()
                if not entry or entry['platform']!=platform or entry['status']=='disabled': raise ValueError('Unknown, disabled or mismatched app')
            o=db.execute('SELECT * FROM org WHERE id=?',(a['org'],)).fetchone(); plan=o['plan']; unit='none'; amount=0
            if expected_count is not None:
                integer(expected_count,1)
                if quote!={'plan':plan,'price':svc['price'],'units':svc['units']}:
                    raise Conflict('Quote changed')
            if plan=='unlimited' and datetime.datetime.fromisoformat(o['expires'])<=datetime.datetime.now(datetime.timezone.utc): raise Denied('Subscription expired')
            if plan=='wallet': unit,amount='wallet',svc['price']
            if plan=='credits': unit,amount='credits',svc['units']
            if amount and o[unit]<amount: raise Denied('Insufficient balance')
            i=ident()
            db.execute('''INSERT INTO operation(id,org,store,station,employee,request,service,app,platform,os,model,method,plan,unit,amount,reference_price,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(i,a['org'],a['store'],a['id'],a['employee'],request,service,app,platform,*fields,plan,unit,amount,svc['price'],'reserved',now()))
            if 'code_authenticated' in a.keys():
                db.execute('INSERT INTO staff_attribution VALUES(?,?,?,?)',(i,a['employee'],a['id'],now()))
            if expected_count is not None:
                db.execute('INSERT INTO commercial_intent VALUES(?,?,?)',(i,expected_count,json.dumps(quote,sort_keys=True)))
            if amount:
                db.execute(f'UPDATE org SET {unit}={unit}-? WHERE id=?',(amount,a['org']))
                self.log(db,a['org'],i,'reserve',unit,-amount,i)
            return dict(db.execute('SELECT * FROM operation WHERE id=?',(i,)).fetchone())
    def finish(self,token,op,status,verified=False,reason=None):
        if status not in ('succeeded','failed','cancelled'): raise ValueError('Invalid result')
        if status=='succeeded' and verified is not True: raise ValueError('Explicit result verification required')
        if reason not in (None,'device','package','network','permission','installer','user_cancelled','other'): raise ValueError('Use fixed error categories; no raw logs')
        with self.tx() as db:
            a=self.auth(db,token); r=db.execute('SELECT * FROM operation WHERE id=? AND station=?',(op,a['id'])).fetchone()
            if not r: raise Denied('Operation inaccessible')
            if db.execute('SELECT 1 FROM commercial_intent WHERE op=?',(op,)).fetchone(): raise Denied('Commercial review required')
            return self._finish(db,r,status,reason)
    def _finish(self,db,r,status,reason):
        if r['status']!='reserved':
            if r['status']!=status: raise Conflict('Operation already finalized')
            return dict(r)
        if r['amount']:
            if status=='succeeded': self.log(db,r['org'],r['id'],'capture',r['unit'],0,r['id'])
            else:
                db.execute(f"UPDATE org SET {r['unit']}={r['unit']}+? WHERE id=?",(r['amount'],r['org']))
                self.log(db,r['org'],r['id'],'release',r['unit'],r['amount'],r['id'])
        db.execute('UPDATE operation SET status=?,finished=?,reason=? WHERE id=?',(status,now(),reason,r['id']))
        return dict(db.execute('SELECT * FROM operation WHERE id=?',(r['id'],)).fetchone())
    def cancel_pending(self,op):
        # Admin reconciliation only after checking that the device operation did not succeed.
        with self.tx() as db:
            r=db.execute('SELECT * FROM operation WHERE id=?',(op,)).fetchone()
            if not r: raise ValueError('Unknown operation')
            if db.execute('SELECT 1 FROM commercial_intent WHERE op=?',(op,)).fetchone(): raise Denied('Commercial review required')
            return self._finish(db,r,'cancelled','other')
    def stats(self,org=None):
        where=' WHERE org=?' if org else ''; p=(org,) if org else ()
        with self.tx() as db:
            summary=dict(db.execute('''SELECT count(*) AS total,coalesce(CAST(sum(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS BIGINT),0) AS success,coalesce(CAST(sum(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS BIGINT),0) AS failed,coalesce(CAST(sum(CASE WHEN status='cancelled' THEN 1 ELSE 0 END) AS BIGINT),0) AS cancelled,coalesce(CAST(sum(CASE WHEN status='reserved' THEN 1 ELSE 0 END) AS BIGINT),0) AS pending,coalesce(CAST(sum(CASE WHEN status='succeeded' AND unit='wallet' THEN amount ELSE 0 END) AS BIGINT),0) AS charged_kopecks,coalesce(CAST(sum(CASE WHEN status='succeeded' AND unit='credits' THEN amount ELSE 0 END) AS BIGINT),0) AS consumed_credits,coalesce(CAST(sum(CASE WHEN status='succeeded' THEN reference_price ELSE 0 END) AS BIGINT),0) AS reference_kopecks FROM operation'''+where,p).fetchone())
            denom=summary['success']+summary['failed']; summary['success_rate']=round(summary['success']/denom,4) if denom else None
            groups={k:[dict(r) for r in db.execute(f'''SELECT {k} AS key,count(*) AS total,CAST(sum(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS BIGINT) AS success,CAST(sum(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS BIGINT) AS failed FROM operation{where} GROUP BY {k} ORDER BY total DESC''',p)] for k in ('service','app','platform','os','model','method','store','station','employee','plan','reason')}
            groups['day']=[dict(r) for r in db.execute("SELECT substr(created,1,10) AS day,count(*) AS total,CAST(sum(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS BIGINT) AS success,CAST(sum(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS BIGINT) AS failed FROM operation"+where+" GROUP BY substr(created,1,10) ORDER BY day",p)]
            summary['mean_completed_seconds']=db.execute("SELECT round(avg((julianday(finished)-julianday(created))*86400),2) FROM operation"+where,p).fetchone()[0]
            return {'summary':summary,'groups':groups}
    def tenant_stats(self,token):
        with self.tx() as db: a=self.auth(db,token); org=a['org']
        return self.stats(org)

"""Seller-code authentication on a provisioned station, with scoped KPI reporting.

Codes are reusable credentials (not public employee IDs). No password,
raw code or session token is stored on the server. A station must first
be provisioned with its separate secret.
"""
import hashlib
import datetime as dt
import re
import secrets
import time
from .core import Denied,Conflict,hashed,now

CODE=re.compile(r"[0-9]{12}")
SESSION_SECONDS=12*3600
WINDOW=900
STATION_ATTEMPTS=5
STORE_ATTEMPTS=30

def schema(db):
    for sql in (
        "CREATE TABLE IF NOT EXISTS staff_required(org TEXT PRIMARY KEY REFERENCES org(id),enabled_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS staff_code(employee TEXT PRIMARY KEY REFERENCES employee(id),digest TEXT NOT NULL UNIQUE,issued_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS staff_session(token TEXT PRIMARY KEY,station TEXT NOT NULL REFERENCES station(id),employee TEXT NOT NULL REFERENCES employee(id),station_digest TEXT NOT NULL,expires INTEGER NOT NULL,created TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS staff_session_station ON staff_session(station)",
        "CREATE TABLE IF NOT EXISTS staff_attempt(scope TEXT PRIMARY KEY,window INTEGER NOT NULL,count INTEGER NOT NULL)",
        "CREATE TABLE IF NOT EXISTS staff_attribution(op TEXT PRIMARY KEY REFERENCES operation(id),employee TEXT NOT NULL REFERENCES employee(id),station TEXT NOT NULL REFERENCES station(id),at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS staff_activity(id TEXT PRIMARY KEY,station TEXT NOT NULL REFERENCES station(id),employee TEXT NOT NULL REFERENCES employee(id),org TEXT NOT NULL REFERENCES org(id),store TEXT NOT NULL REFERENCES store(id),request TEXT NOT NULL,action TEXT NOT NULL,status TEXT NOT NULL,started TEXT NOT NULL,finished TEXT,UNIQUE(station,request))"
        ,"CREATE TABLE IF NOT EXISTS staff_presence(station TEXT PRIMARY KEY REFERENCES station(id),employee TEXT NOT NULL REFERENCES employee(id),seen INTEGER NOT NULL)"
    ):db.execute(sql)

def code_digest(code):
    return hashed("msh-seller-code-v1:"+code)

def issue(db,employee,org):
    for _ in range(20):
        code=f"{secrets.randbelow(10**12):012d}"
        digest=code_digest(code)
        if not db.execute("SELECT 1 FROM staff_code WHERE digest=?",(digest,)).fetchone():break
    else:raise Conflict("Code generation unavailable")
    db.execute("INSERT INTO staff_code VALUES(?,?,?) ON CONFLICT(employee) DO UPDATE SET digest=excluded.digest,issued_at=excluded.issued_at",(employee,digest,now()))
    db.execute("DELETE FROM staff_session WHERE employee=?",(employee,))
    db.execute("INSERT INTO staff_required VALUES(?,?) ON CONFLICT(org) DO NOTHING",(org,now()))
    return code

def revoke(db,employee):
    db.execute("DELETE FROM staff_code WHERE employee=?",(employee,))
    db.execute("DELETE FROM staff_session WHERE employee=?",(employee,))

def station_identity(db,token):
    if not isinstance(token,str) or not 30<=len(token)<=200 or token.startswith("staff_"):raise Denied("Station authorization required")
    a=db.execute("""SELECT t.id,t.store,t.token AS station_digest,s.org,t.name AS station_name,s.name AS store_name,o.name AS org_name
        FROM station t JOIN store s ON s.id=t.store JOIN org o ON o.id=s.org
        WHERE t.token=? AND t.active=1 AND o.active=1""",(hashed(token),)).fetchone()
    if not a:raise Denied("Station authorization required")
    return a

def station_check(core,token):
    """Read-only workstation authorization, independent of seller login."""
    with core.tx() as db:
        a=station_identity(db,token)
        return {"schema":1,"station_id":a["id"],"station":a["station_name"],"store":a["store_name"],"organization":a["org_name"]}

def login(core,token,code,*,clock=time.time):
    # Failed attempts must commit; don't raise until outside transaction.
    outcome=None
    with core.tx() as db:
        a=station_identity(db,token);stamp=int(clock());bucket=stamp//WINDOW
        scopes=(("station:"+a["id"],STATION_ATTEMPTS),("store:"+a["store"],STORE_ATTEMPTS))
        blocked=False
        for scope,limit in scopes:
            row=db.execute('SELECT "window",count FROM staff_attempt WHERE scope=?',(scope,)).fetchone()
            if row and row["window"]==bucket and row["count"]>=limit:blocked=True
        if not blocked:
            if isinstance(code,str) and CODE.fullmatch(code):
                e=db.execute("""SELECT e.id,e.name FROM staff_code c JOIN employee e ON e.id=c.employee
                    WHERE c.digest=? AND e.store=? AND e.active=1""",(code_digest(code),a["store"])).fetchone()
                if e:
                    secret="staff_"+secrets.token_urlsafe(32)
                    db.execute("DELETE FROM staff_session WHERE expires<=? OR station=?",(stamp,a["id"]))
                    db.execute("INSERT INTO staff_session VALUES(?,?,?,?,?,?)",(hashed(secret),a["id"],e["id"],a["station_digest"],stamp+SESSION_SECONDS,now()))
                    db.execute("INSERT INTO staff_presence VALUES(?,?,?) ON CONFLICT(station) DO UPDATE SET employee=excluded.employee,seen=excluded.seen",(a["id"],e["id"],stamp))
                    outcome={"session":secret,"employee_id":e["id"],"employee":e["name"],"station_id":a["id"],"station":a["station_name"],"store":a["store_name"],"organization":a["org_name"],"expires":stamp+SESSION_SECONDS}
            if outcome is None:
                for scope,_ in scopes:
                    db.execute("""INSERT INTO staff_attempt VALUES(?,?,1) ON CONFLICT(scope) DO UPDATE SET count=CASE WHEN staff_attempt."window"=excluded."window" THEN staff_attempt.count+1 ELSE 1 END,"window"=excluded."window" """,(scope,bucket))
    if outcome is None:raise Denied("Invalid seller code or login temporarily limited")
    return outcome

def authenticate(db,token):
    if not isinstance(token,str) or not token.startswith("staff_") or len(token)>200:raise Denied("Seller login required")
    a=db.execute("""SELECT t.id,t.store,e.id AS employee,s.org,1 AS code_authenticated
      FROM staff_session x JOIN station t ON t.id=x.station JOIN employee e ON e.id=x.employee
      JOIN store s ON s.id=t.store JOIN org o ON o.id=s.org JOIN staff_code c ON c.employee=e.id
      WHERE x.token=? AND x.expires>? AND t.token=x.station_digest AND t.active=1 AND e.active=1 AND e.store=t.store AND o.active=1""",(hashed(token),int(time.time()))).fetchone()
    if not a:raise Denied("Seller session expired or revoked")
    return a

def heartbeat(core,token):
    with core.tx() as db:
        a=authenticate(db,token)
        stamp=int(time.time())
        db.execute("INSERT INTO staff_presence VALUES(?,?,?) ON CONFLICT(station) DO UPDATE SET employee=excluded.employee,seen=excluded.seen",(a["id"],a["employee"],stamp))
        return {"seen":stamp}

def logout(core,token):
    with core.tx() as db:
        authenticate(db,token)
        db.execute("DELETE FROM staff_session WHERE token=?",(hashed(token),))
    return {"logged_out":True}

def required(db,org):
    return bool(db.execute("SELECT 1 FROM staff_required WHERE org=?",(org,)).fetchone())

# Non-billable user-facing service runs: records execution outcome, not sales.
ACTIVITIES={"diagnostics","export","batch_copy","import_copy","contacts_save","contacts_prepare","contacts_compare","format_convert","ios_media_copy","ios_backup_verify","ios_queue_verify","ios_compat_record","ios_package_import","ios_package_assess","distribution_download","screen_start"}
def activity_start(core,token,request,action):
    if not isinstance(request,str) or not re.fullmatch(r"[a-f0-9]{32}",request) or action not in ACTIVITIES:raise ValueError("Invalid activity")
    with core.tx() as db:
        a=authenticate(db,token)
        old=db.execute("SELECT * FROM staff_activity WHERE station=? AND request=?",(a["id"],request)).fetchone()
        if old:
            if old["employee"]!=a["employee"] or old["action"]!=action:raise Conflict("Activity conflict")
            return {"id":old["id"],"status":old["status"]}
        from .core import ident
        i=ident()
        db.execute("INSERT INTO staff_activity VALUES(?,?,?,?,?,?,?,?,?,NULL)",(i,a["id"],a["employee"],a["org"],a["store"],request,action,"started",now()))
        return {"id":i,"status":"started"}

def activity_finish(core,token,activity,status):
    if status not in ("returned","error","uncertain"):raise ValueError("Invalid activity outcome")
    with core.tx() as db:
        a=authenticate(db,token)
        r=db.execute("SELECT * FROM staff_activity WHERE id=? AND station=? AND employee=?",(activity,a["id"],a["employee"])).fetchone()
        if not r:raise Denied("Activity inaccessible")
        if r["status"]!="started" and r["status"]!=status:raise Conflict("Activity finalized")
        if r["status"]=="started":db.execute("UPDATE staff_activity SET status=?,finished=? WHERE id=?",(status,now(),activity))
        return {"id":activity,"status":status}

def dashboard(db,org,days=30):
    # UTC rolling period, by original operation creation; not payroll/accounting.
    if type(days) is not int or days not in (1,7,30,90):raise ValueError("Invalid period")
    since=dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=days)
    since=since.isoformat(timespec="milliseconds")
    scope=" AND s.org=?" if org else ""
    p=(since,since,org) if org else (since,since)
    rows=db.execute("""WITH paid AS (
        SELECT o.employee,count(*) total,
        CAST(sum(CASE WHEN o.status='succeeded' THEN 1 ELSE 0 END) AS BIGINT) success,CAST(sum(CASE WHEN o.status='failed' THEN 1 ELSE 0 END) AS BIGINT) failed,
        CAST(sum(CASE WHEN o.status='cancelled' THEN 1 ELSE 0 END) AS BIGINT) cancelled,CAST(sum(CASE WHEN o.status='reserved' THEN 1 ELSE 0 END) AS BIGINT) pending,
        CAST(sum(CASE WHEN o.status='succeeded' AND o.unit='wallet' THEN o.amount ELSE 0 END) AS BIGINT) charged,
        CAST(sum(CASE WHEN o.status='succeeded' THEN o.reference_price ELSE 0 END) AS BIGINT) reference
        FROM operation o JOIN staff_attribution a ON a.op=o.id WHERE o.created>=? GROUP BY o.employee
      ), activity AS (
        SELECT employee,count(*) total,CAST(sum(CASE WHEN status='returned' THEN 1 ELSE 0 END) AS BIGINT) returned,CAST(sum(CASE WHEN status='error' THEN 1 ELSE 0 END) AS BIGINT) errors,
        CAST(sum(CASE WHEN status IN ('started','uncertain') THEN 1 ELSE 0 END) AS BIGINT) incomplete FROM staff_activity WHERE started>=? GROUP BY employee
      )
      SELECT e.id,e.name,e.active,s.id store,s.name store_name,s.org,o.name org_name,
      CASE WHEN c.employee IS NULL THEN 0 ELSE 1 END code_issued,
      coalesce(p.total,0) total,coalesce(p.success,0) success,coalesce(p.failed,0) failed,
      coalesce(p.cancelled,0) cancelled,coalesce(p.pending,0) pending,
      coalesce(p.charged,0) charged,coalesce(p.reference,0) reference,
      coalesce(a.total,0) activity,coalesce(a.returned,0) returned,coalesce(a.errors,0) errors,coalesce(a.incomplete,0) incomplete
      FROM employee e JOIN store s ON s.id=e.store JOIN org o ON o.id=s.org
      LEFT JOIN staff_code c ON c.employee=e.id LEFT JOIN paid p ON p.employee=e.id LEFT JOIN activity a ON a.employee=e.id
      WHERE 1=1"""+scope+" ORDER BY success DESC,total DESC,e.name LIMIT 1001",p).fetchall()
    if len(rows)>1000:raise Conflict("Filter organization: seller reporting limit exceeded")
    result=[dict(r) for r in rows]
    stores={}
    for r in result:
        k=r["store"]
        dest=stores.setdefault(k,{"store":k,"name":r["store_name"],"organization":r["org_name"],"total":0,"success":0,"failed":0,"cancelled":0,"pending":0,"charged":0,"reference":0,"activity":0,"returned":0,"errors":0,"incomplete":0})
        for field in ("total","success","failed","cancelled","pending","charged","reference","activity","returned","errors","incomplete"):dest[field]+=r[field]
    legacy=db.execute("SELECT count(*) AS n FROM operation o LEFT JOIN staff_attribution a ON a.op=o.id WHERE a.op IS NULL AND o.created>=?"+(" AND o.org=?" if org else ""),(since,org) if org else (since,)).fetchone()["n"]
    breakdown=[dict(r) for r in db.execute("""SELECT o.employee,e.name,o.service,s.name AS store_name,count(*) total,CAST(sum(CASE WHEN o.status='succeeded' THEN 1 ELSE 0 END) AS BIGINT) success,
        CAST(sum(CASE WHEN o.status='failed' THEN 1 ELSE 0 END) AS BIGINT) failed,CAST(sum(CASE WHEN o.status='cancelled' THEN 1 ELSE 0 END) AS BIGINT) cancelled,CAST(sum(CASE WHEN o.status='reserved' THEN 1 ELSE 0 END) AS BIGINT) pending
        FROM operation o JOIN staff_attribution a ON a.op=o.id JOIN employee e ON e.id=o.employee JOIN store s ON s.id=o.store
        WHERE o.created>=?"""+(" AND o.org=?" if org else "")+" GROUP BY o.employee,o.service,e.name,s.name ORDER BY total DESC LIMIT 2000",(since,org) if org else (since,))]
    presence=[dict(r) for r in db.execute("""SELECT t.id,t.name,s.name AS store_name,o.name AS org_name,e.name AS employee,p.seen,
      CASE WHEN t.active=0 OR o.active=0 THEN 'disabled' WHEN p.seen IS NULL THEN 'unknown'
      WHEN p.seen>=? AND EXISTS(SELECT 1 FROM staff_session x JOIN employee se ON se.id=x.employee
        JOIN staff_code c ON c.employee=se.id WHERE x.station=t.id AND x.employee=p.employee AND x.station_digest=t.token AND x.expires>? AND se.active=1) THEN 'recent'
      ELSE 'stale' END AS state FROM station t JOIN store s ON s.id=t.store JOIN org o ON o.id=s.org
      LEFT JOIN staff_presence p ON p.station=t.id LEFT JOIN employee e ON e.id=p.employee
      WHERE 1=1"""+scope+" ORDER BY t.name LIMIT 1000",(int(time.time())-120,int(time.time()),org) if org else (int(time.time())-120,int(time.time())))]
    return {"days":days,"since":since,"employees":result,"stores":list(stores.values()),"unattributed_legacy":legacy,"by_service":breakdown,"presence":presence}

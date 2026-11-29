"""Local administrative pilot. All web mutations authorize and audit in one transaction."""
import datetime as dt
from . import distribution
from . import staff
from . import business
import hashlib
import hmac
import json
import re
import secrets
import time
from .commercial import Commercial
from .core import checked, integer, ident, hashed, now, Denied, Conflict

ROLES=("owner","manager","viewer")
ITERATIONS=600000
SESSION_SECONDS=8*3600
LOGIN=re.compile(r"[a-z0-9_.-]{3,64}")
PLANS=("internal","wallet","credits","unlimited")


def password_hash(password,salt):
    return hashlib.pbkdf2_hmac("sha256",password.encode("utf-8"),bytes.fromhex(salt),ITERATIONS).hex()


class Admin(Commercial):
    def __init__(self,path,*,sandbox=False):
        super().__init__(path,sandbox=sandbox)
        self.sandbox=sandbox
        with self.tx() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS admin_mode(id INTEGER PRIMARY KEY CHECK(id=1),sandbox INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS admin_user(id TEXT PRIMARY KEY,login TEXT UNIQUE NOT NULL,role TEXT NOT NULL CHECK(role IN ('owner','manager','viewer')),org TEXT REFERENCES org(id),salt TEXT NOT NULL,digest TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS admin_session(token TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES admin_user(id),csrf TEXT NOT NULL,expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS admin_audit(id INTEGER PRIMARY KEY,at TEXT NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,org TEXT,target TEXT);
            CREATE TABLE IF NOT EXISTS sandbox_payment(id TEXT PRIMARY KEY,org TEXT NOT NULL REFERENCES org(id),unit TEXT NOT NULL,amount INTEGER NOT NULL,status TEXT NOT NULL,created TEXT NOT NULL,finished TEXT);
            """)
            mode=db.execute("SELECT sandbox FROM admin_mode WHERE id=1").fetchone()
            if mode is None:
                if sandbox and db.execute("SELECT 1 FROM org LIMIT 1").fetchone():
                    raise Denied("Sandbox needs a new database")
                db.execute("INSERT INTO admin_mode VALUES(1,?)",(int(sandbox),))
            elif mode["sandbox"]!=int(sandbox):
                raise Denied("Database mode mismatch")

    def create_user(self,login,password,role,org=None):
        if not isinstance(login,str) or not LOGIN.fullmatch(login) or role not in ROLES or (role=="owner")!=(org is None):
            raise ValueError("Invalid account")
        if not isinstance(password,str) or not 14<=len(password)<=256:
            raise ValueError("Password needs 14–256 characters")
        salt=secrets.token_hex(16)
        digest=password_hash(password,salt)
        user=ident()
        with self.tx() as db:
            db.execute("INSERT INTO admin_user(id,login,role,org,salt,digest) VALUES(?,?,?,?,?,?)",(user,login,role,org,salt,digest))
            self.audit(db,"local-cli","create_user",org,user)
        return user

    def revoke_user(self,login):
        with self.tx() as db:
            user=db.execute("SELECT id,org FROM admin_user WHERE login=? AND active=1",(login,)).fetchone()
            if not user:
                raise ValueError("Unknown user")
            db.execute("UPDATE admin_user SET active=0 WHERE id=?",(user["id"],))
            db.execute("DELETE FROM admin_session WHERE user_id=?",(user["id"],))
            self.audit(db,"local-cli","revoke_user",user["org"],user["id"])

    def login(self,login,password):
        if not isinstance(login,str) or not LOGIN.fullmatch(login) or not isinstance(password,str) or not 1<=len(password)<=256:
            raise Denied("Invalid credentials")
        with self.tx() as db:
            u=db.execute("SELECT * FROM admin_user WHERE login=?",(login,)).fetchone()
        digest=password_hash(password,u["salt"] if u else "0"*32)
        if not u or not hmac.compare_digest(digest,u["digest"]) or not u["active"]:
            raise Denied("Invalid credentials")
        token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
        with self.tx() as db:
            current=db.execute("SELECT active,digest FROM admin_user WHERE id=?",(u["id"],)).fetchone()
            if not current or not current["active"] or current["digest"]!=u["digest"]:
                raise Denied("Invalid credentials")
            db.execute("DELETE FROM admin_session WHERE expires<=? OR user_id=?",(int(time.time()),u["id"]))
            db.execute("INSERT INTO admin_session VALUES(?,?,?,?)",(hashed(token),u["id"],csrf,int(time.time())+SESSION_SECONDS))
            self.actor(db,token)
            self.audit(db,u["id"],"login",u["org"],None)
        return token

    def actor(self,db,token,csrf=None):
        if not isinstance(token,str) or not 30<=len(token)<=100:
            raise Denied("Login required")
        u=db.execute("""SELECT u.id,u.login,u.role,u.org,s.csrf FROM admin_session s
            JOIN admin_user u ON u.id=s.user_id LEFT JOIN org o ON o.id=u.org
            WHERE s.token=? AND s.expires>? AND u.active=1 AND (u.org IS NULL OR o.active=1)""",
            (hashed(token),int(time.time()))).fetchone()
        if not u or (csrf is not None and (not isinstance(csrf,str) or not hmac.compare_digest(csrf,u["csrf"]))):
            raise Denied("Access denied")
        return u

    def logout(self,token,csrf):
        with self.tx() as db:
            self.actor(db,token,csrf)
            db.execute("DELETE FROM admin_session WHERE token=?",(hashed(token),))

    def audit(self,db,actor,action,org,target):
        db.execute("INSERT INTO admin_audit(at,actor,action,org,target) VALUES(?,?,?,?,?)",(now(),actor,action,org,target))

    def scope(self,u,org):
        if u["role"]!="owner" and u["org"]!=org:
            raise Denied("Organization inaccessible")

    def dashboard(self,token,org=None,days=30,month=None):
        with self.tx() as db:
            u=self.actor(db,token)
            if u["role"]!="owner":
                if org is not None:
                    self.scope(u,org)
                org=u["org"]
            if org is not None and not db.execute("SELECT 1 FROM org WHERE id=?",(org,)).fetchone():
                raise ValueError("Unknown organization")
            w=" WHERE org=?" if org else "";p=(org,) if org else ()
            def rows(sql,args=()):
                return [dict(r) for r in db.execute(sql,args)]
            orgs=rows("SELECT id,name,plan,expires,wallet,credits,active FROM org"+(" WHERE id=?" if org else "")+" ORDER BY name LIMIT 1000",p)
            stores=rows("SELECT id,org,name FROM store"+w+" ORDER BY name LIMIT 1000",p)
            employees=rows("SELECT e.id,e.store,e.name,e.active,s.org FROM employee e JOIN store s ON s.id=e.store"+(" WHERE s.org=?" if org else "")+" ORDER BY e.name LIMIT 1000",p)
            stations=rows("SELECT t.id,t.store,t.employee,t.name,t.active,s.org FROM station t JOIN store s ON s.id=t.store"+(" WHERE s.org=?" if org else "")+" ORDER BY t.name LIMIT 1000",p)
            operations=rows("SELECT o.id,o.org,o.service,o.app,o.platform,o.method,o.status,o.unit,o.amount,o.reference_price,o.created,o.finished,e.payload FROM operation o LEFT JOIN commercial_evidence e ON e.op=o.id"+(" WHERE o.org=?" if org else "")+" ORDER BY o.created DESC LIMIT 200",p)
            summary=dict(db.execute("""SELECT count(*) total,coalesce(CAST(sum(CASE WHEN status='reserved' THEN 1 ELSE 0 END) AS BIGINT),0) pending,
            coalesce(CAST(sum(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS BIGINT),0) success,coalesce(CAST(sum(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS BIGINT),0) failed,
            coalesce(CAST(sum(CASE WHEN status='cancelled' THEN 1 ELSE 0 END) AS BIGINT),0) cancelled,
            coalesce(CAST(sum(CASE WHEN status='succeeded' AND unit='wallet' THEN amount ELSE 0 END) AS BIGINT),0) charged,
            coalesce(CAST(sum(CASE WHEN status='succeeded' AND unit='credits' THEN amount ELSE 0 END) AS BIGINT),0) consumed,
            coalesce(CAST(sum(CASE WHEN status='succeeded' THEN reference_price ELSE 0 END) AS BIGINT),0) reference,
            coalesce(CAST(sum(CASE WHEN status='reserved' AND unit='wallet' THEN amount ELSE 0 END) AS BIGINT),0) reserved_wallet,
            coalesce(CAST(sum(CASE WHEN status='reserved' AND unit='credits' THEN amount ELSE 0 END) AS BIGINT),0) reserved_credits
            FROM operation"""+w,p).fetchone())
            groups={}
            for dimension in ("service","app","platform","method","store","station","employee","plan","os","model"):
                groups[dimension]=rows(f"SELECT {dimension} AS key,count(*) AS total,CAST(sum(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS BIGINT) AS success,CAST(sum(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS BIGINT) AS failed FROM operation"+w+f" GROUP BY {dimension} ORDER BY total DESC LIMIT 200",p)
            return {"actor":dict(u),"org":org,"sandbox":self.sandbox,"summary":summary,
                    "distribution":distribution.admin_rows(db,org),
                    "staff":staff.dashboard(db,org,days),
                    "business":business.report(db,org,days,month),
                    "orgs":orgs,"stores":stores,"employees":employees,"stations":stations,
                    "apps":rows("SELECT id,name,platform,status FROM app ORDER BY name LIMIT 1000"),
                    "services":rows("SELECT * FROM service ORDER BY id"),
                    "operations":operations,"groups":groups,"ledger":rows("SELECT org,op,at,kind,unit,delta FROM ledger"+w+" ORDER BY id DESC LIMIT 200",p),
                    "audit":rows("SELECT at,actor,action,org,target FROM admin_audit"+w+" ORDER BY id DESC LIMIT 200",p),
                    "payments":rows("SELECT * FROM sandbox_payment"+w+" ORDER BY created DESC LIMIT 200",p) if self.sandbox else []}

    def repository_check(self,token,csrf,release):
        from . import repository_audit,package_manifest
        from .release_lifecycle import snapshot
        if not isinstance(csrf,str) or not csrf:raise Denied("CSRF required")
        with self.tx() as db:
            u=self.actor(db,token,csrf)
            if u["role"]!="owner":raise Denied("Owner only")
            row=snapshot(db,release)
        folder=self.path.parent/(self.path.name+".packages")
        report=repository_audit.audit(folder,[row],byte_limit=repository_audit.WEB_BYTES,seconds=8,pin=package_manifest.configured_pin())
        with self.tx() as db:
            u=self.actor(db,token,csrf)
            if u["role"]!="owner" or snapshot(db,release)!=row:raise Conflict("Release changed during audit")
        return report

    def mutate(self,token,csrf,action,data):
        if not isinstance(csrf,str) or not csrf:
            raise Denied("CSRF required")
        if not isinstance(data,dict):
            raise ValueError("Invalid request")
        with self.tx() as db:
            u=self.actor(db,token,csrf)
            if u["role"]=="viewer":
                raise Denied("Read only")
            owner=u["role"]=="owner"
            def global_only():
                if not owner:
                    raise Denied("Owner only")
            def org_row(org):
                self.scope(u,org)
                row=db.execute("SELECT * FROM org WHERE id=?",(org,)).fetchone()
                if not row:
                    raise ValueError("Unknown organization")
                return row
            def store_row(store):
                row=db.execute("SELECT * FROM store WHERE id=?",(store,)).fetchone()
                if not row:
                    raise Denied("Store inaccessible")
                org_row(row["org"])
                return row
            result={};org=None;target=None
            if action in ("retail_record","retail_void","business_tariff","business_goal"):
                org,target=business.change(db,u["id"],action,data,org_row)
            elif action=="org":
                global_only()
                plan=data["plan"];name=checked(data["name"])
                if plan not in PLANS:
                    raise ValueError("Invalid plan")
                expires=None
                if plan=="unlimited":
                    days=integer(data["days"],1)
                    if days>3660: raise ValueError("Invalid duration")
                    expires=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=days)).isoformat()
                org=target=ident()
                db.execute("INSERT INTO org(id,name,plan,expires) VALUES(?,?,?,?)",(org,name,plan,expires))
            elif action=="store":
                org=data["org"]
                if not org_row(org)["active"]: raise Denied("Inactive organization")
                target=ident()
                db.execute("INSERT INTO store VALUES(?,?,?)",(target,org,checked(data["name"])))
            elif action=="employee":
                s=store_row(data["store"]);org=s["org"];target=ident()
                if not org_row(org)["active"]: raise Denied("Inactive organization")
                db.execute("INSERT INTO employee(id,store,name) VALUES(?,?,?)",(target,s["id"],checked(data["name"])))
            elif action in ("issue_seller_code","revoke_seller_code"):
                if data.get("confirmed") is not True:raise Denied("Confirmation required")
                target=data["id"]
                e=db.execute("SELECT * FROM employee WHERE id=?",(target,)).fetchone()
                if not e:raise Denied("Employee inaccessible")
                org=store_row(e["store"])["org"]
                if action=="issue_seller_code":
                    if not e["active"] or not org_row(org)["active"]:raise Denied("Employee inactive")
                    result["seller_code"]=staff.issue(db,target,org)
                else:staff.revoke(db,target)
            elif action=="station":
                s=store_row(data["store"]);org=s["org"];target=ident()
                if not org_row(org)["active"]: raise Denied("Inactive organization")
                e=db.execute("SELECT id FROM employee WHERE id=? AND store=? AND active=1",(data["employee"],s["id"])).fetchone()
                if not e: raise Denied("Employee inaccessible")
                secret=secrets.token_urlsafe(32)
                db.execute("INSERT INTO station(id,store,employee,name,token) VALUES(?,?,?,?,?)",(target,s["id"],e["id"],checked(data["name"]),hashed(secret)))
                result["station_token"]=secret
            elif action in ("revoke_station","rotate_station","disable_employee"):
                table="employee" if action=="disable_employee" else "station"
                target=data["id"]
                row=db.execute(f"SELECT * FROM {table} WHERE id=?",(target,)).fetchone()
                if not row: raise Denied("Target inaccessible")
                org=store_row(row["store"])["org"]
                if action=="rotate_station":
                    if not row["active"]: raise Denied("Station inactive")
                    secret=secrets.token_urlsafe(32)
                    db.execute("UPDATE station SET token=? WHERE id=?",(hashed(secret),target))
                    result["station_token"]=secret
                else:
                    db.execute(f"UPDATE {table} SET active=0 WHERE id=?",(target,))
                    if table=="employee":staff.revoke(db,target)
            elif action=="disable_org":
                global_only();org=target=data["org"];org_row(org)
                db.execute("UPDATE org SET active=0 WHERE id=?",(org,))
            elif action=="renew":
                global_only();org=target=data["org"];o=org_row(org)
                days=integer(data["days"],1)
                if o["plan"]!="unlimited" or days>3660: raise ValueError("Invalid renewal")
                expiry=max(dt.datetime.fromisoformat(o["expires"]),dt.datetime.now(dt.timezone.utc))+dt.timedelta(days=days)
                db.execute("UPDATE org SET expires=? WHERE id=?",(expiry.isoformat(),org))
            elif action=="price":
                global_only();target=data["service"]
                if not db.execute("UPDATE service SET price=?,units=? WHERE id=?",(integer(data["price"]),integer(data["units"]),target)).rowcount:
                    raise ValueError("Unknown service")
            elif action=="app":
                global_only();target=checked(data["id"]);platform=data["platform"]
                if platform not in ("ios","android"): raise ValueError("Invalid platform")
                db.execute("INSERT INTO app(id,name,platform,source) VALUES(?,?,?,?)",(target,checked(data["name"]),platform,checked(data["source"],500)))
            elif action in ("release_state","release_grant","release_withdraw"):
                global_only()
                if data.get("confirmed") is not True:raise Denied("Confirm distribution authorization")
                org,target=distribution.admin_change(db,action,data)
                if action=="release_withdraw":action+="_"+data["reason"]
            elif action=="app_edit":
                global_only();target=data["id"]
                if not db.execute("UPDATE app SET name=?,source=? WHERE id=?",(checked(data["name"]),checked(data["source"],500),target)).rowcount:
                    raise ValueError("Unknown application")
            elif action=="app_state":
                global_only();target=data["id"];state=data["status"]
                if state not in ("unverified","disabled"):
                    raise ValueError("Invalid catalog state")
                if not db.execute("UPDATE app SET status=? WHERE id=?",(state,target)).rowcount:
                    raise ValueError("Unknown application")
            elif action=="review":
                global_only();target=data["op"];decision=data["decision"]
                if data.get("confirmed") is not True or decision not in ("succeeded","cancelled"):
                    raise ValueError("Independent confirmation required")
                row=db.execute("SELECT o.* FROM operation o JOIN commercial_intent i ON i.op=o.id WHERE o.id=?",(target,)).fetchone()
                if not row: raise ValueError("Unknown operation")
                org=row["org"]
                previous=db.execute("SELECT decision,reviewer FROM commercial_review WHERE op=?",(target,)).fetchone()
                reviewer="web:"+u["id"]
                if previous:
                    if previous["decision"]!=decision or previous["reviewer"]!=reviewer: raise Conflict("Already reviewed")
                    return {"target":target}
                if row["status"]!="reserved": raise Conflict("Finalized")
                if decision=="succeeded":
                    ev=db.execute("SELECT payload FROM commercial_evidence WHERE op=?",(target,)).fetchone()
                    if not ev or json.loads(ev["payload"])["outcome"]!="complete": raise Denied("Complete evidence required")
                db.execute("INSERT INTO commercial_review VALUES(?,?,?,?)",(target,decision,reviewer,now()))
                self._finish(db,row,decision,None if decision=="succeeded" else "other")
            elif action=="payment_create":
                global_only()
                if not self.sandbox: raise Denied("Sandbox only")
                org=data["org"];o=org_row(org);target=checked(data["id"])
                if not re.fullmatch(r"[a-f0-9]{32}",target): raise ValueError("Invalid payment ID")
                unit=data["unit"];amount=integer(data["amount"],1)
                if unit not in ("wallet","credits") or o["plan"]!=unit: raise ValueError("Invalid payment unit")
                previous=db.execute("SELECT org,unit,amount FROM sandbox_payment WHERE id=?",(target,)).fetchone()
                if previous:
                    if tuple(previous[k] for k in ("org","unit","amount"))!=(org,unit,amount): raise Conflict("Payment reference reused")
                    return {"target":target}
                db.execute("INSERT INTO sandbox_payment VALUES(?,?,?,?,?,?,NULL)",(target,org,unit,amount,"pending",now()))
            elif action=="payment_finish":
                global_only()
                if not self.sandbox: raise Denied("Sandbox only")
                target=data["id"];decision=data["decision"]
                if decision not in ("paid","failed"): raise ValueError("Invalid payment result")
                row=db.execute("SELECT * FROM sandbox_payment WHERE id=?",(target,)).fetchone()
                if not row: raise ValueError("Unknown payment")
                org=row["org"]
                if row["status"]!="pending":
                    if row["status"]!=decision: raise Conflict("Payment finalized")
                    return {"target":target}
                if decision=="paid":
                    unit=row["unit"]
                    if unit not in ("wallet","credits"): raise ValueError("Invalid payment unit")
                    db.execute(f"UPDATE org SET {unit}={unit}+? WHERE id=?",(row["amount"],org))
                    self.log(db,org,None,"topup",unit,row["amount"],"sandbox:"+target)
                db.execute("UPDATE sandbox_payment SET status=?,finished=? WHERE id=?",(decision,now(),target))
            else:
                raise ValueError("Unknown action")
            self.audit(db,u["id"],action,org,target)
            return {"target":target,**result}

"""Commercial pilot. Station evidence is an assertion, not hardware attestation.
Only an offline administrator may capture after independent review.
"""
import json
import re
import datetime
from .core import Core, Conflict, Denied, checked, integer, ident, now

ROUTES = {
    ("app.install","android","apk_verified"): "apk",
    ("data.migrate","android","android_hash_copy"): "files",
    ("data.migrate","cross","ios_android_hash_copy"): "files",
    ("backup.create","ios","encrypted_backup"): "backup",
}
OUTCOMES = {"complete","partial","failed","cancelled","uncertain"}


class Commercial(Core):
    def add_store(self,org,name):
        i=ident()
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM org WHERE id=? AND active=1",(org,)).fetchone():
                raise Denied("Organization inactive")
            db.execute("INSERT INTO store VALUES(?,?,?)",(i,org,checked(name)))
        return i

    def add_employee(self,store,name):
        i=ident()
        with self.tx() as db:
            db.execute("INSERT INTO employee(id,store,name) VALUES(?,?,?)",(i,store,checked(name)))
        return i

    def renew(self,org,days):
        integer(days,1)
        if days>3660:
            raise ValueError("Invalid duration")
        with self.tx() as db:
            o=db.execute("SELECT plan,expires FROM org WHERE id=?",(org,)).fetchone()
            if not o or o["plan"]!="unlimited":
                raise ValueError("Not unlimited")
            expiry=max(datetime.datetime.fromisoformat(o["expires"]),datetime.datetime.now(datetime.timezone.utc))+datetime.timedelta(days=days)
            db.execute("UPDATE org SET expires=? WHERE id=?",(expiry.isoformat(),org))
        return expiry.isoformat()

    def overview(self,token):
        with self.tx() as db:
            a=self.auth(db,token)
            o=dict(db.execute("SELECT name,plan,expires,wallet,credits FROM org WHERE id=?",(a["org"],)).fetchone())
            s=db.execute("SELECT store.name AS store,employee.name AS employee,station.name AS station FROM station JOIN store ON store.id=station.store JOIN employee ON employee.id=? WHERE station.id=?",(a["employee"],a["id"])).fetchone()
            o.update(dict(s))
            pending=db.execute("SELECT unit,CAST(coalesce(sum(amount),0) AS BIGINT) AS amount FROM operation WHERE org=? AND status='reserved' GROUP BY unit",(a["org"],)).fetchall()
            o["reserved"]={r["unit"]:r["amount"] for r in pending}
            o["services"]=[dict(r) for r in db.execute("SELECT id,name,price,units FROM service WHERE active=1 ORDER BY id")]
            return o

    def start(self,token,request,service,platform,method,expected_count,quote,app=None):
        kind=ROUTES.get((service,platform,method))
        if not kind or not isinstance(request,str) or not re.fullmatch(r"[a-f0-9]{32}",request):
            raise ValueError("Unsupported commercial operation")
        if type(expected_count) is not int or not 1<=expected_count<=10000 or kind in ("apk","backup") and expected_count!=1:
            raise ValueError("Invalid scope")
        if (kind=="apk")!=(app is not None):
            raise ValueError("Invalid app")
        if app is not None and (not isinstance(app,str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+",app)):
            raise ValueError("Invalid package identifier")
        if not isinstance(quote,dict) or set(quote)!={"plan","price","units"}:
            raise ValueError("Quote required")
        integer(quote["price"]);integer(quote["units"])
        return super().start(token,request,service,platform,method=method,app=app,
                             expected_count=expected_count,quote=quote)

    def finish(self,*args,**kwargs):
        raise Denied("Station capture disabled; submit evidence")

    def cancel_pending(self,*args,**kwargs):
        raise Denied("Use commercial review")

    def _station_op(self,db,token,op):
        a=self.auth(db,token)
        row=db.execute("SELECT operation.*,commercial_intent.expected_count FROM operation JOIN commercial_intent ON commercial_intent.op=operation.id WHERE operation.id=? AND station=?",(op,a["id"])).fetchone()
        if not row or row["employee"]!=a["employee"]:
            raise Denied("Operation inaccessible")
        return row

    def submit(self,token,op,evidence):
        if not isinstance(evidence,dict) or set(evidence)!={"outcome","expected","verified_count","kind"}:
            raise ValueError("Invalid evidence schema")
        with self.tx() as db:
            row=self._station_op(db,token,op)
            kind=ROUTES[(row["service"],row["platform"],row["method"])]
            outcome=evidence["outcome"]
            count=evidence["verified_count"]
            if evidence["kind"]!=kind or type(evidence["expected"]) is not int or evidence["expected"]!=row["expected_count"] or type(count) is not int or not 0<=count<=row["expected_count"] or outcome not in OUTCOMES:
                raise ValueError("Invalid evidence")
            if outcome=="complete" and count!=row["expected_count"]:
                raise ValueError("Incomplete evidence")
            if outcome in ("failed","cancelled") and count!=0:
                raise ValueError("Contradictory evidence")
            payload=json.dumps(evidence,sort_keys=True,separators=(",",":"))
            old=db.execute("SELECT payload FROM commercial_evidence WHERE op=?",(op,)).fetchone()
            if old:
                if old["payload"]!=payload:
                    raise Conflict("Evidence already submitted")
                return self._view(db,row)
            if row["status"]!="reserved":
                raise Conflict("Operation finalized")
            db.execute("INSERT INTO commercial_evidence VALUES(?,?,?)",(op,payload,now()))
            if outcome in ("failed","cancelled"):
                self._finish(db,row,outcome,"other" if outcome=="failed" else "user_cancelled")
                row=self._station_op(db,token,op)
            elif outcome=="partial":
                # Partial operations are never charged in this pilot.
                self._finish(db,row,"failed","other")
                row=self._station_op(db,token,op)
            return self._view(db,row)

    def _view(self,db,row):
        ev=db.execute("SELECT payload FROM commercial_evidence WHERE op=?",(row["id"],)).fetchone()
        return {**dict(row),"evidence":json.loads(ev["payload"]) if ev else None,
                "review_pending":row["status"]=="reserved" and ev is not None}

    def lookup(self,token,request):
        with self.tx() as db:
            a=self.auth(db,token)
            r=db.execute("SELECT operation.*,commercial_intent.expected_count FROM operation JOIN commercial_intent ON commercial_intent.op=operation.id WHERE station=? AND request=?",(a["id"],request)).fetchone()
            if r and r["employee"]!=a["employee"]:raise Denied("Operation inaccessible")
            return self._view(db,r) if r else None

    def history(self,token,limit=100):
        if type(limit) is not int or not 1<=limit<=200:
            raise ValueError("Invalid limit")
        with self.tx() as db:
            a=self.auth(db,token)
            rows=db.execute("SELECT operation.*,commercial_intent.expected_count FROM operation JOIN commercial_intent ON commercial_intent.op=operation.id WHERE station=? AND employee=? ORDER BY created DESC,id DESC LIMIT ?",(a["id"],a["employee"],limit)).fetchall()
            return [self._view(db,r) for r in rows]

    def review(self,op,decision,reviewer,*,confirmed=False):
        if confirmed is not True or decision not in ("succeeded","cancelled"):
            raise ValueError("Independent review required")
        reviewer=checked(reviewer)
        with self.tx() as db:
            row=db.execute("SELECT operation.*,commercial_intent.expected_count FROM operation JOIN commercial_intent ON commercial_intent.op=operation.id WHERE operation.id=?",(op,)).fetchone()
            if not row:
                raise ValueError("Unknown operation")
            old=db.execute("SELECT decision,reviewer FROM commercial_review WHERE op=?",(op,)).fetchone()
            if old:
                if old["decision"]!=decision or old["reviewer"]!=reviewer:
                    raise Conflict("Already reviewed")
                return self._view(db,row)
            if row["status"]!="reserved":
                raise Conflict("Operation finalized")
            if decision=="succeeded":
                ev=db.execute("SELECT payload FROM commercial_evidence WHERE op=?",(op,)).fetchone()
                if not ev or json.loads(ev["payload"])["outcome"]!="complete":
                    raise Denied("Complete evidence required")
            db.execute("INSERT INTO commercial_review VALUES(?,?,?,?)",(op,decision,reviewer,now()))
            self._finish(db,row,decision,None if decision=="succeeded" else "other")
            result=db.execute("SELECT operation.*,commercial_intent.expected_count FROM operation JOIN commercial_intent ON commercial_intent.op=operation.id WHERE operation.id=?",(op,)).fetchone()
            return self._view(db,result)

    def pending(self,org=None):
        where=" AND operation.org=?" if org else ""
        with self.tx() as db:
            rows=db.execute("SELECT operation.*,commercial_intent.expected_count FROM operation JOIN commercial_intent ON commercial_intent.op=operation.id WHERE status='reserved'"+where+" ORDER BY created LIMIT 1000",(org,) if org else ()).fetchall()
            return [self._view(db,r) for r in rows]

    def deactivate_employee(self,employee):
        with self.tx() as db:
            if not db.execute("UPDATE employee SET active=0 WHERE id=?",(employee,)).rowcount:
                raise ValueError("Unknown employee")

    def deactivate_org(self,org):
        with self.tx() as db:
            if not db.execute("UPDATE org SET active=0 WHERE id=?",(org,)).rowcount:
                raise ValueError("Unknown organization")

    def ledger_report(self,org):
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM org WHERE id=?",(org,)).fetchone():
                raise ValueError("Unknown organization")
            rows=db.execute("SELECT id,op,at,kind,unit,delta,reference FROM ledger WHERE org=? ORDER BY id DESC LIMIT 1000",(org,)).fetchall()
            reviews=db.execute("SELECT commercial_review.* FROM commercial_review JOIN operation ON operation.id=commercial_review.op WHERE operation.org=? ORDER BY at DESC LIMIT 1000",(org,)).fetchall()
            return {"ledger":[dict(r) for r in rows],"reviews":[dict(r) for r in reviews]}

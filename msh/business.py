"""Manager-entered retail ledger, monthly targets and indicative bonuses.
Separate from Hub charges, no cash processing or payroll.
"""
import csv
import datetime as dt
import io
import re
from .core import Denied,Conflict,integer,ident,now

def schema(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS retail_record(id TEXT PRIMARY KEY,op TEXT NOT NULL REFERENCES operation(id),org TEXT NOT NULL REFERENCES org(id),amount INTEGER NOT NULL,cost INTEGER NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS retail_void(record TEXT PRIMARY KEY REFERENCES retail_record(id),actor TEXT NOT NULL,at TEXT NOT NULL,reason TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS business_goal(org TEXT NOT NULL REFERENCES org(id),kind TEXT NOT NULL,target TEXT NOT NULL,month TEXT NOT NULL,units INTEGER NOT NULL,revenue INTEGER NOT NULL,bonus_bps INTEGER NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(kind,target,month))""",
        """CREATE TABLE IF NOT EXISTS business_tariff(org TEXT NOT NULL REFERENCES org(id),service TEXT NOT NULL REFERENCES service(id),price INTEGER NOT NULL,cost INTEGER NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(org,service))""",
        "CREATE INDEX IF NOT EXISTS retail_op ON retail_record(op)",
        "CREATE INDEX IF NOT EXISTS retail_org_at ON retail_record(org,at)"
    ):db.execute(sql)

def month_key(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])",value):raise ValueError("Invalid month")
    day=dt.date.fromisoformat(value+"-01")
    if not 2000<=day.year<=2100:raise ValueError("Invalid year")
    return value

def current_month():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")

def hundredths(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,2})?",value):
        raise ValueError("Use a nonnegative amount with up to two decimal places")
    parts=value.replace(",",".").split(".")
    return integer(int(parts[0])*100+int(parts[1].ljust(2,"0") if len(parts)==2 else "0"))

def change(db,actor,action,data,scope):
    if data.get("confirmed") is not True:raise Denied("Confirm management action")
    if action=="retail_record":
        op=data["op"]
        row=db.execute("""SELECT o.*,a.op AS attributed FROM operation o JOIN staff_attribution a ON a.op=o.id WHERE o.id=?""",(op,)).fetchone()
        if not row:raise Denied("Attributed operation required")
        scope(row["org"])
        if row["status"]!="succeeded":raise Denied("Independently confirmed service required")
        amount=integer(data["amount"]);cost=integer(data["cost"])
        previous=db.execute("SELECT r.* FROM retail_record r LEFT JOIN retail_void v ON v.record=r.id WHERE r.op=? AND v.record IS NULL",(op,)).fetchone()
        if previous:
            if (previous["amount"],previous["cost"])!=(amount,cost):raise Conflict("Void previous record before correction")
            return row["org"],previous["id"]
        last=db.execute("SELECT v.reason FROM retail_record r JOIN retail_void v ON v.record=r.id WHERE r.op=? AND v.reason!='correction' LIMIT 1",(op,)).fetchone()
        if last and last["reason"]!="correction":raise Denied("Refunded or closed retail record cannot be reopened")
        rid=ident()
        db.execute("INSERT INTO retail_record VALUES(?,?,?,?,?,?,?)",(rid,op,row["org"],amount,cost,actor,now()))
        return row["org"],rid
    if action=="retail_void":
        rid=data["id"]
        row=db.execute("SELECT * FROM retail_record WHERE id=?",(rid,)).fetchone()
        if not row:raise Denied("Record unavailable")
        scope(row["org"])
        reason=data["reason"]
        if reason not in ("refund","correction","duplicate","other"):raise ValueError("Invalid reason")
        old=db.execute("SELECT reason FROM retail_void WHERE record=?",(rid,)).fetchone()
        if old and old["reason"]!=reason:raise Conflict("Already voided")
        db.execute("INSERT INTO retail_void VALUES(?,?,?,?) ON CONFLICT(record) DO NOTHING",(rid,actor,now(),reason))
        return row["org"],rid
    if action=="business_tariff":
        org=data["org"];scope(org)
        service=data["service"]
        if not db.execute("SELECT 1 FROM service WHERE id=?",(service,)).fetchone():raise ValueError("Unknown service")
        db.execute("INSERT INTO business_tariff VALUES(?,?,?,?,?,?) ON CONFLICT(org,service) DO UPDATE SET price=excluded.price,cost=excluded.cost,actor=excluded.actor,at=excluded.at",(org,service,integer(data["price"]),integer(data["cost"]),actor,now()))
        return org,service
    if action=="business_goal":
        kind=data["kind"];target=data["target"];month=month_key(data["month"])
        if kind=="store":
            row=db.execute("SELECT org FROM store WHERE id=?",(target,)).fetchone()
        elif kind=="employee":
            row=db.execute("SELECT s.org FROM employee e JOIN store s ON s.id=e.store WHERE e.id=?",(target,)).fetchone()
        else:raise ValueError("Invalid goal kind")
        if not row:raise Denied("Target unavailable")
        org=row["org"];scope(org)
        units=integer(data["units"]);revenue=integer(data["revenue"]);bps=integer(data["bonus_bps"])
        if bps>10000 or kind=="store" and bps:raise ValueError("Invalid bonus rate")
        db.execute("INSERT INTO business_goal VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(kind,target,month) DO UPDATE SET units=excluded.units,revenue=excluded.revenue,bonus_bps=excluded.bonus_bps,actor=excluded.actor,at=excluded.at",(org,kind,target,month,units,revenue,bps,actor,now()))
        return org,target
    raise ValueError("Unknown action")

def report(db,org,days=30,month=None):
    month=month_key(month or current_month())
    since=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=days)).isoformat(timespec="milliseconds")
    def rows(sql,args=()):return [dict(r) for r in db.execute(sql,args)]
    scope=" AND o.org=?" if org else "";p=(org,) if org else ()
    base=""" FROM retail_record r JOIN operation o ON o.id=r.op JOIN employee e ON e.id=o.employee JOIN store s ON s.id=o.store JOIN org g ON g.id=o.org LEFT JOIN retail_void v ON v.record=r.id """
    fields="count(*) AS units,coalesce(CAST(sum(r.amount) AS BIGINT),0) AS revenue,coalesce(CAST(sum(r.cost) AS BIGINT),0) AS cost,coalesce(CAST(sum(r.amount-r.cost) AS BIGINT),0) AS margin"
    active=" WHERE v.record IS NULL AND o.status='succeeded'"
    totals=dict(db.execute("SELECT "+fields+base+active+" AND r.at>=?"+scope,(since,*p)).fetchone())
    groups={}
    for kind,key,name in (("employee","e.id","e.name"),("store","s.id","s.name"),("service","o.service","o.service")):
        groups[kind]=rows(f"SELECT {key} AS id,{name} AS name,g.name AS organization,"+fields+base+active+" AND r.at>=?"+scope+" GROUP BY o.org,"+key+","+name+",g.name ORDER BY revenue DESC LIMIT 1001",(since,*p))
        if len(groups[kind])>1000:raise Conflict("Report exceeds limit; filter organization")
    unresolved=""" AND NOT EXISTS(SELECT 1 FROM retail_record r LEFT JOIN retail_void v ON v.record=r.id WHERE r.op=o.id AND v.record IS NULL)
        AND NOT EXISTS(SELECT 1 FROM retail_record r JOIN retail_void v ON v.record=r.id WHERE r.op=o.id AND v.reason!='correction')"""
    pending=rows("""SELECT o.id,o.service,o.finished,o.org,e.name AS employee,s.name AS store,t.price AS suggested_price,t.cost AS suggested_cost
        FROM operation o JOIN staff_attribution a ON a.op=o.id JOIN employee e ON e.id=o.employee JOIN store s ON s.id=o.store
        LEFT JOIN business_tariff t ON t.org=o.org AND t.service=o.service
        WHERE o.status='succeeded'"""+unresolved+scope+" ORDER BY o.finished DESC LIMIT 200",p)
    pending_count=db.execute("""SELECT count(*) AS n FROM operation o JOIN staff_attribution a ON a.op=o.id WHERE o.status='succeeded'"""+unresolved+scope,p).fetchone()["n"]
    tariffs=rows("SELECT t.org,g.name AS organization,t.service,t.price,t.cost FROM business_tariff t JOIN org g ON g.id=t.org"+(" WHERE t.org=?" if org else "")+" ORDER BY g.name,t.service LIMIT 1000",p)
    records=rows("SELECT r.id,r.op,r.amount,r.cost,r.at,e.name AS employee,s.name AS store,o.service,v.reason AS void_reason,v.at AS voided_at"+base+" WHERE r.at>=?"+scope+" ORDER BY r.at DESC LIMIT 200",(since,*p))
    goals=rows("""SELECT b.*,CASE WHEN b.kind='store' THEN s.name ELSE e.name END name,g.name AS organization
        FROM business_goal b JOIN org g ON g.id=b.org LEFT JOIN store s ON b.kind='store' AND s.id=b.target
        LEFT JOIN employee e ON b.kind='employee' AND e.id=b.target WHERE b.month=?"""+(" AND b.org=?" if org else "")+" ORDER BY b.kind,name LIMIT 1001",(month,*p))
    if len(goals)>1000:raise Conflict("Goal report exceeds limit")
    actuals={}
    for kind,key in (("employee","o.employee"),("store","o.store")):
        actuals[kind]={r["id"]:r for r in rows("SELECT "+key+" AS id,"+fields+base+active+" AND substr(r.at,1,7)=?"+scope+" GROUP BY "+key,(month,*p))}
    for goal in goals:
        actual=actuals[goal["kind"]].get(goal["target"],dict(units=0,revenue=0,cost=0,margin=0))
        goal["actual"]=actual
        goal["estimated_bonus"]=max(0,actual["margin"])*goal["bonus_bps"]//10000 if goal["kind"]=="employee" else 0
        goal["units_pct"]=round(100*actual["units"]/goal["units"],1) if goal["units"] else None
        goal["revenue_pct"]=round(100*actual["revenue"]/goal["revenue"],1) if goal["revenue"] else None
    alerts=[]
    if pending_count:alerts.append({"kind":"unrecorded","count":pending_count})
    if month<=current_month():
        unmet=sum(1 for g in goals if (g["units"] and g["actual"]["units"]<g["units"]) or (g["revenue"] and g["actual"]["revenue"]<g["revenue"]))
        if unmet:alerts.append({"kind":"past_goal_unmet" if month<current_month() else "current_goal_not_reached","count":unmet})
    return {"days":days,"month":month,"totals":totals,"groups":groups,"pending":pending,"pending_count":pending_count,"tariffs":tariffs,"records":records,"goals":goals,"alerts":alerts}

def csv_report(data):
    # Spreadsheet formula injection protection for any text field.
    def safe(v):
        if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")):return "'"+v
        if isinstance(v,str) and v.startswith(("\t","\r","\n")):return "'"+v
        return v
    out=io.StringIO(newline="")
    writer=csv.writer(out,delimiter=";")
    writer.writerow(["Период дней","Группа","Организация","Название","Услуг","Выручка коп.","Прямые затраты коп.","Маржа коп."])
    for kind,rows in data["groups"].items():
        for r in rows:writer.writerow([data["days"],kind,safe(r["organization"]),safe(r["name"]),r["units"],r["revenue"],r["cost"],r["margin"]])
    return "\ufeff"+out.getvalue()

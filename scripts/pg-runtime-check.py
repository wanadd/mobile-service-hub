"""Disposable PostgreSQL pilot: real HTTP/auth and parallel wallet reservations.

Run only through pg-rehearsal.sh in its private temporary directory.
"""
import json
import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen
import psycopg
from msh.admin import Admin
from msh.client import Client
from msh.postgres_pilot import PostgresPilot,handler,local_socket
from msh.postgres_rehearsal import rehearsal
from msh.server import BoundedServer

SCHEMA="msh_rehearsal_1123456789ab"

def reject(fn,code):
    try:fn()
    except HTTPError as e:
        if e.code==code:return
        raise
    raise AssertionError("Expected rejected request")

def main():
    dsn=os.environ["MSH_PG_REHEARSAL_DSN"]
    local_socket(dsn)
    root=Path(sys.argv[1]).resolve(strict=True)
    if root!=Path(psycopg.conninfo.conninfo_to_dict(dsn)["host"]).parent.resolve(strict=True):
        raise ValueError("Fixture directory mismatch")
    seed=Admin(root/"runtime-fixture.sqlite3")
    org=seed.org("Synthetic runtime","wallet")
    seed.topup(org,"wallet",14900*20,"runtime fixture")
    seed.catalog_app("org.example.test","Synthetic","android","test")
    seed.create_user("synthetic-owner","Synthetic password 123!","owner")
    t=seed.login("synthetic-owner","Synthetic password 123!")
    csrf=seed.dashboard(t)["actor"]["csrf"]
    stations=[]
    for i in range(4):
        s=seed.station(org,f"Shop {i}",f"Seller {i}","PC")
        code=seed.mutate(t,csrf,"issue_seller_code",{"id":s["employee"],"confirmed":True})["seller_code"]
        stations.append((s,code))
    with psycopg.connect(dsn,autocommit=True) as conn:
        migration=rehearsal(seed.path,conn,SCHEMA,confirmed=True)
    core=PostgresPilot(dsn,SCHEMA,confirmed=True,pool_size=4)
    server=BoundedServer(("127.0.0.1",0),handler(core))
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    url=f"http://127.0.0.1:{server.server_port}"
    try:
        clients=[]
        for s,code in stations:
            station=Client(url,s["token"])
            reject(lambda:station.req("/v2/overview"),403)
            reject(lambda:station.req("/v2/staff/login",{"code":"invalid"}),403)
            logged=station.req("/v2/staff/login",{"code":code})
            c=Client(url,logged["session"])
            assert c.req("/v2/overview")["employee"]==logged["employee"]
            assert c.req("/v2/staff/heartbeat",{})["seen"]>0
            clients.append(c)
        request_ids=[uuid.uuid4().hex for _ in range(24)]
        requests=[]
        for i,request in enumerate(request_ids):
            data={"request":request,"service":"app.install","platform":"android","method":"apk_verified","expected_count":1,"quote":{"plan":"wallet","price":14900,"units":1},"app":"org.example.test"}
            requests.append((clients[i%4],data))
        def reserve(item):
            c,data=item
            started=time.monotonic()
            try:
                row=c.req("/v2/start",data)
                return (row["id"],200,(time.monotonic()-started)*1000)
            except HTTPError as e:
                if e.code!=403:raise
                return (None,e.code,(time.monotonic()-started)*1000)
        start=time.monotonic()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(reserve,[item for item in requests for _ in range(2)]))
        elapsed=time.monotonic()-start
        ids={r[0] for r in results if r[0] is not None}
        assert len(ids)==20
        assert sum(r[1]==200 for r in results)==40
        assert sum(r[1]==403 for r in results)==8
        assert clients[0].req("/v1/balance")["wallet"]==0
        owner_rows=[]
        for (c,data),r in zip(requests,results[::2]):
            if r[0]:
                row=c.req("/v2/lookup",{"request":data["request"]})
                assert row["id"]==r[0]
                owner_rows.append((c,row["id"]))
        assert len(owner_rows)==20
        # A different station cannot submit evidence for this operation.
        first,op=owner_rows[0]
        other=next(c for c in clients if c is not first)
        evidence={"kind":"apk","outcome":"complete","expected":1,"verified_count":1}
        reject(lambda:other.req("/v2/evidence",{"op":op,"evidence":evidence}),403)
        for i,(c,oid) in enumerate(owner_rows):
            if i<10:
                c.req("/v2/evidence",{"op":oid,"evidence":evidence})
                final=core.review(oid,"succeeded","synthetic reviewer",confirmed=True)
                assert final["status"]=="succeeded"
                assert core.review(oid,"succeeded","synthetic reviewer",confirmed=True)["status"]=="succeeded"
            else:
                final=c.req("/v2/evidence",{"op":oid,"evidence":{"kind":"apk","outcome":"failed","expected":1,"verified_count":0}})
                assert final["status"]=="failed"
        with core.tx() as db:
            count=db.execute("SELECT count(*) AS n FROM operation").fetchone()["n"]
            attribution=db.execute("SELECT count(*) AS n FROM staff_attribution").fetchone()["n"]
            balance=db.execute("SELECT wallet FROM org WHERE id=?",(org,)).fetchone()["wallet"]
            total=db.execute("SELECT CAST(sum(delta) AS BIGINT) AS amount FROM ledger WHERE org=?",(org,)).fetchone()["amount"]
            ledger={r["kind"]:r["n"] for r in db.execute("SELECT kind,count(*) AS n FROM ledger GROUP BY kind")}
        assert count==20 and attribution==20
        assert balance==total==149000
        assert ledger=={"topup":1,"reserve":20,"capture":10,"release":10}
        first.req("/v2/staff/logout",{})
        reject(lambda:first.req("/v2/history"),403)
        reject(lambda:clients[1].req("/v2/packages/catalog"),404)
        with urlopen(url+"/health/metrics",timeout=5) as f:metrics=json.load(f)
        timings=sorted(r[2] for r in results)
        print(json.dumps({"backend":"PostgreSQL","migration_tables":migration["tables"],"pool_size":4,"workers":8,"stations":4,
            "reserve_requests":len(results),"unique_operations":count,"insufficient_balance_rejections":8,"captures":10,"releases":10,
            "seller_attributions":attribution,"ledger_balance_ok":True,"elapsed_seconds":round(elapsed,3),
            "reserve_p95_ms":round(timings[int(len(timings)*.95)-1],2),"overload_dropped":metrics["overload_dropped"],
            "synthetic_only":True,"runtime_scope":"staff_and_commercial"},indent=2))
    finally:
        server.shutdown();server.server_close();thread.join(5);core.close()
if __name__=="__main__":main()

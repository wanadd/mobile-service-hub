"""Full local PG backend acceptance; all data and packages synthetic."""
import datetime as dt
import hashlib
import json
import os
import sys
import uuid
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import urlopen
from unittest.mock import Mock
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from msh.admin import Admin
from msh.client import Client
from msh.core import Denied
from msh.distribution import import_release,root as repo_root
from msh.distribution_client import download
from msh.package_manifest import sign
from msh.postgres_full import PostgresAdmin,migrate,admin_handler,api_handler
from msh.postgres_pilot import local_socket
from msh.postgres_rehearsal import rehearsal
from msh.server import BoundedServer

SCHEMA="msh_rehearsal_2123456789ab"
PASSWORD="Synthetic password 123!"

def require_http(fn,code):
    try:fn()
    except HTTPError as e:
        if e.code==code:return
        raise
    raise AssertionError("Expected HTTP rejection")

def main():
    dsn=os.environ["MSH_PG_REHEARSAL_DSN"];local_socket(dsn)
    root=Path(sys.argv[1]).resolve(strict=True)
    if root!=Path(conninfo_to_dict(dsn)["host"]).parent.resolve(strict=True):raise ValueError("Fixture directory mismatch")
    seed=Admin(root/"full-fixture.sqlite3")
    org=seed.org("Network A","wallet");other=seed.org("Network B","internal")
    seed.topup(org,"wallet",100000,"fixture")
    for name,role,scope in (("owner","owner",None),("manager","manager",org),("viewer","viewer",org)):
        seed.create_user(name,PASSWORD,role,scope)
    s=seed.station(org,"Shop A","Seller A","PC");s2=seed.station(other,"Shop B","Seller B","PC")
    with psycopg.connect(dsn,autocommit=True) as conn:
        initial=rehearsal(seed.path,conn,SCHEMA,confirmed=True)
        first=migrate(conn,dsn,SCHEMA,confirmed=True)
        assert first["changed"] and not migrate(conn,dsn,SCHEMA,confirmed=True)["changed"]
    core=PostgresAdmin(dsn,SCHEMA,root/"runtime-repository",confirmed=True)
    api=BoundedServer(("127.0.0.1",0),api_handler(core))
    web=BoundedServer(("127.0.0.1",0),admin_handler(core,"http://127.0.0.1:0"))
    host=f"127.0.0.1:{web.server_port}"
    web.RequestHandlerClass=admin_handler(core,"http://"+host)
    threads=[Thread(target=x.serve_forever,daemon=True) for x in (api,web)]
    for t in threads:t.start()
    url=f"http://127.0.0.1:{api.server_port}"
    def request(path,cookie=None,form=None):
        c=HTTPConnection(host,timeout=10)
        headers={"Host":host}
        if cookie:headers["Cookie"]=cookie
        body=None
        if form is not None:
            headers.update({"Origin":"http://"+host,"Content-Type":"application/x-www-form-urlencoded"})
            body=urlencode(form)
        try:
            c.request("POST" if form is not None else "GET",path,body,headers)
            r=c.getresponse()
            return r.status,dict(r.getheaders()),r.read().decode("utf-8")
        finally:c.close()
    def login(name):
        status,h,_=request("/login",form={"login":name,"password":PASSWORD})
        assert status==303,(name,status)
        return h["Set-Cookie"].split(";",1)[0]
    def report(cookie):
        status,_,body=request("/report",cookie)
        assert status==200,(status,body[:300])
        return json.loads(body)
    def action(cookie,action_name,**data):
        token=cookie.split("=",1)[1]
        csrf=core.dashboard(token)["actor"]["csrf"]
        return request("/action",cookie,{"action":action_name,"csrf":csrf,**data})
    try:
        owner=login("owner");manager=login("manager");viewer=login("viewer")
        assert request("/")[0]==303
        assert request("/",owner)[0]==200
        assert request("/report?org="+other,manager)[0]==403
        assert action(viewer,"issue_seller_code",id=s["employee"],confirmed="yes")[0]==403
        assert action(manager,"issue_seller_code",id=s2["employee"],confirmed="yes")[0]==403
        status,_,body=action(manager,"issue_seller_code",id=s["employee"],confirmed="yes")
        assert status==200
        import re
        code=re.search(r"<pre>([0-9]{12})</pre>",body).group(1)
        station=Client(url,s["token"])
        token=station.req("/v2/staff/login",{"code":code})["session"]
        c=Client(url,token);foreign=Client(url,s2["token"])
        assert c.req("/v2/overview")["employee"]=="Seller A"
        assert action(owner,"app",id="org.example.test",name="Synthetic APK",platform="android",source="test")[0]==303
        # Synthetic bytes: archive validation is mocked, no device installation.
        raw=b"synthetic repository package"*12000
        src=root/"synthetic.apk";src.write_bytes(raw)
        digest=hashlib.sha256(raw).hexdigest()
        rid=import_release(core,src,"org.example.test","1","42","apk",digest,"Synthetic",confirmed=True,validator=Mock())
        assert action(owner,"release_state",release=rid,active=1,confirmed="yes")[0]==303
        assert action(owner,"release_grant",release=rid,org=org,active=1,confirmed="yes")[0]==303
        assert not foreign.req("/v2/packages/catalog")["releases"]
        require_http(lambda:foreign.req("/v2/packages/download",{"release":rid,"offset":0}),403)
        row=c.req("/v2/packages/catalog")["releases"][0]
        key=Ed25519PrivateKey.generate()
        expiry=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        (repo_root(core)/(rid+".manifest.json")).write_text(json.dumps(sign(row,key,expiry)))
        out=root/"download";out.mkdir()
        path=download(c,row,out,owner_confirmed=True,pin=key.public_key().public_bytes_raw())
        assert path.read_bytes()==raw
        status,_,body=action(owner,"repository_check",release=rid)
        assert status==200 and "SHA-256 совпадает" in body
        assert action(manager,"repository_check",release=rid)[0]==403
        assert action(owner,"release_grant",release=rid,org=org,active=0,confirmed="yes")[0]==303
        require_http(lambda:c.req("/v2/packages/download",{"release":rid,"offset":0}),403)
        assert action(owner,"release_grant",release=rid,org=org,active=1,confirmed="yes")[0]==303
        assert action(owner,"release_withdraw",release=rid,reason="integrity",confirmed="yes")[0]==303
        assert action(owner,"release_state",release=rid,active=1,confirmed="yes")[0]==403
        assert not c.req("/v2/packages/catalog")["releases"]
        require_http(lambda:c.req("/v2/packages/download",{"release":rid,"offset":0}),403)
        # Distinct internal iOS grant and compatibility report.
        assert action(owner,"app",id="org.example.ios",name="Synthetic IPA",platform="ios",source="test")[0]==303
        ipa=root/"synthetic.ipa";ipa.write_bytes(raw)
        ir=import_release(core,ipa,"org.example.ios","1","42","adhoc_test",digest,"Synthetic",confirmed=True,validator=Mock())
        assert action(owner,"release_state",release=ir,active=1,confirmed="yes")[0]==303
        assert action(owner,"release_grant",release=ir,org=org,active=1,confirmed="yes")[0]==403
        assert action(owner,"release_grant",release=ir,org=other,active=1,confirmed="yes")[0]==303
        for _ in range(2):
            foreign.req("/v2/packages/observe",{"release":ir,"product":"iPhone9,3","ios":"15.8.8","status":"launch_reported_ok","consent":True})
        assert len(report(owner)["distribution"]["observations"])==1
        assert report(manager)["distribution"]["observations"]==[]
        op=c.req("/v2/start",{"request":uuid.uuid4().hex,"service":"app.install","platform":"android","method":"apk_verified","app":"org.example.test","expected_count":1,"quote":{"plan":"wallet","price":14900,"units":1}})["id"]
        c.req("/v2/evidence",{"op":op,"evidence":{"kind":"apk","outcome":"complete","expected":1,"verified_count":1}})
        assert action(owner,"review",op=op,decision="succeeded",confirmed="yes")[0]==303
        assert action(manager,"retail_record",op=op,amount_rub="1000",cost_rub="300",confirmed="yes")[0]==303
        month=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
        assert action(manager,"business_goal",kind="employee",target=s["employee"],month=month,units=10,revenue_rub="2000",bonus_pct="15",confirmed="yes")[0]==303
        d=report(manager)
        assert d["summary"]["success"]==1 and d["summary"]["charged"]==14900
        assert d["staff"]["employees"][0]["success"]==1
        assert d["business"]["totals"]=={"units":1,"revenue":100000,"cost":30000,"margin":70000}
        assert d["business"]["goals"][0]["estimated_bonus"]==10500
        status,h,csv=request("/business.csv?days=7",manager)
        assert status==200 and "attachment" in h["Content-Disposition"] and "100000;30000;70000" in csv
        assert "Network B" not in csv
        assert request("/",manager)[0]==200
        assert request("/",viewer)[0]==200
        with urlopen(url+"/health/ready",timeout=5) as f:assert json.load(f)["ready"]
        for _ in range(2):
            with urlopen(url+"/health/metrics",timeout=5) as f:metrics=json.load(f)
        with core.tx() as db:
            assert db.execute("SELECT count(*) AS n FROM msh_telemetry").fetchone()["n"]==len(metrics["responses"])
            assert db.execute("SELECT wallet FROM org WHERE id=?",(org,)).fetchone()["wallet"]==85100
            assert db.execute("SELECT CAST(sum(delta) AS BIGINT) AS n FROM ledger WHERE org=?",(org,)).fetchone()["n"]==85100
        # Real DB permission denial: app role is not allowed DDL/version changes.
        for statement in ("CREATE TABLE forbidden_test(id bigint)","UPDATE msh_schema_version SET version=2"):
            try:
                with core.tx() as db:db.execute(statement)
            except psycopg.errors.InsufficientPrivilege:pass
            else:raise AssertionError("Runtime role unexpectedly privileged")
        assert core.readiness()
        from msh.postgres_snapshot import rehearse as backup_restore
        restored=backup_restore(core,dsn,SCHEMA,confirmed=True)
        assert restored["restore_verified"] and restored["repository_files_verified"]==3
        print(json.dumps({"backend":"PostgreSQL","schema_version":first["version"],"base_tables":initial["tables"],
             "admin_http":True,"seller_code_login":True,"manager_viewer_scope":True,"signed_package_download":True,"revocation":True,"repository_audit_http":True,"release_withdrawal":True,
             "ios_observation_scope":True,"retail_and_bonus":True,"csv_export":True,"ledger_balance_ok":True,"telemetry_snapshot":True,
             "runtime_ddl_denied":True,"migration_idempotent":True,"backup_restore":restored,"synthetic_only":True},indent=2))
    finally:
        for server in (api,web):server.shutdown();server.server_close()
        for t in threads:t.join(5)
        core.close()
if __name__=="__main__":main()

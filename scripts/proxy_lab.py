"""Synthetic HTTPS Caddy integration fixture. Only ephemeral loopback ports."""
import base64
from contextlib import contextmanager
import datetime as dt
import hashlib
import http.client
import ipaddress
import json
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import threading
import time
from urllib.parse import urlencode
from unittest.mock import Mock
import uuid

from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import rsa,ed25519
from cryptography.x509.oid import NameOID
from msh import distribution,package_manifest
from msh.production_proxy import render
from msh.production_routes import station_handler,management_handler
from msh.server import BoundedServer

API="api.example.test";ADMIN="admin.example.test";PEER="peer.example.test"
IMAGE="sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0"


def certificate(folder):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,API)])
    now=dt.datetime.now(dt.timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now-dt.timedelta(minutes=5)).not_valid_after(now+dt.timedelta(days=1))
          .add_extension(x509.SubjectAlternativeName([x509.DNSName(x) for x in (API,ADMIN,PEER)]),critical=False)
          .add_extension(x509.BasicConstraints(ca=True,path_length=0),critical=True).sign(key,hashes.SHA256()))
    (folder/"proxy.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.TraditionalOpenSSL,serialization.NoEncryption()))
    (folder/"proxy.key").chmod(0o600);(folder/"proxy.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def docker(*args):
    return subprocess.run(["docker",*args],check=True,capture_output=True,text=True,timeout=30).stdout.strip()


@contextmanager
def proxy(folder,api_port,admin_port,network,*,peer=False):
    # Explicit lab-only substitutions: ephemeral backend ports and Docker Desktop
    # host bridge. No DB credentials mounted into the proxy.
    text=render("https://"+API,"https://"+ADMIN,network)
    for host in (API,ADMIN):text=text.replace("https://"+host+" {","https://"+host+" {\n    tls /lab/proxy.crt /lab/proxy.key")
    text=text.replace("127.0.0.1:8770","host.docker.internal:"+str(api_port)).replace("127.0.0.1:8780","host.docker.internal:"+str(admin_port))
    if peer:text+='\nhttps://'+PEER+' {\n    tls /lab/proxy.crt /lab/proxy.key\n    respond "{http.request.remote.host}"\n}\n'
    (folder/"Caddyfile").write_text(text)
    name="msh-proxy-lab-"+secrets.token_hex(6);started=False
    try:
        docker("run","--detach","--rm","--pull=never","--name",name,"--network","bridge","-p","127.0.0.1::443","-v",str(folder)+":/lab:ro",IMAGE,"caddy","run","--config","/lab/Caddyfile","--adapter","caddyfile")
        started=True
        mapping=json.loads(docker("inspect","--format","{{json .NetworkSettings.Ports}}",name))["443/tcp"]
        assert len(mapping)==1 and mapping[0]["HostIp"]=="127.0.0.1"
        port=int(mapping[0]["HostPort"])
        context=ssl.create_default_context(cafile=str(folder/"proxy.crt"))
        for _ in range(40):
            try:
                with socket.create_connection(("127.0.0.1",port),timeout=1) as sock:
                    with context.wrap_socket(sock,server_hostname=API):break
            except OSError:time.sleep(.2)
        else:raise RuntimeError("Proxy not ready")
        yield port
    finally:
        if started:docker("stop","-t","2",name)


def request(port,context,host,path,*,body=None,token=None,cookie=None,origin=None,extra=None,form=False):
    class Local(http.client.HTTPSConnection):
        def connect(self):
            s=socket.create_connection(("127.0.0.1",port),timeout=15)
            try:self.sock=self._context.wrap_socket(s,server_hostname=host)
            except BaseException:s.close();raise
    c=Local(host,port,context=context,timeout=15)
    headers={"Host":host,**(extra or {})}
    if token:headers["Authorization"]="Bearer "+token
    if cookie:headers["Cookie"]=cookie
    if origin:headers["Origin"]=origin
    if body is not None:headers["Content-Type"]="application/x-www-form-urlencoded" if form else "application/json"
    try:
        c.request("POST" if body is not None else "GET",path,(urlencode(body) if form else json.dumps(body)) if body is not None else None,headers)
        r=c.getresponse();raw=r.read(4*1024*1024+1);assert len(raw)<=4*1024*1024
        return r.status,dict(r.getheaders()),raw
    finally:c.close()


def run_proxy_lab(root,admin,api):
    folder=root/"proxy";folder.mkdir(mode=0o700);certificate(folder)
    ctx=ssl.create_default_context(cafile=str(folder/"proxy.crt"))
    orgs=[];stations=[];codes=[]
    owner=admin.login("synthetic-owner","Synthetic password 123!");csrf=admin.dashboard(owner)["actor"]["csrf"]
    for name in ("Proxy Network A","Proxy Network B"):
        org=admin.org(name,"wallet");station=admin.station(org,name,"Seller","PC");admin.topup(org,"wallet",100000,"proxy-fixture")
        code=admin.mutate(owner,csrf,"issue_seller_code",{"id":station["employee"],"confirmed":True})["seller_code"]
        orgs.append(org);stations.append(station);codes.append(code)
    admin.create_user("proxy-manager","Synthetic password 123!","manager",orgs[0])
    raw=b"synthetic proxy package"*15000;src=root/"proxy-fixture.apk";src.write_bytes(raw);digest=hashlib.sha256(raw).hexdigest()
    rid=distribution.import_release(admin,src,"org.example.runtime","1","42","apk",digest,"Synthetic",confirmed=True,validator=Mock())
    admin.mutate(owner,csrf,"release_state",dict(release=rid,active=1,confirmed=True))
    admin.mutate(owner,csrf,"release_grant",dict(release=rid,org=orgs[0],active=1,confirmed=True))
    with admin.tx() as db:row=dict(db.execute("SELECT * FROM distribution_release WHERE id=?",(rid,)).fetchone())
    key=ed25519.Ed25519PrivateKey.generate();expiry=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (distribution.root(admin)/(rid+".manifest.json")).write_text(json.dumps(package_manifest.sign(row,key,expiry)))
    servers=[BoundedServer(("127.0.0.1",0),station_handler(api)),BoundedServer(("127.0.0.1",0),management_handler(admin))]
    threads=[threading.Thread(target=s.serve_forever,daemon=True) for s in servers]
    for t in threads:t.start()
    try:
        ports=[s.server_port for s in servers]
        # First probe discovers the actual direct socket peer without trusting XFF.
        with proxy(folder,*ports,"10.254.253.0/24",peer=True) as port:
            status,_,body=request(port,ctx,PEER,"/");assert status==200
            addr=ipaddress.ip_address(body.decode().strip());assert addr.version==4
            assert addr not in ipaddress.ip_network("10.254.253.0/24")
            assert request(port,ctx,ADMIN,"/",extra={"X-Forwarded-For":"10.254.253.1"})[0]==403
        with proxy(folder,*ports,str(addr)+"/32") as port:
            def req(host,path,**kwargs):return request(port,ctx,host,path,**kwargs)
            try:request(port,ssl.create_default_context(),API,"/health/live")
            except ssl.SSLCertVerificationError:pass
            else:raise AssertionError("Untrusted CA accepted")
            assert req(API,"/health/live")[0]==404 and req(API,"/v2/staff/login")[0]==404
            assert req(API,"/v2/overview")[0]==403
            def login(name):
                status,h,_=req(ADMIN,"/login",body={"login":name,"password":"Synthetic password 123!"},form=True,origin="https://"+ADMIN)
                assert status==303,(status,name);cookie=h.get("Set-Cookie") or h.get("set-cookie");assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
                return cookie.split(";",1)[0]
            manager=login("proxy-manager");owner_cookie=login("synthetic-owner")
            assert req(ADMIN,"/report?org="+orgs[1],cookie=manager)[0]==403
            assert req(ADMIN,"/report",cookie=manager)[0]==200
            assert req(ADMIN,"/action",cookie=owner_cookie,body={},form=True,origin="https://"+API)[0]==403
            tokens=[]
            for station,code in zip(stations,codes):
                status,_,b=req(API,"/v2/station/check",token=station["token"]);assert status==200 and json.loads(b)["station_id"]==station["id"]
                status,_,b=req(API,"/v2/staff/login",token=station["token"],body={"code":code});assert status==200
                tokens.append(json.loads(b)["session"])
            def api_req(i,path,body=None):
                status,_,raw=req(API,path,token=tokens[i],body=body);return status,json.loads(raw)
            for i in range(2):assert api_req(i,"/v2/overview")[1]["name"]==("Proxy Network A" if i==0 else "Proxy Network B")
            assert [r["id"] for r in api_req(0,"/v2/packages/catalog")[1]["releases"]]==[rid]
            assert api_req(1,"/v2/packages/catalog")[1]["releases"]==[]
            assert api_req(1,"/v2/packages/download",{"release":rid,"offset":0})[0]==403
            status,manifest=api_req(0,"/v2/packages/manifest",{"release":rid});assert status==200
            package_manifest.verify(manifest,row,key.public_key().public_bytes_raw())
            chunks=[]
            for offset in range(0,len(raw),distribution.CHUNK):
                status,chunk=api_req(0,"/v2/packages/download",{"release":rid,"offset":offset});assert status==200;chunks.append(base64.b64decode(chunk["data"]))
            assert hashlib.sha256(b"".join(chunks)).hexdigest()==digest
            op_ids=[]
            for i in range(2):
                body=dict(request=uuid.uuid4().hex,service="app.install",platform="android",method="apk_verified",expected_count=1,quote={"plan":"wallet","price":14900,"units":1},app="org.example.runtime")
                status,op=api_req(i,"/v2/start",body);assert status==200;assert api_req(i,"/v2/start",body)[1]["id"]==op["id"];op_ids.append(op["id"])
            evidence={"kind":"apk","outcome":"failed","expected":1,"verified_count":0}
            assert api_req(1,"/v2/evidence",dict(op=op_ids[0],evidence=evidence))[0]==403
            for i,op in enumerate(op_ids):assert api_req(i,"/v2/evidence",dict(op=op,evidence=evidence))[0]==200
            with admin.tx() as db:
                for org in orgs:assert db.execute("SELECT wallet FROM org WHERE id=?",(org,)).fetchone()["wallet"]==100000
            session=owner_cookie.split("=",1)[1];csrf=admin.dashboard(session)["actor"]["csrf"]
            def action(**fields):return req(ADMIN,"/action",cookie=owner_cookie,origin="https://"+ADMIN,form=True,body={"csrf":csrf,**fields})[0]
            assert action(action="release_withdraw",release=rid,reason="integrity",confirmed="yes")==303
            assert api_req(0,"/v2/packages/download",{"release":rid,"offset":0})[0]==403
            assert action(action="revoke_station",id=stations[0]["id"],confirmed="yes")==303
            assert api_req(0,"/v2/overview")[0]==403 and api_req(1,"/v2/overview")[0]==200
            assert req(API,"/v2/station/check",token=stations[0]["token"])[0]==403
            assert req(API,"/v2/station/check",token=stations[1]["token"])[0]==200
        return dict(proxy_https=True,untrusted_ca_denied=True,spoofed_forwarded_ip_denied=True,private_peer_acl=True,shops=2,manager_scope=True,secure_cookie=True,cross_origin_denied=True,package_signature_and_hash=True,cross_org_package_denied=True,cross_org_evidence_denied=True,reservation_idempotent=True,refund_balances_verified=True,release_withdrawal=True,station_revocation=True,station_check=True,synthetic_only=True,production_deployed=False)
    finally:
        for s in servers:s.shutdown();s.server_close()
        for t in threads:t.join(5)

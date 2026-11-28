"""Exercise only the isolated loopback Compose staging endpoints."""
import argparse
import json
import re
import ssl
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request,build_opener,HTTPSHandler,ProxyHandler,HTTPRedirectHandler
from urllib.error import HTTPError

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def check(ca,secrets_root):
    context=ssl.create_default_context(cafile=str(ca))
    opener=build_opener(ProxyHandler({}),HTTPSHandler(context=context),NoRedirect())
    admin="https://localhost:18444";api="https://localhost:18443"
    def req(base,path,*,form=None,data=None,cookie=None,token=None):
        h={}
        if cookie:h["Cookie"]=cookie
        if token:h["Authorization"]="Bearer "+token
        if form is not None:h.update({"Content-Type":"application/x-www-form-urlencoded","Origin":base});body=urlencode(form).encode()
        elif data is not None:h["Content-Type"]="application/json";body=json.dumps(data).encode()
        else:body=None
        try:r=opener.open(Request(base+path,body,h),timeout=20)
        except HTTPError as e:r=e
        with r:return r.status,dict(r.headers),r.read(4*1024*1024).decode("utf-8")
    assert req(api,"/health/ready")[0]==404
    assert req(api,"/login")[0]==404
    assert req(api,"/v2/overview")[0]==403
    password=(secrets_root/"admin_initial").read_text().strip()
    status,h,_=req(admin,"/login",form={"login":"owner","password":password})
    assert status==303 and "Secure" in h["Set-Cookie"]
    cookie=h["Set-Cookie"].split(";",1)[0]
    status,_,html=req(admin,"/",cookie=cookie)
    assert status==200
    csrf=re.search(r'name="csrf" value="([^"]+)"',html).group(1)
    def action(kind,**fields):
        status,_,body=req(admin,"/action",form={"action":kind,"csrf":csrf,**fields},cookie=cookie)
        assert status in (200,303),(kind,status)
        return body
    def report():
        status,_,body=req(admin,"/report",cookie=cookie);assert status==200;return json.loads(body)
    tag="Stage "+uuid.uuid4().hex[:8]
    action("org",name=tag,plan="internal")
    org=next(x["id"] for x in report()["orgs"] if x["name"]==tag)
    app="org.example.stage"+uuid.uuid4().hex[:8]
    action("app",id=app,name="Synthetic test",platform="android",source="Synthetic staging")
    tokens=[]
    for i in range(4):
        name=tag+" shop "+str(i)
        action("store",org=org,name=name)
        store=next(x["id"] for x in report()["stores"] if x["name"]==name)
        name=tag+" seller "+str(i)
        action("employee",store=store,name=name)
        employee=next(x["id"] for x in report()["employees"] if x["name"]==name)
        body=action("station",store=store,employee=employee,name="PC")
        station=re.search(r"<pre>([^<]+)</pre>",body).group(1)
        body=action("issue_seller_code",id=employee,confirmed="yes")
        code=re.search(r"<pre>([0-9]{12})</pre>",body).group(1)
        status,_,body=req(api,"/v2/staff/login",data={"code":code},token=station)
        assert status==200
        tokens.append(json.loads(body)["session"])
    inputs=[]
    for i in range(20):
        data={"request":uuid.uuid4().hex,"service":"app.install","platform":"android","method":"apk_verified","app":app,"expected_count":1,"quote":{"plan":"internal","price":14900,"units":1}}
        inputs.extend([(tokens[i%4],data)]*2)
    def reserve(pair):
        token,data=pair;start=time.monotonic()
        status,_,body=req(api,"/v2/start",data=data,token=token)
        assert status==200,status
        return token,json.loads(body)["id"],(time.monotonic()-start)*1000
    start=time.monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(reserve,inputs))
    elapsed=time.monotonic()-start
    unique={op:token for token,op,_ in results}
    assert len(unique)==20
    for op,token in unique.items():
        status,_,_=req(api,"/v2/evidence",data={"op":op,"evidence":{"kind":"apk","outcome":"complete","expected":1,"verified_count":1}},token=token)
        assert status==200
        action("review",op=op,decision="succeeded",confirmed="yes")
    status,_,body=req(admin,"/report?org="+org,cookie=cookie)
    d=json.loads(body);assert status==200 and d["summary"]["success"]==20 and d["summary"]["charged"]==0
    assert sum(x["success"] for x in d["staff"]["employees"])==20
    timings=sorted(t for _,_,t in results)
    return {"https_verified":True,"secure_admin_cookie":True,"internal_health_hidden":True,"station_admin_isolated":True,
            "stations":4,"concurrent_callers":8,"reserve_requests":40,"unique_operations":20,"confirmed_operations":20,
            "duplicate_reserves":0,"elapsed_seconds":round(elapsed,3),"p95_ms":round(timings[int(len(timings)*.95)-1],2),"synthetic_only":True}
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("ca",type=Path);p.add_argument("secrets",type=Path);a=p.parse_args()
    print(json.dumps(check(a.ca,a.secrets),indent=2))

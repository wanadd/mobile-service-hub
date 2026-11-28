"""Administrator-only official APK intake. No installs, approvals or publishing."""
import argparse
import json
import os
import re
import http.client
import time
import hashlib
import urllib.request
from urllib.parse import urlsplit
from pathlib import Path
from .android import execute, file_hash, AndroidError
from .station_config import config_dir, atomic_text

SOURCES={
    "rustore":("https://static.rustore.ru/release/RuStore.apk","ru.vk.store"),
    "telegram":("https://telegram.org/dl/android/apk","org.telegram.messenger.web"),
    "fdroid":("https://f-droid.org/F-Droid.apk","org.fdroid.fdroid"),
}
LIMIT=256*1024**2
CHUNK=4*1024**2
ETAG=re.compile(r'"[A-Za-z0-9._:-]{1,128}"')

def allowed(source,url):
    p=urlsplit(url)
    if p.scheme!="https" or p.username is not None or p.password is not None or p.fragment or p.port not in (None,443):
        return False
    if source=="rustore":return p.hostname=="static.rustore.ru" and p.path=="/release/RuStore.apk" and not p.query
    if source=="fdroid":return p.hostname=="f-droid.org" and p.path=="/F-Droid.apk" and not p.query
    return source=="telegram" and ((p.hostname=="telegram.org" and p.path=="/dl/android/apk" and not p.query)
        or (bool(re.fullmatch(r"cdn[0-9]{1,3}\.telesco\.pe",p.hostname or "")) and p.path=="/file/Telegram.apk"))

class Redirect(urllib.request.HTTPRedirectHandler):
    def __init__(self,source):self.source=source
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not allowed(self.source,newurl):raise AndroidError("Unexpected publisher redirect")
        redirected=super().redirect_request(req,fp,code,msg,headers,newurl)
        if redirected is not None and req.get_method()=="HEAD":redirected.method="HEAD"
        return redirected

def request(source,method="GET",headers=None):
    url=SOURCES[source][0]
    req=urllib.request.Request(url,method=method,headers={"Accept-Encoding":"identity",**(headers or {})})
    response=urllib.request.build_opener(urllib.request.ProxyHandler({}),Redirect(source)).open(req,timeout=20)
    if not allowed(source,response.geturl()):
        response.close();raise AndroidError("Unexpected download destination")
    return response

def metadata(source,fetch):
    with fetch(source,method="HEAD") as r:
        tag=r.headers.get("ETag","")
        size=r.headers.get("Content-Length","")
        if r.status!=200 or not ETAG.fullmatch(tag) or not size.isdecimal() or not 1<=int(size)<=LIMIT:
            raise AndroidError("Publisher does not provide stable bounded download metadata")
        return {"etag":tag,"size":int(size)}

def private_dir(path):
    path=Path(path)
    path.mkdir(parents=True,exist_ok=True,mode=0o700)
    if path.is_symlink() or path.resolve()!=path.absolute() or not path.is_dir() or (os.name=="posix" and path.stat().st_mode&0o077):
        raise AndroidError("Private intake directory required")
    return path

def regular(path):
    if path.is_symlink() or not path.is_file():raise AndroidError("Unsafe intake file")

def inspect(path,package=None,runner=execute):
    digest=file_hash(path)
    certs=runner(["apksigner","verify","--verbose","--print-certs",str(path)],timeout=120)
    signers=sorted(set(re.findall(r"certificate SHA-256 digest:\s*([a-fA-F0-9]{64})",certs)))
    if not signers or len(signers)>16:raise AndroidError("APK signer not confirmed")
    def field(key):return runner(["apkanalyzer","manifest",key,str(path)],timeout=60)
    app=field("application-id");code=field("version-code");name=field("version-name");sdk=field("min-sdk")
    from .android import PACKAGE
    if not PACKAGE.fullmatch(app) or (package is not None and app!=package) or not code.isdecimal() or not sdk.isdecimal() or not 0<int(code)<=2**63-1 or not 1<=int(sdk)<=1000 or not name or len(name)>200 or any(ord(c)<32 for c in name):
        raise AndroidError("Unexpected APK metadata")
    if file_hash(path)!=digest:raise AndroidError("APK changed during verification")
    return {"package":app,"version_code":int(code),"version_name":name,"min_sdk":int(sdk),"sha256":digest,"bytes":path.stat().st_size,
            "observed_signers_sha256":[s.lower() for s in signers],"approved":False,"publisher_pin_verified":False,"redistribution_authorized":False}

def intake(source,root,*,confirmed=False,fetch=request,inspector=inspect,progress=None):
    if confirmed is not True or source not in SOURCES:raise AndroidError("Explicit official intake confirmation required")
    address,package=SOURCES[source]
    return receive(source,root,address,package,fetch=fetch,inspector=inspector,progress=progress)

def receive(source,root,address,package,*,fetch,inspector=inspect,progress=None,version_code=None):
    """Internal common range engine; callers must restrict and validate source URLs."""
    from .android import PACKAGE
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,200}",source) or source in (".","..") or not PACKAGE.fullmatch(package):raise AndroidError("Invalid source descriptor")
    root=private_dir(Path(root).absolute())
    folder=private_dir(root/source)
    lock=folder/"download.lock"
    fd=os.open(lock,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd)
    try:
        meta=metadata(source,fetch)
        # Each ETag/size has a separate resumable file. Never append across releases.
        ident=hashlib.sha256(json.dumps({"address":address,**meta},sort_keys=True).encode()).hexdigest()
        part=folder/(ident+".partial")
        if not part.exists():
            fd=os.open(part,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd)
        regular(part)
        offset=part.stat().st_size
        if offset>meta["size"] or (offset!=meta["size"] and offset%CHUNK):raise AndroidError("Invalid partial length")
        deadline=time.monotonic()+600
        while offset<meta["size"]:
            if time.monotonic()>deadline:raise AndroidError("Download time limit; resume explicitly")
            end=min(offset+CHUNK,meta["size"])-1
            with fetch(source,headers={"Range":f"bytes={offset}-{end}","If-Match":meta["etag"]}) as r:
                if r.status!=206 or r.headers.get("ETag")!=meta["etag"] or r.headers.get("Content-Range")!=f"bytes {offset}-{end}/{meta['size']}" or r.headers.get("Content-Encoding","identity")!="identity":
                    raise AndroidError("Publisher range or version changed")
                n=end-offset+1
                data=r.read(n+1)
                if len(data)!=n:raise AndroidError("Incomplete range; resume explicitly")
            with part.open("r+b") as f:
                f.seek(0,2)
                if f.tell()!=offset:raise AndroidError("Partial changed")
                try:f.write(data);f.flush();os.fsync(f.fileno())
                except BaseException:
                    f.truncate(offset);raise
            offset+=n
            if progress:progress(offset,meta["size"])
        receipt=inspector(part,package)
        if receipt["package"]!=package or (version_code is not None and receipt["version_code"]!=version_code):raise AndroidError("APK package or version mismatch")
        if receipt["bytes"]!=meta["size"] or not re.fullmatch(r"[a-f0-9]{64}",receipt["sha256"]) or receipt["sha256"]!=file_hash(part):
            raise AndroidError("APK verification mismatch")
        receipt.update(source=address,etag=meta["etag"],approved=False,publisher_pin_verified=False,redistribution_authorized=False)
        dest=folder/(str(receipt["version_code"])+"-"+receipt["sha256"]+".apk")
        if dest.exists():
            regular(dest)
            if file_hash(dest)!=receipt["sha256"]:raise AndroidError("Stored APK mismatch")
        else:os.link(part,dest)
        atomic_text(dest.with_suffix(".json"),json.dumps(receipt,ensure_ascii=False,indent=2))
        part.unlink()
        return dest,receipt
    finally:lock.unlink()

def main():
    p=argparse.ArgumentParser(description="Official APK intake, no installation or commercial approval")
    p.add_argument("source",choices=SOURCES)
    p.add_argument("--confirmed",action="store_true")
    args=p.parse_args()
    try:
        path,receipt=intake(args.source,config_dir()/"apk-intake",confirmed=args.confirmed,progress=lambda n,t:print(f"{n}/{t}",flush=True))
        print(json.dumps(receipt,ensure_ascii=False,indent=2))
    except (AndroidError,OSError,ValueError,http.client.HTTPException) as exc:
        # HTTP exceptions may contain temporary CDN tokens. Never log URLs or headers.
        print("APK intake incomplete or rejected; retry explicitly. "+(str(exc) if isinstance(exc,AndroidError) else type(exc).__name__))
        return 1
    return 0

if __name__=="__main__":raise SystemExit(main())

"""Bounded intake from F-Droid's documented public API. Not a signed-index verifier."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import urllib.request
from .apk_intake import receive,private_dir,inspect,regular
from .station_config import config_dir
from .android import AndroidError,file_hash

BASE="https://f-droid.org"
PACKAGES=(
    "org.kde.kdeconnect_tp","me.zhanghai.android.files","net.gsantner.markor",
    "de.dennisguse.opentracks","eu.faircode.email","de.danoeh.antennapod",
    "org.fossify.calendar","org.fossify.contacts","org.fossify.filemanager",
    "org.fossify.gallery","net.sourceforge.opencamera","com.beemdevelopment.aegis",
    "org.videolan.vlc","org.mozilla.fennec_fdroid","app.organicmaps",
    "org.fossify.musicplayer","org.fossify.notes","org.fossify.clock",
    "com.termux","org.schabi.newpipe","com.fsck.k9","org.tasks",
    "org.localsend.localsend_app","org.fdroid.basic","org.wikipedia",
    "org.fossify.phone","org.fossify.messages","org.fossify.voicerecorder",
    "org.fossify.keyboard",
    "com.github.libretube","com.aurora.store","org.fossify.paint","org.fossify.camera",
    "com.github.ashutoshgngwr.noice","com.ichi2.anki","org.sufficientlysecure.keychain",
    "com.artifex.mupdf.viewer.app","org.connectbot","org.jitsi.meet","im.vector.app",
    "org.briarproject.briar.android",
)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise AndroidError("Unexpected F-Droid redirect")

def fixed_request(address,method="GET",headers=None):
    # Callers construct exact URLs from the fixed registry and a validated integer.
    req=urllib.request.Request(address,method=method,headers={"Accept-Encoding":"identity",**(headers or {})})
    r=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open(req,timeout=20)
    if r.geturl()!=address:
        r.close();raise AndroidError("Unexpected F-Droid destination")
    return r

def version(package,request=fixed_request):
    if package not in PACKAGES:raise AndroidError("Unknown reviewed package")
    with request(BASE+"/api/v1/packages/"+package) as r:
        raw=r.read(1024*1024+1)
        if len(raw)>1024*1024:raise AndroidError("Package metadata too large")
        data=json.loads(raw)
    if not isinstance(data,dict) or data.get("packageName")!=package:raise AndroidError("Package metadata mismatch")
    v=data.get("suggestedVersionCode")
    if type(v) is not int or not 0<v<=2**63-1 or not isinstance(data.get("packages"),list) or not any(isinstance(row,dict) and type(row.get("versionCode")) is int and row["versionCode"]==v for row in data["packages"]):
        raise AndroidError("Invalid suggested version")
    return v

def one(package,root,*,request=fixed_request,receiver=receive):
    v=version(package,request)
    address=f"{BASE}/repo/{package}_{v}.apk"
    def fetch(source,method="GET",headers=None):return request(address,method,headers)
    return receiver("fdroid-"+package,root,address,package,fetch=fetch,version_code=v)

def batch(root,*,confirmed=False,packages=PACKAGES,workers=4,loader=one):
    packages=tuple(packages)
    if confirmed is not True or type(workers) is not int or not 1<=workers<=4 or not packages or len(set(packages))!=len(packages) or any(p not in PACKAGES for p in packages):
        raise AndroidError("Explicit bounded F-Droid batch confirmation required")
    root=private_dir(Path(root).absolute())
    if shutil.disk_usage(root).free<len(packages)*256*1024**2+64*1024**2:raise AndroidError("Insufficient intake storage")
    def work(package):
        try:
            _,r=loader(package,root)
            return {"package":package,"status":"downloaded_verified",**{k:r[k] for k in ("version_code","version_name","min_sdk","sha256","bytes")},"approved":False,"publisher_pin_verified":False}
        except Exception as exc:
            return {"package":package,"status":"not_verified","error_type":type(exc).__name__,"approved":False}
    with ThreadPoolExecutor(max_workers=workers) as pool:rows=list(pool.map(work,packages))
    return {"schema":1,"source":"F-Droid public per-app API (not signed index)","requested":len(rows),"verified":sum(r["status"]=="downloaded_verified" for r in rows),"results":rows}

def main():
    p=argparse.ArgumentParser();p.add_argument("--confirmed",action="store_true")
    p.add_argument("--package",action="append",choices=PACKAGES,help="Select reviewed packages; repeat for a batch")
    a=p.parse_args()
    result=batch(config_dir()/"apk-intake",confirmed=a.confirmed,packages=a.package or PACKAGES)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return int(result["requested"]!=result["verified"])
if __name__=="__main__":raise SystemExit(main())

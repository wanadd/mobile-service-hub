"""Read-only release lab preflight and guided exact-app observation.
Never invokes an installer or writes to a phone. No automatic release approval.
"""
import argparse
from dataclasses import asdict
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import platform
import shutil
import sys
from .connection import APPLE,probe
from .ios import IOS,PRODUCT,VERSION as IOS_VERSION
from .ios_install import load_packages,inventory
from .app_catalog import load_catalog,CATALOG_PATH
from .ios_dispatch import CONFIGURATOR
from .release import VERSION
from .ipa import IPAError

TOOLS=("adb","apksigner","apkanalyzer","scrcpy","idevice_id","ideviceinfo",
       "ideviceinstaller","idevicebackup2","ffmpeg","ffprobe","cfgutil")
KNOWN={"ready","waiting","multiple","missing_tools","trust","authorize","offline","error"}

def readiness(*,checker=probe,finder=shutil.which,ios_catalog=load_packages,
              android_catalog=lambda:load_catalog(CATALOG_PATH),configurator=CONFIGURATOR):
    devices={}
    for name,brand in (("ios",APPLE),("android","Samsung")):
        try:
            status=checker(brand).code
            devices[name]=status if status in KNOWN else "error"
        except Exception: devices[name]="error"
    catalogs={}
    for name,loader in (("ios",ios_catalog),("android",android_catalog)):
        try:catalogs[name]={"status":"valid","entries":len(loader())}
        except Exception:catalogs[name]={"status":"invalid","entries":None}
    return {"schema":1,"version":VERSION,"checked_at":datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "host":{"platform":sys.platform,"architecture":platform.machine()},
            "devices":devices,"tools":{n:bool(finder(n)) for n in TOOLS},
            "configurator_present":configurator.is_dir(),"catalogs":catalogs,
            "installer_backend":"hub_adhoc_libimobiledevice",
            "adhoc_policy_configured":bool(os.getenv("MSH_IOS_TEST_POLICY")),
            "install_verified":False,"launch_verified":False,"release_approved":False}

def observe_trial(package,*,owner_confirmed=False,checker=probe,query=inventory,
                  device_factory=IOS,catalog=load_packages,continue_prompt=input,launch_prompt=input):
    if owner_confirmed is not True or package not in catalog():
        raise IPAError("Explicit consent and approved package required")
    initial=checker(APPLE)
    if initial.code!="ready" or not initial.local_id:
        raise IPAError("One trusted USB iPhone required")
    local_id=initial.local_id
    def verify():
        fresh=checker(APPLE)
        if fresh.code!="ready" or fresh.local_id!=local_id:
            raise IPAError("USB target changed or disconnected")
    device=device_factory(local_id)
    verify()
    product=device.key("ProductType",required=True)
    ios=device.key("ProductVersion",required=True)
    if not PRODUCT.fullmatch(product) or not IOS_VERSION.fullmatch(ios):
        raise IPAError("Invalid metadata")
    verify()
    before=query(local_id,package.bundle)
    verify()
    record={"schema":1,"hub_version":VERSION,"bundle":package.bundle,
            "version":package.version,"build":package.build,"method_selected":package.method,
            "product":product,"ios":ios,"baseline":"absent" if before is None else "present",
            "result":"preexisting" if before is not None else "cancelled",
            "launch_report":"not_checked","install_causality_verified":False,
            "release_approved":False,"checked_at":datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if before is not None:return record
    if continue_prompt("Complete only the authorized installation separately. Type CHECK to inspect this exact app: ")!="CHECK":
        return record
    verify()
    if package not in catalog():raise IPAError("Catalog changed")
    if device.key("ProductType",required=True)!=product or device.key("ProductVersion",required=True)!=ios:
        raise IPAError("Device software changed")
    verify()
    after=query(local_id,package.bundle)
    verify()
    if after!=(package.version,package.build):
        record["result"]="absent_after" if after is None else "different_version"
        return record
    record["result"]="exact_version_observed"
    answer=launch_prompt("Owner manually launches app. Type OK, FAILED or SKIP: ")
    verify()
    if query(local_id,package.bundle)!=(package.version,package.build):
        raise IPAError("Exact version no longer present")
    verify()
    record["launch_report"]={"OK":"owner_reported_ok","FAILED":"owner_reported_failed"}.get(answer,"not_checked")
    return record

def publish(report,path):
    p=Path(path).expanduser()
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_NOFOLLOW",0),0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
        f.write("\n")

def main():
    parser=argparse.ArgumentParser(description="Read-only hardware lab checks")
    sub=parser.add_subparsers(dest="action",required=True)
    a=sub.add_parser("readiness");a.add_argument("--report")
    a=sub.add_parser("observe");a.add_argument("bundle");a.add_argument("version");a.add_argument("build")
    a.add_argument("method");a.add_argument("--owner-confirmed",action="store_true");a.add_argument("--report")
    args=parser.parse_args()
    try:
        if args.action=="readiness":
            result=readiness()
        else:
            selected=[p for p in load_packages() if (p.bundle,p.version,p.build,p.method)==(args.bundle,args.version,args.build,args.method)]
            if len(selected)!=1:raise IPAError("Select an exact approved entry")
            result=observe_trial(selected[0],owner_confirmed=args.owner_confirmed)
        if args.report:publish(result,args.report)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0 if args.action=="readiness" or result["result"]=="exact_version_observed" else 1
    except (OSError,ValueError,RuntimeError,EOFError):
        print("Hardware check incomplete; no acceptance granted.",file=sys.stderr)
        return 1

if __name__=="__main__":raise SystemExit(main())

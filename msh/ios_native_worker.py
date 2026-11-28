"""Isolate native installation and repeat full authorization/preflight.

Worker takes a catalog identity, not an arbitrary IPA or remote path.
The normal desktop obtains separate owner and publisher confirmation.
"""
from dataclasses import asdict
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from .ios_install_monitor import read_event,progress_file,staging_record
from .ios_executor import execute,InstallResult
from .ios_install import load_packages
from .ios import IOS,IDENTIFIER
from .connection import APPLE,probe
from .ipa import IPAError

def invoke(package,local_id,*,owner_confirmed=False,authorized_test=False,runner=subprocess.run,progress=None):
    if owner_confirmed is not True or authorized_test is not True or package.method!="adhoc_test":
        raise IPAError("Separate test consent required")
    if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-"):
        raise IPAError("Invalid target")
    args=([sys.executable,"--native-install-worker"] if getattr(sys,"frozen",False) else
          [sys.executable,"-m","msh.ios_native_worker"])
    args += [local_id,package.bundle,package.version,package.build,package.sha256,"--confirmed-test"]
    try:
        with tempfile.TemporaryDirectory(prefix="msh-install-monitor-") as directory:
            path=Path(directory)/"progress.json"
            stop=threading.Event()
            def watch():
                previous=None
                while not stop.wait(.2):
                    d=read_event(path)
                    if d is not None and d!=previous:
                        previous=d
                        try:progress(d["phase"],d["done"],d["total"])
                        except Exception:pass
            thread=None
            if progress:
                args += ["--progress",str(path)]
                thread=threading.Thread(target=watch,daemon=True);thread.start()
            try:r=runner(args,stdin=subprocess.DEVNULL,capture_output=True,timeout=1200,check=False)
            finally:
                stop.set()
                if thread:thread.join()
        if r.returncode or len(r.stdout)>4096:return InstallResult("uncertain",staging_cleanup="retained_or_unknown")
        d=json.loads(r.stdout)
        if not isinstance(d,dict) or set(d) not in ({"status","version","build","launch_verified"},{"status","version","build","launch_verified","staging_cleanup"}) or d["launch_verified"] is not False:
            return InstallResult("uncertain",staging_cleanup="retained_or_unknown")
        cleanup=d.get("staging_cleanup","retained_or_unknown")
        if cleanup not in ("cleaned","retained_or_unknown","not_applicable"):return InstallResult("uncertain",staging_cleanup="retained_or_unknown")
        if d["status"]=="version_observed" and (d["version"],d["build"])==(package.version,package.build):
            return InstallResult("version_observed",d["version"],d["build"],staging_cleanup=cleanup)
        if d["status"]=="preexisting":return InstallResult("preexisting")
        return InstallResult("uncertain",staging_cleanup="retained_or_unknown")
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        return InstallResult("uncertain",staging_cleanup="retained_or_unknown")

def main(args=None):
    args=sys.argv[1:] if args is None else args
    if len(args) not in (6,8) or args[5]!="--confirmed-test":return 1
    if len(args)==8 and args[6]!="--progress":return 1
    local_id,bundle,version,build,digest,_=args[:6]
    try:
        candidates=[p for p in load_packages() if (p.method,p.bundle,p.version,p.build,p.sha256)==("adhoc_test",bundle,version,build,digest)]
        if len(candidates)!=1:raise IPAError("Approved package required")
        def verify():
            s=probe(APPLE)
            if s.code!="ready" or s.local_id!=local_id:raise IPAError("USB target changed")
        verify()
        device=IOS(local_id)
        ios=device.key("ProductVersion",required=True)
        product=device.key("ProductType",required=True)
        report=progress_file(args[7]) if len(args)==8 else None
        result=execute(candidates[0],local_id,ios,product,verify,owner_confirmed=True,authorized_test=True,backend="native",progress=report,journal=staging_record)
        print(json.dumps(asdict(result)))
        return 0
    except Exception:
        print("Native trial not confirmed",file=sys.stderr)
        return 1

if __name__=="__main__":raise SystemExit(main())

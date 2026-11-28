"""Bounded parallel administrator APK intake. Report failures separately."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from .apk_intake import SOURCES,intake,inspect,private_dir,regular
from .station_config import config_dir,atomic_text
from .android import PACKAGE,AndroidError,file_hash

MAX_BATCH=500
MAX_FILE=256*1024**2
MAX_TOTAL=10*1024**3

def existing(source,root):
    folder=root/source
    if not folder.exists():return None
    private_dir(folder)
    files=sorted(folder.glob("*.json"))
    if len(files)>500:raise AndroidError("Review oversized intake inventory")
    candidates=[]
    for p in files:
        regular(p)
        if p.stat().st_size>16384:continue
        r=json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(r,dict) or r.get("source")!=SOURCES[source][0] or r.get("package")!=SOURCES[source][1]:continue
        digest=r.get("sha256","");code=r.get("version_code")
        if not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest) or type(code) is not int or code<=0:continue
        apk=folder/f"{code}-{digest}.apk"
        if p!=apk.with_suffix(".json") or not apk.exists():continue
        regular(apk)
        if 0<apk.stat().st_size<=MAX_FILE and apk.stat().st_size==r.get("bytes") and file_hash(apk)==digest:
            candidates.append((code,apk,r))
    if not candidates:return None
    _,apk,r=max(candidates,key=lambda x:(x[0],x[1].name))
    checked=inspect(apk,SOURCES[source][1])
    if checked["sha256"]!=r["sha256"]:raise AndroidError("Stored APK changed")
    checked.update(source=SOURCES[source][0])
    return apk,checked

def run_batch(sources,root,*,confirmed=False,workers=4,refresh=False,loader=intake,cache=existing):
    if confirmed is not True or type(workers) is not int or not 1<=workers<=4:raise AndroidError("Explicit bounded batch confirmation required")
    keys=tuple(sources)
    if not keys or len(keys)>MAX_BATCH or len(set(keys))!=len(keys) or any(k not in SOURCES for k in keys):raise AndroidError("Unknown or duplicate source")
    root=private_dir(Path(root).absolute())
    def one(key):
        try:
            result=None if refresh else cache(key,root)
            status="cached_verified"
            if result is None:
                result=loader(key,root,confirmed=True);status="downloaded_verified"
            _,r=result
            return {"source":key,"status":status,**{k:r[k] for k in ("package","version_code","version_name","min_sdk","sha256","bytes")},"approved":False}
        except Exception as exc:
            # Do not expose temporary CDN URLs, local paths or tokens.
            return {"source":key,"status":"not_verified","error_type":type(exc).__name__,"approved":False}
    with ThreadPoolExecutor(max_workers=workers) as pool:rows=list(pool.map(one,keys))
    return {"schema":1,"observed_at":dt.datetime.now(dt.timezone.utc).isoformat(),"requested":len(keys),"verified":sum(r["status"]!="not_verified" for r in rows),"results":rows}

def import_batch(manifest,root,*,confirmed=False,workers=4,verifier=inspect):
    """Import operator-supplied APKs from one local folder; not a source of approval."""
    if confirmed is not True or type(workers) is not int or not 1<=workers<=4:raise AndroidError("Explicit local batch confirmation required")
    manifest=Path(manifest).absolute()
    regular(manifest)
    if manifest.resolve(strict=True)!=manifest:raise AndroidError("Unsafe manifest path")
    if manifest.stat().st_size>1024*1024:raise AndroidError("Manifest too large")
    data=json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data,dict) or set(data)!={"schema","apps"} or data["schema"]!=1 or not isinstance(data["apps"],list) or not 1<=len(data["apps"])<=MAX_BATCH:raise AndroidError("Invalid local manifest")
    rows=[];seen=set()
    for row in data["apps"]:
        if not isinstance(row,dict) or set(row)!={"file","package","sha256"}:raise AndroidError("Invalid local row")
        name,pkg,digest=(row[k] for k in ("file","package","sha256"))
        if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}\.apk",name) or not isinstance(pkg,str) or not PACKAGE.fullmatch(pkg) or not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest) or name in seen:raise AndroidError("Invalid or duplicate APK descriptor")
        seen.add(name);rows.append((name,pkg,digest))
    return _import_rows(manifest.parent,rows,root,workers=workers,verifier=verifier)

def import_folder(directory,root,*,confirmed=False,workers=4,verifier=inspect):
    """One explicit directory, no recursive traversal, no expected publisher claim."""
    if confirmed is not True or type(workers) is not int or not 1<=workers<=4:raise AndroidError("Explicit local batch confirmation required")
    directory=Path(directory).absolute()
    if directory.is_symlink() or not directory.is_dir() or directory.resolve()!=directory:raise AndroidError("Unsafe intake source folder")
    rows=[]
    for p in directory.iterdir():
        if p.suffix.casefold()!=".apk":continue
        if p.is_symlink() or not p.is_file():raise AndroidError("Unsafe APK in source folder")
        if not re.fullmatch(r"[A-Za-z0-9_. -]{1,180}\.apk",p.name,re.IGNORECASE):raise AndroidError("Unsupported APK filename")
        rows.append((p.name,None,None))
        if len(rows)>MAX_BATCH:raise AndroidError("Batch exceeds 500 APKs")
    if not rows:raise AndroidError("No APK files found")
    rows.sort(key=lambda row:row[0].casefold())
    return _import_rows(directory,rows,root,workers=workers,verifier=verifier)

def _import_rows(directory,rows,root,*,workers,verifier):
    root=private_dir(Path(root).absolute());folder=private_dir(root/"local")
    if directory==folder or directory.is_relative_to(root):raise AndroidError("Choose a source outside intake archive")
    total=0
    for name,_,_ in rows:
        p=directory/name
        if p.is_file() and not p.is_symlink():total+=min(p.stat().st_size,MAX_FILE)
    if total>MAX_TOTAL or shutil.disk_usage(root).free<total+64*1024**2:raise AndroidError("Batch storage budget exceeded")
    def one(row):
        name,pkg,digest=row
        try:
            p=directory/name;regular(p)
            if not 0<p.stat().st_size<=MAX_FILE:raise AndroidError("Invalid APK size")
            with tempfile.TemporaryDirectory(prefix=".intake-",dir=folder) as tmp:
                staged=Path(tmp)/"package.apk"
                count=0
                with p.open("rb") as src,staged.open("xb") as out:
                    while chunk:=src.read(1024**2):
                        count+=len(chunk)
                        if count>MAX_FILE:raise AndroidError("APK exceeds intake limit")
                        out.write(chunk)
                actual=file_hash(staged)
                if not 0<staged.stat().st_size<=MAX_FILE or (digest is not None and actual!=digest):raise AndroidError("APK hash mismatch")
                r=verifier(staged,pkg)
                if not PACKAGE.fullmatch(r["package"]) or len(r["package"])>200 or (pkg is not None and r["package"]!=pkg) or r["sha256"]!=actual or type(r["version_code"]) is not int or not 0<r["version_code"]<=2**63-1:raise AndroidError("APK metadata mismatch")
                pkg=r["package"];digest=actual
                dest=folder/f"{pkg}-{r['version_code']}-{digest}.apk"
                try:os.link(staged,dest)
                except FileExistsError:
                    regular(dest)
                    if file_hash(dest)!=digest:raise AndroidError("Archive conflict")
                r.update(source="operator_supplied",approved=False,publisher_pin_verified=False,redistribution_authorized=False)
                atomic_text(dest.with_suffix(".json"),json.dumps(r,ensure_ascii=False,indent=2))
                return {"package":pkg,"status":"imported_verified","sha256":digest,"version_code":r["version_code"],"approved":False}
        except Exception as exc:return {"package":pkg,"status":"not_verified","error_type":type(exc).__name__,"approved":False}
    with ThreadPoolExecutor(max_workers=workers) as pool:results=list(pool.map(one,rows))
    return {"schema":1,"requested":len(rows),"verified":sum(r["status"]=="imported_verified" for r in results),"results":results}

def main():
    p=argparse.ArgumentParser();p.add_argument("sources",nargs="*");p.add_argument("--all",action="store_true");mode=p.add_mutually_exclusive_group();mode.add_argument("--manifest",type=Path);mode.add_argument("--folder",type=Path);p.add_argument("--confirmed",action="store_true");p.add_argument("--refresh",action="store_true");p.add_argument("--workers",type=int,default=4);a=p.parse_args()
    root=config_dir()/"apk-intake"
    if a.manifest or a.folder:
        if a.all or a.sources or a.refresh:p.error("Select one mode")
        result=(import_batch(a.manifest,root,confirmed=a.confirmed,workers=a.workers) if a.manifest else import_folder(a.folder,root,confirmed=a.confirmed,workers=a.workers))
    else:result=run_batch(tuple(SOURCES) if a.all else a.sources,root,confirmed=a.confirmed,workers=a.workers,refresh=a.refresh)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return int(result["verified"]!=result["requested"])
if __name__=="__main__":raise SystemExit(main())

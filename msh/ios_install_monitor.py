"""Bounded, sanitized install progress and local staging recovery records."""
from pathlib import Path
import json
import re
import hashlib
import time
import os
from datetime import datetime,timezone
from .station_config import config_dir,atomic_text
from .ipa import IPAError,MAX_ARCHIVE

PHASES={"preflight","upload","readback","install","inventory","cleanup","finished","uncertain"}
STAGING=re.compile(r"PublicStaging/msh-[a-f0-9]{32}")

def event(phase,done=0,total=0):
    if phase not in PHASES or type(done) is not int or type(total) is not int or not 0<=done<=total<=MAX_ARCHIVE:
        raise IPAError("Invalid progress")
    if phase not in ("upload","readback") and (done or total):raise IPAError("Unexpected byte count")
    return {"phase":phase,"done":done,"total":total}

def read_event(path):
    p=Path(path)
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size>1024:return None
        d=json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d,dict) or set(d)!={"phase","done","total"}:return None
        return event(**d)
    except (ValueError,OSError,TypeError):return None

def progress_file(path):
    p=Path(path)
    last=[None,0.]
    def report(phase,done=0,total=0):
        t=time.monotonic()
        if phase==last[0] and done!=total and t-last[1]<.25:return
        atomic_text(p,json.dumps(event(phase,done,total)))
        last[:]=[phase,t]
    return report

def staging_record(remote,local_id,digest,state,*,directory=None):
    if not isinstance(remote,str) or not STAGING.fullmatch(remote) or not re.fullmatch(r"[a-f0-9]{64}",digest) or state not in ("planned","created","verified_upload","install_requested","install_returned","cleaned","retained"):
        raise IPAError("Invalid staging record")
    root=Path(directory or config_dir()/"ios-staging")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink():raise IPAError("Unsafe staging journal")
    p=root/(remote.split("/")[-1]+".json")
    data={"schema":1,"remote":remote,"target_fingerprint":hashlib.sha256(("msh-local-staging:"+local_id).encode()).hexdigest(),
          "sha256":digest,"state":state,"at":datetime.now(timezone.utc).isoformat(timespec="seconds")}
    atomic_text(p,json.dumps(data))
    with p.open("rb") as stream:os.fsync(stream.fileno())
    if os.name=="posix":
        fd=os.open(root,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
        try:os.fsync(fd)
        finally:os.close(fd)
    return p

def pending_staging(local_id,*,directory=None):
    """Read local records for this target only. No device access or deletion."""
    root=Path(directory or config_dir()/"ios-staging")
    if not root.exists():return ()
    if root.is_symlink() or not root.is_dir():raise IPAError("Unsafe staging journal")
    target=hashlib.sha256(("msh-local-staging:"+local_id).encode()).hexdigest()
    records=[]
    for i,p in enumerate(root.iterdir()):
        if i>=5000:raise IPAError("Staging journal limit")
        if p.is_symlink() or not p.is_file() or p.suffix!=".json" or p.stat().st_size>4096:continue
        try:d=json.loads(p.read_text(encoding="utf-8"))
        except (ValueError,OSError):continue
        if not isinstance(d,dict) or d.get("target_fingerprint")!=target or d.get("state") not in ("planned","created","verified_upload","install_requested","install_returned","retained"):
            continue
        remote=d.get("remote")
        if not isinstance(remote,str) or not STAGING.fullmatch(remote) or p.stem!=remote.split("/")[-1]:continue
        at=d.get("at")
        if not isinstance(at,str) or len(at)>64 or not at.isprintable():continue
        records.append((remote,d["state"],at))
    return tuple(sorted(records,key=lambda r:r[2],reverse=True)[:200])

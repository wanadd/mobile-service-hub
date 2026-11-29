"""Station catalog synchronization and verified downloads. No installation."""
from pathlib import Path
import base64
import hashlib
import os
import shutil
import tempfile
import time
import stat
import urllib.error
import json
import re
from .distribution import CHUNK,MAX_SIZE,ID,HASH,STATES
from .android import PACKAGE
from .ipa import BUNDLE
from .core import Denied
from .package_manifest import configured_pin,verify as verify_manifest

def validate(doc):
    if not isinstance(doc,dict) or set(doc)!={"schema","releases"} or doc["schema"]!=1 or not isinstance(doc["releases"],list) or len(doc["releases"])>500:
        raise ValueError("Invalid catalog")
    seen=set();result=[]
    for row in doc["releases"]:
        if not isinstance(row,dict) or set(row)!={"id","app","name","platform","version","build","method","sha256","size"}:raise ValueError("Invalid version")
        for key in set(row)-{"size"}:
            if not isinstance(row[key],str) or not row[key] or len(row[key])>300 or not row[key].isprintable():raise ValueError("Invalid version")
        if row["id"] in seen or not ID.fullmatch(row["id"]) or not HASH.fullmatch(row["sha256"]) or type(row["size"]) is not int or not 0<row["size"]<=MAX_SIZE:raise ValueError("Invalid version")
        if (row["platform"],row["method"]) not in (("android","apk"),("ios","adhoc_test")) or not (PACKAGE if row["platform"]=="android" else BUNDLE).fullmatch(row["app"]):raise ValueError("Invalid method")
        seen.add(row["id"]);result.append(dict(row))
    return tuple(result)

def sync(client):
    return validate(client.req("/v2/packages/catalog"))

def newest_android_ids(rows):
    """Advisory: highest numeric build among currently granted Android releases.

    Conflicting top builds and groups with invalid build values are not labelled.
    This is neither device compatibility nor an update/install recommendation.
    """
    groups={}
    for row in rows:
        if row["platform"]=="android":groups.setdefault(row["app"],[]).append(row)
    result=set()
    for group in groups.values():
        if any(not re.fullmatch(r"[0-9]{1,19}",r["build"]) or not 0<int(r["build"])<=2**63-1 for r in group):continue
        highest=max(int(r["build"]) for r in group)
        candidates=[r for r in group if int(r["build"])==highest]
        if len(candidates)==1:result.add(candidates[0]["id"])
    return frozenset(result)

def check_manifest(client,selected,pin):
    if pin is not None:
        verify_manifest(client.req("/v2/packages/manifest",{"release":selected["id"]}),selected,pin)

def download(client,selected,directory,*,owner_confirmed=False,progress=None,pin=None):
    if owner_confirmed is not True:raise Denied("Download confirmation required")
    if selected not in sync(client):raise Denied("Catalog changed")
    pin=configured_pin() if pin is None else pin
    check_manifest(client,selected,pin)
    root=Path(directory).expanduser().resolve(strict=True)
    size=selected["size"];digest=selected["sha256"]
    if not root.is_dir() or shutil.disk_usage(root).free<size+64*1024**2:raise ValueError("Insufficient disk space")
    dest=root/(digest+(".ipa" if selected["platform"]=="ios" else ".apk"))
    if dest.exists() or dest.is_symlink():raise FileExistsError("Choose new destination")
    deadline=time.monotonic()+1800
    with tempfile.TemporaryDirectory(prefix=".msh-download-",dir=root) as tmp:
        stage=Path(tmp)/"package"
        h=hashlib.sha256();offset=0
        with stage.open("xb") as out:
            while offset<size:
                if time.monotonic()>deadline:raise TimeoutError("Download timeout")
                r=client.req("/v2/packages/download",{"release":selected["id"],"offset":offset})
                if not isinstance(r,dict) or set(r)!={"release","offset","data"} or r["release"]!=selected["id"] or type(r["offset"]) is not int or r["offset"]!=offset or not isinstance(r["data"],str) or len(r["data"])>4*((CHUNK+2)//3):raise ValueError("Invalid chunk")
                chunk=base64.b64decode(r["data"],validate=True)
                if len(chunk)!=min(CHUNK,size-offset):raise ValueError("Invalid chunk size")
                out.write(chunk);h.update(chunk);offset+=len(chunk)
                if progress:progress(offset,size)
            out.flush();os.fsync(out.fileno())
        if h.hexdigest()!=digest:raise ValueError("SHA-256 mismatch")
        if selected not in sync(client):raise Denied("Access changed")
        check_manifest(client,selected,pin)
        stage.chmod(0o600);os.link(stage,dest)
    return dest

def report(client,selected,observation,*,owner_confirmed=False):
    if owner_confirmed is not True or selected not in sync(client):raise Denied("Consent and current grant required")
    if selected["platform"]!="ios" or selected["method"]!=observation.method or (selected["app"],selected["version"],selected["build"])!=(observation.bundle,observation.version,observation.build) or observation.status not in STATES:
        raise ValueError("Observation does not match selected version")
    return client.req("/v2/packages/observe",{"release":selected["id"],"product":observation.product,"ios":observation.ios,"status":observation.status,"consent":True})

def resume_download(client,selected,directory,*,scope,owner_confirmed=False,progress=None,pin=None):
    """Resume only an interrupted transfer after fresh access/signature checks.
    Private prefix is untrusted until the whole file passes SHA-256.
    A crash may leave a lock; it requires operator reconciliation.
    """
    if owner_confirmed is not True or not isinstance(scope,str) or not 1<=len(scope)<=300:
        raise Denied("Download confirmation and local scope required")
    if selected not in sync(client):raise Denied("Catalog changed")
    pin=configured_pin() if pin is None else pin
    check_manifest(client,selected,pin)
    root=Path(directory).expanduser().resolve(strict=True)
    if not root.is_dir():raise ValueError("Destination required")
    size=selected["size"];digest=selected["sha256"]
    suffix=".ipa" if selected["platform"]=="ios" else ".apk"
    dest=root/(digest+suffix)
    if dest.exists() or dest.is_symlink():raise FileExistsError("Choose new destination")
    # No session secret in file names, and no cross-seller prefix reuse.
    identity=hashlib.sha256(json.dumps([client.url,scope,selected["id"],digest,size],separators=(",",":")).encode()).hexdigest()
    folder=root/(".msh-resume-"+identity)
    folder.mkdir(mode=0o700,exist_ok=True)
    if folder.is_symlink() or not folder.is_dir() or (os.name=="posix" and folder.stat().st_mode&0o077):
        raise ValueError("Unsafe resume directory")
    lock=folder/"lock"
    lock.mkdir(mode=0o700)
    stage=folder/"prefix"
    retain=False
    try:
        fd=os.open(stage,os.O_RDWR|os.O_CREAT|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0),0o600)
        with os.fdopen(fd,"r+b") as out:
            info=os.fstat(out.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or (os.name=="posix" and info.st_mode&0o077):
                raise ValueError("Unsafe partial file")
            offset=info.st_size
            if not 0<=offset<=size or offset!=size and offset%CHUNK:raise ValueError("Invalid resume boundary")
            if shutil.disk_usage(root).free<size-offset+64*1024**2:raise ValueError("Insufficient disk space")
            h=hashlib.sha256();out.seek(0);remaining=offset
            while remaining:
                data=out.read(min(remaining,1024**2))
                if not data:raise ValueError("Truncated prefix")
                h.update(data);remaining-=len(data)
            out.seek(offset)
            if progress:progress(offset,size)
            deadline=time.monotonic()+1800
            while offset<size:
                if time.monotonic()>deadline:
                    retain=True;raise TimeoutError("Download timeout")
                try:
                    r=client.req("/v2/packages/download",{"release":selected["id"],"offset":offset})
                except urllib.error.HTTPError as exc:
                    retain=exc.code in (429,502,503,504)
                    raise
                except (urllib.error.URLError,TimeoutError,ConnectionError):
                    retain=True;raise
                if not isinstance(r,dict) or set(r)!={"release","offset","data"} or r["release"]!=selected["id"] or type(r["offset"]) is not int or r["offset"]!=offset or not isinstance(r["data"],str) or len(r["data"])>4*((CHUNK+2)//3):
                    raise ValueError("Invalid chunk")
                chunk=base64.b64decode(r["data"],validate=True)
                if len(chunk)!=min(CHUNK,size-offset):raise ValueError("Invalid chunk size")
                out.write(chunk);out.flush();os.fsync(out.fileno())
                h.update(chunk);offset+=len(chunk)
                if progress:progress(offset,size)
            if h.hexdigest()!=digest:raise ValueError("SHA-256 mismatch")
        if selected not in sync(client):raise Denied("Access changed")
        check_manifest(client,selected,pin)
        stage.chmod(0o600);os.link(stage,dest)
        return dest
    finally:
        if not retain and not stage.is_symlink() and stage.is_file():stage.unlink()
        lock.rmdir()
        if not retain:
            try:folder.rmdir()
            except OSError:pass

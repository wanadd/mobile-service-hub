"""Signed release metadata and verified installer staging. Never executes downloads."""
import base64
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import shutil
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from .client import NoRedirect

VERSION="0.9.0"
MAX_MANIFEST=32768
MAX_INSTALLER=1024**3
VERSION_RE=re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
TARGET="windows-x64"

class ReleaseError(ValueError):
    pass

def version(value):
    if not isinstance(value,str) or not VERSION_RE.fullmatch(value):
        raise ReleaseError("Invalid release version")
    return tuple(map(int,value.split(".")))

def url(value):
    if not isinstance(value,str) or len(value)>2048 or any(ord(c)<=32 or c=="\\" for c in value):
        raise ReleaseError("Invalid HTTPS URL")
    p=urlsplit(value)
    if p.scheme!="https" or not p.hostname or p.username is not None or p.password is not None or p.fragment or p.query or not p.path.startswith("/") or p.path=="/":
        raise ReleaseError("Invalid HTTPS URL")
    return p.hostname.lower(),p.port or 443

def unique(pairs):
    d={}
    for k,v in pairs:
        if k in d: raise ReleaseError("Duplicate JSON key")
        d[k]=v
    return d

def decode(raw):
    try:
        return json.loads(raw.decode("utf-8"),object_pairs_hook=unique,parse_constant=lambda x: (_ for _ in ()).throw(ReleaseError("Invalid number")))
    except (UnicodeError,ValueError,TypeError) as exc:
        raise ReleaseError("Invalid release JSON") from exc

def canonical(data):
    return json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")

@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str
    expires: str
    target: str

def verify_manifest(raw,public_key,manifest_url,*,current=VERSION,minimum=None,now=None):
    if not isinstance(raw,bytes) or len(raw)>MAX_MANIFEST or not isinstance(public_key,bytes) or len(public_key)!=32:
        raise ReleaseError("Missing or invalid release trust key")
    envelope=decode(raw)
    if not isinstance(envelope,dict) or set(envelope)!={"manifest","signature"}:
        raise ReleaseError("Invalid envelope")
    m=envelope["manifest"]
    if not isinstance(m,dict) or set(m)!={"schema","version","target","url","size","sha256","expires"}:
        raise ReleaseError("Invalid manifest")
    try:
        signature=base64.b64decode(envelope["signature"],validate=True)
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature,canonical(m))
    except (InvalidSignature,ValueError,TypeError) as exc:
        raise ReleaseError("Invalid release signature") from exc
    if type(m["schema"]) is not int or m["schema"]!=1 or m["target"]!=TARGET:
        raise ReleaseError("Wrong release target")
    if type(m["size"]) is not int or not 1<=m["size"]<=MAX_INSTALLER or not isinstance(m["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",m["sha256"]):
        raise ReleaseError("Invalid release file")
    if url(m["url"])!=url(manifest_url):
        raise ReleaseError("Release origin mismatch")
    try:
        expires=dt.datetime.strptime(m["expires"],"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (ValueError,TypeError) as exc:
        raise ReleaseError("Invalid expiry") from exc
    now=now or dt.datetime.now(dt.timezone.utc)
    if not now<expires<=now+dt.timedelta(days=90):
        raise ReleaseError("Expired or excessive release validity")
    v=version(m["version"]);installed=version(current)
    if v<installed or (minimum is not None and v<version(minimum)):
        raise ReleaseError("Release rollback rejected")
    return Release(m["version"],m["url"],m["size"],m["sha256"],m["expires"],m["target"])

def fetch(address):
    url(address)
    req=urllib.request.Request(address,headers={"Accept-Encoding":"identity","User-Agent":"MobileServiceHub-Updater"})
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open(req,timeout=20)

def check(address,public_key,*,current=VERSION,minimum=None,opener=fetch):
    url(address)
    with opener(address) as stream:
        raw=stream.read(MAX_MANIFEST+1)
    return verify_manifest(raw,public_key,address,current=current,minimum=minimum)

def stage(release,directory,*,owner_confirmed=False,opener=fetch,verify_file=None):
    if owner_confirmed is not True:
        raise ReleaseError("Download confirmation required")
    if release.target!=TARGET or type(release.size) is not int or not 1<=release.size<=MAX_INSTALLER or not re.fullmatch(r"[a-f0-9]{64}",release.sha256):
        raise ReleaseError("Invalid release")
    if version(release.version)<=version(VERSION):
        raise ReleaseError("Not a newer release")
    url(release.url)
    expires=dt.datetime.strptime(release.expires,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    if dt.datetime.now(dt.timezone.utc)>=expires:
        raise ReleaseError("Release expired")
    root=Path(directory).expanduser().resolve(strict=True)
    if not root.is_dir(): raise ReleaseError("Invalid destination")
    if shutil.disk_usage(root).free<release.size+64*1024**2:raise ReleaseError("Insufficient disk space")
    dest=root/f"MobileServiceHub-{release.version}-x64.exe"
    digest=hashlib.sha256();count=0
    deadline=time.monotonic()+1800
    with tempfile.TemporaryDirectory(prefix=".msh-update-",dir=root) as tmp:
        temp=Path(tmp)/"download.exe"
        with opener(release.url) as response,temp.open("xb") as out:
            while chunk:=response.read(1024*1024):
                if time.monotonic()>deadline:
                    raise ReleaseError("Download timeout")
                count+=len(chunk)
                if count>release.size: raise ReleaseError("Download too large")
                digest.update(chunk);out.write(chunk)
            out.flush();os.fsync(out.fileno())
        if count!=release.size or digest.hexdigest()!=release.sha256:
            raise ReleaseError("Installer integrity mismatch")
        if verify_file is not None and verify_file(temp) is not True:raise ReleaseError("Installer publisher not verified")
        if dt.datetime.now(dt.timezone.utc)>=expires:raise ReleaseError("Release expired")
        # Verify again after the external signature reader.
        with temp.open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=release.sha256:raise ReleaseError("Installer changed")
        temp.chmod(0o600)
        os.link(temp,dest)
    return dest

def stage_verified(release,directory,*,manifest_url,public_key,signer_pin,owner_confirmed=False,
                   checker=check,stager=stage,signature=None):
    """Desktop update gate: obtain fresh signed metadata, then verify PE signer."""
    if owner_confirmed is not True:raise ReleaseError("Download confirmation required")
    if checker(manifest_url,public_key,minimum=release.version)!=release:raise ReleaseError("Release changed")
    if signature is None:
        from .windows_signature import verify as signature
    return stager(release,directory,owner_confirmed=True,verify_file=lambda path:signature(path,signer_pin))

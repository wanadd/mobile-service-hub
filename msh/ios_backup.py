"""Encrypted-only local iOS backup pilot. No password handling or restore."""
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import tempfile
import time

from .ios import IDENTIFIER, PRODUCT, VERSION, boolean, integer, DISK

DOMAIN = "com.apple.mobile.backup"
PREFIX = "MobileServiceHub-backup-"
INDEX = "msh-integrity.json"
MAX_FILES = 500000
MAX_INDEX = 128 * 1024**2
RESERVE = 512 * 1024**2


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class BackupReport:
    root: str
    status: str
    files: int = 0
    size: int = 0
    model: str = ""
    version: str = ""
    seconds: int = 0


def encryption(device):
    return boolean(device.key("WillEncrypt", DOMAIN))


def safe_plist(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size>16*1024**2:
        raise BackupError("Backup metadata missing")
    value=plistlib.loads(path.read_bytes())
    if not isinstance(value,dict):
        raise BackupError("Invalid backup metadata")
    return value


def metadata(root, local_id=None):
    dirs=[p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
    if len(dirs)!=1 or not IDENTIFIER.fullmatch(dirs[0].name):
        raise BackupError("Unexpected backup directory")
    d=dirs[0]
    if local_id is not None and d.name.casefold()!=local_id.casefold():
        raise BackupError("Backup device mismatch")
    manifest=safe_plist(d/"Manifest.plist")
    status=safe_plist(d/"Status.plist")
    info=safe_plist(d/"Info.plist")
    db=d/"Manifest.db"
    if manifest.get("IsEncrypted") is not True:
        raise BackupError("Backup encryption not confirmed")
    if status.get("SnapshotState")!="finished" or db.is_symlink() or not db.is_file() or db.stat().st_size==0:
        raise BackupError("Backup incomplete")
    model=info.get("Product Type")
    version=info.get("Product Version")
    if not isinstance(model,str) or not PRODUCT.fullmatch(model) or not isinstance(version,str) or not VERSION.fullmatch(version):
        raise BackupError("Invalid device metadata")
    return model,version


def snapshot(root, cancel=None):
    """Local file-byte baseline. Does not decrypt or validate restorable contents."""
    result={}
    total=0
    stack=[root]
    directories=0
    while stack:
        directory=stack.pop()
        directories+=1
        if directories>MAX_FILES or directory.is_symlink():
            raise BackupError("Unsupported backup tree")
        for p in sorted(directory.iterdir()):
            if cancel is not None and cancel.is_set():
                raise BackupError("Cancelled")
            if p==root/INDEX:
                continue
            mode=p.lstat().st_mode
            if stat.S_ISDIR(mode):
                stack.append(p)
                continue
            if not stat.S_ISREG(mode) or len(result)>=MAX_FILES:
                raise BackupError("Unsupported backup tree")
            flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
            with os.fdopen(os.open(p,flags),"rb") as f:
                before=os.fstat(f.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise BackupError("Unsupported backup tree")
                digest=hashlib.sha256()
                count=0
                while chunk:=f.read(1024**2):
                    if cancel is not None and cancel.is_set():
                        raise BackupError("Cancelled")
                    count+=len(chunk)
                    digest.update(chunk)
                after=os.fstat(f.fileno())
                if (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns) or count!=before.st_size:
                    raise BackupError("Backup changed during verification")
            result[p.relative_to(root).as_posix()]=[count,digest.hexdigest()]
            total+=count
    return result,total


def write_index(root, files):
    data=json.dumps({"schema":1,"files":files},separators=(",",":"),ensure_ascii=True).encode()
    if len(data)>MAX_INDEX:
        raise BackupError("Integrity index too large")
    path=root/INDEX
    with path.open("xb") as f:
        os.chmod(path,0o600)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def check_local(root, *, owner_confirmed=False, cancel=None, local_id=None):
    if owner_confirmed is not True:
        raise BackupError("Owner consent required")
    root=Path(root).expanduser()
    if root.is_symlink() or not root.is_dir() or not root.name.startswith(PREFIX):
        raise BackupError("Choose a Hub backup folder")
    model,version=metadata(root,local_id)
    path=root/INDEX
    if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_INDEX:
        raise BackupError("Integrity baseline unavailable")
    doc=json.loads(path.read_text(encoding="utf-8"))
    current,size=snapshot(root,cancel)
    ok=isinstance(doc,dict) and doc.get("schema")==1 and doc.get("files")==current
    return BackupReport(str(root),"integrity_ok" if ok else "integrity_mismatch",len(current),size,model,version)


def catalog(directory, local_id, *, owner_confirmed=False):
    if owner_confirmed is not True:
        raise BackupError("Owner consent required")
    if not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-"):
        raise BackupError("Invalid device")
    parent=Path(directory).expanduser().resolve(strict=True)
    candidates=[]
    for p in parent.iterdir():
        if p.name.startswith(PREFIX) and not p.is_symlink() and p.is_dir():
            candidates.append(p)
            if len(candidates)>1000:
                raise BackupError("Backup catalog limit")
    result=[]
    for p in sorted(candidates):
        # Do not parse metadata for unrelated devices.
        targets=[d for d in p.iterdir() if d.name.casefold()==local_id.casefold() and not d.is_symlink() and d.is_dir()]
        if len(targets)!=1:
            continue
        try:
            model,version=metadata(p,local_id)
            index=p/INDEX
            state="baseline_present" if not index.is_symlink() and index.is_file() else "no_baseline"
            result.append(BackupReport(str(p),state,model=model,version=version))
        except (BackupError,OSError,ValueError):
            result.append(BackupReport(str(p),"incomplete"))
    return tuple(result)


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def create(device, directory, job, verify, *, owner_confirmed=False, spawn=subprocess.Popen):
    if owner_confirmed is not True:
        raise BackupError("Owner consent required")
    if not IDENTIFIER.fullmatch(device.local_id) or device.local_id.startswith("-"):
        raise BackupError("Invalid device")
    verify()
    if encryption(device) is not True:
        raise BackupError("Encryption not confirmed")
    total=integer(device.key("TotalDataCapacity",DISK),2**63-1)
    free=integer(device.key("TotalDataAvailable",DISK),2**63-1)
    if not total or free is None or free>total:
        raise BackupError("Storage estimate unavailable")
    parent=Path(directory).expanduser().resolve(strict=True)
    # Conservative used-data estimate, not a guaranteed exact backup size.
    if not parent.is_dir() or shutil.disk_usage(parent).free<total-free+RESERVE:
        raise BackupError("Insufficient destination space")
    if job.cancel.is_set():
        return BackupReport("","cancelled")
    verify()
    if encryption(device) is not True:
        raise BackupError("Encryption not confirmed")
    root=Path(tempfile.mkdtemp(prefix=PREFIX,dir=parent))
    start=time.monotonic()
    process=None
    status="incomplete"
    env={k:v for k,v in os.environ.items() if k not in ("BACKUP_PASSWORD","BACKUP_PASSWORD_NEW")}
    try:
        process=spawn(["idevicebackup2","-u",device.local_id,"backup","--full",str(root)],
                      stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env)
        deadline=start+8*3600
        while process.poll() is None:
            if job.cancel.wait(1):
                status="cancelled"
                break
            if time.monotonic()>deadline:
                status="timeout"
                break
            # A fresh connection check is performed after process exit.
        if process.poll() is None:
            stop(process)
            return BackupReport(str(root),status,seconds=int(time.monotonic()-start))
        if process.returncode!=0:
            return BackupReport(str(root),"incomplete",seconds=int(time.monotonic()-start))
        verify()
        model,version=metadata(root,device.local_id)
        files,size=snapshot(root,job.cancel)
        write_index(root,files)
        return BackupReport(str(root),"baseline_created",len(files),size,model,version,int(time.monotonic()-start))
    except (BackupError,OSError,ValueError,RuntimeError):
        return BackupReport(str(root),"cancelled" if job.cancel.is_set() else "incomplete",seconds=int(time.monotonic()-start))
    finally:
        if process is not None:
            stop(process)

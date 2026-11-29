"""Bounded read-only central repository audit, not an approval or repair."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import time

from . import apk_review, distribution, package_manifest
from .db_safety import readonly

MAX_RELEASES=10000
MAX_BYTES=40*1024**3
WEB_BYTES=512*1024**2


def fingerprint(s):
    return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)


def blob_status(folder,row,deadline):
    path=folder/(row["sha256"]+(".apk" if row["platform"]=="android" else ".ipa"))
    try:
        if folder.is_symlink() or folder.resolve()!=folder.absolute():return "unsafe_repository"
        if path.is_symlink():return "unsafe_file"
        fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
        with os.fdopen(fd,"rb") as f:
            before=os.fstat(f.fileno())
            if not stat.S_ISREG(before.st_mode) or path.is_symlink():return "unsafe_file"
            if before.st_size!=row["size"]:return "size_mismatch"
            h=hashlib.sha256();count=0
            while True:
                if time.monotonic()>deadline:return "not_checked_timeout"
                chunk=f.read(1024**2)
                if not chunk:break
                count+=len(chunk)
                if count>row["size"]:return "changed"
                h.update(chunk)
            if fingerprint(before)!=fingerprint(os.fstat(f.fileno())) or fingerprint(before)!=fingerprint(path.lstat()):return "changed"
            return "hash_verified" if count==row["size"] and h.hexdigest()==row["sha256"] else "hash_mismatch"
    except FileNotFoundError:return "missing"
    except OSError:return "unreadable"


def audit(folder,rows,*,byte_limit=MAX_BYTES,seconds=300,pin=None):
    folder=Path(folder).absolute()
    from itertools import islice
    rows=list(islice(rows,MAX_RELEASES+1))
    if len(rows)>MAX_RELEASES:raise ValueError("Audit release limit")
    deadline=time.monotonic()+seconds;remaining=byte_limit;result=[]
    for row in rows:
        item={"release":row["id"],"lifecycle":{1:"active",0:"inactive",-1:"withdrawn"}.get(row["active"],"unknown"),
              "review":"operator_documented" if apk_review.summary(row["source"]) else "legacy_or_unreviewed"}
        item["legacy_active"]=row["active"]==1 and row["platform"]=="android" and item["review"]=="legacy_or_unreviewed"
        try:package_manifest.descriptor(row)
        except (ValueError,TypeError,KeyError):
            item.update(blob="invalid_metadata",manifest="not_checked");result.append(item);continue
        if time.monotonic()>deadline:item["blob"]="not_checked_timeout"
        elif row["size"]>remaining:item["blob"]="not_checked_budget"
        else:
            remaining-=row["size"]
            item["blob"]=blob_status(folder,row,deadline)
        item["manifest"]="not_checked_no_pin"
        if pin is not None and time.monotonic()<=deadline:
            try:
                if folder.is_symlink() or folder.resolve()!=folder.absolute():raise ValueError("Unsafe repository")
                package_manifest.verify(package_manifest.read_sidecar(folder,row["id"]),row,pin)
                item["manifest"]="signature_verified"
            except (OSError,ValueError,TypeError,KeyError):item["manifest"]="missing_or_invalid"
        elif pin is not None:item["manifest"]="not_checked_timeout"
        result.append(item)
    return {"schema":1,"requested":len(result),"hash_verified":sum(r["blob"]=="hash_verified" for r in result),
            "legacy_active":sum(r["legacy_active"] for r in result),"manifest_pin_configured":pin is not None,"results":result}


def offline(dbpath,*,pin=None):
    p=Path(dbpath).expanduser().absolute()
    if p.is_symlink() or p.resolve()!=p:raise ValueError("Unsafe database path")
    db=readonly(p)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='distribution_release'").fetchone():
            raise ValueError("Repository schema absent; audit a migrated protected copy")
        rows=[dict(r) for r in db.execute("SELECT * FROM distribution_release ORDER BY id LIMIT ?",(MAX_RELEASES+1,))]
    finally:db.close()
    return audit(p.parent/(p.name+".packages"),rows,pin=pin)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True);parser.add_argument("--manifest-public-key-hex")
    args=parser.parse_args();pin=bytes.fromhex(args.manifest_public_key_hex) if args.manifest_public_key_hex else package_manifest.configured_pin()
    if pin is not None and len(pin)!=32:parser.error("Expected 32-byte Ed25519 public key")
    try:report=offline(args.db,pin=pin)
    except ValueError as exc:parser.error(str(exc))
    print(json.dumps(report,indent=2))
    return int(report["hash_verified"]!=report["requested"] or report["legacy_active"]>0 or (pin is not None and any(r["manifest"]!="signature_verified" for r in report["results"])))


if __name__=="__main__":raise SystemExit(main())

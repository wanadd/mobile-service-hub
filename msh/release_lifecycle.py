"""Offline re-review of a withdrawn Android release. Never restores access."""
import argparse
import hashlib
import os
import stat
import tempfile
from pathlib import Path

from . import apk_review, distribution
from .core import Conflict, Denied


def snapshot(db, release):
    if not isinstance(release,str) or not distribution.ID.fullmatch(release):
        raise ValueError("Invalid release")
    row=db.execute("SELECT * FROM distribution_release WHERE id=?",(release,)).fetchone()
    if not row:raise ValueError("Unknown release")
    return dict(row)


def withdrawal_revision(db,release):
    return db.execute("SELECT max(id) AS revision FROM admin_audit WHERE target=? AND action LIKE 'release_withdraw_%'",(release,)).fetchone()["revision"]


def verify_blob(core,row,review):
    """Use a private staged copy so the SDK sees the exact hashed bytes."""
    folder=distribution.root(core)
    if not distribution.HASH.fullmatch(row["sha256"]) or not 0<row["size"]<=distribution.MAX_SIZE:
        raise Conflict("Invalid repository metadata")
    source=folder/(row["sha256"]+".apk")
    with tempfile.TemporaryDirectory(prefix=".rereview-",dir=folder) as tmp:
        stage=Path(tmp)/"package.apk"
        fd=os.open(source,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
        with os.fdopen(fd,"rb") as inp,stage.open("xb") as out:
            info=os.fstat(inp.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size!=row["size"]:raise Conflict("Repository integrity")
            h=hashlib.sha256();count=0
            while chunk:=inp.read(1024**2):
                count+=len(chunk)
                if count>row["size"]:raise Conflict("Repository integrity")
                h.update(chunk);out.write(chunk)
        if count!=row["size"] or h.hexdigest()!=row["sha256"]:raise Conflict("Repository integrity")
        apk_review.verify_staged(stage,review)
        # Detect replacement of the repository file during inspection.
        current=source.lstat()
        if (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns)!=(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns):
            raise Conflict("Repository file changed")


def reopen(core,release,record,*,confirmed=False):
    if confirmed is not True:raise Denied("Explicit fresh review required")
    with core.tx() as db:
        before=snapshot(db,release)
        revision=withdrawal_revision(db,release)
    if (before["platform"],before["method"],before["active"])!=("android","apk",distribution.WITHDRAWN):
        raise Denied("Only withdrawn Android APK releases can be re-reviewed")
    review=apk_review.validate(record,before["app"],before["version"],before["build"],before["sha256"])
    previous=apk_review.summary(before["source"])
    if previous and previous["evidence_sha256"]==apk_review.digest(review):
        raise Denied("New review evidence required")
    verify_blob(core,before,review)
    with core.tx() as db:
        if snapshot(db,release)!=before or withdrawal_revision(db,release)!=revision:raise Conflict("Release changed during review")
        app=db.execute("SELECT status FROM app WHERE id=?",(before["app"],)).fetchone()
        if not app or app["status"]=="disabled":raise Denied("Application disabled")
        # Record previous provenance by digest; preserve history without exposing document contents.
        old_hash=hashlib.sha256(before["source"].encode("utf-8")).hexdigest()
        core.audit(db,"local-cli","release_review_previous",None,release+":"+old_hash)
        db.execute("UPDATE distribution_release SET source=?,active=0 WHERE id=?",(apk_review.provenance(review),release))
        db.execute("UPDATE distribution_grant SET active=0 WHERE release=?",(release,))
        core.audit(db,"local-cli","release_reopen_inactive",None,release)
    return {"release":release,"state":"inactive","grants_restored":False}


def main():
    from .admin import Admin
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True,type=Path)
    parser.add_argument("release");parser.add_argument("review",type=Path)
    parser.add_argument("--confirmed-fresh-review",action="store_true",required=True)
    a=parser.parse_args()
    if a.db.is_symlink() or not a.db.is_file():parser.error("Existing database required")
    record=apk_review.read_record(a.review)
    os.umask(0o077)
    import json
    print(json.dumps(reopen(Admin(a.db),a.release,record,confirmed=a.confirmed_fresh_review)))


if __name__=="__main__":main()

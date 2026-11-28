"""Offline/consistent server snapshot including immutable repository blobs.

Copies only referenced blobs. A COMPLETE.json marker is published last.
No automatic restore, encryption, deletion or overwrite of existing backups.
"""
import argparse
import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from .db_safety import backup,readonly,DatabaseError
from .distribution import HASH,MAX_SIZE,ID
from .package_manifest import MAX as MAX_MANIFEST

def digest_file(source,dest,expected,size):
    fd=os.open(source,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
    with os.fdopen(fd,"rb") as inp,dest.open("xb") as out:
        info=os.fstat(inp.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size!=size:raise DatabaseError("Repository blob size mismatch")
        h=hashlib.sha256();count=0
        while chunk:=inp.read(1024**2):
            count+=len(chunk)
            if count>size:raise DatabaseError("Repository blob changed")
            h.update(chunk);out.write(chunk)
        if count!=size or h.hexdigest()!=expected:raise DatabaseError("Repository blob checksum mismatch")
        out.flush();os.fsync(out.fileno())
    dest.chmod(0o600)

def snapshot(source,parent):
    source=Path(source).expanduser().resolve(strict=True)
    parent=Path(parent).expanduser().resolve(strict=True)
    if not parent.is_dir():raise DatabaseError("Backup destination must be a directory")
    repo=source.parent/(source.name+".packages")
    if parent==repo or repo in parent.parents:raise DatabaseError("Backup destination must be outside repository")
    root=Path(tempfile.mkdtemp(prefix="MSH-server-",dir=parent))
    # Failed attempts deliberately retain an incomplete directory without a
    # completion marker; the operator handles retention on protected storage.
    dbpath=root/"commercial.sqlite3"
    checks=backup(source,dbpath)
    db=readonly(dbpath)
    try:
        rows=db.execute("SELECT id,platform,sha256,size FROM distribution_release").fetchall() if db.execute("SELECT 1 FROM sqlite_master WHERE name='distribution_release'").fetchone() else []
    finally:db.close()
    if len(rows)>10000:raise DatabaseError("Repository snapshot limit exceeded")
    blobs=root/"commercial.sqlite3.packages";blobs.mkdir(mode=0o700)
    if rows and (repo.is_symlink() or not repo.is_dir()):raise DatabaseError("Repository missing")
    files={};manifests={}
    for r in rows:
        rid,platform,digest,size=r
        if not isinstance(rid,str) or not ID.fullmatch(rid):raise DatabaseError("Invalid release reference")
        if platform not in ("android","ios") or not isinstance(digest,str) or not HASH.fullmatch(digest) or type(size) is not int or not 0<size<=MAX_SIZE:raise DatabaseError("Invalid blob reference")
        name=digest+(".apk" if platform=="android" else ".ipa")
        if name in files:
            if files[name]!=size:raise DatabaseError("Inconsistent blob references")
        else:
            digest_file(repo/name,blobs/name,digest,size)
            files[name]=size
        name=rid+".manifest.json"
        sidecar=repo/name
        if sidecar.exists() or sidecar.is_symlink():
            fd=os.open(sidecar,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
            with os.fdopen(fd,"rb") as src:
                st=os.fstat(src.fileno())
                if not stat.S_ISREG(st.st_mode) or not 0<st.st_size<=MAX_MANIFEST:raise DatabaseError("Invalid manifest file")
                raw=src.read(MAX_MANIFEST+1)
            if len(raw)!=st.st_size:raise DatabaseError("Manifest changed")
            target=blobs/name
            with target.open("xb") as out:
                out.write(raw);out.flush();os.fsync(out.fileno())
            target.chmod(0o600)
            manifests[name]=hashlib.sha256(raw).hexdigest()
    with dbpath.open("rb") as f:dbhash=hashlib.file_digest(f,"sha256").hexdigest()
    marker={"schema":1,"database":"commercial.sqlite3","database_sha256":dbhash,"blobs":files,"manifests_sha256":manifests,"checks":checks}
    temp=root/".complete.tmp"
    with temp.open("x",encoding="utf-8") as out:
        json.dump(marker,out,ensure_ascii=False,indent=2);out.flush();os.fsync(out.fileno())
    temp.chmod(0o600)
    os.replace(temp,root/"COMPLETE.json")
    return {"directory":str(root),"blobs":len(files),"bytes":sum(files.values()),"complete":True}

def main():
    p=argparse.ArgumentParser(description="Verified server snapshot on protected storage")
    p.add_argument("source");p.add_argument("destination")
    a=p.parse_args()
    print(json.dumps(snapshot(a.source,a.destination),indent=2))

if __name__=="__main__":main()

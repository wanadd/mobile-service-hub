"""Stream verified referenced repository objects from a quiesced staging service."""
import hashlib
import io
import json
import os
import stat
import sys
import tarfile
from pathlib import Path
from .staging import Staging,secret
from .distribution import root,HASH,ID,MAX_SIZE
from .package_manifest import MAX as MAX_MANIFEST

def entries(rows):
    files={}
    for r in rows:
        rid,digest,size,platform=(r[k] for k in ("id","sha256","size","platform"))
        if not ID.fullmatch(rid) or not HASH.fullmatch(digest) or type(size) is not int or not 0<size<=MAX_SIZE or platform not in ("ios","android"):raise ValueError("Invalid reference")
        name=digest+(".ipa" if platform=="ios" else ".apk")
        if name in files and files[name]!=(digest,size):raise ValueError("Inconsistent reference")
        files[name]=(digest,size)
    return files

def read_regular(path,limit):
    f=os.fdopen(os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)),"rb")
    try:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or not 0<s.st_size<=limit:raise ValueError("Invalid object")
        return f,s.st_size
    except BaseException:f.close();raise

def export(core,output):
    with core.tx() as db:
        rows=list(db.execute("SELECT id,sha256,size,platform FROM distribution_release ORDER BY id LIMIT 10001"))
        if len(rows)>10000:raise ValueError("Repository limit")
        expected=entries(rows);folder=root(core) if rows else None
        for r in rows:
            name=r["id"]+".manifest.json";p=folder/name
            if p.exists() or p.is_symlink():
                f,size=read_regular(p,MAX_MANIFEST)
                with f:digest=hashlib.file_digest(f,"sha256").hexdigest()
                expected[name]=(digest,size)
        index={name:{"sha256":h,"size":n} for name,(h,n) in expected.items()}
        with tarfile.open(fileobj=output,mode="w|") as tar:
            raw=json.dumps(index,sort_keys=True).encode()
            info=tarfile.TarInfo("INDEX.json");info.size=len(raw);info.mode=0o600
            tar.addfile(info,io.BytesIO(raw))
            for name,(digest,size) in sorted(expected.items()):
                f,n=read_regular(folder/name,size)
                with f:
                    if n!=size or hashlib.file_digest(f,"sha256").hexdigest()!=digest:raise ValueError("Object hash mismatch")
                    f.seek(0);info=tarfile.TarInfo(name);info.size=size;info.mode=0o600;tar.addfile(info,f)

def main():
    core=Staging(secret("db_service"))
    try:export(core,sys.stdout.buffer)
    finally:core.close()
if __name__=="__main__":main()

"""Explicit maintenance backup of the isolated local Compose lab.

Stops only this named staging project, dumps PostgreSQL, verifies the
referenced repository stream, restarts services even on failure. No
automatic restore, deletion, or overwriting a completed backup.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

PROJECT=re.compile(r"msh-stage-[a-z0-9][a-z0-9-]{0,32}")
OBJECT=re.compile(r"(?:[a-f0-9]{64}\.(?:apk|ipa)|[a-f0-9]{32}\.manifest\.json)")
SERVICES={"db","api","admin","proxy"}

def verify_tar(path):
    with tarfile.open(path,"r|") as tar:
        first=tar.next()
        if not first or first.name!="INDEX.json" or not first.isfile() or not 0<first.size<=4*1024**2:raise ValueError("Invalid repository index")
        index=json.load(tar.extractfile(first))
        if not isinstance(index,dict) or len(index)>20000:raise ValueError("Index limit")
        seen=set()
        while (item:=tar.next()) is not None:
            if not OBJECT.fullmatch(item.name) or item.name in seen or not item.isfile() or item.name not in index:raise ValueError("Unexpected archive member")
            record=index[item.name]
            if item.size!=record["size"] or not 0<item.size<=4*1024**3:raise ValueError("Object size mismatch")
            with tar.extractfile(item) as f:digest=hashlib.file_digest(f,"sha256").hexdigest()
            if digest!=record["sha256"]:raise ValueError("Object hash mismatch")
            seen.add(item.name)
        if seen!=set(index):raise ValueError("Missing repository object")
    return len(seen)

def hash_file(path):
    with path.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def backup(project,directory,*,confirmed=False):
    if confirmed is not True or not PROJECT.fullmatch(project):raise ValueError("Explicit staging maintenance required")
    path=Path(directory).resolve(strict=True)
    if not path.is_dir() or path.stat().st_mode&0o077:raise ValueError("Private backup directory required")
    cmd=["docker","compose","-p",project,"-f","deploy/staging/compose.yaml"]
    def run(*args,**kw):return subprocess.run(cmd+list(args),check=True,timeout=300,**kw)
    active=set(run("ps","--status","running","--services",capture_output=True,text=True).stdout.split())
    if active!=SERVICES:raise ValueError("Expected all four staging services running")
    root=Path(tempfile.mkdtemp(prefix="MSH-stage-",dir=path))
    dump=root/"database.dump";repo=root/"repository.tar"
    # This script is safe only for the dedicated local lab. Stop writes
    # first; administrators must not run out-of-band CLI writes meanwhile.
    restarted=False
    try:
        run("stop","-t","30","proxy")
        run("stop","-t","30","api","admin")
        with dump.open("xb") as out:
            run("exec","-T","db","sh","-ec",'export PGPASSWORD="$(cat /run/secrets/db_owner)"; exec pg_dump -h 127.0.0.1 -U msh_owner -d msh_staging -Fc --no-owner --no-privileges --schema=msh_stage',stdout=out)
            out.flush();os.fsync(out.fileno())
        if dump.stat().st_size<100:raise ValueError("Empty database dump")
        with dump.open("rb") as inp:
            run("exec","-T","db","pg_restore","--list",stdin=inp,stdout=subprocess.DEVNULL)
        with repo.open("xb") as out:
            run("run","--rm","--no-deps","-T","--entrypoint","python","api","-m","msh.staging_export",stdout=out)
            out.flush();os.fsync(out.fileno())
        objects=verify_tar(repo)
        result={"schema":1,"database_sha256":hash_file(dump),"repository_sha256":hash_file(repo),"repository_objects":objects,"dump_toc_checked":True}
    finally:
        run("start","api","admin","proxy")
        restarted=True
    if restarted:
        with (root/"COMPLETE.json").open("x",encoding="utf-8") as out:
            json.dump(result,out,indent=2);out.flush();os.fsync(out.fileno())
    return root

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument("project");p.add_argument("directory");p.add_argument("--confirmed-maintenance",action="store_true",required=True)
    a=p.parse_args();print("Verified backup:",backup(a.project,a.directory,confirmed=a.confirmed_maintenance))

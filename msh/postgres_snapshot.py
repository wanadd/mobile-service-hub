"""Backup/restore rehearsal for a disposable PostgreSQL instance only."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from .core import Denied
from .postgres_pilot import local_socket
from .postgres_rehearsal import SCHEMA
from .distribution import root as repo_root,HASH,ID,MAX_SIZE
from .package_manifest import MAX as MAX_MANIFEST
from .server_backup import digest_file

def file_digest(path):
    with path.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def inventory(conn,schema):
    result={};total=0
    with conn.cursor() as cur:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name",(schema,))
        names=[r[0] for r in cur.fetchall()]
        if len(names)!=32:raise ValueError("Unexpected table inventory")
        for name in names:
            if not re.fullmatch(r"[a-z][a-z0-9_]*",name):raise ValueError("Unexpected table name")
            h=hashlib.sha256();n=0
            cur.execute(sql.SQL('SELECT row_to_json(t)::text FROM {}.{} t ORDER BY row_to_json(t)::text COLLATE "C"').format(sql.Identifier(schema),sql.Identifier(name)))
            for (row,) in cur:
                total+=1;n+=1
                if total>1000000:raise ValueError("Rehearsal row limit")
                h.update(row.encode("utf-8")+b"\n")
            result[name]={"rows":n,"sha256":h.hexdigest()}
    return result

def run_tool(name,dsn,args):
    d=conninfo_to_dict(dsn)
    program=shutil.which(name)
    if not program:raise ValueError("PostgreSQL tools required")
    env={k:v for k,v in os.environ.items() if not k.startswith("PG")}
    argv=[program,"--host",d["host"],"--port",d["port"],"--no-password"]
    if "user" in d:argv+=["--username",d["user"]]
    subprocess.run(argv+args,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90,check=True)

def rehearse(core,dsn,schema,*,confirmed=False):
    if confirmed is not True or not SCHEMA.fullmatch(schema) or core._schema!=schema or core._dsn!=dsn:raise Denied("Explicit matching rehearsal required")
    local_socket(dsn)
    parent=Path(conninfo_to_dict(dsn)["host"]).parent.resolve(strict=True)
    destination=Path(tempfile.mkdtemp(prefix="pg-backup-",dir=parent))
    repo=destination/"packages";repo.mkdir(mode=0o700)
    dump=destination/"database.dump"
    blobs={}
    # Cooperating pilot writers must acquire the same transaction lock.
    # The separate pg_dump connection reads the committed state.
    with core.tx() as db:
        with psycopg.connect(dsn,autocommit=True) as conn:
            before=inventory(conn,schema)
            run_tool("pg_dump",dsn,["--dbname","postgres","--format=custom","--no-owner","--no-privileges","--schema",schema,"--file",str(dump)])
            if before!=inventory(conn,schema):raise ValueError("Database changed during snapshot")
        dump.chmod(0o600)
        for row in db.execute("SELECT id,platform,sha256,size FROM distribution_release ORDER BY id"):
            digest=row["sha256"];rid=row["id"];size=row["size"];platform=row["platform"]
            if not HASH.fullmatch(digest) or not ID.fullmatch(rid) or platform not in ("android","ios") or not 0<size<=MAX_SIZE:raise ValueError("Invalid package reference")
            name=digest+(".apk" if platform=="android" else ".ipa")
            if name not in blobs:
                digest_file(repo_root(core)/name,repo/name,digest,size)
                blobs[name]=digest
            elif blobs[name]!=digest or (repo/name).stat().st_size!=size:raise ValueError("Inconsistent package reference")
            sidecar=repo_root(core)/(rid+".manifest.json")
            if sidecar.exists() or sidecar.is_symlink():
                if sidecar.is_symlink() or not sidecar.is_file() or not 0<sidecar.stat().st_size<=MAX_MANIFEST:raise ValueError("Invalid sidecar")
                h=file_digest(sidecar)
                digest_file(sidecar,repo/sidecar.name,h,sidecar.stat().st_size)
                blobs[sidecar.name]=h
    digest=file_digest(dump)
    manifest={"schema":schema,"dump_sha256":digest,"tables":before,"files":blobs}
    with (destination/"COMPLETE.json").open("x",encoding="utf-8") as f:
        json.dump(manifest,f,sort_keys=True);f.flush();os.fsync(f.fileno())
    (destination/"COMPLETE.json").chmod(0o600)
    # Never restore over an existing database. This database lives only
    # inside the temporary cluster and is removed with that cluster.
    dbname="msh_restore_"+schema[-12:]
    with psycopg.connect(dsn,autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dbname)))
    if file_digest(dump)!=digest or any(file_digest(repo/k)!=v for k,v in blobs.items()):raise ValueError("Snapshot checksum mismatch")
    run_tool("pg_restore",dsn,["--dbname",dbname,"--no-owner","--no-privileges","--exit-on-error","--single-transaction",str(dump)])
    with psycopg.connect(dsn,dbname=dbname,autocommit=True) as restored:
        if inventory(restored,schema)!=before:raise ValueError("Restore verification failed")
        with restored.transaction():
            restored.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(sql.Identifier(schema)))
            for table in ("admin_session","staff_session","staff_attempt"):
                restored.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(table)))
        # The restore target has no active sessions; do not publish it.
    return {"tables_verified":len(before),"rows_verified":sum(x["rows"] for x in before.values()),"repository_files_verified":len(blobs),"restore_verified":True,"sessions_cleared":True}

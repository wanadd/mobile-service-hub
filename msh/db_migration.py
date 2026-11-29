"""Additive migration rehearsal on a new, protected SQLite copy only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .admin import Admin
from .core import Denied
from .db_safety import backup,inspect,readonly
from .postgres_rehearsal import canonical,structure,normalized,IDENT,MAX_ROWS


def signatures(db,names):
    result={};total=0
    for name in sorted(names):
        if not IDENT.fullmatch(name):raise ValueError("Unknown table name")
        info=db.execute('PRAGMA table_info("'+name+'")').fetchall()
        keys=[r["name"] for r in sorted((x for x in info if x["pk"]),key=lambda x:x["pk"])]
        if not keys or any(not IDENT.fullmatch(k) for k in keys):raise ValueError("Invalid table key")
        order=','.join('"'+k+'" COLLATE BINARY' for k in keys)
        h=hashlib.sha256();count=0
        for row in db.execute('SELECT * FROM "'+name+'" ORDER BY '+order):
            count+=1;total+=1
            if total>MAX_ROWS:raise ValueError("Migration row limit")
            h.update(canonical(row))
        result[name]=(count,h.hexdigest())
    return result


def read_state(path):
    db=readonly(path)
    try:
        db.execute("BEGIN")
        schemas={n:normalized(s) for n,s in structure(db)}
        return schemas,signatures(db,schemas)
    finally:db.close()


def rehearse(source,destination,*,confirmed=False):
    if confirmed is not True:raise Denied("Explicit protected copy rehearsal required")
    source=Path(source).expanduser().absolute();dest=Path(destination).expanduser().absolute()
    if source.is_symlink() or source.resolve()!=source or not source.is_file():raise ValueError("Unsafe source")
    if dest.exists() or dest.is_symlink() or dest.parent.resolve()!=dest.parent or not dest.parent.is_dir():raise ValueError("New protected destination required")
    if os.name=="posix" and dest.parent.stat().st_mode&0o077:raise Denied("Private destination directory required")
    # Never open the original with Admin; migrate a private staged snapshot.
    with tempfile.TemporaryDirectory(prefix=".migration-",dir=dest.parent) as tmp:
        folder=Path(tmp);stage=folder/"copy.sqlite3";template=folder/"template.sqlite3"
        backup(source,stage)
        old,rows=read_state(stage)
        Admin(template);expected,_=read_state(template)
        if not old.keys()<=expected.keys() or any(expected[n]!=s for n,s in old.items()):raise ValueError("Unsupported non-additive schema")
        # Existing releases require a separate repository-aware snapshot.
        if rows.get("distribution_release",(0,None))[0]:raise Denied("Use repository-aware migration for existing releases")
        db=readonly(stage)
        try:
            mode=db.execute("SELECT sandbox FROM admin_mode WHERE id=1").fetchone() if "admin_mode" in old else None
            if mode is not None and mode[0]!=0:raise Denied("Non-sandbox rehearsal only")
            triggers=db.execute("SELECT count(*) FROM sqlite_master WHERE type IN ('trigger','view')").fetchone()[0]
            if triggers:raise Denied("Unexpected executable schema objects")
        finally:db.close()
        Admin(stage)
        new,newrows=read_state(stage)
        if new!=expected or any(newrows[n]!=v for n,v in rows.items()):raise ValueError("Migration changed existing records or schema")
        checks=inspect(stage)
        if not checks["ok"]:raise ValueError("Migrated copy integrity failed")
        stage.chmod(0o600)
        with stage.open("rb") as f:os.fsync(f.fileno())
        os.link(stage,dest)
        return {"schema":1,"source_tables":len(old),"target_tables":len(new),"added_tables":sorted(new.keys()-old.keys()),"existing_rows_verified":sum(v[0] for v in rows.values()),"checks":checks,"source_opened_read_only":True,"repository_migrated":False}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("source");p.add_argument("destination")
    p.add_argument("--confirmed-copy",action="store_true",required=True);a=p.parse_args()
    print(json.dumps(rehearse(a.source,a.destination,confirmed=a.confirmed_copy),indent=2))


if __name__=="__main__":main()

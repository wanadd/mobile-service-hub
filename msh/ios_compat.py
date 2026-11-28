"""Local version/model-specific observations, never a compatibility guarantee."""
from pathlib import Path
import sqlite3
import os
import re
from dataclasses import dataclass
from datetime import datetime,timezone
from .ipa import IPAError,BUNDLE
from .ios import PRODUCT,VERSION
from .ios_install import inventory,load_packages,METHODS
from .station_config import config_dir

@dataclass(frozen=True)
class Observation:
    bundle:str
    version:str
    build:str
    product:str
    ios:str
    method:str
    status:str
    observed_at:str

STATES={"version_present","launch_reported_ok","launch_reported_failed"}
def connect(path):
    p=Path(path)
    p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if p.is_symlink():raise IPAError("Unsafe observation database")
    fd=os.open(p,os.O_CREAT|os.O_RDWR|getattr(os,"O_NOFOLLOW",0),0o600);os.close(fd)
    db=sqlite3.connect(p,timeout=5)
    db.execute("""CREATE TABLE IF NOT EXISTS observation(
    bundle TEXT,version TEXT,build TEXT,product TEXT,ios TEXT,method TEXT,status TEXT,observed_at TEXT,
    PRIMARY KEY(bundle,version,build,product,ios,method,status))""")
    return db

def observe(package,local_id,product,ios,verify,status,*,owner_confirmed=False,
            path=None,query=inventory,catalog=load_packages):
    if owner_confirmed is not True or package not in catalog() or status not in STATES or package.method not in METHODS:
        raise IPAError("Observation consent and catalog entry required")
    if not isinstance(product,str) or not isinstance(ios,str) or not PRODUCT.fullmatch(product) or not VERSION.fullmatch(ios):
        raise IPAError("Invalid device model/version")
    verify()
    if query(local_id,package.bundle)!=(package.version,package.build):
        raise IPAError("Exact version not present")
    verify()
    row=Observation(package.bundle,package.version,package.build,product,ios,package.method,status,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"))
    db=connect(path or config_dir()/"ios-compat.sqlite3")
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO observation VALUES(?,?,?,?,?,?,?,?)",tuple(vars(row).values()))
    finally:db.close()
    return row

def observations(package,*,path=None):
    p=Path(path or config_dir()/"ios-compat.sqlite3")
    if not p.exists():return ()
    db=connect(p)
    try:
        rows=db.execute("SELECT * FROM observation WHERE bundle=? AND version=? AND build=? ORDER BY observed_at DESC LIMIT 200",
                        (package.bundle,package.version,package.build)).fetchall()
        return tuple(Observation(*r) for r in rows)
    finally:db.close()

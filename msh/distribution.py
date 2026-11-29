"""Private, tenant-granted package repository. Never signs or installs an app."""
import argparse
import base64
import datetime as dt
import hashlib
import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path
from .core import Denied,Conflict,checked,ident,now
from .android import PACKAGE,execute as android_tool
from .ipa import BUNDLE,inspect,MAX_ARCHIVE
from .ios import PRODUCT,VERSION as IOS_VERSION

CHUNK=256*1024
MAX_SIZE=MAX_ARCHIVE
ID=re.compile(r"[a-f0-9]{32}")
HASH=re.compile(r"[a-f0-9]{64}")
STATES=("version_present","launch_reported_ok","launch_reported_failed")
WITHDRAWN=-1
WITHDRAW_REASONS=("integrity","signer","rights","compatibility","other")

def schema(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS distribution_release(id TEXT PRIMARY KEY,app TEXT NOT NULL REFERENCES app(id),platform TEXT NOT NULL,version TEXT NOT NULL,build TEXT NOT NULL,method TEXT NOT NULL,sha256 TEXT NOT NULL,size INTEGER NOT NULL,source TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 0,created TEXT NOT NULL,UNIQUE(app,version,build,method))""",
        """CREATE TABLE IF NOT EXISTS distribution_grant(release TEXT NOT NULL REFERENCES distribution_release(id),org TEXT NOT NULL REFERENCES org(id),active INTEGER NOT NULL,PRIMARY KEY(release,org))""",
        """CREATE TABLE IF NOT EXISTS distribution_observation(release TEXT NOT NULL REFERENCES distribution_release(id),station TEXT NOT NULL REFERENCES station(id),org TEXT NOT NULL REFERENCES org(id),product TEXT NOT NULL,ios TEXT NOT NULL,status TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(release,station,product,ios,status))"""):
        db.execute(sql)

def root(core,create=False):
    # Distinct directory for each DB, including sandbox.
    p=core.path.parent/(core.path.name+".packages")
    if create:p.mkdir(mode=0o700,parents=True,exist_ok=True)
    if p.is_symlink() or not p.is_dir() or p.resolve()!=p.absolute():raise Denied("Private repository unavailable")
    return p

def metadata(path,platform,bundle,version,build,digest):
    if platform!="android":raise ValueError("Android package required")
    android_tool(["apksigner","verify",str(path)],timeout=60)
    def field(name):return android_tool(["apkanalyzer","manifest",name,str(path)],timeout=60)
    if field("application-id")!=bundle or field("version-code")!=build or field("version-name")!=version:
        raise ValueError("APK metadata mismatch")

def inspect_ios(path,bundle,version,build,digest):
    def check_app(app,data):
        if any(x.name=="SC_Info" or x.suffix.lower() in (".appex",".app") for x in app.rglob("*")):
            raise ValueError("Unsupported Store or nested package")
        if not (app/"embedded.mobileprovision").is_file():raise ValueError("Profile required")
    r=inspect(path,"","","",owner_confirmed=True,expected_sha256=digest,expected_bundle=bundle,app_check=check_app)
    if (r.hash_check,r.catalog_check,r.signature,r.profile_scope,r.version,r.build)!=("matches_reference","match","local_pass","development_or_adhoc",version,build):
        raise ValueError("IPA preliminary verification failed")

def import_release(core,source,app,version,build,method,digest,provenance,*,confirmed=False,validator=None,android_review=None):
    if confirmed is not True or not isinstance(digest,str) or not HASH.fullmatch(digest):raise Denied("Reference hash and distribution authorization required")
    version=checked(version,100);build=checked(build,100);provenance=checked(provenance,500)
    from . import apk_review
    if provenance.startswith(apk_review.PREFIX):raise Denied("Reserved review provenance")
    if android_review is not None:
        if method!="apk":raise Denied("APK review applies only to Android")
        android_review=apk_review.validate(android_review,app,version,build,digest)
        provenance=checked(apk_review.provenance(android_review),500)
    with core.tx() as db:
        a=db.execute("SELECT platform,status FROM app WHERE id=?",(app,)).fetchone()
        if not a or a["status"]=="disabled":raise Denied("Approved catalog metadata required")
        platform=a["platform"]
    if (platform,method) not in (("android","apk"),("ios","adhoc_test")):raise Denied("Distribution method not supported")
    if not (PACKAGE if platform=="android" else BUNDLE).fullmatch(app):raise ValueError("Invalid app identity")
    if platform=="android" and not re.fullmatch(r"[0-9]{1,19}",build):raise ValueError("Invalid build")
    suffix=".apk" if platform=="android" else ".ipa"
    source=Path(source).expanduser()
    if source.suffix.lower()!=suffix or source.is_symlink():raise ValueError("Invalid archive")
    folder=root(core,True);dest=folder/(digest+suffix)
    with tempfile.TemporaryDirectory(prefix=".import-",dir=folder) as tmp:
        stage=Path(tmp)/("package"+suffix)
        fd=os.open(source,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
        with os.fdopen(fd,"rb") as inp,stage.open("xb") as out:
            s=os.fstat(inp.fileno())
            if not stat.S_ISREG(s.st_mode) or not 0<s.st_size<=MAX_SIZE or shutil.disk_usage(folder).free<s.st_size+64*1024**2:raise ValueError("Invalid size or space")
            h=hashlib.sha256();count=0
            while chunk:=inp.read(1024**2):
                count+=len(chunk)
                if count>s.st_size:raise ValueError("Source changed")
                h.update(chunk);out.write(chunk)
            out.flush();os.fsync(out.fileno())
        if count!=s.st_size or h.hexdigest()!=digest:raise ValueError("Archive hash mismatch")
        if android_review is not None:apk_review.verify_staged(stage,android_review)
        elif validator:validator(stage,platform,app,version,build,digest)
        elif platform=="ios":inspect_ios(stage,app,version,build,digest)
        else:metadata(stage,platform,app,version,build,digest)
        stage.chmod(0o600)
        with core.tx() as db:
            a=db.execute("SELECT platform,status FROM app WHERE id=?",(app,)).fetchone()
            if not a or a["platform"]!=platform or a["status"]=="disabled":raise Denied("App approval changed")
            old=db.execute("SELECT * FROM distribution_release WHERE app=? AND version=? AND build=? AND method=?",(app,version,build,method)).fetchone()
            if old:
                if old["sha256"]!=digest or old["source"]!=provenance:raise Conflict("Immutable version identity")
                return old["id"]
            # Existing content-addressed file may be an orphan after a crash.
            # Never replace it; independently verify before reuse.
            if dest.exists() or dest.is_symlink():
                if dest.is_symlink() or not dest.is_file() or dest.stat().st_size!=count:raise Conflict("Repository collision")
                with dest.open("rb") as f:
                    if hashlib.file_digest(f,"sha256").hexdigest()!=digest:raise Conflict("Repository collision")
            else:os.link(stage,dest)
            rid=ident()
            db.execute("INSERT INTO distribution_release VALUES(?,?,?,?,?,?,?,?,?,0,?)",(rid,app,platform,version,build,method,digest,count,provenance,now()))
    return rid

def station_scope(core,db,token):
    actor=core.auth(db,token)
    org=db.execute("SELECT plan,expires FROM org WHERE id=?",(actor["org"],)).fetchone()
    if org["plan"]=="unlimited" and dt.datetime.fromisoformat(org["expires"])<=dt.datetime.now(dt.timezone.utc):raise Denied("Subscription expired")
    return actor,org

def allowed(db,org,plan,rid=None):
    q="""SELECT r.id,r.app,a.name,r.platform,r.version,r.build,r.method,r.sha256,r.size FROM distribution_release r JOIN app a ON a.id=r.app JOIN distribution_grant g ON g.release=r.id WHERE g.org=? AND g.active=1 AND r.active=1 AND a.status!='disabled' AND (r.platform='android' OR ?='internal')"""
    return db.execute(q+(" AND r.id=?" if rid is not None else " ORDER BY r.app,r.version,r.build LIMIT 501"),(org,plan,rid) if rid is not None else (org,plan))

def catalog(core,token):
    with core.tx() as db:
        a,o=station_scope(core,db,token)
        rows=[dict(r) for r in allowed(db,a["org"],o["plan"])]
        if len(rows)>500:raise Conflict("Catalog limit")
        return {"schema":1,"releases":rows}

def download(core,token,release,offset):
    if not isinstance(release,str) or not ID.fullmatch(release) or type(offset) is not int or offset<0 or offset%CHUNK:raise ValueError("Invalid download request")
    with core.tx() as db:
        a,o=station_scope(core,db,token)
        row=allowed(db,a["org"],o["plan"],release).fetchone()
        if not row:raise Denied("Package inaccessible")
        r=dict(row)
    if offset>=r["size"]:raise ValueError("Invalid offset")
    p=root(core)/(r["sha256"]+(".ipa" if r["platform"]=="ios" else ".apk"))
    with os.fdopen(os.open(p,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)),"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_size!=r["size"]:raise Conflict("Repository integrity")
        f.seek(offset);data=f.read(min(CHUNK,r["size"]-offset))
    if len(data)!=min(CHUNK,r["size"]-offset):raise Conflict("Repository integrity")
    return {"release":release,"offset":offset,"data":base64.b64encode(data).decode("ascii")}

def manifest(core,token,release):
    from .package_manifest import read_sidecar
    if not isinstance(release,str) or not ID.fullmatch(release):raise ValueError("Invalid release")
    with core.tx() as db:
        a,o=station_scope(core,db,token)
        if not allowed(db,a["org"],o["plan"],release).fetchone():raise Denied("Package inaccessible")
    return read_sidecar(root(core),release)

def observe(core,token,release,product,ios,status,consent):
    if not isinstance(release,str) or not ID.fullmatch(release) or consent is not True or status not in STATES or not isinstance(product,str) or not PRODUCT.fullmatch(product) or not isinstance(ios,str) or not IOS_VERSION.fullmatch(ios):raise ValueError("Invalid observation")
    with core.tx() as db:
        a,o=station_scope(core,db,token)
        r=allowed(db,a["org"],o["plan"],release).fetchone()
        if not r or r["platform"]!="ios":raise Denied("Version inaccessible")
        db.execute("INSERT INTO distribution_observation VALUES(?,?,?,?,?,?,?) ON CONFLICT(release,station,product,ios,status) DO UPDATE SET org=excluded.org,at=excluded.at",(release,a["id"],a["org"],product,ios,status,now()))
    return {"accepted":True,"attestation":"station_report_only"}

def admin_rows(db,org):
    if org is None:
        releases=[dict(r) for r in db.execute("SELECT r.*,a.name FROM distribution_release r JOIN app a ON a.id=r.app ORDER BY r.created DESC LIMIT 500")]
        grants=[dict(r) for r in db.execute("SELECT * FROM distribution_grant ORDER BY release,org LIMIT 2000")]
    else:
        releases=[dict(r) for r in db.execute("SELECT r.*,a.name FROM distribution_release r JOIN app a ON a.id=r.app JOIN distribution_grant g ON g.release=r.id WHERE g.org=? AND g.active=1 ORDER BY r.created DESC LIMIT 500",(org,))]
        grants=[]
    from .apk_review import summary
    for release in releases:
        evidence=summary(release.pop("source"))
        release["review_status"]="operator_documented" if evidence else "legacy_or_unreviewed"
        release["lifecycle"]={WITHDRAWN:"withdrawn",0:"inactive",1:"active"}.get(release["active"],"unknown")
        if org is None and evidence:release["review_evidence"]=evidence
    sql="SELECT release,product,ios,status,count(*) reports FROM distribution_observation"+(" WHERE org=?" if org else "")+" GROUP BY release,product,ios,status ORDER BY reports DESC LIMIT 500"
    return {"releases":releases,"grants":grants,"observations":[dict(r) for r in db.execute(sql,(org,) if org else ())]}

def admin_change(db,action,data):
    rid=data["release"]
    if not isinstance(rid,str) or not ID.fullmatch(rid):raise ValueError("Invalid release")
    r=db.execute("SELECT * FROM distribution_release WHERE id=?",(rid,)).fetchone()
    if not r:raise ValueError("Unknown release")
    if action=="release_withdraw":
        if data.get("reason") not in WITHDRAW_REASONS:raise ValueError("Withdrawal reason required")
        db.execute("UPDATE distribution_release SET active=? WHERE id=?",(WITHDRAWN,rid))
        db.execute("UPDATE distribution_grant SET active=0 WHERE release=?",(rid,))
        return None,rid
    active=data["active"]
    if type(active) is not int or active not in (0,1):raise ValueError("Invalid status")
    if action=="release_state":
        if r["active"]==WITHDRAWN:raise Denied("Withdrawn release requires offline re-review")
        db.execute("UPDATE distribution_release SET active=? WHERE id=?",(active,rid));return None,rid
    if action!="release_grant":raise ValueError("Unknown release action")
    if active and r["active"]==WITHDRAWN:raise Denied("Withdrawn release cannot be granted")
    org=data["org"]
    o=db.execute("SELECT plan,active FROM org WHERE id=?",(org,)).fetchone()
    if not o or (active and (not o["active"] or r["platform"]=="ios" and o["plan"]!="internal")):raise Denied("Organization not eligible")
    db.execute("INSERT INTO distribution_grant VALUES(?,?,?) ON CONFLICT(release,org) DO UPDATE SET active=excluded.active",(rid,org,active));return org,rid

def main():
    from .commercial import Commercial
    p=argparse.ArgumentParser(description="Offline authorized repository import (inactive by default)")
    p.add_argument("--db",default="data/commercial.sqlite3")
    p.add_argument("source");p.add_argument("app");p.add_argument("version");p.add_argument("build")
    p.add_argument("method",choices=("apk","adhoc_test"));p.add_argument("sha256");p.add_argument("provenance")
    p.add_argument("--distribution-confirmed",action="store_true",required=True)
    args=p.parse_args();os.umask(0o077)
    print(import_release(Commercial(args.db),args.source,args.app,args.version,args.build,args.method,args.sha256,args.provenance,confirmed=args.distribution_confirmed))
if __name__=="__main__":main()

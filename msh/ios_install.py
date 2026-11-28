"""Conservative iOS recovery queue and administrator-owned IPA vault.
No automatic signing, account access or installation. Device inventory is
queried only by exact bundle ID; operator completes official installation.
"""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile

from .ipa import BUNDLE, MAX_ARCHIVE, IPAError, inspect
from .ios import IDENTIFIER
from .android import file_hash

MANIFEST = Path(__file__).resolve().parent.parent / "catalog" / "ios_packages.json"
MAX_QUEUE = 100
METHODS = ("purchase", "library", "adhoc_test", "configurator")


@dataclass(frozen=True)
class Package:
    name: str
    bundle: str
    version: str
    build: str
    method: str
    source: str
    sha256: str | None = None


@dataclass(frozen=True)
class Result:
    package: Package
    status: str
    version: str | None = None
    build: str | None = None


def load_packages(path=MANIFEST):
    path = Path(path)
    if path.stat().st_size > 1024**2:
        raise IPAError("Manifest too large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema") != 1 or not isinstance(doc.get("packages"), list) or len(doc["packages"]) > 2000:
        raise IPAError("Invalid manifest")
    result, seen = [], set()
    for row in doc["packages"]:
        if not isinstance(row, dict) or set(row) != {"name","bundle","version","build","method","source","sha256"}:
            raise IPAError("Invalid entry")
        p = Package(**row)
        for value in (p.name,p.bundle,p.version,p.build,p.source):
            if not isinstance(value,str) or not value or len(value)>300 or not value.isprintable():
                raise IPAError("Invalid entry")
        if not BUNDLE.fullmatch(p.bundle) or p.method not in METHODS:
            raise IPAError("Invalid method or bundle")
        if p.sha256 is not None and (not isinstance(p.sha256,str) or not re.fullmatch(r"[a-f0-9]{64}",p.sha256)):
            raise IPAError("Invalid digest")
        if p.method == "adhoc_test" and p.sha256 is None:
            raise IPAError("Test package needs reference digest")
        key=(p.bundle,p.version,p.build,p.method)
        if key in seen:
            raise IPAError("Duplicate entry")
        seen.add(key)
        result.append(p)
    return tuple(result)


def store_package(source, vault, package, *, owner_confirmed=False):
    """Store bytes only for a documented admin entry; never imply approval."""
    if owner_confirmed is not True or not isinstance(package.sha256,str) or not re.fullmatch(r"[a-f0-9]{64}",package.sha256):
        raise IPAError("Reference digest and consent required")
    vault=Path(vault).expanduser().resolve(strict=True)
    if not vault.is_dir():
        raise IPAError("Invalid vault")
    source=Path(source).expanduser()
    if source.suffix.lower()!=".ipa" or source.is_symlink():
        raise IPAError("Choose regular IPA")
    dest=vault/(package.sha256+".ipa")
    flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
    with tempfile.TemporaryDirectory(prefix=".msh-ipa-",dir=vault) as tmp:
        staged=Path(tmp)/"package.ipa"
        with os.fdopen(os.open(source,flags),"rb") as inp:
            info=os.fstat(inp.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=MAX_ARCHIVE:
                raise IPAError("Invalid size")
            if shutil.disk_usage(vault).free<info.st_size+64*1024**2:
                raise IPAError("Insufficient space")
            remaining=MAX_ARCHIVE
            with staged.open("xb") as out:
                while chunk:=inp.read(1024**2):
                    remaining-=len(chunk)
                    if remaining<0:
                        raise IPAError("Size limit")
                    out.write(chunk)
        if file_hash(staged)!=package.sha256:
            raise IPAError("SHA-256 mismatch")
        report=inspect(staged,"","", "",owner_confirmed=True,
                       expected_sha256=package.sha256,expected_bundle=package.bundle)
        if (report.catalog_check!="match" or report.version!=package.version
                or report.build!=package.build):
            raise IPAError("Package metadata mismatch")
        staged.chmod(0o600)
        # Atomic no-overwrite, even if another operation races.
        os.link(staged,dest)
    return dest


def inventory(local_id, bundle, runner=None):
    if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-") or not BUNDLE.fullmatch(bundle):
        raise IPAError("Invalid target")
    if runner is None and sys.platform=="darwin":
        from .ios_native_inventory import inventory as native_inventory
        return native_inventory(local_id,bundle)
    runner=runner or subprocess.run
    args=["ideviceinstaller","-u",local_id,"list","--all","--xml","-b",bundle,
          "-a","CFBundleIdentifier","-a","CFBundleShortVersionString","-a","CFBundleVersion"]
    r=runner(args,capture_output=True,timeout=30,check=False)
    if r.returncode!=0 or len(r.stdout)>4*1024**2:
        raise IPAError("Inventory unavailable")
    try:
        data=plistlib.loads(r.stdout)
    except Exception:
        raise IPAError("Inventory unavailable") from None
    if not isinstance(data,list) or any(not isinstance(x,dict) or x.get("CFBundleIdentifier")!=bundle for x in data) or len(data)>1:
        raise IPAError("Unexpected inventory")
    if not data:
        return None
    version=data[0].get("CFBundleShortVersionString")
    build=data[0].get("CFBundleVersion")
    if not all(isinstance(x,str) and x.isprintable() and 0<len(x)<=200 for x in (version,build)):
        raise IPAError("Version unavailable")
    return version,build


def user_inventory(local_id, *, owner_confirmed=False, runner=subprocess.run):
    if owner_confirmed is not True:
        raise IPAError("Owner consent required")
    if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-"):
        raise IPAError("Invalid target")
    args=["ideviceinstaller","-u",local_id,"list","--user","--xml",
          "-a","CFBundleIdentifier","-a","CFBundleShortVersionString","-a","CFBundleVersion","-a","CFBundleDisplayName"]
    r=runner(args,capture_output=True,timeout=60,check=False)
    if r.returncode or len(r.stdout)>16*1024**2:
        raise IPAError("Inventory unavailable")
    try:
        data=plistlib.loads(r.stdout)
    except Exception:
        raise IPAError("Inventory unavailable") from None
    if not isinstance(data,list) or len(data)>10000:
        raise IPAError("Invalid inventory")
    output=[]; seen=set()
    for row in data:
        if not isinstance(row,dict):
            raise IPAError("Invalid inventory")
        bundle=row.get("CFBundleIdentifier")
        if not isinstance(bundle,str) or not BUNDLE.fullmatch(bundle) or bundle in seen:
            raise IPAError("Invalid inventory")
        seen.add(bundle)
        fields=[]
        for key in ("CFBundleDisplayName","CFBundleShortVersionString","CFBundleVersion"):
            value=row.get(key)
            fields.append(value if isinstance(value,str) and 0<len(value)<=200 and value.isprintable() else None)
        output.append((bundle,*fields))
    return tuple(sorted(output,key=lambda x:(x[1] or x[0]).casefold()))


def check_queue(packages, local_id, verify, *, owner_confirmed=False, query=inventory):
    if owner_confirmed is not True:
        raise IPAError("Owner consent required")
    if not packages or len(packages)>MAX_QUEUE or len({p.bundle for p in packages})!=len(packages):
        raise IPAError("Invalid selection")
    results=[]
    for p in packages:
        verify()
        found=query(local_id,p.bundle)
        verify()
        status="absent" if found is None else "present_exact" if found==(p.version,p.build) else "present_other"
        results.append(Result(p,status,*(found or (None,None))))
    return tuple(results)


def reconcile(before, local_id, verify, *, owner_confirmed=False, query=inventory):
    if owner_confirmed is not True or not before:
        raise IPAError("Consent and baseline required")
    after=check_queue(tuple(r.package for r in before),local_id,verify,
                      owner_confirmed=True,query=query)
    result=[]
    for previous,current in zip(before,after):
        status=current.status
        if previous.status=="absent" and current.status=="present_exact":
            status="new_version_observed"
        elif previous.status!="absent":
            status="preexisting"
        result.append(Result(current.package,status,current.version,current.build))
    return tuple(result)


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser(description="Administrator local IPA vault")
    parser.add_argument("--manifest",default=str(MANIFEST))
    sub=parser.add_subparsers(dest="action",required=True)
    sub.add_parser("validate")
    save=sub.add_parser("store")
    save.add_argument("bundle")
    save.add_argument("version")
    save.add_argument("build")
    save.add_argument("method",choices=METHODS)
    save.add_argument("source")
    save.add_argument("vault")
    save.add_argument("--owner-confirmed",action="store_true")
    args=parser.parse_args()
    try:
        entries=load_packages(args.manifest)
        if args.action=="validate":
            print(f"Validated: {len(entries)} entries")
        else:
            package=next(p for p in entries if (p.bundle,p.version,p.build,p.method)==
                         (args.bundle,args.version,args.build,args.method))
            store_package(args.source,args.vault,package,owner_confirmed=args.owner_confirmed)
            print("Package stored. Installation rights and compatibility remain unverified.")
    except (IPAError,ValueError,OSError,TypeError,KeyError,StopIteration) as exc:
        parser.exit(1,"Vault operation failed: "+type(exc).__name__+"\n")

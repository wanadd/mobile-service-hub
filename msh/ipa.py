"""Read-only IPA inspection. No signing, installation or entitlement bypass."""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import os
import plistlib
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
import zipfile

from .android import file_hash

MAX_ARCHIVE = 4 * 1024**3
MAX_EXPANDED = 8 * 1024**3
MAX_FILES = 100000
MAX_PLIST = 4 * 1024**2
BUNDLE = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
VERSION = re.compile(r"[0-9]{1,8}(?:\.[0-9]{1,8}){0,3}")


class IPAError(ValueError):
    pass


@dataclass(frozen=True)
class Inspection:
    sha256: str
    size: int
    bundle: str
    version: str
    build: str
    minimum_os: str | None
    os_check: str
    family_check: str
    signature: str
    profile: str
    expires: str | None
    profile_scope: str
    device_check: str
    catalog_check: str
    hash_check: str = "calculated_only"
    authorization: str = "unverified"
    installation: str = "not_tested"


def version_tuple(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        return None
    parts = tuple(int(x) for x in value.split("."))
    return parts + (0,) * (4-len(parts))


def text_field(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value or len(value)>200 or not value.isprintable():
        raise IPAError("Invalid app metadata")
    return value


def bounded_plist(data):
    if len(data)>MAX_PLIST:
        raise IPAError("Property list too large")
    result=plistlib.loads(data)
    if not isinstance(result,dict):
        raise IPAError("Invalid property list")
    return result


def safe_members(archive):
    infos=archive.infolist()
    if len(infos)>MAX_FILES or sum(x.file_size for x in infos)>MAX_EXPANDED:
        raise IPAError("Archive limit exceeded")
    seen={}
    leaves=set()
    for info in infos:
        name=info.filename
        path=PurePosixPath(name)
        if (not name or name.startswith("/") or "\\" in name or
                any(ord(c)<32 for c in name) or len(name)>1024 or
                path.as_posix()!=name.rstrip("/") or ".." in path.parts or
                len(path.parts)>48 or not path.parts):
            raise IPAError("Unsafe archive path")
        mode=(info.external_attr>>16)&0xffff
        kind=stat.S_IFMT(mode)
        if kind not in (0,stat.S_IFREG,stat.S_IFDIR) or info.flag_bits&1:
            raise IPAError("Unsupported archive member")
        if (info.is_dir() and kind==stat.S_IFREG) or (not info.is_dir() and kind==stat.S_IFDIR):
            raise IPAError("Invalid archive member")
        for n in range(1,len(path.parts)+1):
            parts=path.parts[:n]
            key=tuple(unicodedata.normalize("NFC",p).casefold() for p in parts)
            if key in seen and seen[key]!=parts:
                raise IPAError("Conflicting archive names")
            seen[key]=parts
        if path in leaves:
            raise IPAError("Duplicate archive member")
        leaves.add(path)
    files={PurePosixPath(i.filename) for i in infos if not i.is_dir()}
    if any(parent in files for path in leaves for parent in path.parents):
        raise IPAError("Conflicting archive paths")
    return infos


def tool(args, timeout=90):
    return subprocess.run(args, capture_output=True, timeout=timeout, check=False)


def profile_details(path, bundle, local_id, runner, now):
    if not path.is_file():
        return "absent",None,"unknown","unknown"
    if path.stat().st_size>MAX_PLIST:
        return "invalid",None,"unknown","unknown"
    try:
        result=runner(["/usr/bin/security","cms","-D","-i",str(path)])
        if result.returncode:
            return "unreadable",None,"unknown","unknown"
        p=bounded_plist(result.stdout)
        expires=p.get("ExpirationDate")
        if not isinstance(expires,datetime):
            return "invalid",None,"unknown","unknown"
        expires=expires.replace(tzinfo=timezone.utc) if expires.tzinfo is None else expires.astimezone(timezone.utc)
        ent=p.get("Entitlements")
        if not isinstance(ent,dict):
            return "invalid",expires.isoformat(),"unknown","unknown"
        identifier=ent.get("application-identifier","")
        prefixes=p.get("ApplicationIdentifierPrefix",[])
        if not isinstance(prefixes,list) or not isinstance(identifier,str):
            return "invalid",expires.isoformat(),"unknown","unknown"
        match=any(isinstance(prefix,str) and
                  (identifier==prefix+"."+bundle or
                   identifier==prefix+".*" or
                   (identifier.startswith(prefix+".") and identifier.endswith(".*") and
                    (prefix+"."+bundle).startswith(identifier[:-1])))
                  for prefix in prefixes)
        devices=p.get("ProvisionedDevices")
        all_devices=p.get("ProvisionsAllDevices") is True
        if isinstance(devices,list) and devices:
            scope="development_or_adhoc"
            device="listed" if local_id in devices else "not_listed"
        elif all_devices:
            scope="enterprise_like"
            device="not_required_by_profile"
        else:
            scope="distribution_unknown"
            device="unknown"
        state="expired" if expires<=now else "bundle_mismatch" if not match else "decoded_untrusted"
        return state,expires.isoformat(),scope,device
    except (OSError,subprocess.SubprocessError,ValueError,TypeError,plistlib.InvalidFileException):
        return "unreadable",None,"unknown","unknown"


def inspect(path, local_id, os_version, product, *, owner_confirmed=False,
            expected_sha256=None, expected_bundle=None, runner=tool, now=None,
            app_check=None):
    if owner_confirmed is not True:
        raise IPAError("Consent required")
    source=Path(path).expanduser()
    if source.suffix.lower()!=".ipa" or source.is_symlink():
        raise IPAError("Choose a regular IPA")
    flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
    with tempfile.TemporaryDirectory(prefix="msh-ipa-") as temp:
        root=Path(temp)
        staged=root/"package.ipa"
        with os.fdopen(os.open(source,flags),"rb") as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=MAX_ARCHIVE:
                raise IPAError("Invalid IPA size")
            if shutil.disk_usage(root).free<info.st_size+64*1024**2:
                raise IPAError("Insufficient temporary space")
            with staged.open("xb") as out:
                remaining=MAX_ARCHIVE
                while chunk:=stream.read(1024*1024):
                    remaining-=len(chunk)
                    if remaining<0:
                        raise IPAError("Archive limit exceeded")
                    out.write(chunk)
        digest=file_hash(staged)
        if expected_sha256 is not None and (not isinstance(expected_sha256,str) or digest!=expected_sha256.lower()):
            raise IPAError("SHA-256 mismatch")
        try:
            with zipfile.ZipFile(staged) as archive:
                infos=safe_members(archive)
                apps={PurePosixPath(i.filename).parts[1] for i in infos
                      if len(PurePosixPath(i.filename).parts)>=2 and
                      PurePosixPath(i.filename).parts[0]=="Payload" and
                      PurePosixPath(i.filename).parts[1].endswith(".app")}
                if len(apps)!=1:
                    raise IPAError("Expected exactly one main app")
                appname=next(iter(apps))
                prefix=PurePosixPath("Payload")/appname
                members=[i for i in infos if PurePosixPath(i.filename).is_relative_to(prefix)]
                if shutil.disk_usage(root).free<sum(i.file_size for i in members)+64*1024**2:
                    raise IPAError("Insufficient temporary space")
                for item in members:
                    target=root/PurePosixPath(item.filename)
                    if item.is_dir():
                        target.mkdir(parents=True,exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with archive.open(item) as inp,target.open("xb") as out:
                        shutil.copyfileobj(inp,out,1024*1024)
                    mode=(item.external_attr>>16)&0o777
                    target.chmod(0o700 if mode&0o111 else 0o600)
        except (zipfile.BadZipFile,NotImplementedError,RuntimeError) as exc:
            raise IPAError("Invalid IPA archive") from exc
        app=root/prefix
        plist=app/"Info.plist"
        if not plist.is_file() or plist.stat().st_size>MAX_PLIST:
            raise IPAError("Invalid Info.plist")
        try:
            data=bounded_plist(plist.read_bytes())
        except (ValueError,TypeError,plistlib.InvalidFileException) as exc:
            raise IPAError("Invalid Info.plist") from exc
        bundle=text_field(data,"CFBundleIdentifier")
        if not BUNDLE.fullmatch(bundle):
            raise IPAError("Invalid bundle identifier")
        version=text_field(data,"CFBundleShortVersionString")
        build=text_field(data,"CFBundleVersion")
        executable=text_field(data,"CFBundleExecutable")
        if executable in (".","..") or "/" in executable or "\\" in executable or not (app/executable).is_file():
            raise IPAError("Missing app executable")
        minimum=data.get("MinimumOSVersion")
        min_v,device_v=version_tuple(minimum),version_tuple(os_version)
        os_check="unknown" if not min_v or not device_v else "meets_minimum" if device_v>=min_v else "too_old"
        family=1 if product.startswith("iPhone") or product.startswith("iPod") else 2 if product.startswith("iPad") else None
        families=data.get("UIDeviceFamily")
        family_check="unknown"
        if family and isinstance(families,list) and families and all(type(x) is int for x in families):
            family_check="declared" if family in families else "not_declared"
        signature="unknown"
        try:
            r=runner(["/usr/bin/codesign","--verify","--deep","--strict",str(app)])
            signature="local_pass" if r.returncode==0 else "local_fail"
        except (OSError,subprocess.SubprocessError):
            pass
        profile,expiry,scope,device=profile_details(app/"embedded.mobileprovision",bundle,local_id,runner,now or datetime.now(timezone.utc))
        catalog="unknown" if expected_bundle is None else "match" if bundle==expected_bundle else "mismatch"
        if app_check is not None:
            app_check(app,data)
        return Inspection(digest,staged.stat().st_size,bundle,version,build,
                          minimum if min_v else None,os_check,family_check,signature,profile,expiry,scope,device,catalog,
                          "matches_reference" if expected_sha256 is not None else "calculated_only")

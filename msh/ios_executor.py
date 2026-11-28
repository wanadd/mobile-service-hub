"""Opt-in ad hoc test installation on a registered iPhone, never retail recovery.
The administrator supplies independently reviewed Apple trust anchors and CMS signer pin.
No resigning, enterprise profiles, DRM bypass, replacement or automatic retry.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from .ipa import IPAError, inspect, MAX_ARCHIVE, MAX_PLIST
from .ios_install import load_packages, inventory
from .android import file_hash
from .ios import IDENTIFIER

HEX=re.compile(r"[a-f0-9]{64}")
TEAM=re.compile(r"[A-Z0-9]{10}")

@dataclass(frozen=True)
class Policy:
    vault: Path
    roots: Path
    roots_sha256: str
    signer_sha256: str
    team: str

def policy(path=None):
    path=path or os.getenv("MSH_IOS_TEST_POLICY")
    if not path:
        raise IPAError("Ad hoc test policy not configured")
    p=Path(path).expanduser()
    if p.is_symlink() or not p.is_file() or p.stat().st_size>8192:
        raise IPAError("Invalid test policy")
    d=json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(d,dict) or set(d)!={"schema","vault","roots","roots_sha256","signer_sha256","team"} or type(d["schema"]) is not int or d["schema"]!=1:
        raise IPAError("Invalid test policy")
    if any(not isinstance(d[k],str) for k in ("vault","roots","roots_sha256","signer_sha256","team")) or not HEX.fullmatch(d["roots_sha256"]) or not HEX.fullmatch(d["signer_sha256"]) or not TEAM.fullmatch(d["team"]):
        raise IPAError("Invalid test policy")
    vault=Path(d["vault"]).expanduser()
    roots=Path(d["roots"]).expanduser()
    if not vault.is_absolute() or not roots.is_absolute() or vault.is_symlink() or roots.is_symlink():
        raise IPAError("Invalid trust paths")
    if not vault.is_dir() or not roots.is_file() or roots.stat().st_size>1024*1024 or file_hash(roots)!=d["roots_sha256"]:
        raise IPAError("Trust configuration unavailable")
    return Policy(vault.resolve(strict=True),roots.resolve(strict=True),d["roots_sha256"],d["signer_sha256"],d["team"])

def run(args,timeout=90):
    return subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False)

def successful(r):
    if r.returncode:
        raise IPAError("Signature verification failed")
    return r.stdout

def verified_profile(app,p,local_id,bundle,runner=run,now=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    profile=app/"embedded.mobileprovision"
    if not profile.is_file() or not 0<profile.stat().st_size<=MAX_PLIST:
        raise IPAError("Provisioning profile required")
    openssl=shutil.which("openssl")
    if not openssl:
        raise IPAError("OpenSSL unavailable")
    with tempfile.TemporaryDirectory(prefix="msh-trust-") as tmp:
        root=Path(tmp)
        roots=root/"roots.pem"
        with p.roots.open("rb") as f: raw=f.read(1024*1024+1)
        if len(raw)>1024*1024 or hashlib.sha256(raw).hexdigest()!=p.roots_sha256:
            raise IPAError("Trust roots changed")
        roots.write_bytes(raw)
        signer=root/"signer.pem"
        payload=successful(runner([openssl,"cms","-verify","-inform","DER","-in",str(profile),
            "-CAfile",str(roots),"-no-CApath","-no-CAstore","-purpose","any","-signer",str(signer)]))
        if len(payload)>MAX_PLIST or signer.stat().st_size>65536:
            raise IPAError("Invalid profile")
        certs=x509.load_pem_x509_certificates(signer.read_bytes())
        if len(certs)!=1 or certs[0].fingerprint(hashes.SHA256()).hex()!=p.signer_sha256:
            raise IPAError("Unapproved profile signer")
        d=plistlib.loads(payload)
        if not isinstance(d,dict):
            raise IPAError("Invalid profile")
        expiration=d.get("ExpirationDate")
        if not isinstance(expiration,dt.datetime) or expiration.replace(tzinfo=dt.timezone.utc)<=now:
            raise IPAError("Expired profile")
        ent=d.get("Entitlements")
        devices=d.get("ProvisionedDevices")
        exact=p.team+"."+bundle
        if (not isinstance(devices,list) or local_id not in devices or d.get("ProvisionsAllDevices",False) is not False
            or d.get("TeamIdentifier")!=[p.team] or not isinstance(ent,dict)
            or ent.get("application-identifier")!=exact or ent.get("com.apple.developer.team-identifier")!=p.team
            or ent.get("get-task-allow") is not False):
            raise IPAError("Not an approved registered-device distribution profile")
        prefix=str(root/"cert")
        successful(runner(["/usr/bin/codesign","-d","--extract-certificates="+prefix,str(app)]))
        leaf=Path(prefix+"0").read_bytes()
        if leaf not in d.get("DeveloperCertificates",[]):
            raise IPAError("App signer not authorized by profile")
        cert=x509.load_der_x509_certificate(leaf)
        if not cert.not_valid_before_utc<=now<cert.not_valid_after_utc:
            raise IPAError("App signer expired")
        signed=successful(runner(["/usr/bin/codesign","-d","--entitlements",":-",str(app)]))
        if len(signed)>MAX_PLIST:
            raise IPAError("Invalid signed entitlements")
        actual=plistlib.loads(signed)
        if not isinstance(actual,dict) or actual.get("application-identifier")!=exact or actual.get("com.apple.developer.team-identifier")!=p.team or actual.get("get-task-allow",False) is not False:
            raise IPAError("Signed app identity mismatch")
        # Conservative exact subset: reject wildcard-dependent or unsupported entitlements.
        if any(k not in ent or type(v)!=type(ent[k]) or v!=ent[k] for k,v in actual.items()):
            raise IPAError("Signed entitlements not exact subset")
        # Nested bundles require their own provisioning evaluation; not yet supported.
        if any(x.suffix.lower() in (".appex",".app") for x in app.rglob("*") if x.is_dir()):
            raise IPAError("Nested app or extension not supported")
        if any(x.name=="SC_Info" for x in app.rglob("*")):
            raise IPAError("Store-protected package not supported")

@dataclass(frozen=True)
class InstallResult:
    status: str
    version: str | None=None
    build: str | None=None
    launch_verified: bool=False
    staging_cleanup: str="not_applicable"

def execute(package,local_id,os_version,product,verify,*,owner_confirmed=False,authorized_test=False,
            config=None,catalog=load_packages,query=inventory,inspect_fn=inspect,profile_check=verified_profile,installer=run,
            backend="cli",native_transfer=None,progress=None,journal=None):
    if owner_confirmed is not True or authorized_test is not True:
        raise IPAError("Separate test authorization required")
    if sys.platform!="darwin":
        raise IPAError("Test installer requires macOS")
    if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-"):
        raise IPAError("Invalid USB target")
    if package.method!="adhoc_test" or not isinstance(package.sha256,str) or not HEX.fullmatch(package.sha256) or package not in catalog():
        raise IPAError("Approved ad hoc test package required")
    p=config or policy()
    if progress:progress("preflight")
    if backend not in ("native","cli"):
        raise IPAError("Unknown transport")
    binary=shutil.which("ideviceinstaller") if backend=="cli" else None
    if backend=="cli" and not binary:
        raise IPAError("Installer unavailable")
    verify()
    if query(local_id,package.bundle) is not None:
        return InstallResult("preexisting")
    source=p.vault/(package.sha256+".ipa")
    if source.is_symlink():
        raise IPAError("Unsafe vault entry")
    with tempfile.TemporaryDirectory(prefix="msh-adhoc-") as tmp:
        staged=Path(tmp)/"package.ipa"
        flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
        with os.fdopen(os.open(source,flags),"rb") as inp:
            s=os.fstat(inp.fileno())
            if not stat.S_ISREG(s.st_mode) or not 0<s.st_size<=MAX_ARCHIVE or shutil.disk_usage(tmp).free<s.st_size+64*1024**2:
                raise IPAError("Invalid archive or space")
            with staged.open("xb") as out:
                remaining=MAX_ARCHIVE
                while chunk:=inp.read(1024*1024):
                    remaining-=len(chunk)
                    if remaining<0:raise IPAError("Archive size exceeded")
                    out.write(chunk)
        if file_hash(staged)!=package.sha256:
            raise IPAError("Vault checksum mismatch")
        report=inspect_fn(staged,local_id,os_version,product,owner_confirmed=True,
            expected_sha256=package.sha256,expected_bundle=package.bundle,
            app_check=lambda app,data:profile_check(app,p,local_id,package.bundle))
        if (report.sha256!=package.sha256 or report.bundle!=package.bundle or report.version!=package.version
            or report.build!=package.build or report.catalog_check!="match" or report.hash_check!="matches_reference"
            or report.signature!="local_pass" or report.os_check!="meets_minimum" or report.family_check!="declared"
            or report.profile!="decoded_untrusted" or report.profile_scope!="development_or_adhoc" or report.device_check!="listed"):
            raise IPAError("Package preflight failed")
        if package not in catalog() or file_hash(staged)!=package.sha256:
            raise IPAError("Approval or archive changed")
        verify()
        if query(local_id,package.bundle) is not None:
            return InstallResult("preexisting")
        verify()
        remote=None
        try:
            if backend=="native":
                from .ios_native_transport import transfer
                remote=(native_transfer or transfer)(staged,local_id,package.sha256,verify,
                    lambda:query(local_id,package.bundle) is None,progress=progress,journal=journal)
                rc=0
            else:
                if progress:progress("install")
                # No -n network, upgrade, uninstall, external SINF or metadata.
                rc=installer([binary,"-u",local_id,"-w","install",str(staged)],timeout=600).returncode
            if progress:progress("inventory")
            verify()
            found=query(local_id,package.bundle)
            verify()
        except Exception:
            return InstallResult("uncertain",staging_cleanup="retained_or_unknown" if backend=="native" else "not_applicable")
        if rc==0 and found==(package.version,package.build):
            cleanup="not_applicable"
            if backend=="native":
                from .ios_native_transport import cleanup_verified
                cleanup="cleaned" if cleanup_verified(remote,local_id,package.sha256,staged.stat().st_size,verify,
                    lambda:query(local_id,package.bundle)==found,journal=journal,progress=progress) else "retained_or_unknown"
            return InstallResult("version_observed",*found,staging_cleanup=cleanup)
        return InstallResult("uncertain",*(found or (None,None)),staging_cleanup="retained_or_unknown" if backend=="native" else "not_applicable")

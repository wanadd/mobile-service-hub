"""Read-only assessment of documented local IPA versions for a specific iPhone.
Metadata and past human observations do not establish installation rights.
"""
from dataclasses import dataclass
from pathlib import Path
from .ios_install import load_packages,store_package
from .ios_executor import policy
from .ipa import IPAError,inspect
from .ios_compat import observations
from .ios_dispatch import route
from .station_config import config_dir

@dataclass(frozen=True)
class Candidate:
    package:object
    state:str
    minimum_os:str|None
    observation:str
    channel:str

def vault_for(package,create=False):
    if package.method=="adhoc_test":
        return policy().vault
    root=config_dir()/"ios-archive-vault"
    if create:root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink():raise IPAError("Unsafe archive vault")
    return root if root.is_dir() else None

def assess(packages,local_id,ios,product,verify,*,owner_confirmed=False,vault=None,
           catalog=load_packages,inspector=inspect,history=observations,commercial=False):
    entries=catalog()
    if owner_confirmed is not True or not 1<=len(packages)<=20 or len(set(packages))!=len(packages) or any(p not in entries for p in packages):
        raise IPAError("Select approved entries and confirm consent")
    if vault is not None:
        root=Path(vault).expanduser()
        if root.is_symlink() or not root.is_dir():raise IPAError("Invalid vault")
        root=root.resolve(strict=True)
    else:root=None
    result=[]
    for p in packages:
        verify()
        chosen=root
        if vault is None:
            try:chosen=vault_for(p)
            except (ValueError,OSError,RuntimeError):chosen=None
        channel=route(p,test_policy=bool(chosen),commercial=commercial).mode
        states={r.status for r in history(p) if r.product==product and r.ios==ios and r.method==p.method}
        note=("conflicting_reports" if {"launch_reported_ok","launch_reported_failed"}<=states else
              "reported_failure" if "launch_reported_failed" in states else
              "reported_launch" if "launch_reported_ok" in states else
              "version_observed" if "version_present" in states else "untested")
        state="manual" if p.method!="adhoc_test" else "missing_archive"
        minimum=None
        if chosen is not None and p.sha256 is not None:
            file=chosen/(p.sha256+".ipa")
            if file.exists() or file.is_symlink():
                try:
                    r=inspector(file,local_id,ios,product,owner_confirmed=True,expected_sha256=p.sha256,expected_bundle=p.bundle)
                    minimum=r.minimum_os
                    if r.hash_check!="matches_reference" or r.catalog_check!="match" or (r.bundle,r.version,r.build)!=(p.bundle,p.version,p.build):
                        state="invalid_archive"
                    elif r.os_check=="too_old" or r.family_check=="not_declared":state="incompatible"
                    elif r.os_check!="meets_minimum" or r.family_check!="declared":state="unknown"
                    elif p.method=="adhoc_test":
                        state="preflight_required" if r.signature=="local_pass" and r.device_check=="listed" and r.profile=="decoded_untrusted" and r.profile_scope=="development_or_adhoc" else "preflight_blocked"
                    else:state="archive_metadata_only"
                except (OSError,ValueError,RuntimeError):state="invalid_archive"
        verify()
        if p not in catalog():raise IPAError("Catalog changed")
        result.append(Candidate(p,state,minimum,note,channel))
    # Rank exact historical observations only as an advisory; no automatic selection.
    rank={"preflight_required":0,"archive_metadata_only":1,"manual":2,"unknown":3,"missing_archive":4,
          "preflight_blocked":5,"incompatible":6,"invalid_archive":7}
    return tuple(sorted(result,key=lambda r:(rank[r.state],r.observation in ("reported_failure","conflicting_reports"),r.package.name.casefold())))

def import_approved(source,vault,package,*,owner_confirmed=False,catalog=load_packages):
    if owner_confirmed is not True or package not in catalog():raise IPAError("Approved entry required")
    return store_package(source,vault,package,owner_confirmed=True)

"""In-memory handoff from verified Android or iOS export to either platform."""
from dataclasses import dataclass
from collections import Counter
from pathlib import Path
import re
from .android import AndroidError
from .batch import relative_parts
from .connection import APPLE
from .import_batch import ImportEntry, ImportPlan, safe_relative, import_batch, file_snapshot
from .ios_media import checked as checked_media, MEDIA, MediaError, entry_for, inspect_path, stream_hash


@dataclass(frozen=True)
class MigrationPackage:
    source_id: str
    root: str
    plan: ImportPlan
    source_platform: str = "android"
    target_platform: str = "android"

    def check_target(self, brand, local_id):
        if ("ios" if brand == APPLE else "android") != self.target_platform or not local_id or local_id == self.source_id:
            raise AndroidError("Choose a different phone of the required platform")


def from_export(source_id, plan, report, target_platform="android"):
    if target_platform not in ("android","ios"):
        raise AndroidError("Invalid target platform")
    if not source_id or not plan.entries or report.disconnected or report.copied != len(plan.entries):
        raise AndroidError("Complete the source backup first")
    if len(report.outcomes) != len(plan.entries) or {o.entry for o in report.outcomes} != set(plan.entries):
        raise AndroidError("Backup report mismatch")
    root = Path(report.root)
    if not root.is_absolute() or not root.name.startswith("MobileServiceHub-"):
        raise AndroidError("Invalid backup folder")
    entries = []
    for o in report.outcomes:
        if o.status != "copied" or not re.fullmatch(r"[a-f0-9]{64}", o.sha256):
            raise AndroidError("Backup checksum unavailable")
        relative = "/".join(relative_parts(o.entry.source))
        safe_relative(relative)
        entries.append(ImportEntry(str(root / relative), relative, o.entry.size, o.sha256))
    return MigrationPackage(source_id, str(root), ImportPlan(tuple(entries)), "android", target_platform)


def from_ios_export(source_id, selected, report, target_platform="android"):
    if target_platform not in ("android","ios"):
        raise AndroidError("Invalid target platform")
    if (not source_id or not selected or report.disconnected or
            report.copied != len(selected) or len(report.outcomes) != len(selected) or
            {o.entry for o in report.outcomes} != set(selected)):
        raise AndroidError("Complete the source backup first")
    root = Path(report.root)
    if not root.is_absolute() or not root.name.startswith("MobileServiceHub-iOS-"):
        raise AndroidError("Invalid backup folder")
    entries = []
    for o in report.outcomes:
        if o.status != "copied" or not re.fullmatch(r"[a-f0-9]{64}", o.sha256):
            raise AndroidError("Backup checksum unavailable")
        try:
            relative = str(checked_media(o.entry.path))
        except MediaError as exc:
            raise AndroidError("Invalid media path") from exc
        if Path(relative).suffix.lower() not in MEDIA or type(o.entry.size) is not int or o.entry.size < 0:
            raise AndroidError("Invalid media metadata")
        safe_relative(relative)
        entries.append(ImportEntry(str(root / relative), relative, o.entry.size, o.sha256))
    if len({e.relative.casefold() for e in entries}) != len(entries):
        raise AndroidError("Conflicting filenames")
    return MigrationPackage(source_id, str(root), ImportPlan(tuple(entries)), "ios", target_platform)


def transfer(package, brand, local_id, storage, job, verify, *, owner_confirmed=False):
    if owner_confirmed is not True:
        raise AndroidError("Owner consent required")
    package.check_target(brand, local_id)
    if package.target_platform!="android":
        raise AndroidError("Android import only")
    root = Path(package.root)
    if not root.is_dir() or root.is_symlink() or root.resolve() != root:
        raise AndroidError("Backup folder changed")
    for entry in package.plan.entries:
        path = root / safe_relative(entry.relative)
        if path != Path(entry.source) or path.resolve() != path:
            raise AndroidError("Backup path changed")
    # import_batch rechecks original SHA-256 during private staging.
    return import_batch(storage, package.plan, "Download", job, verify,
                        owner_confirmed=True)


@dataclass(frozen=True)
class GuidedReport:
    checked: int
    total: int
    changed: int
    size: int
    cancelled: bool = False


def check_ios_handoff(package, brand, local_id, job, verify, *, owner_confirmed=False):
    """Verify the original export on PC, not delivery or Photos import."""
    if owner_confirmed is not True or package.target_platform!="ios":
        raise AndroidError("Owner consent and iOS target required")
    package.check_target(brand,local_id)
    root=Path(package.root)
    if not root.is_dir() or root.is_symlink() or root.resolve()!=root:
        raise AndroidError("Backup folder changed")
    if not package.plan.entries or len(package.plan.entries)>10000:
        raise AndroidError("Invalid backup selection")
    checked=changed=size=0
    for entry in package.plan.entries:
        if job.cancel.is_set():
            return GuidedReport(checked,len(package.plan.entries),changed,size,True)
        verify()
        try:
            p=root/safe_relative(entry.relative)
            if p!=Path(entry.source) or p.resolve(strict=True)!=p:
                raise AndroidError("Backup path changed")
            actual=file_snapshot(p)
            if actual!=(entry.size,entry.sha256):
                raise AndroidError("Backup checksum changed")
        except (OSError,AndroidError):
            changed+=1
        else:
            checked+=1
            size+=entry.size
        job.emit(checked+changed,len(package.plan.entries),checked,size,package.plan.bytes)
    verify()
    return GuidedReport(checked,len(package.plan.entries),changed,size,job.cancel.is_set())


@dataclass(frozen=True)
class PresenceReport:
    matched: int
    expected: int
    examined: int
    unreadable: int
    cancelled: bool = False


def verify_ios_presence(package, brand, local_id, afc, candidates, job, verify, *, owner_confirmed=False):
    """Compare selected target DCIM bytes, not causality or Photos import."""
    if owner_confirmed is not True or package.source_platform!="ios" or package.target_platform!="ios":
        raise AndroidError("Owner consent and iOS media route required")
    package.check_target(brand,local_id)
    if not candidates or len(candidates)>10000 or len({e.path for e in candidates})!=len(candidates):
        raise AndroidError("Invalid target selection")
    if not package.plan.entries or len(package.plan.entries)>10000:
        raise AndroidError("Invalid source selection")
    expected=Counter((e.size,e.sha256) for e in package.plan.entries)
    if any(type(size) is not int or size<0 or not re.fullmatch(r"[a-f0-9]{64}",digest)
           for size,digest in expected):
        raise AndroidError("Invalid source digest")
    sizes={size for size,digest in expected}
    matched=examined=unreadable=done_bytes=0
    for e in candidates:
        if job.cancel.is_set():
            return PresenceReport(matched,len(package.plan.entries),examined,unreadable,True)
        verify()
        try:
            path=checked_media(e.path)
            if path.suffix.lower() not in MEDIA or type(e.size) is not int or e.size<0:
                raise MediaError("Invalid media candidate")
            if e.size in sizes:
                if entry_for(e.path,inspect_path(afc,e.path))!=e:
                    raise MediaError("Media changed")
                digest=stream_hash(afc,e)
                if entry_for(e.path,inspect_path(afc,e.path))!=e:
                    raise MediaError("Media changed")
                verify()
                key=(e.size,digest)
                if expected[key]>0:
                    expected[key]-=1
                    matched+=1
                    done_bytes+=e.size
        except (MediaError,OSError,UnicodeError):
            unreadable+=1
        examined+=1
        job.emit(examined,len(candidates),matched,done_bytes,package.plan.bytes)
    verify()
    return PresenceReport(matched,len(package.plan.entries),examined,unreadable,job.cancel.is_set())

"""Verified, consent-gated PC -> Android shared-storage copy."""
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import os
import hashlib
import re
import shutil
import stat
import tempfile
import unicodedata
import uuid

from .android import AndroidError, file_hash
from .android_media import BASE, checked_path, storage_fields
from .batch import MAX_FILES, MAX_DIRECTORIES, MAX_DEPTH, RESERVE_BYTES, relative_parts

TARGETS = ("Pictures", "Movies", "Music", "Documents", "Download")


@dataclass(frozen=True)
class ImportEntry:
    source: str
    relative: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ImportPlan:
    entries: tuple

    @property
    def bytes(self):
        return sum(e.size for e in self.entries)


@dataclass(frozen=True)
class ImportOutcome:
    entry: ImportEntry
    status: str
    reason: str = ""


@dataclass(frozen=True)
class ImportReport:
    root: str
    outcomes: tuple
    disconnected: bool = False

    @property
    def copied(self):
        return sum(o.status == "copied" for o in self.outcomes)


def safe_relative(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or path.as_posix() != value or ".." in path.parts or not path.parts:
        raise AndroidError("Invalid filename")
    relative_parts(str(BASE / "Download" / path))
    if len(path.parts) > MAX_DEPTH + 1:
        raise AndroidError("Folder depth limit exceeded")
    return path


def file_snapshot(path):
    if path.is_symlink():
        raise AndroidError("Only regular files allowed")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, flags), "rb") as stream:
        first = os.fstat(stream.fileno())
        if not stat.S_ISREG(first.st_mode):
            raise AndroidError("Only regular files allowed")
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        last = os.fstat(stream.fileno())
    if (first.st_dev, first.st_ino, first.st_size, first.st_mtime_ns) != (last.st_dev, last.st_ino, last.st_size, last.st_mtime_ns):
        raise AndroidError("Local file changed")
    return last.st_size, digest.hexdigest()


def prepare_import(paths, *, owner_confirmed=False):
    """Read local selection only, no phone writes."""
    if owner_confirmed is not True:
        raise AndroidError("Owner consent required")
    if not paths or len(paths) > MAX_FILES:
        raise AndroidError("Invalid selection")
    pending = []
    for value in paths:
        raw = Path(value).expanduser()
        if raw.is_symlink():
            raise AndroidError("Symbolic links not supported")
        p = raw.resolve(strict=True)
        if p == p.parent:
            raise AndroidError("Choose a specific folder")
        pending.append((p, p.name, 0))
    seen_dirs = set()
    seen_files = set()
    names = {}
    file_names = set()
    entries = []
    while pending:
        path, relative, depth = pending.pop()
        safe_relative(relative)
        if path.is_symlink():
            raise AndroidError("Symbolic links not supported")
        if path.is_dir():
            if path in seen_dirs:
                continue
            seen_dirs.add(path)
            if len(seen_dirs) > MAX_DIRECTORIES or depth > MAX_DEPTH:
                raise AndroidError("Folder limit exceeded")
            for child in path.iterdir():
                if len(pending) >= MAX_FILES + MAX_DIRECTORIES:
                    raise AndroidError("Selection limit exceeded")
                pending.append((child, relative + "/" + child.name, depth + 1))
            continue
        if path in seen_files:
            continue
        seen_files.add(path)
        if len(seen_files) > MAX_FILES:
            raise AndroidError("File limit exceeded")
        parts = safe_relative(relative).parts
        for index in range(1, len(parts) + 1):
            prefix = parts[:index]
            key = tuple(unicodedata.normalize("NFC", p).casefold() for p in prefix)
            old = names.get(key)
            if old is not None and old != prefix:
                raise AndroidError("Conflicting filenames")
            names[key] = prefix
        if relative in file_names:
            raise AndroidError("Conflicting filenames")
        file_names.add(relative)
        size, digest = file_snapshot(path)
        entries.append(ImportEntry(str(path), relative, size, digest))
    return ImportPlan(tuple(sorted(entries, key=lambda e: e.relative)))


def free_bytes(storage, target):
    return storage_fields(storage.shell("df", "-k", str(target)))["available_bytes"]


def stage_file(entry, destination):
    """Stage a private copy and reject a changed source before any push."""
    source = Path(entry.source)
    if source.is_symlink():
        raise AndroidError("Local file changed")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(source, flags)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != entry.size:
            raise AndroidError("Local file changed")
        with destination.open("xb") as out:
            shutil.copyfileobj(stream, out, 1024 * 1024)
    if destination.stat().st_size != entry.size or file_hash(destination) != entry.sha256:
        raise AndroidError("Local file changed")


def ensure_absent(storage, path):
    storage.shell("test", "!", "-e", str(path))
    storage.shell("test", "!", "-L", str(path))


def import_batch(storage, plan, category, job, verify, *, owner_confirmed=False):
    if owner_confirmed is not True:
        raise AndroidError("Owner consent required")
    if category not in TARGETS or not plan.entries or len(plan.entries) > MAX_FILES:
        raise AndroidError("Invalid import selection")
    relative_names = set()
    for entry in plan.entries:
        parts = safe_relative(entry.relative)
        key = unicodedata.normalize("NFC", str(parts)).casefold()
        if key in relative_names or type(entry.size) is not int or entry.size < 0 or not re.fullmatch(r"[a-f0-9]{64}", entry.sha256):
            raise AndroidError("Invalid import plan")
        relative_names.add(key)
    verify()
    target = storage.checked_remote(str(BASE / category), "-d")
    if free_bytes(storage, target) < plan.bytes + RESERVE_BYTES:
        raise AndroidError("Not enough free space on phone")
    if shutil.disk_usage(tempfile.gettempdir()).free < max(e.size for e in plan.entries) + RESERVE_BYTES:
        raise AndroidError("Not enough local staging space")
    if job.cancel.is_set():
        return ImportReport("", tuple(ImportOutcome(e, "pending", "cancelled") for e in plan.entries))
    verify()
    root = target / ("MobileServiceHub-" + uuid.uuid4().hex)
    storage.shell("mkdir", str(root))
    storage.checked_remote(str(root), "-d")
    created = {root}
    outcomes = []
    verified = copied = 0
    disconnected = False
    for entry in plan.entries:
        if disconnected or job.cancel.is_set():
            outcomes.append(ImportOutcome(entry, "pending", "connection" if disconnected else "cancelled"))
            continue
        try:
            verify()
        except Exception:
            disconnected = True
            outcomes.append(ImportOutcome(entry, "pending", "connection"))
            continue
        phase = "local"
        try:
            if free_bytes(storage, target) < entry.size + RESERVE_BYTES:
                raise AndroidError("Not enough free space on phone")
            if shutil.disk_usage(tempfile.gettempdir()).free < entry.size + RESERVE_BYTES:
                raise AndroidError("Not enough local staging space")
            with tempfile.TemporaryDirectory(prefix="msh-import-") as temp:
                staged = Path(temp) / "original"
                stage_file(entry, staged)
                verify()
                parent = root
                storage.checked_remote(str(parent), "-d")
                parts = safe_relative(entry.relative).parts
                for part in parts[:-1]:
                    parent = parent / part
                    if parent not in created:
                        storage.shell("mkdir", str(parent))
                        created.add(parent)
                    storage.checked_remote(str(parent), "-d")
                storage.checked_remote(str(parent), "-d")
                final = parent / parts[-1]
                checked_path(str(final))
                ensure_absent(storage, final)
                partial = parent / (".msh-" + uuid.uuid4().hex + ".partial")
                ensure_absent(storage, partial)
                phase = "remote"
                storage.device.adb("push", str(staged), str(partial), timeout=600)
                storage.checked_remote(str(partial), "-f")
                if storage.remote_hash(partial) != entry.sha256:
                    raise AndroidError("Checksum mismatch")
                verify()
                ensure_absent(storage, final)
                # -n never overwrites a destination. Check the source disappeared.
                storage.shell("mv", "-n", "-T", str(partial), str(final))
                ensure_absent(storage, partial)
                storage.checked_remote(str(final), "-f")
                if storage.remote_hash(final) != entry.sha256:
                    raise AndroidError("Checksum mismatch")
            outcomes.append(ImportOutcome(entry, "copied"))
            copied += 1
            verified += entry.size
        except (AndroidError, OSError) as exc:
            reason = "space" if "space" in str(exc) else "changed" if "changed" in str(exc) else "integrity" if "Checksum" in str(exc) else "io"
            # Once remote transfer starts, a partial file may remain. Do not
            # auto-delete or retry a potentially completed publication.
            outcomes.append(ImportOutcome(entry, "failed", reason if phase == "local" else "inspect"))
        except Exception:
            disconnected = True
            outcomes.append(ImportOutcome(entry, "failed", "inspect" if phase == "remote" else "connection"))
        job.emit(len(outcomes), len(plan.entries), copied, verified, plan.bytes)
        try:
            verify()
        except Exception:
            disconnected = True
    return ImportReport(str(root), tuple(outcomes), disconnected)

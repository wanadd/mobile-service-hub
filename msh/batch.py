"""Bounded, local batch export. No overwrite, no device writes."""
from dataclasses import dataclass
from pathlib import Path
from queue import SimpleQueue
from threading import Event
import re
import shutil
import tempfile
import unicodedata

from .android import AndroidError
from .android_media import BASE, checked_path

MAX_FILES = 10000
MAX_DIRECTORIES = 2000
MAX_DEPTH = 24
RESERVE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class Entry:
    source: str
    size: int


@dataclass(frozen=True)
class Plan:
    entries: tuple

    @property
    def bytes(self):
        return sum(e.size for e in self.entries)


@dataclass(frozen=True)
class Outcome:
    entry: Entry
    status: str
    reason: str = ""
    sha256: str = ""


@dataclass(frozen=True)
class Report:
    root: str
    outcomes: tuple
    disconnected: bool = False

    @property
    def copied(self):
        return sum(o.status == "copied" for o in self.outcomes)

    @property
    def remaining(self):
        return Plan(tuple(o.entry for o in self.outcomes if o.status != "copied"))


class Job:
    def __init__(self):
        self.cancel = Event()
        self.progress = SimpleQueue()

    def emit(self, processed, total, copied, verified_bytes, total_bytes):
        self.progress.put((processed, total, copied, verified_bytes, total_bytes))


def relative_parts(source):
    parts = checked_path(source).relative_to(BASE).parts
    for part in parts:
        if (part.endswith((" ", ".")) or any(c in part for c in '<>:"|?*')
                or re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", part, re.I)):
            raise AndroidError("Filename incompatible with destination")
    return parts


def remote_size(storage, source):
    path = storage.checked_remote(source, "-f")
    value = storage.shell("stat", "-c", "%s", str(path))
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise AndroidError("File size unavailable")
    return int(value)


def prepare(storage, selections, verify, *, owner_confirmed=False):
    if not owner_confirmed:
        raise AndroidError("Owner consent required")
    if not selections or len(selections) > MAX_FILES:
        raise AndroidError("Invalid selection")
    pending = [(str(checked_path(path)), kind, 0) for path, kind in selections]
    seen_dirs, seen_files, names = set(), set(), {}
    entries = []
    while pending:
        verify()
        path, kind, depth = pending.pop()
        if depth > MAX_DEPTH:
            raise AndroidError("Folder nesting limit exceeded")
        if kind == "directory":
            if path in seen_dirs:
                continue
            seen_dirs.add(path)
            if len(seen_dirs) > MAX_DIRECTORIES:
                raise AndroidError("Folder limit exceeded")
            children = storage.list_files(path, owner_confirmed=True)
            if len(pending) + len(children) > MAX_FILES + MAX_DIRECTORIES:
                raise AndroidError("Selection limit exceeded")
            pending.extend((child["path"], child["kind"], depth + 1) for child in children)
        elif kind == "file":
            if path in seen_files:
                continue
            seen_files.add(path)
            if len(seen_files) > MAX_FILES:
                raise AndroidError("File limit exceeded")
            parts = relative_parts(path)
            for depth in range(1, len(parts) + 1):
                prefix = parts[:depth]
                key = tuple(unicodedata.normalize("NFC", p).casefold() for p in prefix)
                if key in names and names[key] != prefix:
                    raise AndroidError("Conflicting filenames")
                names[key] = prefix
            entries.append(Entry(path, remote_size(storage, path)))
        else:
            raise AndroidError("Unknown selection")
    verify()
    return Plan(tuple(sorted(entries, key=lambda e: e.source)))


def destination_path(root, source):
    parts = relative_parts(source)
    parent = root
    for part in parts[:-1]:
        parent = parent / part
        parent.mkdir(mode=0o700, exist_ok=True)
        if parent.is_symlink() or not parent.is_dir() or parent.resolve() != parent:
            raise AndroidError("Unsafe destination folder")
    return parent / parts[-1]


def copy_batch(storage, plan, directory, job, verify, *, owner_confirmed=False,
               retry_root=None):
    if not owner_confirmed:
        raise AndroidError("Owner consent required")
    if not plan.entries or len(plan.entries) > MAX_FILES:
        raise AndroidError("No files selected")
    if len({e.source for e in plan.entries}) != len(plan.entries):
        raise AndroidError("Duplicate files")
    for e in plan.entries:
        relative_parts(e.source)
        if not isinstance(e.size, int) or e.size < 0:
            raise AndroidError("Invalid file size")
    verify()
    parent = Path(directory).expanduser().resolve(strict=True)
    if not parent.is_dir():
        raise AndroidError("Choose a folder")
    if shutil.disk_usage(parent).free < plan.bytes + RESERVE_BYTES:
        raise AndroidError("Not enough free space")
    if retry_root is None:
        root = Path(tempfile.mkdtemp(prefix="MobileServiceHub-", dir=parent))
    else:
        root = Path(retry_root)
        if (root.parent != parent or not root.name.startswith("MobileServiceHub-")
                or root.is_symlink() or not root.is_dir() or root.resolve() != root):
            raise AndroidError("Unsafe retry destination")
    outcomes = []
    done_bytes = copied = 0
    disconnected = False
    for e in plan.entries:
        if job.cancel.is_set() or disconnected:
            outcomes.append(Outcome(e, "pending", "connection" if disconnected else "cancelled"))
            continue
        try:
            verify()
        except Exception:
            disconnected = True
            outcomes.append(Outcome(e, "pending", "connection"))
            continue
        try:
            if remote_size(storage, e.source) != e.size:
                raise AndroidError("File size changed")
            if shutil.disk_usage(root).free < e.size + RESERVE_BYTES:
                raise AndroidError("Not enough free space")
            dest = destination_path(root, e.source)
            result = storage.export(e.source, dest, owner_confirmed=True)
            if result.get("verified") is not True or result.get("bytes") != e.size:
                # A published copy may exist; never overwrite it on retry.
                raise AndroidError("Copy size not confirmed")
            outcomes.append(Outcome(e, "copied", sha256=result.get("sha256", "")))
            copied += 1
            done_bytes += e.size
        except (AndroidError, OSError) as exc:
            message = str(exc)
            if "free space" in message:
                reason = "space"
            elif "size changed" in message:
                reason = "changed"
            elif "already exists" in message or isinstance(exc, FileExistsError):
                reason = "exists"
            elif "checksum" in message or "not confirmed" in message or "File changed" in message:
                reason = "integrity"
            else:
                reason = "io"
            outcomes.append(Outcome(e, "failed", reason))
        job.emit(len(outcomes), len(plan.entries), copied, done_bytes, plan.bytes)
        try:
            verify()
        except Exception:
            disconnected = True
    return Report(str(root), tuple(outcomes), disconnected)

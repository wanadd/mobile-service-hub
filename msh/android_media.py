"""Local, consent-gated access to Android shared storage."""
import os
import re
import shlex
import tempfile
from pathlib import Path, PurePosixPath

from .android import AndroidError, file_hash

BASE = PurePosixPath("/storage/emulated/0")
ROOTS = ("DCIM", "Pictures", "Movies", "Download", "Music", "Documents")
MAX_ENTRIES = 10000


def checked_path(value):
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127
                                        for c in value) or "\\" in value:
        raise AndroidError("Invalid shared storage path")
    path = PurePosixPath(value)
    if path.as_posix() != value or ".." in path.parts:
        raise AndroidError("Path must be canonical")
    try:
        relative = path.relative_to(BASE)
    except ValueError as exc:
        raise AndroidError("Outside shared storage") from exc
    if not relative.parts or relative.parts[0] not in ROOTS:
        raise AndroidError("Folder not allowed")
    return path


def battery_fields(raw):
    # Only parse the current state, not manufacturer event logs.
    raw = raw.split("\n[", 1)[0]
    fields = {}
    for key in ("level", "scale", "temperature", "voltage", "status", "health"):
        match = re.search(r"^\s*" + key + r":\s*(-?\d+)\s*$", raw, re.M)
        if match:
            fields[key] = int(match[1])
    level, scale = fields.get("level"), fields.get("scale")
    return {"charge_percent": round(level * 100 / scale, 1)
            if level is not None and scale and 0 <= level <= scale else None,
            "temperature_c": fields["temperature"] / 10
            if "temperature" in fields else None,
            "voltage_mv": fields.get("voltage"),
            "status_code": fields.get("status"),
            "health_status_code": fields.get("health"),
            "capacity_health_percent": None}


def storage_fields(raw):
    rows = raw.splitlines()
    for row in reversed(rows):
        match = re.fullmatch(r".+?\s+(\d+)\s+(\d+)\s+(\d+)\s+\d+%\s+.+", row)
        if match:
            total, used, free = (int(v) * 1024 for v in match.groups())
            return {"total_bytes": total, "used_bytes": used, "available_bytes": free}
    raise AndroidError("Storage statistics unavailable")


class SharedStorage:
    def __init__(self, device):
        self.device = device

    def shell(self, *args, timeout=30):
        return self.device.adb("shell", " ".join(shlex.quote(a) for a in args),
                               timeout=timeout)

    def checked_remote(self, value, kind):
        path = checked_path(value)
        resolved = self.shell("realpath", str(path))
        if resolved != str(path):
            raise AndroidError("Remote path is redirected or inaccessible")
        self.shell("test", kind, str(path))
        return path

    def diagnostics(self):
        self.device.require_device()
        return {"battery": battery_fields(self.shell("dumpsys", "battery")),
                "storage": storage_fields(self.shell("df", "-k", str(BASE))),
                "package_count": len(self.device.packages())}

    def roots(self):
        self.device.require_device()
        results = {}
        for name in ROOTS:
            try:
                self.checked_remote(str(BASE / name), "-d")
                results[name] = True
            except AndroidError:
                results[name] = False
        return results

    def list_files(self, value, *, owner_confirmed=False):
        if not owner_confirmed:
            raise AndroidError("Owner consent required to list personal files")
        self.device.require_device()
        parent = self.checked_remote(value, "-d")
        result = []
        for flag, kind in (("d", "directory"), ("f", "file")):
            raw = self.shell("find", str(parent), "-mindepth", "1",
                             "-maxdepth", "1", "-type", flag, "-print0")
            if raw and not raw.endswith("\0"):
                raise AndroidError("Incomplete directory listing")
            for item in raw.split("\0"):
                if not item:
                    continue
                path = checked_path(item)
                if path.parent != parent or "\ufffd" in item:
                    raise AndroidError("Unexpected or undecodable directory entry")
                result.append({"name": path.name, "path": str(path), "kind": kind})
                if len(result) > MAX_ENTRIES:
                    raise AndroidError("Too many directory entries")
        return sorted(result, key=lambda item: (item["kind"], item["name"].casefold()))

    def remote_hash(self, path):
        output = self.shell("sha256sum", str(path), timeout=300)
        match = re.match(r"^([a-fA-F0-9]{64})\s+", output)
        if not match:
            raise AndroidError("Remote checksum unavailable")
        return match[1].lower()

    def export(self, value, destination, *, owner_confirmed=False):
        if not owner_confirmed:
            raise AndroidError("Owner consent required to copy personal files")
        self.device.require_device()
        path = self.checked_remote(value, "-f")
        dest = Path(destination).expanduser()
        parent = dest.parent.resolve(strict=True)
        dest = parent / dest.name
        if dest.exists() or dest.is_symlink():
            raise AndroidError("Destination already exists")
        before = self.remote_hash(path)
        with tempfile.TemporaryDirectory(prefix=".msh-export-", dir=parent) as tmp:
            staged = Path(tmp) / "original"
            self.device.adb("pull", str(path), str(staged), timeout=600)
            if not staged.is_file() or staged.is_symlink():
                raise AndroidError("Copy did not produce a regular file")
            self.checked_remote(value, "-f")
            after = self.remote_hash(path)
            if before != after or file_hash(staged) != before:
                raise AndroidError("File changed or checksum mismatch")
            size = staged.stat().st_size
            staged.chmod(0o600)
            # Publish only a verified file; never overwrite an existing file.
            os.link(staged, dest)
        return {"bytes": size, "sha256": before, "verified": True}

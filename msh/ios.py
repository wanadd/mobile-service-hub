"""Read-only iOS diagnostics over the selected USB lockdown connection."""
import re
import subprocess
from .devices import run


class IOSError(RuntimeError):
    pass


DISK = "com.apple.disk_usage"
BATTERY = "com.apple.mobile.battery"
IDENTIFIER = re.compile(r"[A-Za-z0-9-]{8,80}")
PRODUCT = re.compile(r"(iPhone|iPad|iPod)\d+,\d+")
VERSION = re.compile(r"\d+(?:\.\d+){0,3}")


def integer(value, maximum):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        number = int(value)
        if number <= maximum:
            return number
    return None


def boolean(value):
    return {"true": True, "false": False, "1": True, "0": False}.get(value.lower()) if isinstance(value, str) else None


class IOS:
    def __init__(self, local_id, runner=run):
        if not isinstance(local_id, str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-"):
            raise IOSError("Invalid iOS identifier")
        self.local_id = local_id
        self.run = runner

    def key(self, name, domain=None, *, required=False):
        args = ["ideviceinfo", "-u", self.local_id]
        if domain:
            args += ["-q", domain]
        args += ["-k", name]
        try:
            value = self.run(args).strip()
        except (OSError, subprocess.SubprocessError):
            if required:
                raise IOSError("iOS information unavailable") from None
            return None
        if not value or len(value) > 128 or not value.isprintable():
            if required:
                raise IOSError("iOS information unavailable")
            return None
        return value

    def diagnostics(self):
        model = self.key("ProductType", required=True)
        version = self.key("ProductVersion", required=True)
        if not PRODUCT.fullmatch(model) or not VERSION.fullmatch(version):
            raise IOSError("Unexpected iOS identity")
        build = self.key("BuildVersion")
        if build and not re.fullmatch(r"[0-9A-Za-z]+", build):
            build = None
        charge = integer(self.key("BatteryCurrentCapacity", BATTERY), 100)
        charging = boolean(self.key("BatteryIsCharging", BATTERY))
        external = boolean(self.key("ExternalConnected", BATTERY))
        total = integer(self.key("TotalDataCapacity", DISK), 2**63-1)
        free = integer(self.key("TotalDataAvailable", DISK), 2**63-1)
        if total == 0:
            total = None
        if total is not None and free is not None and free > total:
            total = free = None
        used = total-free if total is not None and free is not None else None
        return {"device": {"manufacturer": "Apple", "model": model, "os": version,
                           "platform": "ios", "build": build},
                "battery": {"charge_percent": charge, "charging": charging,
                            "external_power": external, "temperature_c": None,
                            "capacity_health_percent": None},
                "storage": {"total_bytes": total, "available_bytes": free, "used_bytes": used},
                "package_count": None}

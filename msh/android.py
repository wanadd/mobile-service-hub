"""Local Android operations; never transmits device IDs or private data."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
SERIAL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
SHA256 = re.compile(r"[a-fA-F0-9]{64}")


class AndroidError(RuntimeError):
    pass


def execute(args, timeout=30):
    binary = shutil.which(args[0])
    if not binary:
        raise AndroidError("Missing tool: " + args[0])
    try:
        result = subprocess.run([binary, *args[1:]], capture_output=True,
                                text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AndroidError("Tool unavailable or timed out: " + args[0]) from exc
    if result.returncode:
        # Do not expose potentially private device paths or shell output.
        raise AndroidError("Tool failed: " + args[0])
    return result.stdout.strip()


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Android:
    def __init__(self, serial, runner=execute):
        if not SERIAL.fullmatch(serial) or serial.startswith("-"):
            raise AndroidError("Invalid device identifier")
        self.serial = serial
        self.run = runner

    def adb(self, *args, timeout=30):
        return self.run(["adb", "-s", self.serial, *args], timeout=timeout)

    def require_device(self):
        if self.adb("get-state") != "device":
            raise AndroidError("Device is not connected and authorized")

    def info(self):
        self.require_device()
        properties = {"model": "ro.product.model",
                      "manufacturer": "ro.product.manufacturer",
                      "os": "ro.build.version.release",
                      "sdk": "ro.build.version.sdk"}
        return {key: self.adb("shell", "getprop", value)[:100]
                for key, value in properties.items()}

    def packages(self):
        self.require_device()
        result = {}
        for line in self.adb("shell", "pm", "list", "packages",
                             "--user", "0", "--show-versioncode").splitlines():
            match = re.fullmatch(r"package:(\S+)\s+versionCode:(\d+)\s*", line)
            if match and PACKAGE.fullmatch(match[1]):
                result[match[1]] = int(match[2])
        return result

    def install(self, apk, expected_sha256, *, owner_confirmed=False, expected_package=None,
                expected_version=None, before_install=lambda: None):
        if not owner_confirmed:
            raise AndroidError("Owner consent required")
        if not SHA256.fullmatch(expected_sha256):
            raise AndroidError("Expected SHA-256 must be provided")
        source = Path(apk).resolve(strict=True)
        if not source.is_file() or source.suffix.lower() != ".apk":
            raise AndroidError("A single APK file is required")
        # Stage an immutable-for-this-process copy to prevent changing the
        # original between inspection and installation.
        with tempfile.TemporaryDirectory(prefix="msh-apk-") as temp:
            staged = Path(temp) / "package.apk"
            shutil.copyfile(source, staged)
            if file_hash(staged) != expected_sha256.lower():
                raise AndroidError("APK hash mismatch")
            self.run(["apksigner", "verify", str(staged)], timeout=60)
            package = self.run(["apkanalyzer", "manifest", "application-id",
                                str(staged)], timeout=60)
            version = self.run(["apkanalyzer", "manifest", "version-code",
                                str(staged)], timeout=60)
            if not PACKAGE.fullmatch(package) or not version.isdecimal():
                raise AndroidError("Invalid APK metadata")
            version = int(version)
            if expected_package is not None and package != expected_package:
                raise AndroidError("APK package mismatch")
            if expected_version is not None and version != expected_version:
                raise AndroidError("APK version mismatch")
            before = self.packages()
            if package in before:
                raise AndroidError("Package already present; updates not enabled")
            before_install()
            response = self.adb("install", "-R", "--user", "0", str(staged), timeout=300)
            if "Success" not in response.splitlines():
                raise AndroidError("Installation result not confirmed")
            if self.packages().get(package) != version:
                raise AndroidError("Installed version not confirmed; reconcile on device")
            return {"package": package, "version_code": version,
                    "installation_verified": True, "launch_verified": False}


def main():
    parser = argparse.ArgumentParser(description="Local Android service pilot")
    parser.add_argument("--serial", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("info")
    sub.add_parser("packages")
    sub.add_parser("diagnostics")
    sub.add_parser("roots")
    listing = sub.add_parser("files")
    listing.add_argument("path")
    listing.add_argument("--owner-confirmed", action="store_true")
    export = sub.add_parser("export")
    export.add_argument("path")
    export.add_argument("destination")
    export.add_argument("--owner-confirmed", action="store_true")
    install = sub.add_parser("install")
    install.add_argument("apk")
    install.add_argument("--sha256", required=True)
    install.add_argument("--owner-confirmed", action="store_true")
    args = parser.parse_args()
    try:
        device = Android(args.serial)
        if args.command == "install":
            result = device.install(args.apk, args.sha256,
                                    owner_confirmed=args.owner_confirmed)
        elif args.command in ("diagnostics", "roots", "files", "export"):
            from .android_media import SharedStorage
            storage = SharedStorage(device)
            if args.command == "files":
                result = storage.list_files(args.path, owner_confirmed=args.owner_confirmed)
            elif args.command == "export":
                result = storage.export(args.path, args.destination,
                                        owner_confirmed=args.owner_confirmed)
            else:
                result = getattr(storage, args.command)()
        else:
            result = getattr(device, args.command)()
    except (AndroidError, OSError) as exc:
        parser.exit(1, "Operation not confirmed: " + str(exc) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    # Keep the same AndroidError class for modules imported by the CLI.
    from .android import main as module_main
    module_main()

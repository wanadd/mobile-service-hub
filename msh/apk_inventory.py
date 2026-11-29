"""Read-only private APK inventory; receipts never grant distribution rights."""
import argparse
import json
from pathlib import Path
import re
from .android import PACKAGE, AndroidError, file_hash
from .apk_intake import LIMIT, inspect
from .station_config import config_dir

MAX_ENTRIES = 2000
MAX_BYTES = 20 * 1024**3
HASH = re.compile(r"[a-f0-9]{64}")


def _private_directory(path):
    import os
    if path.is_symlink() or not path.is_dir() or path.resolve() != path.absolute():
        raise AndroidError("Unsafe intake directory")
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise AndroidError("Private intake directory required")


def _entry(apk, verify):
    receipt = apk.with_suffix(".json")
    if apk.is_symlink() or not apk.is_file() or not 0 < apk.stat().st_size <= LIMIT:
        raise AndroidError("Unsafe APK")
    if receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size > 16384:
        raise AndroidError("Missing or unsafe receipt")
    data = json.loads(receipt.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise AndroidError("Invalid receipt")
    package, code, digest = (data.get(key) for key in ("package", "version_code", "sha256"))
    signers = data.get("observed_signers_sha256")
    if (not isinstance(package, str) or len(package) > 200 or not PACKAGE.fullmatch(package)
            or type(code) is not int or not 0 < code <= 2**63-1
            or not isinstance(digest, str) or not HASH.fullmatch(digest)
            or not isinstance(signers, list) or not 1 <= len(signers) <= 16
            or any(not isinstance(s, str) or not HASH.fullmatch(s) for s in signers)
            or type(data.get("bytes")) is not int or data["bytes"] != apk.stat().st_size):
        raise AndroidError("Invalid receipt fields")
    stem = f"{code}-{digest}"
    expected = f"{package}-{stem}" if apk.parent.name == "local" else stem
    if apk.stem != expected or file_hash(apk) != digest:
        raise AndroidError("Archive content or name mismatch")
    if verify is not None:
        checked = verify(apk, package)
        for key in ("package", "version_code", "version_name", "min_sdk", "sha256", "bytes"):
            if checked.get(key) != data.get(key):
                raise AndroidError("Reinspection mismatch")
        if set(checked.get("observed_signers_sha256", [])) != set(signers):
            raise AndroidError("Signer observation mismatch")
    return {"package": package, "version_code": code, "sha256": digest,
            "bytes": data["bytes"], "observed_signers_sha256": sorted(set(signers)),
            "status": "signature_reverified" if verify is not None else "hash_verified",
            "publisher_pin_verified": False, "redistribution_authorized": False,
            "approved": False}


def inventory(root, *, verify=None):
    root = Path(root).absolute()
    if not root.exists() and not root.is_symlink():
        return {"schema": 1, "requested": 0, "verified": 0, "results": []}
    _private_directory(root)
    folders = []
    for folder in root.iterdir():
        if len(folders) >= MAX_ENTRIES:
            raise AndroidError("Inventory limit exceeded")
        _private_directory(folder)
        folders.append(folder)
    apks = []
    total = 0
    for folder in sorted(folders):
        for apk in folder.glob("*.apk"):
            if len(apks) >= MAX_ENTRIES:
                raise AndroidError("Inventory limit exceeded")
            if not apk.is_symlink() and apk.is_file():
                total += apk.stat().st_size
            if total > MAX_BYTES:
                raise AndroidError("Inventory byte limit exceeded")
            apks.append(apk)
    rows = []
    for apk in sorted(apks):
        try:
            rows.append(_entry(apk, verify))
        except (OSError, ValueError, TypeError, AndroidError, KeyError) as exc:
            rows.append({"status": "not_verified", "error_type": type(exc).__name__,
                         "approved": False, "publisher_pin_verified": False,
                         "redistribution_authorized": False})
    return {"schema": 1, "requested": len(rows),
            "verified": sum(row["status"] != "not_verified" for row in rows), "results": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reverify-signatures", action="store_true")
    args = parser.parse_args()
    result = inventory(config_dir()/"apk-intake", verify=inspect if args.reverify_signatures else None)
    print(json.dumps(result, indent=2))
    return int(result["verified"] != result["requested"])


if __name__ == "__main__":
    raise SystemExit(main())

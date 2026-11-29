"""Offline operator evidence, bound to a specific APK; not legal attestation."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import os
from .android import PACKAGE
from .core import Denied

PREFIX = "apk-review-v1:"
HASH = re.compile(r"[a-f0-9]{64}")
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,95}")
FIELDS = {"schema", "package", "version", "build", "sha256", "signers",
          "publisher_ref", "rights_ref", "scope"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


def validate(record, app, version, build, sha256):
    if not isinstance(record, dict) or set(record) != FIELDS or type(record["schema"]) is not int or record["schema"] != 1:
        raise ValueError("Invalid evidence schema")
    if (not isinstance(app,str) or not PACKAGE.fullmatch(app) or
            not isinstance(build,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",build) or int(build)>2**63-1 or
            not isinstance(sha256,str) or not HASH.fullmatch(sha256) or
            (record["package"],record["version"],record["build"],record["sha256"])!=(app,version,build,sha256)):
        raise ValueError("Evidence does not identify this APK version")
    pins=record["signers"]
    if (not isinstance(pins,list) or not 1<=len(pins)<=16 or
            any(not isinstance(p,str) or not HASH.fullmatch(p) for p in pins) or len(set(pins))!=len(pins)):
        raise ValueError("Independent signer fingerprint set required")
    for key in ("publisher_ref","rights_ref"):
        ref=record[key]
        if not isinstance(ref,str) or not REF.fullmatch(ref) or "://" in ref:
            raise ValueError("Use a private document reference, not a URL or credential")
    if record["scope"]!="repository_distribution":
        raise Denied("Repository distribution rights must be documented")
    return dict(record,signers=sorted(pins))


def verify_staged(path, record, inspector=None):
    if inspector is None:
        from .apk_intake import inspect
        inspector=inspect
    actual=inspector(path,record["package"])
    if (actual["package"],actual["version_name"],str(actual["version_code"]),actual["sha256"])!=(record["package"],record["version"],record["build"],record["sha256"]) or sorted(actual["observed_signers_sha256"])!=record["signers"]:
        raise Denied("APK signature or metadata differs from reviewed evidence")


def provenance(record):
    return PREFIX+canonical({"evidence_sha256":digest(record),"signer_set_sha256":digest(record["signers"]),
        "publisher_ref":record["publisher_ref"],"rights_ref":record["rights_ref"]})


def summary(source):
    if not isinstance(source,str) or not source.startswith(PREFIX):return None
    try:
        data=json.loads(source[len(PREFIX):])
        if set(data)!={"evidence_sha256","signer_set_sha256","publisher_ref","rights_ref"}:return None
        if not all(isinstance(data[k],str) and HASH.fullmatch(data[k]) for k in ("evidence_sha256","signer_set_sha256")):return None
        if not all(isinstance(data[k],str) and REF.fullmatch(data[k]) and "://" not in data[k] for k in ("publisher_ref","rights_ref")):return None
        return data
    except (ValueError,TypeError):return None


def read_record(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=16384:
        raise ValueError("Invalid evidence file")
    def unique(items):
        result={}
        for key,value in items:
            if key in result:raise ValueError("Duplicate evidence field")
            result[key]=value
        return result
    return json.loads(path.read_text(encoding="utf-8"),object_pairs_hook=unique)


def main():
    from .commercial import Commercial
    from .distribution import import_release
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True);p.add_argument("apk",type=Path);p.add_argument("review",type=Path)
    p.add_argument("--distribution-confirmed",action="store_true",required=True)
    a=p.parse_args();record=read_record(a.review)
    record=validate(record,record["package"],record["version"],record["build"],record["sha256"])
    os.umask(0o077)
    print(import_release(Commercial(a.db),a.apk,record["package"],record["version"],record["build"],"apk",record["sha256"],"documented APK review",confirmed=a.distribution_confirmed,android_review=record))


if __name__=="__main__":main()

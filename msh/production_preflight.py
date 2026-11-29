"""Read-only production readiness report. Never starts services or grants access."""
import argparse
import json
import re
from pathlib import Path

from . import acceptance, package_manifest, release, release_trust


def evaluate(doc):
    checklist=acceptance.evaluate(doc)
    checks=[]
    def add(key,ok,detail):
        checks.append({"id":key,"status":"passed" if ok else "blocked","detail":detail})
    def pin(value):return isinstance(value,str) and bool(re.fullmatch(r"[0-9a-fA-F]{64}",value)) and value!="0"*64
    add("package_manifest_pin",pin(package_manifest.PUBLIC_KEY_HEX),"Independent package descriptor trust key must be configured in the client.")
    add("update_manifest_pin",pin(release_trust.PUBLIC_KEY_HEX),"Independent installer update trust key must be configured.")
    add("authenticode_pin",pin(release_trust.SIGNER_SHA256),"Windows signing certificate pin must be configured and physically verified.")
    try:
        release.url(release_trust.MANIFEST_URL);url_ok=True
    except (ValueError,TypeError):url_ok=False
    add("update_https_url",url_ok,"Installer manifest HTTPS URL syntax only; connectivity and certificate not tested.")
    # Manual release evidence is separate from static configuration checks.
    add("release_acceptance",checklist["ready"],"All release acceptance items must have independent supporting evidence.")
    # Deliberately blocked until independent target acceptance and authorization.
    add("production_runtime",False,"Loopback service and restricted TLS roles exist; target provisioning, systemd recovery, external VPN/TLS acceptance and deployment authorization remain pending.")
    return {"schema":1,"version":release.VERSION,"ready":all(r["status"]=="passed" for r in checks),
            "checks":checks,"open_acceptance_ids":sorted(r["id"] for r in checklist["open"]),
            "mode":"read_only_no_deployment"}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acceptance",default="project/RELEASE_ACCEPTANCE.json",type=Path)
    a=parser.parse_args()
    if a.acceptance.is_symlink() or not a.acceptance.is_file() or a.acceptance.stat().st_size>65536:parser.error("Invalid acceptance file")
    report=evaluate(release.decode(a.acceptance.read_bytes()))
    print(json.dumps(report,indent=2))
    return 0 if report["ready"] else 1


if __name__=="__main__":raise SystemExit(main())

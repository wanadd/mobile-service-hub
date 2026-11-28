"""Fail-closed local release checklist; not independent evidence attestation."""
import argparse
import json
from pathlib import Path
from .release import VERSION
REQUIRED={"code_review","regressions","financial_db","deployment","windows","android","ios","payments","updates","store_pilot"}

def evaluate(doc):
    if not isinstance(doc,dict) or doc.get("schema")!=1 or doc.get("version")!=VERSION or not isinstance(doc.get("checks"),list):
        raise ValueError("Wrong acceptance document")
    found={}
    for row in doc["checks"]:
        if not isinstance(row,dict) or set(row)!={"id","status","evidence"}:
            raise ValueError("Invalid acceptance row")
        k=row["id"]
        if k not in REQUIRED or k in found or row["status"] not in ("passed","partial","blocked") or not isinstance(row["evidence"],str) or not row["evidence"].strip():
            raise ValueError("Invalid acceptance evidence")
        found[k]=row
    if set(found)!=REQUIRED:
        raise ValueError("Missing acceptance checks")
    open_items=[r for r in found.values() if r["status"]!="passed"]
    return {"version":VERSION,"ready":not open_items,"passed":len(found)-len(open_items),"required":len(found),"open":open_items,
            "warning":"Checklist assertions are manual; this is not a security audit or hardware attestation."}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("file",nargs="?",default="project/RELEASE_ACCEPTANCE.json")
    a=p.parse_args()
    result=evaluate(json.loads(Path(a.file).read_text(encoding="utf-8")))
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if result["ready"] else 1

if __name__=="__main__":
    raise SystemExit(main())

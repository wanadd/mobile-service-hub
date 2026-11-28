"""Offline read-only financial integrity check and consistent SQLite backup.
Never opens a source with Core (which can migrate schema).
"""
import argparse
import json
import os
import sqlite3
import tempfile
from pathlib import Path

class DatabaseError(ValueError):
    pass

def readonly(path):
    p=Path(path).expanduser().resolve(strict=True)
    if not p.is_file():
        raise DatabaseError("Database file required")
    db=sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=15)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db

def verify(db):
    errors={}
    def count(key,sql):
        errors[key]=db.execute(sql).fetchone()[0]
    errors["sqlite_integrity"]=int([r[0] for r in db.execute("PRAGMA integrity_check")]!=["ok"])
    errors["foreign_keys"]=sum(1 for _ in db.execute("PRAGMA foreign_key_check"))
    count("balance_mismatch","""SELECT count(*) FROM org o WHERE
        o.wallet!=coalesce((SELECT sum(delta) FROM ledger WHERE org=o.id AND unit='wallet'),0)
        OR o.credits!=coalesce((SELECT sum(delta) FROM ledger WHERE org=o.id AND unit='credits'),0)""")
    count("reserve_mismatch","""SELECT count(*) FROM operation o WHERE
        (o.amount>0 AND NOT EXISTS(SELECT 1 FROM ledger l WHERE l.op=o.id AND l.kind='reserve' AND l.org=o.org AND l.unit=o.unit AND l.delta=-o.amount))
        OR (o.amount=0 AND EXISTS(SELECT 1 FROM ledger l WHERE l.op=o.id AND l.kind IN ('reserve','capture','release')))""")
    count("finalization_mismatch","""SELECT count(*) FROM operation o WHERE o.amount>0 AND (
        (o.status='succeeded' AND NOT EXISTS(SELECT 1 FROM ledger l WHERE l.op=o.id AND l.kind='capture' AND l.org=o.org AND l.unit=o.unit AND l.delta=0))
        OR (o.status IN ('failed','cancelled') AND NOT EXISTS(SELECT 1 FROM ledger l WHERE l.op=o.id AND l.kind='release' AND l.org=o.org AND l.unit=o.unit AND l.delta=o.amount))
        OR (o.status!='succeeded' AND EXISTS(SELECT 1 FROM ledger l WHERE l.op=o.id AND l.kind='capture'))
        OR (o.status NOT IN ('failed','cancelled') AND EXISTS(SELECT 1 FROM ledger l WHERE l.op=o.id AND l.kind='release')))""")
    count("review_mismatch","""SELECT count(*) FROM commercial_intent i JOIN operation o ON o.id=i.op
        LEFT JOIN commercial_review r ON r.op=o.id LEFT JOIN commercial_evidence e ON e.op=o.id
        WHERE (o.status='succeeded' AND (r.decision IS NULL OR r.decision!='succeeded' OR e.payload IS NULL OR json_extract(e.payload,'$.outcome')!='complete'))
        OR (r.decision IS NOT NULL AND r.decision!=o.status)""")
    count("station_scope_mismatch","""SELECT count(*) FROM operation o JOIN store s ON s.id=o.store JOIN station t ON t.id=o.station JOIN employee e ON e.id=o.employee
        WHERE s.org!=o.org OR t.store!=o.store OR e.store!=o.store""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='staff_attribution'").fetchone():
        count("seller_attribution_mismatch","""SELECT count(*) FROM staff_attribution a JOIN operation o ON o.id=a.op
            WHERE a.employee!=o.employee OR a.station!=o.station""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='retail_record'").fetchone():
        count("retail_scope_mismatch","""SELECT count(*) FROM retail_record r JOIN operation o ON o.id=r.op
          LEFT JOIN staff_attribution a ON a.op=o.id WHERE r.org!=o.org OR o.status!='succeeded' OR a.op IS NULL OR r.amount<0 OR r.cost<0""")
        count("retail_duplicate_active","""SELECT count(*) FROM (SELECT r.op FROM retail_record r LEFT JOIN retail_void v ON v.record=r.id WHERE v.record IS NULL GROUP BY r.op HAVING count(*)>1)""")
    return {"ok":not any(errors.values()),"checks":errors}

def inspect(path):
    db=readonly(path)
    try:
        db.execute("BEGIN")
        return verify(db)
    finally:
        db.close()

def backup(source,destination):
    dest=Path(destination).expanduser()
    if dest.exists() or dest.is_symlink():
        raise DatabaseError("Choose a new backup filename")
    parent=dest.parent.resolve(strict=True)
    dest=parent/dest.name
    source_db=readonly(source)
    try:
        with tempfile.TemporaryDirectory(prefix=".msh-db-",dir=parent) as tmp:
            staged=Path(tmp)/"snapshot.sqlite3"
            target=sqlite3.connect(staged)
            try:
                source_db.backup(target,pages=256,sleep=0.05)
            finally:
                target.close()
            result=inspect(staged)
            if not result["ok"]:
                raise DatabaseError("Integrity check failed; backup not published")
            staged.chmod(0o600)
            with staged.open("rb") as f:
                os.fsync(f.fileno())
            os.link(staged,dest)
            return result
    finally:
        source_db.close()

def main():
    p=argparse.ArgumentParser(description="Check or copy the commercial DB without migrating it")
    p.add_argument("source")
    p.add_argument("--backup")
    a=p.parse_args()
    result=backup(a.source,a.backup) if a.backup else inspect(a.source)
    print(json.dumps(result,indent=2))
    return 0 if result["ok"] else 1

if __name__=="__main__":
    raise SystemExit(main())

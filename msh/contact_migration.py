"""Local VCF handoff, without contact database access."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
from collections import Counter
from .contacts import load, save, ContactError, phone_key, MAX_BYTES
from .android import AndroidError
from .connection import APPLE
from .import_batch import file_snapshot

@dataclass(frozen=True)
class ContactPackage:
    source_id: str
    source_platform: str
    target_platform: str
    path: str
    digest: str
    count: int
    removed: int

    def check_target(self, brand, local_id):
        if not local_id or local_id==self.source_id or ("ios" if brand==APPLE else "android")!=self.target_platform:
            raise AndroidError("Choose a different phone of the required platform")

def prepare(book,path,source_id,brand,target,*,owner_confirmed=False,remove_exact=False):
    if owner_confirmed is not True or target not in ("ios","android") or not source_id:
        raise ContactError("Consent and target required")
    excluded=set(book.exact_duplicates) if remove_exact is True else set()
    cards=tuple(c for i,c in enumerate(book.cards) if i not in excluded)
    digest=hashlib.sha256(b"".join(c.raw for c in cards)).hexdigest()
    result=save(book,path,owner_confirmed=True,remove_exact=remove_exact is True)
    p=Path(path).expanduser().resolve(strict=True)
    return ContactPackage(source_id,"ios" if brand==APPLE else "android",target,str(p),digest,result["count"],result["removed"])

def verified_book(package,brand,local_id,*,owner_confirmed=False):
    if owner_confirmed is not True:
        raise ContactError("Consent required")
    package.check_target(brand,local_id)
    p=Path(package.path)
    if p.is_symlink() or p.resolve(strict=True)!=p:
        raise ContactError("Backup path changed")
    if not p.is_file() or p.stat().st_size>MAX_BYTES:
        raise ContactError("Backup size limit")
    before=file_snapshot(p)
    if before[1]!=package.digest:
        raise ContactError("Backup checksum changed")
    book=load(p,owner_confirmed=True)
    # Compare exact normalized records; original export always uses CRLF.
    if len(book.cards)!=package.count or hashlib.sha256(b"".join(c.raw for c in book.cards)).hexdigest()!=package.digest or file_snapshot(p)!=before:
        raise ContactError("Backup checksum changed")
    return book

@dataclass(frozen=True)
class ContactComparison:
    source: int
    target: int
    exact: int
    phone_candidates: int

def compare(package,path,brand,local_id,*,owner_confirmed=False):
    source=verified_book(package,brand,local_id,owner_confirmed=owner_confirmed)
    if Path(path).expanduser().samefile(package.path):
        raise ContactError("Choose a separate target VCF")
    target=load(path,owner_confirmed=True)
    exact=sum((Counter(c.raw for c in source.cards)&Counter(c.raw for c in target.cards)).values())
    phones={k for c in target.cards for p in c.phones if (k:=phone_key(p))}
    candidates=sum(any(phone_key(p) in phones for p in c.phones) for c in source.cards)
    return ContactComparison(len(source.cards),len(target.cards),exact,candidates)

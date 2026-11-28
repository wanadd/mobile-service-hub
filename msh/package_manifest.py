"""Offline Ed25519 signatures over immutable release descriptors."""
import argparse
import base64
import datetime as dt
import json
import os
from pathlib import Path
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey,Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from .release import canonical
from .db_safety import readonly
from .distribution import ID,MAX_SIZE,HASH

FIELDS=("id","app","platform","version","build","method","sha256","size")
MAX=8192
# Configure an independently distributed pin in the production desktop build.
PUBLIC_KEY_HEX=""

def descriptor(row):
    d={k:row[k] for k in FIELDS}
    if not isinstance(d["id"],str) or not ID.fullmatch(d["id"]) or not isinstance(d["sha256"],str) or not HASH.fullmatch(d["sha256"]) or type(d["size"]) is not int or not 0<d["size"]<=MAX_SIZE:
        raise ValueError("Invalid package descriptor")
    if (d["platform"],d["method"]) not in (("ios","adhoc_test"),("android","apk")):raise ValueError("Invalid method")
    for k in set(FIELDS)-{"size"}:
        if not isinstance(d[k],str) or not d[k] or len(d[k])>300 or not d[k].isprintable():raise ValueError("Invalid descriptor")
    return d

def sign(row,key,expires):
    if not isinstance(key,Ed25519PrivateKey):raise ValueError("Ed25519 key required")
    m={"schema":1,"purpose":"msh-package","release":descriptor(row),"expires":expires}
    envelope={"manifest":m,"signature":base64.b64encode(key.sign(canonical(m))).decode("ascii")}
    verify(envelope,row,key.public_key().public_bytes_raw())
    return envelope

def verify(envelope,row,pin,*,now=None):
    if not isinstance(pin,bytes) or len(pin)!=32 or not isinstance(envelope,dict) or set(envelope)!={"manifest","signature"} or len(canonical(envelope))>MAX:
        raise ValueError("Invalid package manifest")
    m=envelope["manifest"]
    if not isinstance(m,dict) or set(m)!={"schema","purpose","release","expires"} or type(m["schema"]) is not int or m["schema"]!=1 or m["purpose"]!="msh-package" or m["release"]!=descriptor(row):
        raise ValueError("Manifest identity mismatch")
    try:
        Ed25519PublicKey.from_public_bytes(pin).verify(base64.b64decode(envelope["signature"],validate=True),canonical(m))
        expiry=dt.datetime.strptime(m["expires"],"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (ValueError,TypeError,InvalidSignature) as exc:raise ValueError("Invalid package signature") from exc
    t=now or dt.datetime.now(dt.timezone.utc)
    if not t<expiry<=t+dt.timedelta(days=90):raise ValueError("Invalid manifest expiry")
    return descriptor(row)

def configured_pin():
    return bytes.fromhex(PUBLIC_KEY_HEX) if PUBLIC_KEY_HEX else None

def read_sidecar(folder,rid):
    if not isinstance(rid,str) or not ID.fullmatch(rid):raise ValueError("Invalid release")
    path=Path(folder)/(rid+".manifest.json")
    if path.is_symlink() or not path.is_file():raise ValueError("Signed manifest unavailable")
    with path.open("rb") as f:raw=f.read(MAX+1)
    if len(raw)>MAX:raise ValueError("Manifest too large")
    from .release import decode
    return decode(raw)

def main():
    import getpass
    p=argparse.ArgumentParser(description="Sign immutable release metadata offline")
    p.add_argument("db");p.add_argument("release");p.add_argument("key");p.add_argument("output")
    p.add_argument("--days",type=int,default=30)
    a=p.parse_args()
    if not ID.fullmatch(a.release) or not 1<=a.days<=90:raise ValueError("Invalid release")
    db=readonly(a.db)
    try:
        row=db.execute("SELECT * FROM distribution_release WHERE id=?",(a.release,)).fetchone()
        if not row:raise ValueError("Release unavailable")
        row=dict(row)
    finally:db.close()
    keypath=Path(a.key)
    if keypath.is_symlink() or not keypath.is_file() or keypath.stat().st_size>16384:raise ValueError("Invalid signing key")
    secret=getpass.getpass("Key passphrase (empty for unencrypted PEM): ")
    key=load_pem_private_key(keypath.read_bytes(),password=secret.encode() if secret else None)
    expires=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=a.days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data=sign(row,key,expires)
    out=Path(a.output)
    if out.name!=a.release+".manifest.json":raise ValueError("Use release-ID manifest filename")
    fd=os.open(out,os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_NOFOLLOW",0),0o600)
    with os.fdopen(fd,"wb") as f:f.write(canonical(data));f.flush();os.fsync(f.fileno())
    print("Manifest signed; public key:",key.public_key().public_bytes_raw().hex())
if __name__=="__main__":main()

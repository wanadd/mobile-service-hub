"""Offline Ed25519 signing tool. Private key supplied by release operator, never bundled."""
import argparse,base64,datetime as dt,hashlib,json
from pathlib import Path
from cryptography.hazmat.primitives.serialization import load_pem_private_key,Encoding,PublicFormat
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from msh.release import canonical,verify_manifest,TARGET,MAX_INSTALLER,version,url

def main():
    p=argparse.ArgumentParser()
    p.add_argument("installer",type=Path);p.add_argument("release_version")
    p.add_argument("installer_url");p.add_argument("manifest_url")
    p.add_argument("private_key",type=Path);p.add_argument("output",type=Path)
    p.add_argument("--days",type=int,default=14)
    args=p.parse_args()
    version(args.release_version);url(args.installer_url);url(args.manifest_url)
    if not 1<=args.days<=90 or args.installer.suffix.lower()!=".exe":p.error("Invalid release")
    if args.installer.is_symlink() or not args.installer.is_file():p.error("Invalid installer")
    size=args.installer.stat().st_size
    if not 1<=size<=MAX_INSTALLER:p.error("Invalid installer size")
    with args.installer.open("rb") as f: digest=hashlib.file_digest(f,"sha256").hexdigest()
    key=load_pem_private_key(args.private_key.read_bytes(),password=None)
    if not isinstance(key,Ed25519PrivateKey):p.error("Expected Ed25519 key")
    manifest={"schema":1,"version":args.release_version,"target":TARGET,"url":args.installer_url,
              "size":size,"sha256":digest,"expires":(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=args.days)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    raw=canonical({"manifest":manifest,"signature":base64.b64encode(key.sign(canonical(manifest))).decode()})
    pub=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    verify_manifest(raw,pub,args.manifest_url,current=args.release_version)
    with args.output.open("xb") as f:f.write(raw)
    print("Public verification key (hex):",pub.hex())
    print("Signed manifest created; publishing is a separate step.")

if __name__=="__main__":main()

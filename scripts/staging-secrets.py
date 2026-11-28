"""Create new local staging secret files without printing their contents."""
import argparse
import os
import secrets
from pathlib import Path

def prepare(path):
    p=Path(path).expanduser().absolute()
    # Require a new directory, never replace a credential.
    p.mkdir(mode=0o700)
    for name in ("db_owner","db_service","admin_initial"):
        fd=os.open(p/name,os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_NOFOLLOW",0),0o400)
        with os.fdopen(fd,"w") as f:
            f.write(secrets.token_urlsafe(48)+"\n");f.flush();os.fsync(f.fileno())
        # Docker Compose file secrets are bind-mounted, uid/mode are not
        # remapped. Directory 0700 protects host access; container UID
        # 10001 can read only individually mounted files.
        (p/name).chmod(0o444)
    return p
if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("directory")
    args=parser.parse_args()
    print("Created private staging directory:",prepare(args.directory))

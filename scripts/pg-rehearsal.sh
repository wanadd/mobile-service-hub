#!/bin/bash
# Disposable local PostgreSQL instance; never uses the real commercial DB.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/dev-env.sh
export LC_ALL=C LANG=C
umask 077
tmp="$(mktemp -d /tmp/msh-pg.XXXXXXXX)"
trap 'pg_ctl -D "$tmp/db" -m fast -w stop >/dev/null 2>&1 || true; rm -rf -- "$tmp"' EXIT
mkdir "$tmp/socket"
initdb -D "$tmp/db" --auth-local=trust --auth-host=reject --no-locale --encoding=UTF8 >/dev/null
pg_ctl -D "$tmp/db" -l "$tmp/postgres.log" -o "-h '' -k $tmp/socket -p 55439 -c shared_buffers=16MB -c max_connections=10" -w start >/dev/null || { tail -15 "$tmp/postgres.log"; exit 1; }
export MSH_PG_REHEARSAL_DSN="host=$tmp/socket port=55439 dbname=postgres"
python - "$tmp/sample.sqlite3" <<'PY'
import sys,uuid
from msh.admin import Admin
from msh.staff import login
a=Admin(sys.argv[1]);o=a.org("Synthetic rehearsal","wallet");s=a.station(o,"Shop","Seller","PC")
a.topup(o,"wallet",100000,"synthetic")
a.create_user("synthetic-owner","Synthetic password 123!","owner")
t=a.login("synthetic-owner","Synthetic password 123!")
csrf=a.dashboard(t)["actor"]["csrf"]
code=a.mutate(t,csrf,"issue_seller_code",{"id":s["employee"],"confirmed":True})["seller_code"]
token=login(a,s["token"],code)["session"]
a.catalog_app("org.example.test","Synthetic","android","test")
r=a.start(token,uuid.uuid4().hex,"app.install","android","apk_verified",1,{"plan":"wallet","price":14900,"units":1},"org.example.test")
a.submit(token,r["id"],{"kind":"apk","outcome":"complete","expected":1,"verified_count":1})
a.review(r["id"],"succeeded","test",confirmed=True)
a.mutate(t,csrf,"retail_record",{"op":r["id"],"amount":100000,"cost":30000,"confirmed":True})
PY
python -m msh.postgres_rehearsal "$tmp/sample.sqlite3" msh_rehearsal_0123456789ab --confirmed-isolated
if [ "${1:-}" = "--runtime" ]; then
    PYTHONPATH=. python scripts/pg-runtime-check.py "$tmp"
fi
if [ "${1:-}" = "--full" ]; then
    PYTHONPATH=. python scripts/pg-full-check.py "$tmp"
fi

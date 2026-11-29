"""Restricted PostgreSQL runtime candidate. No bootstrap or public listener.

Configuration and database privileges are checked before admitting a connection.
This is not a production deployment authorization.
"""
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from .core import Denied
from .postgres_full import PostgresAdmin,BASE_TABLES,VERSION
from .staging import APPEND_ONLY,READ_ONLY
from .release import decode

DB="msh_production"
SCHEMA="msh_prod"
ROLE="msh_prod_admin"
API_ROLE="msh_prod_api"
TABLES=BASE_TABLES|{"msh_schema_version","msh_telemetry"}
FIELDS={"schema","db_host","db_port","db_ca","password_file","state_dir","api_origin","admin_origin"}
API_READ=frozenset("admin_mode msh_schema_version org store employee station service app operation ledger commercial_intent commercial_evidence distribution_release distribution_grant distribution_observation staff_required staff_code staff_session staff_attempt staff_attribution staff_activity staff_presence msh_telemetry".split())
API_INSERT=frozenset("operation ledger commercial_intent commercial_evidence distribution_observation staff_session staff_attempt staff_attribution staff_activity staff_presence msh_telemetry".split())
API_UPDATE=frozenset("distribution_observation staff_attempt staff_activity staff_presence msh_telemetry".split())
API_DELETE=frozenset({"staff_session"})
API_COLUMNS={"org":frozenset({"wallet","credits"}),"operation":frozenset({"status","finished","reason"})}


def privileges(role,table):
    """Expected table-wide SELECT, INSERT, UPDATE, DELETE grants."""
    if role==ROLE:
        return (True,False,False,False) if table in READ_ONLY else (True,True,False,False) if table in APPEND_ONLY else (True,True,True,True)
    if role==API_ROLE:return (table in API_READ,table in API_INSERT,table in API_UPDATE,table in API_DELETE)
    raise Denied("Unknown runtime role")
DNS=re.compile(r"(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*")


def private_path(value,*,directory=False,secret=False):
    if not isinstance(value,str) or not value or len(value)>4096:raise ValueError("Invalid path")
    p=Path(value)
    if not p.is_absolute() or p.resolve()!=p or p.is_symlink():raise Denied("Canonical absolute path required")
    s=p.lstat()
    if not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)):raise Denied("Unexpected path type")
    if s.st_uid!=os.getuid() or s.st_mode&0o022 or (directory or secret) and s.st_mode&0o077:
        raise Denied("Unsafe runtime file permissions")
    return p


def origin(value):
    if not isinstance(value,str) or len(value)>300:raise ValueError("Invalid HTTPS origin")
    u=urlsplit(value)
    if (u.scheme!="https" or not u.hostname or not DNS.fullmatch(u.hostname) or "." not in u.hostname or
        u.username is not None or u.password is not None or u.path or u.query or u.fragment or u.port not in (None,443) or
        value!="https://"+u.hostname):raise ValueError("Canonical HTTPS DNS origin required")
    return value


@dataclass(frozen=True)
class Config:
    db_host:str
    db_port:int
    db_ca:Path
    password_file:Path
    state_dir:Path
    api_origin:str
    admin_origin:str


def config(doc):
    if not isinstance(doc,dict) or set(doc)!=FIELDS or type(doc["schema"]) is not int or doc["schema"]!=1:raise ValueError("Invalid runtime configuration")
    host=doc["db_host"];port=doc["db_port"]
    if not isinstance(host,str) or not DNS.fullmatch(host) or type(port) is not int or not 1<=port<=65535:raise ValueError("Invalid DB host/port")
    api=origin(doc["api_origin"]);admin=origin(doc["admin_origin"])
    if api==admin:raise Denied("Separate API and admin origins required")
    return Config(host,port,private_path(doc["db_ca"]),private_path(doc["password_file"],secret=True),private_path(doc["state_dir"],directory=True),api,admin)


def connection_info(c,role=ROLE):
    # Do not accept arbitrary DSNs, environment overrides, owner users or plaintext transport.
    if any(k.startswith("PG") for k in os.environ):raise Denied("Clear libpq environment overrides")
    p=private_path(str(c.password_file),secret=True)
    fd=os.open(p,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_mode&0o077:raise Denied("Unsafe password file")
        raw=f.read(130).rstrip(b"\n")
    if not re.fullmatch(rb"[A-Za-z0-9_-]{32,96}",raw):raise Denied("Invalid service password format")
    ca=private_path(str(c.db_ca))
    if role not in (ROLE,API_ROLE):raise Denied("Unknown runtime role")
    return make_conninfo(host=c.db_host,port=c.db_port,dbname=DB,user=role,password=raw.decode("ascii"),
                         sslmode="verify-full",sslrootcert=str(ca),gssencmode="disable",connect_timeout=5,application_name="msh-production-candidate",
                         options="-c search_path=pg_catalog")


def verify_connection(conn,expected_role=ROLE):
    """Read-only catalog checks on every new pooled connection."""
    identity=conn.execute("SELECT current_database() AS db,current_user AS active,session_user AS login").fetchone()
    if expected_role not in (ROLE,API_ROLE) or identity!={"db":DB,"active":expected_role,"login":expected_role}:raise Denied("Unexpected database identity")
    tls=conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()
    if tls!={"ssl":True}:raise Denied("Database TLS required")
    role=conn.execute("SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
    if not role or any(role.values()):raise Denied("Privileged database role")
    membership=conn.execute("SELECT count(*) AS n FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)").fetchone()
    if membership!={"n":0}:raise Denied("Unexpected role membership")
    scope=conn.execute("SELECT has_database_privilege(current_user,current_database(),'CREATE') AS db_create,has_database_privilege(current_user,current_database(),'TEMP') AS db_temp,has_schema_privilege(current_user,%s,'CREATE') AS schema_create,has_schema_privilege(current_user,'public','CREATE') AS public_create",(SCHEMA,)).fetchone()
    if not scope or any(scope.values()):raise Denied("Unexpected DDL privileges")
    rows=conn.execute("SELECT c.relname AS name,pg_get_userbyid(c.relowner)=current_user AS owned,has_table_privilege(current_user,c.oid,'SELECT') AS rd,has_table_privilege(current_user,c.oid,'INSERT') AS ins,has_table_privilege(current_user,c.oid,'UPDATE') AS upd,has_table_privilege(current_user,c.oid,'DELETE') AS del,has_table_privilege(current_user,c.oid,'TRUNCATE') AS trunc,has_table_privilege(current_user,c.oid,'TRIGGER') AS trig,has_table_privilege(current_user,c.oid,'REFERENCES') AS refs FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind IN ('r','p')",(SCHEMA,)).fetchall()
    if {r["name"] for r in rows}!=TABLES:raise Denied("Unexpected production table baseline")
    for r in rows:
        if r["owned"] or r["trunc"] or r["trig"] or r["refs"]:raise Denied("Unexpected table privileges")
        if (r["rd"],r["ins"],r["upd"],r["del"])!=privileges(expected_role,r["name"]):raise Denied("Unexpected table access")
    columns=conn.execute("SELECT c.relname AS name,a.attname AS col,has_column_privilege(current_user,c.oid,a.attnum,'SELECT') AS rd,has_column_privilege(current_user,c.oid,a.attnum,'INSERT') AS ins,has_column_privilege(current_user,c.oid,a.attnum,'UPDATE') AS upd,has_column_privilege(current_user,c.oid,a.attnum,'REFERENCES') AS refs FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind IN ('r','p') AND a.attnum>0 AND NOT a.attisdropped",(SCHEMA,)).fetchall()
    for r in columns:
        rd,ins,upd,_=privileges(expected_role,r["name"])
        upd=upd or expected_role==API_ROLE and r["col"] in API_COLUMNS.get(r["name"],())
        if (r["rd"],r["ins"],r["upd"],r["refs"])!=(rd,ins,upd,False):raise Denied("Unexpected column privileges")
    mode=conn.execute("SELECT sandbox FROM msh_prod.admin_mode WHERE id=1").fetchone()
    version=conn.execute("SELECT version FROM msh_prod.msh_schema_version WHERE id=1").fetchone()
    if mode!={"sandbox":0} or version!={"version":VERSION}:raise Denied("Unexpected database mode/version")


class ProductionCandidate(PostgresAdmin):
    def __init__(self,doc,*,confirmed=False,pool_size=4,kind="admin"):
        if confirmed is not True:raise Denied("Explicit runtime check required")
        if kind not in ("api","admin"):raise Denied("Unknown runtime kind")
        self.kind=kind;self.role=API_ROLE if kind=="api" else ROLE
        self.config=config(doc)
        self.path=self.config.state_dir/"commercial.sqlite3"
        self.sandbox=False
        self._init_pool(connection_info(self.config,self.role),SCHEMA,pool_size)
        try:
            if not self.readiness():raise Denied("Runtime unavailable")
        except BaseException:self.close();raise

    def _connect(self):
        conn=psycopg.connect(self._dsn,autocommit=True,row_factory=dict_row)
        try:verify_connection(conn,self.role)
        except BaseException:conn.close();raise
        return conn


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("configuration",type=Path);p.add_argument("--kind",choices=("api","admin"),required=True);p.add_argument("--confirmed-check",action="store_true",required=True);a=p.parse_args()
    try:
        path=private_path(str(a.configuration.absolute()),secret=True)
        if path.stat().st_size>16384:raise ValueError("Configuration too large")
        core=ProductionCandidate(decode(path.read_bytes()),confirmed=a.confirmed_check,kind=a.kind)
        try:print(json.dumps({"runtime_candidate_checked":True,"production_deployed":False,"tls":True,"role_scope_checked":True}))
        finally:core.close()
    except Exception as e:raise SystemExit("Runtime check failed: "+type(e).__name__) from None


if __name__=="__main__":main()

"""Integrated local PostgreSQL backend rehearsal, not a production entrypoint.

The migration and runtime role are limited to a private rehearsal socket.
The role is deliberately not a table/schema owner; it can execute the
existing application's DML, but cannot change schema or role privileges.
"""
import hashlib
import re
import os
import stat
import uuid
from pathlib import Path
import psycopg
from psycopg import sql
from .admin import Admin
from .core import Denied
from .postgres_pilot import PostgresPilot,local_socket
from .postgres_rehearsal import SCHEMA

VERSION=1
ROLE=re.compile(r"msh_runtime_[a-f0-9]{12}")
BASE_TABLES=frozenset("""admin_mode org store employee station service app operation ledger
commercial_intent commercial_evidence commercial_review distribution_release distribution_grant
distribution_observation staff_required staff_code staff_session staff_attempt staff_attribution
staff_activity staff_presence retail_record retail_void business_goal business_tariff
admin_user admin_session admin_audit sandbox_payment""".split())

def role_for(schema):
    if not isinstance(schema,str) or not SCHEMA.fullmatch(schema):raise Denied("Rehearsal schema required")
    return "msh_runtime_"+schema[-12:]

def migrate(conn,dsn,schema,*,confirmed=False):
    """Atomic initial version registration and role provisioning.
    Only a newly rehearsed schema with all 30 known tables is eligible.
    """
    if confirmed is not True:raise Denied("Explicit rehearsal required")
    local_socket(dsn)
    from psycopg.conninfo import conninfo_to_dict
    expected=conninfo_to_dict(dsn)
    if conn.info.host!=expected["host"] or str(conn.info.port)!=expected["port"] or conn.info.dbname!=expected["dbname"]:
        raise Denied("Connection differs from isolated target")
    role=role_for(schema)
    with conn.transaction():
        cur=conn.cursor()
        cur.execute("SET LOCAL statement_timeout='30s'")
        cur.execute("SET LOCAL lock_timeout='5s'")
        lock=int.from_bytes(hashlib.sha256(("msh-pilot:"+schema).encode()).digest()[:8],"big",signed=True)
        cur.execute("SELECT pg_advisory_xact_lock(%s)",(lock,))
        cur.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(sql.Identifier(schema)))
        cur.execute("SELECT to_regclass(%s)",(schema+".msh_schema_version",))
        if cur.fetchone()[0] is not None:
            cur.execute("SELECT version FROM msh_schema_version WHERE id=1")
            if cur.fetchone()!=(VERSION,):raise Denied("Unsupported schema version")
            cur.execute("SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=%s",(role,))
            if cur.fetchone()!=(False,False,False,False,False,False):raise Denied("Runtime role differs from expected")
            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND table_type='BASE TABLE'",(schema,))
            if {r[0] for r in cur}!=BASE_TABLES|{"msh_schema_version","msh_telemetry"}:raise Denied("Unexpected versioned schema")
            return {"version":VERSION,"role":role,"changed":False}
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND table_type='BASE TABLE'",(schema,))
        if {r[0] for r in cur}!=BASE_TABLES:raise Denied("Unexpected rehearsal baseline")
        cur.execute("CREATE TABLE msh_schema_version(id BIGINT PRIMARY KEY CHECK(id=1),version BIGINT NOT NULL)")
        cur.execute("INSERT INTO msh_schema_version VALUES(1,%s)",(VERSION,))
        for statement in ("CREATE INDEX IF NOT EXISTS ops_org_date ON operation(org,created)","CREATE INDEX IF NOT EXISTS ops_status ON operation(status)","CREATE INDEX IF NOT EXISTS staff_session_station ON staff_session(station)","CREATE INDEX IF NOT EXISTS retail_op ON retail_record(op)","CREATE INDEX IF NOT EXISTS retail_org_at ON retail_record(org,at)"):
            cur.execute(statement)
        cur.execute("CREATE TABLE msh_telemetry(run TEXT NOT NULL,endpoint TEXT NOT NULL,status BIGINT NOT NULL,count BIGINT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(run,endpoint,status))")
        cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(sql.Identifier(role)))
        cur.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(schema)))
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema),sql.Identifier(role)))
        cur.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(schema),sql.Identifier(role)))
        cur.execute(sql.SQL("REVOKE INSERT, UPDATE, DELETE ON msh_schema_version FROM {}").format(sql.Identifier(role)))
        cur.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(sql.Identifier(schema),sql.Identifier(role)))
    return {"version":VERSION,"role":role,"changed":True}

class PostgresAdmin(PostgresPilot,Admin):
    full_pilot=True
    def __init__(self,dsn,schema,repository_root,*,confirmed=False,pool_size=4):
        if confirmed is not True:raise Denied("Explicit isolated rehearsal required")
        local_socket(dsn)
        # Keep the blob directory inside this disposable instance's root.
        from psycopg.conninfo import conninfo_to_dict
        parent=Path(conninfo_to_dict(dsn)["host"]).parent.resolve(strict=True)
        p=Path(repository_root)
        if not p.is_absolute() or p.parent.resolve(strict=True)!=parent or p.name!="runtime-repository":
            raise Denied("Isolated repository required")
        p.mkdir(mode=0o700,exist_ok=True)
        st=p.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
            raise Denied("Unsafe repository")
        self.path=p/"commercial.sqlite3" # name only; not a SQLite DB
        self.sandbox=False
        super().__init__(dsn,schema,confirmed=confirmed,pool_size=pool_size,runtime_role=role_for(schema))
        try:
            with self.tx() as db:
                r=db.execute("SELECT version FROM msh_schema_version WHERE id=1").fetchone()
                if not r or r["version"]!=VERSION:raise Denied("Unsupported schema version")
        except BaseException:
            self.close()
            raise
    def readiness(self):
        with self.tx() as db:
            return db.execute("SELECT version FROM msh_schema_version WHERE id=1").fetchone()=={"version":VERSION}

    def persist_metrics(self,run,snapshot):
        from .server_metrics import PATHS
        from .core import now
        if not isinstance(run,str) or not re.fullmatch(r"[a-f0-9]{32}",run):
            raise ValueError("Invalid metrics run")
        rows=snapshot["responses"]
        if not isinstance(rows,list) or len(rows)>512:raise ValueError("Metrics limit")
        with self.tx() as db:
            for r in rows:
                if r["endpoint"] not in PATHS|{"other"} or type(r["status"]) is not int or not 100<=r["status"]<=599 or type(r["count"]) is not int or not 0<=r["count"]<=10**10:
                    raise ValueError("Invalid metric")
                db.execute("""INSERT INTO msh_telemetry VALUES(?,?,?,?,?)
                    ON CONFLICT(run,endpoint,status) DO UPDATE SET count=GREATEST(msh_telemetry.count,excluded.count),at=excluded.at""",
                    (run,r["endpoint"],r["status"],r["count"],now()))

def admin_handler(core,origin):
    from .admin_web import handler,page
    Base=handler(core,origin)
    class Web(Base):
        def do_GET(self):
            try:super().do_GET()
            except psycopg.Error:self.send(503,page("Ошибка","<p>База временно недоступна.</p>"))
        def do_POST(self):
            try:super().do_POST()
            except psycopg.IntegrityError:self.send(409,page("Конфликт","<p>Данные не приняты.</p>"))
            except psycopg.Error:self.send(503,page("Ошибка","<p>База временно недоступна.</p>"))
    return Web

def api_handler(core):
    from .postgres_pilot import handler
    Base=handler(core)
    run=uuid.uuid4().hex
    class API(Base):
        def dispatch(self,post):
            if not post and self.path=="/health/metrics" and self.client_address[0] in ("127.0.0.1","::1"):
                try:core.persist_metrics(run,self.server.metrics.snapshot())
                except (psycopg.Error,ValueError,TimeoutError):return self.reply(503,{"error":"Metrics snapshot unavailable"})
            return super().dispatch(post)
    return API

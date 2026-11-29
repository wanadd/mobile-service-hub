"""Restricted local PostgreSQL transaction pilot.

No production CLI, database initialization or administrative web adapter.
Only rehearsal schemas on an explicitly selected local Unix socket.
Shared existing commercial logic retains its transaction-wide serialization.
"""
from contextlib import contextmanager
import hashlib
import queue
import re
import os
import stat
import threading
from pathlib import Path
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from .commercial import Commercial
from .core import Denied
from .postgres_rehearsal import SCHEMA

PATHS=frozenset(("/v1/services","/v1/balance","/v2/overview","/v2/history","/v2/start","/v2/evidence","/v2/lookup","/v2/staff/login","/v2/staff/logout","/v2/staff/heartbeat","/v2/staff/activity/start","/v2/staff/activity/finish","/health/live","/health/metrics"))
FULL_PATHS=PATHS|{"/v2/packages/catalog","/v2/packages/download","/v2/packages/manifest","/v2/packages/observe","/health/ready","/v2/station/check"}

def local_socket(dsn):
    d=conninfo_to_dict(dsn)
    host=d.get("host","")
    # Deliberately restrict to a disposable rehearsal directory.
    p=Path(host)
    if not p.is_absolute() or p.name!="socket" or not re.fullmatch(r"msh-pg\.[A-Za-z0-9]+",p.parent.name) or p.parent.parent not in (Path("/tmp"),Path("/private/tmp")) or not p.is_dir():
        raise Denied("Private rehearsal socket required")
    for directory in (p.parent,p):
        info=directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
            raise Denied("Rehearsal directory must be private")
    if set(d)-{"host","port","dbname","user"} or d.get("dbname")!="postgres" or d.get("port")!="55439":
        raise Denied("Unexpected connection configuration")

class ConnectionAdapter:
    def __init__(self,conn):self.conn=conn
    def execute(self,statement,params=()):
        # Only existing static, parameterized commercial/staff statements.
        # Refuse SQLite-only constructs rather than silently translating them.
        if not isinstance(statement,str) or ";" in statement or re.search(r"\b(PRAGMA|sqlite_master|julianday|rowid|INSERT\s+OR)\b",statement,re.I):
            raise ValueError("SQL outside PostgreSQL pilot")
        if statement.count("?")!=len(params) or "%" in statement:
            raise ValueError("Unsupported SQL parameter syntax")
        return self.conn.execute(statement.replace("?","%s"),params)

class PostgresPilot(Commercial):
    def __init__(self,dsn,schema,*,confirmed=False,pool_size=4,runtime_role=None):
        if confirmed is not True or not isinstance(schema,str) or not SCHEMA.fullmatch(schema):
            raise Denied("Explicit isolated rehearsal required")
        local_socket(dsn)
        if runtime_role is not None and not re.fullmatch(r"msh_runtime_[a-f0-9]{12}",runtime_role):
            raise Denied("Invalid runtime role")
        self._init_pool(dsn,schema,pool_size,runtime_role)
        try:
            with self.tx() as db:
                mode=db.execute("SELECT sandbox FROM admin_mode WHERE id=1").fetchone()
                if not mode or mode["sandbox"]!=0:raise Denied("Unexpected rehearsal database mode")
        except BaseException:
            self.close()
            raise
    def _init_pool(self,dsn,schema,pool_size,runtime_role=None):
        if type(pool_size) is not int or not 1<=pool_size<=4:raise ValueError("Invalid pool size")
        self._dsn=dsn;self._schema=schema
        self._runtime_role=runtime_role
        self._lock=int.from_bytes(hashlib.sha256(("msh-pilot:"+schema).encode()).digest()[:8],"big",signed=True)
        self._slots=threading.BoundedSemaphore(pool_size);self._idle=queue.LifoQueue(pool_size);self._closed=False
        self._lifecycle=threading.Lock()
    def _connect(self):
        return psycopg.connect(self._dsn,connect_timeout=5,autocommit=True,row_factory=dict_row)
    @contextmanager
    def tx(self):
        if self._closed:raise RuntimeError("Pool closed")
        if not self._slots.acquire(timeout=10):raise TimeoutError("PostgreSQL pool exhausted")
        conn=None
        try:
            with self._lifecycle:
                if self._closed:raise RuntimeError("Pool closed")
                try:conn=self._idle.get_nowait()
                except queue.Empty:pass
            if conn is None:conn=self._connect()
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                conn.execute("SET LOCAL statement_timeout='10s'")
                conn.execute("SET LOCAL lock_timeout='8s'")
                if self._runtime_role:
                    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self._runtime_role)))
                conn.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(sql.Identifier(self._schema)))
                # Prevent same-schema concurrent read/modify/write races.
                # This is correctness-first serialization, not a scalable
                # per-organization locking strategy.
                conn.execute("SELECT pg_advisory_xact_lock(%s)",(self._lock,))
                yield ConnectionAdapter(conn)
        except psycopg.Error:
            if conn is not None:conn.close();conn=None
            raise
        finally:
            if conn is not None:
                with self._lifecycle:
                    if self._closed or conn.closed:conn.close()
                    else:self._idle.put_nowait(conn)
            self._slots.release()
    def close(self):
        with self._lifecycle:
            self._closed=True
            while True:
                try:self._idle.get_nowait().close()
                except queue.Empty:break
    def stats(self,*args,**kwargs):
        raise Denied("Management reports not ported")
    def tenant_stats(self,*args,**kwargs):
        raise Denied("Management reports not ported")

def handler(core):
    from .server import handler as base_handler
    Base=base_handler(core)
    class Pilot(Base):
        def dispatch(self,post):
            paths=FULL_PATHS if getattr(core,"full_pilot",False) else PATHS
            if self.path not in paths:return self.reply(404,{"error":"Outside PostgreSQL pilot"})
            try:return super().dispatch(post)
            except psycopg.IntegrityError:return self.reply(409,{"error":"Database conflict"})
            except (psycopg.Error,TimeoutError):return self.reply(503,{"error":"PostgreSQL unavailable"})
    return Pilot

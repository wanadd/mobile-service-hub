import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from psycopg.conninfo import conninfo_to_dict
from msh import production_runtime as runtime
from msh.core import Denied


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name).resolve()
        self.secret=self.root/"service";self.secret.write_text("a"*48);self.secret.chmod(0o600)
        ca=self.root/"ca.pem";ca.write_text("synthetic CA");ca.chmod(0o600)
        self.doc=dict(schema=1,db_host="db.example.test",db_port=5432,db_ca=str(ca),password_file=str(self.secret),state_dir=str(self.root),api_origin="https://api.example.test",admin_origin="https://admin.example.test")

    def test_fixed_identity_and_tls(self):
        with patch.dict(os.environ,{},clear=True):d=conninfo_to_dict(runtime.connection_info(runtime.config(self.doc)))
        self.assertEqual((d["dbname"],d["user"],d["sslmode"],d["gssencmode"]),(runtime.DB,runtime.ROLE,"verify-full","disable"))
        self.assertEqual(d["host"],self.doc["db_host"])
        with patch.dict(os.environ,{"PGHOSTADDR":"127.0.0.1"},clear=True),self.assertRaises(Denied):runtime.connection_info(runtime.config(self.doc))

    def test_bad_config_and_secret_rejected(self):
        for change in (dict(schema=True),dict(db_host="host=/tmp"),dict(db_port=True),dict(api_origin="http://api.example.test"),dict(api_origin=self.doc["admin_origin"]),dict(admin_origin="https://admin.example.test/path"),dict(dsn="unsafe")):
            with self.subTest(change=change),self.assertRaises(ValueError):runtime.config(dict(self.doc,**change))
        self.secret.chmod(0o644)
        with self.assertRaises(Denied):runtime.config(self.doc)
        self.secret.chmod(0o600);link=self.root/"link";link.symlink_to(self.secret)
        with self.assertRaises(Denied):runtime.config(dict(self.doc,password_file=str(link)))

    def test_confirmation_precedes_connection(self):
        with patch("msh.production_runtime.psycopg.connect") as connect:
            with self.assertRaises(Denied):runtime.ProductionCandidate(self.doc)
            connect.assert_not_called()

    def fake(self,*,tls=True,privileged=False,table_change=None,membership=0):
        rows=[]
        for n in runtime.TABLES:
            rows.append(dict(name=n,owned=False,rd=True,ins=n not in runtime.READ_ONLY,upd=n not in runtime.READ_ONLY+runtime.APPEND_ONLY,del_=False,trunc=False,trig=False,refs=False))
        for r in rows:r["del"]=r.pop("del_") or r["upd"]
        if table_change:rows[0].update(table_change)
        c=Mock();results=[{"db":runtime.DB,"active":runtime.ROLE,"login":runtime.ROLE},{"ssl":tls},{"rolsuper":privileged},{"n":membership},{"db_create":False,"db_temp":False,"schema_create":False,"public_create":False},rows,[],{"sandbox":0},{"version":runtime.VERSION}]
        def execute(*args):
            v=results.pop(0);r=Mock();r.fetchone.return_value=v;r.fetchall.return_value=v;return r
        c.execute.side_effect=execute;return c

    def test_privilege_contract(self):
        runtime.verify_connection(self.fake())
        for opts in (dict(tls=False),dict(privileged=True),dict(membership=1),dict(table_change=dict(owned=True)),dict(table_change=dict(trunc=True))):
            with self.subTest(opts=opts),self.assertRaises(Denied):runtime.verify_connection(self.fake(**opts))

    def test_api_permissions(self):
        for table in ("admin_user","admin_session","admin_audit","business_goal","commercial_review","retail_record"):
            self.assertEqual(runtime.privileges(runtime.API_ROLE,table),(False,False,False,False))
        for table in ("station","staff_code","distribution_release","distribution_grant","service"):
            self.assertEqual(runtime.privileges(runtime.API_ROLE,table),(True,False,False,False))
        self.assertEqual(runtime.API_COLUMNS["org"],{"wallet","credits"})
        self.assertEqual(runtime.API_COLUMNS["operation"],{"status","finished","reason"})
        with patch.dict(os.environ,{},clear=True):d=conninfo_to_dict(runtime.connection_info(runtime.config(self.doc),runtime.API_ROLE))
        self.assertEqual(d["user"],runtime.API_ROLE)

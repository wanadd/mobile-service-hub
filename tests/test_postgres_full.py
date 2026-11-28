import unittest
from unittest.mock import Mock,patch
from contextlib import contextmanager
from msh.core import Denied
from msh.postgres_full import BASE_TABLES,PostgresAdmin,migrate,role_for
from msh.postgres_snapshot import rehearse

class PostgresFullTests(unittest.TestCase):
    def test_role_scope(self):
        self.assertEqual(role_for("msh_rehearsal_0123456789ab"),"msh_runtime_0123456789ab")
        for schema in (None,"public","msh_rehearsal_0123456789ab;"):
            with self.assertRaises(Denied):role_for(schema)
        self.assertEqual(len(BASE_TABLES),30)
    def test_migration_confirmation_before_database(self):
        conn=Mock()
        with self.assertRaises(Denied):migrate(conn,"bad","public")
        conn.transaction.assert_not_called()
    def test_runtime_confirmation_before_filesystem(self):
        with self.assertRaises(Denied):PostgresAdmin("bad","public","/does-not-exist")
    def test_restore_confirmation_before_database(self):
        with self.assertRaises(Denied):rehearse(Mock(),"bad","public")
    def test_metrics_rejects_raw_endpoint(self):
        core=object.__new__(PostgresAdmin)
        db=Mock()
        @contextmanager
        def tx():yield db
        core.tx=tx
        with self.assertRaises(ValueError):core.persist_metrics("a"*32,{"responses":[{"endpoint":"/private/token","status":500,"count":1}]})
        db.execute.assert_not_called()
    def test_metrics_snapshot_idempotent_sql(self):
        core=object.__new__(PostgresAdmin)
        db=Mock()
        @contextmanager
        def tx():yield db
        core.tx=tx
        core.persist_metrics("b"*32,{"responses":[{"endpoint":"/v2/overview","status":200,"count":8}]})
        statement,args=db.execute.call_args.args
        self.assertIn("GREATEST",statement)
        self.assertEqual(args[:4],("b"*32,"/v2/overview",200,8))

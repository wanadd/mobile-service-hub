"""Fast guard tests; real PostgreSQL checks run with pg-rehearsal.sh --runtime."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from msh.core import Denied
from msh.postgres_pilot import ConnectionAdapter,PostgresPilot,local_socket

class PostgresPilotTests(unittest.TestCase):
    def test_requires_explicit_rehearsal(self):
        for schema,confirmed in (("public",True),("msh_rehearsal_0123456789ab",False)):
            with self.assertRaises(Denied):
                PostgresPilot("host=127.0.0.1",schema,confirmed=confirmed)
    def test_rejects_remote(self):
        with self.assertRaises(Denied):
            local_socket("host=127.0.0.1 port=55439 dbname=postgres")
    def test_rejects_non_rehearsal_path(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(Denied):
                local_socket(f"host={t} port=55439 dbname=postgres")
    def test_parameter_binding(self):
        c=Mock()
        a=ConnectionAdapter(c)
        a.execute("SELECT * FROM org WHERE id=?",("x' OR 1=1",))
        c.execute.assert_called_once_with("SELECT * FROM org WHERE id=%s",("x' OR 1=1",))
    def test_fails_closed_on_sqlite_constructs(self):
        c=Mock();a=ConnectionAdapter(c)
        for q,args in (("PRAGMA foreign_keys",()),("SELECT * FROM sqlite_master",()),("INSERT OR REPLACE INTO app VALUES(?)",("x",)),("SELECT ?; SELECT 1",(1,)),("SELECT ?",()),("SELECT %s",(1,))):
            with self.subTest(q=q),self.assertRaises(ValueError):a.execute(q,args)
        c.execute.assert_not_called()

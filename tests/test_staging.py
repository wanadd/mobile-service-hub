import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from msh.core import Denied
from msh.staging import dsn,secret,Staging,OWNER,SERVICE,APPEND_ONLY,READ_ONLY
from msh.staging_export import entries
from psycopg.conninfo import conninfo_to_dict

class StagingTests(unittest.TestCase):
    def test_service_dsn_fixed(self):
        d=conninfo_to_dict(dsn(SERVICE,"synthetic"))
        self.assertEqual((d["host"],d["dbname"],d["user"]),("db","msh_staging",SERVICE))
        with self.assertRaises(Denied):dsn("postgres","synthetic")
    def test_secret_validation(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/"db_service";p.write_text("a"*64+"\n");p.chmod(0o400)
            self.assertEqual(secret("db_service",Path(t)),"a"*64)
            p.chmod(0o666)
            with self.assertRaises(ValueError):secret("db_service",Path(t))
            p.unlink();p.symlink_to("/dev/null")
            with self.assertRaises(OSError):secret("db_service",Path(t))
    def test_explicit_staging(self):
        with patch.dict(os.environ,{"MSH_STAGING":"0"}):
            with self.assertRaises(Denied):Staging("synthetic")
    def test_reference_validation(self):
        r={"id":"a"*32,"sha256":"b"*64,"size":12,"platform":"android"}
        self.assertEqual(entries([r,r]),{"b"*64+".apk":("b"*64,12)})
        with self.assertRaises(ValueError):entries([r,{**r,"size":13}])
        with self.assertRaises(ValueError):entries([{**r,"platform":"other"}])
    def test_protected_tables(self):
        self.assertIn("ledger",APPEND_ONLY)
        self.assertIn("staff_attribution",APPEND_ONLY)
        self.assertIn("msh_schema_version",READ_ONLY)

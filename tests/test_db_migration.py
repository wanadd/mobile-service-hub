import sqlite3
import tempfile
import unittest
from pathlib import Path

from msh.admin import Admin
from msh.core import Denied
from msh.db_migration import rehearse,read_state


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve();self.src=self.root/"old.sqlite3";self.dest=self.root/"new.sqlite3"
        a=Admin(self.src);a.org("Synthetic","internal")
        with a.tx() as db:
            for t in ("distribution_observation","distribution_grant","distribution_release"):db.execute("DROP TABLE "+t)

    def test_additive_preserves_all_existing_rows(self):
        before=self.src.read_bytes();schemas,rows=read_state(self.src)
        result=rehearse(self.src,self.dest,confirmed=True)
        self.assertEqual(result["target_tables"],30);self.assertEqual(len(result["added_tables"]),3)
        self.assertEqual(self.src.read_bytes(),before)
        _,after=read_state(self.dest);self.assertEqual({k:after[k] for k in schemas},rows)
        with self.assertRaises(ValueError):rehearse(self.src,self.dest,confirmed=True)

    def test_confirmation_and_unknown_schema(self):
        with self.assertRaises(Denied):rehearse(self.src,self.dest)
        with sqlite3.connect(self.src) as db:db.execute("CREATE TABLE unknown(id INTEGER PRIMARY KEY)")
        with self.assertRaises(ValueError):rehearse(self.src,self.dest,confirmed=True)
        self.assertFalse(self.dest.exists())

    def test_trigger_not_executed(self):
        with sqlite3.connect(self.src) as db:db.execute("CREATE TRIGGER unexpected AFTER INSERT ON service BEGIN DELETE FROM org; END")
        before=self.src.read_bytes()
        with self.assertRaises(Denied):rehearse(self.src,self.dest,confirmed=True)
        self.assertFalse(self.dest.exists());self.assertEqual(self.src.read_bytes(),before)

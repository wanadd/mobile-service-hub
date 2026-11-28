import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock,patch
from msh.ios_install import Package
from msh.ipa import IPAError
from msh.ios_dispatch import route,execute
from msh.ios_compat import observe,observations

class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.p=Package("Test","org.example.test","1.0","42","library","Synthetic","a"*64)
    def test_archive_always_manual(self):
        for platform in ("darwin","win32"):
            for commercial in (True,False):
                self.assertEqual(route(self.p,platform=platform,commercial=commercial).mode,"manual")
    def test_configurator_optional(self):
        p=replace(self.p,method="configurator")
        self.assertEqual(route(p,platform="darwin",configurator=self.root/"missing").mode,"missing")
        self.assertEqual(route(p,platform="darwin",configurator=self.root).mode,"manual")
    def test_purchase_manual(self):
        self.assertEqual(route(replace(self.p,method="purchase")).mode,"manual")
    def test_adhoc_route(self):
        p=replace(self.p,method="adhoc_test")
        self.assertEqual(route(p,platform="darwin",test_policy="configured").mode,"executor")
        self.assertEqual(route(p,platform="darwin").mode,"blocked")
        self.assertEqual(route(p,platform="win32",test_policy="configured").mode,"blocked")
        self.assertEqual(route(p,platform="darwin",test_policy="configured",commercial=True).mode,"blocked")
    def test_archive_never_executed(self):
        with patch("msh.ios_dispatch.adhoc") as installer:
            for method in ("purchase","library","configurator"):
                with self.assertRaises(IPAError):execute(replace(self.p,method=method),"synthetic-device","15.8.8","iPhone9,3",Mock(),owner_confirmed=True,authorization=True)
            installer.assert_not_called()
    def test_adhoc_delegation(self):
        p=replace(self.p,method="adhoc_test");v=Mock()
        with patch("msh.ios_dispatch.adhoc") as installer:
            execute(p,"synthetic-device","15.8.8","iPhone9,3",v,owner_confirmed=True,authorization=True)
            installer.assert_called_once_with(p,"synthetic-device","15.8.8","iPhone9,3",v,owner_confirmed=True,authorized_test=True)
    def test_commercial_block(self):
        with patch("msh.ios_dispatch.adhoc") as installer:
            with self.assertRaises(IPAError):execute(replace(self.p,method="adhoc_test"),"synthetic-device","15.8.8","iPhone9,3",Mock(),commercial=True)
            installer.assert_not_called()

class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"observations.db"
        self.p=Package("Test","org.example.test","1.0","42","purchase","Synthetic")
        self.verify=Mock();self.query=Mock(return_value=("1.0","42"))
    def save(self,status="launch_reported_ok",**kw):
        opts=dict(path=self.path,query=self.query,catalog=lambda:(self.p,),owner_confirmed=True);opts.update(kw)
        return observe(self.p,"synthetic-private-device","iPhone16,2","18.5",self.verify,status,**opts)
    def test_exact_observations(self):
        row=self.save();self.assertEqual(row.status,"launch_reported_ok")
        self.save();self.save("launch_reported_failed")
        rows=observations(self.p,path=self.path)
        self.assertEqual(len(rows),2)
        self.assertNotIn(b"synthetic-private-device",self.path.read_bytes())
        self.assertEqual(observations(replace(self.p,build="43"),path=self.path),())
    def test_mismatch_no_record(self):
        self.query.return_value=("1.0","43")
        with self.assertRaises(IPAError):self.save()
        self.assertFalse(self.path.exists())
    def test_no_consent(self):
        with self.assertRaises(IPAError):self.save(owner_confirmed=False)
        self.query.assert_not_called()
    def test_empty_matrix(self):
        self.assertEqual(observations(self.p,path=self.path),())
        self.assertFalse(self.path.exists())

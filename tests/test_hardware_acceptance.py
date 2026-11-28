import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from msh.hardware_acceptance import readiness,observe_trial,publish
from msh.ios_install import Package
from msh.ipa import IPAError

class LabTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.p=Package("Test","org.example.test","1.0","42","library","Synthetic","a"*64)
        self.check=Mock(return_value=SimpleNamespace(code="ready",local_id="private-device"))
        self.query=Mock(side_effect=[None,("1.0","42"),("1.0","42")])
        self.factory=Mock(return_value=SimpleNamespace(key=lambda name,**kw:{"ProductType":"iPhone16,2","ProductVersion":"18.5"}[name]))
    def observe(self,**kw):
        opts=dict(owner_confirmed=True,checker=self.check,query=self.query,device_factory=self.factory,
                  catalog=lambda:(self.p,),continue_prompt=lambda _: "CHECK",launch_prompt=lambda _: "OK")
        opts.update(kw);return observe_trial(self.p,**opts)
    def test_readiness_no_identifiers(self):
        r=readiness(checker=self.check,finder=lambda n:"/private/path/"+n,ios_catalog=lambda:(self.p,),android_catalog=lambda:(),configurator=self.root/"configurator")
        raw=json.dumps(r)
        self.assertNotIn("private-device",raw);self.assertNotIn("/private/path",raw)
        self.assertFalse(r["release_approved"]);self.assertEqual(r["catalogs"]["ios"]["entries"],1)
    def test_invalid_catalog(self):
        r=readiness(checker=self.check,ios_catalog=Mock(side_effect=ValueError()),android_catalog=lambda:())
        self.assertEqual(r["catalogs"]["ios"]["status"],"invalid")
    def test_no_consent(self):
        with self.assertRaises(IPAError):self.observe(owner_confirmed=False)
        self.query.assert_not_called()
    def test_exact_after_manual_launch(self):
        r=self.observe()
        self.assertEqual(r["result"],"exact_version_observed")
        self.assertEqual(r["launch_report"],"owner_reported_ok")
        self.assertFalse(r["install_causality_verified"])
        self.assertNotIn("private-device",json.dumps(r))
    def test_preexisting(self):
        self.query.side_effect=[("1.0","42")]
        prompt=Mock()
        self.assertEqual(self.observe(continue_prompt=prompt)["result"],"preexisting")
        prompt.assert_not_called()
    def test_cancel(self):
        self.assertEqual(self.observe(continue_prompt=lambda _: "NO")["result"],"cancelled")
        self.query.assert_called_once()
    def test_wrong_version(self):
        self.query.side_effect=[None,("1.0","43")]
        prompt=Mock()
        self.assertEqual(self.observe(launch_prompt=prompt)["result"],"different_version")
        prompt.assert_not_called()
    def test_device_changed(self):
        self.check.side_effect=[SimpleNamespace(code="ready",local_id="private-device"),SimpleNamespace(code="ready",local_id="other-device")]
        with self.assertRaises(IPAError):self.observe()
        self.query.assert_not_called()
    def test_launch_failure_reported(self):
        self.assertEqual(self.observe(launch_prompt=lambda _: "FAILED")["launch_report"],"owner_reported_failed")
    def test_no_overwrite(self):
        p=self.root/"report.json";publish({"a":1},p)
        with self.assertRaises(FileExistsError):publish({"a":2},p)
        self.assertEqual(json.loads(p.read_text()),{"a":1})

import hashlib
import tempfile
import unittest
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock,patch
from types import SimpleNamespace
from msh.ios_native_transport import transfer
from msh.ios_native_worker import invoke,main
from msh.ios_install import Package
from msh.ipa import IPAError

class TransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.ipa"
        self.path.write_bytes(b"synthetic archive")
        self.digest=hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.t=Mock()
        self.t.digest.return_value=(self.path.stat().st_size,self.digest)
        self.context=Mock();self.context.__enter__=Mock(return_value=self.t);self.context.__exit__=Mock(return_value=False)
        self.factory=Mock(return_value=self.context);self.verify=Mock();self.absent=Mock(return_value=True)
    def go(self):
        return transfer(self.path,"synthetic-device",self.digest,self.verify,self.absent,factory=self.factory)
    def test_verified_upload_then_install(self):
        remote=self.go();self.assertRegex(remote,r"^PublicStaging/msh-[0-9a-f]{32}$")
        self.t.create.assert_called_once_with(remote)
        self.t.upload.assert_called_once_with(self.path,remote+"/package.ipa")
        self.t.digest.assert_called_once_with(remote+"/package.ipa",self.path.stat().st_size)
        self.t.install.assert_called_once_with(remote+"/package.ipa")
        self.assertEqual(self.absent.call_count,2)
        self.assertEqual(self.verify.call_count,3)
        self.assertEqual([c[0] for c in self.t.method_calls],["create","upload","digest","install"])
    def test_corrupt_upload(self):
        self.t.digest.return_value=(self.path.stat().st_size,"0"*64)
        with self.assertRaises(IPAError):self.go()
        self.t.install.assert_not_called()
    def test_preexisting_no_upload(self):
        self.absent.return_value=False
        with self.assertRaises(IPAError):self.go()
        self.factory.assert_not_called()
    def test_presence_changed_after_upload(self):
        self.absent.side_effect=[True,False]
        with self.assertRaises(IPAError):self.go()
        self.t.install.assert_not_called()
    def test_device_changed_after_upload(self):
        self.verify.side_effect=[None,IPAError("changed")]
        with self.assertRaises(IPAError):self.go()
        self.t.install.assert_not_called()
    def test_staging_collision(self):
        self.t.create.side_effect=IPAError("collision")
        with self.assertRaises(IPAError):self.go()
        self.t.upload.assert_not_called()
    def test_error_no_retry(self):
        self.t.install.side_effect=IPAError("uncertain")
        with self.assertRaises(IPAError):self.go()
        self.t.install.assert_called_once()

class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.p=Package("Test","org.example.test","1","42","adhoc_test","Synthetic","a"*64)
    def run_worker(self,runner,**kw):
        opts={"owner_confirmed":True,"authorized_test":True};opts.update(kw)
        return invoke(self.p,"synthetic-device",runner=runner,**opts)
    def test_consent_before_process(self):
        runner=Mock()
        with self.assertRaises(IPAError):self.run_worker(runner,authorized_test=False)
        runner.assert_not_called()
    def test_exact_response(self):
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=json.dumps(dict(status="version_observed",version="1",build="42",launch_verified=False)).encode()))
        self.assertEqual(self.run_worker(runner).status,"version_observed")
        self.assertIn(self.p.sha256,runner.call_args.args[0])
        self.assertEqual(runner.call_args.kwargs["timeout"],1200)
    def test_timeout_and_wrong_version(self):
        runner=Mock(side_effect=subprocess.TimeoutExpired("worker",1200))
        self.assertEqual(self.run_worker(runner).status,"uncertain")
        runner.assert_called_once()
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=b'{"status":"version_observed","version":"9","build":"42","launch_verified":false}'))
        self.assertEqual(self.run_worker(runner).status,"uncertain")
    def test_worker_rejects_missing_catalog(self):
        with patch("msh.ios_native_worker.load_packages",return_value=()),patch("msh.ios_native_worker.execute") as execute:
            self.assertEqual(main(["synthetic-device",self.p.bundle,"1","42",self.p.sha256,"--confirmed-test"]),1)
            execute.assert_not_called()
    def test_no_fallback(self):
        from msh.ios_dispatch import execute
        with patch("msh.ios_native_worker.invoke",return_value=SimpleNamespace(status="uncertain")) as invoke_fn,patch("msh.ios_dispatch.adhoc") as cli:
            self.assertEqual(execute(self.p,"synthetic-device","15.8.8","iPhone9,3",Mock(),owner_confirmed=True,authorization=True,backend="native").status,"uncertain")
            invoke_fn.assert_called_once();cli.assert_not_called()

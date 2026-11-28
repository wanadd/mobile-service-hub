import hashlib
import json
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from msh.ios_install import Package, Result, inventory, check_queue, reconcile, load_packages, store_package
from msh.ipa import IPAError


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.p=Package("Demo","org.example.demo","1.0","42","purchase","Owner's authorized purchase")
        self.verify=Mock()

    def test_inventory_exact_filter(self):
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=plistlib.dumps([
            {"CFBundleIdentifier":self.p.bundle,"CFBundleShortVersionString":"1.0","CFBundleVersion":"42"}])))
        self.assertEqual(inventory("synthetic-device",self.p.bundle,runner),("1.0","42"))
        args=runner.call_args.args[0]
        self.assertIn("--xml",args)
        self.assertEqual(args[args.index("-b")+1],self.p.bundle)
        self.assertNotIn("install",args)

    def test_inventory_reject_wrong_bundle(self):
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=plistlib.dumps([{"CFBundleIdentifier":"other.app"}])))
        with self.assertRaises(IPAError): inventory("synthetic-device",self.p.bundle,runner)

    def test_inventory_error_not_absent(self):
        runner=Mock(return_value=SimpleNamespace(returncode=1,stdout=plistlib.dumps([])))
        with self.assertRaises(IPAError): inventory("synthetic-device",self.p.bundle,runner)

    def test_baseline(self):
        result=check_queue((self.p,),"synthetic-device",self.verify,owner_confirmed=True,query=lambda *_:None)
        self.assertEqual(result[0].status,"absent")
        self.assertEqual(self.verify.call_count,2)

    def test_consent(self):
        query=Mock()
        with self.assertRaises(IPAError): check_queue((self.p,),"synthetic-device",self.verify,query=query)
        query.assert_not_called()

    def test_reconcile_new(self):
        r=reconcile((Result(self.p,"absent"),),"synthetic-device",self.verify,owner_confirmed=True,query=lambda *_:("1.0","42"))
        self.assertEqual(r[0].status,"new_version_observed")

    def test_preexisting_not_counted(self):
        r=reconcile((Result(self.p,"present_other","0.9","1"),),"synthetic-device",self.verify,owner_confirmed=True,query=lambda *_:("1.0","42"))
        self.assertEqual(r[0].status,"preexisting")

    def test_wrong_version(self):
        r=reconcile((Result(self.p,"absent"),),"synthetic-device",self.verify,owner_confirmed=True,query=lambda *_:("1.0","43"))
        self.assertEqual(r[0].status,"present_other")

    def test_duplicate_bundle(self):
        with self.assertRaises(IPAError): check_queue((self.p,self.p),"synthetic-device",self.verify,owner_confirmed=True,query=Mock())

    def test_disconnected(self):
        self.verify.side_effect=RuntimeError("Disconnected")
        query=Mock()
        with self.assertRaises(RuntimeError): check_queue((self.p,),"synthetic-device",self.verify,owner_confirmed=True,query=query)
        query.assert_not_called()

    def test_manifest(self):
        from dataclasses import asdict
        path=self.root/"manifest.json"
        path.write_text(json.dumps({"schema":1,"packages":[asdict(self.p)]}))
        self.assertEqual(load_packages(path),(self.p,))

    def test_invalid_method(self):
        from dataclasses import asdict
        path=self.root/"manifest.json"
        row=asdict(self.p); row["method"]="enterprise"
        path.write_text(json.dumps({"schema":1,"packages":[row]}))
        with self.assertRaises(IPAError): load_packages(path)

    def package_file(self):
        source=self.root/"demo.ipa"
        with zipfile.ZipFile(source,"w") as z:
            z.writestr("Payload/Demo.app/Info.plist",plistlib.dumps({
                "CFBundleIdentifier":self.p.bundle,"CFBundleShortVersionString":"1.0",
                "CFBundleVersion":"42","CFBundleExecutable":"Demo"}))
            z.writestr("Payload/Demo.app/Demo",b"synthetic")
        digest=hashlib.sha256(source.read_bytes()).hexdigest()
        return source,Package("Demo",self.p.bundle,"1.0","42","adhoc_test","test",digest)

    def test_vault_verified_copy_no_overwrite(self):
        source,p=self.package_file()
        vault=self.root/"vault";vault.mkdir()
        dest=store_package(source,vault,p,owner_confirmed=True)
        self.assertEqual(dest.read_bytes(),source.read_bytes())
        with self.assertRaises(FileExistsError): store_package(source,vault,p,owner_confirmed=True)

    def test_vault_changed_hash(self):
        source,p=self.package_file()
        source.write_bytes(b"changed")
        vault=self.root/"vault";vault.mkdir()
        with self.assertRaises(IPAError): store_package(source,vault,p,owner_confirmed=True)
        self.assertFalse(list(vault.iterdir()))

    def test_vault_wrong_metadata(self):
        from dataclasses import replace
        source,p=self.package_file()
        vault=self.root/"vault";vault.mkdir()
        with self.assertRaises(IPAError): store_package(source,vault,replace(p,build="43"),owner_confirmed=True)
        self.assertFalse(list(vault.iterdir()))

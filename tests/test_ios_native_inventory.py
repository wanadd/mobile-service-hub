import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from msh.ios_native_inventory import decode,inventory
from msh.ipa import IPAError

BUNDLE="org.example.demo"

class NativeInventoryTests(unittest.TestCase):
    def test_absence(self):
        self.assertIsNone(decode({},BUNDLE))
    def test_exact(self):
        self.assertEqual(decode({BUNDLE:{"CFBundleIdentifier":BUNDLE,"CFBundleShortVersionString":"1.0","CFBundleVersion":"42"}},BUNDLE),("1.0","42"))
    def test_foreign_identity(self):
        with self.assertRaises(IPAError):decode({"org.example.other":{}},BUNDLE)
        with self.assertRaises(IPAError):decode({BUNDLE:{"CFBundleIdentifier":"org.example.other","CFBundleShortVersionString":"1","CFBundleVersion":"42"}},BUNDLE)
    def test_missing_version(self):
        with self.assertRaises(IPAError):decode({BUNDLE:{"CFBundleIdentifier":BUNDLE}},BUNDLE)
    def test_worker_timeout(self):
        r=Mock(side_effect=subprocess.TimeoutExpired("worker",30))
        with self.assertRaises(IPAError):inventory("synthetic-device",BUNDLE,r)
    def test_worker_exit(self):
        for response in (SimpleNamespace(returncode=1,stdout=b"null"),
                         SimpleNamespace(returncode=0,stdout=b'["1",42]'),
                         SimpleNamespace(returncode=0,stdout=b"x"*4097)):
            with self.subTest(response=response.returncode),self.assertRaises(IPAError):
                inventory("synthetic-device",BUNDLE,Mock(return_value=response))
    def test_worker_output(self):
        r=Mock(return_value=SimpleNamespace(returncode=0,stdout=b'["1","42"]'))
        self.assertEqual(inventory("synthetic-device",BUNDLE,r),("1","42"))
        self.assertEqual(r.call_args.kwargs["timeout"],30)
        self.assertEqual(r.call_args.args[0][-2:],["synthetic-device",BUNDLE])
    def test_bad_target_no_execution(self):
        r=Mock()
        with self.assertRaises(IPAError):inventory("--bad",BUNDLE,r)
        r.assert_not_called()
    def test_default_mac_dispatch(self):
        from msh.ios_install import inventory as app_inventory
        with patch("msh.ios_install.sys.platform","darwin"),patch("msh.ios_native_inventory.inventory",return_value=None) as native:
            self.assertIsNone(app_inventory("synthetic-device",BUNDLE))
            native.assert_called_once_with("synthetic-device",BUNDLE)

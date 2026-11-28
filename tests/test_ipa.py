import hashlib
import plistlib
import stat
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from msh.ipa import inspect, IPAError


class IPATests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.ipa"
        self.info={"CFBundleIdentifier":"org.example.demo","CFBundleShortVersionString":"1.2",
                   "CFBundleVersion":"42","CFBundleExecutable":"Demo","MinimumOSVersion":"17.0","UIDeviceFamily":[1]}
        self.profile={"ExpirationDate":datetime(2030,1,1),"Entitlements":{"application-identifier":"TEAM.org.example.demo"},
                      "ApplicationIdentifierPrefix":["TEAM"],"ProvisionedDevices":["test-device"]}
        self.calls=[]
        self.signature=0
        self.write()

    def write(self, extra=None, profile=True):
        with zipfile.ZipFile(self.path,"w") as z:
            z.writestr("Payload/Demo.app/Info.plist",plistlib.dumps(self.info))
            z.writestr("Payload/Demo.app/Demo",b"synthetic executable")
            if profile:
                z.writestr("Payload/Demo.app/embedded.mobileprovision",b"synthetic")
            if extra:
                z.writestr(*extra)

    def runner(self,args):
        self.calls.append(args)
        return SimpleNamespace(returncode=self.signature if args[0].endswith("codesign") else 0,
                               stdout=plistlib.dumps(self.profile) if args[0].endswith("security") else b"")

    def check(self, **kw):
        return inspect(self.path,"test-device","18.5","iPhone16,2",owner_confirmed=True,runner=self.runner,
                       now=datetime(2026,11,28,tzinfo=timezone.utc),**kw)

    def test_metadata(self):
        r=self.check(expected_bundle="org.example.demo",expected_sha256=hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual((r.bundle,r.version,r.build),("org.example.demo","1.2","42"))
        self.assertEqual((r.os_check,r.family_check,r.catalog_check),("meets_minimum","declared","match"))
        self.assertEqual(r.signature,"local_pass")
        self.assertEqual(r.hash_check,"matches_reference")
        self.assertEqual(r.profile,"decoded_untrusted")
        self.assertEqual(r.device_check,"listed")
        self.assertEqual(r.authorization,"unverified")
        self.assertEqual(r.installation,"not_tested")
        self.assertNotIn("test-device",repr(r))

    def test_consent(self):
        with self.assertRaises(IPAError): inspect(self.path,"test-device","18.5","iPhone16,2")
        self.assertEqual(self.calls,[])

    def test_hash_mismatch(self):
        with self.assertRaises(IPAError): self.check(expected_sha256="0"*64)
        self.assertEqual(self.calls,[])

    def test_hash_without_reference(self):
        self.assertEqual(self.check().hash_check,"calculated_only")

    def test_old_os(self):
        self.info["MinimumOSVersion"]="26.0"; self.write()
        self.assertEqual(self.check().os_check,"too_old")

    def test_family(self):
        self.info["UIDeviceFamily"]=[2]; self.write()
        self.assertEqual(self.check().family_check,"not_declared")

    def test_bundle_mismatch(self):
        self.assertEqual(self.check(expected_bundle="org.example.other").catalog_check,"mismatch")

    def test_bad_signature(self):
        self.signature=1
        self.assertEqual(self.check().signature,"local_fail")

    def test_no_profile(self):
        self.write(profile=False)
        self.assertEqual(self.check().profile,"absent")

    def test_expired(self):
        self.profile["ExpirationDate"]=datetime(2020,1,1)
        self.assertEqual(self.check().profile,"expired")

    def test_wrong_device(self):
        self.profile["ProvisionedDevices"]=["other-device"]
        self.assertEqual(self.check().device_check,"not_listed")

    def test_profile_bundle_mismatch(self):
        self.profile["Entitlements"]["application-identifier"]="TEAM.org.example.other"
        self.assertEqual(self.check().profile,"bundle_mismatch")

    def test_traversal(self):
        self.write(("../outside",b"x"))
        with self.assertRaises(IPAError): self.check()

    def test_symlink(self):
        z=zipfile.ZipInfo("Payload/Demo.app/link")
        z.create_system=3
        z.external_attr=(stat.S_IFLNK|0o777)<<16
        self.write((z,b"/etc/passwd"))
        with self.assertRaises(IPAError): self.check()

    def test_multiple_apps(self):
        self.write(("Payload/Other.app/Info.plist",b"x"))
        with self.assertRaises(IPAError): self.check()

    def test_case_collision(self):
        self.write(("Payload/Demo.app/info.plist",b"x"))
        with self.assertRaises(IPAError): self.check()

    def test_bad_archive(self):
        self.path.write_bytes(b"not zip")
        with self.assertRaises(IPAError): self.check()

    def test_missing_executable(self):
        self.info["CFBundleExecutable"]="not-here"; self.write()
        with self.assertRaises(IPAError): self.check()

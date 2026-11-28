import hashlib
import tempfile
import unittest
import datetime as dt
import plistlib
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from dataclasses import replace
from msh.ios_install import Package
from msh.ios_executor import Policy,execute,policy,verified_profile,run
from msh.ipa import IPAError,Inspection

class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.raw=b"synthetic test package"
        digest=hashlib.sha256(self.raw).hexdigest()
        self.package=Package("Test","org.example.test","1.0","42","adhoc_test","Synthetic",digest)
        (root/(digest+".ipa")).write_bytes(self.raw)
        self.config=Policy(root,root/"roots.pem","a"*64,"b"*64,"ABCDE12345")
        self.report=Inspection(digest,len(self.raw),self.package.bundle,"1.0","42","15.0","meets_minimum","declared","local_pass","decoded_untrusted",None,"development_or_adhoc","listed","match","matches_reference")
        self.verify=Mock()
        self.query=Mock(side_effect=[None,None,("1.0","42")])
        self.runner=Mock(return_value=SimpleNamespace(returncode=0))
        self.catalog=Mock(return_value=(self.package,))
        self.inspector=Mock(return_value=self.report)
        self.profile=Mock()
        self.addCleanup(patch.stopall)
        patch("msh.ios_executor.sys.platform","darwin").start()
        patch("msh.ios_executor.shutil.which",return_value="/trusted/ideviceinstaller").start()

    def run_install(self,**kwargs):
        args=dict(owner_confirmed=True,authorized_test=True,config=self.config,catalog=self.catalog,
                  query=self.query,inspect_fn=self.inspector,profile_check=self.profile,installer=self.runner)
        args.update(kwargs)
        return execute(self.package,"synthetic-device","18.5","iPhone16,2",self.verify,**args)

    def test_exact_version_observed_not_launch(self):
        result=self.run_install()
        self.assertEqual(result.status,"version_observed")
        self.assertFalse(result.launch_verified)
        self.assertEqual(self.runner.call_args.args[0][0:5],["/trusted/ideviceinstaller","-u","synthetic-device","-w","install"])
        self.runner.assert_called_once()

    def test_no_consent(self):
        for key in ("owner_confirmed","authorized_test"):
            with self.assertRaises(IPAError):self.run_install(**{key:False})
        self.runner.assert_not_called()

    def test_manual_method_denied(self):
        self.package=replace(self.package,method="library")
        with self.assertRaises(IPAError):self.run_install()
        self.runner.assert_not_called()

    def test_manifest_changed(self):
        self.catalog.side_effect=[(self.package,),()]
        with self.assertRaises(IPAError):self.run_install()
        self.runner.assert_not_called()

    def test_preexisting(self):
        self.query.side_effect=[("0.9","1")]
        self.assertEqual(self.run_install().status,"preexisting")
        self.inspector.assert_not_called()
        self.runner.assert_not_called()

    def test_second_inventory_blocks_install(self):
        self.query.side_effect=[None,("0.9","1")]
        self.assertEqual(self.run_install().status,"preexisting")
        self.runner.assert_not_called()

    def test_bad_preflight(self):
        for field,value in (("signature","local_fail"),("profile","expired"),("device_check","not_listed"),("family_check","unknown"),("os_check","too_old"),("build","43"),("hash_check","calculated_only")):
            self.query.side_effect=[None]
            self.inspector.return_value=replace(self.report,**{field:value})
            with self.subTest(field=field),self.assertRaises(IPAError):self.run_install()
        self.runner.assert_not_called()

    def test_tampered_vault(self):
        (self.config.vault/(self.package.sha256+".ipa")).write_bytes(b"tampered")
        with self.assertRaises(IPAError):self.run_install()
        self.runner.assert_not_called()

    def test_profile_check_failure(self):
        def inspect(*args,**kwargs):
            kwargs["app_check"](self.config.vault,{})
        self.inspector.side_effect=inspect
        self.profile.side_effect=IPAError("untrusted")
        with self.assertRaises(IPAError):self.run_install()
        self.runner.assert_not_called()

    def test_failed_tool_even_exact_inventory_uncertain(self):
        self.runner.return_value=SimpleNamespace(returncode=1)
        self.assertEqual(self.run_install().status,"uncertain")
        self.runner.assert_called_once()

    def test_wrong_version_uncertain(self):
        self.query.side_effect=[None,None,("1.1","43")]
        self.assertEqual(self.run_install().status,"uncertain")

    def test_timeout_no_retry(self):
        self.runner.side_effect=TimeoutError()
        self.assertEqual(self.run_install().status,"uncertain")
        self.runner.assert_called_once()

    def test_missing_policy(self):
        with patch.dict("os.environ",{"MSH_IOS_TEST_POLICY":""}):
            with self.assertRaises(IPAError):policy()


@unittest.skipUnless(shutil.which("openssl"),"OpenSSL required")
class ProfileTests(unittest.TestCase):
    def setUp(self):
        from cryptography import x509
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives import hashes,serialization
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives.serialization import pkcs7
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.app=self.root/"Test.app";self.app.mkdir()
        self.now=dt.datetime.now(dt.timezone.utc)
        self.key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"Synthetic test root")])
        self.cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(self.key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(self.now-dt.timedelta(days=1))
                   .not_valid_after(self.now+dt.timedelta(days=1))
                   .add_extension(x509.BasicConstraints(ca=True,path_length=None),critical=True)
                   .sign(self.key,hashes.SHA256()))
        roots=self.root/"roots.pem";roots.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))
        self.leaf=self.cert.public_bytes(serialization.Encoding.DER)
        self.policy=Policy(self.root,roots,hashlib.sha256(roots.read_bytes()).hexdigest(),self.cert.fingerprint(hashes.SHA256()).hex(),"ABCDE12345")
        self.ent={"application-identifier":"ABCDE12345.org.example.test","com.apple.developer.team-identifier":"ABCDE12345","get-task-allow":False}
        self.data={"ExpirationDate":(self.now+dt.timedelta(hours=1)).replace(tzinfo=None),"Entitlements":self.ent,
                   "TeamIdentifier":["ABCDE12345"],"ProvisionedDevices":["synthetic-device"],"DeveloperCertificates":[self.leaf]}
    def sign(self):
        from cryptography.hazmat.primitives import hashes,serialization
        from cryptography.hazmat.primitives.serialization import pkcs7
        raw=pkcs7.PKCS7SignatureBuilder().set_data(plistlib.dumps(self.data)).add_signer(self.cert,self.key,hashes.SHA256()).sign(serialization.Encoding.DER,[pkcs7.PKCS7Options.Binary])
        (self.app/"embedded.mobileprovision").write_bytes(raw)
    def runner(self,args,**kwargs):
        if args[0]=="/usr/bin/codesign":
            if args[2].startswith("--extract-certificates="):
                Path(args[2].split("=",1)[1]+"0").write_bytes(self.leaf)
                return SimpleNamespace(returncode=0,stdout=b"")
            return SimpleNamespace(returncode=0,stdout=plistlib.dumps(self.ent))
        return run(args,**kwargs)
    def check(self,p=None):
        verified_profile(self.app,p or self.policy,"synthetic-device","org.example.test",self.runner,now=self.now)
    def test_real_cms_signature_synthetic_certificate(self):
        self.sign();self.check()
    def test_unlisted_and_wrong_pin_rejected(self):
        self.sign()
        with self.assertRaises(IPAError):self.check(replace(self.policy,signer_sha256="0"*64))
        self.data["ProvisionedDevices"]=["different-device"];self.sign()
        with self.assertRaises(IPAError):self.check()
    def test_tampered_cms_rejected(self):
        self.sign()
        p=self.app/"embedded.mobileprovision"
        raw=p.read_bytes();p.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        with self.assertRaises(IPAError):self.check()

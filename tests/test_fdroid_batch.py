import io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from msh.fdroid_batch import PACKAGES,version,one,batch,main,AndroidError

P=PACKAGES[0]
def response(package=P,v=123):
    return io.BytesIO(json.dumps({"packageName":package,"suggestedVersionCode":v,"packages":[{"versionCode":v}]}).encode())
class FdroidBatchTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(version(P,lambda *a:response()),123)
        with self.assertRaises(AndroidError):version(P,lambda *a:response("other.app"))
        with self.assertRaises(AndroidError):version(P,lambda *a:response(v=True))
        with self.assertRaises(AndroidError):version("unknown.app",lambda *a:response())
    def test_fixed_version_url(self):
        receiver=Mock(return_value=(None,{}))
        one(P,Path("."),request=lambda *a:response(),receiver=receiver)
        self.assertEqual(receiver.call_args.args[2],f"https://f-droid.org/repo/{P}_123.apk")
        self.assertEqual(receiver.call_args.kwargs["version_code"],123)
    def test_batch_isolates_failure(self):
        def loader(p,root):
            if p==PACKAGES[1]:raise OSError("private path")
            return None,{"version_code":1,"version_name":"1","min_sdk":23,"sha256":"a"*64,"bytes":1}
        with tempfile.TemporaryDirectory() as d:
            r=batch(Path(d).resolve(),confirmed=True,packages=PACKAGES[:2],loader=loader)
            self.assertEqual(r["verified"],1)
            self.assertEqual(r["results"][1]["status"],"not_verified")
            self.assertNotIn("private path",str(r))
            self.assertFalse(r["results"][0]["approved"])
            self.assertFalse(r["results"][0]["publisher_pin_verified"])
    def test_explicit_batch(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(AndroidError):batch(Path(d),packages=PACKAGES[:1])
            with self.assertRaises(AndroidError):batch(Path(d),confirmed=True,packages=(P,P))

    def test_cli_selected_packages_only(self):
        selected = PACKAGES[-2:]
        args = ["fdroid_batch", "--confirmed", "--package", selected[0], "--package", selected[1]]
        with patch("sys.argv", args), patch("msh.fdroid_batch.batch", return_value={"requested":2,"verified":2}) as run, patch("builtins.print"):
            self.assertEqual(main(), 0)
        self.assertEqual(tuple(run.call_args.kwargs["packages"]), selected)
        self.assertTrue(run.call_args.kwargs["confirmed"])

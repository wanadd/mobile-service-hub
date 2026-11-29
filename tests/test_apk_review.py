import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from msh import apk_review, distribution
from msh.admin import Admin
from msh.admin_web import dashboard
from msh.core import Conflict, Denied


class APKReviewTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve();self.apk=self.root/"test.apk"
        self.apk.write_bytes(b"synthetic not an APK")
        self.sha=hashlib.sha256(self.apk.read_bytes()).hexdigest()
        self.record={"schema":1,"package":"org.example.review","version":"1.0","build":"7",
            "sha256":self.sha,"signers":["b"*64,"a"*64],"publisher_ref":"PUB-001",
            "rights_ref":"RIGHTS-001","scope":"repository_distribution"}
        self.actual={"package":self.record["package"],"version_name":"1.0","version_code":7,
            "sha256":self.sha,"observed_signers_sha256":["a"*64,"b"*64]}

    def validated(self,record=None):
        return apk_review.validate(record or self.record,self.record["package"],"1.0","7",self.sha)

    def core(self):
        a=Admin(self.root/"review.db");a.catalog_app(self.record["package"],"Demo","android","Synthetic")
        return a

    def import_(self,core,**overrides):
        args=dict(source=self.apk,app=self.record["package"],version="1.0",build="7",method="apk",
            digest=self.sha,provenance="documented review",confirmed=True,android_review=self.record)
        args.update(overrides)
        return distribution.import_release(core,**args)

    def test_canonical_order_and_bounded_provenance(self):
        record=self.validated();self.assertEqual(record["signers"],["a"*64,"b"*64])
        value=apk_review.provenance(record);self.assertLessEqual(len(value),500)
        self.assertEqual(apk_review.summary(value)["evidence_sha256"],apk_review.digest(record))
        self.assertIsNone(apk_review.summary("legacy"));self.assertIsNone(apk_review.summary(apk_review.PREFIX+"{}"))

    def test_reject_missing_scope_and_wrong_identity(self):
        with self.assertRaises(Denied):self.validated(dict(self.record,scope="personal_use"))
        for change in ({"sha256":"0"*64},{"build":"8"},{"signers":[]},{"signers":["a"*64]*2},{"rights_ref":"https://example.org/token"},{"schema":True}):
            with self.subTest(change=change),self.assertRaises(ValueError):self.validated(dict(self.record,**change))

    def test_exact_signer_set_not_subset(self):
        record=self.validated()
        apk_review.verify_staged(self.apk,record,lambda *_:self.actual)
        for change in ({"observed_signers_sha256":["a"*64]},{"observed_signers_sha256":["a"*64,"c"*64]},{"version_code":8}):
            with self.subTest(change=change),self.assertRaises(Denied):apk_review.verify_staged(self.apk,record,lambda *_:dict(self.actual,**change))

    def test_duplicate_and_symlink_evidence_rejected(self):
        path=self.root/"evidence.json";path.write_text('{"schema":1,"schema":1}')
        with self.assertRaises(ValueError):apk_review.read_record(path)
        link=self.root/"link.json";link.symlink_to(path)
        with self.assertRaises(ValueError):apk_review.read_record(link)

    def test_import_requires_fresh_check_and_remains_inactive(self):
        core=self.core()
        with patch("msh.apk_intake.inspect",return_value=dict(self.actual,observed_signers_sha256=["c"*64])):
            with self.assertRaises(Denied):self.import_(core)
        with core.tx() as db:self.assertEqual(db.execute("SELECT count(*) n FROM distribution_release").fetchone()["n"],0)
        with patch("msh.apk_intake.inspect",return_value=self.actual) as inspect:
            rid=self.import_(core)
            self.assertEqual(self.import_(core),rid)
            self.assertEqual(inspect.call_count,2)
            with self.assertRaises(Conflict):self.import_(core,android_review=dict(self.record,rights_ref="RIGHTS-002"))
        with core.tx() as db:
            row=db.execute("SELECT * FROM distribution_release WHERE id=?",(rid,)).fetchone()
            self.assertEqual(row["active"],0)
            self.assertEqual(db.execute("SELECT count(*) n FROM distribution_grant").fetchone()["n"],0)
        with self.assertRaises(Denied):self.import_(core,android_review=None,provenance=apk_review.provenance(self.validated()))

    def test_owner_visibility_and_tenant_redaction(self):
        core=self.core();org=core.org("One","internal");other=core.org("Other","internal")
        core.create_user("root","Synthetic password 123!","owner")
        core.create_user("manager","Synthetic password 123!","manager",org)
        owner=core.login("root","Synthetic password 123!");manager=core.login("manager","Synthetic password 123!")
        csrf=core.dashboard(owner)["actor"]["csrf"]
        with patch("msh.apk_intake.inspect",return_value=self.actual):rid=self.import_(core)
        d=core.dashboard(owner);self.assertEqual(d["distribution"]["releases"][0]["review_status"],"operator_documented")
        self.assertIn("RIGHTS-001",dashboard(d))
        self.assertEqual(core.dashboard(manager)["distribution"]["releases"],[])
        core.mutate(owner,csrf,"release_grant",{"release":rid,"org":org,"active":1,"confirmed":True})
        scoped=core.dashboard(manager)
        self.assertEqual(scoped["distribution"]["releases"][0]["review_status"],"operator_documented")
        self.assertNotIn("RIGHTS-001",json.dumps(scoped));self.assertNotIn("PUB-001",dashboard(scoped))
        self.assertEqual(core.dashboard(owner,other)["distribution"]["releases"],[])

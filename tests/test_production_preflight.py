import unittest
from unittest.mock import patch
from msh import acceptance,production_preflight,release


class ProductionPreflightTests(unittest.TestCase):
    def doc(self):
        return {"schema":1,"version":release.VERSION,"checks":[{"id":k,"status":"passed","evidence":"synthetic fixture"} for k in acceptance.REQUIRED]}

    def test_empty_trust_and_manual_blockers(self):
        d=self.doc();d["checks"][0]["status"]="partial"
        with patch("msh.package_manifest.PUBLIC_KEY_HEX",""),patch("msh.release_trust.PUBLIC_KEY_HEX",""),patch("msh.release_trust.SIGNER_SHA256",""),patch("msh.release_trust.MANIFEST_URL",""):
            report=production_preflight.evaluate(d)
        self.assertFalse(report["ready"])
        self.assertEqual(len(report["open_acceptance_ids"]),1)
        self.assertTrue(all(r["status"]=="blocked" for r in report["checks"]))

    def test_even_complete_manual_evidence_does_not_authorize_deployment(self):
        with patch("msh.package_manifest.PUBLIC_KEY_HEX","a"*64),patch("msh.release_trust.PUBLIC_KEY_HEX","b"*64),patch("msh.release_trust.SIGNER_SHA256","c"*64),patch("msh.release_trust.MANIFEST_URL","https://updates.example.org/manifest.json"):
            report=production_preflight.evaluate(self.doc())
        self.assertFalse(report["ready"])
        self.assertEqual([r["id"] for r in report["checks"] if r["status"]=="blocked"],["production_runtime"])
        self.assertNotIn("updates.example.org",str(report))

    def test_invalid_checklist_rejected(self):
        d=self.doc();d["checks"].pop()
        with self.assertRaises(ValueError):production_preflight.evaluate(d)

import unittest
from msh.ios_methods import Context, evaluate, METHODS


class IOSMethodTests(unittest.TestCase):
    def decisions(self, **kwargs):
        return {d.method.key:d.status for d in evaluate(Context(**kwargs))}

    def test_all_methods_have_sources(self):
        self.assertEqual(len({m.key for m in METHODS}),10)
        self.assertTrue(all(m.url.startswith("https://") for m in METHODS))

    def test_retail(self):
        result=self.decisions()
        self.assertEqual(result["purchase"],"guide")
        self.assertEqual(result["library"],"review")
        for key in ("development","adhoc","enterprise","managed","testflight"):
            self.assertEqual(result[key],"blocked")

    def test_owner_entitlement_not_install_confirmation(self):
        self.assertEqual(self.decisions(owner_entitled=True)["library"],"guide")
        self.assertNotIn("installed",self.decisions(owner_entitled=True).values())

    def test_russia(self):
        result=self.decisions(region="ru",region_eligible=True,publisher_authorized=True)
        self.assertEqual(result["marketplace"],"blocked")
        self.assertEqual(result["web"],"blocked")

    def test_regional_checks(self):
        for region in ("eu","jp","br"):
            self.assertEqual(self.decisions(region=region)["marketplace"],"review")
            self.assertEqual(self.decisions(region=region,region_eligible=True,publisher_authorized=True)["marketplace"],"guide")
        self.assertEqual(self.decisions(region="jp",region_eligible=True,publisher_authorized=True)["web"],"blocked")
        self.assertEqual(self.decisions(region="eu",region_eligible=True,publisher_authorized=True)["web"],"guide")

    def test_testing_requires_publisher(self):
        for key in ("development","adhoc","testflight"):
            self.assertEqual(self.decisions(purpose="testing")[key],"review")
            self.assertEqual(self.decisions(purpose="testing",publisher_authorized=True)[key],"guide")

    def test_internal_mdm_requires_authorization(self):
        self.assertEqual(self.decisions(purpose="internal")["managed"],"review")
        self.assertEqual(self.decisions(purpose="internal",managed_authorized=True)["managed"],"guide")

    def test_unknown_context(self):
        with self.assertRaises(ValueError):
            evaluate(Context(region="invalid"))

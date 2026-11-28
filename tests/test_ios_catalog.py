import json
import tempfile
import unittest
from pathlib import Path
from msh.ios_catalog import load, search, describe, PATH


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.apps=load()
        self.data=json.loads(PATH.read_text())
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"catalog.json"

    def custom(self):
        self.path.write_text(json.dumps(self.data))
        return load(self.path)

    def test_seed(self):
        self.assertEqual(len(self.apps),24)
        self.assertEqual(sum(len(a.observations) for a in self.apps),29)
        self.assertTrue(all(a.authorization=="unverified" and not a.tests for a in self.apps))

    def test_region_isolation(self):
        a=search(self.apps,"whatsapp")[0]
        self.assertEqual(a.latest("cn").state,"removed")
        self.assertEqual(a.latest("us").state,"listed")
        self.assertIsNone(a.latest("ru"))

    def test_returned_app(self):
        a=search(self.apps,"6483539426")[0]
        self.assertEqual(a.latest("us").state,"listed")
        self.assertIn("не подтверждена",describe(a,"us"))

    def test_suspended_not_removed(self):
        a=search(self.apps,"Spotify")[0]
        self.assertEqual(a.latest("ru").state,"service_suspended")
        self.assertNotIn(a,search(self.apps,region="ru",state="removed"))

    def test_category_filter(self):
        self.assertEqual(len(search(self.apps,category="finance")),4)

    def test_unknown_filter(self):
        self.assertEqual(len(search(self.apps,region="jp",state="unknown")),24)

    def test_duplicate_key(self):
        self.data["apps"].append(self.data["apps"][0])
        with self.assertRaises(ValueError): self.custom()

    def test_conflicting_observation(self):
        row=self.data["apps"][0]["observations"]
        row.append(row[0])
        with self.assertRaises(ValueError): self.custom()

    def test_invalid_url(self):
        self.data["apps"][0]["observations"][0]["source"]="file:///tmp/a"
        with self.assertRaises(ValueError): self.custom()

    def test_future_date(self):
        self.data["apps"][0]["observations"][0]["day"]="2099-01-01"
        with self.assertRaises(ValueError): self.custom()

    def test_no_forged_authorization(self):
        self.data["apps"][0]["authorization"]="approved"
        with self.assertRaises(ValueError): self.custom()

    def test_valid_bundle(self):
        self.data["apps"][0]["bundle_id"]="org.example.app"
        self.assertEqual(self.custom()[0].bundle_id,"org.example.app")

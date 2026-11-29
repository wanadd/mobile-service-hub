import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from msh.popular_catalog import App,load,search,rustore_chart,archive_index,archive_versions

class PopularTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def own_dialog(self,w):
        from shiboken6 import delete,isValid
        def cleanup():
            if not isValid(w):return
            if w.pending is not None:
                try:w.pending.result(timeout=5)
                except Exception:pass
                w.poll_archive()
            w.close();delete(w)
        self.addCleanup(cleanup)
        return w
    def test_snapshot_coverage(self):
        apps=load()
        self.assertGreaterEqual(len(apps),2000)
        self.assertGreaterEqual(len({a.category for a in apps}),20)
        self.assertGreaterEqual(len(search(apps,store="apple",pricing="free")),500)
        self.assertGreaterEqual(len(search(apps,store="apple",pricing="paid")),500)
        self.assertGreaterEqual(len(search(apps,store="rustore",pricing="paid")),8)
        self.assertFalse(any(hasattr(a,"apk") or hasattr(a,"approved") for a in apps))
    def test_chart_links(self):
        self.assertEqual(rustore_chart("Игры","paid"),"https://www.rustore.ru/catalog/games/all/paid")
        with self.assertRaises(ValueError):rustore_chart("../evil","free")
    def test_unknown_price_not_free(self):
        apps=(App("google","a.example","Test","Игры","unknown"),App("apple","123","Test Pro","Игры","paid","99","RUB"))
        self.assertEqual(search(apps,pricing="free"),())
        self.assertEqual(search(apps,query="test",pricing="paid"),apps[1:])
    def test_invalid_snapshot(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/"popular.json"
            row={"store":"apple","app_id":"123","name":"Test","category":"Игры","pricing":"paid","amount":"NaN","currency":"RUB","source":"https://itunes.apple.com/ru/rss/example"}
            p.write_text(json.dumps({"schema":1,"apps":[row]}))
            with self.assertRaises(ValueError):load(p)
    def test_dialog(self):
        from PySide6.QtWidgets import QApplication
        from msh.popular_dialog import PopularDialog
        app=QApplication.instance() or QApplication([])
        opener=Mock()
        rows=(App("apple","123","Test Pro","Игры","paid","99","RUB"),App("google","a.example","Test","Игры","unknown"))
        w=self.own_dialog(PopularDialog(apps=rows,opener=opener))
        w.price.setCurrentIndex(w.price.findData("paid"))
        self.assertEqual(w.items.count(),1)
        w.items.setCurrentRow(0)
        w.open_button.click()
        self.assertEqual(opener.call_args.args[0].toString(),"https://apps.apple.com/ru/app/id123")
        w.close()

    def test_fdroid_registry_coverage(self):
        from msh.fdroid_batch import PACKAGES
        rows=search(load(),store="fdroid",pricing="free")
        self.assertEqual({a.app_id for a in rows},set(PACKAGES))
        self.assertEqual(len(rows),len(PACKAGES))
        self.assertTrue(all(a.rank==0 and a.url=="https://f-droid.org/packages/"+a.app_id+"/" for a in rows))

    def test_archive_match_is_android_exact_and_verified(self):
        index=archive_index({"results":[{"status":"hash_verified","package":"org.example","version_code":2},
            {"status":"signature_reverified","package":"org.example","version_code":1},
            {"status":"hash_verified","package":"org.example","version_code":2},
            {"status":"not_verified","package":"org.other","version_code":3}]})
        self.assertEqual(archive_versions(App("google","org.example","Test","Tools","free"),index),(2,1))
        self.assertEqual(archive_versions(App("apple","org.example","Test","Tools","free"),index),())
        self.assertEqual(archive_versions(App("google","org.example.extra","Test","Tools","free"),index),())
        self.assertNotIn("org.other",index)

    def test_archive_dialog_scan_filter_and_failure(self):
        from PySide6.QtWidgets import QApplication
        from msh.popular_dialog import PopularDialog
        app=QApplication.instance() or QApplication([])
        rows=(App("fdroid","org.example","Example","Tools","free"),App("google","org.other","Other","Tools","free"))
        report={"requested":2,"verified":1,"results":[{"status":"hash_verified","package":"org.example","version_code":7},{"status":"not_verified"}]}
        scanner=Mock(side_effect=[report,OSError("private")])
        w=self.own_dialog(PopularDialog(apps=rows,scanner=scanner))
        self.assertFalse(w.local_only.isEnabled())
        w.start_archive();w.pending.result(timeout=2);w.poll_archive()
        w.local_only.setChecked(True);self.assertEqual(w.items.count(),1)
        w.items.setCurrentRow(0);self.assertIn("versionCode: 7",w.detail.text())
        self.assertIn("не подтверждены",w.detail.text())
        w.start_archive()
        with self.assertRaises(OSError):w.pending.result(timeout=2)
        w.poll_archive();self.assertFalse(w.local_only.isEnabled())
        self.assertEqual(w.items.count(),2);self.assertNotIn("private",w.archive_status.text())
        w.close()

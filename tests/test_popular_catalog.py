import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from msh.popular_catalog import App,load,search,rustore_chart

class PopularTests(unittest.TestCase):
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
        w=PopularDialog(apps=rows,opener=opener)
        w.price.setCurrentIndex(w.price.findData("paid"))
        self.assertEqual(w.items.count(),1)
        w.items.setCurrentRow(0)
        w.open_button.click()
        self.assertEqual(opener.call_args.args[0].toString(),"https://apps.apple.com/ru/app/id123")
        w.close()

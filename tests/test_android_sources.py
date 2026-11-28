import unittest
from unittest.mock import Mock
from msh.android_sources import SOURCES,search,BASE
from msh.android import PACKAGE

class AndroidSourceTests(unittest.TestCase):
    def test_catalog(self):
        self.assertGreaterEqual(len(SOURCES),100)
        self.assertEqual(len({s.package for s in SOURCES}),len(SOURCES))
        for s in SOURCES:
            self.assertRegex(s.package,PACKAGE)
            self.assertEqual(s.url,BASE+s.package)
            self.assertFalse(hasattr(s,"apk"))
    def test_search(self):
        self.assertIn("ru.sberbankmobile",{s.package for s in search("сБер")})
        self.assertGreaterEqual(len(search(category="Финансы")),4)
        self.assertEqual(search("not an app"),())
        self.assertEqual(search("org.telegram.messenger.web")[0].publisher_page,"https://telegram.org/android")
    def test_source_dialog(self):
        from PySide6.QtWidgets import QApplication
        from msh.android_source_dialog import AndroidSourcesDialog
        app=QApplication.instance() or QApplication([])
        opener=Mock()
        w=AndroidSourcesDialog(opener=opener)
        self.assertFalse(w.open_store.isEnabled())
        w.query.setText("org.telegram.messenger.web")
        self.assertEqual(w.items.count(),1)
        w.items.setCurrentRow(0)
        w.open_publisher.click()
        self.assertEqual(opener.call_args.args[0].toString(),"https://telegram.org/android")
        w.open_store.click()
        self.assertEqual(opener.call_args.args[0].toString(),BASE+"org.telegram.messenger.web")
        w.close()

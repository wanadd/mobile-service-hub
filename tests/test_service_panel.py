import os
import time
import unittest
from unittest.mock import Mock, patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication, QMessageBox
    from msh.service_panel import ServicePanel
    from msh.connection_wizard import ConnectionWizard
    from msh.connection import APPLE, Status, steps
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 is required")
class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.submit = Mock(return_value=True)
        self.panel = ServicePanel(self.submit)
        self.panel.open_session("Samsung", "Test")
        self.addCleanup(self.panel.close)

    def open_folder(self):
        self.panel.open_files()
        self.panel.consent.setChecked(True)
        self.panel.show_result("roots", {"DCIM": True})
        self.panel.root_clicked()
        self.panel.show_result("files", [
            {"kind":"file","name":"sample.txt","path":"/storage/emulated/0/DCIM/sample.txt"}])
        self.panel.list.setCurrentRow(0)

    def test_no_file_read_before_consent(self):
        self.panel.open_files()
        self.panel.open_path("/storage/emulated/0/DCIM")
        self.submit.assert_not_called()
        self.assertFalse(self.panel.open_folder.isEnabled())

    def test_central_repository_catalog_and_consent(self):
        self.assertFalse(self.panel.distribution_open.isEnabled())
        self.panel.billing_enabled=True
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_distribution()
        self.submit.assert_called_with("distribution_catalog",())
        row={"id":"a"*32,"app":"org.example.test","name":"Test","platform":"ios","version":"1","build":"42","method":"adhoc_test","sha256":"a"*64,"size":10}
        self.panel.show_result("distribution_catalog",(row,))
        self.panel.distribution_list.setCurrentRow(0)
        self.assertTrue(self.panel.distribution_report.isEnabled())
        with patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.No):
            self.panel.report_distribution()
        self.submit.assert_called_with("distribution_catalog",())
        with patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.Yes):
            self.panel.report_distribution()
        self.submit.assert_called_with("distribution_observe",(row,"version_present",True))
        self.panel.show_result("distribution_observe",{"accepted":True})
        self.panel.reset()
        self.assertEqual(self.panel.distribution_list.count(),0)

    def test_folder_selection(self):
        self.open_folder()
        self.submit.assert_any_call("roots", ())
        self.submit.assert_any_call("files", ("/storage/emulated/0/DCIM", True))
        self.assertTrue(self.panel.select.isEnabled())

    def test_copy_cancelled(self):
        self.open_folder()
        with patch("msh.service_panel.QFileDialog.getSaveFileName", return_value=("", "")):
            self.panel.select_item()
        self.assertEqual(self.submit.call_count, 2)

    def test_copy_confirmed(self):
        self.open_folder()
        with patch("msh.service_panel.QFileDialog.getSaveFileName", return_value=("/tmp/sample.txt", "")), patch("msh.service_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.panel.select_item()
        self.submit.assert_called_with("export", ("/storage/emulated/0/DCIM/sample.txt", "/tmp/sample.txt", True))
        self.assertTrue(self.panel.busy)

    def test_reset_clears_personal_list(self):
        self.open_folder()
        self.panel.reset()
        self.assertEqual(self.panel.list.count(), 0)
        self.assertFalse(self.panel.consent.isChecked())
        self.assertFalse(self.panel.files.isEnabled())

    def test_ios_unavailable(self):
        self.panel.open_session(APPLE, "Test iPhone")
        self.assertTrue(self.panel.diagnostics.isEnabled())
        self.assertFalse(self.panel.files.isEnabled())
        self.assertFalse(self.panel.import_files.isEnabled())
        self.assertTrue(self.panel.contacts.isEnabled())
        self.assertFalse(self.panel.apps.isEnabled())

    def test_commercial_overview_preserves_service_page(self):
        self.panel.billing_enabled=True
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_backup()
        index=self.panel.stack.currentIndex()
        self.panel.refresh_billing()
        self.submit.assert_called_with("billing_overview",())
        account={"name":"Test org","store":"Shop","employee":"Operator","plan":"credits",
                 "wallet":0,"credits":5,"reserved":{"credits":1},"expires":None,
                 "services":[{"id":"backup.create","name":"Backup","price":19900,"units":1}]}
        self.panel.show_result("billing_overview",{"account":account,"history":[],"pending":False})
        self.assertEqual(self.panel.stack.currentIndex(),index)
        self.assertEqual(self.panel.billing_account,account)
        self.assertIn("5 ед.",self.panel.billing_details.text())
        self.panel.reset()
        self.assertIsNone(self.panel.billing_account)

    def test_universal_routes(self):
        self.panel.switch_phone=Mock()
        for brand in ("Samsung",APPLE):
            for target in ("android","ios"):
                self.panel.open_session(brand,"Test")
                self.panel.open_universal_migration()
                self.panel.universal_target.setCurrentIndex(self.panel.universal_target.findData(target))
                self.panel.continue_universal()
                expected={("Samsung","android"):2,("Samsung","ios"):15,(APPLE,"android"):12,(APPLE,"ios"):17}
                self.assertEqual(self.panel.stack.currentIndex(),expected[(brand,target)])
                self.panel.open_universal_migration()
                self.panel.universal_target.setCurrentIndex(self.panel.universal_target.findData(target))
                self.panel.universal_kind.setCurrentIndex(1)
                self.panel.continue_universal()
                self.assertEqual(self.panel.stack.currentIndex(),5)
                self.assertEqual(self.panel.contact_destination.currentData(),target)

    def test_contact_target_consent_and_compare(self):
        from msh.contact_migration import ContactPackage, ContactComparison
        p=ContactPackage("old","android","ios","/tmp/transfer.vcf","a"*64,2,0)
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_contact_target(p)
        self.assertFalse(self.panel.contact_target_check.isEnabled())
        self.panel.contact_target_consent.setChecked(True)
        self.panel.check_contact_target()
        self.submit.assert_called_with("contacts_handoff_check",(p,True))
        self.panel.show_result("contacts_handoff_check",2)
        self.assertTrue(self.panel.contact_compare.isEnabled())
        with patch("msh.service_panel.QFileDialog.getOpenFileName",return_value=("/tmp/target.vcf","")):
            self.panel.compare_contact_target()
        self.submit.assert_called_with("contacts_compare",(p,"/tmp/target.vcf",True))
        self.panel.show_result("contacts_compare",ContactComparison(2,3,1,2))
        self.assertIn("Точные совпадения: 1",self.panel.contact_compare_result.text())
        self.panel.contact_target_consent.setChecked(False)
        self.assertFalse(self.panel.contact_compare.isEnabled())
        self.assertEqual(self.panel.contact_compare_result.text(),"")

    def test_format_consent_and_reset(self):
        from msh.formats import classify
        self.panel.open_formats()
        self.panel.pick_formats()
        self.submit.assert_not_called()
        self.panel.format_consent.setChecked(True)
        with patch("msh.service_panel.QFileDialog.getOpenFileNames",return_value=(["/tmp/sample.heic"],"")):
            self.panel.pick_formats()
        self.submit.assert_called_with("format_check",(("/tmp/sample.heic",),"android",True))
        self.panel.show_result("format_check",(("/tmp/sample.heic",classify("sample.heic","android")),))
        self.assertEqual(self.panel.format_list.count(),1)
        self.panel.reset()
        self.assertFalse(self.panel.format_consent.isChecked())
        self.assertEqual(self.panel.format_list.count(),0)

    def test_ios_presence_requires_separate_consent(self):
        from msh.migration import MigrationPackage,GuidedReport,PresenceReport
        from msh.import_batch import ImportPlan,ImportEntry
        from msh.ios_media import MediaEntry
        p=MigrationPackage("old","/tmp/MobileServiceHub-iOS-test",ImportPlan((ImportEntry("/tmp/MobileServiceHub-iOS-test/DCIM/photo.jpg","DCIM/photo.jpg",10,"a"*64),)),"ios","ios")
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_migration_target(p)
        self.assertFalse(self.panel.ios_presence_scan.isEnabled())
        self.panel.ios_target_consent.setChecked(True)
        self.panel.show_result("ios_migration_check",GuidedReport(1,1,0,10))
        self.assertFalse(self.panel.ios_presence_scan.isEnabled())
        self.panel.ios_presence_consent.setChecked(True)
        self.panel.scan_ios_presence()
        self.submit.assert_called_with("ios_target_scan",(p,True))
        e=MediaEntry("DCIM/100APPLE/photo.jpg",10,"1")
        self.panel.show_result("ios_target_scan",(e,))
        self.panel.ios_presence_list.selectAll()
        self.panel.check_ios_presence()
        self.assertEqual(self.submit.call_args.args[0],"ios_target_presence")
        self.panel.show_result("ios_target_presence",PresenceReport(1,1,1,0))
        self.assertIn("не факт",self.panel.ios_presence_report.text())
        self.panel.ios_target_consent.setChecked(False)
        self.assertFalse(self.panel.ios_presence_scan.isEnabled())
        self.assertEqual(self.panel.ios_presence_list.count(),0)

    def test_guided_ios_target_checks_not_delivery(self):
        from msh.migration import MigrationPackage,GuidedReport
        from msh.import_batch import ImportPlan,ImportEntry
        p=MigrationPackage("old","/tmp/MobileServiceHub-test",ImportPlan((ImportEntry("/tmp/MobileServiceHub-test/DCIM/photo.jpg","DCIM/photo.jpg",10,"a"*64),)),"android","ios")
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_migration_target(p)
        self.panel.check_iphone_copy()
        self.submit.assert_not_called()
        self.panel.ios_target_consent.setChecked(True)
        self.panel.check_iphone_copy()
        self.assertEqual(self.submit.call_args.args[0],"ios_migration_check")
        self.panel.show_result("ios_migration_check",GuidedReport(1,1,0,10))
        self.assertIn("ещё не выполнена",self.panel.notice.text())
        self.assertEqual(self.panel.ios_target_files.count(),1)
        self.panel.ios_target_consent.setChecked(False)
        self.assertEqual(self.panel.ios_target_files.count(),0)
        self.assertFalse(self.panel.ios_target_check.isEnabled())

    def test_ios_backup_encryption_and_consent(self):
        self.assertFalse(self.panel.ios_backup.isEnabled())
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_backup()
        self.assertFalse(self.panel.backup_check.isEnabled())
        self.panel.backup_consent.setChecked(True)
        self.panel.check_backup_encryption()
        self.submit.assert_called_with("ios_backup_status",(True,))
        self.panel.show_result("ios_backup_status",None)
        self.assertFalse(self.panel.backup_create.isEnabled())
        self.panel.show_result("ios_backup_status",True)
        self.assertTrue(self.panel.backup_create.isEnabled())
        with patch("msh.service_panel.QFileDialog.getExistingDirectory",return_value="/tmp"),patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.Yes):
            self.panel.create_ios_backup()
        action,args=self.submit.call_args.args
        self.assertEqual(action,"ios_backup_create")
        self.assertEqual(args[0],"/tmp")
        self.assertTrue(args[2])

    def test_ios_backup_catalog_verify_reset(self):
        from msh.ios_backup import BackupReport
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_backup()
        self.panel.backup_consent.setChecked(True)
        r=BackupReport("/tmp/MobileServiceHub-backup-test","baseline_present",model="iPhone16,2",version="18.5")
        self.panel.show_result("ios_backup_catalog",(r,))
        self.panel.backup_list.setCurrentRow(0)
        self.assertTrue(self.panel.backup_verify.isEnabled())
        self.panel.verify_ios_backup()
        action,args=self.submit.call_args.args
        self.assertEqual(action,"ios_backup_verify")
        self.assertEqual(args[0],r.root)
        self.panel.show_result("ios_backup_verify",BackupReport(r.root,"integrity_ok",5,123,"iPhone16,2","18.5"))
        self.assertIn("совпадают",self.panel.backup_report.text())
        self.panel.reset()
        self.assertFalse(self.panel.backup_consent.isChecked())
        self.assertFalse(self.panel.backup_encrypted)
        self.assertEqual(self.panel.backup_list.count(),0)

    def test_ios_media_consent_and_copy(self):
        from msh.ios_media import MediaEntry,MediaOutcome,MediaReport
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_media()
        self.assertFalse(self.panel.ios_media_scan.isEnabled())
        self.panel.scan_ios_media()
        self.submit.assert_not_called()
        self.panel.ios_media_consent.setChecked(True)
        self.panel.scan_ios_media()
        self.submit.assert_called_with("ios_media_scan",(True,))
        entry=MediaEntry("DCIM/100APPLE/sample.HEIC",10,"1")
        self.panel.show_result("ios_media_scan",(entry,))
        self.panel.ios_media_list.selectAll()
        self.assertTrue(self.panel.ios_media_start.isEnabled())
        with patch("msh.service_panel.QFileDialog.getExistingDirectory",return_value="/tmp"), patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.Yes):
            self.panel.copy_ios_media()
        action,args=self.submit.call_args.args
        self.assertEqual(action,"ios_media_copy")
        self.assertEqual(args[0],(entry,))
        self.assertTrue(args[3])
        self.panel.show_result("ios_media_copy",MediaReport("/tmp/test",(MediaOutcome(entry,"copied","a"*64),)))
        self.assertIn("1 из 1",self.panel.ios_media_report.text())
        self.assertFalse(self.panel.ios_media_start.isEnabled())
        self.panel.reset()
        self.assertEqual(self.panel.ios_media_list.count(),0)
        self.assertFalse(self.panel.ios_media_consent.isChecked())

    def test_ios_migration_only_complete_copy(self):
        from msh.ios_media import MediaEntry, MediaOutcome, MediaReport
        switch=Mock()
        self.panel.switch_phone=switch
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_migration()
        self.panel.ios_media_consent.setChecked(True)
        entry=MediaEntry("DCIM/100APPLE/sample.HEIC",10,"1")
        self.panel.ios_media_selection=(entry,)
        self.panel.show_result("ios_media_copy",MediaReport("/tmp/MobileServiceHub-iOS-test",(MediaOutcome(entry,"failed"),)))
        self.assertFalse(self.panel.ios_migration_next.isEnabled())
        self.panel.switch_ios_migration()
        switch.assert_not_called()
        report=MediaReport("/tmp/MobileServiceHub-iOS-test",(MediaOutcome(entry,"copied","a"*64),))
        self.panel.show_result("ios_media_copy",report)
        self.assertTrue(self.panel.ios_migration_next.isEnabled())
        self.panel.switch_ios_migration()
        switch.assert_called_once_with((entry,),report)
        self.panel.ios_media_consent.setChecked(False)
        self.assertFalse(self.panel.ios_migration_next.isEnabled())
        self.assertIsNone(self.panel.ios_media_result)

    def test_ios_inventory_consent_filter_reset(self):
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_inventory()
        self.panel.load_ios_inventory()
        self.submit.assert_not_called()
        self.panel.ios_inventory_consent.setChecked(True)
        self.panel.load_ios_inventory()
        self.submit.assert_called_with("ios_inventory",(True,))
        self.panel.show_result("ios_inventory",(("org.example.one","One","1","1"),("org.example.two","Two",None,None)))
        self.assertEqual(self.panel.ios_inventory_list.count(),2)
        self.panel.ios_inventory_search.setText("two")
        self.assertEqual(self.panel.ios_inventory_list.count(),1)
        self.panel.ios_inventory_consent.setChecked(False)
        self.assertEqual(self.panel.ios_inventory_list.count(),0)
        self.assertFalse(self.panel.ios_inventory_data)

    def test_ios_diagnostics_missing_values(self):
        self.panel.open_session(APPLE, "Test iPhone")
        self.panel.open_diagnostics()
        self.panel.show_result("diagnostics", {
            "device":{"manufacturer":"Apple","model":"iPhone16,2","os":"18.5","platform":"ios","build":None},
            "battery":{"charge_percent":None,"temperature_c":None,"charging":None},
            "storage":{"total_bytes":None,"available_bytes":None,"used_bytes":None},
            "package_count":None})
        self.assertIn("iOS", self.panel.diag_model.text())
        self.assertIn("нет данных", self.panel.diag_battery.text())
        self.assertIn("нет данных", self.panel.diag_memory.text())
        self.assertTrue(self.panel.diag_bar.isHidden())
        self.assertIn("не считываются",self.panel.diag_packages.text())
        self.panel.reset()
        self.assertEqual(self.panel.diag_model.text(),"")

    def test_ios_method_guide_and_reset(self):
        self.assertFalse(self.panel.ios_methods.isEnabled())
        self.panel.open_session(APPLE, "Test iPhone")
        self.assertTrue(self.panel.ios_methods.isEnabled())
        self.panel.open_ios_methods()
        self.assertEqual(self.panel.stack.currentIndex(),8)
        self.assertEqual(self.panel.ios_method_list.count(),10)
        self.panel.ios_region.setCurrentIndex(self.panel.ios_region.findData("ru"))
        self.assertEqual({d.method.key:d.status for d in self.panel.ios_decisions}["marketplace"],"blocked")
        self.panel.ios_entitled.setChecked(True)
        self.assertEqual({d.method.key:d.status for d in self.panel.ios_decisions}["library"],"guide")
        self.panel.reset()
        self.assertFalse(self.panel.ios_entitled.isChecked())
        self.assertEqual(self.panel.ios_method_list.count(),0)

    def test_removed_catalog_search_and_reset(self):
        self.assertFalse(self.panel.removed_apps.isEnabled())
        self.panel.open_session(APPLE, "Test iPhone")
        self.panel.open_removed_apps()
        self.assertEqual(self.panel.removed_list.count(),24)
        self.panel.removed_search.setText("Fortnite")
        self.assertEqual(self.panel.removed_list.count(),1)
        self.panel.removed_region.setCurrentIndex(self.panel.removed_region.findData("us"))
        self.panel.removed_list.setCurrentRow(0)
        self.assertIn("Карточка была доступна",self.panel.removed_detail.text())
        self.assertIn("не проверены",self.panel.removed_detail.text())
        self.panel.reset()
        self.assertEqual(self.panel.removed_list.count(),0)

    def test_ipa_consent_and_reset(self):
        self.assertFalse(self.panel.ipa_button.isEnabled())
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ipa()
        self.assertFalse(self.panel.ipa_choose.isEnabled())
        self.panel.ipa_consent.setChecked(True)
        self.panel.ipa_bundle.setText("org.example.demo")
        with patch("msh.service_panel.QFileDialog.getOpenFileName",return_value=("/tmp/test.ipa","")):
            self.panel.choose_ipa()
        self.submit.assert_called_with("ipa_inspect",("/tmp/test.ipa",None,"org.example.demo",True))
        self.panel.reset()
        self.assertFalse(self.panel.ipa_consent.isChecked())
        self.assertEqual(self.panel.ipa_bundle.text(),"")

    def test_adhoc_install_separate_consent(self):
        from msh.ios_install import Package,Result
        from msh.ios_executor import InstallResult
        p=Package("Test","org.example.test","1","42","adhoc_test","Synthetic","a"*64)
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_queue()
        self.panel.show_result("ios_queue_catalog",(p,))
        self.panel.ios_queue_list.selectAll()
        self.panel.ios_queue_consent.setChecked(True)
        with patch.dict(os.environ,{"MSH_IOS_TEST_POLICY":"/synthetic/policy.json"}),patch("msh.service_panel.sys.platform","darwin"):
            self.panel.show_result("ios_queue_check",(Result(p,"absent"),))
            self.assertTrue(self.panel.ios_test_install.isEnabled())
            self.panel.billing_enabled=True;self.panel.controls()
            self.assertFalse(self.panel.ios_test_install.isEnabled())
            self.panel.billing_enabled=False;self.panel.controls()
            with patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.No):
                self.panel.install_ios_test()
            self.assertNotEqual(self.submit.call_args.args[0],"ios_test_install")
            with patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.Yes):
                self.panel.install_ios_test()
            self.assertEqual(self.submit.call_args.args[0],"ios_test_install")
            self.assertEqual(self.submit.call_args.args[1][:4],(p,True,True,"native"))
            self.submit.call_args.args[1][4]("upload",50,100)
            self.panel.poll_batch()
            self.assertEqual(self.panel.ios_install_progress.value(),50)
            self.panel.show_result("ios_test_install",InstallResult("version_observed","1","42"))
            self.assertIn("проверить запуск",self.panel.ios_queue_report.text())
            self.assertFalse(self.panel.ios_test_install.isEnabled())

    def test_library_dispatch_and_observation(self):
        from msh.ios_install import Package,Result
        from msh.ios_compat import Observation
        p=Package("Test","org.example.test","1","42","library","Synthetic","a"*64)
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_queue()
        self.panel.show_result("ios_queue_catalog",(p,))
        self.panel.ios_queue_list.selectAll()
        self.assertFalse(self.panel.ios_compat_save.isEnabled())
        self.panel.ios_queue_consent.setChecked(True)
        self.panel.show_result("ios_queue_check",(Result(p,"absent"),))
        self.assertFalse(self.panel.ios_test_install.isEnabled())
        self.assertFalse(hasattr(self.panel,"ios_library_install"))
        self.panel.ios_compat_status.setCurrentIndex(1)
        with patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.Yes):
            self.panel.save_ios_compat()
        self.submit.assert_called_with("ios_compat_record",(p,"launch_reported_ok",True))
        row=Observation(p.bundle,p.version,p.build,"iPhone16,2","18.5","library","launch_reported_ok","2026-11-28T00:00:00Z")
        self.panel.show_result("ios_compat_record",row)
        self.panel.show_ios_compat()
        self.submit.assert_called_with("ios_compat_list",(p,))
        self.panel.show_result("ios_compat_list",(row,))
        self.assertIn("заявленный маршрут",self.panel.ios_compat_report.text())
        self.panel.reset()
        self.assertEqual(self.panel.ios_compat_report.text(),"")

    def test_ios_queue_consent_and_reconciliation(self):
        from msh.ios_install import Package, Result
        p=Package("Demo","org.example.demo","1.0","42","purchase","Owner purchase")
        self.assertFalse(self.panel.ios_queue.isEnabled())
        self.panel.open_session(APPLE,"Test iPhone")
        self.panel.open_ios_queue()
        self.panel.show_result("ios_queue_catalog",(p,))
        self.panel.ios_queue_list.selectAll()
        self.assertFalse(self.panel.ios_queue_check.isEnabled())
        self.panel.ios_queue_consent.setChecked(True)
        self.panel.check_ios_queue()
        self.submit.assert_called_with("ios_queue_check",((p,),True))
        baseline=(Result(p,"absent"),)
        self.panel.show_result("ios_queue_check",baseline)
        self.assertTrue(self.panel.ios_queue_verify.isEnabled())
        self.panel.verify_ios_queue()
        self.submit.assert_called_with("ios_queue_verify",(baseline,True))
        self.panel.show_result("ios_queue_verify",(Result(p,"new_version_observed","1.0","42"),))
        self.assertIn("появилась",self.panel.ios_queue_report.text())
        self.assertFalse(self.panel.ios_queue_verify.isEnabled())
        self.panel.reset()
        self.assertFalse(self.panel.ios_queue_consent.isChecked())
        self.assertEqual(self.panel.ios_queue_list.count(),0)

    def test_apps_select_check_confirm(self):
        from msh.app_catalog import App, Check
        app = App("Demo","org.example.demo",1,"/tmp/demo.apk","a"*64,"test")
        self.panel.open_apps()
        self.panel.show_result("apps_catalog",(app,))
        self.panel.apps_list.selectAll()
        self.panel.check_apps()
        self.submit.assert_called_with("apps_check",((app,),))
        self.panel.show_result("apps_check",(Check(app,"ready"),))
        self.assertFalse(self.panel.apps_start.isEnabled())
        self.panel.apps_permission.setChecked(True)
        with patch("msh.service_panel.QMessageBox.question",return_value=QMessageBox.StandardButton.Yes):
            self.panel.start_apps()
        action,args=self.submit.call_args.args
        self.assertEqual(action,"apps_install")
        self.assertEqual(args[0],(app,))
        self.assertTrue(args[2])

    def test_apps_selection_invalidates_consent(self):
        from msh.app_catalog import App, Check
        app = App("Demo","org.example.demo",1,"/tmp/demo.apk","a"*64,"test")
        self.panel.open_apps()
        self.panel.show_result("apps_catalog",(app,))
        self.panel.apps_list.selectAll()
        self.panel.show_result("apps_check",(Check(app,"ready"),))
        self.panel.apps_permission.setChecked(True)
        self.panel.apps_search.setText("other")
        self.assertFalse(self.panel.apps_permission.isChecked())
        self.assertFalse(self.panel.apps_start.isEnabled())

    def test_contacts_load_requires_consent(self):
        self.panel.open_contacts()
        self.assertFalse(self.panel.contacts_choose.isEnabled())
        self.panel.choose_contacts()
        self.submit.assert_not_called()
        self.panel.contacts_consent.setChecked(True)
        with patch("msh.service_panel.QFileDialog.getOpenFileName", return_value=("/tmp/test.vcf", "")):
            self.panel.choose_contacts()
        self.submit.assert_called_with("contacts_load", ("/tmp/test.vcf", True))

    def test_contacts_search_and_duplicate_filter(self):
        from msh.contacts import parse
        self.panel.open_contacts()
        self.panel.contacts_consent.setChecked(True)
        a = b"BEGIN:VCARD\nVERSION:3.0\nFN:Alice\nTEL:+12345678901\nEND:VCARD\n"
        b = a.replace(b"Alice", b"Bob")
        self.panel.show_result("contacts_load", parse(a+a+b))
        self.assertEqual(self.panel.contacts_list.count(), 3)
        self.panel.contacts_search.setText("Bob")
        self.assertEqual(self.panel.contacts_list.count(), 1)
        self.panel.contacts_search.clear()
        self.panel.contacts_filter.setCurrentIndex(2)
        self.assertEqual(self.panel.contacts_list.count(), 1)
        self.assertTrue(self.panel.contacts_clean.isEnabled())

    def test_contacts_save_and_session_reset(self):
        from msh.contacts import parse
        self.panel.open_contacts()
        self.panel.contacts_consent.setChecked(True)
        a = b"BEGIN:VCARD\nVERSION:3.0\nFN:Example\nEND:VCARD\n"
        book = parse(a+a)
        self.panel.show_result("contacts_load", book)
        with patch("msh.service_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.panel.save_clean_contacts()
        self.submit.assert_not_called()
        with patch("msh.service_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), patch("msh.service_panel.QFileDialog.getSaveFileName", return_value=("/tmp/clean.vcf", "")):
            self.panel.save_clean_contacts()
        self.submit.assert_called_with("contacts_save", (book, "/tmp/clean.vcf", True, True))
        self.panel.show_result("contacts_save", {"count":1, "removed":1})
        self.assertIn("VCF сохранён", self.panel.notice.text())
        self.panel.reset()
        self.assertIsNone(self.panel.contacts_book)
        self.assertEqual(self.panel.contacts_list.count(), 0)
        self.assertFalse(self.panel.contacts_consent.isChecked())

    def test_import_requires_separate_consent(self):
        self.panel.open_import()
        self.assertFalse(self.panel.import_choose.isEnabled())
        self.panel.prepare_import_selection(["/tmp/test.jpg"])
        self.submit.assert_not_called()
        self.panel.import_consent.setChecked(True)
        self.assertTrue(self.panel.import_choose.isEnabled())
        self.panel.prepare_import_selection(["/tmp/test.jpg"])
        self.submit.assert_called_with("import_plan", (("/tmp/test.jpg",), True))

    def test_import_plan_and_confirmed_copy(self):
        from msh.import_batch import ImportPlan, ImportEntry
        self.panel.open_import()
        self.panel.import_consent.setChecked(True)
        plan = ImportPlan((ImportEntry("/tmp/test.jpg", "test.jpg", 123, "a"*64),))
        self.panel.show_result("import_plan", plan)
        self.assertTrue(self.panel.import_start.isEnabled())
        self.assertIn("123", self.panel.import_summary.text())
        with patch("msh.service_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.panel.start_import()
        self.submit.assert_not_called()
        with patch("msh.service_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.panel.start_import()
        action, args = self.submit.call_args.args
        self.assertEqual(action, "import_copy")
        self.assertEqual(args[0], plan)
        self.assertEqual(args[1], "Pictures")
        self.assertTrue(args[3])
        self.panel.cancel_batch()
        self.assertTrue(args[2].cancel.is_set())

    def test_import_result_and_reset(self):
        from msh.import_batch import ImportPlan, ImportEntry, ImportReport, ImportOutcome
        self.panel.open_import()
        self.panel.import_consent.setChecked(True)
        entry = ImportEntry("/tmp/sample", "sample.jpg", 10, "a"*64)
        self.panel.show_result("import_plan", ImportPlan((entry,)))
        self.panel.show_result("import_copy", ImportReport("/storage/emulated/0/Pictures/MobileServiceHub-test", (ImportOutcome(entry, "copied"),)))
        self.assertIn("Перенесено: 1", self.panel.import_summary.text())
        self.assertFalse(self.panel.import_start.isEnabled())
        self.panel.reset()
        self.assertIsNone(self.panel.import_plan)
        self.assertIsNone(self.panel.import_report)
        self.assertFalse(self.panel.import_consent.isChecked())
        self.assertEqual(self.panel.import_list.count(), 0)

    def test_batch_selection(self):
        self.open_folder()
        self.panel.plan_selected()
        self.submit.assert_called_with("batch_plan", ((("/storage/emulated/0/DCIM/sample.txt", "file"),), True))

    def test_batch_whole_folder(self):
        self.open_folder()
        self.panel.plan_folder()
        self.submit.assert_called_with("batch_plan", ((("/storage/emulated/0/DCIM", "directory"),), True))

    def test_batch_plan_and_copy(self):
        from msh.batch import Plan, Entry
        self.open_folder()
        plan = Plan((Entry("/storage/emulated/0/DCIM/sample.txt", 123),))
        self.panel.show_result("batch_plan", plan)
        self.assertEqual(self.panel.stack.currentIndex(), 3)
        self.assertIn("123", self.panel.batch_summary.text())
        with patch("msh.service_panel.QFileDialog.getExistingDirectory", return_value="/tmp"), patch("msh.service_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.panel.start_batch()
        action, args = self.submit.call_args.args
        self.assertEqual(action, "batch_copy")
        self.assertEqual(args[:2], (plan, "/tmp"))
        self.assertTrue(self.panel.busy)
        self.panel.cancel_batch()
        self.assertTrue(args[2].cancel.is_set())

    def test_batch_retry_only_remaining_and_reset(self):
        from msh.batch import Plan, Entry, Report, Outcome
        self.open_folder()
        a = Entry("/storage/emulated/0/DCIM/a.jpg", 10)
        b = Entry("/storage/emulated/0/DCIM/b.jpg", 20)
        self.panel.show_result("batch_plan", Plan((a, b)))
        root = "/tmp/MobileServiceHub-example"
        self.panel.show_result("batch_copy", Report(root, (Outcome(a, "copied"), Outcome(b, "failed", "io"))))
        self.assertTrue(self.panel.batch_retry.isEnabled())
        self.assertIn("Сохранено: 1", self.panel.batch_summary.text())
        with patch("msh.service_panel.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.panel.retry_batch()
        action, args = self.submit.call_args.args
        self.assertEqual(action, "batch_copy")
        self.assertEqual(args[0].entries, (b,))
        self.assertEqual(args[4], root)
        self.panel.show_result("batch_copy", Report(root, (Outcome(b, "copied"),)))
        self.assertEqual(self.panel.report.copied, 2)
        self.assertFalse(self.panel.batch_retry.isEnabled())
        self.panel.reset()
        self.assertIsNone(self.panel.report)
        self.assertEqual(self.panel.batch_results.count(), 0)

    def test_integrated_wizard_action(self):
        status = Status("ready", "", "", "first", "Test")
        session = Mock()
        session.run.return_value = {"device":{"model":"Test"}, "battery":{"charge_percent":50,"temperature_c":25},
            "storage":{"total_bytes":1000000000,"used_bytes":500000000,"available_bytes":500000000}, "package_count":2}
        w = ConnectionWizard(checker=lambda _:status, auto_poll=False, session_factory=lambda *_:session)
        try:
            self.assertFalse(w.submit_action("diagnostics", ()))
            w.selector.setCurrentIndex(2)
            w.begin()
            w.apply_status(status)
            for _ in range(len(steps("Samsung"))-1):
                w.advance()
            w.confirm.setChecked(True)
            w.advance()
            w.services.open_diagnostics()
            end = time.monotonic()+3
            while w.action_pending and time.monotonic()<end:
                w.tick()
                time.sleep(.01)
            self.assertIsNone(w.action_pending)
            self.assertIn("50%",w.services.diag_battery.text())
            w.apply_status(Status("waiting","",""))
            self.assertIsNone(w.accepted)
            self.assertEqual(w.services.diag_battery.text(),"")
        finally:
            w.close()

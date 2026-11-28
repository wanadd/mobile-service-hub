import os
import unittest
from unittest.mock import Mock
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication
    from msh.connection_wizard import ConnectionWizard
    from msh.connection import Status, steps
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 is required for desktop tests")
class WizardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.status = Status("ready", "Ready", "Ready", "first", "Test phone")
        self.wizard = ConnectionWizard(checker=Mock(return_value=self.status), auto_poll=False)
        self.addCleanup(self.wizard.close)

    def start(self):
        self.wizard.selector.setCurrentIndex(2)
        self.wizard.begin()
        self.wizard.apply_status(self.status)

    def last(self):
        for _ in range(len(steps("Samsung")) - 1):
            self.wizard.advance()

    def test_first_connection_always_has_guide(self):
        self.assertIsNone(self.wizard.brand)
        self.assertFalse(self.wizard.start.isEnabled())
        self.start()
        self.assertEqual(self.wizard.index, 0)
        self.assertIsNone(self.wizard.accepted)

    def test_commercial_paid_action_requires_quote(self):
        from msh.app_catalog import App
        from msh.batch import Job
        w=self.wizard
        self.start()
        self.last()
        w.confirm.setChecked(True)
        w.advance()
        w.billing_enabled=True
        w.billing=Mock()
        app=App("Demo","org.example.demo",1,"path","a"*64,"source")
        self.assertFalse(w.submit_action("apps_install",((app,),Job(),True)))
        w.billing.execute.assert_not_called()
        self.assertIn("тарифы",w.services.billing_notice.text())

    def test_contact_handoff_new_device(self):
        from msh.connection import APPLE
        from msh.contact_migration import ContactPackage
        w=self.wizard
        self.start()
        self.last()
        w.confirm.setChecked(True)
        w.advance()
        p=ContactPackage("first","android","ios","/tmp/test.vcf","a"*64,1,0)
        w.switch_for_migration(p,None,"ios")
        self.assertEqual(w.migration_pending,p)
        self.assertFalse(w.confirm.isChecked())
        w.selector.setCurrentIndex(1)
        w.begin()
        w.apply_status(Status("ready","","","second","New iPhone"))
        for _ in range(len(steps(APPLE))-1): w.advance()
        w.confirm.setChecked(True)
        w.advance()
        self.assertEqual(w.services.contact_target_package,p)
        self.assertFalse(w.services.contact_target_check.isEnabled())

    def test_ios_to_ios_requires_distinct_phone(self):
        from msh.connection import APPLE
        from msh.ios_media import MediaEntry,MediaOutcome,MediaReport
        w=self.wizard
        w.selector.setCurrentIndex(1)
        w.begin()
        w.apply_status(self.status)
        for _ in range(len(steps(APPLE))-1): w.advance()
        w.confirm.setChecked(True)
        w.advance()
        e=MediaEntry("DCIM/100APPLE/photo.HEIC",10,"1")
        w.switch_for_migration((e,),MediaReport("/tmp/MobileServiceHub-iOS-test",(MediaOutcome(e,"copied","a"*64),)),"ios")
        self.assertEqual(w.migration_pending.target_platform,"ios")
        w.selector.setCurrentIndex(1)
        w.begin()
        w.apply_status(self.status)
        for _ in range(len(steps(APPLE))-1): w.advance()
        w.confirm.setChecked(True)
        self.assertFalse(w.forward.isEnabled())
        w.advance()
        self.assertIsNone(w.accepted)
        w.apply_status(Status("ready","","","second","New iPhone"))
        self.assertFalse(w.confirm.isChecked())
        w.confirm.setChecked(True)
        w.advance()
        self.assertEqual(w.accepted,"second")
        self.assertFalse(w.services.ios_target_check.isEnabled())
        self.assertEqual(w.services.ios_target_package.source_platform,"ios")

    def test_android_to_ios_handoff(self):
        from msh.connection import APPLE
        from msh.batch import Entry, Plan, Outcome, Report
        w=self.wizard
        self.start()
        self.last()
        w.confirm.setChecked(True)
        w.advance()
        e=Entry("/storage/emulated/0/DCIM/photo.jpg",10)
        w.switch_for_migration(Plan((e,)),Report("/tmp/MobileServiceHub-test",(Outcome(e,"copied",sha256="a"*64),)),"ios")
        self.assertEqual(w.migration_pending.target_platform,"ios")
        self.assertFalse(w.confirm.isChecked())
        w.selector.setCurrentIndex(2)
        w.begin()
        self.assertIsNone(w.brand)
        w.selector.setCurrentIndex(1)
        w.begin()
        w.apply_status(Status("ready","","","new-iphone","iPhone"))
        for _ in range(len(steps(APPLE))-1): w.advance()
        w.confirm.setChecked(True)
        w.advance()
        self.assertEqual(w.accepted,"new-iphone")
        self.assertFalse(w.services.ios_target_check.isEnabled())
        w.services.ios_target_consent.setChecked(True)
        self.assertTrue(w.services.ios_target_check.isEnabled())

    def test_ios_to_android_handoff(self):
        from msh.connection import APPLE
        from msh.ios_media import MediaEntry, MediaOutcome, MediaReport
        w=self.wizard
        w.selector.setCurrentIndex(1)
        w.begin()
        w.apply_status(self.status)
        for _ in range(len(steps(APPLE))-1):
            w.advance()
        w.confirm.setChecked(True)
        w.advance()
        self.assertEqual(w.brand,APPLE)
        entry=MediaEntry("DCIM/100APPLE/sample.HEIC",10,"1")
        report=MediaReport("/tmp/MobileServiceHub-iOS-test",(MediaOutcome(entry,"copied","a"*64),))
        w.switch_for_migration((entry,),report)
        self.assertIsNone(w.accepted)
        self.assertEqual(w.migration_pending.source_platform,"ios")
        self.assertFalse(w.confirm.isChecked())
        w.selector.setCurrentIndex(1)
        w.begin()
        self.assertIsNone(w.brand)
        w.selector.setCurrentIndex(2)
        w.begin()
        w.apply_status(Status("ready","","","second","New Android"))
        self.last()
        self.assertFalse(w.forward.isEnabled())
        w.confirm.setChecked(True)
        w.advance()
        self.assertEqual(w.accepted,"second")
        self.assertFalse(w.services.import_consent.isChecked())
        self.assertFalse(w.services.import_start.isEnabled())
        w.services.import_consent.setChecked(True)
        self.assertTrue(w.services.import_start.isEnabled())
        self.assertEqual(w.services.import_plan.entries[0].sha256,"a"*64)

    def test_final_step_requires_consent_and_ready(self):
        self.start()
        self.last()
        self.assertFalse(self.wizard.forward.isEnabled())
        self.wizard.confirm.setChecked(True)
        self.assertTrue(self.wizard.forward.isEnabled())
        self.wizard.advance()
        self.assertEqual(self.wizard.accepted, "first")

    def test_disconnect_resets_session(self):
        self.start()
        self.last()
        self.wizard.confirm.setChecked(True)
        self.wizard.advance()
        self.wizard.apply_status(Status("waiting", "Waiting", ""))
        self.assertIsNone(self.wizard.accepted)
        self.assertIsNone(self.wizard.brand)

    def test_different_device_clears_consent(self):
        self.start()
        self.last()
        self.wizard.confirm.setChecked(True)
        self.wizard.apply_status(Status("ready", "", "", "second", "Other"))
        self.assertFalse(self.wizard.confirm.isChecked())
        self.assertFalse(self.wizard.forward.isEnabled())

    def test_change_phone_restarts(self):
        self.start()
        self.last()
        self.wizard.reset()
        self.assertIsNone(self.wizard.brand)
        self.assertEqual(self.wizard.index, 0)
        self.assertFalse(self.wizard.confirm.isChecked())

    def test_screen_consent_and_disconnect(self):
        import time
        controller = Mock()
        controller.running = False
        controller.poll.return_value = None
        w = ConnectionWizard(checker=lambda _:self.status, auto_poll=False,
                             screen_controller=controller)
        try:
            w.selector.setCurrentIndex(2)
            w.begin()
            w.apply_status(self.status)
            for _ in range(len(steps("Samsung"))-1):
                w.advance()
            w.confirm.setChecked(True)
            w.advance()
            w.services.open_screen()
            self.assertFalse(w.services.screen_start.isEnabled())
            w.services.screen_mode.setCurrentIndex(1)
            w.services.screen_consent.setChecked(True)
            self.assertFalse(w.services.screen_start.isEnabled())
            w.services.screen_control_consent.setChecked(True)
            self.assertTrue(w.services.screen_start.isEnabled())
            w.services.start_screen()
            deadline = time.monotonic()+3
            while w.action_pending and time.monotonic()<deadline:
                w.tick()
                time.sleep(.01)
            self.assertIsNone(w.action_pending)
            self.assertTrue(w.services.screen_running)
            controller.start.assert_called_once()
            self.assertEqual(controller.start.call_args.kwargs["mode"], "control")
            controller.running = True
            self.assertFalse(w.submit_action("diagnostics", ()))
            controller.stop.reset_mock()
            w.apply_status(Status("waiting", "", ""))
            controller.stop.assert_called_once()
            self.assertIsNone(w.accepted)
            self.assertFalse(w.services.screen_consent.isChecked())
            self.assertFalse(w.services.screen_control_consent.isChecked())
        finally:
            w.close()

    def test_screen_rejects_unconfirmed_control_at_dispatch(self):
        self.start()
        self.last()
        self.wizard.confirm.setChecked(True)
        self.wizard.advance()
        self.assertFalse(self.wizard.submit_action("screen_start", ("control", False, True, False)))

    def test_migration_requires_new_phone_and_fresh_consent(self):
        from msh.batch import Entry, Plan, Outcome, Report
        self.start()
        self.last()
        self.wizard.confirm.setChecked(True)
        self.wizard.advance()
        entry = Entry("/storage/emulated/0/DCIM/photo.jpg", 10)
        plan = Plan((entry,))
        report = Report("/tmp/MobileServiceHub-test", (Outcome(entry, "copied", sha256="a"*64),))
        self.wizard.switch_for_migration(plan, report)
        self.assertIsNone(self.wizard.accepted)
        self.assertIsNotNone(self.wizard.migration_pending)
        self.assertFalse(self.wizard.confirm.isChecked())
        self.wizard.selector.setCurrentIndex(2)
        self.wizard.begin()
        self.wizard.apply_status(self.status)
        self.last()
        self.wizard.confirm.setChecked(True)
        self.assertFalse(self.wizard.forward.isEnabled())
        self.wizard.advance()
        self.assertIsNone(self.wizard.accepted)
        self.wizard.apply_status(Status("ready", "", "", "new", "New phone"))
        self.assertFalse(self.wizard.confirm.isChecked())
        self.wizard.confirm.setChecked(True)
        self.wizard.advance()
        self.assertEqual(self.wizard.accepted, "new")
        self.assertIsNotNone(self.wizard.services.migration_package)
        self.assertFalse(self.wizard.services.import_start.isEnabled())
        self.wizard.services.import_consent.setChecked(True)
        self.assertTrue(self.wizard.services.import_start.isEnabled())
        self.assertFalse(self.wizard.services.import_choose.isEnabled())
        self.assertFalse(self.wizard.services.import_target.isEnabled())
        self.assertEqual(self.wizard.services.import_target.currentData(), "Download")

    def test_migration_cancel_drops_package(self):
        from msh.batch import Entry, Plan, Outcome, Report
        self.start()
        self.last()
        self.wizard.confirm.setChecked(True)
        self.wizard.advance()
        entry = Entry("/storage/emulated/0/DCIM/photo.jpg", 10)
        self.wizard.switch_for_migration(Plan((entry,)), Report("/tmp/MobileServiceHub-test", (Outcome(entry, "copied", sha256="a"*64),)))
        self.assertIsNotNone(self.wizard.migration_pending)
        self.wizard.reset()
        self.assertIsNone(self.wizard.migration_pending)
        self.assertIsNone(self.wizard.services.migration_package)


if __name__ == "__main__":
    unittest.main()

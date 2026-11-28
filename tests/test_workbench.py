import unittest
from unittest.mock import Mock

from msh.connection import APPLE, Status
from msh.workbench import ServiceSession, ConnectionLost, ServiceUnavailable, friendly_error
from msh.android import AndroidError


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.session = ServiceSession("Samsung", "local")
        self.ready = Status("ready", "", "", "local", "Test phone")
        self.checker = Mock(return_value=self.ready)
        self.device = Mock()
        self.device.info.return_value = {"model": "Test"}
        self.storage = Mock()
        self.storage.diagnostics.return_value = {"battery": {}, "storage": {}, "package_count": 3}
        self.android_factory = Mock(return_value=self.device)
        self.storage_factory = Mock(return_value=self.storage)

    def run_action(self, action, args=(), session=None):
        return (session or self.session).run(action, args, checker=self.checker,
            android_factory=self.android_factory, storage_factory=self.storage_factory)

    def test_diagnostics_checks_before_and_after(self):
        result = self.run_action("diagnostics")
        self.assertEqual(result["device"]["model"], "Test")
        self.assertEqual(self.checker.call_count, 2)
        self.android_factory.assert_called_once_with("local")

    def test_replaced_device_prevents_operation(self):
        self.checker.return_value = Status("ready", "", "", "different")
        with self.assertRaises(ConnectionLost):
            self.run_action("diagnostics")
        self.android_factory.assert_not_called()

    def test_disconnect_after_operation_discards_result(self):
        self.checker.side_effect = [self.ready, Status("waiting", "", "")]
        with self.assertRaises(ConnectionLost):
            self.run_action("diagnostics")

    def test_files_consent_not_coerced(self):
        self.run_action("files", ("/storage/emulated/0/DCIM", "yes"))
        self.storage.list_files.assert_called_once_with("/storage/emulated/0/DCIM", owner_confirmed=False)

    def test_export_passes_consent(self):
        self.run_action("export", ("source", "dest", True))
        self.storage.export.assert_called_once_with("source", "dest", owner_confirmed=True)

    def test_unsupported_actions(self):
        with self.assertRaises(ServiceUnavailable):
            self.run_action("delete")
        self.android_factory.assert_not_called()

    def test_ios_disabled(self):
        with self.assertRaises(ServiceUnavailable):
            self.run_action("roots", session=ServiceSession(APPLE, "local"))
        self.android_factory.assert_not_called()

    def test_error_connection_rechecked(self):
        self.storage.export.side_effect = AndroidError("failed")
        self.checker.side_effect = [self.ready, Status("waiting", "", "")]
        with self.assertRaises(ConnectionLost):
            self.run_action("export", ("source", "dest", True))

    def test_errors_do_not_expose_paths(self):
        self.assertNotIn("private-name", friendly_error(AndroidError("private-name"), "files"))
        self.assertIn("уже есть", friendly_error(FileExistsError("private-name"), "export"))

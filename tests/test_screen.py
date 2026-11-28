import subprocess
import unittest
from unittest.mock import Mock
from msh.connection import APPLE, Status
from msh.screen import ScreenController, ScreenError


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.finder = Mock(side_effect=lambda name: "/tools/" + name)
        self.process = Mock()
        self.process.poll.return_value = None
        self.spawn = Mock(return_value=self.process)
        self.controller = ScreenController(self.finder, self.spawn)
        self.checker = Mock(return_value=Status("ready", "", "", "usb-phone"))

    def start(self, **kwargs):
        self.controller.start("Samsung", "usb-phone", self.checker,
                              owner_confirmed=True, **kwargs)
        return self.spawn.call_args.args[0]

    def test_default_view(self):
        args = self.start()
        for flag in ("--serial=usb-phone", "--no-control", "--no-audio",
                     "--no-clipboard-autosync", "--no-power-on"):
            self.assertIn(flag, args)
        self.assertNotIn("--fullscreen", args)
        self.assertTrue(self.controller.running)

    def test_control_fullscreen(self):
        args = self.start(mode="control", fullscreen=True)
        self.assertNotIn("--no-control", args)
        self.assertIn("--fullscreen", args)

    def test_no_consent(self):
        with self.assertRaises(ScreenError):
            self.controller.start("Samsung", "usb-phone", self.checker)
        self.spawn.assert_not_called()

    def test_changed_device(self):
        self.checker.return_value = Status("ready", "", "", "different")
        with self.assertRaises(ScreenError):
            self.start()
        self.spawn.assert_not_called()

    def test_ios_denied(self):
        with self.assertRaises(ScreenError):
            self.controller.start(APPLE, "usb-phone", self.checker, owner_confirmed=True)
        self.spawn.assert_not_called()

    def test_wireless_and_emulator_denied(self):
        for serial in ("10.1.2.3:5555", "emulator-1234", "--help"):
            with self.assertRaises(ScreenError):
                self.controller.start("Samsung", serial, self.checker, owner_confirmed=True)
        self.spawn.assert_not_called()

    def test_missing_tools(self):
        self.finder.side_effect = None
        self.finder.return_value = None
        with self.assertRaises(ScreenError):
            self.start()
        self.spawn.assert_not_called()

    def test_duplicate_start(self):
        self.start()
        with self.assertRaises(ScreenError):
            self.start()
        self.assertEqual(self.spawn.call_count, 1)

    def test_stop(self):
        self.start()
        self.controller.stop()
        self.process.terminate.assert_called_once()
        self.process.wait.assert_called_once_with(timeout=3)
        self.assertIsNone(self.controller.process)

    def test_stop_timeout_escalates(self):
        self.start()
        self.process.wait.side_effect = [subprocess.TimeoutExpired("scrcpy", 3), 0]
        self.controller.stop()
        self.process.kill.assert_called_once()
        self.assertIsNone(self.controller.process)

    def test_exit_detected(self):
        self.start()
        self.process.poll.return_value = 1
        self.assertEqual(self.controller.poll(), 1)
        self.assertFalse(self.controller.running)
        self.assertIsNone(self.controller.poll())

    def test_spawn_failure(self):
        self.spawn.side_effect = OSError("private path")
        with self.assertRaises(ScreenError):
            self.start()
        self.assertFalse(self.controller.running)

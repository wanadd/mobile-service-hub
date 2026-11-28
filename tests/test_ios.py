import subprocess
import unittest
from unittest.mock import Mock
from msh.ios import IOS, IOSError, DISK, BATTERY
from msh.connection import APPLE, Status
from msh.workbench import ServiceSession, ConnectionLost


class IOSTests(unittest.TestCase):
    def setUp(self):
        self.values = {
            (None,"ProductType"): "iPhone16,2",
            (None,"ProductVersion"): "18.5",
            (None,"BuildVersion"): "22F76",
            (BATTERY,"BatteryCurrentCapacity"): "73",
            (BATTERY,"BatteryIsCharging"): "true",
            (BATTERY,"ExternalConnected"): "true",
            (DISK,"TotalDataCapacity"): "240000000000",
            (DISK,"TotalDataAvailable"): "90000000000",
        }
        self.runner = Mock(side_effect=self.read)
        self.device = IOS("synthetic-iphone", self.runner)

    def read(self, args):
        self.assertEqual(args[:3], ["ideviceinfo","-u","synthetic-iphone"])
        self.assertNotIn("-n", args)
        self.assertIn("-k", args)
        domain = args[args.index("-q")+1] if "-q" in args else None
        key = args[args.index("-k")+1]
        if (domain,key) not in self.values:
            raise subprocess.CalledProcessError(1,args)
        return self.values[domain,key]

    def test_complete(self):
        data = self.device.diagnostics()
        self.assertEqual(data["device"]["model"], "iPhone16,2")
        self.assertEqual(data["device"]["os"], "18.5")
        self.assertEqual(data["battery"]["charge_percent"],73)
        self.assertTrue(data["battery"]["charging"])
        self.assertEqual(data["storage"]["used_bytes"],150000000000)
        self.assertIsNone(data["battery"]["capacity_health_percent"])
        self.assertIsNone(data["package_count"])
        self.assertEqual(self.runner.call_count,8)
        self.assertNotIn("synthetic-iphone",str(data))

    def test_missing_optional(self):
        self.values = {k:v for k,v in self.values.items() if k[0] is None}
        data = self.device.diagnostics()
        self.assertIsNone(data["battery"]["charge_percent"])
        self.assertIsNone(data["storage"]["available_bytes"])

    def test_missing_required(self):
        del self.values[None,"ProductVersion"]
        with self.assertRaises(IOSError):
            self.device.diagnostics()

    def test_invalid_identity(self):
        self.values[None,"ProductType"] = "ERROR: failed"
        with self.assertRaises(IOSError):
            self.device.diagnostics()

    def test_ipad(self):
        self.values[None,"ProductType"] = "iPad14,5"
        self.assertEqual(self.device.diagnostics()["device"]["model"],"iPad14,5")

    def test_battery_invalid(self):
        self.values[BATTERY,"BatteryCurrentCapacity"] = "101"
        self.values[BATTERY,"BatteryIsCharging"] = "unknown"
        data = self.device.diagnostics()
        self.assertIsNone(data["battery"]["charge_percent"])
        self.assertIsNone(data["battery"]["charging"])

    def test_zero_charge_is_valid(self):
        self.values[BATTERY,"BatteryCurrentCapacity"] = "0"
        self.values[BATTERY,"BatteryIsCharging"] = "false"
        data = self.device.diagnostics()
        self.assertEqual(data["battery"]["charge_percent"],0)
        self.assertIs(data["battery"]["charging"],False)

    def test_inconsistent_storage(self):
        self.values[DISK,"TotalDataAvailable"] = "999000000000"
        self.assertEqual(self.device.diagnostics()["storage"],dict(total_bytes=None,available_bytes=None,used_bytes=None))

    def test_partial_storage(self):
        del self.values[DISK,"TotalDataCapacity"]
        data=self.device.diagnostics()["storage"]
        self.assertEqual(data["available_bytes"],90000000000)
        self.assertIsNone(data["used_bytes"])

    def test_invalid_identifier(self):
        for value in ("--network","host:1234","x"):
            with self.assertRaises(IOSError):
                IOS(value)

    def test_session_checks(self):
        ready=Status("ready","","","synthetic-iphone")
        checker=Mock(return_value=ready)
        factory=Mock(return_value=self.device)
        android=Mock()
        result=ServiceSession(APPLE,"synthetic-iphone").run("diagnostics",(),checker=checker,ios_factory=factory,android_factory=android)
        self.assertEqual(result["device"]["platform"],"ios")
        self.assertEqual(checker.call_count,2)
        android.assert_not_called()

    def test_session_disconnect(self):
        checker=Mock(side_effect=[Status("ready","","","synthetic-iphone"),Status("waiting","","")])
        with self.assertRaises(ConnectionLost):
            ServiceSession(APPLE,"synthetic-iphone").run("diagnostics",(),checker=checker,ios_factory=lambda _:self.device)

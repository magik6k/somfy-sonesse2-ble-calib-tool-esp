"""CLI command tests against a fake motor (no Bluetooth needed)."""

import asyncio
import contextlib
import io
import unittest

from somfy_ble import cli
from somfy_ble import protocol as P
from somfy_ble.ble import CharNotFound, NotConnected


class FakeMotor:
    def __init__(self, reads=None):
        self.connected = True
        self.entry = None
        self.writes = []
        self.reads = dict(reads or {})

    def has_char(self, uuid):
        return True

    async def write(self, uuid, data):
        if not self.connected:
            raise NotConnected()
        self.writes.append((uuid[:8], bytes(data).hex()))

    async def read(self, uuid):
        if uuid not in self.reads:
            raise CharNotFound(uuid)
        v = self.reads[uuid]
        return v() if callable(v) else v

    async def try_read(self, uuid):
        try:
            return await self.read(uuid)
        except CharNotFound:
            return None

    async def disconnect(self):
        self.connected = False


class CLITests(unittest.TestCase):
    def setUp(self):
        cli.CFG_READ_STEP_DELAY = 0
        cli.CFG_WRITE_STEP_DELAY = 0
        self.app = cli.App()
        self.motor = FakeMotor()
        self.app.motor = self.motor

    def run_cmd(self, line):
        """-> (ok, output)"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                asyncio.run(self.app.execute(line))
                ok = True
            except cli.CommandError as e:
                print(f"ERR {e}")
                ok = False
        return ok, buf.getvalue()

    def test_auth_and_moves(self):
        self.run_cmd("pin 123456")
        self.run_cmd("auth")
        self.run_cmd("identify")
        self.run_cmd("down 10")
        self.run_cmd("tilt-up")
        self.run_cmd("range full")
        self.run_cmd("limit down")
        self.run_cmd("dir ccw")
        self.run_cmd("write 00010008 32 00 02 01 02")
        self.assertEqual(self.motor.writes, [
            ("0000000b", "40e201"),
            ("00000001", "01"),
            ("00010008", "0a00"),
            ("00010009", "3200000102"),
            ("0001000b", "0001"),
            ("00010007", "01"),
            ("00010005", "00"),
            ("00010008", "3200020102"),
        ])

    def test_bad_args(self):
        for line in ("up abc", "range sideways", "limit left", "orient", "goto", "nonsense",
                     "config read nope", "write 0001", "pin 12x"):
            ok, out = self.run_cmd(line)
            self.assertFalse(ok, line)
        self.assertEqual(self.motor.writes, [])

    def test_danger_needs_immediate_confirmation(self):
        ok, _ = self.run_cmd("yes-reset")
        self.assertFalse(ok)
        self.run_cmd("factory-reset")
        self.run_cmd("status")           # anything in between cancels it
        ok, _ = self.run_cmd("yes-reset")
        self.assertFalse(ok)
        self.assertEqual(self.motor.writes, [])
        self.run_cmd("leave-network")
        ok, _ = self.run_cmd("yes-reset")  # wrong token
        self.assertFalse(ok)
        self.run_cmd("factory-reset")
        ok, _ = self.run_cmd("yes-reset")
        self.assertTrue(ok)
        self.run_cmd("delivery-mode")
        ok, _ = self.run_cmd("yes-delivery")
        self.assertTrue(ok)
        self.assertEqual(self.motor.writes, [("00010001", "01"), ("0000000a", "01")])

    def test_config_read_sequence(self):
        from somfy_ble import cbor as C
        data = C.dumps({"Application": ["Venetian", {"w": True}]})
        self.motor.reads[P.UUID_WRITEDATA] = data
        ok, out = self.run_cmd("config read motor")
        self.assertTrue(ok, out)
        self.assertEqual(self.motor.writes, [
            ("00040001", "00c40000"),
            ("00040001", "03c400"),
            ("00040001", "04c400"),
        ])
        self.assertIn('Application: "Venetian" (writable)', out)

    def test_config_read_empty_still_closes(self):
        self.motor.reads[P.UUID_WRITEDATA] = b""
        ok, out = self.run_cmd("config read radio")
        self.assertFalse(ok)
        self.assertEqual(self.motor.writes[-1], ("00040001", "04c300"))

    def test_config_write_sequence(self):
        self.motor.reads[P.UUID_FILESTATUS] = b"\x05\x00"
        ok, out = self.run_cmd("config set motor Application Venetian")
        self.assertTrue(ok)
        self.assertEqual(self.motor.writes, [])   # nothing until confirmed
        ok, out = self.run_cmd("yes-config-write")
        self.assertTrue(ok, out)
        payload = "a16b4170706c69636174696f6e8168" + b"Venetian".hex()
        self.assertEqual(self.motor.writes, [
            ("00040001", "00c40001"),
            ("00040001", "02" + payload),
            ("00040001", "04"),
        ])
        self.assertIn("Config written", out)

    def test_config_write_requires_immediate_confirm(self):
        self.run_cmd("config set motor Application Venetian")
        self.run_cmd("status")
        ok, _ = self.run_cmd("yes-config-write")
        self.assertFalse(ok)
        self.assertEqual(self.motor.writes, [])

    def test_target_forms(self):
        self.run_cmd("target 4cc206aabbcc")
        self.assertEqual(self.app.target, "4C:C2:06:AA:BB:CC")
        self.run_cmd("target 4CC206FFFEAABBCC")   # Zigbee EUI64 from zigbee2mqtt
        self.assertEqual(self.app.target, "4C:C2:06:AA:BB:CC")
        self.run_cmd("target C7A829A1-1EED-D3E3-A05A-0E24C282C538")
        self.assertEqual(self.app.target, "C7A829A1-1EED-D3E3-A05A-0E24C282C538")

    def test_info_derives_mac(self):
        self.motor.reads[P.UUID_ZB_EUI64] = bytes.fromhex("4CC206FFFEAABBCC")[::-1]
        self.motor.reads[P.UUID_ZB_CHANNEL] = b"\x0b"
        ok, out = self.run_cmd("info")
        self.assertTrue(ok, out)
        self.assertIn("4CC206FF:FEAABBCC", out)
        self.assertIn("4C:C2:06:AA:BB:CC (derived", out)
        self.assertIn("Channel:     11", out)


    def test_motors_without_file_does_not_fail(self):
        ok, out = self.run_cmd("motors")
        self.assertTrue(ok, out)
        self.assertIn("No motors file loaded", out)
        ok, _ = self.run_cmd("motors 1")
        self.assertFalse(ok)

    def test_motors_connects_with_qr_mac_and_pin(self):
        from somfy_ble import motors as MR
        self.app.motors = [
            MR.MotorEntry("Bed 2"),
            MR.MotorEntry("Bed 3", mac="4C:C2:06:30:C2:D1", pin="615680"),
        ]
        connected = []

        async def fake_connect(arg):
            connected.append(self.app.target)
        self.app.cmd_connect = fake_connect

        ok, out = self.run_cmd("motors")
        self.assertTrue(ok)
        self.assertIn("(no MAC/PIN)", out)
        ok, _ = self.run_cmd("motors 1")
        self.assertFalse(ok)
        ok, out = self.run_cmd("motors bed 3")
        self.assertTrue(ok, out)
        self.assertEqual(connected, ["4C:C2:06:30:C2:D1"])
        self.assertEqual(self.app.pin, "615680")
        self.assertEqual(self.motor.writes, [("0000000b", (615680).to_bytes(3, "little").hex())])


    def test_save_adds_then_updates(self):
        import json, os, tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "motors.json")
            with open(path, "w") as f:
                json.dump([{"location": "Bed 3", "motor": "Sonesse",
                            "qr": "Z:4CC206FFFE30C2D1$I:AA$D:202%B:4CC20630C2D1$P:615680%M:1220$F:0036"}], f)
            self.app.motors_path = path
            ok, _ = self.run_cmd("save Lounge")
            self.assertFalse(ok)                       # no target/PIN yet
            self.run_cmd("target 4CC206FFFE30C2C4")
            self.run_cmd("pin 650054")
            ok, out = self.run_cmd("save Master bedroom")
            self.assertTrue(ok, out)
            self.run_cmd("target 4CC20630C2D1")
            self.assertEqual(self.app.save_default_location(), "Bed 3")
            ok, out = self.run_cmd("save Bedroom 3")
            self.assertTrue(ok, out)
            self.assertIn("Updated", out)
            with open(path) as f:
                data = json.load(f)
        self.assertEqual(data, [
            {"location": "Bedroom 3", "motor": "Sonesse", "pin": "650054",
             "qr": "Z:4CC206FFFE30C2D1$I:AA$D:202%B:4CC20630C2D1$P:615680%M:1220$F:0036"},
            {"location": "Master bedroom", "eui48": "4C:C2:06:30:C2:C4", "pin": "650054"},
        ])
        self.assertEqual([m.location for m in self.app.motors], ["Bedroom 3", "Master bedroom"])

    def test_bare_save_asks_for_location(self):
        from unittest import mock
        self.app.target, self.app.pin = "4C:C2:06:30:C2:C4", "650054"
        with mock.patch("builtins.input", return_value="Lounge"):
            self.assertEqual(cli.ask_save_location(self.app, "save"), "save Lounge")
        self.assertEqual(cli.ask_save_location(self.app, "save Hall"), "save Hall")


class MotorRegisterTests(unittest.TestCase):
    def test_parse_qr(self):
        from somfy_ble import motors as MR
        qr = "Z:4CC206FFFE30C2D1$I:DFAC5F00025415E67BDD1768891337C7C027$D:202%B:4CC20630C2D1$P:615680%M:1220$F:0036"
        self.assertEqual(MR.parse_qr(qr)["eui48"], "4CC20630C2D1")
        self.assertEqual(MR.parse_qr(qr)["pin"], "615680")
        self.assertEqual(MR.parse_qr(""), {})

    def test_load_and_find(self):
        import json, os, tempfile
        from somfy_ble import motors as MR
        data = [
            {"location": "Bed 2", "qr": ""},
            {"location": "Bed 3", "qr": "Z:4CC206FFFE30C2D1$I:AA$D:202%B:4CC20630C2D1$P:615680%M:1220$F:0036"},
            {"location": "Bed 30", "qr": ""},
            {"location": "Lounge", "eui48": "4c:c2:06:aa:bb:cc", "pin": 123456},
            {"location": "Study", "eui64": "4CC206FFFEAABBCD", "pin": "654321"},
            {"location": "Hall", "eui64": "4CC206FFFEAABBCE"},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "motors.json")
            with open(path, "w") as f:
                json.dump(data, f)
            motors = MR.load_motors(path)
        self.assertFalse(motors[0].usable)
        self.assertEqual((motors[1].mac, motors[1].pin), ("4C:C2:06:30:C2:D1", "615680"))
        self.assertEqual((motors[3].mac, motors[3].pin), ("4C:C2:06:AA:BB:CC", "123456"))
        self.assertEqual((motors[4].mac, motors[4].pin), ("4C:C2:06:AA:BB:CD", "654321"))
        self.assertFalse(motors[5].usable)                   # EUI but no PIN
        self.assertIs(MR.find(motors, "2"), motors[1])
        self.assertIs(MR.find(motors, "bed 3"), motors[1])   # exact beats prefix
        self.assertIsNone(MR.find(motors, "bed"))            # ambiguous
        self.assertIsNone(MR.find(motors, "9"))


class ArgTests(unittest.TestCase):
    def test_split_commands(self):
        self.assertEqual(cli.split_commands(["config", "read", "motor"]), ["config read motor"])
        self.assertEqual(cli.split_commands(["info; config read motor"]), ["info", "config read motor"])
        self.assertEqual(cli.split_commands(["info", ";", "stop;"]), ["info", "stop"])
        self.assertEqual(cli.split_commands([]), [])

    def test_parse_args(self):
        a = cli.parse_args(["-t", "4cc206aabbcc", "-p", "1", "scan", "12"])
        self.assertEqual(a.commands, ["scan 12"])
        self.assertEqual(a.target, "4cc206aabbcc")


class AutoConnectTests(unittest.TestCase):
    def test_should_auto_connect(self):
        f = cli.should_auto_connect
        self.assertTrue(f([], interactive=True))
        self.assertTrue(f(["info"], interactive=False))
        self.assertTrue(f(["config read motor"], interactive=False))
        self.assertFalse(f(["scan"], interactive=False))
        self.assertFalse(f(["config list"], interactive=False))
        self.assertFalse(f(["connect", "info"], interactive=False))
        self.assertFalse(f(["motors 2", "info"], interactive=False))
        self.assertFalse(f(["motors"], interactive=False))
        self.assertFalse(f(["save"], interactive=False))


if __name__ == "__main__":
    unittest.main()

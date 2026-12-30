"""ADB menu with a synthetic Windows server and private per-test enrollment."""
import asyncio
import hashlib
import io
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from test_administration import selector, setup, tui


PAIR = "f00d:1234"
SERIAL = b"TestPhone"
PHONE = SERIAL + b" device transport_id:13\n"
EMULATORS = b"emulator-5554 device transport_id:2\nemulator-5556 offline transport_id:3\n"
INVENTORY = PHONE + EMULATORS + b"example:5555 device transport_id:9\n"


class AdbMenu(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ, LUCHTAR_CONSOLE="1"))
        self.enterContext(patch.object(setup, "native_detect", return_value="Instalado"))
        self.ui = Mock()
        self.admin = tui.Administration(selector, setup, ui=self.ui)
        self.devices = self.admin.adb_module("android_devices")
        self.usb = self.admin.adb_module("android_usb")
        self.usb.POLICY = self.home / "policy"
        self.admin.adb_module = {"android_devices": self.devices, "android_usb": self.usb}.__getitem__
        self.devices.query = Mock(return_value=INVENTORY)
        self.pin = hashlib.sha256(PAIR.encode() + b":" + SERIAL.lower()).hexdigest().encode()
        self.usb.read_hint = Mock(return_value=PAIR)

    def register(self):
        self.usb.enrollment = lambda **_: nullcontext(self.pin)

    def menu(self):
        return tui.adb_menu(self.devices, self.usb, "Instalado")

    def test_detect_emulators_without_registration_or_native_client_and_refresh_in_place(self):
        def choose(name, options, descriptions, live):
            self.assertEqual(name, "ADB")
            rows = dict(options)
            self.assertIn("usb-add", rows)
            self.assertNotIn("usb-remove", rows)
            self.assertNotIn("phone", rows)
            self.assertIn("disconnect", rows)
            self.assertIn("Conectado", rows["emulator-5554/2"])
            self.assertIn("Sin conexión", rows["emulator-5556/None"])
            self.assertNotIn("TestPhone", str((options, descriptions)))
            self.devices.query.return_value = b"emulator-5558 device transport_id:4\n"
            _, new = asyncio.run(live(None))
            self.assertIn("emulator-5558/4", dict(new))
            self.assertNotIn("emulator-5554/2", dict(new))
            return "back"

        self.ui.menu.side_effect = choose
        with patch.object(setup, "probe", side_effect=AssertionError("native client started")):
            self.admin.native("ADB")
        self.assertEqual([c.args[0] for c in self.devices.query.call_args_list], [b"host:devices-l"] * 2)

    def test_qa_displays_devices_live_without_starting_a_job(self):
        self.register()
        self.admin.instance = self.home
        self.admin.python = Mock(return_value="python")

        def choose(name, options, *, live, **kwargs):
            self.assertEqual(name, "QA Android")
            lines, rows = asyncio.run(live(None))
            self.assertIn("Teléfono USB · Registrado · Conectado", lines)
            self.assertIn("Emulador · emulator-5554 · Conectado", lines)
            self.assertIn("Emulador · emulator-5556 · Sin conexión", lines)
            self.assertIn("solo uno", lines[1])
            self.assertNotIn("TestPhone", str(lines))
            self.assertEqual(rows, options)
            self.devices.query.return_value = b"emulator-5558 device transport_id:4\n"
            lines, updated = asyncio.run(live(None))
            self.assertIn("Ausente", lines[0])
            self.assertEqual(lines[1], "Emulador · emulator-5558 · Conectado")
            self.assertNotIn("emulator-5554", str(lines))
            self.assertEqual(updated, options)
            return "back"

        self.ui.menu.side_effect = choose
        with patch.object(setup, "bridge_query", return_value={"active": [], "sessions": []}) as query:
            self.admin.android_qa()
        query.assert_called_once_with("python", self.home, "qa-recent")
        self.assertEqual([call.args for call in self.devices.query.call_args_list], [(b"host:devices-l",)] * 2)

    def test_qa_distinguishes_no_devices_from_unavailable_adb(self):
        self.devices.query.return_value = b""
        self.assertEqual(tui.qa_devices(self.devices, self.usb),
                         ["Teléfono USB · Sin registro", "Emulador · No detectado"])
        self.devices.query.side_effect = OSError()
        self.assertIn("Servidor ADB no disponible", tui.qa_devices(self.devices, self.usb)[1])

    def test_verify_one_phone_ignores_other_transports_and_rechecks_identity(self):
        self.register()
        info, options = self.menu()
        self.assertIn("Registrado · Conectado", info[0])
        self.assertNotIn("usb-add", dict(options))
        self.assertIn("usb-remove", dict(options))
        self.assertNotIn(PAIR, str(info))
        with patch.object(self.devices, "query", side_effect=[INVENTORY, SERIAL, INVENTORY]) as query:
            self.assertIn("Conectado", tui.verify_device(self.devices, self.usb, "phone"))
            self.assertEqual(query.call_args_list[1].args, (b"host-usb:get-serialno",))
        for transport, result in (([INVENTORY, b"other"], "ambiguo"),
                                  ([INVENTORY, SERIAL, EMULATORS], "Cambió"),
                                  ([PHONE.replace(b"device", b"unauthorized")], "Autoriza"),
                                  ([PHONE.replace(SERIAL, b"other")], "Ausente"),
                                  ([PHONE + PHONE], "ambiguo")):
            with self.subTest(result=result), patch.object(self.devices, "query", side_effect=transport):
                self.assertIn(result, tui.verify_device(self.devices, self.usb, "phone"))

    def test_no_server_or_unplug_preserves_enrollment_and_tcp_options(self):
        self.register()
        self.devices.query.side_effect = OSError()
        info, options = self.menu()
        self.assertIn("no disponible", info[0])
        self.assertIn("servidor ADB", tui.verify_device(self.devices, self.usb, "phone"))
        self.assertTrue({"phone", "usb-remove", "configure", "verify", "disconnect"} <= dict(options).keys())
        self.devices.query.side_effect = None
        self.devices.query.return_value = EMULATORS
        self.assertIn("Ausente", self.menu()[0][0])
        self.usb.read_hint.return_value = None
        self.assertIn("pendiente", self.menu()[0][0])
        self.usb.enrollment = Mock(side_effect=PermissionError())
        self.assertFalse({"usb-add", "usb-remove"}.intersection(dict(self.menu()[1])))

    def test_emulator_verification_never_falls_back_to_another_device(self):
        self.register()
        self.assertIn("Conectado", tui.verify_device(self.devices, self.usb, "emulator-5554/2"))
        self.devices.query.return_value = INVENTORY.replace(b"transport_id:2", b"transport_id:12")
        self.assertIn("cambió", tui.verify_device(self.devices, self.usb, "emulator-5554/2"))
        self.usb.read_hint.assert_not_called()

    def test_menu_emits_only_fixed_requests_and_blocks_busy_jobs(self):
        for choice, code in (("usb-add", 71), ("usb-remove", 72)):
            if code == 72:
                self.register()
            with self.subTest(choice=choice), self.assertRaises(SystemExit) as raised:
                self.ui.menu.side_effect = [choice]
                self.admin.native("ADB")
            self.assertEqual(raised.exception.code, code)
            with patch.object(self.admin, "adb_disconnect_guard", return_value=nullcontext(False)):
                self.ui.menu.side_effect = [choice, "back"]
                self.admin.native("ADB")
            self.assertIn("Jobs activos", str(self.ui.show.call_args))

    def test_guard_refuses_an_active_usb_session(self):
        import fcntl
        self.usb.POLICY.touch()
        with self.usb.POLICY.open() as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.admin.hold_adb_change("remove")

    def test_usb_inventory_failure_cannot_enable_enrollment(self):
        self.usb.POLICY.write_bytes(b"invalid")
        info, options = self.menu()
        self.assertIn("sin verificar", info[0])
        self.assertFalse({"usb-add", "usb-remove"}.intersection(dict(options)))
        self.assertIn("emulator-5554/2", dict(options))

    def test_windows_change_holds_admission_lock_until_eof_and_rechecks_jobs(self):
        directory = self.admin.instance / "service" / "maintenance"
        directory.mkdir(mode=0o700, parents=True)
        lock = directory / "lock"
        idle = dict(jobs_unverified=False, active_jobs=0, unconfirmed_process_trees=0)
        def while_active(count):
            with self.assertRaises(BlockingIOError), setup.private_lock(lock):
                pass
            return b""

        with patch("sys.stdin") as source, patch("sys.stdout") as output, patch.object(self.admin, "status") as status:
            source.buffer.read.side_effect = while_active
            output.buffer = io.BytesIO()
            for override in ({"active_jobs": 1}, {"jobs_unverified": True}, {"unconfirmed_process_trees": 1}):
                status.return_value = idle | override
                self.assertEqual(self.admin.hold_adb_change("add"), 1)
            status.return_value = idle
            self.assertEqual(self.admin.hold_adb_change("remove"), 1)
            self.assertEqual(output.buffer.getvalue(), b"")
            self.assertEqual(self.admin.hold_adb_change("add"), 0)
            self.register()
            self.assertEqual(self.admin.hold_adb_change("add"), 1)
            self.assertEqual(self.admin.hold_adb_change("remove"), 0)
            self.assertEqual(output.buffer.getvalue(), b"..")
        with setup.private_lock(lock):
            pass

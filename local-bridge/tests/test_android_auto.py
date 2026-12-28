"""Admission, Windows hint and scheduling without a physical device."""
from contextlib import contextmanager, nullcontext
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from project_os_bridge import android, android_usb, worker
from project_os_bridge.core import Jobs


PHONE = b"Phone device transport_id:7\n"
PIN = hashlib.sha256(b"f00d:1234:phone").hexdigest().encode()
EMULATOR = b"emulator-5554 device transport_id:1\n"
BOOT = b"Test_AVD\n12345678-0000-4000-9000-123456789abc"
PACKAGE = "org.example.qa"


class AndroidAdmission(unittest.TestCase):
    def test_select_once_and_reject_ambiguous_offline_or_changed_emulator(self):
        target = dict(package=PACKAGE, emulator="auto")
        with (patch.object(android, "_query", return_value=PHONE + EMULATOR) as inventory,
              patch.object(android, "_shell", return_value=BOOT) as shell):
            pinned = android.pin_target(target)
            self.assertEqual(pinned, dict(target, emulator="emulator-5554",
                                          instance=hashlib.sha256(BOOT).hexdigest()))
            for data in (PHONE, EMULATOR + EMULATOR.replace(b"5554", b"5556"),
                         EMULATOR.replace(b"device", b"offline")):
                inventory.return_value = data
                with self.assertRaises(ValueError):
                    android.pin_target(target)
            shell.assert_called_once()
            inventory.side_effect = [EMULATOR, EMULATOR.replace(b":1", b":2")]
            with self.assertRaisesRegex(ValueError, "UNSTABLE"):
                android.pin_target(target)
            second = EMULATOR.replace(b"5554", b"5556").replace(b":1", b":2")
            inventory.side_effect = [EMULATOR, EMULATOR + second]
            with self.assertRaisesRegex(ValueError, "NOT_UNIQUE"):
                android.pin_target(target)
            inventory.side_effect = [EMULATOR, second.replace(b":2", b":1")]
            with self.assertRaisesRegex(ValueError, "UNSTABLE"):
                android.pin_target(target)
            inventory.side_effect = [EMULATOR, EMULATOR + second]
            self.assertEqual(android.pin_target(dict(target, emulator="emulator-5554")), pinned)
            inventory.side_effect = None
            inventory.return_value = EMULATOR
            shell.return_value = b"Test_AVD\nerror"
            with self.assertRaises(OSError):
                android.pin_target(target)

    @unittest.skipIf(os.geteuid() == 0, "inventory runs as the interactive user")
    def test_volatile_hint_is_bound_to_registration_and_cannot_grant_access(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        policy = root / "policy"
        policy.touch()
        hint = root / "hint"
        with (patch.object(android_usb, "HINT", hint), patch.object(android_usb, "POLICY", policy),
              patch.object(android_usb, "registered", return_value=PIN),
              patch.object(android, "_registration", return_value=nullcontext(lambda: PIN))):
            target = dict(usb_id="auto", package=PACKAGE)
            self.assertEqual(android_usb.inventory([]), PIN.decode())
            with self.assertRaisesRegex(ValueError, "INVENTORY_PENDING"):
                android.pin_target(target)
            with self.assertRaises(PermissionError):
                android_usb.inventory(["b" * 64, "f00d:1234"])
            with self.assertRaises(ValueError):
                android_usb.inventory([PIN.decode(), "bad"])
            android_usb.inventory([PIN.decode(), "f00d:1234"])
            self.assertEqual(android_usb.inventory([]), "ready")
            self.assertIsNone(android_usb.read_hint(b"b" * 64))
            selection = android.pin_target(target)
            self.assertEqual(selection, dict(target, usb_id="f00d:1234", registration=PIN.decode()))
            self.assertEqual(android._select(PHONE, selection["usb_id"], PIN)[0].status, "READY")
            hint.write_bytes(PIN + b" abcd:0000")
            spoofed = android.pin_target(target)
            self.assertIsNone(android._select(PHONE, spoofed["usb_id"], PIN)[1])
            hint.chmod(0o644)
            with self.assertRaises(PermissionError):
                android.pin_target(target)
        with (patch.object(android, "_registration", return_value=nullcontext(lambda: b"0" * 64)),
              patch.object(android, "network_ruleset", side_effect=lambda: os.open(os.devnull, os.O_RDONLY)),
              patch.object(android, "_prepared") as prepare,
              self.assertRaises(PermissionError), android.attach_android(selection, lambda: True)):
            self.fail()
        prepare.assert_not_called()

    def test_no_support_no_installation(self):
        with (patch.object(android, "network_ruleset", side_effect=OSError),
              patch.object(android, "_prepared") as prepare,
              self.assertRaises(OSError),
              android.attach_android(dict(package=PACKAGE, usb_id="f00d:1234"), lambda: True)):
            self.fail()
        prepare.assert_not_called()


class AndroidQueue(unittest.TestCase):
    def test_ordinary_job_finishes_before_qa_and_next_waits_for_cleanup(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        jobs = Jobs(root)

        def submit(key, command, **options):
            path = root / key
            path.mkdir()
            return jobs.submit("test", command, str(path), key, **options)["job_id"]

        before = submit("before", "sleep 0.15")
        test = submit("qa", "true", android_qa=dict(package=PACKAGE, usb_id="f00d:1234"))
        after = submit("after", "true")
        order = []

        @contextmanager
        def check_queue(*args):
            self.assertEqual(jobs.get("test", before)["state"], "SUCCEEDED")
            self.assertEqual(jobs.get("test", after)["state"], "QUEUED")
            order.append("reserved")
            with open(os.devnull, "rb") as descriptor:
                yield descriptor
            self.assertEqual(jobs.get("test", after)["state"], "QUEUED")
            order.append("cleanup")

        with (patch.dict(os.environ, LUCHTAR_ADB_ISOLATION="0"),
              patch.object(worker, "attach_android", check_queue)):
            worker.run_pending(jobs, enabled=lambda: True)
        self.assertEqual(order, ["reserved", "cleanup"])
        self.assertEqual(jobs.get("test", after)["state"], "SUCCEEDED")
        self.assertEqual(jobs.get("test", test)["cleanup"], "confirmed")

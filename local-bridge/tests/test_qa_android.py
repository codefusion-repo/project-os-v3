import base64
import hashlib
import json
import os
import time
import socket
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.android import Observation, _dispatch, _foreground, attach_android, observe
from project_os_bridge import android
from project_os_bridge.android_input import Apk, Grant, inputs


USB = "f00d:1234"
PIN = hashlib.sha256(b"f00d:1234:phone").hexdigest().encode()
EMULATOR = b"emulator-5554 device transport_id:1\n"
PHONE = b"Phone device transport_id:7\n"


class AndroidObservationTests(unittest.TestCase):
    def observe(self, *responses, policy=lambda: PIN, ready=True):
        return observe(USB, "org.example.qa", query=Mock(side_effect=responses), policy=policy,
                       foreground=lambda transport, package: ready)

    def test_port_change_replaces_transport_without_selecting_emulator(self):
        devices = EMULATOR + PHONE
        result = self.observe(devices, b"Phone", devices)
        self.assertEqual(result, Observation("READY", 7))
        self.assertEqual(self.observe(devices, b"Phone", devices, ready=False),
                         Observation("APP_NOT_READY"))
        self.assertNotIn("7", repr(result))

    def test_revoked_or_replaced_reservation_discards_result(self):
        self.assertEqual(self.observe(policy=lambda: None).status, "INACTIVE")
        for changed in (None, b"0" * 64):
            policy = Mock(side_effect=[PIN, changed])
            result = self.observe(PHONE, b"Phone", PHONE, policy=policy)
            self.assertEqual(result, Observation("INACTIVE"))

    def test_rejects_substitution_and_ambiguous_inventory(self):
        for inventory, reason in (
            (PHONE.replace(b"Phone", b"Other"), "WAITING_DEVICE"),
            (PHONE + PHONE, "AMBIGUOUS"),
            (PHONE + EMULATOR.replace(b":1", b":7"), "AMBIGUOUS"),
            (b"Phone device\n", "AMBIGUOUS"),
            (b"Phone unauthorized\n", "RSA_PENDING"),
            (b"Phone offline\n", "OFFLINE"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.observe(inventory), Observation(reason))

    def test_unstable_transport_requires_fresh_observation(self):
        self.assertEqual(self.observe(PHONE, b"Other"), Observation("UNSTABLE"))
        changed = PHONE.replace(b":7", b":8")
        self.assertEqual(self.observe(PHONE, b"Phone", changed), Observation("UNSTABLE"))

    def test_connection_errors_do_not_authorize(self):
        self.assertEqual(self.observe(TimeoutError()), Observation("TIMEOUT"))
        self.assertEqual(self.observe(ConnectionRefusedError()), Observation("ADB_UNAVAILABLE"))

    def test_foreground_checks_the_usb_transport_on_the_same_connection(self):
        for transport in (7, 8):
            host, peer = socket.socketpair()
            with host, peer, patch("socket.create_connection", return_value=host):
                peer.sendall(b"OKAY" + struct.pack("<Q", transport)
                             + b"OKAY1\n0\n  mCurrentFocus=Window{f u0 org.example.qa/.Main}\n")
                peer.shutdown(socket.SHUT_WR)
                if transport == 7:
                    self.assertTrue(_foreground(7, "org.example.qa"))
                else:
                    with self.assertRaises(ConnectionAbortedError):
                        _foreground(7, "org.example.qa")
                    self.assertNotIn(b"shell:", peer.recv(512))


class AndroidInputTests(unittest.TestCase):
    def setUp(self):
        self.target = {"receipt_id": "a"*32, "package": "org.example.qa",
                       "actions": {"hit": {"action": "tap", "pixels": [40, 70]}}}
        self.receipt = {"package": self.target["package"], "profile": "qa", "stage": "qa",
                        "revision": "a"*40, "sha256": "b"*64}
        self.job = {"cwd": "/project", "principal": "actor"}
        self.ready = Observation("READY", 7)

    def grant(self, cwd="/project"):
        receipt = base64.b64encode(json.dumps(self.receipt).encode())
        jobs = Mock()
        jobs.get.return_value = {"cwd": cwd, "state": "SUCCEEDED"}
        with patch("project_os_bridge.android_input.Artifacts") as store:
            store.return_value.get.return_value = {"inline_base64": receipt, "job_id": "source"}
            return inputs(jobs, self.job, self.target)

    def test_receipt_must_match_project_package_and_qa(self):
        with self.assertRaises(PermissionError):
            self.grant(cwd="/other")
        for field, value in (("profile", "release"), ("stage", "production"), ("package", "other"),
                             ("kind", "update"), ("platform", "web")):
            with patch.dict(self.receipt, {field: value}), self.assertRaises(PermissionError):
                self.grant()

    def test_only_declared_input_on_current_binding_with_matching_bytes_once(self):
        grant = self.grant()
        def send(name="hit", generation=1, offset=1000000000):
            packet = f"!{generation} {time.monotonic_ns()+offset} {name}".encode()
            return _dispatch(packet, self.ready, 1, self.target, lambda: PIN, grant)

        with patch("project_os_bridge.android._shell") as shell:
            self.assertEqual(send("other"), "DENIED")
            self.assertEqual(send(generation=2), "DENIED")
            self.assertEqual(send(offset=-1), "DENIED")
            shell.assert_not_called()
            shell.return_value = b"c"*64
            self.assertEqual(send(), "DENIED")
            shell.side_effect = [b"b"*64, b"10.01 1.23", b"SENT"]
            self.assertEqual(send(), "SENT")
            self.assertIn(b"input tap 40 70", shell.call_args.args[1])
            self.assertEqual(send(), "DENIED")
            self.assertEqual(shell.call_count, 4)

    def test_unknown_device_clock_denies_input(self):
        grant = self.grant()
        with patch("project_os_bridge.android._shell", side_effect=[b"b"*64, b"unknown"]) as shell:
            packet = f"!1 {time.monotonic_ns()+1000000000} hit".encode()
            self.assertEqual(_dispatch(packet, self.ready, 1, self.target, lambda: PIN, grant), "DENIED")
            self.assertEqual(shell.call_count, 2)

    def test_input_vocabulary_is_closed(self):
        with patch.dict(self.target["actions"], {
                "swipe": {"action": "drag", "pixels": [10, 20, 30, 40]},
                "type": {"action": "text", "value": "QA 17"}}):
            commands = self.grant()[1]
            self.assertEqual(commands["swipe"], "swipe 10 20 30 40")
            self.assertEqual(commands["type"], "text QA%s17")
        for bad in ({"action": "tap", "pixels": [True, 1]}, {"action": "text", "value": "bad;"},
                    {"action": "other", "pixels": []}):
            with patch.dict(self.target["actions"], {"bad": bad}), self.assertRaises(PermissionError):
                self.grant()

    def test_private_channel_stops_on_revocation(self):
        target = {"emulator": "emulator-5554", "instance": "a"*64, "package": self.target["package"]}
        active = Mock(return_value=True)
        with patch("project_os_bridge.android.network_ruleset", side_effect=lambda: os.open(os.devnull, os.O_RDONLY)), \
                patch("project_os_bridge.android._observe", return_value=self.ready), \
                patch("project_os_bridge.android._shell") as shell, \
                attach_android(target, active, self.grant()) as channel:
            channel.settimeout(2)
            channel.sendall(b"?")
            self.assertEqual(channel.recv(64), b"READY 1")
            active.return_value = False
            channel.sendall(f"!1 {time.monotonic_ns()+1000000000} hit".encode())
            self.assertEqual(channel.recv(64), b"DENIED 1")
            self.assertEqual(channel.recv(64), b"")
            shell.assert_not_called()


class ManagedApkTests(unittest.TestCase):
    def setUp(self):
        self.state = Observation("READY", 7)
        self.grant = Grant("a"*64, {}, None, Apk(Path("app.apk"), "org.example.Main"))
        self.target = {"package": "org.example.qa", "usb_id": USB}
        self.check = self.enterContext(patch.object(android, "observe", return_value=self.state))
        self.verified = self.enterContext(patch.object(android, "_verified", return_value=True))
        self.install = self.enterContext(patch.object(android, "_install"))
        self.shell = self.enterContext(patch.object(android, "_shell"))
        self.shell.side_effect = [b"OK", b"END", b"Status: ok", b"Success", b"END"]
        self.policy = Mock(return_value=PIN)

    def prepared(self):
        return android._prepared(self.target, self.grant, lambda: PIN, self.policy)

    def removals(self):
        return [c.args[1] for c in self.shell.call_args_list if c.args[1].startswith(b"pm uninstall")]

    def test_existing_package_or_failed_install_never_removed(self):
        self.shell.side_effect = [b"OK", b"package:org.example.qa\nEND", b"OK", b"END"]
        self.install.side_effect = PermissionError
        for attempts in (0, 1):
            with self.assertRaises(PermissionError), self.prepared():
                self.fail("started")
            self.assertEqual(self.install.call_count, attempts)
            self.assertEqual(self.removals(), [])

    def test_launch_failure_rolls_back(self):
        self.shell.side_effect = [b"OK", b"END", b"failed", b"Success", b"END"]
        with self.assertRaises(PermissionError), self.prepared():
            self.fail("started")
        self.assertEqual(self.removals(), [b"pm uninstall --user 0 org.example.qa"])

    def test_failure_and_cancellation_remove_only_our_own_install(self):
        with self.assertRaises(RuntimeError), self.prepared():
            self.policy.return_value = None
            raise RuntimeError
        self.assertEqual(self.removals(), [b"pm uninstall --user 0 org.example.qa"])
        self.assertTrue(self.shell.call_args.kwargs["allowed"]())

    def test_replacement_after_start_requires_manual_reconciliation(self):
        with self.assertRaises(android.AndroidUnconfirmed), self.prepared():
            self.verified.return_value = False
        self.assertEqual(self.removals(), [])

    def test_changed_transport_never_receives_uninstall(self):
        with self.assertRaises(android.AndroidUnconfirmed), self.prepared():
            self.check.return_value = Observation("READY", 8)
        self.assertEqual(self.removals(), [])

    def test_missing_removal_confirmation_is_not_success(self):
        self.shell.side_effect = [b"OK", b"END", b"Status: ok", b"Success", b""]
        with self.assertRaises(android.AndroidUnconfirmed), self.prepared():
            pass
        self.assertEqual(len(self.removals()), 1)

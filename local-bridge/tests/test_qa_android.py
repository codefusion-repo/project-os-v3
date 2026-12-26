import hashlib
import socket
import struct
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.android import Observation, _foreground, observe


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

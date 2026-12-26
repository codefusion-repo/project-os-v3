import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from qa_android import Observation, observe


USB = "f00d:1234"
PIN = hashlib.sha256(b"f00d:1234:phone").hexdigest().encode()
EMULATOR = b"emulator-5554 device transport_id:1\n"
PHONE = b"Phone device transport_id:7\n"


class AndroidObservationTests(unittest.TestCase):
    def observe(self, *responses, policy=lambda: PIN, wait=0):
        return observe(USB, wait, query=Mock(side_effect=responses), policy=policy)

    def test_port_change_replaces_transport_without_selecting_emulator(self):
        devices = EMULATOR + PHONE
        with patch("qa_android.time.sleep"):
            result = self.observe(EMULATOR, PHONE.replace(b"device", b"offline"),
                                  devices, b"Phone", devices, wait=10)
        self.assertEqual(result, Observation("USB_ADB_OBSERVED", 7))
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

    def test_no_server_start_or_retry_on_uncertain_identity(self):
        self.assertEqual(self.observe(TimeoutError()), Observation("TIMEOUT"))
        self.assertEqual(self.observe(ConnectionRefusedError()), Observation("ADB_UNAVAILABLE"))
        with patch("qa_android.subprocess.run") as client:
            with patch("qa_android.socket.create_connection", side_effect=ConnectionRefusedError):
                self.assertEqual(observe(USB, policy=lambda: PIN), Observation("ADB_UNAVAILABLE"))
            client.assert_not_called()

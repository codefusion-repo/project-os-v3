import base64
import socket
import threading
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.visual import MAX_IMAGE, PNG, VisualChannel, serve_visual


class ChannelTests(unittest.TestCase):
    def setUp(self):
        server, self.producer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(server.close)
        self.addCleanup(self.producer.close)
        server.settimeout(0.2)
        self.channel = VisualChannel(server, "consent", 500)
        self.authorize = Mock()

    def read(self, gesture=None, samples=1):
        return self.channel.exchange("consent", gesture, samples, self.authorize)

    def test_fresh_burst_consumes_previous_and_refuses_expired_or_replayed_input(self):
        for i in range(4):
            self.producer.send(PNG + bytes([i]))
        first = self.read()
        latest = self.read(samples=2)
        self.assertEqual([base64.b64decode(frame["png_base64"]) for frame in latest["frames"]],
                         [PNG + b"\x01", PNG + b"\x02"])
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.read({"frame_id": first["frame_id"]})
        action = {"frame_id": latest["frame_id"]}
        feedback = self.read(action)
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.read(action)
        with patch("time.monotonic_ns", return_value=self.channel.deadline):
            with self.assertRaisesRegex(ValueError, "STALE"):
                self.read({"frame_id": feedback["frame_id"]})

    def test_slow_feedback_does_not_report_a_rejected_gesture(self):
        applied = []
        clock = Mock()
        clock.monotonic_ns.return_value = 0

        def capture():
            if applied:
                clock.monotonic_ns.return_value = 180_000_000
            return PNG

        self.channel.ttl_ms = 100
        with (patch("project_os_bridge.visual.time", clock),
              patch.dict("os.environ", PROJECT_OS_VISUAL_FD=str(self.producer.detach()))):
            producer = threading.Thread(target=serve_visual, args=(capture, applied.append, lambda: True))
            producer.start()
            try:
                action = {"frame_id": self.read()["frame_id"], "start": {"x": 100, "y": 200}}
                with self.assertRaisesRegex(ValueError, "VISUAL_STALE_FRAME"):
                    self.read(dict(action, frame_id="invalid"))
                self.assertEqual(applied, [])
                with self.assertRaisesRegex(ValueError, "VISUAL_UNCONFIRMED"):
                    self.read(action)
                with self.assertRaisesRegex(ValueError, "VISUAL_STALE_FRAME"):
                    self.read(action)
                self.assertEqual(applied, [action])
            finally:
                self.channel.connection.close()
                producer.join(1)
            self.assertFalse(producer.is_alive())

    def test_wrong_session_busy_and_revoked_do_not_send(self):
        with self.assertRaises(PermissionError):
            self.channel.exchange("other", None, 1, self.authorize)
        with self.channel.lock, self.assertRaisesRegex(ValueError, "BUSY"):
            self.read()
        self.authorize.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.read()
        self.producer.setblocking(False)
        with self.assertRaises(BlockingIOError):
            self.producer.recv(1)

    def test_oversized_reply_closes_connection(self):
        self.producer.send(PNG + bytes(MAX_IMAGE))
        with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
            self.read()
        self.assertEqual(self.channel.connection.fileno(), -1)

    def test_no_late_response_after_timeout(self):
        self.channel.connection.settimeout(0.01)
        with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
            self.read()
        self.assertEqual(self.channel.connection.fileno(), -1)

    def test_focus_loss_during_capture_withholds_frame(self):
        active = Mock(side_effect=[True, True, False])
        apply = Mock()
        with patch.dict("os.environ", PROJECT_OS_VISUAL_FD=str(self.producer.detach())):
            thread = threading.Thread(target=serve_visual, args=(lambda: PNG, apply, active))
            thread.start()
            with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
                self.read()
            thread.join(1)
        self.assertFalse(thread.is_alive())
        apply.assert_not_called()

import base64
import socket
import threading
import time
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.game_clock import GameClock
from project_os_bridge.visual import CLOCK, MAX_IMAGE, PNG, FrameStream, LatestFrame, VisualChannel, serve_visual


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

    def test_clocked_input_and_step_belong_to_one_frame(self):
        events = []
        clock = GameClock(lambda: events.append("tick"), paused=True)
        with patch.dict("os.environ", PROJECT_OS_VISUAL_FD=str(self.producer.detach())):
            thread = threading.Thread(target=serve_visual, args=(
                lambda: PNG + bytes([clock.tick]), lambda g: events.append("tap"), lambda: True),
                kwargs={"clock": clock})
            thread.start()
            try:
                start = self.read()
                ref = start["frame_id"]
                step = {"frame_id": ref, "action": "step", "ticks": 2}
                tap = {"frame_id": ref, "start": {"x": 1, "y": 1}}
                with self.assertRaisesRegex(ValueError, "STALE"):
                    self.channel.exchange("consent", tap, 1, self.authorize,
                                          playback=dict(step, frame_id="wrong"))
                with self.assertRaisesRegex(ValueError, "INVALID_PLAYBACK"):
                    self.channel.exchange("consent", tap, 1, self.authorize,
                                          playback=dict(step, action="resume", ticks=1))
                reply = self.channel.exchange("consent", tap, 2, self.authorize,
                                              playback=step, interval_ms=0)
                self.assertEqual(events, ["tap", "tick", "tick"])
                for frame in reply["frames"]:
                    self.assertEqual(frame["clock"], {"tick": 2, "mode": "paused", "hz": 60})
                    self.assertEqual(base64.b64decode(frame["png_base64"]), PNG + b"\x02")
                with self.assertRaisesRegex(ValueError, "STALE"):
                    self.channel.exchange("consent", None, 1, self.authorize, playback=step)
                self.assertEqual(clock.tick, 2)
            finally:
                self.channel.connection.close()
                thread.join(1)
            self.assertFalse(thread.is_alive())

    def test_legacy_producer_never_receives_a_clock_command(self):
        self.producer.send(PNG)
        reply = self.read()
        self.producer.recv(1024)
        self.assertNotIn("clock", reply["frames"][0])
        with self.assertRaisesRegex(ValueError, "PLAYBACK_UNAVAILABLE"):
            self.channel.exchange("consent", None, 1, self.authorize,
                                  playback={"frame_id": reply["frame_id"], "action": "pause", "ticks": 1})
        self.producer.setblocking(False)
        with self.assertRaises(BlockingIOError):
            self.producer.recv(1)

    def test_invalid_clock_header_closes_stream(self):
        self.producer.send(CLOCK.pack(b"CLK1", 100, 30, 99) + PNG)
        with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
            self.read()
        self.assertEqual(self.channel.connection.fileno(), -1)

    def test_stream_returns_new_render_after_gesture(self):
        feed = LatestFrame()
        moved = threading.Event()
        stopped = threading.Event()

        def render():
            while not stopped.wait(0.005):
                stamp = time.monotonic_ns()
                feed.publish(stamp, PNG + (b"moved" if moved.is_set() else b"start"))

        source = threading.Thread(target=render)
        source.start()
        with patch.dict("os.environ", PROJECT_OS_VISUAL_FD=str(self.producer.detach())):
            producer = threading.Thread(target=serve_visual,
                                        args=(feed.capture, lambda gesture: moved.set(), lambda: True))
            producer.start()
            try:
                reply = self.read()
                self.assertEqual(base64.b64decode(reply["frames"][0]["png_base64"]), PNG + b"start")
                action = {"frame_id": reply["frame_id"], "start": {"x": 100, "y": 200}}
                reply = self.channel.exchange("consent", action, 3, self.authorize, interval_ms=0)
                for frame in reply["frames"]:
                    self.assertEqual(base64.b64decode(frame["png_base64"]), PNG + b"moved")
            finally:
                stopped.set()
                self.channel.connection.close()
                source.join(1)
                producer.join(1)
            self.assertFalse(source.is_alive() or producer.is_alive())

    def test_pacing_charges_capture_time_and_can_be_disabled(self):
        with patch("project_os_bridge.visual.time") as timer:
            timer.monotonic_ns.return_value = 120_000_000
            self.channel._pace({"sample_ms": 0}, 0)
            self.channel._pace({"sample_ms": 0, "clock": {}}, None)
            timer.sleep.assert_not_called()
            self.channel._pace({"sample_ms": 0}, 150)
            timer.sleep.assert_called_once_with(0.03)


class GameTests(unittest.TestCase):
    def test_paused_wall_time_does_not_leak_into_slow_or_normal_play(self):
        active = lambda: True
        with patch("project_os_bridge.game_clock.time.monotonic_ns", return_value=0) as now:
            clock = GameClock(Mock(), hz=20)
            now.return_value = 100_000_000
            clock.sync(active)
            self.assertEqual(clock.tick, 2)
            clock.control({"action": "pause"}, active)
            now.return_value += 10**10
            clock.sync(active)
            self.assertEqual(clock.tick, 2)
            clock.control({"action": "slow"}, active)
            now.return_value += 200_000_000
            clock.sync(active)
            self.assertEqual(clock.tick, 3)
            clock.control({"action": "resume"}, active)
            now.return_value += 200_000_000
            clock.sync(active)
            self.assertEqual(clock.tick, 7)

    def test_loss_of_focus_stops_remaining_steps(self):
        clock = GameClock(Mock(), paused=True)
        self.assertFalse(clock.control({"action": "step", "ticks": 5}, Mock(side_effect=[True, False])))
        self.assertEqual(clock.tick, 1)

    def test_stream_keeps_order_bounds_backlog_and_drops_inflight_pre_gesture(self):
        moved = []
        feed = FrameStream(moved.append, max_age_ms=500)
        with patch("project_os_bridge.visual.time.monotonic_ns", return_value=100) as now:
            for stamp in range(1, 7):
                feed.publish(stamp, PNG + bytes([stamp]))
            self.assertEqual(feed.capture(), PNG + bytes([3]))
            self.assertEqual(feed.capture(), PNG + bytes([4]))
            feed.apply("gesture")
            feed.publish(99, PNG + b"late")
            now.return_value = 101
            feed.publish(101, PNG + b"feedback")
            self.assertEqual(feed.capture(), PNG + b"feedback")
            now.return_value = 600_000_000
            with self.assertRaises(TimeoutError):
                feed.apply("stale")
            self.assertEqual(moved, ["gesture"])

    def test_stream_rejects_stalled_source(self):
        feed = FrameStream(lambda _: None, max_age_ms=5)
        with patch("project_os_bridge.visual.time.monotonic_ns", return_value=10_000_000):
            feed.publish(1, PNG)
            with self.assertRaises(TimeoutError):
                feed.capture()

    def test_live_feed_drops_pre_input_frames_and_keeps_latest_only(self):
        feed = LatestFrame()
        old = time.monotonic_ns()
        feed.publish(old, PNG + b"before")
        results = []
        reader = threading.Thread(target=lambda: results.append(feed.capture()))
        reader.start()
        with feed._ready:
            self.assertTrue(feed._ready.wait_for(lambda: feed._since is not None, 0.5))
            feed.publish(old, PNG + b"in flight")
            feed.publish(time.monotonic_ns(), PNG + b"one")
            feed.publish(time.monotonic_ns(), PNG + b"latest")
        reader.join(1)
        self.assertEqual(results, [PNG + b"latest"])
        self.assertIsNone(feed._image)

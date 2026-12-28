import time
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.flutter import FlameClock, serve_flutter
from project_os_bridge.visual import _apply


class FlutterTests(unittest.TestCase):
    def test_combined_gesture_requires_a_valid_step_before_touch(self):
        events = []

        def send(action, ticks):
            events.append(action)
            return "paused:1" if action == "step" else "paused:0"

        clock = FlameClock(send)
        request = {"gesture": {"start": {"x": 500, "y": 500}},
                   "deadline_ns": time.monotonic_ns() + 1_000_000_000,
                   "playback": {"action": "step", "ticks": 1}}

        def attempt():
            return _apply(request, lambda _: events.append("tap"), lambda: True, clock)

        self.assertFalse(attempt())
        self.assertEqual(events, [])
        self.assertTrue(clock.control({"action": "pause", "ticks": 1}, lambda: True))
        request["playback"]["ticks"] = 61
        self.assertFalse(attempt())
        self.assertEqual(events, ["pause"])
        request["playback"]["ticks"] = 1
        self.assertTrue(attempt())
        self.assertEqual(events, ["pause", "tap", "step"])

    @patch("project_os_bridge.flutter.serve_visual")
    def test_plain_app_does_not_install_a_clock(self, visual):
        capture, tap, active = Mock(), Mock(), Mock()
        serve_flutter(capture, tap, active)
        visual.assert_called_once_with(capture, tap, active, actions=None)

    def test_no_authority_or_external_pause(self):
        send = Mock(return_value="external")
        with self.assertRaises(ValueError):
            serve_flutter(Mock(), Mock(), lambda: False, flame=send)
        send.assert_not_called()
        with self.assertRaises(ValueError):
            serve_flutter(Mock(), Mock(), lambda: True, flame=send)
        send.assert_called_once_with("bind", 1)

    def test_only_confirmed_steps_change_the_clock(self):
        send = Mock(side_effect=["paused:0", "paused:12", "paused:13", "stale"])
        clock = FlameClock(send)
        other = FlameClock(send)
        active = Mock(return_value=True)
        step = {"action": "step", "ticks": 12}
        self.assertFalse(clock.control(step, active))
        self.assertTrue(clock.control({"action": "pause", "ticks": 1}, active))
        for invalid in (0, True, 2.5, 61):
            self.assertFalse(clock.control(dict(step, ticks=invalid), active))
        self.assertFalse(clock.control(step, lambda: False))
        self.assertFalse(clock.control({"action": "slow", "ticks": 1}, active))
        self.assertTrue(clock.control(step, active))
        self.assertFalse(clock.control(step, active))
        self.assertEqual((clock.tick, other.tick), (12, 0))
        self.assertFalse(clock.sync(active))

    @patch("project_os_bridge.flutter.serve_visual", side_effect=InterruptedError)
    def test_cancel_releases_only_a_live_session(self, visual):
        for live in (True, False):
            send = Mock(return_value="normal:0")
            with self.assertRaises(InterruptedError):
                serve_flutter(Mock(), Mock(), Mock(side_effect=[True, live]), flame=send)
            self.assertEqual(send.call_count, 2 if live else 1)
            if live:
                send.assert_called_with("close", 1)

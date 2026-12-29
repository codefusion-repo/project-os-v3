"""The same task loop consumes only the most recent model observation."""
import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


class ExploreTests(unittest.TestCase):
    def setUp(self):
        tools = Path(__file__).resolve().parents[2] / "tools"
        with patch.object(sys, "path", [str(tools), *sys.path]):
            import qa_explore
        self.agent = qa_explore
        self.client = self.enterContext(patch.object(qa_explore, "qa_android"))
        self.client.describe.return_value = {"gesture_limit": 2}
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_real_frame_protocol_is_shared_by_usb_and_emulator(self):
        from project_os_bridge.android_input import installed_grant
        from project_os_bridge.android_live import LiveSession, Sample
        from project_os_bridge.android_window import Frame
        from project_os_bridge.authenticated import AndroidQA
        import qa_android

        for target in ({"usb_id": "auto"}, {"emulator": "auto"}):
            spec = AndroidQA.model_validate(dict(target, package="org.example.app",
                                                 actions={"installed": {"action": "explore", "limit": 2}}))
            device = Mock()
            device.capture.return_value = Sample(Frame(3, 10, 20, 101, 201, b""), 2, 2, b"x"*8)
            session = LiveSession(device, installed_grant(spec.model_dump(exclude_none=True)).live)
            with patch.object(qa_android, "_request", side_effect=lambda packet, _: session.exchange(packet)):
                first = qa_android.live_frame()
                self.assertTrue(self.agent.png(first).startswith(b"\x89PNG"))
                with self.assertRaises(ValueError):
                    first.gesture(True, 500)
                next_frame = first.gesture(500, 250)
                self.assertEqual(device.perform.call_args.args[1], (60, 70))
                with self.assertRaises(ValueError):
                    first.gesture(100, 200)
                next_frame.gesture(0, 0, end=(1000, 1000))
                self.assertEqual(device.perform.call_args.args[1], (10, 20, 110, 220, 300))
                self.assertEqual(device.capture.call_count, 3)

    def frame(self, value=0):
        # Use the actual RGB565 format so the session can compare outcomes.
        color = (value % 65536).to_bytes(2, "big")
        return Mock(width=2, height=2, pixels=color * 3 + b"\x00\x01")

    def test_blank_and_incomplete_frames_resume_without_input(self):
        model = self.agent.LocalModel("/unused")
        blank = Mock(width=2, height=1, pixels=bytes(4))
        loading, ready = self.frame(), self.frame()
        ready.gesture.return_value = self.frame(65535)
        self.client.live_frame.side_effect = [blank, loading, ready]
        self.client.describe.return_value = {"gesture_limit": 1}
        predictions = iter(['{"task":"inspect"}', '{"label":"loading"}', '{"label":"Go","x":5,"y":7}'])
        response = Mock(status=200)
        response.read.side_effect = lambda _: json.dumps(
            {"choices": [{"message": {"content": next(predictions)}}]}).encode()
        with patch.object(model, "request") as request, patch.object(model, "getresponse", return_value=response):
            self.assertEqual(self.agent.explore("Explore", model), {"status": "limit", "sent": 1})
        self.assertEqual(request.call_count, 3)
        blank.gesture.assert_not_called()
        loading.gesture.assert_not_called()
        ready.gesture.assert_called_once_with(5, 7, end=None)

    def test_waiting_never_removes_the_observation_bound(self):
        model = Mock()
        model.plan.return_value = "inspect"
        model.decide.return_value = {"wait": True}
        self.client.live_frame.return_value = self.frame()
        self.assertEqual(self.agent.explore("Explore", model)["reason"], "control_not_located")
        self.assertEqual(model.decide.call_count, 5)
        self.client.live_frame.return_value.gesture.assert_not_called()

    def test_invalid_game_predictions_share_the_idle_limit(self):
        model = Mock()
        model.plan.return_value = "play"
        model.game_action.side_effect = ValueError("INVALID_DESCRIPTION")
        self.client.describe.return_value = {"gesture_limit": 15}
        self.client.live_frame.return_value = self.frame()
        result = self.agent.explore("Play", model)
        self.assertEqual(result, {"status": "inconclusive", "reason": "control_not_located", "sent": 0})
        self.assertEqual(model.game_action.call_count, 5)
        self.client.live_frame.return_value.gesture.assert_not_called()

    def test_moving_scene_cannot_bypass_observation_limit(self):
        from itertools import cycle
        model = Mock()
        model.plan.return_value = "inspect"
        model.decide.return_value = {"wait": True}
        first, second = self.frame(), self.frame(65535)
        self.client.live_frame.side_effect = cycle((first, second))
        self.assertEqual(self.agent.explore("Explore", model)["reason"], "observation_limit")
        first.gesture.assert_not_called()
        second.gesture.assert_not_called()

    def test_next_decision_uses_the_returned_frame_without_an_extra_capture(self):
        first = self.frame()
        second = self.frame(65535)
        first.gesture.return_value = second
        second.gesture.return_value = self.frame(655)
        self.client.live_frame.return_value = first
        model = Mock()
        model.plan.return_value = "inspect"
        model.decide.side_effect = [{"label": "Menu", "x": 432, "y": 876},
                                    {"label": "List", "x": 100, "y": 670, "end": [100, 260]}]
        result = self.agent.explore("Inspect the available options", model)
        self.assertEqual(result, {"status": "limit", "sent": 2})
        self.client.live_frame.assert_called_once()
        self.assertIs(model.decide.call_args.args[1], second)
        first.gesture.assert_called_once_with(432, 876, end=None)
        second.gesture.assert_called_once_with(100, 670, end=[100, 260])

    def test_stale_replans_but_uncertain_input_never_replays(self):
        old, current = self.frame(), self.frame()
        old.gesture.side_effect = RuntimeError("VISUAL_STALE_FRAME")
        current.gesture.side_effect = RuntimeError("ANDROID_INPUT_UNCONFIRMED")
        self.client.live_frame.side_effect = [old, current]
        model = Mock()
        model.plan.return_value = "inspect"
        model.decide.side_effect = [{"label": "A", "x": 80, "y": 200},
                                    {"label": "B", "x": 120, "y": 180}]
        with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
            self.agent.explore("Play", model)
        old.gesture.assert_called_once()
        current.gesture.assert_called_once_with(120, 180, end=None)
        self.assertEqual(model.decide.call_count, 2)

    def test_bad_model_coordinates_observe_again_without_input(self):
        model = self.agent.LocalModel("/unused")
        first = self.frame()
        second = self.frame()
        second.gesture.return_value = self.frame(65535)
        self.client.live_frame.side_effect = [first, second]
        self.client.describe.return_value = {"gesture_limit": 1}
        with patch.object(model, "predict", side_effect=[{"task": "inspect"},
                          {"label": "Next", "x": [1, 2], "y": [3]}, {"label": "Next", "x": 7, "y": 9}]):
            self.assertEqual(self.agent.explore("Inspect", model)["sent"], 1)
        first.gesture.assert_not_called()
        second.gesture.assert_called_once_with(7, 9, end=None)

    def test_predictions_are_constrained_to_the_gesture_protocol(self):
        for text in ('{}', '{"stop":"blocked"}', '{"wait":true}'):
            self.assertNotIn("x", self.agent.decision(json.loads(text)))
        for text in ('[]', '{"label":"target","x":1,"y":2}', '{"shell":"ignored"}',
                     '{"label":"menu","x":10,"y":20,"end":[30]}', '{"label":"menu","x":true,"y":150}',
                     '{"label":"target1","x":1005,"y":20}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.agent.decision(json.loads(text))

    def test_failed_gesture_is_never_replayed_on_a_similar_screen(self):
        model = Mock()
        model.plan.return_value = "inspect"
        model.decide.return_value = {"label": "forward", "x": 100, "y": 200}
        self.client.describe.return_value = {"gesture_limit": 5}
        first = self.frame()
        first.gesture.return_value = self.frame(65535)
        first.gesture.return_value.gesture.side_effect = RuntimeError("ANDROID_INPUT_UNCONFIRMED")
        self.client.live_frame.return_value = first
        with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
            self.agent.explore("Navigate", model)
        first.gesture.return_value.gesture.assert_called_once()
        self.client.live_frame.assert_called_once()

    def test_no_model_report_can_self_certify_a_win(self):
        model = Mock()
        model.plan.return_value = "play"
        model.game_action.return_value = {"stop": "win"}
        self.client.live_frame.return_value = self.frame()
        result = self.agent.explore("Play", model)
        self.assertNotEqual(result["status"], "verified")
        self.client.live_frame.return_value.gesture.assert_not_called()

    def test_empty_game_prompts_and_logo_are_ignored(self):
        model = Mock()
        model.plan.return_value = "play"
        model.game_action.side_effect = [{"label": "example.test", "x": 50, "y": 60},
                                         {"wait": True}, {"stop": "unknown"}]
        self.client.live_frame.return_value = self.frame()
        self.assertEqual(self.agent.explore("Play", model)["sent"], 0)
        self.client.live_frame.return_value.gesture.assert_not_called()

    def test_scene_descriptions_and_sensitive_calls_are_not_actions(self):
        for label in ("Run forward", "Score 3", "Tap to buy", "Watch ads", "Click settings"):
            with self.subTest(label=label), patch.object(self.agent, "text_center") as locate:
                self.assertIsNone(self.agent.game_point(None, dict(label=label, x=500, y=300)))
                locate.assert_not_called()

    def test_preflight_reuses_a_verified_visual_cue_locally(self):
        # Two different visible views, then a return to the first control.
        def tile(color):
            frame = self.frame(color)
            frame.width = frame.height = 20
            frame.pixels = (color.to_bytes(2, "big") * 9 + b"\x00\x00" * 2
                            + color.to_bytes(2, "big") * 9) * 20
            return frame
        start, other, again = tile(65535), tile(2016), tile(65535)
        start.gesture.return_value, other.gesture.return_value = other, again
        again.gesture.return_value = tile(2016)
        self.client.live_frame.return_value = start
        self.client.describe.return_value = {"gesture_limit": 3}
        model = Mock()
        model.plan.return_value = "inspect"
        model.decide.side_effect = [dict(label="open", x=500, y=500), dict(label="close", x=490, y=510)]
        result = self.agent.explore("Inspect", model)
        self.assertEqual(result["sent"], 3)
        self.assertEqual(model.decide.call_count, 2)
        again.gesture.assert_called_once_with(500, 500, end=None)

    def test_game_marker_needs_a_new_instruction_even_when_the_scene_returns(self):
        model = Mock()
        model.plan.return_value = "play"
        model.game_action.side_effect = [dict(label="Tap", x=400, y=600), {"wait": True}, {"stop": "unknown"}]
        first, background, repeated = self.frame(65535), self.frame(2016), self.frame(65535)
        self.client.live_frame.side_effect = [first, repeated]
        first.gesture.return_value = background
        with patch.object(self.agent, "nearby_target", return_value=(440, 650)) as marker:
            result = self.agent.explore("Play", model)
        marker.assert_called_once()
        first.gesture.assert_called_once_with(440, 650, end=None)
        repeated.gesture.assert_not_called()
        self.assertEqual(result["sent"], 1)

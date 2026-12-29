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

    def test_blank_and_incomplete_frames_resume_without_input(self):
        model = self.agent.LocalModel("/unused")
        blank = Mock(width=2, height=1, pixels=bytes(4))
        loading = Mock(width=2, height=1, pixels=b"\\0\\0\\0\\1")
        ready = Mock(width=2, height=1, pixels=loading.pixels)
        self.client.live_frame.side_effect = [blank, loading, ready]
        self.client.describe.return_value = {"gesture_limit": 1}

        def reply(prediction):
            return json.dumps({"choices": [{"message": {"content": prediction}}]}).encode()

        response = Mock(status=200)
        response.read.side_effect = [reply('{"label":"loading"}'), reply('{"label":"Go","x":5,"y":7}')]
        with patch.object(model, "request") as request, patch.object(model, "getresponse", return_value=response):
            self.assertEqual(self.agent.explore("Explore", model), {"status": "limit", "sent": 1})
        self.assertEqual(request.call_count, 2)
        blank.gesture.assert_not_called()
        loading.gesture.assert_not_called()
        ready.gesture.assert_called_once_with(5, 7, end=None)

    def test_bad_model_coordinates_do_not_end_the_session_or_replay_the_prediction(self):
        old, ready = Mock(), Mock()
        old.gesture.side_effect = ValueError("ANDROID_COORDINATES")
        self.client.live_frame.side_effect = [old, ready]
        self.client.describe.return_value = {"gesture_limit": 1}
        model = Mock()
        model.decide.side_effect = [{"label": "Next", "x": [1, 2], "y": [3]},
                                    {"label": "Next", "x": 7, "y": 9}]
        self.assertEqual(self.agent.explore("Explore", model), {"status": "limit", "sent": 1})
        ready.gesture.assert_called_once_with(7, 9, end=None)

    def test_waiting_never_removes_the_observation_bound(self):
        model = Mock()
        model.decide.return_value = {"wait": True}
        self.assertEqual(self.agent.explore("Explore", model), {"status": "observation_limit", "sent": 0})
        self.client.live_frame.return_value.gesture.assert_not_called()

    def test_next_decision_uses_the_returned_frame_without_an_extra_capture(self):
        first = self.client.live_frame.return_value
        second = first.gesture.return_value
        model = Mock()
        model.decide.side_effect = [{"label": "Menu", "x": 432, "y": 876},
                                    {"label": "List", "x": 100, "y": 670, "end": [100, 260]}]
        result = self.agent.explore("Inspect the available options", model)
        self.assertEqual(result, {"status": "limit", "sent": 2})
        self.client.live_frame.assert_called_once()
        self.assertIs(model.decide.call_args.args[1], second)
        first.gesture.assert_called_once_with(432, 876, end=None)
        second.gesture.assert_called_once_with(100, 670, end=[100, 260])

    def test_stale_replans_but_uncertain_input_never_replays(self):
        old, current = Mock(), Mock()
        old.gesture.side_effect = RuntimeError("VISUAL_STALE_FRAME")
        current.gesture.side_effect = RuntimeError("ANDROID_INPUT_UNCONFIRMED")
        self.client.live_frame.side_effect = [old, current]
        model = Mock()
        model.decide.side_effect = [{"label": "A", "x": 80, "y": 200},
                                    {"label": "B", "x": 120, "y": 180}]
        with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
            self.agent.explore("Play", model)
        old.gesture.assert_called_once()
        current.gesture.assert_called_once_with(120, 180, end=None)
        self.assertEqual(model.decide.call_count, 2)

    def test_predictions_are_constrained_to_the_gesture_protocol(self):
        for text in ('{}', '{"stop":"blocked"}', '{"wait":true}'):
            self.assertNotIn("x", self.agent.decision(text))
        for text in ('[]', '{"label":"target","x":1,"y":2}', '{"shell":"ignored"}',
                     '{"label":"menu","x":10,"y":20,"end":[30]}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.agent.decision(text)

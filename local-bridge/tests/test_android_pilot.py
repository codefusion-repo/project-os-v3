"""The generator sees observations. Its result cannot run code or certify outcomes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np


class PilotTests(unittest.TestCase):
    def setUp(self):
        tools = Path(__file__).resolve().parents[2] / "tools"
        with patch.object(sys, "path", [str(tools), *sys.path]):
            import qa_generate
            import qa_pilot
            import qa_study
        self.generator = qa_generate
        self.policy = qa_pilot
        self.study = qa_study
        self.base = np.zeros((20, 40, 3), dtype=np.int16)
        self.current = self.base.copy()
        self.current[8:12, 28:32, 1] = 224

    def pilot(self, program, **options):
        return self.policy.Pilot(program, [self.base], **options)

    def test_action_follows_observation_not_coordinates_or_name(self):
        color = "0,0,1000,1000,0,200,0,10,255,10"
        rule = self.pilot(f"""if change(0,0,1000,1000) > 0 and frac({color}) > 0.01:
    return tap(cx({color}), cy({color}))
return wait()""")
        self.assertEqual(rule.decide(self.current, self.base), ("tap", (750, 500)))
        self.assertEqual(rule.decide(self.current[:, ::-1], self.base), ("tap", (250, 500)))
        self.assertEqual(rule.decide(self.base), ("wait", ()))

    def test_one_policy_adapts_to_task_and_previous_input(self):
        program = """if n >= target:
    return stop()
if age < 1 or diff(0,0,0,1000,1000) <= 0:
    return wait()
return swipe(100, 500, 850 - variant * 90, 500, 180)"""
        p = self.pilot(program, variant=2, target=4)
        self.assertEqual(p.decide(self.current), ("swipe", (100, 500, 670, 500, 180)))
        self.assertEqual(p.decide(self.current, age=.4), ("wait", ()))
        self.assertEqual(p.decide(self.current, n=4), ("stop", ()))

    def test_invalid_programs_fail_without_running_model_code(self):
        for text in ("import os", "while True: pass", "return tap(9999, 4)",
                     "return tap(1/0, 4)", "return tap(foo(), 0)", "return eval('0')",
                     "return tap(1e99, 1)", "return tap(x.real, 1)", "return tap(n[0], 2)",
                     "return tap(diff(1,0,0,10,10), 0)", "return tap(0, [1]*6)",
                     "return swipe(0,0,4,5,2)", "a = 3", "return stop()" * 1000):
            with self.subTest(text=text[:32]), self.assertRaises(self.policy.InvalidPolicy):
                self.pilot(text).decide(self.current)

    def test_invalid_reference_size_fails_before_first_action(self):
        with self.assertRaises(self.policy.InvalidPolicy):
            self.pilot("return tap(1,2)").decide(self.current[1:])

    def test_failed_input_is_never_replayed(self):
        frame = Mock(width=40, height=20, pixels=bytes(1600))
        frame.gesture.side_effect = RuntimeError("ANDROID_INPUT_UNCONFIRMED")
        with tempfile.TemporaryDirectory() as root, patch.object(self.study.qa_android, "live_frame", return_value=frame), \
             patch.object(self.study.qa_android, "describe", return_value={"gesture_limit": 2}):
            with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
                self.study.play(self.pilot("return tap(500,500)"), Path(root) / "test")
            frame.gesture.assert_called_once_with(500, 500, end=None)

    def test_effect_survives_waiting_for_an_animation(self):
        p = self.pilot("""if effect(0,0,1000,1000) > 0 and change(0,0,1000,1000) == 0:
    return tap(500, 400)
return wait()""")
        self.assertEqual(p.decide(self.current, self.base, effect=self.base), ("wait", ()))
        self.assertEqual(p.decide(self.current, self.current, effect=self.base), ("tap", (500, 400)))

    def test_native_response_rejects_tool_activity(self):
        event = {"type": "item.completed", "item": {"type": "command_execution"}}
        response = Mock(returncode=0, stdout=json.dumps(event))
        with patch.object(self.generator.subprocess, "run", return_value=response) as run:
            with self.assertRaisesRegex(RuntimeError, "UNEXPECTED_TOOL_USE"):
                self.generator.request([], "test", "model", "low")
        command = run.call_args.args[0]
        for setting in ("read-only", "--ephemeral", "--ignore-user-config",
                        "features.shell_tool=false", "features.view_image=false", "mcp_servers={}"):
            self.assertIn(setting, command)

    def test_generate_play_and_replay_do_not_trust_success_or_paths(self):
        result = dict(program="if n == 0:\n    return tap(320,600)\nreturn stop()",
                      references=["external"], series="..", hypothesis="current view",
                      prediction="new view", limitations="one step", success=True)
        frame = Mock(width=40, height=20, pixels=bytes(1600))
        frame.gesture.return_value = Mock(width=40, height=20, pixels=bytes([255])*1600)
        with tempfile.TemporaryDirectory() as root, patch.object(self.generator, "request", return_value=result), \
             patch.object(self.study.qa_android, "live_frame", return_value=frame), \
             patch.object(self.study.qa_android, "describe", return_value={"gesture_limit": 2}):
            folder = Path(root)
            self.study.save_frame(folder, "reference", frame)
            data = self.generator.generate(folder, ["reference"], "Explore", {}, model="test")
            self.assertEqual(data["references"], ["reference"])
            self.assertNotIn("success", data)
            pilot = self.study.pilot_from(data, folder)
            run = self.study.play(pilot, folder / "out")
            self.assertEqual(run["status"], "stopped")
            trace = self.study.replay(pilot, folder / "out")
            self.assertEqual(trace["step000"]["predicted"], ["tap", 320, 600])
            self.assertEqual(trace["step001"]["predicted"], ["stop"])
            frame.gesture.assert_called_once_with(320, 600, end=None)
            with self.assertRaises(ValueError):
                self.generator.generate(folder, ["../outside"], "Test", {}, model="test")
            with self.assertRaises(ValueError):
                self.study.pilot_from(dict(data, references=["../outside"]), folder)

    def test_compaction_preserves_reference_meaning(self):
        original = dict(references=["x", "y", "z"],
                        program="if diff(2,0,0,1000,1000)>diff(0,0,0,1000,1000):\n    return wait()\nreturn stop()")
        reduced = self.generator.compact(original)
        self.assertEqual(reduced["references"], ["z", "x"])
        frames = {"x": self.base, "y": self.current, "z": self.current}

        def evaluate(data):
            policy = self.policy.Pilot(data["program"], [frames[name] for name in data["references"]])
            return [policy.decide(image) for image in (self.base, self.current)]

        self.assertEqual(evaluate(reduced), evaluate(original))

    def test_new_entry_allows_changed_background_but_never_repeats(self):
        initial = dict(references=["other"], program="return stop()", series=".")
        learned = self.study.add_entry(initial, "new", (200, 200))
        policy = self.policy.Pilot(learned["program"], [self.current, self.base])
        changed = self.base.copy()
        changed[-2:] = 200
        self.assertEqual(policy.decide(changed), ("tap", (200, 200)))
        self.assertEqual(policy.decide(changed, n=1, age=0.4), ("wait", ()))
        changed[2:7, 4:11] = 255
        self.assertEqual(policy.decide(changed), ("stop", ()))
        self.assertEqual(initial["references"], ["other"])

    def test_local_route_compiles_only_after_navigation_proof(self):
        import qa_explore

        def demonstration(goal, model, session_type):
            session_type(2).send((500, 500))
            return {"status": "verified"}

        frame = Mock(width=40, height=20, pixels=bytes(1600))
        frame.gesture.return_value = Mock(width=40, height=20, pixels=bytes([255])*1600)
        with tempfile.TemporaryDirectory() as root, patch.object(self.study.qa_android, "live_frame", return_value=frame), \
             patch.object(qa_explore, "explore", side_effect=demonstration) as explore:
            record = self.study.learn_route(Path(root) / "tour", "Navigate", Mock())
            pilot = self.study.pilot_from(record, Path(root))
            self.assertEqual(pilot.decide(self.base), ("tap", (500, 500)))
            self.assertEqual(pilot.decide(self.current, n=1, age=0.6), ("wait", ()))
            self.assertEqual(pilot.decide(self.base, n=1, age=0.9), ("stop", ()))
            self.assertEqual(pilot.decide(self.current, n=1, age=2.1), ("stop", ()))
            explore.side_effect = None
            explore.return_value = {"status": "partial"}
            with self.assertRaises(self.study.Inconclusive):
                self.study.learn_route(Path(root) / "partial", "Navigate", Mock())

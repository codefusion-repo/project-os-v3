"""Offline contract tests. No provider, credentials, or network required."""
import json
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import smoke_delegation as probe


class Delegation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name)
        self.agy = [
            {"event": "init", "init": {"model": "gemini-test-medium", "cwd": folder.name,
                                       "permission_mode": "request-review"}},
            {"event": "step_update", "step_update": {"state": "DONE", "tool_name": "read_file",
                                                     "tool_info": {"parameters": {"path": "sample.txt"}}}},
            {"event": "result", "result": {"status": "SUCCESS", "response": "931"}},
        ]
        self.claude = [
            {"type": "system", "subtype": "init", "model": "claude-test", "cwd": folder.name,
             "permissionMode": "dontAsk"},
            {"type": "assistant", "message": {"model": "claude-test", "content": [
                {"type": "tool_use", "id": "read", "name": "Read", "input": {"file_path": "sample.txt"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "read"}]}},
            {"type": "result", "subtype": "success", "is_error": False, "result": "931"},
        ]

    def test_read_observed_in_each_protocol(self):
        self.assertEqual(probe.check_claude_events(self.claude, "claude-test", self.cwd), "931")
        self.assertEqual(probe.check_agy_events(self.agy, "gemini-test-medium", self.cwd), "931")

    def test_claude_success_subtype_is_insufficient(self):
        for failure in ({"is_error": True}, {"permission_denials": [{"tool_name": "Read"}]}):
            events = self.claude[:-1] + [self.claude[-1] | failure]
            with self.subTest(failure=failure), self.assertRaises(probe.ProbeError):
                probe.check_claude_events(events, "claude-test", self.cwd)

    def test_claude_model_switch_or_tool_error(self):
        self.claude[2]["message"]["content"][0]["is_error"] = True
        with self.assertRaises(probe.ProbeError):
            probe.check_claude_events(self.claude, "claude-test", self.cwd)
        del self.claude[2]["message"]["content"][0]["is_error"]
        self.claude[1]["message"]["model"] = "other"
        with self.assertRaises(probe.ProbeError):
            probe.check_claude_events(self.claude, "claude-test", self.cwd)

    def test_agy_requires_correct_read_model_and_completion(self):
        for events in (self.agy[:-1], self.agy[::2], self.agy + self.agy):
            with self.subTest(events=events), self.assertRaises(probe.ProbeError):
                probe.check_agy_events(events, "gemini-test-medium", self.cwd)
        with self.assertRaises(probe.ProbeError):
            probe.check_agy_events(self.agy, "other", self.cwd)
        self.agy[1]["step_update"]["tool_info"]["parameters"]["path"] = "other-sample.txt"
        with self.assertRaises(probe.ProbeError):
            probe.check_agy_events(self.agy, "gemini-test-medium", self.cwd)

    @patch.object(probe, "run")
    def test_session_failure_stops_before_inference(self, run):
        run.return_value = CompletedProcess([], 1)
        for agent in ("claude", "agy"):
            with self.assertRaisesRegex(probe.ProbeError, "Sesión"):
                probe.smoke(agent, "unused", "medium", self.cwd)
        self.assertEqual([call.args[0][0] for call in run.call_args_list], ["claude", "agy"])

    @patch.object(probe, "run")
    def test_exhausted_quota_stops_before_inference(self, run):
        group = {"name": "Gemini Models", "buckets": [{"remaining_fraction": 1}, {"remaining_fraction": 0}]}
        usage = {"status": "SUCCESS", "command": {"data": {"groups": [group]}}}
        run.side_effect = [CompletedProcess([], 0), CompletedProcess([], 0, json.dumps(usage))]
        with self.assertRaisesRegex(probe.ProbeError, "cuota"):
            probe.smoke("agy", "gemini-test-medium", "medium", self.cwd)
        self.assertEqual(run.call_count, 2)

    @patch.object(probe, "agy_command", return_value=["agy"])
    @patch.object(probe, "run")
    def test_agy_soft_denial_even_with_correct_answer(self, run, command):
        output = "\n".join(map(json.dumps, self.agy))
        run.side_effect = [CompletedProcess([], 0), CompletedProcess([], 0, output, "permission denied")]
        with patch.object(probe.random, "sample", return_value=[359, 572]):
            with self.assertRaisesRegex(probe.ProbeError, "stderr"):
                probe.smoke("agy", "gemini-test-medium", "medium", self.cwd)

    def test_claude_call_without_a_result_is_not_a_read(self):
        self.claude.pop(2)
        with self.assertRaisesRegex(probe.ProbeError, "confirmó"):
            probe.check_claude_events(self.claude, "claude-test", self.cwd)

    @patch.object(probe, "run")
    def test_agy_simulated_turn_never_enables_autonomous_access(self, run):
        group = {"name": "Gemini Models", "buckets": [{"remaining_fraction": 0.5}]}
        usage = {"status": "SUCCESS", "command": {"data": {"groups": [group]}}}
        effort = {"status": "SUCCESS", "num_turns": 0, "command": {"data": {"current": "medium"}}}
        output = "\n".join(map(json.dumps, self.agy))
        run.side_effect = [CompletedProcess([], 0, data, "") for data in
                           ("", json.dumps(usage), json.dumps(effort), output)]
        with patch.object(probe.random, "sample", return_value=[359, 572]), patch("builtins.print"):
            probe.smoke("agy", "gemini-test-medium", "medium", self.cwd)
        argv = run.call_args.args[0]
        self.assertNotIn("--dangerously-skip-permissions", argv)
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertTrue({"command(*)", "write_file(*)", "mcp(*)"} <= set(settings["permissions"]["deny"]))

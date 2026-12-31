"""Native agent contracts. No installed CLI, user profile or model quota required."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_administration import selector, setup, tui


REVISION = "a" * 40
BASE = "b" * 40
PROJECT = {"project": "Demo", "active": True, "revision": 2, "repositories": ["demo/app"]}
TASK = {"objective": "Leer A", "constraints": "Solo lectura", "criteria": "Dar la suma", "evidence": "B=273"}


class Agents(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.ui = Mock()
        self.admin = tui.Administration(selector, setup, ui=self.ui)
        self.admin.project_candidates = Mock(return_value=({}, False))
        self.agents = self.admin.agents
        self.enterContext(patch.object(self.admin.local, "managed_revision", return_value=REVISION))
        self.document = self.enterContext(patch.object(self.admin.local, "git_document", return_value="Adapter"))
        self.enterContext(patch.object(tui.shutil, "which", return_value="/bin/test"))
        self.probe = self.enterContext(patch.object(setup, "probe", return_value=(0, '{"loggedIn":true}')))
        self.launch = self.enterContext(patch.object(setup, "execute", return_value=0))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": "/bin", "OPENAI_API_KEY": "dummy",
                                                "PROJECT_OS_JOB_EVIDENCE": "test", "LUCHTAR_MEMORY_BINDING": "demo"},
                                     clear=True))

    def grant(self, tool="claude"):
        self.agents.save_grants(setup, tool, {}, {"Demo": self.agents.project_scope(PROJECT)})

    def test_registered_checkout_and_native_approvals(self):
        folder = self.home / "project with spaces"
        folder.mkdir()
        self.admin.project_candidates.return_value = ({"demo/app": folder}, False)
        self.ui.menu.return_value = "demo/app"
        for name in setup.TERMINAL_AGENTS:
            with self.subTest(name=name):
                self.admin.open_agent(name)
                args, kwargs = self.launch.call_args
                command = args[0]
                self.assertEqual(command[0], setup.NATIVE[name]["tool"])
                self.assertIn(REVISION, command[-1])
                self.assertIn("Adapter", command[-1])
                self.assertIn("luchtar --methodology", command[-1])
                self.assertEqual(kwargs["cwd"], folder)
                self.assertEqual(kwargs["env"], {"HOME": str(self.home), "PATH": "/bin"})
                if name == "Claude Code":
                    self.assertIn("default", command)
                    self.assertIn("--append-system-prompt", command)
                else:
                    self.assertIn("-i", command)
                    settings = json.loads(command[command.index("--settings") + 1])
                    self.assertEqual(settings["toolPermission"], "request-review")
                    self.assertFalse(settings["allowNonWorkspaceAccess"])
                self.assertFalse(self.agents.grants(setup, command[0]))
                self.assertFalse(list(folder.iterdir()))

    def test_main_menu_returns_after_interrupt_or_failure(self):
        self.ui.menu.side_effect = ["claude", "start", "agy", "manual", "exit"]
        self.ui.entry.return_value = str(self.home / "MiProyecto")
        self.launch.side_effect = [KeyboardInterrupt, 1]
        with patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1"}), \
                patch.object(setup, "use_service_environment"), patch.object(setup, "activate_native_paths"):
            self.assertEqual(self.admin.run(), 0)
        self.assertEqual([c.args[0][0] for c in self.launch.call_args_list], ["claude", "agy"])
        self.assertIn("error", str(self.ui.show.call_args))
        self.assertEqual(self.ui.menu.call_args.kwargs["focus"], "agy")

    def test_cancel_unverified_adapter_and_missing_session_stop_before_launch(self):
        self.ui.menu.side_effect = [None, "start", "start", "start"]
        self.admin.open_agent("Claude Code")
        self.document.assert_not_called()
        self.document.side_effect = [ValueError(), "Adapter", "Adapter"]
        self.admin.open_agent("Claude Code")
        self.probe.side_effect = [(0, '{"loggedIn":false}'), (1, "Account information")]
        self.admin.open_agent("Claude Code")
        self.admin.open_agent("Antigravity CLI")
        self.launch.assert_not_called()
        self.assertNotIn("Account information", str(self.ui.show.call_args_list))

    def test_install_needs_operator_confirmation(self):
        self.ui.confirm.return_value = False
        with patch.object(setup, "ubuntu", return_value=True), patch.object(setup.platform, "release", return_value="microsoft-WSL2"), \
                patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1"}), patch.object(os, "getuid", return_value=1000), \
                patch.object(os, "geteuid", return_value=1000), patch.object(setup.subprocess, "run") as run:
            for name in setup.TERMINAL_AGENTS:
                provider = setup.NATIVE[name]
                self.assertFalse(setup.install_agent(name, provider, self.ui))
                self.assertIn(provider["installer"], str(self.ui.confirm.call_args))
            run.assert_not_called()

    def test_ui_permission_is_per_project_and_per_agent(self):
        self.admin.query = Mock(return_value={"projects": [PROJECT]})
        self.ui.menu.side_effect = ["delegate", 0, [], "back"] * 2 + ["delegate", 0, "back"]
        self.ui.confirm.side_effect = [False, True, True]
        with patch.object(setup, "binary_version", return_value="1.2.3"):
            self.admin.agent_settings("Claude Code")
            self.assertFalse(self.agents.grants(setup, "claude"))
            self.admin.agent_settings("Claude Code")
            self.assertFalse(self.agents.grants(setup, "agy"))
            self.assertEqual(self.agents.grants(setup, "claude"), {"Demo": self.agents.project_scope(PROJECT)})
            self.assertEqual(self.agents.permission_path("claude").stat().st_mode & 0o777, 0o600)
            self.admin.agent_settings("Claude Code")
            self.assertFalse(self.agents.grants(setup, "claude"))

    def test_operator_can_select_checks_or_cancel_without_saving(self):
        self.admin.query = Mock(return_value={"projects": [PROJECT]})
        self.ui.menu.side_effect = ["delegate", 0, None, "back", "delegate", 0, ["git-diff"], "back"]
        self.ui.confirm.return_value = True
        with patch.object(setup, "binary_version", return_value="1.2.3"):
            self.admin.agent_settings("Claude Code")
            self.assertFalse(self.agents.grants(setup, "claude"))
            self.admin.agent_settings("Claude Code")
        self.assertEqual(self.agents.grants(setup, "claude")["Demo"]["checks"], ["git-diff"])
        self.assertFalse(self.agents.grants(setup, "agy"))

    def test_session_changes_refuse_busy_jobs_and_revoke_on_logout(self):
        self.grant()
        self.admin.status = Mock(side_effect=[{"active_jobs": 1}, {"jobs_unverified": True}, {}])
        for _ in range(2):
            self.admin.change_agent_session("Claude Code", "logout")
            self.launch.assert_not_called()
            self.assertTrue(self.agents.grants(setup, "claude"))
        self.admin.change_agent_session("Claude Code", "logout")
        self.launch.assert_called_once_with(["claude", "auth", "logout"], cwd=self.home)
        self.assertFalse(self.agents.grants(setup, "claude"))

    def test_session_reuse_update_and_login(self):
        self.admin.status = Mock(return_value={})
        self.admin.change_agent_session("Claude Code", "login")
        self.launch.assert_not_called()
        self.probe.return_value = (1, "")
        self.admin.change_agent_session("Antigravity CLI", "login")
        self.launch.assert_called_once_with(["agy", "login", "--no-browser"], cwd=self.home)
        self.admin.change_agent_session("Claude Code", "update")
        self.assertEqual(self.launch.call_args.args[0], ["claude", "update"])

    def test_symlink_never_grants_access(self):
        self.grant()
        self.agents.permission_path("agy").symlink_to(self.agents.permission_path("claude"))
        with self.assertRaises(PermissionError):
            self.agents.grants(setup, "agy")

    def checkout(self):
        local = Mock()
        local.installation_resource.return_value = False
        local.git_root.return_value = Path.cwd()
        local.git.return_value.stdout = BASE.encode()
        local.github_origin.return_value = "demo/app"
        local.git_document.return_value = "Adapter"
        return local

    def invoke(self, tool="claude", model="claude-test", task=TASK, local=None, check=None):
        args = [tool, "--revision", REVISION, "--base", BASE, "--model", model, "--effort", "medium"]
        if check:
            args += ["--check", check]
        self.out, self.err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(task))), contextlib.redirect_stdout(self.out), \
                contextlib.redirect_stderr(self.err):
            return self.agents.delegate(args, setup, local or self.checkout(), self.admin.root, REVISION)

    def simulate(self, events, code=0):
        process = Mock(stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(e) + "\n" for e in events)))
        process.wait.return_value = code
        process.poll.return_value = code
        popen = self.enterContext(patch.object(self.agents.subprocess, "Popen"))
        popen.return_value.__enter__.return_value = process
        process.stdin.close = Mock()
        return popen, process

    def test_claude_job_uses_stdin_and_checks_result(self):
        self.grant()
        self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, '{"loggedIn":true}')]
        init = {"type": "system", "subtype": "init", "cwd": str(Path.cwd()), "model": "claude-test",
                "permissionMode": "acceptEdits"}
        result = {"type": "result", "subtype": "success", "is_error": False, "result": "914"}
        popen, process = self.simulate([init, {"type": "assistant", "message": {"model": "claude-test"}}, result])
        self.assertEqual(self.invoke(), 0, self.err.getvalue())
        command = popen.call_args.args[0]
        self.assertEqual(command[0], "claude")
        self.assertNotIn(TASK["objective"], str(command))
        self.assertNotIn("OPENAI_API_KEY", popen.call_args.kwargs["env"])
        message = json.loads(process.stdin.getvalue())["message"]["content"]
        for field in ["Adapter", BASE, REVISION, *TASK.values()]:
            self.assertIn(field, message)
        output = [json.loads(line) for line in self.out.getvalue().splitlines()]
        self.assertEqual(output[-1], {"result": "914"})
        self.assertIsNone(output[1]["observed_effort"])

    def test_old_grant_never_enables_scripts_and_failed_check_blocks_success(self):
        self.grant()
        scope = self.agents.project_scope(PROJECT)
        self.probe.return_value = (0, json.dumps(PROJECT))
        with patch.object(self.agents, "run_agent", return_value="PRIVATE") as native, \
                patch.object(self.agents.subprocess, "run") as run:
            self.assertEqual(self.invoke(check="python-tests"), 1)
            native.assert_not_called()
            run.assert_not_called()
            self.agents.save_grants(setup, "claude", {"Demo": scope},
                                    {"Demo": {**scope, "checks": ["python-tests"]}})
            for code in (1, 0):
                run.return_value.returncode = code
                self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, '{"loggedIn":true}'), (0, json.dumps(PROJECT))]
                self.assertEqual(self.invoke(check="python-tests"), code)
                self.assertEqual(run.call_args.args[0], self.agents.CHECKS["python-tests"])
                self.assertNotIn("LUCHTAR_MEMORY_BINDING", run.call_args.kwargs["env"])
                self.assertIn('"exit_code": ' + str(code), self.out.getvalue())
                self.assertEqual("PRIVATE" in self.out.getvalue(), code == 0)

    def test_real_test_command_after_simulated_delegation(self):
        grant = {**self.agents.project_scope(PROJECT), "checks": ["python-tests"]}
        self.agents.save_grants(setup, "claude", {}, {"Demo": grant})
        tests = self.home / "tests"
        tests.mkdir()
        with contextlib.chdir(self.home), patch.object(self.agents, "run_agent", return_value="DONE"):
            for code in (0, 1):
                (tests / "test_example.py").write_text(
                    "import os, unittest\nclass Example(unittest.TestCase):\n"
                    "    def test_result(self):\n"
                    "        print('SYNTHETIC_OUTPUT')\n"
                    "        self.assertNotIn('LUCHTAR_MEMORY_BINDING', os.environ)\n"
                    f"        self.assertEqual({code}, 0)\n")
                self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, '{"loggedIn":true}'), (0, json.dumps(PROJECT))]
                self.assertEqual(self.invoke(check="python-tests"), code)
                self.assertIn('"exit_code": ' + str(code), self.out.getvalue())
                self.assertEqual("DONE" in self.out.getvalue(), code == 0)
                self.assertNotIn("SYNTHETIC_OUTPUT", self.out.getvalue() + self.err.getvalue())

    def test_recheck_after_inference_observes_project_change(self):
        grant = {**self.agents.project_scope(PROJECT), "checks": ["npm-test"]}
        self.agents.save_grants(setup, "agy", {}, {"Demo": grant})
        self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, ""), (0, json.dumps(dict(PROJECT, revision=3)))]
        with patch.object(self.agents, "native_request", return_value=([], {})), \
                patch.object(self.agents, "run_agent", return_value="PRIVATE"), \
                patch.object(self.agents.subprocess, "run") as run:
            self.assertEqual(self.invoke("agy", "gemini-test-medium", check="npm-test"), 1)
            run.assert_not_called()
            self.assertNotIn("PRIVATE", self.out.getvalue())

    def test_fail_closed_before_inference(self):
        popen, _ = self.simulate([])
        self.assertEqual(self.invoke(), 1)
        self.grant()
        self.assertEqual(self.invoke("agy", "gemini-test-medium"), 1)
        for project in [dict(PROJECT, revision=3), dict(PROJECT, project="Other"), dict(PROJECT, repositories=["demo/b"])]:
            self.probe.return_value = (0, json.dumps(project))
            self.assertEqual(self.invoke(), 1)
        self.probe.return_value = (0, json.dumps(PROJECT))
        self.assertEqual(self.invoke(task={}), 1)
        self.assertEqual(self.invoke(), 1)  # No loggedIn confirmation
        local = self.checkout()
        local.git.return_value.stdout = b"deadbeef"
        self.assertEqual(self.invoke(local=local), 1)
        with patch.dict(os.environ, {"LUCHTAR_MEMORY_BINDING": ""}):
            self.assertEqual(self.invoke(), 1)
        popen.assert_not_called()

    def test_errors_permission_denials_and_model_drift_are_never_success(self):
        self.grant()
        init = {"type": "system", "subtype": "init", "cwd": str(Path.cwd()), "model": "claude-test",
                "permissionMode": "acceptEdits"}
        ok = {"type": "result", "subtype": "success", "is_error": False, "result": "PRIVATE"}
        for events in [[init, dict(ok, is_error=True)], [init, dict(ok, permission_denials=["Read"])],
                       [dict(init, permissionMode="bypassPermissions"), ok], [dict(init, effort="high"), ok], [init],
                       [init, {"type": "assistant", "message": {"model": "other"}}, ok]]:
            self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, '{"loggedIn":true}')]
            self.simulate(events)
            self.assertEqual(self.invoke(), 1)
            self.assertNotIn("PRIVATE", self.out.getvalue() + self.err.getvalue())

    def test_cancellation_terminates_only_the_launched_process(self):
        popen, process = self.simulate([])
        process.poll.return_value = None
        process.stdout = Mock()
        process.stdout.readline.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.agents.run_agent(Mock(), ["agy"], {}, {})
        process.kill.assert_called_once_with()
        popen.assert_called_once()

    def test_revoke_before_launch_or_effort_mismatch_stops_inference(self):
        self.grant()
        popen, _ = self.simulate([])
        with patch.object(self.agents, "grants", side_effect=[{"Demo": {}},
                          {"Demo": self.agents.project_scope(PROJECT)}, {}]):
            self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, '{"loggedIn":true}')]
            self.assertEqual(self.invoke(), 1)
            self.assertIn("retiró", self.err.getvalue())
        self.grant("agy")
        self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, ""), (0, "gemini-test-medium"),
                                  (0, '{"status":"SUCCESS","num_turns":0,"command":{"data":{"current":"high"}}}')]
        self.assertEqual(self.invoke("agy", "gemini-test-medium"), 1)
        popen.assert_not_called()

    def test_antigravity_uses_reported_variant_and_rejects_exhausted_quota(self):
        self.grant("agy")
        model = "gemini-test-medium"
        init = {"event": "init", "init": {"cwd": str(Path.cwd()), "model": model, "permission_mode": "request-review"}}
        for success in (True, False):
            self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, ""), (0, model),
                                      (0, '{"status":"SUCCESS","num_turns":0,"command":{"data":{"current":"medium"}}}')]
            last = {"status": "SUCCESS", "response": "914"} if success else {"status": "ERROR", "error": "quota"}
            popen, process = self.simulate([init, {"event": "result", "result": last}])
            self.assertEqual(self.invoke("agy", model), 0 if success else 1, self.err.getvalue())
            self.assertEqual(popen.call_args.args[0][0], "agy")
            self.assertEqual(json.loads(process.stdin.getvalue())["event"], "user")
            self.assertEqual("914" in self.out.getvalue(), success)

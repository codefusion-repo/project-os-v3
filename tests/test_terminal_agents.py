"""Native agent contracts. No installed CLI, user profile or model quota required."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import DEFAULT, Mock, patch

from test_administration import selector, setup, tui


REVISION = "a" * 40
DOCUMENT = "# Project OS\n\nMétodo verificado.\n"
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
        self.enterContext(patch.object(self.agents.secrets, "token_hex", return_value="challenge"))
        self.admin.agent_methodology = Mock(return_value=(REVISION, DOCUMENT))
        self.enterContext(patch.object(self.admin.local, "managed_revision", return_value=REVISION))
        self.document = self.enterContext(patch.object(self.admin.local, "git_document", return_value="Adapter"))
        self.enterContext(patch.object(tui.shutil, "which", return_value="/bin/test"))
        self.probe = self.enterContext(patch.object(setup, "probe", return_value=(0, '{"loggedIn":true}')))
        self.launch = self.enterContext(patch.object(setup, "execute", return_value=0))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": "/bin", "OPENAI_API_KEY": "dummy",
                                                "PROJECT_OS_JOB_EVIDENCE": "test", "LUCHTAR_MEMORY_BINDING": "demo"},
                                     clear=True))

    def completed(self, result, *, text=DOCUMENT, challenge="challenge", status="completed"):
        receipt = self.agents.reading_receipt(challenge, REVISION, text)
        return json.dumps(dict(status=status, receipt=receipt, result=result))

    def grant(self, tool="claude"):
        self.agents.save_grants(setup, tool, {}, {"Demo": self.agents.project_scope(PROJECT)})

    def test_three_interactive_and_delegated_environments_share_sdk_and_preference_paths(self):
        root = setup.provider_directory()
        root.mkdir(mode=0o700, parents=True)
        for directory in setup.MANAGED_TOOL_PATHS:
            (root / directory).mkdir(mode=0o700, parents=True, exist_ok=True)
        for key, directory, executable in setup.TOOLCHAIN_ENV:
            (root / directory / executable).touch()
        os.environ.update(CODEX_HOME=str(self.home / "custom"), GH_CONFIG_DIR=str(self.home / "github"),
                          XDG_CONFIG_HOME=str(self.home / "settings"), GH_TOKEN="fixture", AWS_SECRET_ACCESS_KEY="dummy")
        setup.activate_native_paths()
        env = setup.terminal_environment()
        for directory in setup.MANAGED_TOOL_PATHS:
            self.assertIn(str(root / directory), env["PATH"].split(os.pathsep))
        for key, directory, _ in setup.TOOLCHAIN_ENV:
            self.assertEqual(env[key], str(root / directory))
        for key in ("CODEX_HOME", "GH_CONFIG_DIR", "XDG_CONFIG_HOME"):
            self.assertEqual(env[key], os.environ[key])
        for key in ("GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY"):
            self.assertNotIn(key, env)
        with patch.dict(os.environ, CODEX_API_KEY="fixture"):
            native = setup.native_environment(["codex", "login", "status"])
            for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY"):
                self.assertNotIn(key, native)
        self.admin.agent_folder = Mock(return_value=self.home)
        for name in ("Codex", *setup.TERMINAL_AGENTS):
            self.launch.reset_mock()
            self.admin.open_agent(name)
            launched = self.launch.call_args.kwargs["env"].copy()
            self.assertEqual(launched.pop("LUCHTAR_TERMINAL_AGENT"), setup.NATIVE[name]["tool"])
            self.assertEqual(launched, {k: v for k, v in env.items()
                                        if k not in {"LUCHTAR_MEMORY_BINDING", "PROJECT_OS_JOB_EVIDENCE"}})

    def test_quota_and_adb_require_distinct_evidence(self):
        for values, expected in (([0, 0], "gemini_exhausted"), ([0, 1], "gemini_partial"),
                                 ([0.1], "gemini_available"), ([True], "unknown"), ([], "unknown")):
            group = {"name": "Gemini Models", "buckets": [{"remaining_fraction": f} for f in values]}
            run = Mock(return_value=(0, json.dumps({"command": {"data": {"groups": [group]}}})))
            self.assertEqual(setup.agent_quota("agy", run), expected)
            for tool in ("codex", "claude"):
                self.assertEqual(setup.agent_quota(tool, run), "unknown")
            run.assert_called_once()
        listing = "List of devices attached\nS device transport_id:7\n"
        for state, end, code in (("device", listing, 0), ("offline", listing, 1),
                                 ("device", listing.replace(":7", ":8"), 1)):
            run = Mock(side_effect=[(0, listing), (0, state), (0, end)])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(setup.adb_check("S", "7", run=run), code)
            self.assertEqual(run.call_args_list[1].args[0], ["adb", "-t", "7", "get-state"])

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
                self.assertEqual(kwargs["env"], {"HOME": str(self.home), "PATH": "/bin",
                                                 "LUCHTAR_TERMINAL_AGENT": command[0]})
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

    def invoke(self, tool="claude", model="claude-test", task=TASK, local=None, check=None, extra=(), kit=REVISION):
        args = [tool, "--revision", REVISION, "--base", BASE, "--model", model, "--effort", "medium"]
        args.extend(extra)
        if check:
            args += ["--check", check]
        self.out, self.err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(task))), contextlib.redirect_stdout(self.out), \
                contextlib.redirect_stderr(self.err):
            return self.agents.delegate(args, setup, local or self.checkout(), self.admin.root, kit,
                                        self.admin.agent_methodology)

    def simulate(self, events, code=0):
        process = Mock(stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(e) + "\n" for e in events)))
        process.wait.return_value = code
        process.poll.return_value = code
        popen = self.enterContext(patch.object(self.agents.subprocess, "Popen"))
        popen.return_value.__enter__.return_value = process
        process.stdin.close = Mock()
        return popen, process

    def delegation_probes(self, *responses, project=PROJECT):
        # Scope can be queried at each boundary. Only sequence the other native replies.
        pending = iter(responses)

        def probe(args, **kwargs):
            if args == ["luchtar", "memory", "scope"]:
                return 0, json.dumps(project)
            if args == ["claude", "auth", "status"]:
                return 0, '{"loggedIn":true}'
            return next(pending)

        self.probe.side_effect = probe

    def test_restored_methodology_uses_its_own_revision_and_the_kit_adapter(self):
        kit = "c" * 40
        self.admin.local.managed_revision.return_value = kit
        self.admin.agent_folder = Mock(return_value=self.home)
        for name in ("Codex", *setup.TERMINAL_AGENTS):
            self.admin.open_agent(name)
            command = self.launch.call_args.args[0]
            self.assertEqual(command[0], setup.NATIVE[name]["tool"])
            self.assertIn(REVISION, " ".join(command))
            self.assertNotIn(kit, " ".join(command))
            self.document.assert_called_with(self.admin.root, kit, "adapters/terminal-agent.md", isolated=True)
        self.grant()
        self.delegation_probes()
        local = self.checkout()
        with patch.object(self.agents, "run_agent", return_value=self.completed("DONE")) as run:
            self.assertEqual(self.invoke(local=local, kit=kit), 0, self.err.getvalue())
            self.assertIn(REVISION, run.call_args.args[2]["message"]["content"])
            local.git_document.assert_called_once_with(self.admin.root, kit, "adapters/terminal-agent.md", isolated=True)

    def test_changed_document_or_revision_withholds_result(self):
        self.grant()
        for changed in [(REVISION, "Changed"), ("c" * 40, DOCUMENT)]:
            with self.subTest(changed=changed):
                self.delegation_probes()
                self.admin.agent_methodology.return_value = (REVISION, DOCUMENT)

                def switch_document(*args):
                    self.admin.agent_methodology.return_value = changed
                    return self.completed("PRIVATE")

                with patch.object(self.agents, "run_agent", side_effect=switch_document):
                    self.assertEqual(self.invoke(), 1)
                    self.assertIn("Cambió", self.err.getvalue())
                    self.assertNotIn("PRIVATE", self.out.getvalue())

    def test_conflict_prevents_launch_checks_and_memory_for_every_agent(self):
        scope = dict(self.agents.project_scope(PROJECT), operations=["record"], checks=["github-read"])
        for tool in ("claude", "agy", "codex"):
            self.agents.save_grants(setup, tool, {}, {"Demo": scope})
            for stage in ("before", "during", "after_check"):
                with self.subTest(tool=tool, stage=stage):
                    def conflict(*args):
                        self.admin.agent_methodology.side_effect = ValueError("unavailable")
                        return self.completed("Stopped")

                    def probe(command, **kwargs):
                        if command == ["luchtar", "memory", "scope"]:
                            return 0, json.dumps(PROJECT)
                        self.assertEqual(command[0], "gh")
                        conflict()
                        return 0, json.dumps({"nameWithOwner": "demo/app"})

                    self.admin.agent_methodology.side_effect = None
                    if stage == "before":
                        conflict()
                    self.probe.reset_mock()
                    self.probe.side_effect = probe
                    with (patch.object(setup, "agent_session", return_value=True),
                          patch.object(self.agents, "native_request", return_value=([], {})),
                          patch.object(self.agents, "run_agent", return_value=self.completed("DONE")) as run):
                        if stage == "during":
                            run.side_effect = conflict
                        task = dict(TASK, memory={"summary": "test"})
                        self.assertEqual(self.invoke(tool, task=task, check="github-read", extra=["--record"]), 1)
                        self.assertEqual(run.call_count, int(stage != "before"))
                        checks = [c for c in self.probe.call_args_list if c.args[0][0] == "gh"]
                        self.assertEqual(len(checks), int(stage == "after_check"))
                        self.assertNotIn('"result"', self.out.getvalue())
                        self.assertIn("metodología", self.err.getvalue())

    def test_only_matching_selector_read_can_confirm_the_job(self):
        with patch.object(selector, "verified_methodology", return_value=(REVISION, DOCUMENT)):
            ordinary, _ = selector.methodology_output()
            with patch.dict(os.environ, LUCHTAR_READING_CHALLENGE="challenge"):
                header, text = selector.methodology_output()
                del os.environ["PROJECT_OS_JOB_EVIDENCE"]
                self.assertEqual(selector.methodology_output(), (ordinary, DOCUMENT))
        self.assertEqual(ordinary, f"PROJECT_OS.md @ {REVISION}")
        self.assertEqual(text, DOCUMENT)
        self.assertTrue(header.startswith(ordinary + " · receipt "))
        receipt = header.split(" · receipt ")[1]
        response = json.dumps(dict(status="completed", receipt=receipt, result="OK"))
        verify = self.agents.completed_result
        self.assertEqual(verify(response, receipt), "OK")
        for revision, body in (("c" * 40, DOCUMENT), (REVISION, DOCUMENT.rstrip())):
            with self.assertRaises(self.agents.DelegationError):
                verify(response, self.agents.reading_receipt("challenge", revision, body))

    def test_stop_or_missing_client_receipt_never_triggers_checks_or_memory(self):
        scope = dict(self.agents.project_scope(PROJECT), operations=["record"], checks=["github-read"])
        for tool in ("claude", "agy", "codex"):
            self.agents.save_grants(setup, tool, {}, {"Demo": scope})
            ambiguous = '{"status":"stopped",' + self.completed("PRIVATE")[1:]
            for response in ("Me detuve", "{}", ambiguous, self.completed("PRIVATE", status="stopped"),
                             self.completed("PRIVATE", challenge="previous"),
                             self.completed("PRIVATE", text="another document"),
                             self.completed(" "), '{"status":"completed","result":"PRIVATE"}',
                             '{"status":"stopped","receipt":"other","result":"PRIVATE"}',
                             '{"status":"completed","receipt":"other","result":"PRIVATE"}'):
                with self.subTest(tool=tool, response=response):
                    self.probe.reset_mock()
                    self.delegation_probes((0, '{"nameWithOwner":"demo/app"}'), (0, '{"version":2}'))
                    with (patch.object(setup, "agent_session", return_value=True),
                          patch.object(self.agents, "native_request", return_value=([], {})),
                          patch.object(self.agents, "run_agent", return_value=response) as run):
                        task = dict(TASK, memory={"summary": "test"})
                        code = self.invoke(tool, task=task, check="github-read", extra=["--record"])
                        run.assert_called_once()
                        self.assertEqual(code, 1)
                        self.assertNotIn("PRIVATE", self.out.getvalue())
                        self.assertNotIn("memory_version", self.out.getvalue())
                        for call in self.probe.call_args_list:
                            self.assertEqual(call.args[0], ["luchtar", "memory", "scope"])

    def test_codex_uses_catalog_session_and_explicit_sandbox(self):
        self.grant("codex")
        catalog = [{"slug": "gpt-demo", "supported_reasoning_levels": [{"effort": "medium"}]}]
        self.delegation_probes((0, ""), (0, json.dumps(catalog)))
        with patch.object(self.agents, "run_codex", return_value=self.completed("DONE")) as run:
            self.assertEqual(self.invoke("codex", "gpt-demo"), 0, self.err.getvalue())
            _, command, prompt, env = run.call_args.args
            self.assertEqual(command[:2], ["codex", "exec"])
            self.assertIn("--ephemeral", command)
            self.assertIn("--ignore-user-config", command)
            self.assertIn("read-only", command)
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertIn(TASK["objective"], prompt)
            self.assertNotIn(TASK["objective"], command)
            self.delegation_probes((0, ""), (0, json.dumps(catalog)))
            self.assertEqual(self.invoke("codex", "gpt-other"), 1)
            self.probe.side_effect = [(0, json.dumps(PROJECT)), (1, "expired")]
            self.assertEqual(self.invoke("codex", "gpt-demo"), 1)
            run.assert_called_once()

    def test_effective_codex_policy_must_match_before_accepting_output(self):
        options = Mock(model="gpt-demo", effort="medium", edit=True)
        lines = [f"workdir: {Path.cwd()}", "model: gpt-demo", "provider: openai", "approval: on-request",
                 "sandbox: workspace-write [workdir, /tmp, $TMPDIR]", "reasoning effort: medium", "session id: local"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.agents.check_codex_header(options, lines)
        self.assertEqual(json.loads(out.getvalue())["observed_effort"], "medium")
        for index, bad in enumerate(["workdir: /other", "model: other", "provider: unknown", "approval: never",
                                     "sandbox: danger-full-access", "reasoning effort: low", "user"]):
            with self.subTest(index=index), self.assertRaises(self.agents.DelegationError):
                self.agents.check_codex_header(options, lines[:index] + [bad] + lines[index + 1:])
        options.edit = False
        with self.assertRaises(self.agents.DelegationError):
            self.agents.check_codex_header(options, lines)

    def test_new_grants_do_not_expand_existing_access(self):
        self.grant()
        self.probe.return_value = (0, json.dumps(PROJECT))
        with patch.object(self.agents, "run_agent") as run:
            for extra in ("--edit", "--record"):
                self.assertEqual(self.invoke(extra=[extra]), 1)
            self.assertEqual(self.invoke(task={**TASK, "memory": {"summary": "example"}}), 1)
            self.assertEqual(self.invoke(check="github-read"), 1)
            run.assert_not_called()

    def test_operator_note_is_written_only_after_success_and_never_sent_to_model(self):
        grant = {**self.agents.project_scope(PROJECT), "operations": ["record", "edit"],
                 "checks": ["github-read"]}
        self.agents.save_grants(setup, "claude", {}, {"Demo": grant})
        note = {"summary": "OPERATOR_ONLY", "expected_version": 1, "request_key": "two"}
        with patch.object(self.agents, "run_agent", return_value=self.completed("DONE")) as run:
            for result in ("other/app", "demo/app"):
                self.delegation_probes((0, json.dumps({"nameWithOwner": result})), (0, '{"version":2}'))
                code = self.invoke(task={**TASK, "memory": note}, extra=["--edit", "--record"], check="github-read")
                self.assertEqual(code, int(result != "demo/app"))
                self.assertIn("acceptEdits", run.call_args.args[1])
                self.assertNotIn("OPERATOR_ONLY", str(run.call_args))
                self.assertNotIn("OPERATOR_ONLY", self.out.getvalue())
                last = next(c for c in reversed(self.probe.call_args_list) if c.args[0][-1] != "scope")
                if code:
                    self.assertEqual(last.args[0][-1], "https://github.com/demo/app")
                    self.assertNotIn("LUCHTAR_MEMORY_BINDING", last.kwargs["env"])
                    self.assertNotIn("DONE", self.out.getvalue())
                else:
                    self.assertEqual(last.args[0], ["luchtar", "memory", "write"])
                    self.assertEqual(json.loads(last.kwargs["input_text"]), note)
                    self.assertIn('"memory_version": 2', self.out.getvalue())

    def test_codex_menu_grants_are_independent_and_protect_session_changes(self):
        self.admin.query = Mock(return_value={"projects": [PROJECT]})
        self.ui.menu.side_effect = ["delegate", 0, ["edit", "record", "git-diff"], "disconnect", "back"]
        self.ui.confirm.return_value = True
        with patch.object(setup, "native_detect", return_value="Instalado"), \
                patch.object(setup, "native_session_state", return_value="Sesión verificada"), \
                patch.object(setup, "native_disconnect") as logout:
            self.admin.native("Codex")
            logout.assert_not_called()
        self.assertFalse(self.agents.grants(setup, "claude"))
        self.assertFalse(self.agents.grants(setup, "agy"))
        self.assertEqual(self.agents.grants(setup, "codex")["Demo"]["operations"], ["edit", "record"])

    def test_claude_job_uses_stdin_and_checks_result(self):
        self.grant()
        self.delegation_probes()
        init = {"type": "system", "subtype": "init", "cwd": str(Path.cwd()), "model": "claude-test",
                "permissionMode": "default"}
        result = {"type": "result", "subtype": "success", "is_error": False, "result": self.completed("914")}
        popen, process = self.simulate([init, {"type": "assistant", "message": {"model": "claude-test"}}, result])
        self.assertEqual(self.invoke(), 0, self.err.getvalue())
        command = popen.call_args.args[0]
        self.assertEqual(command[0], "claude")
        self.assertIn("Bash(luchtar skills *)", command)
        self.assertIn("Bash(luchtar memory read *)", command)
        self.assertNotIn("Bash(luchtar memory *)", command)
        self.assertNotIn("Bash(luchtar integrations *)", command)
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
        with patch.object(self.agents, "run_agent", return_value=self.completed("PRIVATE")) as native, \
                patch.object(self.agents.subprocess, "run") as run:
            self.assertEqual(self.invoke(check="python-tests"), 1)
            native.assert_not_called()
            run.assert_not_called()
            self.agents.save_grants(setup, "claude", {"Demo": scope},
                                    {"Demo": {**scope, "checks": ["python-tests"]}})
            for code in (1, 0):
                run.return_value.returncode = code
                self.delegation_probes()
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
        with contextlib.chdir(self.home), patch.object(self.agents, "run_agent", return_value=self.completed("DONE")):
            for code in (0, 1):
                (tests / "test_example.py").write_text(
                    "import os, unittest\nclass Example(unittest.TestCase):\n"
                    "    def test_result(self):\n"
                    "        print('SYNTHETIC_OUTPUT')\n"
                    "        self.assertNotIn('LUCHTAR_MEMORY_BINDING', os.environ)\n"
                    f"        self.assertEqual({code}, 0)\n")
                self.delegation_probes()
                self.assertEqual(self.invoke(check="python-tests"), code)
                self.assertIn('"exit_code": ' + str(code), self.out.getvalue())
                self.assertEqual("DONE" in self.out.getvalue(), code == 0)
                self.assertNotIn("SYNTHETIC_OUTPUT", self.out.getvalue() + self.err.getvalue())

    def test_revocation_during_inference_or_last_check_withholds_result(self):
        scope = {**self.agents.project_scope(PROJECT), "checks": ["npm-test"]}

        def revoke(*args, **kwargs):
            self.agents.save_grants(setup, "claude", {"Demo": scope}, {})
            return DEFAULT

        for check in (None, "npm-test"):
            self.agents.save_grants(setup, "claude", {}, {"Demo": scope})
            self.delegation_probes()
            with patch.object(self.agents, "run_agent", return_value=self.completed("PRIVATE")) as native, \
                    patch.object(self.agents.subprocess, "run") as run:
                run.return_value.returncode = 0
                last_step = run if check else native
                last_step.side_effect = revoke
                self.assertEqual(self.invoke(check=check), 1)
                self.assertIn("Se retiró la autorización", self.err.getvalue())
                self.assertNotIn("PRIVATE", self.out.getvalue())

    def test_recheck_after_inference_observes_project_change(self):
        grant = {**self.agents.project_scope(PROJECT), "checks": ["npm-test"]}
        self.agents.save_grants(setup, "agy", {}, {"Demo": grant})
        self.probe.side_effect = [(0, json.dumps(PROJECT)), (0, ""), (0, json.dumps(PROJECT)),
                                       (0, json.dumps(dict(PROJECT, revision=3)))]
        with patch.object(self.agents, "native_request", return_value=([], {})), \
                patch.object(self.agents, "run_agent", return_value=self.completed("PRIVATE")), \
                patch.object(self.agents.subprocess, "run") as run:
            self.assertEqual(self.invoke("agy", "gemini-test-medium", check="npm-test"), 1)
            run.assert_not_called()
            self.assertNotIn("PRIVATE", self.out.getvalue())

    def test_project_change_blocks_launch_or_delivery_on_all_adapters(self):
        import sqlite3
        import sys

        source = Path(__file__).resolve().parents[1] / "local-bridge/src"
        with patch.object(sys, "path", [str(source), *sys.path]):
            from project_os_bridge import memory_scope

        for tool, model in (("codex", "gpt-demo"), ("agy", "gemini-test-medium"), ("claude", "claude-test")):
            for phase in ("stable", "prepare", "inference", "last_check"):
                with self.subTest(tool=tool, phase=phase), contextlib.closing(sqlite3.connect(":memory:")) as db:
                    db.row_factory = sqlite3.Row
                    memory_scope.configure_project(db, "tester", "Demo", ["demo/app"])
                    project = memory_scope.project(db, "tester", "Demo")
                    db.execute("INSERT INTO memory_sessions VALUES(?,?,?,?,?)",
                               ("tester", "chat", project["project_id"], "login", "demo"))
                    self.check_membership_change(memory_scope, db, tool, model, phase)

    def check_membership_change(self, memory, db, tool, model, phase):
        def scope():
            access = memory.Scope.resolve(db, "tester", repository="demo/app", binding="demo")
            return dict(access.describe(), revision=access.revision)

        def probe(args, **kwargs):
            if args == ["luchtar", "memory", "scope"]:
                try:
                    return 0, json.dumps(scope())
                except ValueError:
                    return 1, ""
            self.assertEqual(args[0], tool)
            return 0, '{"loggedIn":true}'

        def change(*args, **kwargs):
            memory.configure_project(db, "tester", "Demo", ["demo/other"])
            return DEFAULT

        grant = {**self.agents.project_scope(scope()), "checks": ["npm-test"]}
        self.agents.save_grants(setup, tool, self.agents.grants(setup, tool), {"Demo": grant})
        self.probe.side_effect = probe
        with patch.object(self.agents, "native_request", return_value=([], {})) as prepare, \
                patch.object(self.agents, "run_agent", return_value=self.completed("PRIVATE")) as native, \
                patch.object(self.agents.subprocess, "run", return_value=Mock(returncode=0)) as check:
            if phase != "stable":
                {"prepare": prepare, "inference": native, "last_check": check}[phase].side_effect = change
            result = self.invoke(tool, model, check="npm-test" if phase == "last_check" else None)
            self.assertEqual(native.call_count, int(phase != "prepare"))
            self.assertEqual(check.call_count, int(phase == "last_check"))
            self.assertEqual(result, int(phase != "stable"))
            self.assertEqual("PRIVATE" in self.out.getvalue(), phase == "stable")

    def test_other_authorized_origin_cannot_replace_the_original_checkout(self):
        project = dict(PROJECT, repositories=["demo/app", "demo/other"])
        self.agents.save_grants(setup, "claude", {}, {"Demo": self.agents.project_scope(project)})
        local = self.checkout()

        def change(*args):
            local.github_origin.return_value = "demo/other"
            return self.completed("PRIVATE")

        self.delegation_probes(project=project)
        with patch.object(self.agents, "run_agent", side_effect=change) as native:
            self.assertEqual(self.invoke(local=local), 1)
            native.assert_called_once()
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
                "permissionMode": "default"}
        ok = {"type": "result", "subtype": "success", "is_error": False, "result": "PRIVATE"}
        for events in [[init, dict(ok, is_error=True)], [init, dict(ok, permission_denials=["Read"])],
                       [dict(init, permissionMode="bypassPermissions"), ok], [dict(init, effort="high"), ok], [init],
                       [init, {"type": "assistant", "message": {"model": "other"}}, ok]]:
            self.delegation_probes()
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
            self.delegation_probes()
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
            self.delegation_probes((0, ""), (0, model),
                                   (0, '{"status":"SUCCESS","num_turns":0,"command":{"data":{"current":"medium"}}}'))
            last = {"status": "SUCCESS", "response": self.completed("914")} if success else {"status": "ERROR", "error": "quota"}
            popen, process = self.simulate([init, {"event": "result", "result": last}])
            self.assertEqual(self.invoke("agy", model), 0 if success else 1, self.err.getvalue())
            self.assertEqual(popen.call_args.args[0][0], "agy")
            self.assertEqual(json.loads(process.stdin.getvalue())["event"], "user")
            self.assertEqual("914" in self.out.getvalue(), success)

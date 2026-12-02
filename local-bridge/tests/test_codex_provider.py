import unittest
import subprocess
import tempfile
import os
import sys
import time
from unittest.mock import patch
from pathlib import Path

from project_os_bridge.codex_provider import (
    capacity_from_response, select_executor, validate_task, run_codex, require_checkout, _summary, provider_catalog, selection_valid, _Child,
)


class CodexProviderTests(unittest.TestCase):
    def setUp(self):
        self.task = {"mode": "auto", "issue": 18, "pr": None,
                     "branch": "work/18-codex-provider", "prompt": "Review the documented contract."}
        self.request = {"codex_task": self.task, "expected_sha": "a" * 40, "execution_id": "b" * 64}
        self.before = {"head": "a" * 40, "branch": self.task["branch"], "dirty": False,
                       "status_sha256": "c" * 64, "tracked_diff_sha256": "d" * 64}

    def test_route_and_structured_capacity(self):
        self.assertEqual(capacity_from_response({"ordinaryUsageAllowed": True}), "available")
        self.assertEqual(capacity_from_response({"ordinaryUsageAllowed": False,
            "rateLimits": {"rateLimitReachedType": "rate_limit_reached"}}), "exhausted")
        self.assertEqual(capacity_from_response({"message": "quota exhausted"}), "unknown")
        self.assertEqual(capacity_from_response({"rateLimits": {"primary": {"usedPercent": 1}}}), "unknown")
        for state in ("unknown", "denied", "exhausted", "unavailable"):
            self.assertEqual(select_executor("auto", state), "browser")
            self.assertEqual(select_executor("codex", state), "blocked")
        self.assertEqual(select_executor("auto", "available"), "codex")
        self.assertEqual(select_executor("browser", "available"), "browser")

    def test_task_is_bounded_and_no_sensitive_prompt(self):
        self.assertEqual(validate_task(self.task), self.task)
        task = {**self.task, "branch": "main", "target_branch": "work/review"}
        self.assertEqual(validate_task(task), task)
        self.assertEqual(validate_task({**task, "target_base_sha": "a" * 40})["target_base_sha"], "a" * 40)
        for change in ({"branch": "main"}, {"branch": "work/../main"}, {"target_branch": "main"}, {"issue": True},
                       {"mode": "browser"}, {"prompt": "x" * 16385},
                       {"prompt": "password: synthetic-private-value"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_task({**self.task, **change})

    def test_fallback_pre_dispatch_and_uncertain_probe(self):
        with patch("project_os_bridge.codex_provider.require_checkout", return_value=self.before), \
             patch("project_os_bridge.codex_provider.shutil.which", return_value="/fixture/codex"), \
             patch("project_os_bridge.codex_provider.probe_capacity", return_value=("exhausted", True)), \
             patch("project_os_bridge.codex_provider.execute_turn") as turn:
            result = run_codex(Path("/fixture"), {"PATH": "/fixture"}, self.request, enabled=lambda: True)
            self.assertEqual(result["executor"], "browser")
            self.assertTrue(result["cleanup_verified"])
            self.assertFalse(result["started"])
            turn.assert_not_called()
        with patch("project_os_bridge.codex_provider.require_checkout", return_value=self.before), \
             patch("project_os_bridge.codex_provider.shutil.which", return_value="/fixture/codex"), \
             patch("project_os_bridge.codex_provider.probe_capacity", return_value=("unknown", False)):
            result = run_codex(Path("/fixture"), {"PATH": "/fixture"}, self.request, enabled=lambda: True)
            self.assertEqual(result["executor"], "blocked")
            self.assertFalse(result["cleanup_verified"])

    def test_recheck_before_dispatch_and_no_fallback_after_uncertain_turn(self):
        with patch("project_os_bridge.codex_provider.require_checkout",
                   side_effect=[self.before, ValueError("changed")]), \
             patch("project_os_bridge.codex_provider.shutil.which", return_value="/fixture/codex"), \
             patch("project_os_bridge.codex_provider.probe_capacity", return_value=("available", True)), \
             patch("project_os_bridge.codex_provider.execute_turn") as turn:
            result = run_codex(Path("/fixture"), {"PATH": "/fixture"}, self.request, enabled=lambda: True)
            self.assertEqual(result["executor"], "blocked")
            self.assertTrue(result["cleanup_verified"])
            self.assertFalse(result["effects_reconciled"])
            turn.assert_not_called()
        with patch("project_os_bridge.codex_provider.require_checkout", return_value=self.before), \
             patch("project_os_bridge.codex_provider.shutil.which", return_value="/fixture/codex"), \
             patch("project_os_bridge.codex_provider.probe_capacity", return_value=("available", True)), \
             patch("project_os_bridge.codex_provider.execute_turn", return_value={
                 "started": True, "exit_code": 125, "cleanup_verified": False}), \
             patch("project_os_bridge.codex_provider.checkout_state", return_value=self.before), \
             patch("project_os_bridge.codex_provider.git"):
            result = run_codex(Path("/fixture"), {"PATH": "/fixture"}, self.request, enabled=lambda: True)
            self.assertEqual(result["executor"], "codex")
            self.assertFalse(result["cleanup_verified"])
            self.assertFalse(result["local_execution_released"])

    def test_fallback_revalidates_checkout_and_revocation(self):
        for changed, live, reason in ((True, True, "CODEX_CHECKOUT_CHANGED"),
                                      (False, False, "CODEX_AUTHORIZATION_REVOKED")):
            with self.subTest(changed=changed, live=live), \
                 patch("project_os_bridge.codex_provider.require_checkout",
                       side_effect=[self.before, ValueError("changed") if changed else self.before]), \
                 patch("project_os_bridge.codex_provider.shutil.which", return_value="/fixture/codex"), \
                 patch("project_os_bridge.codex_provider.probe_capacity", return_value=("exhausted", True)), \
                 patch("project_os_bridge.codex_provider.execute_turn") as turn:
                result = run_codex(Path("/fixture"), {"PATH": "/fixture"}, self.request, enabled=lambda: live)
                self.assertEqual(result["executor"], "blocked")
                self.assertEqual(result["reason"], reason)
                turn.assert_not_called()

    def test_dirty_checkout_and_explicit_branch_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args], stderr=subprocess.DEVNULL).decode().strip()
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("checkout", "-qb", "work/entry")
            (root / "tracked").write_text("base\n")
            git("add", "tracked")
            git("commit", "-qm", "base")
            sha = git("rev-parse", "HEAD")
            (root / "tracked").write_text("staged\n")
            git("add", "tracked")
            (root / "tracked").write_text("unstaged\n")
            (root / "untracked").write_text("preserve\n")
            before = require_checkout(root, sha, "work/entry")
            self.assertTrue(before["dirty"])
            with self.assertRaises(ValueError):
                require_checkout(root, sha, "work/other")
            task = {**self.task, "branch": "work/entry", "target_branch": "work/authorized"}
            request = {**self.request, "expected_sha": sha, "codex_task": task}
            def execute(*args):
                git("switch", "-c", "work/authorized")
                return {"started": True, "exit_code": 0, "cleanup_verified": True}
            with patch("project_os_bridge.codex_provider.shutil.which", return_value="codex"), \
                 patch("project_os_bridge.codex_provider.probe_capacity", return_value=("available", True)), \
                 patch("project_os_bridge.codex_provider.execute_turn", side_effect=execute):
                result = run_codex(root, {"PATH": "/bin"}, request, enabled=lambda: True)
            self.assertTrue(result["cleanup_verified"])
            self.assertEqual(result["before"], before)
            self.assertEqual(result["after"]["branch"], "work/authorized")
            self.assertEqual(result["after"]["staged_diff_sha256"], before["staged_diff_sha256"])
            self.assertEqual((root / "untracked").read_text(), "preserve\n")
            with patch("project_os_bridge.codex_provider.shutil.which", return_value="codex"), \
                 patch("project_os_bridge.codex_provider.probe_capacity", return_value=("available", True)), \
                 patch("project_os_bridge.codex_provider.execute_turn", return_value={"started": True, "exit_code": 0, "cleanup_verified": True}):
                wrong = run_codex(root, {"PATH": "/bin"}, {**request, "codex_task": {**task, "branch": "work/authorized", "target_branch": "work/other"}}, enabled=lambda: True)
            self.assertTrue(wrong["cleanup_verified"])
            self.assertFalse(wrong["effects_reconciled"])
            self.assertTrue(wrong["checkout_verified"])
            self.assertEqual(wrong["after"]["branch"], "work/authorized")
            self.assertEqual(wrong["exit_code"], 0)
            self.assertTrue(wrong["external_review_required"])

    def test_catalog_allowlist_and_selection(self):
        responses = [{}, {"ordinaryUsageAllowed": True, "accountId": "private",
            "rateLimits": {"primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 123}, "planType": "private"}},
            {"data": [{"model": "model-a", "hidden": False, "isDefault": True,
                       "supportedReasoningEfforts": [{"reasoningEffort": "high", "description": "private"}]}], "nextCursor": None}]
        class Child:
            def __init__(self, *args): pass
            def send(self, value): pass
            def response(self, *args): return responses.pop(0)
            def stop(self): return True
        with patch("project_os_bridge.codex_provider._Child", Child):
            result, clean = provider_catalog("codex", "/fixture", {}, lambda: True)
        self.assertTrue(clean)
        self.assertEqual(result, {"capacity": "available", "windows": {"primary": {
            "used_percent": 25, "window_minutes": 300, "resets_at": 123}},
            "models": [{"model": "model-a", "reasoning_efforts": ["high"], "default": True}], "model_windows": None})
        self.assertTrue(selection_valid({"model": "model-a", "reasoning_effort": "high"}, result["models"]))
        self.assertFalse(selection_valid({"reasoning_effort": "high"}, result["models"]))
        self.assertFalse(selection_valid({"model": "other"}, result["models"]))
        self.assertFalse(selection_valid({"model": "model-a", "reasoning_effort": "low"}, result["models"]))
        self.assertFalse(selection_valid({"model": "model-a"}, None))
        with self.assertRaises(ValueError):
            validate_task({**self.task, "model": "--bad"})

    def test_invalid_selection_never_dispatches(self):
        task = {**self.task, "model": "not-authorized"}
        with patch("project_os_bridge.codex_provider.require_checkout", return_value=self.before), \
             patch("project_os_bridge.codex_provider.shutil.which", return_value="codex"), \
             patch("project_os_bridge.codex_provider.probe_capacity") as probe, \
             patch("project_os_bridge.codex_provider.provider_catalog", return_value=({"models": [], "capacity": "available"}, True)) as catalog, \
             patch("project_os_bridge.codex_provider.execute_turn") as turn:
            result = run_codex(Path("/fixture"), {"PATH": "/fixture"}, {**self.request, "codex_task": task}, enabled=lambda: True)
            self.assertEqual(result["reason"], "CODEX_SELECTION_UNAVAILABLE")
            probe.assert_not_called()
            catalog.assert_called_once()
            turn.assert_not_called()

    def test_message_sanitization(self):
        self.assertEqual(_summary("Updated the contract; tests passed."), "Updated the contract; tests passed.")
        for value in ("Bearer synthetic-value", "/home/operator/private", "x" * 4097):
            self.assertEqual(_summary(value), "[OMITTED: PRIVATE_OR_UNBOUNDED]")

    @unittest.skipUnless(sys.platform == "linux", "Linux process ownership")
    def test_detached_descendant_is_reaped_without_touching_unrelated_process(self):
        with tempfile.TemporaryDirectory() as folder:
            unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            child = None
            try:
                child = _Child([sys.executable, "-c",
                    "import os,sys,json,time; pid=os.fork(); "
                    "exec('if pid == 0:\\n os.setsid()\\n time.sleep(30)\\n os._exit(0)'); "
                    "print(json.dumps({'pid':pid}),flush=True)"], folder, dict(os.environ))
                event = child.event(time.monotonic() + 5, lambda: True)
                self.assertGreater(event["pid"], 0)
                self.assertTrue(child.stop())
                child = None
                self.assertFalse(Path("/proc", str(event["pid"])).exists())
                self.assertIsNone(unrelated.poll())
            finally:
                if child is not None:
                    child.stop()
                unrelated.terminate()
                unrelated.wait(timeout=5)

    @unittest.skipUnless(sys.platform == "linux", "Linux process ownership")
    def test_stop_reaps_running_detached_descendant(self):
        with tempfile.TemporaryDirectory() as folder:
            child = _Child([sys.executable, "-c",
                "import os,json,time; pid=os.fork(); "
                "exec('if pid == 0:\\n os.setsid()\\n time.sleep(30)\\n os._exit(0)'); "
                "print(json.dumps({'pid':pid}),flush=True); time.sleep(30)"],
                folder, dict(os.environ))
            try:
                event = child.event(time.monotonic() + 5, lambda: True)
            finally:
                clean = child.stop()
            self.assertTrue(clean)
            self.assertFalse(Path("/proc", str(event["pid"])).exists())

    @unittest.skipUnless(sys.platform == "linux", "Linux process ownership")
    def test_parent_exit_closes_control_and_reaps_descendants(self):
        with tempfile.TemporaryDirectory() as folder:
            script = (
                "import os,sys,time,json; from project_os_bridge.codex_provider import _Child; "
                "child=_Child([sys.executable,'-c',"
                + repr("import os,json,time; pid=os.fork(); exec('if pid == 0:\\n os.setsid()\\n time.sleep(30)\\n os._exit(0)'); print(json.dumps({'pid':pid}),flush=True); time.sleep(30)")
                + "],sys.argv[1],dict(os.environ)); "
                "print(json.dumps(child.event(time.monotonic()+5,lambda:True)),flush=True); os._exit(0)")
            parent = subprocess.Popen([sys.executable, "-I", "-c", script, folder],
                                      stdout=subprocess.PIPE, text=True)
            try:
                import json
                out, _ = parent.communicate(timeout=10)
                self.assertEqual(parent.returncode, 0)
                pid = json.loads(out)["pid"]
                deadline = time.monotonic() + 12
                while Path("/proc", str(pid)).exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertFalse(Path("/proc", str(pid)).exists())
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=5)

    def test_explicit_target_base_after_divergence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def git(*args):
                return subprocess.check_output(["git", "-C", folder, *args],
                    stderr=subprocess.DEVNULL).decode().strip()
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("checkout", "-qb", "main")
            git("commit", "--allow-empty", "-qm", "base")
            git("switch", "-qc", "work/entry")
            git("commit", "--allow-empty", "-qm", "entry")
            entry = git("rev-parse", "HEAD")
            git("switch", "-q", "main")
            git("commit", "--allow-empty", "-qm", "integrated")
            base = git("rev-parse", "HEAD")
            git("switch", "-q", "work/entry")
            task = {**self.task, "branch": "work/entry", "target_branch": "work/next",
                    "target_base_sha": base}
            def execute(executable, root, env, task, sha, enabled):
                self.assertEqual(task["branch"], "work/entry")
                self.assertEqual(task["target_branch"], "work/next")
                self.assertEqual(task["target_base_sha"], base)
                self.assertEqual(sha, entry)
                self.assertEqual(git("rev-parse", "HEAD"), entry)
                git("switch", "-qc", task["target_branch"], task["target_base_sha"])
                return {"started": True, "exit_code": 0, "cleanup_verified": True}
            with patch("project_os_bridge.codex_provider.shutil.which", return_value="codex"), \
                 patch("project_os_bridge.codex_provider.probe_capacity", return_value=("available", True)), \
                 patch("project_os_bridge.codex_provider.execute_turn", side_effect=execute) as turn:
                result = run_codex(root, {"PATH": "/bin"}, {**self.request,
                    "expected_sha": entry, "codex_task": task}, enabled=lambda: True)
                turn.assert_called_once()
            self.assertTrue(result["checkout_verified"])
            self.assertEqual(result["after"]["head"], base)
            self.assertEqual(git("rev-parse", "work/entry"), entry)

    def test_main_entry_delegates_new_and_existing_targets_without_prechecking(self):
        from project_os_bridge.methodology import git as bridge_git
        for existing in (False, True):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                def git(*args):
                    return subprocess.check_output(["git", "-C", folder, *args],
                        stderr=subprocess.DEVNULL).decode().strip()
                git("init", "-q")
                git("config", "user.name", "Fixture")
                git("config", "user.email", "fixture@example.invalid")
                git("checkout", "-qb", "main")
                git("commit", "--allow-empty", "-qm", "base")
                base = git("rev-parse", "HEAD")
                target = "work/review"
                if existing:
                    git("switch", "-qc", target)
                    git("commit", "--allow-empty", "-qm", "prior work")
                    git("switch", "-q", "main")
                task = {**self.task, "branch": "main", "target_branch": target}
                request = {**self.request, "expected_sha": base, "codex_task": task}
                def execute(executable, root, env, dispatched, sha, enabled):
                    self.assertEqual(dispatched, task)
                    self.assertEqual(sha, base)
                    self.assertEqual(git("branch", "--show-current"), "main")
                    self.assertEqual(git("rev-parse", "HEAD"), base)
                    if existing:
                        git("switch", "-q", target)
                    else:
                        git("switch", "-qc", target)
                    return {"started": True, "exit_code": 0, "cleanup_verified": True,
                            "process_group_stopped": True, "descendants_stopped": True}
                with patch("project_os_bridge.codex_provider.git", wraps=bridge_git) as calls, \
                     patch("project_os_bridge.codex_provider.shutil.which", return_value="codex"), \
                     patch("project_os_bridge.codex_provider.probe_capacity", return_value=("available", True)), \
                     patch("project_os_bridge.codex_provider.execute_turn", side_effect=execute) as turn:
                    (root / "untracked").write_text("preserve")
                    blocked = run_codex(root, {"PATH": "/bin"}, request, enabled=lambda: True)
                    self.assertEqual(blocked["reason"], "CODEX_ENTRY_DIRTY")
                    turn.assert_not_called()
                    (root / "untracked").unlink()
                    result = run_codex(root, {"PATH": "/bin"}, request, enabled=lambda: True)
                    turn.assert_called_once()
                    self.assertTrue(result["checkout_verified"])
                    self.assertTrue(result["local_execution_released"])
                    self.assertEqual(git("rev-parse", "main"), base)
                    self.assertEqual(result["after"]["branch"], target)
                    self.assertEqual(result["after"]["head"] == base, not existing)
                    self.assertFalse(any(call.args[1] in {"switch", "for-each-ref", "show-ref", "cat-file"}
                                         for call in calls.call_args_list))

    def test_turn_prompt_delegates_policy_and_preserves_job_context(self):
        from project_os_bridge.codex_provider import execute_turn

        for selection in ({}, {"model": "model-a", "reasoning_effort": "high"}):
            with self.subTest(selection=selection):
                with patch("project_os_bridge.codex_provider._Child") as cls:
                    child = cls.return_value
                    child.event.side_effect = [{"type": "turn.completed"}, None]
                    child.process.wait.return_value = 0
                    child.stop.return_value = True
                    captured = {}

                    def capture(argv, root, env, *, stdin):
                        captured["argv"] = argv
                        captured["prompt"] = stdin.read().decode("utf-8")
                        return child

                    cls.side_effect = capture
                    result = execute_turn("/fixture/codex", Path("/fixture"), {},
                                          {**self.task, **selection},
                                          self.request["expected_sha"], lambda: True)
                self.assertEqual(result["exit_code"], 0)
                self.assertEqual(
                    captured["prompt"],
                    "Project OS task. Follow repository AGENTS.md and the verified central "
                    "PROJECT_OS.md and terminal-agent adapter identified by the applicable methodology. "
                    "Work only in this existing checkout, entering on branch " + self.task["branch"] +
                    " starting from " + self.request["expected_sha"] +
                    ". GitHub issue #" + str(self.task["issue"]) +
                    ". Stay on the entry branch.\n\n" + self.task["prompt"],
                )
                expected = ["/fixture/codex", "--ask-for-approval", "never", "exec", "--json",
                            "--config", 'default_permissions="project-os-implement"']
                if selection:
                    expected += ["--model", "model-a", "--config", 'model_reasoning_effort="high"']
                self.assertEqual(captured["argv"], expected + ["-"])

    def test_review_selects_native_profile_without_branch_preparation(self):
        from project_os_bridge.codex_provider import execute_turn
        task = {**self.task, "operation": "review", "branch": "main"}
        self.assertEqual(validate_task(task), task)
        for change in ({"target_branch": "work/other"}, {"operation": "unknown"}):
            with self.assertRaises(ValueError):
                validate_task({**task, **change})
        with patch("project_os_bridge.codex_provider._Child") as cls:
            child = cls.return_value
            child.event.side_effect = [{"type": "turn.completed"}, None]
            child.process.wait.return_value = 0
            child.stop.return_value = True
            def capture(argv, root, env, *, stdin):
                self.assertIn('default_permissions="project-os-review"', argv)
                self.assertIn("Review only: preserve the checkout", stdin.read().decode())
                return child
            cls.side_effect = capture
            result = execute_turn("codex", Path("/fixture"), {}, task,
                                  self.request["expected_sha"], lambda: True)
        self.assertEqual(result["exit_code"], 0)

    def test_completed_turn_on_unexpected_branch_releases_local_execution(self):
        task = {**self.task, "target_branch": "work/target"}
        for branch in (self.task["branch"], "work/other", "HEAD"):
            after = {**self.before, "branch": branch, "head": "b" * 40}
            with self.subTest(branch=branch), \
                 patch("project_os_bridge.codex_provider.require_checkout", return_value=self.before), \
                 patch("project_os_bridge.codex_provider.shutil.which", return_value="codex"), \
                 patch("project_os_bridge.codex_provider.probe_capacity", return_value=("available", True)), \
                 patch("project_os_bridge.codex_provider.checkout_state", return_value=after), \
                 patch("project_os_bridge.codex_provider.git") as git_check, \
                 patch("project_os_bridge.codex_provider.execute_turn", return_value={
                     "started": True, "exit_code": 0, "cleanup_verified": True,
                     "turn_completed": True, "process_group_stopped": True,
                     "descendants_stopped": True, "agent_message": "Target not reached"}):
                result = run_codex(Path("/fixture"), {"PATH": "/bin"},
                                   {**self.request, "codex_task": task}, enabled=lambda: True)
                self.assertEqual(result["after"], after)
                self.assertEqual(result["exit_code"], 0)
                self.assertTrue(result["local_execution_released"])
                self.assertTrue(result["external_review_required"])
                self.assertFalse(result["effects_reconciled"])
                self.assertEqual(result["agent_message"], "Target not reached")
                git_check.assert_not_called()

    def test_startup_stderr_is_bounded_sanitized_and_preserves_cleanup(self):
        from project_os_bridge.codex_provider import execute_turn
        cases = [
            ("Error: default_permissions requires a `[permissions]` table",
             "Error: default_permissions requires a `[permissions]` table"),
            ("Error: api_key=fixture-secret-value", "[OMITTED: PRIVATE_OR_UNBOUNDED]"),
            ("Error: /home/fixture/private", "[OMITTED: PRIVATE_OR_UNBOUNDED]"),
            ("x" * 131072, "[OMITTED: STDERR_LIMIT]"),
        ]
        for diagnostic, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                cli = root / "codex"
                cli.write_text("#!" + sys.executable + "\nimport sys\nsys.stderr.write("
                               + repr(diagnostic) + ")\nsys.exit(1)\n")
                cli.chmod(0o700)
                result = execute_turn(str(cli), root, dict(os.environ), self.task,
                                      self.request["expected_sha"], lambda: True)
                self.assertEqual(result["cli_exit_code"], 1)
                self.assertEqual(result["provider_error"], expected)
                self.assertTrue(result["cleanup_verified"])
                self.assertFalse(result["turn_completed"])
                self.assertEqual(result["command_exit_codes"], [])

    def test_turn_error_prefers_useful_diagnostics(self):
        from project_os_bridge.codex_provider import execute_turn
        generic = {"type": "error", "message": "Something went wrong."}
        startup = {"type": "error", "message": "startup failed"}
        startup_diagnostic = "Error: default_permissions requires a `[permissions]` table"
        specific = {"type": "turn.failed", "message": "Turn failed",
                    "error": {"message": "Native permission profile unavailable"}}
        cases = (
            ([startup], startup_diagnostic, startup_diagnostic),
            ([specific, startup], startup_diagnostic, "Native permission profile unavailable"),
            ([startup], "api_key=fixture-stderr-value", startup["message"]),
            ([generic], "Could not load native configuration", "Could not load native configuration"),
            ([specific, generic], "Internal error", "Native permission profile unavailable"),
            ([{"type": "error", "message": "Bearer fixture-json-value"}],
             "Could not start app-server", "Could not start app-server"),
            ([generic], "api_key=fixture-stderr-value", generic["message"]),
            ([generic], "x" * 131072, generic["message"]),
        )
        for events, stderr, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                cli = root / "codex"
                cli.write_text("#!" + sys.executable + "\nimport json, sys\n"
                               + "for event in " + repr(events) + ":\n"
                               + "    print(json.dumps(event), flush=True)\n"
                               + "sys.stderr.write(" + repr(stderr) + ")\nsys.exit(1)\n")
                cli.chmod(0o700)
                result = execute_turn(str(cli), root, dict(os.environ), self.task,
                                      self.request["expected_sha"], lambda: True)
                self.assertEqual(result["provider_error"], expected)
                self.assertEqual(result["cli_exit_code"], 1)
                self.assertTrue(result["cleanup_verified"])
                self.assertFalse(result["effects_reconciled"])

    @unittest.skipUnless(sys.platform == "linux", "Linux process ownership")
    def test_turn_collects_buffered_stderr_during_protocol_failure_and_cancellation(self):
        from project_os_bridge.codex_provider import execute_turn
        for cancelled, stderr, expected in (
            (False, "Native configuration rejected", "Native configuration rejected"),
            (False, "Bearer fixture-private-value", "[OMITTED: PRIVATE_OR_UNBOUNDED]"),
            (False, "x" * 4097, "[OMITTED: STDERR_LIMIT]"),
            (False, "x" * 131072, "[OMITTED: STDERR_LIMIT]"),
            (True, "Codex stopped while loading configuration", "Codex stopped while loading configuration"),
        ):
            with (
                self.subTest(cancelled=cancelled, stderr_size=len(stderr), expected=expected),
                tempfile.TemporaryDirectory() as folder,
            ):
                root = Path(folder)
                cli = root / "codex"
                cli.write_text("#!" + sys.executable + "\n" + f"""
import os
from pathlib import Path
import signal
import time

def stop(*_):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.write(2, {stderr.encode()!r})
    raise SystemExit(1)

signal.signal(signal.SIGTERM, stop)
Path("ready").write_text(str(os.getpid()))
if not {cancelled!r}:
    os.write(1, b'{{broken fixture-output}}\\n')
time.sleep(30)
""")
                cli.chmod(0o700)
                ready = root / "ready"
                result = execute_turn(str(cli), root, dict(os.environ), self.task,
                                      self.request["expected_sha"], lambda: not (cancelled and ready.exists()))
                self.assertEqual(result["provider_error"], expected)
                self.assertEqual(result["reason"], "CODEX_STOPPED" if cancelled else "CODEX_PROTOCOL_OR_PROCESS_FAILED")
                self.assertTrue(result["cleanup_verified"])
                self.assertTrue(result["process_group_stopped"])
                self.assertTrue(result["descendants_stopped"])
                self.assertFalse(result["effects_reconciled"])
                self.assertFalse(Path("/proc", ready.read_text()).exists())

    def test_turn_has_no_execution_deadline(self):
        from project_os_bridge.codex_provider import execute_turn
        with patch("project_os_bridge.codex_provider._Child") as cls:
            child = cls.return_value
            child.event.side_effect = [{"type": "turn.completed"}, None]
            child.process.wait.return_value = 0
            child.stop.return_value = True
            with patch("project_os_bridge.codex_provider.time.monotonic", return_value=1800):
                result = execute_turn("/fixture/codex", Path("/fixture"), {}, self.task,
                                      self.request["expected_sha"], lambda: True)
            self.assertEqual(result["exit_code"], 0)
            self.assertTrue(result["effects_reconciled"])
            self.assertTrue(all(call.args[0] is None for call in child.event.call_args_list))

    def test_clean_failed_turn_reports_unreviewed_external_outcome(self):
        from project_os_bridge.codex_provider import execute_turn
        with patch("project_os_bridge.codex_provider._Child") as cls:
            child = cls.return_value
            child.event.side_effect = [
                {"type": "item.completed", "item": {"type": "agent_message", "text": "Branch creation denied"}},
                {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 128}},
                {"type": "turn.failed", "error": {"message": "Operation not permitted"}}, None]
            child.process.wait.return_value = 2
            child.stop.return_value = True
            result = execute_turn("/fixture/codex", Path("/fixture"), {}, self.task,
                                  self.request["expected_sha"], lambda: True)
        self.assertEqual(result["exit_code"], 2)
        self.assertTrue(result["descendants_stopped"])
        self.assertFalse(result["effects_reconciled"])
        self.assertEqual(result["reason"], "CODEX_TURN_FAILED")
        self.assertEqual(result["cli_exit_code"], 2)
        self.assertEqual(result["agent_message"], "Branch creation denied")
        self.assertEqual(result["provider_error"], "Operation not permitted")
        self.assertEqual(result["command_exit_codes"], [128])

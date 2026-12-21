"""Cloudflare token and publication tests using a temporary home and Wrangler fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import threading
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_administration import ROOT, selector, setup, tui


TOKEN = "synthetic-fixture-token"
A, B = "a" * 32, "b" * 32


def target(account=A, worker="same"):
    return ["--account", account, "--worker", worker]


class CloudflareSetup(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.ui = Mock()
        self.ui.confirm.return_value = True
        self.config = self.home / "publish.json"
        self.config.write_text('{"name":"same","main":"dist/index.js"}')
        managed = setup.provider_directory()
        self.assertTrue(setup.owned_directory(managed, create=True, private=True))
        self.wrangler = managed / "npm/bin/wrangler"
        self.wrangler.parent.mkdir(parents=True)
        self.wrangler.write_text("#!/bin/sh\n")
        self.wrangler.chmod(0o700)

    def test_token_rotation_keeps_previous_on_failure_and_disconnect_leaves_oauth_alone(self):
        session = self.home / ".config/.wrangler/config/default.toml"
        session.parent.mkdir(parents=True)
        session.write_text("existing native session")
        self.ui.entry.side_effect = [TOKEN, "", "rejected-fixture", ""]
        with patch.object(setup, "cloudflare_api", side_effect=[
            ({"status": "active"}, None), (None, "cloudflare_restricted"), (None, "cloudflare_rejected"),
        ]):
            self.assertTrue(setup.configure_cloudflare(self.ui, reconnect=False))
            self.assertFalse(setup.configure_cloudflare(self.ui, reconnect=True))
        path = setup.cloudflare_token_path()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(setup.read_cloudflare_token(), (TOKEN, None))
        self.assertNotIn(TOKEN, str(self.ui.show.call_args_list))
        self.assertTrue(setup.native_disconnect("Cloudflare", setup.NATIVE["Cloudflare"], self.ui, root=ROOT))
        self.assertFalse(path.exists())
        self.assertEqual(session.read_text(), "existing native session")

    def register(self, account, token=TOKEN):
        path = setup.cloudflare_token_path(account)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(json.dumps({"token": token, "account": None if account == "default" else account}))
        return path

    def test_menu_and_inventory_are_local_and_each_row_has_its_own_actions(self):
        for key in ("default", A, B):
            self.register(key)
        ui = self.ui
        ui.menu.side_effect = ["account:" + A, "back", "account:" + B, "back", "account:default", "back", "back"]
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "read_cloudflare_token", side_effect=AssertionError),
              redirect_stdout(io.StringIO()) as output):
            tui.Administration(selector, setup, ui=ui).native("Cloudflare")
            self.assertEqual(setup.cloudflare_command(["--accounts"]), 0)
            self.assertEqual(set(json.loads(output.getvalue())), {"default", A, B})
            self.assertEqual(setup.cloudflare_command(["--verify"]), 1)
        menus = ui.menu.call_args_list
        self.assertIn("add", dict(menus[0].args[1]))
        for key in ("default", A, B):
            self.assertIn("account:" + key, dict(menus[0].args[1]))
        for action in menus[1:6:2]:
            self.assertEqual(list(dict(action.args[1])), ["verify", "repair", "disconnect", "back"])
        self.assertNotIn(TOKEN, str(menus))

    def test_homonymous_workers_in_parallel_and_rotation_during_read(self):
        first = self.register(A)
        second = self.register(B, "token-b")
        original = first.read_bytes()
        ready, finish = threading.Event(), threading.Event()
        barrier = threading.Barrier(2)
        def api(endpoint, token):
            if endpoint.endswith("/tokens/verify"):
                if token != "replacement":
                    barrier.wait(timeout=5)
                    if token == "token-b":
                        ready.set()
                        self.assertTrue(finish.wait(5))
                return {"status": "active"}, None
            account = {TOKEN: A, "token-b": B}[token]
            self.assertEqual(endpoint, f"/accounts/{account}/workers/scripts/same/deployments")
            return {"deployments": []}, None
        with (patch.object(setup, "cloudflare_api", side_effect=api),
              patch.object(setup.subprocess, "run", side_effect=AssertionError),
              redirect_stdout(io.StringIO()) as output, ThreadPoolExecutor(max_workers=2) as pool):
            jobs = [pool.submit(setup.cloudflare_command, target(key) + ["--verify"]) for key in (A, B)]
            try:
                self.assertTrue(ready.wait(5))
                self.ui.entry.return_value = "replacement"
                self.ui.menu.return_value = "account"
                self.assertTrue(setup.configure_cloudflare(self.ui, reconnect=True, profile=B))
                self.assertEqual(setup.read_cloudflare_token(B), ("replacement", B))
                self.assertTrue(setup.native_disconnect("Cloudflare", {}, self.ui, root=ROOT, account=B))
            finally:
                finish.set()
            self.assertEqual([j.result() for j in jobs], [0, 0])
        self.assertEqual(output.getvalue().count("CLOUDFLARE_WORKER_VERIFIED"), 2)
        self.assertFalse(second.exists())
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(list(first.parent.iterdir()), [first])

    def test_cancel_duplicate_stale_and_missing_never_use_default(self):
        path = self.register("default")
        old = path.read_bytes()
        self.ui.menu.return_value = "account"
        self.ui.entry.side_effect = [A, TOKEN, A, "", "replacement"]
        with patch.object(setup, "cloudflare_api", return_value=({"status": "active"}, None)) as api:
            self.assertTrue(setup.configure_cloudflare(self.ui, reconnect=False, profile=None))
            self.assertFalse(setup.configure_cloudflare(self.ui, reconnect=False, profile=None))
            self.assertIsNone(setup.configure_cloudflare(self.ui, reconnect=True, profile=A))
            api.assert_called_once()
            def concurrent(*_):
                self.register(A, "newer-token")
                return {"status": "active"}, None
            api.side_effect = concurrent
            self.assertFalse(setup.configure_cloudflare(self.ui, reconnect=True, profile=A))
            self.assertEqual(setup.read_cloudflare_token(A), ("newer-token", A))
            api.reset_mock()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(setup.cloudflare_command(target(B) + ["--verify"]), 1)
            api.assert_not_called()
        self.assertEqual(path.read_bytes(), old)

    def test_environment_and_config_disagreement_before_dispatch(self):
        self.register(A)
        self.config.write_text(json.dumps({"name": "same", "account_id": A, "env": {"test": {}, "prod": {"name": "live"}}}))
        config = "--config=" + str(self.config)
        with (patch.object(setup, "cloudflare_api") as api, patch.object(setup.subprocess, "run") as run,
              redirect_stdout(io.StringIO())):
            for scope in (target(B, "same-test"), target(A), target(A, "live")):
                for action in (["--verify"], ["versions", "upload", "--no-bundle"], ["versions", "deploy"]):
                    self.assertEqual(setup.cloudflare_command(scope + action + [config, "--env=test"]), 1)
            run.assert_not_called()
            api.assert_not_called()
            api.side_effect = [({"status": "active"}, None), ({"deployments": []}, None)]
            self.assertEqual(setup.cloudflare_command(target(A, "same-test") + ["--verify", config, "--env=test"]), 0)
            self.assertIn("/same-test/deployments", api.call_args.args[0])
            run.assert_not_called()

    def test_user_token_must_cover_selected_account_before_replacement(self):
        path = self.register(A)
        original = path.read_bytes()
        self.ui.menu.return_value = "user"
        self.ui.entry.return_value = "new-user-token"
        with patch.object(setup, "cloudflare_api", side_effect=[
                ({"status": "active"}, None), (None, "cloudflare_restricted"),
                ({"status": "active"}, None), ([], None), (None, "cloudflare_restricted")]) as api:
            self.assertFalse(setup.configure_cloudflare(self.ui, reconnect=True, profile=A))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(api.call_args.args[0], f"/accounts/{A}/workers/scripts")
            self.assertTrue(setup.configure_cloudflare(self.ui, reconnect=True, profile=A))
            self.assertEqual(setup.read_cloudflare_token(A), ("new-user-token", None))
        self.assertNotIn("new-user-token", str(self.ui.show.call_args_list))

    def test_parent_config_mismatch_and_bound_default_rejected(self):
        folder = self.home / "app"
        folder.mkdir()
        (self.home / "wrangler.toml").write_text(f'name = "same"\naccount_id = "{B}"')
        with (patch.object(Path, "cwd", return_value=folder),
              patch.object(setup, "cloudflare_api") as api, patch.object(setup.subprocess, "run") as run):
            self.assertEqual(setup.cloudflare_command(target() + ["versions", "deploy", "--yes"]), 1)
            run.assert_not_called()
            with patch.object(setup, "read_cloudflare_token", return_value=(TOKEN, A)):
                self.assertEqual(setup.cloudflare_command(["--default"] + target(B) + ["--verify"]), 1)
            api.assert_not_called()

    def test_http_errors_do_not_print_provider_responses(self):
        for status, reason in ((401, "rejected"), (403, "restricted"), (404, "missing")):
            error = setup.urllib.error.HTTPError("https://example.invalid", status, TOKEN, {}, io.BytesIO())
            with patch.object(setup.urllib.request, "build_opener") as build:
                build.return_value.open.side_effect = error
                self.assertEqual(setup.cloudflare_api("/deployments", TOKEN), (None, "cloudflare_" + reason))

    def test_access_diagnostics(self):
        self.register(A)
        with redirect_stdout(io.StringIO()) as output, patch.object(setup, "cloudflare_api") as api:
            for failure in ("cloudflare_rejected", "cloudflare_restricted", "cloudflare_missing"):
                api.side_effect = ([(None, failure)] if failure == "cloudflare_rejected" else
                                   [({"status": "active"}, None), (None, failure)])
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(setup.cloudflare_command(target() + ["--verify"]), 1)
                self.assertIn(setup.CLOUDFLARE_VERIFICATION[failure], err.getvalue() + output.getvalue())
                self.assertNotIn(TOKEN, err.getvalue() + output.getvalue())

    def test_no_token_for_dry_run_and_no_native_target_overrides(self):
        with (patch.object(setup, "read_cloudflare_token", side_effect=AssertionError),
              patch.object(setup.subprocess, "run") as run):
            run.side_effect = [subprocess.CompletedProcess([], 0, "4.175.0"),
                               subprocess.CompletedProcess([], 0, "--config --no-bundle --env-file --no-autoconfig"),
                               subprocess.CompletedProcess([], 0)]
            self.assertEqual(setup.cloudflare_command(target() + ["deploy", "--no-bundle", "--dry-run",
                                                                   "--config=" + str(self.config)]), 0)
            self.assertNotIn("CLOUDFLARE_API_TOKEN", run.call_args.kwargs["env"])
            for option in ("--name=other", "--cwd=/tmp", "--profile=other", "--env-file=x", "--account=" + B):
                self.assertEqual(setup.cloudflare_command(target() + ["versions", "deploy", option]), 1)
            self.assertEqual(run.call_count, 3)

    def test_cloudflare_rejects_unsafe_token_file(self):
        path = setup.cloudflare_token_path()
        path.parent.mkdir(parents=True)
        source = self.home / "unrelated"
        source.write_text(json.dumps({"token": TOKEN, "account": None}))
        path.symlink_to(source)
        with self.assertRaises(PermissionError):
            setup.read_cloudflare_token()
        self.assertTrue(source.exists())

    def test_publication_keeps_token_out_of_probe_and_argv(self):
        def wrangler(args, **options):
            if args[-1] == "--version":
                self.assertNotIn("CLOUDFLARE_API_TOKEN", options["env"])
                self.assertEqual(options["env"]["HOME"], str(options["cwd"]))
                self.assertNotEqual(options["cwd"], self.home)
                return subprocess.CompletedProcess(args, 0, "4.222.0\n")
            if args[-1] == "--help":
                self.assertNotIn("CLOUDFLARE_API_TOKEN", options["env"])
                return subprocess.CompletedProcess(args, 0, "--env-file --config --bundle --autoconfig")
            self.assertNotIn(TOKEN, " ".join(args))
            self.assertIn("--no-bundle", args)
            self.assertIn("--no-autoconfig", args)
            self.assertEqual(args[-1], "--env-file=/dev/null")
            self.assertEqual(options["env"]["CLOUDFLARE_API_TOKEN"], TOKEN)
            self.assertEqual(options["env"]["CLOUDFLARE_ACCOUNT_ID"], A)
            self.assertNotIn("CF_API_TOKEN", options["env"])
            self.assertEqual(options["env"]["WRANGLER_WRITE_LOGS"], "false")
            return subprocess.CompletedProcess(args, 0)

        with (patch.dict(os.environ, {"CF_API_TOKEN": "ambient-fixture", "PATH": str(self.home)}),
              patch.object(setup.subprocess, "run", side_effect=wrangler) as run,
              patch.object(setup, "read_cloudflare_token", return_value=(TOKEN, None))):
            self.assertEqual(setup.cloudflare_command(target() + ["deploy", f"--config={self.config}", "--no-bundle"]), 0)
            self.assertEqual(os.environ["PATH"], str(self.home))
        self.assertEqual(run.call_count, 3)
        for call in run.call_args_list:
            self.assertEqual(call.args[0][0], str(self.wrangler))
            self.assertNotIn(str(self.home), call.kwargs["env"]["PATH"].split(os.pathsep))

    def test_autoconfig_capability_is_required_only_for_deploy(self):
        # Official Wrangler versions upload help does not expose autoconfig.
        def wrangler(args, **options):
            if args[-1] == "--version":
                return subprocess.CompletedProcess(args, 0, "4.173.1")
            if args[-1] == "--help":
                self.assertNotIn("CLOUDFLARE_API_TOKEN", options["env"])
                return subprocess.CompletedProcess(args, 0, "--env-file --config --bundle")
            self.assertNotIn("--no-autoconfig", args)
            self.assertEqual(options["env"]["CLOUDFLARE_API_TOKEN"], TOKEN)
            return subprocess.CompletedProcess(args, 0)
        with (patch.object(setup.subprocess, "run", side_effect=wrangler) as run,
              patch.object(setup, "read_cloudflare_token", return_value=(TOKEN, None)) as token):
            self.assertEqual(setup.cloudflare_command(target() + ["deploy", f"--config={self.config}", "--no-bundle"]), 1)
            token.assert_not_called()
            self.assertEqual(setup.cloudflare_command(target() + ["versions", "upload", f"--config={self.config}",
                                                        "--no-bundle"]), 0)
            token.assert_called_once()
            self.assertEqual(run.call_count, 5)

    def test_publication_capability_prefixes_do_not_release_token(self):
        for command in (["deploy"], ["versions", "upload"]):
            for bad, correct in (("--env-file-name", "--env-file"), ("--config-extra", "--config"),
                                 ("--bundle-mode", "--bundle"), ("--autoconfig-extra", "--autoconfig")):
                if correct == "--autoconfig" and command[0] != "deploy":
                    continue
                help_text = "--env-file --config --bundle --autoconfig".replace(correct, bad)
                with (self.subTest(command=command, bad=bad),
                      patch.object(setup.subprocess, "run", side_effect=[
                          subprocess.CompletedProcess([], 0, "4.173.1"),
                          subprocess.CompletedProcess([], 0, help_text)]) as run,
                      patch.object(setup, "read_cloudflare_token") as token):
                    self.assertEqual(setup.cloudflare_command(target() + [*command, "--no-bundle", f"--config={self.config}"]), 1)
                    token.assert_not_called()
                    self.assertEqual(run.call_count, 2)

    def test_unverified_wrangler_never_receives_the_token(self):
        workspace = self.home / "project"
        workspace.mkdir()
        executable = workspace / "wrangler"
        self.wrangler.rename(executable)
        self.wrangler.symlink_to(executable)
        with (patch.dict(os.environ, {"PATH": str(workspace)}),
              patch.object(setup, "read_cloudflare_token", return_value=(TOKEN, None)) as token,
              patch.object(setup.subprocess, "run") as run):
            self.assertEqual(setup.cloudflare_command(target() + ["deploy", f"--config={self.config}", "--no-bundle"]), 1)
        token.assert_not_called()
        run.assert_not_called()

    def test_missing_token_never_launches_operation_or_falls_back_to_oauth(self):
        with (patch.object(setup.subprocess, "run", return_value=subprocess.CompletedProcess(
                  [], 0, "  --env-file   load path")) as run):
            self.assertEqual(setup.cloudflare_command(target() + ["versions", "list"]), 1)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], [str(self.wrangler), "--help"])

    def test_publication_refuses_build_override_duplicate_keys_and_other_execution_routes(self):
        args = ["versions", "upload", "--no-bundle", f"--config={self.config}"]
        with (patch.object(setup, "read_cloudflare_token") as token,
              patch.object(setup.subprocess, "run") as run):
            for content in ('{"env":{"prod":{"build":{"command":"fixture"}}}}',
                            '{"main":"one","main":"two"}',
                            '{"unsafe":{"capnp":{"source_schemas":["fixture"]}}}',
                            '{"site":{"bucket":"dist"}}'):
                with self.subTest(content=content):
                    self.config.write_text(content)
                    self.assertEqual(setup.cloudflare_command(target() + args), 1)
            for rejected in (["dev"], ["versions", "list", "--env-file=x"],
                             ["deploy", f"--config={self.config}"], [*args, "--cwd", "/fixture"]):
                self.assertEqual(setup.cloudflare_command(target() + rejected), 1)
        token.assert_not_called()
        run.assert_not_called()

    def test_publication_requires_reviewed_version_and_rechecks_config(self):
        args = ["versions", "upload", "--no-bundle", f"--config={self.config}"]

        def change_config(args, **__):
            if args[-1] == "--help":
                return subprocess.CompletedProcess([], 0, "--env-file --config --bundle --autoconfig")
            self.config.write_text('{"name":"same","main":"changed.js"}')
            return subprocess.CompletedProcess([], 0, "4.171.0")

        with (patch.object(setup, "read_cloudflare_token", return_value=(TOKEN, None)) as token,
              patch.object(setup.subprocess, "run", return_value=subprocess.CompletedProcess(
                  [], 0, "5.0.0")) as run):
            self.assertEqual(setup.cloudflare_command(target() + args), 1)
            token.assert_not_called()
            run.side_effect = change_config
            self.assertEqual(setup.cloudflare_command(target() + args), 1)
        self.assertEqual(run.call_count, 3)

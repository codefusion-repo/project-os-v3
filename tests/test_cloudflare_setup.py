"""Cloudflare token and publication tests using a temporary home and Wrangler fixtures."""
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_administration import ROOT, setup


TOKEN = "synthetic-fixture-token"


class CloudflareSetup(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.ui = Mock()
        self.ui.confirm.return_value = True
        self.config = self.home / "publish.json"
        self.config.write_text('{"main":"dist/index.js"}')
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
            self.assertNotIn("CF_API_TOKEN", options["env"])
            self.assertEqual(options["env"]["WRANGLER_WRITE_LOGS"], "false")
            return subprocess.CompletedProcess(args, 0)

        with (patch.dict(os.environ, {"CF_API_TOKEN": "ambient-fixture", "PATH": str(self.home)}),
              patch.object(setup.subprocess, "run", side_effect=wrangler) as run,
              patch.object(setup, "read_cloudflare_token", return_value=(TOKEN, None))):
            self.assertEqual(setup.cloudflare_command(["deploy", f"--config={self.config}", "--no-bundle"]), 0)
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
            self.assertEqual(setup.cloudflare_command(["deploy", f"--config={self.config}", "--no-bundle"]), 1)
            token.assert_not_called()
            self.assertEqual(setup.cloudflare_command(["versions", "upload", f"--config={self.config}",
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
                    self.assertEqual(setup.cloudflare_command([*command, "--no-bundle", f"--config={self.config}"]), 1)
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
            self.assertEqual(setup.cloudflare_command(["deploy", f"--config={self.config}", "--no-bundle"]), 1)
        token.assert_not_called()
        run.assert_not_called()

    def test_missing_token_never_launches_operation_or_falls_back_to_oauth(self):
        with (patch.object(setup.subprocess, "run", return_value=subprocess.CompletedProcess(
                  [], 0, "  --env-file   load path")) as run):
            self.assertEqual(setup.cloudflare_command(["versions", "list"]), 1)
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
                    self.assertEqual(setup.cloudflare_command(args), 1)
            for rejected in (["dev"], ["versions", "list", "--env-file=x"],
                             ["deploy", f"--config={self.config}"], [*args, "--cwd", "/fixture"]):
                self.assertEqual(setup.cloudflare_command(rejected), 1)
        token.assert_not_called()
        run.assert_not_called()

    def test_publication_requires_reviewed_version_and_rechecks_config(self):
        args = ["versions", "upload", "--no-bundle", f"--config={self.config}"]

        def change_config(args, **__):
            if args[-1] == "--help":
                return subprocess.CompletedProcess([], 0, "--env-file --config --bundle --autoconfig")
            self.config.write_text('{"main":"changed.js"}')
            return subprocess.CompletedProcess([], 0, "4.171.0")

        with (patch.object(setup, "read_cloudflare_token", return_value=(TOKEN, None)) as token,
              patch.object(setup.subprocess, "run", return_value=subprocess.CompletedProcess(
                  [], 0, "5.0.0")) as run):
            self.assertEqual(setup.cloudflare_command(args), 1)
            token.assert_not_called()
            run.side_effect = change_config
            self.assertEqual(setup.cloudflare_command(args), 1)
        self.assertEqual(run.call_count, 3)

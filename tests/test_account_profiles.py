"""All providers use fixtures. These tests never authenticate to a service."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import Mock, patch

from test_administration import ROOT, setup, tui, selector


accounts = setup.account_profiles()
SECRET = "synthetic-test-credential"
RESPONSES = {
    "github": "fixture-user",
    "codex": "Logged in using ChatGPT",
    "supabase": "[]",
    "vercel": "fixture-user",
    "cloudflare": '{"loggedIn":true,"email":"fixture@example.invalid"}',
    "netlify": '{"id":"fixture","email":"fixture@example.invalid"}',
    "firebase": '{"status":"success","result":[]}',
    "infisical": '{"sessions":[{"principalType":"user","status":"authenticated",'
                 '"verification":{"state":"verified"},"email":"fixture@example.invalid"}]}',
    "resend": '{"verification":"query_restricted","identity":"fixture@example.invalid"}',
    "drive": '{"identity":"fixture-permission"}',
    "aws": '{"Arn":"arn:aws:iam::000000000000:user/fixture"}',
    "oci": '{"data":"test-namespace"}',
    "gcloud": "fixture@example.invalid",
}


def result(code=0, output=""):
    return subprocess.CompletedProcess([], code, stdout=output, stderr="")


class AccountProfiles(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.registry = accounts.Profiles(setup, ROOT)
        self.ui = Mock()
        self.ui.menu.side_effect = lambda _, rows, **kw: rows[0][0]
        self.ui.guide.return_value = True
        self.ui.entry.return_value = "fixture-secondary"
        self.enterContext(patch.object(sys.stdin, "isatty", return_value=True))
        directory = setup.drive_import_directory()
        (directory / "fixture.json").touch(mode=0o600)
        self.enterContext(patch.object(setup, "bridge_runtime", return_value=Path(sys.executable)))

    def native(self, command, key, home, *, setup=False, capture=False, extra=None):
        if setup:
            # Profile-local simulated credential. Never access real CLI state.
            (home / "test-credential").write_text(SECRET)
            if key == "oci":
                (home / ".oci").mkdir()
                (home / ".oci/config").write_text("[DEFAULT]\nuser=ocid1.user.oc1..fixture\n")
        if key == "firebase" and "login:list" in command:
            return result(output='{"result":[{"user":{"email":"fixture@example.invalid"}}]}')
        return result(output=RESPONSES[key] if capture else "")

    def connect(self, key):
        before = {profile for profile, _ in self.registry.list(key)}
        self.assertTrue(self.registry.configure(key, self.ui))
        return next(profile for profile, _ in self.registry.list(key) if profile not in before)

    def test_inventory_configure_verify_and_disconnect_every_integration(self):
        self.assertEqual({row[0] for row in accounts.ACCOUNTS.values()},
                         set(setup.INTEGRATIONS) - {"ADB", "Local Bridge"})
        with patch.object(accounts, "child", side_effect=self.native):
            for key in accounts.ACCOUNTS:
                with self.subTest(key=key):
                    profile = self.connect(key)
                    self.assertEqual(self.registry.invoke(key, profile, ["--verify"]), 0)
                    self.assertNotIn(SECRET, repr(self.registry.list(key)))
                    self.assertEqual((self.registry.directory(key) / profile).stat().st_mode & 0o777, 0o700)
                    self.registry.disconnect(key, profile)
                    self.assertEqual(self.registry.list(key), [])
                    with self.assertRaises(OSError):
                        self.registry.invoke(key, profile, ["--verify"])

    def test_reconnect_failure_and_cancel_preserve_the_original(self):
        with patch.object(accounts, "child", side_effect=self.native):
            first = self.connect("github")
            second = self.connect("github")
        parent = self.registry.directory("github") / first
        before = sorted(parent.iterdir())
        with patch.object(accounts, "child", return_value=result(1)):
            self.assertFalse(self.registry.configure("github", self.ui, first))
            self.assertFalse(self.registry.configure("github", self.ui))
        with patch.object(accounts, "child", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.registry.configure("github", self.ui, first)
        self.assertEqual(sorted(parent.iterdir()), before)
        self.assertEqual(len(self.registry.list("github")), 2)
        with patch.object(accounts, "child", side_effect=self.native):
            self.assertTrue(self.registry.configure("github", self.ui, first))
        self.assertNotEqual(sorted(parent.iterdir()), before)
        self.assertIn(second, dict(self.registry.list("github")))

    def test_explicit_selection_and_two_concurrent_processes(self):
        with patch.object(accounts, "child", side_effect=self.native):
            first, second = (self.connect("github") for _ in range(2))
        executable = self.home / "check-profile"
        executable.write_text(
            '#!/bin/sh\n[ -z "$GH_TOKEN" ] && [ -z "$AWS_ACCESS_KEY_ID" ] && '
            '[ -z "$OPENAI_API_KEY" ] && [ -f "$HOME/test-credential" ] && '
            '[ "$GH_CONFIG_DIR" = "$HOME/.config/gh" ]\n')
        executable.chmod(0o700)
        barrier = Barrier(2)
        homes = set()
        native_child = accounts.child

        def invoke(command, key, home, **kwargs):
            if kwargs.get("capture"):
                return self.native(command, key, home, **kwargs)
            homes.add(home)
            barrier.wait(timeout=4)
            return native_child([str(executable)], key, home, **kwargs)

        with patch.dict(os.environ, GH_TOKEN=SECRET, AWS_ACCESS_KEY_ID=SECRET, OPENAI_API_KEY=SECRET):
            with patch.object(accounts, "child", side_effect=invoke) as child:
                with ThreadPoolExecutor(max_workers=2) as jobs:
                    statuses = list(jobs.map(lambda profile: self.registry.invoke("github", profile, ["issue", "list"]),
                                             (first, second)))
                self.assertEqual(statuses, [0, 0])
                self.assertEqual(len(homes), 2)
                child.reset_mock()
                with self.assertRaises(OSError):
                    self.registry.invoke("github", "f" * 32, ["issue", "list"])
                with self.assertRaises(ValueError):
                    self.registry.invoke("github", first, ["auth", "token"])
                self.assertEqual(child.call_count, 0)

    def test_failed_verification_does_not_launch_operation(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("aws")
        for verified in (result(1), result(output='{"Arn":"arn:aws:iam::000000000000:user/other"}')):
            with patch.object(accounts, "child", return_value=verified) as child:
                with self.assertRaises(ValueError):
                    self.registry.invoke("aws", profile, ["s3", "ls"])
                self.assertTrue(child.call_args.kwargs["capture"])
                self.assertEqual(child.call_count, 1)

    def test_permissions_and_lock_do_not_touch_original_session(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
        parent = self.registry.directory("github") / profile
        active, release = Event(), Event()

        def running():
            with self.registry.open("github", profile):
                active.set()
                self.assertTrue(release.wait(4))

        with ThreadPoolExecutor(max_workers=1) as jobs:
            future = jobs.submit(running)
            self.assertTrue(active.wait(4))
            try:
                with self.assertRaises(BlockingIOError):
                    self.registry.disconnect("github", profile)
            finally:
                release.set()
            future.result()
        meta = parent / "current.json"
        meta.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.registry.invoke("github", profile, ["--verify"])
        meta.unlink()
        outside = self.home / "outside.json"
        outside.write_text("{}")
        meta.symlink_to(outside)
        with self.assertRaises(OSError):
            self.registry.invoke("github", profile, ["--verify"])
        self.assertTrue(outside.exists())

    def test_aws_key_setup_uses_hidden_input_and_private_native_file(self):
        self.ui.menu.side_effect = ["keys"]
        self.ui.entry.side_effect = ["ASIA" + "0" * 16, "fixtureSecretNotARealCredential", "fixtureSessionToken"]
        with patch.object(accounts, "child", side_effect=self.native) as child:
            profile = self.connect("aws")
        self.assertTrue(all(call.kwargs["secret"] for call in self.ui.entry.call_args_list))
        self.assertEqual(child.call_count, 1)
        with self.registry.open("aws", profile) as path:
            home, _, _, _ = self.registry.read(path)
            credentials = home / ".aws/credentials"
            self.assertEqual(credentials.stat().st_mode & 0o777, 0o600)
            self.assertIn("aws_session_token = fixtureSessionToken", credentials.read_text())
        self.assertNotIn("fixtureSessionToken", repr(self.registry.list("aws")))

    def test_infisical_machine_uses_only_selected_credentials(self):
        self.ui.menu.side_effect = ["machine", "https://app.infisical.com"]
        self.ui.entry.side_effect = ["fixture-client", SECRET]
        status = result(output='{"sessions":[{"principalType":"machine-identity","identity":{"id":"fixture"}}]}')
        with patch.object(setup, "infisical_access", return_value=("https://app.infisical.com", SECRET)) as auth, \
                patch.object(accounts, "child", side_effect=[status, status, result()]) as child:
            profile = self.connect("infisical")
            self.assertFalse(setup.infisical_machine_path().exists())
            self.assertEqual(self.registry.invoke("infisical", profile, ["secrets", "list"]), 0)
            self.assertEqual(child.call_args.kwargs["extra"]["INFISICAL_TOKEN"], SECRET)
            self.assertNotIn(SECRET, child.call_args.args)
            self.assertEqual(auth.call_count, 2)

    def test_tui_lists_accounts_and_returns(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
        admin = tui.Administration(selector, setup, ui=self.ui)
        self.ui.menu.reset_mock()
        self.ui.menu.side_effect = [profile, "verify", "back", "back"]
        with patch.object(accounts, "child", side_effect=self.native):
            admin.account_menu(accounts, "github")
        rows = self.ui.menu.call_args_list[0].args[1]
        self.assertIn((profile, "fixture-user · " + profile[:8]), rows)
        self.assertTrue(self.ui.command_result.called)

    def test_selector_account_cli_end_to_end_with_fake_gh(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        executable = bin_dir / "gh"
        executable.write_text(
            '#!/bin/sh\n[ -z "$GH_TOKEN" ] && [ -f "$HOME/test-credential" ] || exit 9\n'
            'case "$1" in api) printf "fixture-user\\n" ;; issue) printf "fixture-issue\\n" ;; *) exit 8 ;; esac\n')
        executable.chmod(0o700)
        environment = {**os.environ, "HOME": str(self.home), "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                       "GH_TOKEN": SECRET}
        command = [sys.executable, str(ROOT / "tools/select.py"), "accounts"]
        listed = subprocess.run([*command, "list", "github"], env=environment, capture_output=True, text=True)
        self.assertEqual((listed.returncode, listed.stdout), (0, f"github\t{profile}\tfixture-user\n"))
        used = subprocess.run([*command, "run", "github", profile, "issue", "list"],
                              env=environment, capture_output=True, text=True)
        self.assertEqual((used.returncode, used.stdout), (0, "fixture-issue\n"))
        bad = subprocess.run([*command, "run", "github", "missing", "issue", "list"],
                             env=environment, capture_output=True, text=True)
        self.assertEqual((bad.returncode, bad.stdout), (1, ""))
        self.assertNotIn(SECRET, used.stdout + used.stderr + listed.stdout + listed.stderr + bad.stderr)

    def test_cloud_install_success_with_official_command_fixtures(self):
        self.ui.confirm.return_value = True
        for key, tool in (("aws", "aws"), ("oci", "oci"), ("gcloud", "gcloud")):
            with self.subTest(key=key):
                target = setup.provider_directory() / key

                def fake_download(url, location):
                    self.assertTrue(url.startswith(("https://awscli.amazonaws.com/", "https://dl.google.com/")))
                    location.write_bytes(b"cloud-archive-fixture")

                def fake_run(command, **kwargs):
                    executable = Path(command[0])
                    self.assertNotIn("sudo", command)
                    if command[-1] == "--version":
                        self.assertEqual(executable, target / "bin" / tool)
                        return result(output="aws-cli/2.0.0" if key == "aws" else "fixture version")
                    if key == "oci" and command[1:3] == ["-m", "venv"]:
                        (target / "bin").mkdir()
                    elif key == "gcloud":
                        self.assertEqual(command[:2], ["tar", "-xzf"])
                        (Path(command[-1]) / "google-cloud-sdk").mkdir()
                    elif key == "aws":
                        self.assertEqual(kwargs["env"]["XDG_BIN_HOME"], str(target / "bin"))
                    else:
                        self.assertEqual(command[-2:], ["install", "oci-cli==3.97.1"])
                    return result()

                digest = accounts.hashlib.sha256(b"cloud-archive-fixture").hexdigest()
                with patch.object(accounts, "download", side_effect=fake_download), \
                        patch.object(accounts.subprocess, "run", side_effect=fake_run), \
                        patch.object(accounts.platform, "machine", return_value="x86_64"), \
                        patch.dict(accounts.GCLOUD_ARCHIVE, x86_64=("x86_64", digest)):
                    self.assertTrue(accounts.install_cloud(key, setup, self.ui))
                    self.assertFalse(accounts.install_cloud(key, setup, self.ui))
                self.assertTrue(target.is_dir())

    def test_cloud_installer_failure_and_cancellation_use_private_destinations(self):
        for key in accounts.CLOUD_DOCS:
            with self.subTest(key=key):
                with patch.object(accounts, "download", side_effect=OSError), \
                        patch.object(accounts.subprocess, "run", side_effect=OSError):
                    self.assertFalse(accounts.install_cloud(key, setup, self.ui))
                self.assertFalse((setup.provider_directory() / key).exists())
        self.ui.confirm.return_value = False
        with patch.object(accounts, "download") as download:
            self.assertFalse(accounts.install_cloud("aws", setup, self.ui))
            download.assert_not_called()


if __name__ == "__main__":
    unittest.main()

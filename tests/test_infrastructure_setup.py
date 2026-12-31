"""Fixture-only coverage of optional infrastructure installation and native setup."""
from concurrent.futures import ThreadPoolExecutor
import configparser
import contextlib
import io
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_administration import ROOT, load, setup, tui, selector


OCI_REGIONS = '{"data":[{"key":"TST","name":"fixture-region-1"}]}'
CLOUD_NAMES = {"aws": "AWS CLI v2", "oci": "OCI CLI", "gcloud": "Google Cloud CLI"}


def result(output=""):
    return subprocess.CompletedProcess([], 0, stdout=output, stderr="")


class InfrastructureSetup(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.ui = Mock()
        self.ui.confirm.return_value = True
        self.sdk = setup.build_toolchains()
        self.enterContext(patch.object(setup, "build_toolchains", return_value=self.sdk))
        self.enterContext(patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}))
        if self._testMethodName.startswith("test_oci_"):
            self.ui.menu.return_value = "n"
            binary = self.home / "venv/bin/oci"
            binary.parent.mkdir(parents=True)
            binary.touch(mode=0o700)
            (binary.parents[1] / "pyvenv.cfg").touch()
            os.environ["PATH"] = f"{binary.parent}:/usr/bin:/bin"
        self.release = {"version": "2.70.1", "url": "https://fixture.invalid/cli.whl", "digest": "a" * 64}
        self.enterContext(patch.object(setup, "candidate", return_value=self.release))

    def test_aws_v1_offers_v2_only_in_free_managed_destination(self):
        native = self.home / "bin"
        native.mkdir()
        external = native / "aws"
        original = '#!/bin/sh\nprintf "aws-cli/1.42.0 fixture\\n"\n'
        external.write_text(original)
        external.chmod(0o700)
        target = setup.provider_directory() / "aws"
        admin = tui.Administration(selector, setup, ui=self.ui)

        def install(key, name, ui):
            self.assertEqual(key, "aws")
            self.assertTrue(setup.owned_directory(target.parent, create=True, private=True))
            binary = target / "bin/aws"
            target.mkdir(mode=0o700)
            binary.parent.mkdir(mode=0o700)
            binary.write_text('#!/bin/sh\nprintf "aws-cli/2.0.0 fixture\\n"\n')
            binary.chmod(0o700)
            return True

        for free in (True, False):
            with self.subTest(free=free), patch.dict(os.environ, {"PATH": str(native) + ":/usr/bin:/bin"}):
                marker = target / "owner-data"
                if not free:
                    shutil.rmtree(target)
                    target.mkdir()
                    marker.write_text("keep")
                self.ui.menu.side_effect = ["configure", "back"]
                with patch.object(setup, "install_cloud", side_effect=install) as action, \
                        patch.object(setup, "configure_aws", return_value=True) as configure, \
                        patch.object(setup, "native_verify", return_value=False):
                    admin.native("AWS CLI v2")
                self.assertEqual(action.call_count, int(free))
                self.assertEqual(configure.call_count, int(free))
                self.assertEqual(external.read_text(), original)
                if not free:
                    self.assertEqual(marker.read_text(), "keep")

    def test_aws_install_prerequisites_use_native_consent_before_mutating_target(self):
        target = setup.provider_directory() / "aws"
        self.assertTrue(setup.owned_directory(target.parent, create=True, private=True))
        target.mkdir(mode=0o700)
        (target / setup.INSTALL_MARKER).touch(mode=0o600)
        sentinel = target / "partial-fixture"
        sentinel.touch()
        for missing, request in ((("unzip",), 44), (("gpg",), 45), (("unzip", "gpg"), 46)):
            with (self.subTest(missing=missing),
                  patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1"}),
                  patch.object(setup, "ubuntu", return_value=True),
                  patch.object(shutil, "which", side_effect=lambda tool: None if tool in missing else tool),
                  patch.object(setup, "execute") as launch, patch.object(self.sdk, "metadata") as download):
                self.ui.confirm.side_effect = [True, False, True, True]
                self.assertIsNone(setup.install_cloud("aws", "AWS CLI v2", self.ui))
                with self.assertRaises(SystemExit) as exit:
                    setup.install_cloud("aws", "AWS CLI v2", self.ui)
                self.assertEqual(exit.exception.code, request)
                self.assertTrue(sentinel.exists())
                launch.assert_not_called()
                download.assert_not_called()
                # Re-entry after APT (or failure) acquires the same lock and checks PATH again.
                self.ui.confirm.side_effect = None
                with patch.dict(os.environ, {"LUCHTAR_CONSOLE": ""}):
                    self.assertFalse(setup.install_cloud("aws", "AWS CLI v2", self.ui))
                self.assertTrue(sentinel.exists())
                download.assert_not_called()
        with (patch.object(shutil, "which", side_effect=lambda tool: "/usr/bin/" + tool),
              patch.object(self.sdk, "metadata", side_effect=OSError("fixture")) as download):
            self.assertFalse(setup.install_cloud("aws", "AWS CLI v2", self.ui))
            self.assertIn("Descarga del instalador AWS", str(self.ui.show.call_args))
            download.assert_called_once()
            self.assertTrue(sentinel.exists())

    def test_aws_tui_reuses_compatible_cli_and_offers_install_for_v1_or_retry(self):
        admin = tui.Administration(selector, setup, ui=self.ui)
        target = setup.provider_directory() / "aws"
        target.mkdir(mode=0o700, parents=True)
        (target / setup.INSTALL_MARKER).touch(mode=0o600)
        for status, path, install in (
            ("AWS CLI v1", "/fixture/bin/aws", True),
            ("Ausente", None, True),
            ("Instalado", str(target / "bin/aws"), True),
            ("Instalado", "/fixture/bin/aws", False),
        ):
            with self.subTest(status=status, path=path):
                self.ui.menu.side_effect = ["configure", "back"]
                with (patch.object(setup, "native_detect", return_value=status),
                      patch.object(shutil, "which", return_value=path),
                      patch.object(setup, "install_cloud", return_value=None) as install_cloud,
                      patch.object(setup, "configure_aws", return_value=True) as configure,
                      patch.object(setup, "native_verify", return_value=False)):
                    admin.native("AWS CLI v2")
                self.assertEqual(install_cloud.call_count, int(install))
                self.assertEqual(configure.call_count, int(not install))

    def test_cloud_install_recovers_after_sigterm_with_official_command_fixtures(self):
        self.ui.confirm.return_value = True
        for key, tool in (("aws", "aws"), ("oci", "oci"), ("gcloud", "gcloud")):
            with self.subTest(key=key):
                target = setup.provider_directory() / key

                # Stop a real child after the installer entered its first
                # download or venv step. No real binaries or network are used.
                script = """
import sys, time
from unittest.mock import Mock, patch
from test_infrastructure_setup import CLOUD_NAMES, setup
def pause(*args, **kwargs):
    print("started", flush=True)
    time.sleep(60)
sdk = Mock()
sdk.metadata.return_value = b"fixture"
sdk.download.side_effect = pause if sys.argv[1] == "gcloud" else None
with (patch.object(setup, "build_toolchains", return_value=sdk),
      patch.object(setup.subprocess, "run", side_effect=pause),
      patch.object(setup, "prepare_aws_install", return_value=True)):
    setup.install_cloud(sys.argv[1], CLOUD_NAMES[sys.argv[1]], Mock(),
                        release={"version":"2.70.1", "url":"fixture.whl", "digest":"a"*64})
"""
                with subprocess.Popen([sys.executable, "-B", "-c", script, key], cwd=ROOT,
                                      env={**os.environ, "HOME": str(self.home), "PYTHONPATH": "tests"},
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as attempt:
                    try:
                        self.assertTrue(select.select([attempt.stdout], [], [], 8)[0])
                        self.assertEqual(attempt.stdout.readline().strip(), "started")
                        attempt.terminate()
                        self.assertEqual(attempt.wait(timeout=8), -signal.SIGTERM)
                    finally:
                        if attempt.poll() is None:
                            attempt.kill()
                            attempt.wait()
                if key == "gcloud":
                    self.assertFalse(target.exists())
                else:
                    self.assertTrue((target / setup.INSTALL_MARKER).is_file())

                def write_cli(path, value):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("#!/bin/sh\necho '" + value + "'\n")
                    path.chmod(0o700)

                def fake_extract(archive, folder, zipped):
                    write_cli(folder / "google-cloud-sdk/bin/gcloud", "Google Cloud SDK 2.70.1")
                    (folder / "google-cloud-sdk/VERSION").write_text("2.70.1\n")

                native_run = subprocess.run
                def fake_run(command, **kwargs):
                    self.assertNotIn("sudo", command)
                    self.assertNotIn("AWS_CLI_INSTALL_SKIP_SIGNATURE_VERIFICATION", kwargs["env"])
                    self.assertNotEqual(kwargs["env"]["HOME"], str(self.home))
                    if command[-1] == "--version":
                        return native_run(command, **kwargs)
                    if key == "oci" and "venv" in command:
                        for name in ("python", "python3", "pip"):
                            write_cli(target / "bin" / name, "fixture")
                    elif key == "aws":
                        self.assertEqual(kwargs["env"]["XDG_BIN_HOME"], str(target / "bin"))
                        self.assertEqual(command[-2:], ["--version", "2.70.1"])
                        binary = target / "aws-cli/v2/current/aws"
                        write_cli(binary, "aws-cli/2.70.1")
                        (target / "bin").mkdir()
                        (target / "bin/aws").symlink_to(binary)
                    else:
                        self.assertEqual(command[-2], "https://pypi.org/simple")
                        self.assertEqual(Path(command[-1]).name, "cli.whl")
                        write_cli(target / "bin/oci", "2.70.1")
                    return result()

                with (patch.object(self.sdk, "metadata", return_value=b"fixture"),
                      patch.object(self.sdk, "download"), patch.object(self.sdk, "extract", side_effect=fake_extract),
                      patch.object(setup.subprocess, "run", side_effect=fake_run),
                      patch.object(setup, "prepare_aws_install", return_value=True),
                      patch.dict(os.environ, {"AWS_CLI_INSTALL_SKIP_SIGNATURE_VERIFICATION": "true"})):
                    self.assertTrue(setup.install_cloud(key, CLOUD_NAMES[key], self.ui))
                    self.assertFalse(setup.install_cloud(key, CLOUD_NAMES[key], self.ui))
                self.assertTrue(target.is_dir())
                if key == "oci":
                    self.assertEqual(list((target / "cli-bin").iterdir()), [target / "cli-bin/oci"])
                    self.assertEqual((target / "cli-bin/oci").resolve(), target / "bin/oci")
                    self.assertFalse((target / setup.INSTALL_MARKER).exists())
                    native = self.home / "native-bin"
                    native.mkdir()
                    for name in ("python", "python3", "pip"):
                        executable = native / name
                        executable.write_text("#!/bin/sh\nexit 0\n")
                        executable.chmod(0o700)
                    with patch.dict(os.environ, {"HOME": str(self.home), "PATH": f"{native}:/usr/bin:/bin"}, clear=True):
                        resolved = subprocess.check_output(
                            ["bash", "-c", 'source "$1/tools/native-path.sh" "$1" "$2"; command -v oci python python3 pip',
                             "fixture", str(ROOT), str(native)], text=True).splitlines()
                        expected = [str(target / "cli-bin/oci"), *[str(native / name) for name in ("python", "python3", "pip")]]
                        self.assertEqual(resolved, expected)
                        setup.activate_native_paths(ROOT)
                        self.assertEqual([shutil.which(name) for name in ("oci", "python", "python3", "pip")], expected)

    def test_cloud_installer_failure_and_cancellation_use_private_destinations(self):
        external = setup.provider_directory() / "aws"
        self.assertTrue(setup.owned_directory(external.parent, create=True, private=True))
        external.mkdir(mode=0o700)
        (external / "owner-data").write_text("keep")
        self.assertFalse(setup.install_cloud("aws", "AWS CLI v2", self.ui))
        self.assertEqual((external / "owner-data").read_text(), "keep")
        for key in ("oci", "gcloud"):
            with self.subTest(key=key):
                with patch.object(self.sdk, "download", side_effect=OSError), \
                        patch.object(setup.subprocess, "run", side_effect=OSError):
                    self.assertFalse(setup.install_cloud(key, CLOUD_NAMES[key], self.ui))
                self.assertFalse((setup.provider_directory() / key).exists())
        self.ui.confirm.return_value = False
        with patch.object(self.sdk, "download") as download:
            self.assertIsNone(setup.install_cloud("oci", "OCI CLI", self.ui))
            download.assert_not_called()


    def test_gcloud_install_rejects_architecture_digest_and_wrong_version_before_publication(self):
        name = "Google Cloud CLI"
        target = setup.provider_directory() / "gcloud"
        import io
        with patch.object(setup.platform, "machine", return_value="riscv64"), self.assertRaises(setup.VersionError):
            setup.official_release(setup.NATIVE[name])
        def extract(archive, folder, zipped):
            root = folder / "google-cloud-sdk"
            root.mkdir(parents=True)
            (root / "VERSION").write_text("1.0.0")
        with (patch.object(self.sdk, "opened", return_value=io.BytesIO(b"bad")),
              patch.object(self.sdk, "extract", side_effect=extract) as unpack):
            self.assertFalse(setup.install_cloud("gcloud", name, self.ui))
            self.assertIn("SHA-256", str(self.ui.show.call_args))
            unpack.assert_not_called()
            with patch.object(self.sdk, "download"), patch.object(setup, "binary_version", return_value="1.0.0") as version:
                self.assertFalse(setup.install_cloud("gcloud", name, self.ui))
                self.assertIn("versión oficial", str(self.ui.show.call_args))
                version.assert_not_called()
        self.assertFalse(target.exists())

    def test_aws_inherited_auth_is_unmanaged_and_leaves_both_files_intact(self):
        name = "AWS CLI v2"
        directory = self.home / ".aws"
        directory.mkdir(mode=0o700)
        config, credentials = directory / "config", directory / "credentials"
        inherited = b"[DEFAULT]\naws_access_key_id = fixture-key\naws_secret_access_key = fixture-secret\n"
        for path in (config, credentials):
            path.touch(mode=0o600)
        config_bytes = inherited + b"[default]\nregion = fixture\n"
        credentials_bytes = b"[default]\naws_access_key_id = explicit\naws_secret_access_key = explicit\n"
        launch = Mock()
        for config_data, creds_data in ((config_bytes, credentials_bytes), (credentials_bytes, config_bytes)):
            with self.subTest(inherited_in_config=config_data == config_bytes):
                config.write_bytes(config_data)
                credentials.write_bytes(creds_data)
                self.assertFalse(setup.configure_aws(self.ui, launch))
                self.assertFalse(setup.native_disconnect(name, setup.NATIVE[name], self.ui, root=ROOT, launch=launch))
                self.assertIn("heredado", str(self.ui.show.call_args))
                self.assertEqual(config.read_bytes(), config_data)
                self.assertEqual(credentials.read_bytes(), creds_data)
        self.ui.menu.assert_not_called()
        self.ui.confirm.assert_not_called()
        launch.assert_not_called()

    def test_aws_disconnect_requires_one_managed_source_and_checks_both_files(self):
        name = "AWS CLI v2"
        provider = setup.NATIVE[name]
        directory = self.home / ".aws"
        directory.mkdir(mode=0o700)
        config, credentials = directory / "config", directory / "credentials"
        keys = "aws_access_key_id = fixture-key\naws_secret_access_key = fixture-value\naws_security_token = fixture-token\n"
        base = "[default]\nregion = fixture-region\n"
        for path in (config, credentials):
            path.touch(mode=0o600)
        credentials.write_text("[other]\nregion = other\n")
        config.write_text(base)
        launch = Mock(return_value=0)
        disconnect = lambda: setup.native_disconnect(name, provider, self.ui, root=ROOT, launch=launch)
        self.assertFalse(disconnect())
        config.write_text(base + keys)
        credentials.write_text("[default]\n" + keys)
        self.assertFalse(disconnect())
        self.assertEqual(config.read_text(), base + keys)
        self.assertEqual(credentials.read_text(), "[default]\n" + keys)
        credentials.write_text("[other]\nregion = other\n")

        def edit_during_confirmation(*_):
            credentials.write_text("[other]\nregion = edited\n")
            return True

        self.ui.confirm.side_effect = edit_during_confirmation
        self.assertFalse(disconnect())
        self.assertEqual(config.read_text(), base + keys)
        self.assertIn("edited", credentials.read_text())
        self.ui.confirm.side_effect = None
        self.assertTrue(disconnect())
        self.assertNotIn("default", setup.read_native_ini(config))
        self.assertIn("edited", credentials.read_text())
        self.assertFalse(disconnect())
        launch.assert_not_called()
        reference = "sso_session = fixture\n"
        role = "sso_account_id = 000000000000\nsso_role_name = Example\n"
        portal = "sso_start_url = https://fixture.invalid/start\nsso_region = fixture-region\n"
        session = "[sso-session fixture]\n" + portal
        self.ui.confirm.reset_mock()
        for partial in (reference + role, reference + session, role + "sso_region = fixture-region\n"):
            config.write_text(base + partial)
            self.assertFalse(disconnect())
            self.assertEqual(config.read_text(), base + partial)
        self.ui.confirm.assert_not_called()
        launch.assert_not_called()
        for sso in (reference + role + session, role + portal):
            config.write_text(base + sso)
            self.ui.confirm.return_value = False
            self.assertFalse(disconnect())
            launch.assert_not_called()
            consent = str(self.ui.confirm.call_args)
            self.assertIn("Se conservarán las sesiones", consent)
            self.ui.confirm.return_value = True
            self.assertTrue(disconnect())
            launch.assert_not_called()
            self.assertEqual(config.read_text(), session if reference in sso else "")
            self.assertEqual(setup.aws_profiles(setup.aws_files(self.home / ".aws"))[0], "none")

    def test_aws_previous_login_cannot_verify_reconnect_or_restore_root(self):
        name = "AWS CLI v2"
        cfg = self.home / ".aws/config"
        cfg.parent.mkdir(mode=0o700)
        cfg.touch(mode=0o600)
        original = b"# note\r\n[default]\r\nregion = example\r\n"
        login = b"login_session = arn:aws:iam::000000000000:root\r\n"
        other = b"[profile other]\r\nregion = sample\r\n"
        cfg.write_bytes(original + login + other)
        launch, run = Mock(return_value=0), Mock()
        self.ui.menu.side_effect = ["back"]
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=self.ui).native(name)
        self.assertEqual([i for i, _ in self.ui.menu.call_args.args[1]], ["legacy", "add", "add-root", "versions", "skills", "back"])
        for edit in (False, True):
            with patch.object(setup, "prepare_native_tool", return_value=True):
                self.assertFalse(setup.native_setup(name, setup.NATIVE[name], self.ui, root=ROOT, run=run,
                                                    launch=launch, edit=edit))
        self.assertFalse(setup.native_verify(name, setup.NATIVE[name], self.ui, root=ROOT, run=run))
        self.ui.confirm.return_value = False
        self.assertFalse(setup.disconnect_aws(self.ui, launch, ROOT))
        self.assertEqual(cfg.read_bytes(), original + login + other)
        launch.assert_not_called()
        run.assert_not_called()
        self.ui.confirm.return_value = True
        self.assertTrue(setup.disconnect_aws(self.ui, launch, ROOT))
        launch.assert_called_once_with(["aws", "logout", "--profile", "default"], env=setup.aws_environment("default"))
        self.assertEqual(cfg.read_bytes(), b"# note\r\n" + other)
        self.assertEqual(setup.aws_profiles(setup.aws_files(self.home / ".aws"))[0], "none")
        self.ui.menu.side_effect = ["back"]
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=self.ui).native(name)
        # The unrelated named section still exists. Default remains SSO only.
        options = dict(self.ui.menu.call_args.args[1])
        self.assertEqual(list(options), ["configure", "add", "add-root", "versions", "skills", "back"])
        self.assertIn("SSO", options["configure"])
        self.assertIn("SSO", options["add"])

    def test_aws_shared_login_failed_logout_and_concurrent_changes_are_safe(self):
        cfg = self.home / ".aws/config"
        cfg.parent.mkdir(mode=0o700)
        cfg.touch(mode=0o600)
        login = b"login_session = arn:aws:iam::000000000000:root\n"
        original = b"[default]\n" + login + b"[profile other]\n"
        launch = Mock(return_value=1)
        for extra in (login, b"source_profile = default\n"):
            cfg.write_bytes(original + extra)
            self.assertFalse(setup.disconnect_aws(self.ui, launch, ROOT))
            self.assertEqual(cfg.read_bytes(), original + extra)
        launch.assert_not_called()
        cfg.write_bytes(original)
        self.assertFalse(setup.disconnect_aws(self.ui, launch, ROOT))
        self.assertEqual(cfg.read_bytes(), original)

        def edit(_, *, env):
            cfg.write_bytes(original + b"# edited\n")
            return 0

        self.assertFalse(setup.disconnect_aws(self.ui, edit, ROOT))
        self.assertEqual(cfg.read_bytes(), original + b"# edited\n")

    def test_aws_sso_renew_and_switch_are_distinct_and_reject_unexpected_identity(self):
        cfg = self.home / ".aws/config"
        cfg.parent.mkdir(mode=0o700)
        cfg.touch(mode=0o600)
        base = "[default]\nregion = example\n"
        account = "sso_account_id = 000000000000\nsso_role_name = Example\n"
        portal = "sso_start_url = https://fixture.invalid/start\nsso_region = sample\n"
        original = base + account + portal
        cfg.write_text(original)
        self.ui.menu.side_effect = ["back"]
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=self.ui).native("AWS CLI v2")
        self.assertEqual([i for i, _ in self.ui.menu.call_args.args[1]],
                         ["verify", "repair", "switch", "disconnect", "add", "add-root", "versions", "skills", "back"])
        launch = Mock(return_value=0)
        arn = "arn:aws:sts::000000000000:assumed-role/AWSReservedSSO_Example_abcdef/user"
        opts = ["--profile", "default", "--use-device-code", "--no-browser"]
        run = Mock(return_value=(0, json.dumps({"Arn": arn, "Account": "000000000000"})))
        self.assertTrue(setup.configure_aws(self.ui, launch, reconnect=True, run=run, cwd=ROOT))
        launch.assert_called_once_with(["aws", "sso", "login", *opts], env=setup.aws_environment("default"))
        self.assertEqual(cfg.read_text(), original)

        def wizard(args, *, env):
            self.assertEqual(args, ["aws", "configure", "sso", *opts])
            candidate = Path(env["AWS_CONFIG_FILE"])
            self.assertEqual(candidate.read_text(), base)
            candidate.write_text(original.replace("000000000000", "111111111111"))
            return 0

        expected = arn.replace("000000000000", "111111111111")
        for identity in ("arn:aws:iam::111111111111:root", arn, expected.replace("Example", "Other"), None):
            run.return_value = (0, json.dumps({"Account": "111111111111", "Arn": identity}))
            self.assertFalse(setup.configure_aws(self.ui, wizard, run=run))
            self.assertEqual(cfg.read_text(), original)
        run.return_value = (0, json.dumps({"Account": "111111111111", "Arn": expected}))
        self.assertTrue(setup.configure_aws(self.ui, wizard, run=run))
        self.assertIn("111111111111", cfg.read_text())
        self.ui.entry.assert_not_called()

    def test_aws_no_switch_for_dependents_or_ambiguous_wizard_output(self):
        cfg = self.home / ".aws/config"
        cfg.parent.mkdir(mode=0o700)
        cfg.touch(mode=0o600)
        original = "[profile other]\nsource_profile = default\n"
        cfg.write_text(original)
        launch = Mock()
        self.assertFalse(setup.configure_aws(self.ui, launch))
        launch.assert_not_called()
        self.assertEqual(cfg.read_text(), original)
        original = "[default]\nregion = example\nretry_mode = standard\n[profile other]\nregion = sample\n"
        cfg.write_text(original)
        role = "sso_account_id = 000000000000\nsso_role_name = Example\n"
        portal = "sso_start_url = https://fixture.invalid/start\nsso_region = sample\n"
        valid = original.replace("retry_mode", role + portal + "retry_mode")

        def wizard(_, *, env):
            Path(env["AWS_CONFIG_FILE"]).write_text(candidate)
            return 0

        self.ui.confirm.return_value = False
        self.assertIsNone(setup.configure_aws(self.ui, launch))
        launch.assert_not_called()
        self.ui.confirm.return_value = True
        for candidate in (valid.replace("Example", "Example\n  extra"), valid.replace("000000000000", "invalid"),
                          valid.replace("standard", "adaptive"), valid + "[profile new]\nregion = sample\n",
                          valid.replace("[profile other]\nregion = sample", "[profile other]\nregion = changed"),
                          valid.replace(role, role + "login_session = arn:aws:iam::000000000000:root\n")):
            with patch.object(setup, "aws_sts") as verify:
                self.assertFalse(setup.configure_aws(self.ui, wizard))
                verify.assert_not_called()
                self.assertEqual(cfg.read_text(), original)

    def test_aws_sso_reports_native_stage_without_exposing_output_or_changing_default(self):
        directory = self.home / ".aws"
        directory.mkdir(mode=0o700)
        config = directory / "config"
        config.touch(mode=0o600)
        original = b"[profile other]\nregion = original\n"
        config.write_bytes(original)
        for diagnostic, label in (
                ("No AWS accounts are available to you.", "sin cuentas disponibles"),
                ("No roles are available for the account 000000000000", "sin roles disponibles"),
                ("An error occurred (ForbiddenException) when calling the ListAccounts operation", "listar cuentas"),
                ("An error occurred (AccessDeniedException) when calling the ListAccountRoles operation", "listar roles"),
                ("Unknown failure", "sin categoría confirmada")):
            with self.subTest(label=label), patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 255, "fixture-stdout", diagnostic + "\nfixture-private")) as run:
                self.assertFalse(setup.configure_aws(self.ui, None))
                run.assert_called_once()
                lines = " ".join(self.ui.show.call_args.args[1])
                self.assertIn(label, lines)
                self.assertIn("exit 255", lines)
                self.assertNotIn("fixture-", lines)
                self.assertNotIn("000000000000", lines)
                self.assertEqual(config.read_bytes(), original)
                self.assertEqual(list(directory.iterdir()), [config])

    def test_aws_sso_browser_without_account_and_role_is_not_a_profile(self):

        def wizard(args, *, env):
            Path(env["AWS_CONFIG_FILE"]).write_text(
                "[default]\nsso_session = test\n[sso-session test]\n"
                "sso_start_url = https://fixture.invalid/start\nsso_region = sample-region\n")
            return 0

        with patch.object(setup, "aws_sts") as verify:
            self.assertFalse(setup.configure_aws(self.ui, wizard))
        verify.assert_not_called()
        self.assertIn("cuenta y rol", str(self.ui.show.call_args))
        self.assertFalse((self.home / ".aws/config").exists())

    def test_aws_sso_configuration_stages_default_and_preserves_interleaved_edits(self):
        directory = self.home / ".aws"
        directory.mkdir(mode=0o700)
        config, credentials = directory / "config", directory / "credentials"
        originals = {
            config: b"# Existing note\r\n[DEFAULT]\r\nretry_mode = standard\r\n"
                    b"[profile other]\r\n# Other region\r\nregion = original\r\n",
            credentials: b"# Unrelated credentials file\n[other]\nregion = original\n",
        }
        for path, original in originals.items():
            path.touch(mode=0o600)
            path.write_bytes(original)
        session = ("[default]\nsso_session = Mi sesión\nsso_account_id = 000000000000\nsso_role_name = Example\n"
                   "[sso-session 'Mi sesión']\nsso_start_url = https://fixture.invalid/start\nsso_region = sample-region\n")

        def wizard(args, *, env):
            self.assertEqual(args, ["aws", "configure", "sso", "--profile", "default", "--use-device-code", "--no-browser"])
            candidate = Path(env["AWS_CONFIG_FILE"])
            self.assertNotEqual(candidate, config)
            self.assertEqual(candidate.stat().st_mode & 0o777, 0o600)
            self.assertEqual(candidate.read_bytes(), originals[config])
            with candidate.open("ab") as stream:
                stream.write(session.encode())
            return 0

        def sts(args, *, env, **_):
            self.assertEqual(args, ["aws", "sts", "get-caller-identity", "--profile", "default", "--output", "json"])
            self.assertEqual(Path(env["AWS_CONFIG_FILE"]).read_bytes(), originals[config] + session.encode())
            self.assertFalse(Path(env["AWS_SHARED_CREDENTIALS_FILE"]).exists())
            if interleaved:
                interleaved.write_bytes(originals[interleaved] + b"# external edit\n")
            return 0, '{"Account":"000000000000","Arn":"arn:aws:sts::000000000000:assumed-role/AWSReservedSSO_Example_abc/user"}', None

        for interleaved in (config, credentials, None):
            with patch.object(setup, "cloud_probe", side_effect=sts) as probe:
                self.assertEqual(setup.configure_aws(self.ui, wizard), interleaved is None)
                probe.assert_called_once()
            if interleaved:
                for path, original in originals.items():
                    self.assertEqual(path.read_bytes(), original + (b"# external edit\n" if path == interleaved else b""))
                interleaved.write_bytes(originals[interleaved])
        self.assertEqual(config.read_bytes(), originals[config] + session.encode())
        self.assertEqual(credentials.read_bytes(), originals[credentials])

    def aws_pair(self):
        cfg = self.home / ".aws/config"
        cfg.parent.mkdir(mode=0o700)
        cfg.touch(mode=0o600)
        default = ("# keep\n[default]\nsso_session = org\nsso_account_id = 000000000000\n"
                   "sso_role_name = Read\nregion = us-east-1\n"
                   "[sso-session org]\nsso_start_url = https://example.invalid/start\nsso_region = us-west-2\n")
        named = ("[profile qa]\nsso_session = org\nsso_account_id = 111111111111\n"
                 "sso_role_name = Build\nregion = eu-west-1\n")
        cfg.write_text(default + named)
        return cfg, default, named

    def test_aws_tui_root_login_renew_verify_and_scoped_logout(self):
        cfg, default, _ = self.aws_pair()
        cfg.write_text(default)
        account = "111111111111"
        arn = f"arn:aws:iam::{account}:root"
        named = f"[profile owner]\nregion = eu-west-1\nlogin_session = {arn}\n"
        self.ui.entry.side_effect = ["owner", account]
        self.ui.menu.side_effect = ["add-root", "profile:owner", "verify", "profile:owner", "repair",
                                    "profile:owner", "disconnect", "back"]
        commands = []

        def native(args, *, env, **_):
            self.assertEqual(env["AWS_PROFILE"], "owner")
            self.assertEqual(args[args.index("--profile") + 1], "owner")
            self.assertNotIn("AWS_ACCESS_KEY_ID", env)
            commands.append(args[1])
            if args[1] == "login":
                self.assertIn("--remote", args)
                candidate = Path(env["AWS_CONFIG_FILE"])
                self.assertNotEqual(candidate, cfg)
                candidate.write_text(default + named)
            elif args[1] == "sts":
                return result(json.dumps({"Account": account, "Arn": arn}))
            else:
                self.assertEqual(args, ["aws", "logout", "--profile", "owner"])
                with patch.object(setup.subprocess, "run") as job:
                    self.assertEqual(setup.aws_command(["--profile", "owner", "--verify"]), 1)
                    job.assert_not_called()
            return result()

        with (patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": "ignored"}),
              patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup.subprocess, "run", side_effect=native)):
            tui.Administration(selector, setup, ui=self.ui).native("AWS CLI v2")
        self.assertEqual(commands, ["login", "sts", "sts", "login", "sts", "logout"])
        self.assertIn("owner · 111111111111 · root", str(self.ui.menu.call_args_list[1]))
        self.assertEqual(cfg.read_text(), default)

    def test_aws_root_refuses_default_mismatch_mixed_and_shared_logout(self):
        cfg, default, _ = self.aws_pair()
        cfg.write_text(default)
        arn = "arn:aws:iam::111111111111:root"
        named = f"[profile owner]\nregion = us-east-1\nlogin_session = {arn}\n"
        launch, run = Mock(), Mock()
        for profile, account in (("default", "111111111111"), ("owner", "123")):
            self.assertFalse(setup.configure_aws(self.ui, launch, profile=profile, root_account=account, run=run))
        self.ui.confirm.return_value = False
        self.assertIsNone(setup.configure_aws(self.ui, launch, profile="owner", root_account="111111111111", run=run))
        launch.assert_not_called()
        self.ui.confirm.return_value = True
        for data in (named.replace("111111111111", "222222222222"), named + "credential_process = ignored\n",
                     named + "[other]\n", named):
            def login(args, *, env):
                Path(env["AWS_CONFIG_FILE"]).write_text(default + data)
                return 0
            run.return_value = (0, '{"Account":"111111111111","Arn":"arn:aws:iam::111111111111:user/notroot"}')
            self.assertFalse(setup.configure_aws(self.ui, login, profile="owner", root_account="111111111111", run=run))
            self.assertEqual(cfg.read_text(), default)
        self.assertEqual(run.call_count, 1)
        cfg.write_text(default + named + named.replace("profile owner", "profile shared"))
        self.assertFalse(setup.disconnect_aws(self.ui, launch, ROOT, profile="owner"))
        launch.assert_not_called()

    def test_aws_tui_add_select_verify_renew_and_unlink_shared_session(self):
        cfg, default, named = self.aws_pair()
        original = default.replace("\n", "\r\n").encode()
        cfg.write_bytes(original)
        self.ui.entry.side_effect = ["", "default", "qa"]
        actions = ["add", "add", "add", "profile:qa", "back", "profile:qa", "verify", "profile:qa", "repair",
                   "profile:qa", "disconnect", "back"]
        self.ui.menu.side_effect = actions
        commands = []

        def native(args, *, env, **_):
            self.assertEqual(env["AWS_PROFILE"], "qa")
            self.assertEqual(args[args.index("--profile") + 1], "qa")
            commands.append(args[1:3])
            if args[1] == "sts":
                return result('{"Account":"111111111111",'
                              '"Arn":"arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_Build_abc/user"}')
            self.assertEqual(args[-2:], ["--use-device-code", "--no-browser"])
            if args[1] == "configure":
                self.assertNotEqual(Path(env["AWS_CONFIG_FILE"]), cfg)
                Path(env["AWS_CONFIG_FILE"]).write_text(default + named)
            return result()

        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup.subprocess, "run", side_effect=native)):
            tui.Administration(selector, setup, ui=self.ui).native("AWS CLI v2")
        self.assertEqual(commands, [["configure", "sso"], ["sts", "get-caller-identity"],
                                    ["sts", "get-caller-identity"], ["sso", "login"], ["sts", "get-caller-identity"]])
        self.assertIn("qa · 111111111111 · Build · eu-west-1", str(self.ui.menu.call_args_list[3]))
        self.assertIn("local", str(self.ui.confirm.call_args))
        self.assertEqual(cfg.read_bytes(), original)

    def test_aws_relink_last_named_profile_requires_consent_and_no_other_access(self):
        cfg, default, named = self.aws_pair()
        portal = default[default.index("[sso-session org]"):]
        cfg.write_text(portal + named)
        self.assertTrue(setup.disconnect_aws(self.ui, None, ROOT, profile="qa"))
        self.assertEqual(cfg.read_text(), portal)
        # A section left by an older version can still be reclaimed explicitly.
        retained = portal.encode() + b"[profile qa]\nregion = eu-west-1\n"
        cfg.write_bytes(retained)
        self.ui.menu.side_effect = ["back"]
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=self.ui).native("AWS CLI v2")
        self.assertIn("add", dict(self.ui.menu.call_args.args[1]))

        launch = Mock()
        self.ui.confirm.return_value = False
        self.assertIsNone(setup.configure_aws(self.ui, launch, profile="qa"))
        launch.assert_not_called()
        self.assertEqual(cfg.read_bytes(), retained)
        self.ui.confirm.return_value = True
        cfg.write_bytes(retained + b"credential_process = unused\n")
        self.assertFalse(setup.configure_aws(self.ui, launch, profile="qa"))
        launch.assert_not_called()
        cfg.write_bytes(retained)

        def wizard(args, *, env):
            Path(env["AWS_CONFIG_FILE"]).write_text(portal + named)
            return 0

        identity = {"Account": "111111111111",
                    "Arn": "arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_Build_abcd/fixture"}
        self.assertTrue(setup.configure_aws(self.ui, wizard, profile="qa", run=lambda _: (0, json.dumps(identity))))
        self.assertEqual(cfg.read_text(), portal + named)

    def test_aws_disconnect_removes_both_sections_and_keeps_other_profiles(self):
        cfg, default, named = self.aws_pair()
        stored = cfg.with_name("credentials")
        stored.touch(mode=0o600)
        neighbor = b"[qa-other]\r\nregion = eu-west-2\r\n"
        stored.write_bytes(b"[qa]\r\noutput = json\r\n" + neighbor)
        cfg.write_text(named + default)
        self.ui.confirm.return_value = False
        self.assertFalse(setup.disconnect_aws(self.ui, None, ROOT, profile="qa"))
        self.assertIn("[qa]", stored.read_text())
        self.assertEqual(cfg.read_text(), named + default)
        self.ui.confirm.return_value = True
        self.assertTrue(setup.disconnect_aws(self.ui, None, ROOT, profile="qa"))
        self.assertEqual(stored.read_bytes(), neighbor)
        self.assertEqual(cfg.read_text(), default)
        self.assertIn("default", setup.aws_profiles(setup.aws_files(cfg.parent))[1])

    def test_aws_disconnect_default_keys_last_and_restore_settings_on_failure(self):
        cfg, _, named = self.aws_pair()
        cfg.write_text("[default]\nregion = us-east-1\n" + named)
        stored = cfg.with_name("credentials")
        stored.touch(mode=0o600)
        keys = "[default]\naws_access_key_id = fixture\naws_secret_access_key = fixture\n"
        stored.write_text(keys)
        before = setup.aws_files(cfg.parent)
        publish = setup.aws_publish

        def fail_keys(path, *args):
            if path == stored:
                return False
            return publish(path, *args)

        with patch.object(setup, "aws_publish", side_effect=fail_keys):
            self.assertFalse(setup.disconnect_aws(self.ui, None, ROOT))
        self.assertEqual(setup.aws_files(cfg.parent), before)
        self.assertTrue(setup.disconnect_aws(self.ui, None, ROOT))
        self.assertEqual(cfg.read_text(), named)
        self.assertEqual(stored.read_bytes(), b"")

    def test_aws_named_collisions_cancellation_dependencies_and_races(self):
        cfg, default, named = self.aws_pair()
        stored = cfg.with_name("credentials")
        stored.touch(mode=0o600)
        keys = b"[foreign]\naws_access_key_id=fixture\naws_secret_access_key=fixture\n"
        stored.write_bytes(keys)
        launch = Mock()
        cfg.write_text(default + named + "[profile 'quoted']\nregion=example\n[profile child]\nsource_profile=qa\n")
        original = cfg.read_bytes()
        for profile in ("qa", "quoted", "foreign", "--profile", "../other", "DEFAULT", "qa\n[default]"):
            self.assertFalse(setup.configure_aws(self.ui, launch, profile=profile))
        self.assertFalse(setup.disconnect_aws(self.ui, launch, ROOT, profile="qa"))
        self.assertEqual(cfg.read_bytes(), original)
        cfg.write_text(default)
        self.ui.confirm.return_value = False
        self.assertIsNone(setup.configure_aws(self.ui, launch, profile="qa"))
        launch.assert_not_called()
        self.ui.confirm.return_value = True
        for data, code in ((default + named, 130), (default + named.split("region")[0], 0),
                           (default.replace("us-west-2", "eu-west-1") + named, 0)):
            def wizard(args, *, env):
                Path(env["AWS_CONFIG_FILE"]).write_text(data)
                return code
            with patch.object(setup, "aws_sts") as sts:
                self.assertFalse(setup.configure_aws(self.ui, wizard, profile="qa"))
                sts.assert_not_called()
            self.assertEqual(cfg.read_text(), default)
        cfg.write_text(default + named)
        self.ui.confirm.side_effect = lambda *_: cfg.write_text(default + named + "# concurrent\n")
        self.assertFalse(setup.disconnect_aws(self.ui, launch, ROOT, profile="qa"))
        self.assertEqual(cfg.read_text(), default + named + "# concurrent\n")
        self.assertEqual(stored.read_bytes(), keys)

    def test_aws_two_concurrent_job_processes_pin_their_verified_profile(self):
        cfg, default, named = self.aws_pair()
        cli = self.home / "aws"
        cli.write_text("""#!/usr/bin/python3
import configparser, json, os, sys, time
from pathlib import Path
home = Path.home()
p = os.environ["AWS_PROFILE"]
assert p == sys.argv[sys.argv.index("--profile") + 1]
assert not {"AWS_DEFAULT_PROFILE", "AWS_ENDPOINT_URL", "AWS_ACCESS_KEY_ID", "AWS_REGION"} & os.environ.keys()
config = configparser.ConfigParser()
path = os.environ["AWS_CONFIG_FILE"]
config.read(path)
header = "default" if p == "default" else "profile qa"
assert set(config.sections()) == {header, "sso-session org"}
assert not Path(os.environ["AWS_SHARED_CREDENTIALS_FILE"]).exists()
marker = home / (p + ".sts")
if sys.argv[1] == "sts":
    marker.write_text(path)
    for _ in range(200):
        if len(list(home.glob("*.sts"))) == 2:
            break
        time.sleep(.01)
    else:
        sys.exit(3)
    account = config[header]["sso_account_id"]
    role = config[header]["sso_role_name"]
    print(json.dumps(dict(Account=account, Arn=f"arn:aws:sts::{account}:assumed-role/AWSReservedSSO_{role}_abc/user")))
else:
    assert sys.argv[3:] == ["ec2", "describe-instances", "--cli-input-json", "{}"]
    assert marker.read_text() == path
    (home / p).write_text(config[header]["region"])
""")
        cli.chmod(0o700)
        with (patch.dict(os.environ, PATH=str(self.home), AWS_DEFAULT_PROFILE="other", AWS_PROFILE="other",
                         AWS_ACCESS_KEY_ID="fixture", AWS_ENDPOINT_URL="https://example.invalid", AWS_REGION="wrong"),
              ThreadPoolExecutor(max_workers=2) as pool):
            def job(profile):
                return setup.aws_command(["--profile", profile, "ec2", "describe-instances", "--cli-input-json", "{}"])
            self.assertEqual(list(pool.map(job, ["default", "qa"])), [0, 0])
            self.assertEqual(os.environ["AWS_PROFILE"], "other")
        self.assertEqual((self.home / "default").read_text(), "us-east-1")
        self.assertEqual((self.home / "qa").read_text(), "eu-west-1")
        self.assertEqual(cfg.read_text(), default + named)
        self.assertFalse(list(cfg.parent.glob(".aws-job-*")))

    def test_aws_job_diagnostics_distinguish_session_assignment_and_resource(self):
        self.aws_pair()
        identity = result('{"Account":"111111111111",'
                          '"Arn":"arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_Build_abc/user"}')
        args = ["--profile", "qa"]
        for error, message, after_sts in (
                ("SSO session has expired", "vencida", False),
                ("ForbiddenException when calling the GetRoleCredentials operation", "asignación", False),
                ("An error occurred (UnauthorizedOperation) when calling the DescribeInstances operation",
                 "Operación AWS: acceso denegado (UnauthorizedOperation). Revisa la región y los permisos", True),
                ("AccessDenied", "Operación AWS: acceso denegado", True)):
            denied = subprocess.CompletedProcess([], 254, "", error + " private-marker")
            with (patch.object(subprocess, "run", side_effect=[identity, denied] if after_sts else [denied]) as run,
                  contextlib.redirect_stderr(io.StringIO()) as err):
                self.assertEqual(setup.aws_command(args + ["ec2", "describe-instances"]), 254 if after_sts else 1)
                self.assertEqual(run.call_count, 2 if after_sts else 1)
                self.assertIn(message, err.getvalue())
                self.assertNotIn("private-marker", err.getvalue())
        with patch.object(subprocess, "run", return_value=identity) as run, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup.aws_command(args + ["--verify"]), 0)
            run.assert_called_once()
            self.assertEqual(out.getvalue().strip(), "AWS_STS_IDENTITY_VERIFIED")

    def test_aws_bucket_check_pins_owner_after_sts_and_never_prints_native_output(self):
        self.aws_pair()
        args = ["--profile", "qa", "--verify", "--bucket"]
        identity = result('{"Account":"111111111111",'
                          '"Arn":"arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_Build_abc/user"}')
        denied = subprocess.CompletedProcess([], 254, "", "Forbidden private-marker")
        with patch.object(subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()):
            for bucket in ("", "--help", "demo/path", "demo--x-s3", "bad..name"):
                self.assertEqual(setup.aws_command(args + [bucket]), 2)
            run.assert_not_called()
            run.return_value = result('{"Account":"000000000000","Arn":"wrong"}')
            self.assertEqual(setup.aws_command(args + ["demo-bucket"]), 1)
            run.assert_called_once()
        for response, expected in ((result("private-marker"), 0), (denied, 1)):
            with (patch.object(subprocess, "run", side_effect=[identity, response]) as run,
                  contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err):
                self.assertEqual(setup.aws_command(args + ["demo-bucket"]), expected)
                session, resource = run.call_args_list
                self.assertEqual(session.kwargs["env"], resource.kwargs["env"])
                self.assertEqual(resource.args[0], ["aws", "s3api", "head-bucket", "--profile", "qa",
                                                    "--bucket", "demo-bucket", "--expected-bucket-owner", "111111111111"])
                self.assertNotIn("private-marker", out.getvalue() + err.getvalue())
                self.assertEqual(out.getvalue().strip(), "AWS_BUCKET_VERIFIED" if not expected else "")

    def test_aws_launcher_blocks_redirects_missing_mismatch_and_stale_config(self):
        cfg, default, named = self.aws_pair()
        arn = "arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_Build_abc/user"
        args = ["aws", "--profile", "qa", "ec2", "describe-instances"]
        with (patch.object(selector.project_local, "managed_revision", return_value=True),
              patch.object(selector, "load_tool", return_value=setup), patch.object(setup, "activate_native_paths"),
              patch.object(setup, "execute") as payload, patch.object(setup, "probe") as sts,
              contextlib.redirect_stderr(io.StringIO()) as err):
            for extra in (["--prof", "default"], ["--region=other"], ["--endpoint-url", "url"],
                          ["--no-sign-request"], ["--cli-input-json", "--debug"]):
                self.assertEqual(selector.main(args + extra), 2)
            self.assertEqual(selector.main(args[:3] + ["sso", "logout"]), 2)
            self.assertEqual(selector.main(["aws", "--profile", "missing", *args[3:]]), 1)
            sts.assert_not_called()
            for identity in ({"Account": "000000000000", "Arn": arn},
                             {"Account": "111111111111", "Arn": arn.replace("Build", "Read")}, {}):
                sts.return_value = (0, json.dumps(identity))
                self.assertEqual(selector.main(args), 1)
            def concurrent(*_, **kwargs):
                cfg.write_text(default)
                return 0, json.dumps({"Account": "111111111111", "Arn": arn})
            sts.side_effect = concurrent
            self.assertEqual(selector.main(args), 1)
            payload.assert_not_called()
            self.assertNotIn("111111111111", err.getvalue())

    def test_oci_menu_checks_once_without_details_or_interaction(self):
        self.oci_profiles()
        self.ui.menu.return_value = "back"
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "native_setup", return_value=True),
              patch.object(setup, "probe", return_value=(0, OCI_REGIONS)) as probe):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        probe.assert_called_once()
        self.assertTrue(probe.call_args.kwargs["detach"])
        self.assertEqual(self.ui.menu.call_count, 1)
        for call in self.ui.menu.call_args_list:
            self.assertIn("✓ Conexión · Conectado", call.kwargs["descriptions"])
            self.assertEqual([key for key, _ in call.args[1]], ["verify", "repair", "disconnect", "add", "versions", "skills", "back"])
            self.assertNotIn("Reconectar", str(call))
        self.ui.show.assert_not_called()
        self.assertNotIn("fixture", str(self.ui.mock_calls))

    def test_oci_menu_pending_does_not_activate_or_login(self):
        directory = self.home / ".oci/luchtar-oci-fixture"
        directory.mkdir(mode=0o700, parents=True)
        (directory / "pending").touch(mode=0o600)
        self.ui.menu.return_value = "back"
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "probe") as probe, patch.object(setup, "native_setup") as wizard):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        self.assertIn("Firma pendiente", str(self.ui.menu.call_args))
        self.assertIn("Descartar registro pendiente", str(self.ui.menu.call_args))
        self.assertNotIn("Desconectar localmente", str(self.ui.menu.call_args))
        probe.assert_not_called()
        wizard.assert_not_called()
        self.assertFalse((directory.parent / "config").exists())

    def test_oci_direct_list_separates_pending_and_active_actions(self):
        config, key = self.oci_profiles()
        config.write_bytes(config.read_bytes().replace(b"[DEFAULT]", b"[qa]"))
        folder = config.parent / "luchtar-oci-legacy"
        folder.mkdir(mode=0o700)
        pending = folder / "pending"
        pending.touch(mode=0o600)
        self.ui.menu.side_effect = ["profile:DEFAULT", "back", "profile:qa", "disconnect", "back"]
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "probe", return_value=(0, OCI_REGIONS)) as probe):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        menus = self.ui.menu.call_args_list
        self.assertEqual([key for key, _ in menus[0].args[1]][:2], ["profile:DEFAULT", "profile:qa"])
        self.assertEqual([key for key, _ in menus[1].args[1]], ["configure", "discard", "back"])
        self.assertEqual([key for key, _ in menus[3].args[1]], ["verify", "repair", "disconnect", "back"])
        probe.assert_called_once()
        self.assertTrue(pending.exists() and key.exists())
        self.assertFalse(setup.read_native_ini(config).has_section("qa"))

    def test_oci_menu_does_not_confirm_timeout_or_require_interaction(self):
        self.oci_profiles()
        self.ui.menu.return_value = "back"
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "probe", side_effect=subprocess.TimeoutExpired("oci", 20)) as probe):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        probe.assert_called_once()
        self.assertIn("Acceso sin confirmar", str(self.ui.menu.call_args))
        self.ui.show.assert_not_called()
        self.ui.confirm.assert_not_called()

    def test_oci_selector_shortcuts_and_safe_default(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        for key, expected in (("n", "n"), ("S", "s"), ("\r", "back"), ("\x03", None)):
            with self.subTest(key=key), create_pipe_input() as pipe, \
                    create_app_session(input=pipe, output=DummyOutput()), patch.object(tui.Terminal, "clear"):
                pipe.send_text(key)
                self.assertEqual(setup.oci_registration(tui.Terminal(), self.home / ".oci"), expected)

    def test_oci_adapter_only_prompts_for_yes_and_fails_closed_on_api_change(self):
        import runpy
        from types import SimpleNamespace

        script = ROOT / "tools/oci_browser.py"
        class ServiceError(Exception):
            status = 409
            code = "ApiKeyLimitExceeded"

        for mode in ("n", "s", "incompatible"):
            native, opener = Mock(), Mock()
            client = Mock()
            bootstrap = SimpleNamespace(prompt_for_passphrase=native,
                                        identity=SimpleNamespace(IdentityClient=client),
                                        webbrowser=SimpleNamespace(open_new=opener))
            setup_api = Mock(prompt_for_passphrase=native if mode != "incompatible" else Mock())
            modules = {"click": Mock(), "oci_cli.cli": Mock(),
                       "cryptography.hazmat.primitives.serialization": Mock(),
                       "oci.exceptions": SimpleNamespace(ServiceError=ServiceError),
                       "oci_cli": SimpleNamespace(cli_setup=setup_api, cli_setup_bootstrap=bootstrap)}
            prompt = modules["click"].prompt
            prompt.return_value = "test-only"
            argv = [str(script), "n" if mode == "incompatible" else mode, "oci", "setup", "bootstrap"]
            client.upload_api_key.side_effect = ServiceError()
            setup_api.prompt_for_region.side_effect = lambda: print("elegir región")

            def cli(*, standalone_mode):
                setup_api.prompt_for_region()
                if not bootstrap.webbrowser.open_new("https://fixture.invalid"):
                    print("https://fixture.invalid")
                print("fixture-callback")
                print("fixture-fingerprint")
                print("fixture-headers", file=sys.stderr)
                client.upload_api_key(client, "user", Mock())

            modules["oci_cli.cli"].cli.side_effect = cli
            output = io.StringIO()
            with (self.subTest(mode=mode), patch.dict(sys.modules, modules), patch.object(sys, "argv", argv),
                  patch.object(sys, "stdin", Mock(isatty=lambda: True)), patch.object(socket, "socket") as channel,
                  contextlib.redirect_stdout(output), contextlib.redirect_stderr(output),
                  patch.dict(os.environ, LUCHTAR_OCI_FD="4"), self.assertRaises(SystemExit) as exit_):
                runpy.run_path(str(script), run_name="__main__")
            if mode == "incompatible":
                modules["oci_cli.cli"].cli.assert_not_called()
                channel.return_value.__enter__.return_value.sendall.assert_called_once_with(b"start:version")
                self.assertEqual(output.getvalue(), "")
                continue
            self.assertEqual(exit_.exception.code, 79)
            self.assertIn("elegir región", output.getvalue())
            self.assertEqual(output.getvalue().count("https://fixture.invalid"), 1)
            self.assertNotIn("fixture-", output.getvalue())
            opener.assert_not_called()
            client.delete_api_key.assert_not_called()
            self.assertEqual(bootstrap.prompt_for_passphrase(), "test-only" if mode == "s" else None)
            native.assert_not_called()
            if mode == "s":
                prompt.assert_called_once()
                self.assertTrue(prompt.call_args.kwargs["hide_input"])
                self.assertTrue(prompt.call_args.kwargs["confirmation_prompt"])
            else:
                prompt.assert_not_called()

    def test_oci_bootstrap_rejects_private_key_different_from_uploaded_key(self):
        browser = load("oci_browser")
        client, setup_api, control = Mock(), Mock(), Mock()
        bootstrap = Mock(prompt_for_passphrase=setup_api.prompt_for_passphrase)
        bootstrap.identity.IdentityClient = client
        client.upload_api_key.return_value.data.user_id = "user"
        client.upload_api_key.return_value.data.fingerprint = "uploaded"
        setup_api.public_key_to_fingerprint.side_effect = ["uploaded", "other"]
        config = self.home / "candidate"
        config.write_text("[qa]\nuser=user\nfingerprint=uploaded\n")
        key = self.home / ".oci/sessions/qa/oci_api_key.pem"
        key.parent.mkdir(parents=True)
        key.write_bytes(b"test-only")
        cli = Mock()
        cli.cli.side_effect = lambda **kw: client.upload_api_key(client, "user", Mock(key="public"))
        modules = {"click": Mock(), "oci_cli.cli": cli, "oci.exceptions": Mock(ServiceError=RuntimeError),
                   "cryptography.hazmat.primitives.serialization": Mock(),
                   "oci_cli": Mock(cli_setup=setup_api, cli_setup_bootstrap=bootstrap)}
        with (patch.dict(sys.modules, modules), patch.dict(os.environ, OCI_CLI_CONFIG_FILE=str(config),
                                                          OCI_CLI_PROFILE="qa"),
              patch.object(sys, "argv", ["adapter", "n", "oci", "setup", "bootstrap"]),
              self.assertRaises(SystemExit) as exit_):
            browser.main(control, io.StringIO())
        self.assertEqual(exit_.exception.code, 80)
        client.delete_api_key.assert_called_once_with("user", "uploaded")
        control.sendall.assert_called_once_with(b"local:key")

    def test_oci_bootstrap_reports_stage_without_forwarding_sdk_data(self):
        browser = load("oci_browser")

        class ServiceError(Exception):
            code = "fixture-untrusted-code"

        denied = ServiceError("fixture-headers")
        denied.status = 403
        auth = ServiceError("fixture-response")
        auth.status = 401
        for case, expected, labels in (
                ("browser", b"browser:unknown", ("Sesión", "sin confirmar")),
                ("claims", b"browser:claims", ("Sesión", "carece de usuario")),
                ("regions", b"regions:403", ("ListRegionSubscriptions", "403")),
                ("home", b"home:no_home", ("región principal", "no indicó")),
                ("upload", b"upload:401", ("UploadApiKey", "401")),
                ("timeout", b"upload:timeout", ("UploadApiKey", "tiempo")),
                ("network", b"upload:network", ("UploadApiKey", "TLS")),
                ("missing", b"confirm:incomplete", ("Confirmación", "sin usuario")),
                ("mismatch", b"confirm:mismatch", ("Confirmación", "no coinciden")),
                ("write", b"persist:local_permission", ("Escritura local", "permiso", "revirtió"))):
            with self.subTest(case=case):
                client, control = Mock(), Mock()
                client.list_region_subscriptions.return_value.data = [] if case == "home" else [Mock()]
                if case == "regions":
                    client.list_region_subscriptions.side_effect = denied
                upload = client.upload_api_key
                upload.side_effect = {"upload": auth, "timeout": TimeoutError("fixture-token"),
                                      "network": ConnectionError("fixture-url")}.get(case)
                upload.return_value.data.user_id = None if case == "missing" else "fixture-user"
                upload.return_value.data.fingerprint = "fixture-other" if case == "mismatch" else "fixture-key"

                def cli():
                    if case == "browser":
                        raise ValueError("fixture-callback")
                    if case == "claims":
                        try:
                            raise KeyError("tenant")
                        except KeyError:
                            raise SystemExit("fixture-native-text")
                    client.list_region_subscriptions(client, "fixture-tenancy")
                    client.upload_api_key(client, "fixture-user", Mock(key="fixture-public"))
                    raise PermissionError("fixture-path")

                with self.assertRaises(SystemExit) as exit_:
                    browser.enroll(cli, client, lambda key: "fixture-key", ServiceError, control, Mock())
                self.assertEqual(exit_.exception.code, 80 if case == "write" else 81)
                control.sendall.assert_called_once_with(expected)
                lines = " ".join(setup.oci_failure("", exit_.exception.code, expected))
                for label in labels:
                    self.assertIn(label, lines)
                self.assertNotIn("fixture-", lines)
                if case in ("browser", "claims", "regions", "home"):
                    upload.assert_not_called()
                self.assertEqual(client.delete_api_key.call_count, int(case == "write"))

    def test_oci_diagnostics_keep_original_failure_and_filter_untrusted_reply(self):
        config, _ = self.oci_profiles()
        before = config.read_bytes()
        for packet in (b"regions:403", b"fixture-stage:fixture-secret/fixture-token", b"?"):
            @contextlib.contextmanager
            def launch(args, *, env, pass_fds, cwd):
                if packet == b"?":
                    self.stage_oci(args, env=env)
                with socket.socket(fileno=os.dup(pass_fds[0])) as peer:
                    peer.settimeout(2)
                    peer.sendall(packet)
                    yield Mock(returncode=81)
                    if packet == b"?":
                        self.assertEqual(peer.recv(1), b"-")
                        peer.sendall(b"/403")

            run = Mock(return_value=(1, "fixture-secret"))
            with self.subTest(packet=packet), patch.object(setup, "publish_oci", side_effect=PermissionError):
                self.assertFalse(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, launch, edit=True, run=run))
                message = str(self.ui.show.call_args)
                self.assertNotIn("fixture-", message)
                if packet == b"?":
                    self.assertIn("Guardado local", message)
                    self.assertIn("permiso local denegado", message)
                    self.assertIn("DeleteApiKey", message)
                    self.assertIn("403", message)
                run.assert_not_called()
                if packet == b"regions:403":
                    self.assertIn("ListRegionSubscriptions", message)
                    self.assertIn("403", message)
                    self.assertIn("no llegó a cargar", message)
                self.assertEqual(config.read_bytes(), before)
                self.assertFalse(setup.oci_pending(config.parent))

    def test_oci_browser_rollback_bound_to_confirmed_upload(self):
        browser = load("oci_browser")
        for case, code in (("saved", 0), ("failure", 80), ("cancel", 80), ("lost", 81),
                           ("local", 80), ("wrong-user", 81), ("wrong-key", 81), ("denied", 81), ("timeout", 81)):
            with self.subTest(case=case), patch.object(signal, "signal"):
                client, control = Mock(), Mock()
                upload = client.upload_api_key
                upload.return_value.data.user_id = "other" if case == "wrong-user" else "user"
                upload.return_value.data.fingerprint = "other" if case == "wrong-key" else "new"
                if case == "timeout":
                    upload.side_effect = TimeoutError()
                if case == "denied":
                    client.delete_api_key.side_effect = PermissionError()
                control.recv.return_value = {"saved": b"+", "lost": b""}.get(case, b"-")

                def cli():
                    client.upload_api_key(client, "user", Mock(key="public"))
                    if case == "cancel":
                        raise KeyboardInterrupt
                    raise SystemExit(0)

                with self.assertRaises(SystemExit) as exit_:
                    validate = Mock(return_value=case != "local")
                    browser.enroll(cli, client, lambda key: "new", RuntimeError, control, validate)
                    raise SystemExit(0)
                self.assertEqual(exit_.exception.code, code)
                if case == "local":
                    validate.assert_called_once_with("user", "new")
                    control.sendall.assert_called_once_with(b"local:key")
                if case in ("failure", "cancel", "denied", "local"):
                    client.delete_api_key.assert_called_once_with("user", "new")
                else:
                    client.delete_api_key.assert_not_called()

    def test_oci_menu_only_reports_unattended_default_even_after_manual_unlock(self):
        config, _ = self.oci_profiles()
        for name in ("one", "two"):
            folder = config.parent / ("luchtar-oci-" + name)
            folder.mkdir(mode=0o700)
            (folder / "pending").touch(mode=0o600)
        self.ui.menu.side_effect = ["verify", "back"]
        locked = subprocess.CompletedProcess([], 1, "", "Private key passphrase:")
        unlocked = subprocess.CompletedProcess([], 0, OCI_REGIONS, "")
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "preserve_oci_terminal", return_value=setup.nullcontext()),
              patch.object(subprocess, "run", side_effect=[locked, unlocked, locked]) as run):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        self.assertEqual([c.kwargs["start_new_session"] for c in run.call_args_list], [True, False, True])
        for call in self.ui.menu.call_args_list:
            self.assertIn("Requiere frase", str(call))
            self.assertNotIn("Conectado", str(call))
            self.assertIn("Descartar registro pendiente", str(call))
        self.assertEqual(len(setup.oci_pending(config.parent)), 2)

    def test_oci_single_wizard_needs_consent(self):
        launch = Mock()
        self.ui.menu.return_value = "back"
        self.assertIsNone(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, launch, edit=False))
        self.ui.menu.assert_called_once()
        self.assertEqual(self.ui.menu.call_args.kwargs["shortcuts"], ("n", "s"))
        self.assertEqual(self.ui.menu.call_args.kwargs["focus"], "back")
        self.ui.confirm.assert_not_called()
        launch.assert_not_called()
        self.assertFalse(list((self.home / ".oci").iterdir()))

    @contextlib.contextmanager
    def oci_browser(self, args, *, env, pass_fds, cwd=None):
        self.stage_oci(args, env=env)
        process = Mock()
        with socket.socket(fileno=os.dup(pass_fds[0])) as peer:
            peer.settimeout(2)
            peer.sendall(b"?")
            yield process
            self.decision = peer.recv(1)
            process.returncode = 0 if self.decision == b"+" else 80

    def stage_oci(self, args, *, env):
        candidate = Path(env["OCI_CLI_CONFIG_FILE"])
        self.assertEqual(args[1:3], ["-I", "-B"])
        self.assertEqual(Path(args[3]).name, "oci_browser.py")
        self.assertIn(args[4], ("n", "s"))
        profile = env["OCI_CLI_PROFILE"]
        self.assertEqual(args[5:], ["oci", "setup", "bootstrap", "--profile-name", profile,
                                "--config-location", str(candidate)])
        home = Path(env["HOME"])
        self.assertEqual(home.parent, self.home / ".oci")
        self.assertEqual(home.stat().st_mode & 0o777, 0o700)
        self.assertFalse(list(home.iterdir()))
        key = home / ".oci/sessions" / profile / "oci_api_key.pem"
        key.parent.mkdir(parents=True)
        key.touch(mode=0o600)
        kind = "ENCRYPTED PRIVATE KEY" if args[4] == "s" else "PRIVATE KEY"
        key.write_text(f"-----BEGIN {kind}-----\nfixture-private")
        key.with_name("oci_api_key_public.pem").touch(mode=0o600)
        self.assertEqual(candidate.stat().st_mode & 0o777, 0o600)
        candidate.write_text(f"[{profile}]\nuser=fixture-user\nfingerprint=fixture-fingerprint\n"
                             f"key_file={key}\ntenancy=fixture-tenancy\nregion=after\n"
                             + ("pass_phrase=fixture-phrase\n" if args[4] == "s" else ""))
        return 0

    def oci_profiles(self):
        config = self.home / ".oci/config"
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600)
        key = config.parent / "shared.pem"
        key.touch(mode=0o600)
        key.write_text("fixture-private")
        config.write_text(f"# keep\n[DEFAULT]\nregion=near-1\nuser=one\ntenancy=t1\nfingerprint=a\nkey_file={key}\n")
        return config, key

    def test_oci_add_select_and_refresh_only_the_chosen_profile(self):
        config, _ = self.oci_profiles()
        before = config.read_bytes()
        seen = []

        def query(args, **kwargs):
            profile = args[args.index("--profile") + 1]
            seen.append(profile)
            source = Path(args[args.index("--config-file") + 1])
            self.assertIn(profile, setup.parse_native_ini(source.read_bytes()))
            if profile == "qa":
                self.assertNotIn("[DEFAULT]", source.read_text())
            return 0, OCI_REGIONS

        self.ui.entry.return_value = "qa"
        self.ui.menu.side_effect = ["add", "browser", "n", "profile:qa", "back", "profile:DEFAULT", "back", "back"]
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(subprocess, "Popen", side_effect=self.oci_browser) as launch,
              patch.object(setup, "probe", side_effect=query)):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        self.assertTrue(config.read_bytes().startswith(before))
        self.assertEqual(seen, ["DEFAULT", "qa", "DEFAULT"])
        launch.assert_called_once()
        menus = self.ui.menu.call_args_list
        self.assertNotIn("Elegir perfil", str(menus[0]))
        self.assertIn("qa · after", str(menus[3]))
        self.assertEqual([k for k, _ in menus[3].args[1]][:2], ["profile:DEFAULT", "profile:qa"])
        self.assertIn("Conectado", str(menus[4]))
        self.assertIn("Desconectar localmente", str(menus[4]))
        self.assertIn("DEFAULT · near-1", str(menus[-1]))
        self.assertIn("Perfil qa guardado", str(self.ui.show.call_args))

    def test_oci_reuse_saves_profile_without_browser_or_target_probe(self):
        config, shared = self.oci_profiles()
        with config.open("a") as stream:
            stream.write("pass_phrase=fixture-only\nextra=exclude\n")
        before = config.read_bytes()
        self.ui.entry.side_effect = ["team.qa", "far-1"]
        self.ui.menu.side_effect = ["add", "reuse:DEFAULT", "back"]
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(subprocess, "Popen") as launch, patch.object(setup, "probe", return_value=(1, "")) as probe):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        launch.assert_not_called()
        probe.assert_called_once()
        args = probe.call_args.args[0]
        self.assertEqual(args[args.index("--profile") + 1], "DEFAULT")
        selected = setup.read_native_ini(config)["team.qa"]
        self.assertEqual(selected["key_file"], str(shared))
        self.assertEqual(selected["region"], "far-1")
        self.assertEqual(self.ui.entry.call_args.kwargs["default"], "near-1")
        self.assertIn("team.qa · far-1", str(self.ui.menu.call_args))
        self.assertTrue(config.read_bytes().startswith(before))
        self.assertNotIn("fixture-only", str(self.ui.mock_calls))
        self.assertEqual(set(setup.read_native_ini(config)["team.qa"]), set(setup.OCI_FIELDS))
        self.assertFalse(setup.oci_pending(config.parent, "team.qa"))
        self.assertTrue(setup.disconnect_oci(self.ui, "team.qa"))
        self.assertEqual(config.read_bytes(), before)
        self.assertTrue(shared.is_file())

    def test_oci_reuse_respects_cancel_collision_missing_key_and_concurrent_change(self):
        config, _ = self.oci_profiles()
        before = config.read_bytes()
        snapshots = {config: before}
        for name, region in (("DEFAULT", "near-1"), ("default", "near-1"), ("qa", "bad\nregion")):
            self.assertFalse(setup.reuse_oci(self.ui, name, "DEFAULT", region, snapshots))
        self.ui.menu.side_effect = ["add", "back", "add", "reuse:DEFAULT", "back"]
        self.ui.entry.side_effect = ["qa", "qa", ""]
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "probe", return_value=(0, OCI_REGIONS)),
              patch.object(subprocess, "Popen") as launch):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        launch.assert_not_called()
        key = config.parent / "shared.pem"
        key.unlink()
        self.assertFalse(setup.reuse_oci(self.ui, "qa", "DEFAULT", "near-1", snapshots))
        self.assertEqual(config.read_bytes(), before)
        key.touch(mode=0o600)
        key.write_text("fixture")
        config.write_bytes(before + b"[qa]\nregion=external\n")
        self.assertFalse(setup.reuse_oci(self.ui, "qa", "DEFAULT", "near-1", snapshots))
        self.assertEqual(config.read_bytes(), before + b"[qa]\nregion=external\n")

    def test_oci_quota_is_distinct_from_other_bootstrap_failures(self):
        config, _ = self.oci_profiles()
        before = config.read_bytes()
        launch, run = Mock(return_value=setup.nullcontext(Mock(returncode=79))), Mock()
        self.assertFalse(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, launch,
                                             edit=False, profile="qa", run=run))
        launch.assert_called_once()
        run.assert_not_called()
        self.assertIn("límite de tres claves", str(self.ui.show.call_args))
        self.assertIn("reutilizar", str(self.ui.show.call_args))
        self.assertFalse(setup.oci_pending(config.parent, "qa"))
        self.assertEqual(config.read_bytes(), before)

    def test_oci_job_verifies_regions_without_exposing_inventory(self):
        config, _ = self.oci_profiles()
        before = config.read_bytes()
        with (patch.object(subprocess, "run", return_value=result(OCI_REGIONS)) as run,
              contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertEqual(setup.oci_command(["--profile", "DEFAULT", "--verify"]), 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][:4], ["oci", "iam", "region", "list"])
        self.assertEqual(output.getvalue().strip(), "OCI_REGIONS_VERIFIED")
        self.assertEqual(config.read_bytes(), before)

    def test_oci_job_verifies_only_its_own_root_and_exact_response(self):
        config, _ = self.oci_profiles()
        root = "ocid1.tenancy.oc1..fixture"
        config.write_text(config.read_text().replace("tenancy=t1", "tenancy=" + root))
        args = ["--profile", "DEFAULT", "--verify", "--compartment-id"]
        ok = result(OCI_REGIONS)
        with (patch.object(subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()) as err,
              contextlib.redirect_stdout(io.StringIO()) as out):
            self.assertEqual(setup.oci_command([*args, root + "other"]), 1)
            self.assertEqual(setup.oci_command([*args, "ocid1.user.oc1..fixture"]), 2)
            run.assert_not_called()
            run.side_effect = [ok, result(root + "other"), ok, result(root + "\n")]
            self.assertEqual(setup.oci_command([*args, root]), 1)
            self.assertEqual(setup.oci_command([*args, root]), 0)
            self.assertEqual(run.call_args.args[0][1:6], ["iam", "compartment", "get", "--compartment-id", root])
            self.assertEqual(out.getvalue().strip(), "OCI_COMPARTMENT_VERIFIED")
            self.assertNotIn(root, err.getvalue())

    def test_oci_named_failure_has_no_pending_profile_or_key(self):
        config, shared = self.oci_profiles()
        before = config.read_bytes()
        launch = Mock(side_effect=self.oci_browser)
        self.ui.menu.return_value = "s"
        with patch.object(setup, "publish_native_ini", return_value=False), patch.object(setup, "probe") as probe:
            self.assertFalse(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, launch, edit=False, profile="qa"))
        self.assertEqual(self.decision, b"-")
        self.assertEqual(set(config.parent.iterdir()), {config, shared})
        self.assertEqual(config.read_bytes(), before)
        probe.assert_not_called()
        launch.assert_called_once()

    def test_oci_discard_only_selected_legacy_marker_after_confirmation(self):
        config, key = self.oci_profiles()
        original = config.read_bytes()
        for suffix in ("one", "two"):
            folder = config.parent / ("luchtar-oci-" + suffix)
            folder.mkdir(mode=0o700)
            pending = folder / "pending"
            pending.touch(mode=0o600)
            pending.write_bytes(original)
        first, second = setup.oci_pending(config.parent)
        self.ui.menu.return_value = 2
        self.ui.confirm.return_value = False
        setup.discard_oci(self.ui, "DEFAULT", {config: original})
        self.assertTrue(second.exists())

        def change(*args):
            second.write_text("[DEFAULT]\nregion=changed\n")
            return True

        self.ui.confirm.side_effect = change
        setup.discard_oci(self.ui, "DEFAULT", {config: original})
        self.assertTrue(second.exists())
        self.ui.confirm.side_effect = None
        self.ui.confirm.return_value = True
        self.ui.menu.side_effect = ["discard", 2, "back"]
        with patch.object(setup, "native_detect", return_value="Instalado"), patch.object(setup, "native_verify"):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        self.assertFalse(second.exists())
        self.assertTrue(key.exists())
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(config.read_bytes(), original)

    def test_oci_parallel_jobs_isolate_profile_region_and_compartment(self):
        config, key = self.oci_profiles()
        with config.open("a") as stream:
            stream.write(f"[qa]\nuser=two\nregion=far-1\ntenancy=t2\nfingerprint=b\nkey_file={key}\n")
        before = config.read_bytes()
        barrier = threading.Barrier(2, timeout=5)
        sources = {}

        def query(args, **kwargs):
            env = setup.native_environment(args)
            profile = args[args.index("--profile") + 1]
            self.assertTrue(kwargs["detach"])
            self.assertEqual(env["OCI_CLI_PROFILE"], profile)
            self.assertNotIn("OCI_CLI_REGION", env)
            self.assertEqual(args[args.index("--cli-rc-file") + 1], os.devnull)
            path = Path(env["OCI_CLI_CONFIG_FILE"])
            settings = setup.parse_native_ini(path.read_bytes())
            self.assertEqual(settings.sections(), [profile])
            self.assertEqual(dict(settings[profile]), dict(setup.read_native_ini(config)[profile]))
            if args[1:4] == ["iam", "region", "list"]:
                self.assertNotIn("--compartment-id", args)
                sources[profile] = path
                barrier.wait()
                return 0, OCI_REGIONS
            self.assertEqual(sources[profile], path)
            self.assertEqual(args[1:6], ["iam", "compartment", "get", "--compartment-id",
                                         "ocid1.compartment.oc1.." + profile])
            self.assertEqual(args[-3:], ["--query", "data.id", "--raw-output"])
            return 0, args[5]

        def check(profile):
            return setup.oci_command(["--profile", profile, "--verify", "--compartment-id",
                                      "ocid1.compartment.oc1.." + profile])

        with (patch.dict(os.environ, {"OCI_CLI_PROFILE": "ambient", "OCI_CLI_REGION": "wrong"}),
              patch.object(setup, "probe", side_effect=query), contextlib.redirect_stdout(io.StringIO()),
              ThreadPoolExecutor(max_workers=2) as pool):
            self.assertEqual(list(pool.map(check, ("DEFAULT", "qa"))), [0, 0])
        self.assertNotEqual(sources["DEFAULT"], sources["qa"])
        self.assertFalse(any(path.exists() for path in sources.values()))
        self.assertEqual(config.read_bytes(), before)

    def test_oci_job_rejects_fallback_prompt_config_change_and_inaccessible_compartment(self):
        config, _ = self.oci_profiles()
        with config.open("a") as stream:
            stream.write("[incomplete]\nregion=far-1\n")
        args = ["--profile", "DEFAULT", "--verify", "--compartment-id", "ocid1.compartment.oc1..test"]
        with (patch.object(subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()) as errors,
              contextlib.redirect_stdout(io.StringIO()) as out):
            for name in ("missing", "incomplete", "../test", ""):
                self.assertNotEqual(setup.oci_command(["--profile", name, *args[2:]]), 0)
            for invalid in ([], args[:-1], args + ["--debug"], args[:-1] + ["--endpoint"]):
                self.assertEqual(setup.oci_command(invalid), 2)
            run.assert_not_called()
            ok = result(OCI_REGIONS)
            run.side_effect = [subprocess.CompletedProcess([], 1, "", "Private key passphrase:"),
                               ok, subprocess.CompletedProcess([], 1, "", "NotAuthorizedOrNotFound secret")]
            self.assertEqual(setup.oci_command(args), 1)
            run.assert_called_once()
            self.assertTrue(run.call_args.kwargs["start_new_session"])
            self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertIn("interaction_required", errors.getvalue())
            self.assertEqual(setup.oci_command(args), 1)
            self.assertEqual(run.call_count, 3)
            self.assertIn("GetCompartment: acceso denegado", errors.getvalue())
            for response in ("", "ocid1.compartment.oc1..wrong"):
                run.side_effect = [ok, result(response)]
                self.assertEqual(setup.oci_command(args), 1)
            self.assertIn("destino sin confirmar", errors.getvalue())
            self.assertNotIn("secret", errors.getvalue())
            self.assertEqual(out.getvalue(), "")

        def changed(*unused, **options):
            config.write_text("[DEFAULT]\nregion=changed\n")
            return ok

        with patch.object(subprocess, "run", side_effect=changed) as run, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(setup.oci_command(args), 1)
            run.assert_called_once()

    def test_oci_browser_stores_before_any_connection_check(self):
        config = self.home / ".oci/config"
        launch = Mock(side_effect=self.oci_browser)
        run = Mock(side_effect=AssertionError("Unexpected verification during enrollment"))
        with patch.object(setup, "prepare_native_tool", return_value=True):
            self.assertTrue(setup.native_setup("OCI CLI", setup.NATIVE["OCI CLI"], self.ui,
                                              root=ROOT, launch=launch, run=run))
        run.assert_not_called()
        self.assertEqual(self.decision, b"+")
        self.assertIn("Verificar conexión", str(self.ui.show.call_args))
        launch.assert_called_once()
        self.ui.menu.assert_called_once()
        self.assertEqual(launch.call_args.args[0][4], "n")
        self.ui.show.assert_called_once()
        key = Path(setup.read_native_ini(config)["DEFAULT"]["key_file"])
        self.assertEqual(key.read_text(), "-----BEGIN PRIVATE KEY-----\nfixture-private")
        self.assertTrue(key.with_name("oci_api_key_public.pem").is_file())
        self.assertFalse((key.parents[3] / "pending").exists())
        self.assertNotIn("pass_phrase", config.read_text())
        self.assertNotIn("fixture-", str(self.ui.mock_calls))

    def test_oci_save_error_preserves_active_profile_without_new_pending(self):
        config, shared = self.oci_profiles()
        original = config.read_bytes()
        launch = Mock(side_effect=self.oci_browser)
        with patch.object(setup, "publish_oci", side_effect=OSError):
            self.assertFalse(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, launch, edit=True))
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(self.decision, b"-")
        self.assertIn("revirtió", str(self.ui.show.call_args))
        self.assertEqual(set(config.parent.iterdir()), {config, shared})
        launch.assert_called_once()

    def test_oci_interrupt_before_and_after_publication_protects_active_keys(self):
        config, shared = self.oci_profiles()
        original = config.read_bytes()
        provider = setup.NATIVE["OCI CLI"]
        with patch.object(setup, "publish_oci", side_effect=KeyboardInterrupt):
            self.assertFalse(setup.configure_oci(provider, self.ui, self.oci_browser, edit=True))
        self.assertEqual(self.decision, b"-")
        self.assertEqual(config.read_bytes(), original)
        with patch.object(setup, "sync_provider_directory", side_effect=OSError):
            self.assertFalse(setup.configure_oci(provider, self.ui, self.oci_browser, edit=True))
        self.assertEqual(self.decision, b"+")
        self.assertTrue(Path(setup.read_native_ini(config)["DEFAULT"]["key_file"]).is_file())
        self.assertTrue(shared.exists())
        self.assertIn("conservó la clave", str(self.ui.show.call_args))

    def test_oci_concurrent_profile_using_new_key_prevents_rollback(self):
        config, shared = self.oci_profiles()

        publish = setup.publish_oci

        def race(path, profile, snapshots, staged):
            with config.open("ab") as out:
                out.write(staged.replace(b"[qa]", b"[external]"))
            return publish(path, profile, snapshots, staged)

        with patch.object(setup, "publish_oci", side_effect=race):
            self.assertFalse(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, self.oci_browser,
                                                 edit=False, profile="qa"))
        self.assertEqual(self.decision, b"+")
        active = setup.read_native_ini(config)
        self.assertNotIn("qa", active)
        self.assertTrue(Path(active["external"]["key_file"]).is_file())
        self.assertTrue(shared.exists())

    def test_oci_encrypted_login_does_not_verify_or_persist_phrase(self):
        self.ui.menu.return_value = "s"
        launch = Mock(side_effect=self.oci_browser)
        with patch.object(setup, "probe") as probe:
            self.assertTrue(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, launch, edit=False))
        probe.assert_not_called()
        self.assertEqual(self.decision, b"+")
        self.assertFalse(setup.oci_pending(self.home / ".oci"))
        self.assertNotIn("pass_phrase", (self.home / ".oci/config").read_text())
        self.assertNotIn("fixture-phrase", str((self.ui.mock_calls, launch.call_args)))

    def test_oci_tui_verification_rejection_after_enrollment_keeps_key_and_profile(self):
        config = self.home / ".oci/config"
        self.ui.menu.side_effect = ["configure", "n", "verify", "back"]
        snapshots = []

        def rejected(args, **options):
            snapshots.append(config.read_bytes())
            self.assertEqual(args[:4], ["oci", "iam", "region", "list"])
            self.assertEqual(self.decision, b"+")
            options["diagnostic"](setup.native_failure(1, "NotAuthenticated fixture-secret"))
            return 1, "fixture-secret"

        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(subprocess, "Popen", side_effect=self.oci_browser) as launch,
              patch.object(setup, "preserve_oci_terminal", return_value=setup.nullcontext()),
              patch.object(setup, "probe", side_effect=rejected) as probe):
            tui.Administration(selector, setup, ui=self.ui).native("OCI CLI")
        self.assertIn("Sin verificar", str(self.ui.menu.call_args_list[2]))
        self.assertFalse(probe.call_args_list[0].kwargs["detach"])
        self.assertIn("ListRegions", str(self.ui.show.call_args))
        self.assertIn("credencial rechazada", str(self.ui.show.call_args))
        self.assertIn("Acceso rechazado", str(self.ui.menu.call_args))
        self.assertNotIn("fixture-secret", str(self.ui.mock_calls))
        self.assertEqual(snapshots, [config.read_bytes()] * 2)
        self.assertTrue(Path(setup.read_native_ini(config)["DEFAULT"]["key_file"]).is_file())
        self.assertFalse(setup.oci_pending(config.parent))
        launch.assert_called_once()

    def test_oci_existing_default_does_not_repeat_registration(self):
        self.oci_profiles()
        with (patch.object(setup, "prepare_native_tool", return_value=True),
              patch.object(setup, "native_verify", return_value=True) as verify, patch.object(setup, "oci_registration") as wizard):
            setup.native_setup("OCI CLI", setup.NATIVE["OCI CLI"], self.ui, root=ROOT)
        verify.assert_called_once()
        wizard.assert_not_called()

    def test_oci_browser_rejects_unexpected_path_or_fields_and_incomplete_callback(self):
        provider = setup.NATIVE["OCI CLI"]
        run = Mock()
        directory = self.home / ".oci"
        for case in ("missing", "other", "fields", "protection"):
            with self.subTest(case=case):
                def wizard(args, *, env):
                    if case == "missing":
                        return
                    InfrastructureSetup.stage_oci(self, args, env=env)
                    candidate = Path(env["OCI_CLI_CONFIG_FILE"])
                    if case == "protection":
                        key = Path(env["HOME"]) / ".oci/sessions/DEFAULT/oci_api_key.pem"
                        key.write_text("-----BEGIN ENCRYPTED PRIVATE KEY-----\nfixture-private")
                    elif case == "other":
                        candidate.write_text(candidate.read_text().replace("oci_api_key.pem", "other.pem"))
                    else:
                        candidate.write_text(candidate.read_text() + "other=fixture-only\n")
                    return 0
                with patch.object(self, "stage_oci", side_effect=wizard):
                    self.assertFalse(setup.configure_oci(provider, self.ui, self.oci_browser, edit=True, run=run))
                self.assertEqual(self.decision, b"-")
                self.assertNotIn("fixture-", str(self.ui.mock_calls))
                self.assertFalse((directory / "config").exists())
                self.assertFalse(list(directory.glob("luchtar-oci-*/pending")))
                self.assertFalse(list(directory.glob(".oci-setup-*")))
        run.assert_not_called()

    def test_oci_resumes_previous_browser_registration_without_browser_or_overwrite(self):
        home = self.home / ".oci/luchtar-oci-previous"
        home.mkdir(mode=0o700, parents=True)
        key = home / ".oci/sessions/DEFAULT/oci_api_key.pem"
        key.parent.mkdir(parents=True)
        key.touch(mode=0o600)
        pending = home / "pending"
        pending.touch(mode=0o600)
        pending.write_text("[DEFAULT]\nuser=fixture\nfingerprint=fixture\n"
                           f"key_file={key}\ntenancy=fixture\nregion=after\n")
        self.ui.menu.return_value = pending
        config = home.parent / "config"
        launch = Mock()

        def change_during_query(args):
            config.touch(mode=0o600)
            config.write_text("[DEFAULT]\nregion=external\n")
            return 0, OCI_REGIONS

        provider = setup.NATIVE["OCI CLI"]
        self.assertFalse(setup.configure_oci(provider, self.ui, launch, edit=False, run=change_during_query))
        self.assertEqual(config.read_text(), "[DEFAULT]\nregion=external\n")
        self.assertTrue(pending.exists())
        config.unlink()
        self.assertTrue(setup.configure_oci(provider, self.ui, launch, edit=False,
                                            run=Mock(return_value=(0, OCI_REGIONS))))
        self.assertTrue(key.exists())
        self.assertFalse(pending.exists())
        self.assertEqual(self.ui.menu.call_count, 2)
        self.ui.command_result.assert_not_called()
        launch.assert_not_called()

    def test_oci_resume_rejects_link_without_starting_login(self):
        directory = self.home / ".oci/luchtar-oci-fixture"
        directory.mkdir(mode=0o700, parents=True)
        (directory / "pending").symlink_to(self.home / "unrelated")
        launch, run = Mock(), Mock()
        with self.assertRaises(PermissionError):
            setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, launch, edit=False, run=run)
        launch.assert_not_called()
        run.assert_not_called()

    def test_oci_wizard_leaves_prompts_on_stderr_and_preserves_config_on_failure(self):
        directory = self.home / ".oci"
        directory.mkdir(mode=0o700)
        config = directory / "config"
        config.touch(mode=0o600)
        original = "[DEFAULT]\nregion = fixture-region\n"
        config.write_text(original)
        with patch.object(subprocess, "Popen", return_value=setup.nullcontext(Mock(returncode=1))) as run:
            self.assertFalse(setup.configure_oci(setup.NATIVE["OCI CLI"], self.ui, None, edit=True))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][4:8], ["n", "oci", "setup", "bootstrap"])
        self.assertIsNone(run.call_args.kwargs.get("stderr"))
        self.assertEqual(config.read_text(), original)
        self.assertIn("exit 1", str(self.ui.show.call_args))

    def test_oci_browser_and_disconnect_keep_key_and_other_sections(self):
        directory = self.home / ".oci"
        directory.mkdir(mode=0o700)
        key = directory / "fixture-key"
        key.touch(mode=0o600)
        config = directory / "config"
        config.touch(mode=0o600)
        default = f"[DEFAULT]\nuser = previous-user\nregion = before\ntenancy = old\nfingerprint = old\nkey_file = {key}\n"
        original = default + "[OTHER]\nregion = unchanged\n"
        config.write_text(original)
        rc = directory / "oci_cli_rc"
        preferences = (b"[DEFAULT]\noutput = table\nquery = data\n"
                       b"iam.region.list.query = data[0]\nauth = security_token\n")
        rc.touch(mode=0o600)
        rc.write_bytes(preferences)
        provider = setup.NATIVE["OCI CLI"]
        verdict = (0, OCI_REGIONS)
        def query(args):
            selected = Path(args[args.index("--config-file") + 1])
            self.assertTrue(selected.name == "config" or str(selected).startswith("/proc/"))
            self.assertEqual(args, ["oci", "iam", "region", "list", "--config-file", str(selected),
                                    "--profile", "DEFAULT", "--auth", "api_key", "--cli-rc-file", os.devnull,
                                    "--output", "json"])
            self.assertEqual(rc.read_bytes(), preferences)
            return verdict

        run = Mock(side_effect=query)
        self.assertFalse(setup.native_disconnect("OCI CLI", provider, self.ui, root=ROOT, run=run))
        self.assertEqual(config.read_bytes(), original.encode())
        self.assertIn("depende de DEFAULT", str(self.ui.show.call_args))
        run.assert_not_called()
        for invalid in ("", "invalid", "{}", '{"data":[]}', '{"data":"old"}', '{"data":[{}]}',
                        '{"data":[{"name":"ok"},null]}', '{"data":[{"name":"malformed name"}]}'):
            verdict = (0, invalid)
            self.assertFalse(setup.native_verify("OCI CLI", provider, self.ui, root=ROOT, run=run))
            self.assertIn("lista válida de regiones", str(self.ui.show.call_args))
        verdict = (0, OCI_REGIONS)
        self.assertTrue(setup.native_verify("OCI CLI", provider, self.ui, root=ROOT, run=run))
        self.assertIn("ListRegions", str(self.ui.show.call_args))
        self.assertNotIn("fixture-region-1", str(self.ui.show.call_args))

        with patch.object(setup, "prepare_native_tool", return_value=True):
            self.assertFalse(setup.native_setup("OCI CLI", provider, self.ui, root=ROOT,
                                                run=run, launch=self.oci_browser, edit=True))
            self.assertEqual(config.read_text(), original)
            self.assertIn("configuración efectiva de otro perfil", str(self.ui.show.call_args))

            other = ("[OTHER]\nuser = other-user\ntenancy = other-tenancy\n"
                     f"fingerprint = other-fingerprint\nkey_file = {key}\nregion = unchanged\n")
            expected = default + other
            config.write_text(expected)
            before = configparser.ConfigParser(interpolation=None)
            before.read(config)
            self.assertFalse(setup.oci_pending(directory))
            self.assertEqual(self.decision, b"-")
            self.assertTrue(setup.native_setup("OCI CLI", provider, self.ui, root=ROOT,
                                               run=run, launch=self.oci_browser, edit=True))
            after = configparser.ConfigParser(interpolation=None)
            after.read(config)
            self.assertEqual(dict(after["OTHER"]), dict(before["OTHER"]))
            settings = setup.read_native_ini(config)
            self.assertEqual(settings["DEFAULT"]["region"], "after")
            self.assertEqual(dict(settings["OTHER"]), dict(before["OTHER"]))
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            signing_key = Path(settings["DEFAULT"]["key_file"])
            self.assertTrue(setup.native_disconnect("OCI CLI", provider, self.ui, root=ROOT, run=run))
            self.assertEqual(setup.read_native_ini(config).sections(), ["OTHER"])
            self.assertEqual(dict(setup.read_native_ini(config)["OTHER"]), dict(before["OTHER"]))
            config.write_text("[DEFAULT]\n" + other)
            self.assertTrue(setup.native_disconnect("OCI CLI", provider, self.ui, root=ROOT, run=run))
            self.assertEqual(setup.read_native_ini(config).sections(), ["OTHER"])
            self.assertTrue(signing_key.is_file())
            self.assertTrue(key.is_file())
            self.assertEqual(rc.read_bytes(), preferences)

    def test_gcloud_targets_active_account_and_discards_token_output(self):
        account = "fixture@example.invalid"
        provider = setup.NATIVE["Google Cloud CLI"]
        accounts = json.dumps([{"account": account, "status": "ACTIVE"}, {"account": "other@example.invalid"}])
        run = Mock(side_effect=[(0, accounts), (0, "{}"), (0, "synthetic-token")])
        self.assertTrue(setup.native_verify("Google Cloud CLI", provider, self.ui, root=ROOT, run=run))
        self.assertEqual(run.call_args.args[0], ["gcloud", "auth", "print-access-token", "--account", account, "--quiet"])
        self.assertNotIn("synthetic-token", str(self.ui.show.call_args))
        self.assertIn("sin evaluar", str(self.ui.show.call_args))
        run = Mock(side_effect=[(0, accounts), (0, "{}"), (0, " \n")])
        self.assertFalse(setup.native_verify("Google Cloud CLI", provider, self.ui, root=ROOT, run=run))
        self.assertIn("respuesta sin token", str(self.ui.show.call_args))
        run = Mock(side_effect=[(0, accounts), (0, '{"auth":{"credential_file_override":"fixture"}}')])
        self.assertFalse(setup.native_verify("Google Cloud CLI", provider, self.ui, root=ROOT, run=run))
        self.assertEqual(run.call_count, 2)

    def test_gcloud_login_and_cancel_preserve_existing_selection_and_adc(self):
        account, other = "first@example.invalid", "second@example.invalid"
        original = (0, json.dumps([{"account": account, "status": "ACTIVE"}]))
        both = (0, json.dumps([{"account": account, "status": "ACTIVE"}, {"account": other}]))
        adc = self.home / ".config/gcloud/application_default_credentials.json"
        adc.parent.mkdir(parents=True)
        adc.write_text("synthetic ADC")
        self.ui.entry.return_value = other
        launch = Mock(return_value=0)
        run = Mock(side_effect=[original, (0, "{}"), both])
        self.assertTrue(setup.connect_gcloud(self.ui, run=run, launch=launch))
        args = ["gcloud", "auth", "login", other, "--no-activate", "--no-launch-browser"]
        launch.assert_called_once_with(args)
        self.ui.confirm.return_value = False
        self.assertIsNone(setup.connect_gcloud(self.ui, account=other, launch=launch,
                                              run=Mock(side_effect=[both, (0, "{}")])))
        launch.assert_called_once()
        self.ui.confirm.return_value = True
        launch.return_value = 1
        self.assertFalse(setup.connect_gcloud(self.ui, account=other, launch=launch,
                                              run=Mock(side_effect=[both, (0, "{}")])))
        self.assertEqual(launch.call_args.args[0], args + ["--force"])
        launch.return_value = 0
        self.assertFalse(setup.connect_gcloud(self.ui, run=Mock(side_effect=[original, (0, "{}"), original]),
                                               launch=launch))
        self.assertEqual(adc.read_text(), "synthetic ADC")

    def test_gcloud_suggests_play_only_after_adding_an_account(self):
        account = "new@example.invalid"
        existing = {"first@example.invalid": True}
        single = {account: False}
        self.ui.entry.return_value = account
        for before, after, reconnect in (({}, single, False), (existing, existing | single, False),
                                         (single, single, True), ({}, {}, False)):
            with self.subTest(before=before, after=after, reconnect=reconnect):
                self.ui.reset_mock()
                with (patch.object(setup, "gcloud_accounts", side_effect=[before, after]),
                      patch.object(setup, "gcloud_config_error", return_value=None)):
                    success = setup.connect_gcloud(self.ui, account=account if reconnect else None, launch=lambda args: 0)
                self.assertEqual(success, account in after)
                self.ui.confirm.assert_called_once()
                self.ui.show.assert_called_once()
                text = " ".join(self.ui.show.call_args.args[1])
                self.assertNotIn(account, text)
                if success and not reconnect:
                    for phrase in ("Verificar proyecto", "Google Play", "Luchtar", "sin claves permanentes",
                                   "Play Console", "sin publicar nada"):
                        self.assertIn(phrase, text)
                    self.assertEqual("qué cuenta" in text, bool(before))
                else:
                    self.assertNotIn("Google Play", text)

    def test_gcloud_tui_selects_only_when_needed_and_probes_chosen_project(self):
        first, other = "first@example.invalid", "other@example.invalid"
        admin = tui.Administration(selector, setup, ui=self.ui)
        self.assertEqual(admin.gcloud_options({}, []), [("add", "Conectar cuenta")])
        single = admin.gcloud_options({first: False}, [])
        self.assertEqual(single[0][0], "project")
        accounts = {first: True, other: False}
        self.ui.menu.side_effect = ["account:" + other, "project", "back"]
        self.ui.entry.return_value = "sample-test"
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "gcloud_accounts", return_value=accounts),
              patch.object(setup, "gcloud_project", return_value=None) as check):
            admin.native("Google Cloud CLI")
        options = self.ui.menu.call_args_list[0].args[1]
        self.assertEqual([key for key, _ in options[:2]], ["account:" + first, "account:" + other])
        check.assert_called_once_with(other, "sample-test", cwd=admin.root)
        self.assertIn("sample-test", str(self.ui.show.call_args))

    def test_gcloud_selector_requires_managed_launcher_and_passes_the_exact_target(self):
        args = ["--account", "one@example.invalid", "--project", "first-123", "--verify"]
        with (patch.object(selector.project_local, "managed_revision", side_effect=[False, True]),
              patch.object(selector, "load_tool", return_value=setup),
              patch.object(setup, "activate_native_paths"), contextlib.redirect_stderr(io.StringIO()),
              patch.object(setup, "gcloud_command", return_value=0) as command):
            self.assertEqual(selector.main(["gcloud", *args]), 2)
            command.assert_not_called()
            self.assertEqual(selector.main(["gcloud", *args]), 0)
            command.assert_called_once_with(args)

    def test_gcloud_parallel_projects_use_explicit_accounts_and_no_overrides(self):
        a, b = "one@example.invalid", "two@example.invalid"
        identities = json.dumps([{"account": a, "status": "ACTIVE"}, {"account": b}])
        barrier = threading.Barrier(2, timeout=5)
        seen = []

        def native(args, *, env, **kwargs):
            self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", env)
            self.assertNotIn("CLOUDSDK_CORE_ACCOUNT", env)
            self.assertNotIn("CLOUDSDK_CORE_PROJECT", env)
            self.assertNotIn("CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT", env)
            self.assertEqual(env["CLOUDSDK_CONFIG"], str(self.home / ".config/gcloud"))
            if args[:3] == ["gcloud", "auth", "list"]:
                return result(identities)
            if args[:3] == ["gcloud", "config", "list"]:
                return result('{"core":{"project":"unrelated"}}')
            self.assertEqual(args[:3], ["gcloud", "projects", "describe"])
            self.assertEqual(args[4:], ["--account", args[5], "--project", args[3],
                                        "--format=value(projectId)", "--quiet"])
            seen.append((args[5], args[3]))
            barrier.wait()
            return result(args[3] + "\n")

        def check(pair):
            return setup.gcloud_command(["--account", pair[0], "--project", pair[1], "--verify"])

        ambient = dict.fromkeys(("GOOGLE_APPLICATION_CREDENTIALS", "CLOUDSDK_CORE_ACCOUNT",
                                 "CLOUDSDK_CORE_PROJECT", "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT"), "override")
        with (patch.dict(os.environ, ambient), patch.object(subprocess, "run", side_effect=native),
              contextlib.redirect_stdout(io.StringIO()) as out, ThreadPoolExecutor(max_workers=2) as pool):
            for second in (a, b):
                targets = [(a, "first-123"), (second, "other-123")]
                seen.clear()
                self.assertEqual(list(pool.map(check, targets)), [0, 0])
                self.assertCountEqual(seen, targets)
        self.assertEqual(out.getvalue().splitlines(), ["GCLOUD_PROJECT_VERIFIED"] * 4)

    def test_gcloud_job_rejects_missing_account_override_wrong_target_and_sanitizes_errors(self):
        account = "fixture@example.invalid"
        args = ["--account", account, "--project", "test-project", "--verify"]
        present = result(json.dumps([{"account": account}]))
        with (patch.object(subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()) as out,
              contextlib.redirect_stderr(io.StringIO()) as err):
            for invalid in ([], args[:-1], args + ["--quiet"], ["--account", "--all", *args[2:]],
                            [*args[:3], "Wrong project", "--verify"]):
                self.assertNotEqual(setup.gcloud_command(invalid), 0)
            run.assert_not_called()
            self.assertIn("ID de proyecto inválido", err.getvalue())
            run.return_value = result('[{"account":"another@example.invalid","status":"ACTIVE"}]')
            self.assertEqual(setup.gcloud_command(args), 1)
            run.assert_called_once()
            self.assertIn("Cuenta ausente", err.getvalue())
            for config in ('{"auth":{"impersonate_service_account":"sensitive"}}',
                           '{"auth":{"access_token_file":"sensitive"}}', "null"):
                run.side_effect = [present, result(config)]
                self.assertEqual(setup.gcloud_command(args), 1)
            for response, expected in ((result("sensitive"), "no confirmó"),
                                       (subprocess.CompletedProcess([], 1, "", "Reauthentication is needed sensitive"),
                                        "sesión de Google Cloud vencida"),
                                       (subprocess.CompletedProcess([], 1, "", "PERMISSION_DENIED: sensitive"),
                                        "acceso denegado")):
                run.side_effect = [present, result("{}"), response]
                self.assertEqual(setup.gcloud_command(args), 1)
                self.assertIn(expected, err.getvalue())
            self.assertNotIn("sensitive", err.getvalue())
            self.assertNotIn(account, err.getvalue())
            self.assertEqual(out.getvalue(), "")

    def test_gcloud_revoke_requires_explicit_current_selection_and_confirmation(self):
        account = "fixture@example.invalid"
        other = {"account": "other@example.invalid", "status": "ACTIVE"}
        both = (0, json.dumps([other, {"account": account}]))
        launch = Mock(return_value=0)
        self.assertFalse(setup.native_disconnect("Google Cloud CLI", {}, self.ui, root=ROOT, launch=launch))
        self.ui.confirm.return_value = False
        self.assertFalse(setup.disconnect_gcloud(self.ui, account, run=Mock(side_effect=[both, (0, "{}")]),
                                                launch=launch))
        self.assertIn("Jobs", str(self.ui.confirm.call_args))
        self.ui.confirm.return_value = True
        self.assertFalse(setup.disconnect_gcloud(self.ui, account, run=Mock(side_effect=[both, (0, "{}"), (0, "[]")]),
                                                 launch=launch))
        launch.assert_not_called()
        for after, removed in (((0, json.dumps([other])), True), (both, False), ((1, ""), False), ((0, ""), False)):
            with self.subTest(removed=removed):
                launch.reset_mock()
                run = Mock(side_effect=[both, (0, "{}"), both, after])
                self.assertEqual(setup.disconnect_gcloud(self.ui, account, run=run, launch=launch), removed)
                launch.assert_called_once_with(["gcloud", "auth", "revoke", account])
                self.assertEqual(run.call_args.args[0], list(setup.GCLOUD_ACCOUNTS))

    def test_oci_tui_reuses_native_getpass_and_restores_terminal_while_cli_stays_detached(self):
        directory = self.home / ".oci"
        directory.mkdir(mode=0o700)
        config = directory / "config"
        config.touch(mode=0o600)
        original = ("[DEFAULT]\nregion = fixture-region\nuser = ocid1.user.oc1..fixture\n"
                    "tenancy = fixture\nfingerprint = fixture\nkey_file = /fixture.pem\n")
        config.write_text(original)
        executable = self.home / "oci"
        executable.write_text(f"#!{sys.executable}\nimport getpass\n"
                              "assert getpass.getpass('Private key passphrase:') == 'fixture-only'\n"
                              f"print({OCI_REGIONS!r})\n")
        executable.chmod(0o700)
        script = """
import os
from pathlib import Path
import termios
from unittest.mock import Mock, patch
from test_administration import setup, tui, selector
# Open the PTY as a session leader to give getpass its controlling terminal.
os.close(os.open(os.ttyname(0), os.O_RDONLY))
original = termios.tcgetattr(0)
ui = Mock()
ui.menu.side_effect = ['verify', 'verify', 'verify', 'back']
ui.show.side_effect = lambda title, lines: print(*lines, sep='\\n', flush=True)
ui.command_result.side_effect = ui.show.side_effect
ui.progress.side_effect = lambda message: print(message, flush=True)
probe = setup.probe
timeouts = iter([120, 2, 120])

def limit_prompt(args, **kwargs):
    if kwargs['detach']:
        return probe(args, **kwargs)
    assert kwargs['timeout'] == 120 and not kwargs['detach']
    kwargs['timeout'] = next(timeouts)
    return probe(args, **kwargs)

with (patch.object(setup, 'native_detect', return_value='Instalado'),
      patch.object(setup, 'configure_oci') as wizard,
      patch.object(setup, 'probe', side_effect=limit_prompt)):
    menus = ui.menu.side_effect
    def next_choice(*args, **kwargs):
        assert termios.tcgetattr(0) == original
        return next(menus)
    ui.menu.side_effect = next_choice
    tui.Administration(selector, setup, ui=ui).native('OCI CLI')
    wizard.assert_not_called()
assert termios.tcgetattr(0) == original
assert setup.integration_verify(Path.cwd(), 'OCI CLI') == 1
"""
        master, slave = pty.openpty()
        output = b""
        try:
            with subprocess.Popen([sys.executable, "-B", "-c", script], stdin=slave, stdout=slave, stderr=slave,
                                  cwd=ROOT, start_new_session=True, env={**os.environ, "HOME": str(self.home),
                                  "PATH": f"{self.home}:/usr/bin:/bin", "PYTHONPATH": "tests"}) as process:
                def read_until(fragment, start=0):
                    nonlocal output
                    while fragment not in output[start:]:
                        self.assertTrue(select.select([master], [], [], 8)[0], output)
                        output += os.read(master, 4096)
                    return output.index(fragment, start) + len(fragment)

                try:
                    prompt = b"Private key passphrase:"
                    first = read_until(prompt)
                    self.assertIn(b"OCI pedir", output)
                    os.write(master, b"fixture-only\n")
                    second = read_until(prompt, first)
                    read_until(b"tiempo de espera agotado", second)
                    read_until(prompt, second)
                    os.write(master, b"\x03")
                    read_until(b'"state": "interaction_required"')
                    self.assertEqual(process.wait(timeout=8), 0, output)
                finally:
                    if process.poll() is None:
                        process.kill()
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(output.count(b"Private key passphrase:"), 3, output)
        self.assertIn(b"ListRegions", output)
        self.assertNotIn(b"fixture-region-1", output)
        self.assertIn("Operación cancelada".encode(), output)
        self.assertNotIn(b"fixture-only", output)
        self.assertEqual(config.read_text(), original)

    def test_aws_verify_reports_sanitized_native_category_and_timeout(self):
        name = "AWS CLI v2"
        config = self.home / ".aws/config"
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600)
        config.write_text("[default]\nsso_account_id = 000000000000\nsso_role_name = Example\n"
                          "sso_region = sample\nsso_start_url = https://fixture.invalid/start\n")
        for native, expected in ((subprocess.CompletedProcess([], 253, "fixture-stdout",
                                                               "AccessDenied fixture-stderr"), "exit 253"),
                                 (subprocess.TimeoutExpired(["fixture-argv"], 20), "tiempo de espera agotado")):
            with self.subTest(expected=expected), patch.object(setup.subprocess, "run", side_effect=[native]):
                self.assertFalse(setup.native_verify(name, setup.NATIVE[name], self.ui, root=ROOT))
                details = str(self.ui.show.call_args)
                self.assertIn("Identidad STS de default", details)
                self.assertIn(expected, details)
                if expected.startswith("exit"):
                    self.assertIn("acceso denegado", details)
                self.assertNotIn("fixture-", details)

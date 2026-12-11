"""Fixture-only coverage of optional infrastructure installation and native setup."""
import configparser
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_administration import ROOT, setup, tui, selector


CLOUD_NAMES = {"aws": "AWS CLI v2", "oci": "OCI CLI", "gcloud": "Google Cloud CLI"}


def result(output=""):
    return subprocess.CompletedProcess([], 0, stdout=output, stderr="")


class InfrastructureSetup(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.ui = Mock()
        self.ui.confirm.return_value = True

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
        for missing, scenario, expected in (
            ((), "present", True),
            (("unzip",), "installed", True),
            (("gpg",), "installed", True),
            (("unzip", "gpg"), "installed", True),
            (("gpg",), "cancel", None),
            (("gpg",), "no sudo", False),
            (("gpg",), "no apt", False),
            (("gpg",), "apt failure", False),
            (("gpg",), "unsupported", False),
            (("gpg",), "still missing", False),
        ):
            with self.subTest(missing=missing, scenario=scenario):
                available = {"sudo", "apt-get", "unzip", "gpg"} - set(missing)
                if scenario in {"no sudo", "no apt"}:
                    available.remove("sudo" if scenario == "no sudo" else "apt-get")
                self.ui.confirm.reset_mock()
                self.ui.confirm.side_effect = [True, scenario != "cancel"]

                def apt(command):
                    self.assertTrue(sentinel.exists())
                    self.assertEqual(command, ["sudo", "apt-get", "install", *missing])
                    if scenario == "installed":
                        available.update(missing)
                    return 1 if scenario == "apt failure" else 0

                with (patch.object(shutil, "which", side_effect=lambda binary: binary if binary in available else None),
                      patch.object(setup, "ubuntu", return_value=scenario != "unsupported"),
                      patch.object(setup, "execute", side_effect=apt) as launch,
                      patch.object(setup, "download", side_effect=OSError("fixture stops before download")) as download,
                      patch.object(setup.subprocess, "run") as installer):
                    if expected is True:
                        self.assertFalse(setup.install_cloud("aws", "AWS CLI v2", self.ui))
                        self.assertIn("Descarga del instalador AWS", str(self.ui.show.call_args))
                        download.assert_called_once()
                        self.assertFalse(target.exists())
                        target.mkdir(mode=0o700)
                        (target / setup.INSTALL_MARKER).touch(mode=0o600)
                        sentinel.touch()
                    else:
                        self.assertIs(setup.install_cloud("aws", "AWS CLI v2", self.ui), expected)
                        download.assert_not_called()
                        self.assertTrue(sentinel.exists())
                    installer.assert_not_called()
                self.assertEqual(launch.call_count, int(scenario in {"installed", "apt failure", "still missing"}))
                if launch.called or scenario == "cancel":
                    self.assertIn("sudo se usa solo para estos paquetes", self.ui.confirm.call_args.args[1][1])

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
with (patch.object(setup, "download", side_effect=pause),
      patch.object(setup.subprocess, "run", side_effect=pause),
      patch.object(setup, "prepare_aws_install", return_value=True)):
    setup.install_cloud(sys.argv[1], CLOUD_NAMES[sys.argv[1]], Mock())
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

                def fake_download(url, location):
                    self.assertTrue(url.startswith(("https://awscli.amazonaws.com/", "https://dl.google.com/")))
                    location.write_bytes(b"cloud-archive-fixture")

                def fake_run(command, **kwargs):
                    executable = Path(command[0])
                    self.assertNotIn("sudo", command)
                    if command[-1] == "--version":
                        self.assertEqual(executable, target / "bin" / tool if key != "gcloud"
                                         else executable.parents[2] / "google-cloud-sdk/bin/gcloud")
                        if key == "aws":
                            self.assertTrue(executable.is_symlink())
                            return result(output=executable.read_text())
                        return result(output="Google Cloud SDK 594.0.1" if key == "gcloud" else "fixture version")
                    if key == "oci" and command[1:3] == ["-m", "venv"]:
                        (target / "bin").mkdir()
                        for name in ("python", "python3", "pip"):
                            binary = target / "bin" / name
                            binary.write_text("#!/bin/sh\nexit 99\n")
                            binary.chmod(0o700)
                    elif key == "gcloud":
                        self.assertEqual(command[:2], ["tar", "-xzf"])
                        (Path(command[-1]) / "google-cloud-sdk").mkdir()
                    elif key == "aws":
                        self.assertEqual(kwargs["env"]["XDG_BIN_HOME"], str(target / "bin"))
                        binary = target / "aws-cli/v2/current/aws"
                        binary.parent.mkdir(parents=True)
                        binary.write_text("aws-cli/2.0.0")
                        (target / "bin").mkdir()
                        (target / "bin/aws").symlink_to(binary)
                    else:
                        self.assertEqual(command[-2:], ["install", "oci-cli==3.97.1"])
                        binary = target / "bin/oci"
                        binary.write_text(f"#!{target / 'bin/python'}\n")
                        binary.chmod(0o700)
                    return result()

                digest = setup.hashlib.sha256(b"cloud-archive-fixture").hexdigest()
                with patch.object(setup, "download", side_effect=fake_download), \
                        patch.object(setup.subprocess, "run", side_effect=fake_run), \
                        patch.object(setup, "prepare_aws_install", return_value=True), \
                        patch.object(setup.platform, "machine", return_value="x86_64"), \
                        patch.dict(setup.GCLOUD_ARCHIVE, x86_64=("x86_64", digest)), \
                        patch.object(setup.hashlib, "file_digest", create=True, side_effect=AttributeError):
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
                with patch.object(setup, "download", side_effect=OSError), \
                        patch.object(setup.subprocess, "run", side_effect=OSError):
                    self.assertFalse(setup.install_cloud(key, CLOUD_NAMES[key], self.ui))
                self.assertFalse((setup.provider_directory() / key).exists())
        self.ui.confirm.return_value = False
        with patch.object(setup, "download") as download:
            self.assertIsNone(setup.install_cloud("oci", "OCI CLI", self.ui))
            download.assert_not_called()


    def test_gcloud_install_rejects_architecture_digest_and_wrong_version_before_publication(self):
        name = "Google Cloud CLI"
        target = setup.provider_directory() / "gcloud"
        content = b"fixture archive"
        with (patch.object(setup.platform, "machine", return_value="riscv64"),
              patch.object(setup, "download") as download):
            self.assertFalse(setup.install_cloud("gcloud", name, self.ui))
            self.assertIn("Arquitectura", str(self.ui.show.call_args))
            download.assert_not_called()
        with (patch.object(setup.platform, "machine", return_value="x86_64"),
              patch.object(setup, "download", side_effect=lambda _, path: path.write_bytes(content)),
              patch.object(setup.subprocess, "run") as execute):
            self.assertFalse(setup.install_cloud("gcloud", name, self.ui))
            self.assertIn("SHA-256", str(self.ui.show.call_args))
            execute.assert_not_called()
            digest = setup.hashlib.sha256(content).hexdigest()
            with patch.dict(setup.GCLOUD_ARCHIVE, x86_64=("x86_64", digest)):
                execute.side_effect = [result(), result(output="Google Cloud SDK 1.0.0")]
                self.assertFalse(setup.install_cloud("gcloud", name, self.ui))
                self.assertIn("versión fijada", str(self.ui.show.call_args))
        self.assertFalse(target.exists())

    def test_aws_existing_keys_verify_before_replacing_only_default_keys(self):
        directory = self.home / ".aws"
        directory.mkdir(mode=0o700)
        path = directory / "credentials"
        original = "[default]\naws_access_key_id = PREVIOUSFIXTURE\n[other]\nregion = eu-west-1\n"
        path.touch(mode=0o600)
        path.write_text(original)
        self.ui.menu.return_value = "keys"
        launch = Mock(side_effect=AssertionError("Native args must not contain credentials"))

        def sts(_args, **options):
            candidate = Path(options["env"]["AWS_SHARED_CREDENTIALS_FILE"])
            self.assertEqual(candidate.stat().st_mode & 0o777, 0o600)
            self.assertIn("fixtureSessionToken", candidate.read_text())
            self.assertIn("[other]", candidate.read_text())
            self.assertEqual(path.read_text(), original)
            if interleaved:
                config = directory / "config"
                config.touch(mode=0o600)
                config.write_text("# edited during STS\n")
            return (*verdict, None)

        identity = (0, '{"Arn":"arn:aws:iam::000000000000:user/fixture"}')
        for verdict, interleaved in (((1, ""), False), (identity, True), (identity, False)):
            self.ui.entry.side_effect = ["ASIA" + "0" * 16, "fixtureSecretNotARealCredential", "fixtureSessionToken"]
            with patch.object(setup, "cloud_probe", side_effect=sts):
                self.assertEqual(setup.configure_aws(self.ui, launch), verdict[0] == 0 and not interleaved)
            if interleaved:
                self.assertEqual(path.read_text(), original)
                self.assertEqual((directory / "config").read_text(), "# edited during STS\n")
        self.assertTrue(all(call.kwargs["secret"] for call in self.ui.entry.call_args_list))
        self.assertIn("fixtureSessionToken", path.read_text())
        launch.assert_not_called()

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
        self.assertEqual(dict(setup.read_native_ini(config)["default"]), {"region": "fixture-region"})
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
            self.assertIn("todas sus sesiones", consent)
            self.assertIn("intenta invalidar tokens de IAM Identity Center en remoto", consent)
            self.ui.confirm.return_value = True
            self.assertTrue(disconnect())
            launch.assert_called_once_with(["aws", "sso", "logout"])
            launch.reset_mock()
            self.assertIn("logout SSO local", str(self.ui.show.call_args))
            self.assertIn("Invalidación remota de tokens sin confirmar", str(self.ui.show.call_args))
            self.assertEqual(config.read_text(), base + sso)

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
        self.ui.menu.return_value = "sso"
        session = ("[default]\nsso_session = Mi sesión\nsso_account_id = 000000000000\nsso_role_name = Example\n"
                   "[sso-session 'Mi sesión']\nsso_start_url = https://fixture.invalid/start\nsso_region = sample-region\n")

        def wizard(args, *, env):
            self.assertEqual(args, ["aws", "configure", "sso", "--profile", "default"])
            candidate = Path(env["AWS_CONFIG_FILE"])
            self.assertNotEqual(candidate, config)
            self.assertEqual(candidate.stat().st_mode & 0o777, 0o600)
            self.assertEqual(candidate.read_bytes(), originals[config])
            with candidate.open("ab") as stream:
                stream.write(session.encode())
            return 0

        def sts(args, *, env, **_):
            self.assertEqual(args, list(setup.NATIVE["AWS CLI v2"]["verify"]))
            self.assertEqual(Path(env["AWS_CONFIG_FILE"]).read_bytes(), originals[config] + session.encode())
            self.assertFalse(Path(env["AWS_SHARED_CREDENTIALS_FILE"]).exists())
            if interleaved:
                interleaved.write_bytes(originals[interleaved] + b"# external edit\n")
            return 0, '{"Arn":"arn:aws:iam::000000000000:role/fixture"}', None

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

    def test_oci_uses_native_wizard_and_disconnect_keeps_key_and_other_sections(self):
        directory = self.home / ".oci"
        directory.mkdir(mode=0o700)
        key = directory / "fixture-key"
        key.touch(mode=0o600)
        config = directory / "config"
        config.touch(mode=0o600)
        default = "[DEFAULT]\nuser = previous-user\nregion = before\n"
        original = default + "[OTHER]\nregion = unchanged\n"
        config.write_text(original)
        rc = directory / "oci_cli_rc"
        preferences = (b"[DEFAULT]\noutput = table\nquery = data\n"
                       b"os.ns.get.compartment-id = ocid1.compartment.oc1..other\nauth = security_token\n")
        rc.touch(mode=0o600)
        rc.write_bytes(preferences)
        namespace = (0, '{"data":"fixture-namespace"}')
        provider = setup.NATIVE["OCI CLI"]
        verdict = namespace
        cancel = False
        expected = original
        candidate = None

        def wizard(args, *, env=None):
            nonlocal candidate
            self.assertEqual(args, ["oci", "setup", "config"])
            self.assertIn("Responde No a generar claves", str(self.ui.confirm.call_args))
            candidate = Path(env["HOME"]) / ".oci/config"
            self.assertEqual(env["OCI_CLI_CONFIG_FILE"], str(candidate))
            self.assertFalse(candidate.exists())
            self.assertNotEqual(candidate, config)
            if cancel:
                # A canceled native wizard can exit 0 without a config.
                return 0
            candidate.parent.mkdir(mode=0o700)
            candidate.touch(mode=0o600)
            candidate.write_text("[DEFAULT]\nuser = fixture-user\ntenancy = fixture-tenancy\n"
                f"fingerprint = fixture-fingerprint\nkey_file = {key}\nregion = after\n")
            return 0

        def query(args):
            selected = candidate if candidate is not None and candidate.exists() else config
            self.assertEqual(args, ["oci", "os", "ns", "get", "--config-file", str(selected),
                                    "--profile", "DEFAULT", "--auth", "api_key", "--cli-rc-file", os.devnull,
                                    "--output", "json", "--query", "{data: data}"])
            self.assertEqual(config.read_text() if config.exists() else None, expected)
            self.assertEqual(rc.read_bytes(), preferences)
            return verdict

        run = Mock(side_effect=query)
        self.assertFalse(setup.native_disconnect("OCI CLI", provider, self.ui, root=ROOT, run=run))
        self.assertEqual(config.read_bytes(), original.encode())
        self.assertIn("depende de DEFAULT", str(self.ui.show.call_args))
        run.assert_not_called()
        verdict = (0, '{"data":[]}')
        self.assertFalse(setup.native_verify("OCI CLI", provider, self.ui, root=ROOT, run=run))
        self.assertIn("respuesta sin namespace confirmado", str(self.ui.show.call_args))
        verdict = namespace
        self.assertTrue(setup.native_verify("OCI CLI", provider, self.ui, root=ROOT, run=run))
        self.assertIn("fixture-namespace", str(self.ui.show.call_args))

        with patch.object(setup, "prepare_native_tool", return_value=True):
            for cancel, verdict in ((True, namespace), (False, (0, '{"data":[]}')), (False, namespace)):
                with self.subTest(cancel=cancel, verdict=verdict):
                    self.assertFalse(setup.native_setup("OCI CLI", provider, self.ui, root=ROOT,
                        run=run, launch=wizard, edit=True))
                    self.assertFalse(candidate.exists())
                    self.assertEqual(config.read_text(), original)
                    self.assertEqual(config.stat().st_mode & 0o777, 0o600)
                    if not cancel and verdict != namespace:
                        self.assertIn("respuesta sin namespace confirmado", str(self.ui.show.call_args))
            self.assertIn("configuración efectiva de otro perfil", str(self.ui.show.call_args))

            other = ("[OTHER]\nuser = other-user\ntenancy = other-tenancy\n"
                     f"fingerprint = other-fingerprint\nkey_file = {key}\nregion = unchanged\n")
            expected = default + other
            config.write_text(expected)
            before = configparser.ConfigParser(interpolation=None)
            before.read(config)
            self.assertTrue(setup.native_setup("OCI CLI", provider, self.ui, root=ROOT,
                                               run=run, launch=wizard, edit=True))
            after = configparser.ConfigParser(interpolation=None)
            after.read(config)
            self.assertEqual(dict(after["OTHER"]), dict(before["OTHER"]))
            settings = setup.read_native_ini(config)
            self.assertEqual(settings["DEFAULT"]["region"], "after")
            self.assertEqual(dict(settings["OTHER"]), dict(before["OTHER"]))
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertTrue(setup.native_disconnect("OCI CLI", provider, self.ui, root=ROOT, run=run))
            self.assertEqual(setup.read_native_ini(config).sections(), ["OTHER"])
            self.assertEqual(dict(setup.read_native_ini(config)["OTHER"]), dict(before["OTHER"]))
            config.write_text("[DEFAULT]\n" + other)
            self.assertTrue(setup.native_disconnect("OCI CLI", provider, self.ui, root=ROOT, run=run))
            self.assertEqual(setup.read_native_ini(config).sections(), ["OTHER"])
            expected = default
            config.write_text(expected)
            self.assertTrue(setup.native_setup("OCI CLI", provider, self.ui, root=ROOT,
                                              run=run, launch=wizard, edit=True))
            self.assertEqual(setup.read_native_ini(config)["DEFAULT"]["key_file"], str(key))
            config.unlink()
            expected = None
            self.assertTrue(setup.native_setup("OCI CLI", provider, self.ui, root=ROOT,
                                              run=run, launch=wizard))
            self.assertEqual(setup.read_native_ini(config)["DEFAULT"]["key_file"], str(key))
            self.assertTrue(key.is_file())
            self.assertEqual(rc.read_bytes(), preferences)

    def test_gcloud_targets_active_account_and_discards_token_output(self):
        account = "fixture@example.invalid"
        provider = setup.NATIVE["Google Cloud CLI"]
        run = Mock(side_effect=[(0, account), (0, "{}"), (0, "synthetic-token")])
        self.assertTrue(setup.native_verify("Google Cloud CLI", provider, self.ui, root=ROOT, run=run))
        self.assertEqual(run.call_args.args[0], ["gcloud", "auth", "print-access-token", "--account", account])
        self.assertNotIn("synthetic-token", str(self.ui.show.call_args))
        self.assertIn("sin evaluar", str(self.ui.show.call_args))
        run = Mock(side_effect=[(0, account), (0, "{}"), (0, " \n")])
        self.assertFalse(setup.native_verify("Google Cloud CLI", provider, self.ui, root=ROOT, run=run))
        self.assertIn("respuesta sin token", str(self.ui.show.call_args))
        run = Mock(side_effect=[(0, account), (0, '{"auth":{"credential_file_override":"fixture"}}')])
        self.assertFalse(setup.native_verify("Google Cloud CLI", provider, self.ui, root=ROOT, run=run))
        self.assertEqual(run.call_count, 2)

    def test_gcloud_revoke_confirms_absence_from_the_full_native_list(self):
        name, account = "Google Cloud CLI", "fixture@example.invalid"
        other = {"account": "other@example.invalid", "status": "ACTIVE"}
        for code, output, removed, detail in (
                (0, "[]", True, "ya no figura"),
                (0, json.dumps([other]), True, "Otra cuenta figura como activa"),
                (0, json.dumps([other, {"account": account}]), False, "sigue almacenada"),
                (1, "", False, "Consulta de cuentas almacenadas"),
                (0, "", False, "respuesta no reconocida")):
            with self.subTest(code=code, detail=detail):
                run = Mock(side_effect=[(0, account), (code, output)])
                launch = Mock(return_value=0)
                self.assertEqual(setup.native_disconnect(name, setup.NATIVE[name], self.ui,
                                                        root=ROOT, run=run, launch=launch), removed)
                launch.assert_called_once_with(["gcloud", "auth", "revoke", account])
                self.assertEqual(run.call_args.args[0], ["gcloud", "auth", "list", "--format=json(account,status)"])
                self.assertIn(detail, str(self.ui.show.call_args))

    def test_oci_tui_reuses_native_getpass_and_restores_terminal_while_cli_stays_detached(self):
        directory = self.home / ".oci"
        directory.mkdir(mode=0o700)
        config = directory / "config"
        config.touch(mode=0o600)
        original = "[DEFAULT]\nregion = fixture-region\nuser = ocid1.user.oc1..fixture\n"
        config.write_text(original)
        executable = self.home / "oci"
        executable.write_text(f"#!{sys.executable}\nimport getpass\n"
                              "assert getpass.getpass('Private key passphrase:') == 'fixture-only'\n"
                              "print('{\"data\":\"fixture-namespace\"}')\n")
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
ui.menu.side_effect = ['configure', 'verify', 'verify', 'back']
ui.show.side_effect = lambda title, lines: print(*lines, sep='\\n', flush=True)
ui.command_result.side_effect = ui.show.side_effect
probe = setup.probe
timeouts = iter([120, 2, 120])

def limit_prompt(args, **kwargs):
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
        self.assertIn(b"fixture-namespace", output)
        self.assertIn("Operación cancelada".encode(), output)
        self.assertNotIn(b"fixture-only", output)
        self.assertEqual(config.read_text(), original)

    def test_aws_verify_reports_sanitized_native_category_and_timeout(self):
        name = "AWS CLI v2"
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

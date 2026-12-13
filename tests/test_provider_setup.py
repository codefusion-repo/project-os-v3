import os
import subprocess
import importlib.util
import tempfile
from unittest.mock import Mock, patch
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ProviderGuideTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home, bin_dir = root / "home", root / "bin"
        home.mkdir()
        bin_dir.mkdir()
        # The guide probes every installed CLI. Test its contract without
        # depending on the runner's tools, network, or version-probe latency.
        git = bin_dir / "git"
        git.write_text('#!/bin/sh\n[ "$#" -eq 1 ] && [ "$1" = "--version" ]\n')
        git.chmod(0o700)
        self.env = {**os.environ, "HOME": str(home), "PATH": str(bin_dir)}

    def invoke(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(ROOT / "tools/select.py"), *args],
                              capture_output=True, text=True, timeout=15, env=self.env, cwd=cwd)

    def test_terminal_guide(self):
        result = self.invoke("--providers", "terminal")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Terminal:", result.stdout)
        self.assertNotIn("prepara HTTPS", result.stdout)

    def test_chatgpt_guide(self):
        result = self.invoke("--providers", "chatgpt")
        self.assertEqual(result.returncode, 0, result.stderr)
        for expected in ("GitHub Connector", "WorkOS", "Local Bridge", "Integraciones"):
            self.assertIn(expected, result.stdout)

    def test_both_modes(self):
        result = self.invoke("--providers", "both")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Terminal:", result.stdout)
        self.assertIn("ChatGPT:", result.stdout)
        self.assertIn("git: AVAILABLE", result.stdout)
        self.assertIn("gh: UNAVAILABLE_OR_FAILED", result.stdout)

    def test_firebase_version_probe_is_isolated_from_project_and_override(self):
        home = Path(self.env["HOME"])
        project = home.parent / "project"
        checkout = project / "nested"
        checkout.mkdir(parents=True)
        (project / "firebase.json").write_text("{}")
        logs = (checkout / "firebase-debug.log", project / "override.log")
        for log in logs:
            log.write_bytes(b"existing diagnostic")
        self.env.update(TMPDIR=str(project), FIREBASE_DEBUG_PATH=str(logs[1]), FORCE_COLOR="0",
                        GOOGLE_APPLICATION_CREDENTIALS=str(project / "fixture-adc.json"),
                        FIREBASE_TOKEN="fixture-only")
        firebase = Path(self.env["PATH"]) / "firebase"
        firebase.write_text("""#!/bin/sh
[ "$#" -eq 1 ] && [ "$1" = "--version" ] || exit 1
[ "$HOME" = "$PWD" ] && [ -z "${GOOGLE_APPLICATION_CREDENTIALS+x}" ] && [ -z "${FIREBASE_TOKEN+x}" ] || exit 1
printf '%s' "$PWD" > "${0%/*}/firebase-probe-directory"
printf '%s' "synthetic log" > "${FIREBASE_DEBUG_PATH-$PWD/firebase-debug.log}"
[ -z "${FIREBASE_DEBUG_PATH+x}" ] && [ -z "${FORCE_COLOR+x}" ] && [ "$NO_COLOR" = 1 ] || exit 1
parent="$PWD"
while [ -n "$parent" ]; do
    [ ! -f "$parent/firebase.json" ] || exit 1
    parent="${parent%/*}"
done
printf '15.38.1\n'
""")
        firebase.chmod(0o700)
        result = self.invoke("--providers", "both", cwd=checkout)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("firebase: AVAILABLE", result.stdout)
        used = Path((firebase.parent / "firebase-probe-directory").read_text())
        self.assertNotEqual(used, home)
        self.assertFalse((home / "firebase-probe-directory").exists())
        self.assertFalse(used.is_relative_to(project))
        self.assertFalse(used.exists())
        self.assertEqual([log.read_bytes() for log in logs], [b"existing diagnostic"] * 2)

    def test_reject_invalid_and_mixed_options(self):
        for args in (("--providers", "unknown"), ("--providers", "both", "--configure"),
                     ("--providers", "both", "--bridge-setup", "/tmp/unused")):
            with self.subTest(args=args):
                self.assertEqual(self.invoke(*args).returncode, 2)

class GuidedActionsTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("provider_setup", ROOT / "tools/provider_setup.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_adb_verification_and_setup_share_consent_and_device_states(self):
        provider = self.module.NATIVE["ADB"]
        run = Mock(return_value=(0, "List of devices attached\none\tdevice\ntwo\toffline\nthree\tunauthorized\n"))
        ui = Mock()
        ui.confirm.return_value = False
        which = Mock(return_value=None)
        with patch.object(self.module.shutil, "which", which):
            self.assertFalse(self.module.native_verify("ADB", provider, ui, root=ROOT, run=run))
        run.assert_not_called()
        ui.confirm.assert_not_called()

        which.return_value = "/fixture/adb"
        with patch.object(self.module.shutil, "which", which):
            self.assertFalse(self.module.native_verify("ADB", provider, ui, root=ROOT, run=run))
        ui.confirm.assert_called_once()
        self.assertNotIn(["adb", "devices"], [call.args[0] for call in run.call_args_list])

        # Simulate a stopped server: only the devices command starts it.
        running = False

        def adb(args):
            nonlocal running
            if args == ["adb", "devices"]:
                running = True
                return (0, "List of devices attached\none\tdevice\ntwo\toffline\nthree\tunauthorized\n")
            return (0, "fixture version")

        run.side_effect = adb
        ui.reset_mock()
        ui.entry.return_value = ""
        run.reset_mock()
        ui.confirm.side_effect = lambda *_: self.assertFalse(running) or True
        self.assertTrue(self.module.native_setup("ADB", provider, ui, root=ROOT, run=run, which=which))
        self.assertTrue(running)
        ui.confirm.assert_called_once()
        self.assertEqual([call.args[0] for call in run.call_args_list].count(["adb", "devices"]), 1)
        ui.show.assert_called_with("ADB", ["Dispositivos activos: 1", "Offline: 1", "Sin autorización: 1"])

    def test_adb_tcp_setup_uses_selected_serial_even_with_other_active_device(self):
        provider = self.module.NATIVE["ADB"]
        serial = "127.0.0.1:5555"
        ui = Mock()
        ui.entry.return_value = "127.0.0.1:05555"
        ui.confirm.return_value = True
        launch = Mock(return_value=0)
        which = lambda _: "/fixture/adb"
        for state, label in (("unauthorized", "sin autorización"), ("offline", "offline"), ("device", "activo")):
            with self.subTest(state=state):
                def run(args):
                    if args == ["adb", "devices"]:
                        return 0, f"List of devices attached\nother\tdevice\n{serial}\t{state}\n"
                    return 0, "fixture version"

                self.assertEqual(self.module.native_setup("ADB", provider, ui, root=ROOT,
                                                          run=run, launch=launch, which=which), state == "device")
                launch.assert_called_with(["adb", "connect", serial])
                ui.show.assert_called_with("ADB", [f"Dispositivo TCP {label}."])
                self.assertTrue(self.module.native_verify("ADB", provider, ui, root=ROOT, run=run, which=which))
                self.assertIn("Dispositivos activos: " + ("2" if state == "device" else "1"), ui.show.call_args.args[1])

    def test_explicit_git_author_edit_preserves_gh_session_and_previous_values(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                os.environ, {"GIT_CONFIG_GLOBAL": str(Path(folder) / "gitconfig")}):
            original = ("Previous Author", "previous@example.invalid")
            wanted = ("Edited Author", "edited@example.invalid")
            for key, value in zip(("user.name", "user.email"), original):
                subprocess.run(["git", "config", "--global", key, value], check=True)
            ui = Mock()
            ui.confirm.return_value = True

            def run(args):
                if args[0] == "gh":
                    self.assertEqual(args[-1], "user")
                    return 0, "{}"
                return self.module.probe(args)

            def launch(args):
                self.assertEqual(args[0], "git")
                if args[-2:] == ["user.email", wanted[1]] and reject_email:
                    return 1
                return self.module.execute(args)

            reject_email = False
            ui.entry.side_effect = ["", ""]
            self.assertFalse(self.module.edit_git_identity(ui, run, launch))
            self.assertEqual(self.module.git_identity(run), original)
            ui.entry.side_effect = wanted
            reject_email = True
            self.assertFalse(self.module.edit_git_identity(ui, run, launch))
            self.assertEqual(self.module.git_identity(run), original)
            ui.entry.side_effect = wanted
            reject_email = False
            self.assertTrue(self.module.edit_git_identity(ui, run, launch))
            self.assertEqual(self.module.git_identity(run), wanted)

    def test_guide_reports_only_read_only_probes(self):
        calls = []
        self.assertEqual(self.module.guide("both", run=lambda args: (calls.append(args) or 0, ""),
                                           out=lambda message: None), 0)
        self.assertTrue(all(args[1:] == ["--version"] for args in calls))

    def test_verified_checkout_rejects_mismatch(self):
        self.assertFalse(self.module.reviewed_checkout(ROOT, "bad"))
        self.assertFalse(self.module.reviewed_checkout(ROOT, "a"*40, lambda a: (0, "wrong")))

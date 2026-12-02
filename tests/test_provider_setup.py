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
    def invoke(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tools/select.py"), *args],
                              capture_output=True, text=True, timeout=15)

    def test_terminal_guide(self):
        result = self.invoke("--providers", "terminal")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Terminal:", result.stdout)
        self.assertNotIn("WorkOS", result.stdout)

    def test_chatgpt_guide(self):
        result = self.invoke("--providers", "chatgpt")
        self.assertEqual(result.returncode, 0, result.stderr)
        for expected in ("GitHub Connector", "WorkOS", "Local Bridge", "--bridge-setup", "no verificados"):
            self.assertIn(expected, result.stdout)

    def test_both_modes(self):
        result = self.invoke("--providers", "both")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Terminal:", result.stdout)
        self.assertIn("ChatGPT:", result.stdout)

    def test_project_setup_noninteractive_does_not_enroll(self):
        result = self.invoke("--providers", "chatgpt", "--project", "/tmp/unused")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Sin TTY", result.stdout)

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
        run.reset_mock()
        ui.confirm.side_effect = lambda *_: self.assertFalse(running) or True
        self.assertTrue(self.module.native_setup("ADB", provider, ui, root=ROOT, run=run, which=which))
        self.assertTrue(running)
        ui.confirm.assert_called_once()
        self.assertEqual([call.args[0] for call in run.call_args_list].count(["adb", "devices"]), 1)
        ui.show.assert_called_with("ADB", ["Dispositivos activos: 1", "Offline: 1", "Sin autorización: 1"])

    def test_explicit_git_author_edit_preserves_gh_session_and_previous_values(self):
        spec = importlib.util.spec_from_file_location("enrollment_tui", ROOT / "tools/enrollment_tui.py")
        tui = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tui)

        with tempfile.TemporaryDirectory() as folder, patch.dict(
                os.environ, {"GIT_CONFIG_GLOBAL": str(Path(folder) / "gitconfig")}):
            original = ("Previous Author", "previous@example.invalid")
            wanted = ("Edited Author", "edited@example.invalid")
            for key, value in zip(("user.name", "user.email"), original):
                subprocess.run(["git", "config", "--global", key, value], check=True)
            ui = Mock()
            ui.menu.return_value = "keep"
            ui.confirm.return_value = True
            verify = Mock(return_value=True)
            real_setup = self.module.native_setup

            def setup(name, provider, ui, **kwargs):
                if name == "GitHub CLI":
                    return verify(**kwargs)
                return real_setup(name, provider, ui, run=run, launch=launch, **kwargs)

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
            with patch.object(self.module, "native_setup", side_effect=setup):
                admin = Mock(root=ROOT, ui=ui, providers=self.module)
                ui.entry.side_effect = ["", ""]
                self.assertFalse(tui.Enrollment.github_operation(admin, "git", "configure", {}, True))
                self.assertEqual(self.module.git_identity(run), original)
                ui.entry.side_effect = wanted
                reject_email = True
                self.assertFalse(tui.Enrollment.github_operation(admin, "git", "configure", {}, True))
                self.assertEqual(self.module.git_identity(run), original)
                ui.entry.side_effect = wanted
                reject_email = False
                self.assertTrue(tui.Enrollment.github_operation(admin, "git", "configure", {}, True))
                self.assertEqual(self.module.git_identity(run), wanted)
            self.assertEqual(verify.call_count, 3)
            self.assertTrue(all(call.kwargs["reconnect"] is False for call in verify.call_args_list))

    def test_noninteractive_never_launches(self):
        def forbidden(*args):
            self.fail("unexpected action")
        self.assertEqual(self.module.guide("both", ROOT, run=lambda a: (0, ""),
                         out=lambda s: None, ask=forbidden, launch=forbidden), 0)

    def test_decline_and_eof_do_not_launch(self):
        def forbidden(*args):
            self.fail("unexpected launch")
        answers = iter(["n", "n"])
        self.assertEqual(self.module.guide("both", ROOT, run=lambda a: (0, ""),
                         out=lambda s: None, ask=lambda q: next(answers), interactive=True,
                         launch=forbidden), 0)
        def eof(q):
            raise EOFError
        self.assertEqual(self.module.guide("both", ROOT, run=lambda a: (0, ""),
                         out=lambda s: None, ask=eof, interactive=True, launch=forbidden), 1)

    def test_verified_checkout_rejects_mismatch(self):
        self.assertFalse(self.module.reviewed_checkout(ROOT, "bad"))
        self.assertFalse(self.module.reviewed_checkout(ROOT, "a"*40, lambda a: (0, "wrong")))

    def test_bridge_failure_stops_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            answers = iter(["n", "s", "a"*40, "s"])
            calls = []
            with patch.object(self.module, "reviewed_checkout", return_value=True), patch.object(self.module.os, "getuid", return_value=1000):
                rc = self.module.guide("both", Path(tmp), run=lambda a: (0, ""),
                     out=lambda s: None, ask=lambda q: next(answers), interactive=True,
                     launch=lambda args: calls.append(args) or 7)
            self.assertEqual(rc, 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][-1], "a"*40)

    def test_private_setup_delegates_without_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            python = root / "local-bridge/.venv/bin/python"
            python.parent.mkdir(parents=True)
            python.touch()
            instance = root / "new-instance"
            answers = iter(["s", str(instance), "s"])
            calls = []
            with patch.object(self.module, "reviewed_checkout", return_value=True):
                result = self.module.private_setup(root, "a"*40, lambda a: (0, ""),
                    lambda s: None, lambda q: next(answers), lambda a: calls.append(a) or 0)
            self.assertEqual(result, 0)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], calls[0] + ["--prepare-service"])

    def test_private_setup_preserves_existing_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            answers = iter(["s", tmp])
            self.assertEqual(self.module.private_setup(ROOT, "a"*40, lambda a: (0, ""),
                lambda s: None, lambda q: next(answers), lambda a: self.fail("unexpected action")), 1)

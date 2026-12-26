import os
from contextlib import nullcontext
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

    def test_adb_inventory_requires_consent_and_an_explicit_choice(self):
        provider = self.module.NATIVE["ADB"]
        run = Mock(return_value=(0, "List of devices attached\none\tdevice transport_id:1\n"
                                    "two\toffline transport_id:2\nthree\tunauthorized transport_id:3\n"))
        ui = Mock()
        which = Mock(return_value=None)
        self.assertFalse(self.module.native_verify("ADB", provider, ui, root=ROOT, run=run, which=which))
        ui.confirm.assert_not_called()
        which.return_value = "/fixture/adb"
        ui.confirm.return_value = False
        self.assertFalse(self.module.native_verify("ADB", provider, ui, root=ROOT, run=run, which=which))
        run.assert_not_called()

        ui.entry.return_value = ""
        ui.confirm.return_value = True
        for choice, expected in (("0", True), ("1", False), ("2", False), ("back", False), (None, False)):
            with self.subTest(choice=choice):
                ui.menu.return_value = choice
                result = self.module.native_setup("ADB", provider, ui, root=ROOT, run=run, which=which)
                self.assertEqual(result, expected)
        labels = [label for _, label in ui.menu.call_args.args[1]]
        self.assertEqual(labels, ["USB/local · transporte 1 · conectado", "USB/local · transporte 2 · offline",
                                  "USB/local · transporte 3 · sin autorización", "Volver"])

    def test_adb_verification_distinguishes_missing_permissions_and_ambiguous_results(self):
        header = "List of devices attached\n"
        for output, expected in (
            (header, "ausente"),
            (header + "???????????? no permissions (private details)", "sin permisos USB"),
            (header + "other device\nother offline", "ambiguo"),
            (header + "first device\nsecond device", "ambiguo"),
            ("", "fallido"),
            (header + "broken", "fallido"),
        ):
            with self.subTest(output=output):
                ui = Mock()
                self.assertFalse(self.module.verify_adb(ui, lambda _: (0, output), None))
                self.assertIn(expected, str(ui.show.call_args))
                self.assertNotIn("private details", str(ui.show.call_args))

    def test_adb_tcp_setup_checks_only_requested_endpoint_and_bounds_connect(self):
        provider = self.module.NATIVE["ADB"]
        serial = "127.0.0.1:5555"
        ui = Mock()
        ui.entry.return_value = "127.0.0.1:05555"
        for state, label in (("unauthorized", "sin autorización"), ("offline", "offline"),
                             ("device", "conectado"), (None, "ausente")):
            with self.subTest(state=state):
                inventory = "List of devices attached\nother\tdevice\n"
                if state:
                    inventory += f"{serial}\t{state}\n"
                answers = {("adb", "version"): (0, "fixture version"),
                           ("adb", "connect", serial): (0, ""),
                           ("adb", "devices", "-l"): (0, inventory)}
                run = Mock(side_effect=lambda args: answers[tuple(args)])
                result = self.module.native_setup("ADB", provider, ui, root=ROOT, run=run,
                                                  which=lambda _: "/fixture/adb", edit=True)
                self.assertEqual(result, state == "device")
                run.assert_any_call(["adb", "connect", serial])
                ui.show.assert_called_with("ADB", [f"TCP · {serial} · {label}"])
                ui.menu.assert_not_called()

    def test_adb_tcp_timeout_never_falls_back_to_another_device(self):
        ui = Mock()
        ui.entry.return_value = "host:5555"
        version = subprocess.CompletedProcess([], 0, "fixture version")
        with patch.object(subprocess, "run", side_effect=[version, subprocess.TimeoutExpired("adb", 10)]) as run:
            self.assertFalse(self.module.native_setup("ADB", self.module.NATIVE["ADB"], ui, root=ROOT,
                                                      which=lambda _: "/fixture/adb"))
        self.assertEqual(run.call_args.args[0], ["adb", "connect", "host:5555"])
        self.assertEqual(run.call_args.kwargs["timeout"], 10)
        self.assertIn("tiempo agotado", str(ui.show.call_args))

    def test_adb_disconnect_only_selected_tcp_and_rechecks_even_on_error(self):
        header = "List of devices attached\n"
        remaining = header + "local device usb:2 transport_id:1\nhost:5555 device transport_id:2\n"
        endpoint = "[::1]:5555"
        initial = remaining + endpoint + " offline transport_id:3\n"
        for code, after, expected in ((0, remaining, True), (0, initial, False),
                                      (0, "", False), (0, header, False), (1, remaining, False)):
            with self.subTest(code=code, after=after):
                ui = Mock()
                ui.menu.return_value = "1"
                run = Mock(side_effect=[(0, initial), (0, initial), (code, ""), (0, after)])
                result = self.module.native_disconnect("ADB", self.module.NATIVE["ADB"], ui, root=ROOT,
                                                       run=run, adb_guard=lambda: nullcontext(True))
                self.assertEqual(result, expected)
                inventory = ["adb", "devices", "-l"]
                self.assertEqual([call.args[0] for call in run.call_args_list],
                                 [inventory, inventory, ["adb", "disconnect", endpoint], inventory])
                self.assertIn(endpoint, str(ui.confirm.call_args))
                self.assertNotIn("USB/local", str(ui.menu.call_args))

    def test_adb_disconnect_rejects_cancellation_usb_and_changed_destination(self):
        header = "List of devices attached\n"
        tcp = "host:5555 device transport_id:3\n"
        for before, after, consent in (
            (tcp, tcp, False), ("local device usb:1", "", True), ("host:5555 device usb:2", "", True),
            (tcp, "", True), (tcp, tcp.replace(":3", ":4"), True), (tcp, tcp + tcp, True),
            (tcp, "other:5555 device transport_id:3", True), ("host:5555 device", "host:5555 device", True),
            ("-bad:5555 device", "", True), ("host:65536 device", "", True),
            ("host:05555 device transport_id:3", "host:05555 device transport_id:3", True),
            (tcp + "other device transport_id:3", "", True),
        ):
            with self.subTest(before=before, after=after, consent=consent):
                ui = Mock()
                ui.confirm.side_effect = [True, consent]
                run = Mock(side_effect=[(0, header + before), (0, header + after)])
                self.assertFalse(self.module.disconnect_adb(ui, run, lambda: nullcontext(True)))
                for call in run.call_args_list:
                    self.assertEqual(call.args[0], ["adb", "devices", "-l"])

    def test_adb_changed_selection_and_cancelled_tcp_choice_are_never_retargeted(self):
        initial = "List of devices attached\none:5555 device transport_id:1\ntwo:5555 device transport_id:2\n"
        ui = Mock()
        ui.menu.return_value = "0"
        run = Mock(side_effect=[(0, initial), (0, initial.replace("one:", "three:"))])
        self.assertFalse(self.module.verify_adb(ui, run, None))
        self.assertIn("cambió", str(ui.show.call_args))
        ui.menu.return_value = "back"
        run = Mock(return_value=(0, initial))
        guard = Mock()
        self.assertFalse(self.module.disconnect_adb(ui, run, guard))
        guard.assert_not_called()
        run.assert_called_once_with(["adb", "devices", "-l"])

    def test_adb_timeout_does_not_retry_or_confirm_disconnect(self):
        ui = Mock()
        inventory = subprocess.CompletedProcess([], 0, "List of devices attached\nhost:5555 device transport_id:2\n")
        with patch.object(subprocess, "run", side_effect=[
            inventory, inventory, subprocess.TimeoutExpired("adb", 10), subprocess.CompletedProcess([], 0, "")
        ]) as run:
            self.assertFalse(self.module.native_disconnect("ADB", self.module.NATIVE["ADB"], ui, root=ROOT,
                                                           adb_guard=lambda: nullcontext(True)))
        self.assertEqual(run.call_count, 4)
        self.assertTrue(all(call.kwargs["timeout"] == 10 for call in run.call_args_list))
        self.assertIn("tiempo", str(ui.show.call_args))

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

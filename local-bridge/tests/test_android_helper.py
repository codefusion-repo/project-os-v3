"""Exercise local-only helper setup without a device or real signing keys."""
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import android, android_helper as helper, android_window
from project_os_bridge.android_grants import HELPER, installed_grant
from project_os_bridge.authenticated import AndroidQA


TARGET = dict(package=HELPER, usb_id="auto", actions={"installed": {"action": "setup_helper"}})
APK = b"fixture"
DIGEST = hashlib.sha256(APK).hexdigest()
ABSENT = b"END"
PRESENT = b"package:dev.luchtar.window\nEND"


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock(status="READY", transport=7)
        self.observe = self.enterContext(patch.object(android, "observe", return_value=self.device))
        self.window = android_window.Window(dict(package=HELPER, usb_id="auto"), lambda: True, installed_grant(TARGET))
        self.shell = self.enterContext(patch.object(self.window, "shell"))
        self.checked = self.enterContext(patch.object(helper, "check_provider", return_value=DIGEST.encode()))
        self.build = self.enterContext(patch.object(helper, "build", side_effect=self.compile))
        self.transport = self.enterContext(patch.object(android, "_transport"))

    def compile(self, path):
        path.write_bytes(APK)
        return DIGEST

    def test_internal_grant_cannot_be_submitted_via_mcp_or_redirected(self):
        with self.assertRaises(ValueError):
            AndroidQA.model_validate(TARGET)
        for invalid in (dict(package="org.example.app"), dict(receipt_id="f" * 32),
                        dict(actions={"installed": {"action": "setup_helper", "path": "other.apk"}})):
            with self.assertRaises(ValueError):
                installed_grant(TARGET | invalid)

    def test_new_helper_uses_no_replace_and_verifies_installed_digest(self):
        self.shell.side_effect = [b"OK", ABSENT, b"OK", ABSENT, b"OK", PRESENT]
        stream = Mock()
        stream.read.return_value = b"Success"
        self.transport.return_value = nullcontext(stream)
        with patch.object(android, "_request") as send:
            self.assertEqual(helper.setup(self.window), b"HELPER_INSTALLED")
            send.assert_called_once_with(stream, b"exec:cmd package install -R --user 0 -S 7")
        stream.write.assert_called_once_with(APK)
        self.checked.assert_called_once()
        self.assertFalse(self.build.call_args.args[0].exists())

    def test_existing_receipt_is_checked_before_any_build(self):
        self.shell.side_effect = [b"OK", PRESENT, b"versionCode=4 minSdk=34",
                                  b"OK", PRESENT, b"versionCode=3", b"OK", PRESENT]
        self.assertEqual(helper.setup(self.window), b"HELPER_PRESENT")
        self.assertEqual(helper.setup(self.window), b"HELPER_OLD")
        self.checked.side_effect = ValueError("ANDROID_PROVIDER_UNVERIFIED")
        self.assertEqual(helper.setup(self.window), b"HELPER_UNVERIFIED")
        self.build.assert_not_called()
        self.transport.assert_not_called()

    def test_lock_uncertain_absence_and_target_changes_do_not_install(self):
        self.shell.side_effect = [b"", b"OK", b"", b"OK", ABSENT, b"OK", PRESENT]
        self.assertEqual(helper.setup(self.window), b"HELPER_LOCKED")
        self.assertEqual(helper.setup(self.window), b"HELPER_UNVERIFIED")
        self.assertEqual(helper.setup(self.window), b"HELPER_DEVICE_CHANGED")
        self.shell.side_effect = [b"OK", ABSENT]
        self.observe.side_effect = [self.device, Mock(status="READY", transport=8)]
        self.assertNotEqual(helper.setup(self.window), b"HELPER_INSTALLED")
        self.transport.assert_not_called()

    def test_changed_file_never_reaches_transport(self):
        self.shell.side_effect = [b"OK", ABSENT, b"OK", ABSENT]
        self.build.side_effect = lambda path: self.compile(path) and "0" * 64
        self.assertNotEqual(helper.setup(self.window), b"HELPER_INSTALLED")
        self.transport.assert_not_called()

    def test_ambiguous_result_or_wrong_digest_never_replays(self):
        for response in (b"", b"Success"):
            self.shell.side_effect = [b"OK", ABSENT, b"OK", ABSENT, b"OK", PRESENT]
            self.checked.return_value = b"0" * 64
            stream = Mock()
            stream.read.return_value = response
            self.transport.return_value = nullcontext(stream)
            with patch.object(android, "_request") as send, self.assertRaises(android.AndroidUnconfirmed):
                helper.setup(self.window)
            send.assert_called_once()

    def test_dispatcher_sends_only_status_to_fixed_client(self):
        script = Path(__file__).resolve().parents[2] / "tools/qa_android.py"
        for result, expected in ((b"HELPER_INSTALLED", 0), (b"HELPER_PRESENT", 0), (b"HELPER_UNVERIFIED", 1)):
            a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with a, b, patch.object(helper, "setup", return_value=result), \
                    android_window.installed(a, self.window.target, self.window.policy, self.window.grant, None):
                run = subprocess.run([sys.executable, "-IB", str(script), "--helper-result"],
                                     env=dict(os.environ, PROJECT_OS_ANDROID_FD=str(b.fileno())),
                                     pass_fds=(b.fileno(),), capture_output=True, timeout=15)
            self.assertEqual(run.returncode, expected)
            self.assertEqual(run.stdout.strip(), result)

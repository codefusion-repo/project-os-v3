"""Exercise the private socket and evidence pipeline with a simulated Android device."""
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import android_recording as recording
from project_os_bridge import android_window
from project_os_bridge.android_grants import installed_grant
from project_os_bridge.authenticated import AndroidQA

PACKAGE = "org.example.assisted"
TARGET = dict(package=PACKAGE, usb_id="auto")
START = 1770000000123
UID = 10153
VIDEO = b"\0\0\0\x18ftypisom" + bytes(65536)
HEADER = f"WAIT\nRECORDING\nOK {START} 5000 5020 {len(VIDEO)}\n".encode()


def event(ms, uid=UID, message=b"change", buffer=0):
    body = b"\x05Test\0" + message + b"\0"
    seconds, fraction = divmod(START + ms, 1000)
    return recording.ENTRY.pack(len(body), 28, 42, 43, seconds, fraction * 1000000, buffer, uid) + body


def spec(seconds=5):
    return TARGET | {"actions": {"installed": {"action": "record", "seconds": seconds}}}


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.window = Mock(package=PACKAGE, transport=7, emulator=None, grant=installed_grant(spec()))
        self.window.verify.return_value.public.return_value = {"package": PACKAGE}
        self.window.shell.side_effect = self.reply
        self.window.allowed.return_value = True
        self.channel = Mock()
        self.channel.recv.return_value = b"record"
        self.request = self.enterContext(patch.object(recording.android, "_request"))
        self.transport = self.enterContext(patch.object(recording.android, "_transport"))
        self.clip = HEADER + VIDEO
        self.logs = event(-1) + event(0) + event(4999, buffer=4) + event(5000) + recording.END

    def reply(self, command):
        if command.startswith(b"pm list packages -U"):
            return f"package:{PACKAGE} uid:{UID}".encode()
        if command.startswith(b"pm list packages --user 0 --uid "):
            return f"package:{PACKAGE} uid:{UID}".encode()
        if command.startswith(b"am start -W --user 0 -n dev.luchtar.window/.CaptureActivity "):
            return b"Status: ok\n"
        self.fail("Unexpected device operation")

    def run_session(self):
        self.transport.side_effect = [nullcontext(io.BytesIO(data)) for data in (self.clip, self.logs)]
        recording.record(self.channel, self.window, self.folder)
        return self.channel.sendall.call_args.args[0]

    def test_schema_and_stored_grants_require_explicit_bounded_recording(self):
        for name in ("usb_id", "emulator"):
            target = dict(spec(120), **{name: "auto"})
            if name == "emulator":
                del target["usb_id"]
            grant = installed_grant(AndroidQA.model_validate(target).model_dump(exclude_none=True))
            self.assertEqual(grant.seconds, 120)
        for seconds in (0, 4, True, None, "30", 121):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                AndroidQA.model_validate(spec(seconds))
            with self.assertRaises(ValueError):
                installed_grant(spec(seconds))
        for invalid in (dict(spec(), package="dev.luchtar.window"), dict(spec(), apk_id="f"*32),
                        dict(TARGET, actions={"installed": {"action": "observe", "seconds": 10}})):
            with self.assertRaises(ValueError):
                installed_grant(invalid)
        with self.assertRaises(PermissionError):
            with android_window.installed(None, TARGET, lambda: True, installed_grant(spec()), True,
                                          evidence=self.folder):
                self.fail()

    def test_client_and_provider_write_only_matching_time_range(self):
        script = Path(__file__).resolve().parents[2] / "tools/qa_android.py"
        self.transport.side_effect = [nullcontext(io.BytesIO(data)) for data in (self.clip, self.logs)]
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with a, b, patch.object(android_window, "Window", return_value=self.window), \
                android_window.installed(a, TARGET, lambda: True, self.window.grant, None, evidence=self.folder):
            run = subprocess.run([sys.executable, "-IB", str(script), "--record"],
                                 env=dict(os.environ, PROJECT_OS_ANDROID_FD=str(b.fileno())),
                                 pass_fds=(b.fileno(),), capture_output=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(b"COMPLETE", run.stdout)
        self.assertNotIn(b"change", run.stdout)
        self.assertNotIn(PACKAGE.encode(), run.stdout)
        folder = self.folder / "android-qa"
        self.assertEqual(folder.stat().st_mode & 0o077, 0)
        self.assertEqual((folder / "video.mp4").read_bytes(), VIDEO)
        info = json.loads((folder / "session.json").read_text())
        self.assertEqual(info["events"], 2)
        for name, digest in info["sha256"].items():
            self.assertEqual(recording.digest(folder / name), digest)
        items = [json.loads(row) for row in (folder / "logcat.jsonl").read_text().splitlines()]
        self.assertEqual([(i["at_ms"], i["buffer"]) for i in items], [(0, "main"), (4999, "crash")])
        log_request = self.request.call_args.args[1]
        self.assertIn(b"--uid=10153 -t 1770000000.123", log_request)
        self.assertNotIn(b"-c ", log_request)

    def test_captions_are_timed_plain_text_and_preserve_full_log(self):
        self.logs = event(211, message=b"<i>bad\n\nend</i>") + event(276) + event(3200) + recording.END
        self.assertIn(b'"events": 3', self.run_session())
        folder = self.folder / "android-qa"
        captions = (folder / "video.srt").read_text()
        self.assertEqual(captions.count(" --> "), 2)
        self.assertIn("00:00:00,211 --> 00:00:02,011", captions)
        self.assertIn("00:00:03,200 --> 00:00:05,000", captions)
        self.assertNotIn("<i>", captions)
        self.assertEqual(len((folder / "logcat.jsonl").read_text().splitlines()), 3)

    def test_short_video_preserves_session_logs_without_extra_captions(self):
        self.clip = HEADER.replace(b"5000 5020", b"1005 5020") + VIDEO
        self.logs = event(1004) + event(1005) + event(4999) + event(5000) + recording.END
        packet = self.run_session()
        self.assertTrue(packet.startswith(b"PARTIAL "), packet)
        result = json.loads(packet.split(b" ", 1)[1])
        self.assertEqual((result["events"], result["events_after_video"]), (3, 2))
        folder = self.folder / "android-qa"
        info = json.loads((folder / "session.json").read_text())
        self.assertEqual((info["requested_ms"], info["duration_ms"], info["elapsed_ms"]),
                         (5000, 1005, 5020))
        self.assertEqual(info["coverage"], "partial")
        rows = [json.loads(line) for line in (folder / "logcat.jsonl").read_text().splitlines()]
        self.assertEqual([r["at_ms"] for r in rows], [1004, 1005, 4999])
        captions = (folder / "video.srt").read_text()
        self.assertEqual(captions.count(" --> "), 1)
        self.assertIn("00:00:01,004 --> 00:00:01,005", captions)

    def test_encoder_overrun_does_not_extend_log_consent(self):
        self.clip = HEADER.replace(b"5000 5020", b"5100 5170") + VIDEO
        packet = self.run_session()
        self.assertTrue(packet.startswith(b"COMPLETE "), packet)
        info = json.loads((self.folder / "android-qa/session.json").read_text())
        self.assertEqual((info["coverage"], info["events"], info["events_after_video"]),
                         ("complete", 2, 0))

    def test_silent_app_is_not_logcat_failure(self):
        self.logs = recording.END
        self.assertIn(b'"events": 0', self.run_session())
        self.assertEqual((self.folder / "android-qa/logcat.jsonl").read_bytes(), b"")

    def test_failed_or_foreign_logs_discard_video(self):
        for bad in (b"", b"Permission denied", event(3, uid=UID+1)+recording.END,
                    event(0)[:-1]+recording.END, event(44, buffer=1)+recording.END):
            with self.subTest(size=len(bad)):
                self.logs = bad
                self.assertTrue(self.run_session().startswith(b"ANDROID_LOG"))
                self.assertFalse(list(self.folder.iterdir()))

    def test_refusal_interruption_and_corrupt_video_never_publish(self):
        for clip in (b"ANDROID_CONSENT_DENIED\n", b"WAIT\n", b"ANDROID_RECORD_INTERRUPTED\n",
                     HEADER + VIDEO[:-1], HEADER + VIDEO + b"extra", HEADER + bytes(len(VIDEO))):
            self.clip = clip
            self.assertTrue(self.run_session().startswith(b"ANDROID_"))
            self.assertFalse(list(self.folder.iterdir()))

    def test_wrong_request_and_revocation_never_publish(self):
        self.channel.recv.return_value = b"observe"
        self.assertEqual(self.run_session(), b"ANDROID_INVALID_SESSION")
        self.window.shell.assert_not_called()
        self.channel.recv.return_value = b"record"
        self.window.verify.side_effect = [Mock(), ValueError("ANDROID_FOCUS")]
        self.assertEqual(self.run_session(), b"ANDROID_FOCUS")
        self.assertFalse(list(self.folder.iterdir()))

    def test_shared_uid_is_refused_before_opening_chooser(self):
        self.window.shell.side_effect = [f"package:{PACKAGE} uid:{UID}".encode(), b"package:a\npackage:b"]
        self.assertEqual(self.run_session(), b"ANDROID_RECORD_UID")
        self.transport.assert_not_called()

    def test_only_projection_permissions_are_allowed_for_helper_update(self):
        badge = "uses-permission: name='android.permission.FOREGROUND_SERVICE'\n"
        self.assertTrue(android_window._helper_permissions(badge))
        self.assertTrue(android_window._helper_permissions(""))
        for bad in ("uses-permission: name='android.permission.RECORD_AUDIO'",
                    "uses-permission-sdk-23: name='android.permission.INTERNET'", "uses-permission: unknown"):
            self.assertFalse(android_window._helper_permissions(badge+bad))

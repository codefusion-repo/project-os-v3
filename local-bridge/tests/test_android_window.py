"""External Android QA must never enter the destructive disposable-APK path."""
import json
import socket
import time
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.android_input import inputs
from project_os_bridge.authenticated import AndroidQA
from project_os_bridge.visual import PNG, MAX_IMAGE
from project_os_bridge import android_window as window

PACKAGE = "org.example.game"
TARGET = {"package": PACKAGE, "usb_id": "auto"}
ACTION = {"action": "interact", "version_code": 35, "source": "play"}
FOCUS = b"mCurrentFocus=Window{af0 u0 org.example.game/.MainActivity}"
INFO = b"""35
versionCode=35 minSdk=21 targetSdk=35
versionName=0.16.0
installerPackageName=com.android.vending
package:/data/app/~~test/org.example.game-r/base.apk
package:/data/app/~~test/org.example.game-r/split_config.arm.apk
package:/data/app/~~test/org.example.game-r/split_config.es.apk
package:/data/app/~~test/org.example.game-r/split_config.hdpi.apk
END"""
HEADER = b"OK 11 0 0 1080 2400\n"


def grant(action=ACTION, **additional):
    spec = AndroidQA.model_validate(TARGET | {"actions": {"installed": action, **additional}})
    return inputs(None, {}, spec.model_dump(exclude_none=True))


class InstalledTests(unittest.TestCase):
    def test_status_does_not_grant_screens_and_play_is_never_disposable(self):
        self.assertIsNone(inputs(None, {}, TARGET))
        self.assertIsNone(grant().apk)
        for field in ("apk_id", "receipt_id"):
            with self.assertRaises((ValueError, OSError)):
                inputs(None, {}, TARGET | {field: "0"*32, "actions": {"installed": ACTION}})
        with self.assertRaises((ValueError, OSError)):
            grant({"action": "observe"}, write={"action": "text", "value": "QA"})
        with self.assertRaises((ValueError, OSError)):
            grant(hit={"action": "tap", "pixels": [100, 200]})
        with self.assertRaises((ValueError, OSError)):
            grant(write={"action": "text", "value": "a;b"})

    def test_single_and_split_identity_and_version(self):
        identity = window.identify(PACKAGE, INFO, FOCUS, grant())
        self.assertEqual(identity.public(), dict(package=PACKAGE, activity=".MainActivity", api=35,
                                                version_name="0.16.0", version_code=35, source="play", apks=4))
        local = b"\n".join(INFO.splitlines()[:5] + [b"END"]).replace(b"com.android.vending", b"null")
        self.assertEqual(window.identify(PACKAGE, local, FOCUS, grant(dict(ACTION, source="local"))).public()["apks"], 1)
        for data, focus, code in (
                (INFO, FOCUS.replace(b".game", b".game2"), "FOCUS"),
                (INFO, FOCUS.replace(b".MainActivity", b".ProxyBillingActivity"), "SENSITIVE"),
                (INFO.replace(b"Code=35", b"Code=36"), FOCUS, "VERSION"),
                (local, FOCUS, "SOURCE"),
                (INFO.replace(b"base.apk", b"other.apk"), FOCUS, "APK"),
                (INFO.replace(b"es.apk", b"hdpi.apk"), FOCUS, "APK"),
                (INFO.replace(b"arm.apk", b"arm.apk;id"), FOCUS, "APK"),
                (INFO[:-4], FOCUS, "METADATA")):
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code):
                window.identify(PACKAGE, data, focus, grant())

    def test_secure_or_untrusted_reply_never_returns_pixels(self):
        for data, code in [(b"ANDROID_SECURE", "SECURE"), (b"ANDROID_OVERLAY", "OVERLAY"),
                           (b"ANDROID_ACCESSIBILITY_DISABLED", "DISABLED"),
                           (b"unexpected provider error with private data", "PROVIDER"),
                           (HEADER+b"bad", "PNG"), (HEADER+PNG+b"x"*MAX_IMAGE, "PNG"),
                           (b"OK 1 0 0 0 0\n"+PNG, "WINDOW")]:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code):
                window.decode(data)

    def test_only_the_intended_window_accepts_coordinates(self):
        frame = window.decode(HEADER+PNG)
        self.assertEqual(frame.point({"x": 1000, "y": 0}), (1079, 0))
        self.assertEqual(frame.point({"x": 0, "y": 1000}), (0, 2399))
        for bad in (-1, True, 1001):
            with self.assertRaises(ValueError):
                frame.point({"x": bad, "y": 5})

    def test_visual_single_use_and_observation_after_input(self):
        source = Mock()
        source.capture.side_effect = [window.decode(HEADER+PNG+b"before"), window.decode(HEADER+PNG+b"after")]
        stream = window.AndroidVisual(source, binding="chat", ttl_ms=30000)
        first = stream.exchange("chat", None, 1, lambda: 2)
        action = {"frame_id": first["frame_id"], "start": {"x": 100, "y": 200}}
        with self.assertRaises(PermissionError):
            stream.exchange("another", action, 1, lambda: 2)
        source.send.assert_not_called()
        second = stream.exchange("chat", action, 1, lambda: 2)
        self.assertNotEqual(first["frames"][0]["png_base64"], second["frames"][0]["png_base64"])
        with self.assertRaisesRegex(ValueError, "STALE"):
            stream.exchange("chat", action, 1, lambda: 2)
        source.send.assert_called_once()
        self.assertEqual(source.capture.call_count, 2)

    def test_unconfirmed_effect_stops_all_further_gestures(self):
        source = Mock()
        source.capture.side_effect = [window.decode(HEADER+PNG), ValueError("ANDROID_FOCUS")]
        stream = window.AndroidVisual(source, binding="chat", ttl_ms=30000)
        first = stream.exchange("chat", None, 1, lambda: 2)
        action = {"frame_id": first["frame_id"], "start": {"x": 20, "y": 10}}
        with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
            stream.exchange("chat", action, 1, lambda: 2)
        with self.assertRaisesRegex(ValueError, "STALE"):
            stream.exchange("chat", action, 1, lambda: 2)
        source.send.assert_called_once()


    def test_only_locally_verified_companion_apks_are_accepted(self):
        with self.assertRaisesRegex(ValueError, "PROVIDER_MISSING"):
            window.check_provider(lambda cmd: b"")
        with patch.object(window, "private_directory"), patch.object(window, "private_file", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "PROVIDER_UNVERIFIED"):
                window.check_provider(lambda cmd: b"f"*64+b"  provider.apk")


class WindowChannelTests(unittest.TestCase):
    def setUp(self):
        self.active = True
        self.source = window.Window(TARGET, lambda: b"pinned" if self.active else None, grant())
        self.adb = window.android
        self.transport = self.enterContext(patch.object(self.adb, "observe", return_value=self.adb.Observation("READY", 7)))
        self.digest = b"f"*64
        self.commands = []
        self.focus = FOCUS
        self.launcher = b"org.example.game/.MainActivity"
        self.enterContext(patch.object(self.adb, "_shell", side_effect=self.shell))
        self.provider = self.enterContext(patch.object(window, "check_provider", return_value=b"a"*64))

    def shell(self, transport, command, emulator, *, allowed, **options):
        self.assertTrue(allowed())
        self.assertEqual(transport, 7)
        self.commands.append(command)
        if command.startswith(b"cmd package resolve-activity"):
            return self.launcher
        if b"am start" in command:
            self.focus = FOCUS
            return b"Starting activity"
        if command.startswith(b"pm list packages -3 "):
            return INFO
        if command.startswith(b"sha256sum "):
            self.assertEqual(command.count(b".apk"), 4)
            return b"\n".join([self.digest]*4)
        if command.startswith(b"cat /proc/uptime"):
            return b"101.27 23.20"
        if b" && input " in command:
            return b"SENT"
        return self.focus

    def test_launch_uses_only_the_verified_package_and_checks_focus_afterward(self):
        self.source.grant = grant(dict(action="explore", limit=1))
        self.focus = b"mCurrentFocus=Window{ab0 u0 org.other/.Home}"
        self.source.verify()
        self.source.verify()
        launches = [c for c in self.commands if b"am start" in c]
        self.assertEqual(len(launches), 1)
        query, = [c for c in self.commands if b"resolve-activity" in c]
        self.assertTrue(query.endswith(b"android.intent.category.LAUNCHER -p org.example.game"))
        self.assertTrue(launches[0].endswith(b" -n org.example.game/.MainActivity"))
        self.assertIn(b"cmd package path --user 0 org.example.game", launches[0])
        self.assertIn(b"mWakefulness=Awake", launches[0])

    def test_explore_keeps_the_requested_app_in_place(self):
        self.source.grant = grant(dict(action="explore", limit=1))
        self.source.verify()
        self.assertFalse(any(b"resolve-activity" in c or b"am start" in c for c in self.commands))

    def test_ambiguous_or_external_launcher_never_starts(self):
        self.focus = b"mCurrentFocus=null"
        self.source.grant = grant(dict(action="explore", limit=1))
        for self.launcher in (b"", b"other.app/.Home", b"org.example.game/.A\norg.example.game/.B"):
            with self.assertRaisesRegex(ValueError, "NO_LAUNCHER"):
                self.source.verify()
        self.assertFalse(any(b"am start" in c for c in self.commands))

    def test_slow_focus_rechecks_without_restarting_the_app(self):
        self.source.grant = grant(dict(action="explore", limit=1))
        self.focus = b"mCurrentFocus=null"
        original = self.source.shell
        states = iter([self.focus, FOCUS])

        def delayed(command):
            if command.startswith(b"dumpsys window |"):
                return next(states)
            return original(command)

        with patch.object(self.source, "shell", side_effect=delayed), patch.object(window.time, "sleep"):
            self.source.verify()
        self.assertEqual(sum(b"am start" in c for c in self.commands), 1)

    def test_launch_fails_before_start_if_identity_is_missing(self):
        self.source.grant = grant(dict(action="explore", limit=1))
        self.focus = b"mCurrentFocus=null"
        self.provider.side_effect = ValueError("ANDROID_PROVIDER_UNVERIFIED")
        with self.assertRaisesRegex(ValueError, "PROVIDER_UNVERIFIED"):
            self.source.verify()
        self.assertFalse(any(b"am start" in c for c in self.commands))

    def test_different_helper_invalidates_the_current_session(self):
        self.source.verify()
        self.provider.return_value = b"b"*64
        with self.assertRaisesRegex(ValueError, "PROVIDER_CHANGED"):
            self.source.capture()

    def test_transport_and_split_substitution_before_input_fail_closed(self):
        self.source.verify()
        frame = window.decode(HEADER+PNG)
        self.digest = b"0"*64
        with self.assertRaisesRegex(ValueError, "APK_CHANGED"):
            self.source.send(frame, {"start": {"x": 50, "y": 50}}, time.monotonic_ns()+10**9)
        self.transport.return_value = self.adb.Observation("READY", 8)
        with self.assertRaisesRegex(ValueError, "TRANSPORT_CHANGED"):
            self.source.verify()
        self.assertFalse(any(b" && input " in cmd for cmd in self.commands))

    def test_swipe_and_text_require_the_same_window_and_named_text_is_spent(self):
        self.source.grant = grant(query={"action": "text", "value": "QA 1"})
        frame = window.decode(HEADER+PNG)
        deadline = time.monotonic_ns()+10**9
        self.source.send(frame, {"start": {"x": 0, "y": 1000}, "end": {"x": 1000, "y": 0}}, deadline)
        self.assertIn(b"/touch/org.example.game/0/2399/1079/0", self.commands[-1])
        self.assertIn(b"input swipe 0 2399 1079 0", self.commands[-1])
        self.assertIn(b"OK 11 0 0 1080 2400", self.commands[-1])
        self.source.send(frame, {"text_action": "query"}, deadline)
        self.assertIn(b"/text/org.example.game", self.commands[-1])
        self.assertIn(b"input text QA%s1", self.commands[-1])
        with self.assertRaisesRegex(ValueError, "TEXT_UNAVAILABLE"):
            self.source.send(frame, {"text_action": "query"}, deadline)
        self.assertEqual(sum(b" && input " in cmd for cmd in self.commands), 2)

    def test_revocation_during_capture_discards_image(self):
        def stream_read(_):
            self.active = False
            return HEADER+PNG
        with patch.object(self.adb, "_transport") as transport, patch.object(self.adb, "_request") as request:
            transport.return_value.__enter__.return_value.read.side_effect = stream_read
            with self.assertRaisesRegex(ValueError, "REVOKED"):
                self.source.capture()
        self.assertEqual(request.call_args.args[1],
                         b"exec:content read --user 0 --uri content://dev.luchtar.window/frame/org.example.game")

    def test_job_cannot_inject_a_gesture_and_observer_cannot_touch(self):
        jobs = Mock(visual_channels={})
        viewer = jobs, "job", {"binding": "chat", "ttl_ms": 30000}
        reader = grant({"action": "observe"})
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with a, b, patch.object(window.Window, "capture", return_value=window.decode(HEADER+PNG)), \
                window.installed(a, TARGET, self.source.policy, reader, viewer):
            b.settimeout(2)
            b.sendall(b"#")
            self.assertEqual(json.loads(b.recv(1024))["apks"], 4)
            b.sendall(b"!1 555 tap")
            self.assertEqual(b.recv(64), b"DENIED 1")
            stream = jobs.visual_channels["job"]
            page = stream.exchange("chat", None, 1, lambda: 2)
            self.assertEqual(page["frames"][0]["android"]["package"], PACKAGE)
            with self.assertRaisesRegex(ValueError, "DENIED"):
                stream.exchange("chat", {"frame_id": page["frame_id"], "start": {"x": 50, "y": 50}},
                                1, lambda: 2)
        self.assertEqual(jobs.visual_channels, {})
        self.assertFalse(any(b" && input " in cmd for cmd in self.commands))

    def test_capture_is_bound_to_a_job_and_never_uses_a_device_screenshot(self):
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with a, b, patch.object(self.adb, "_transport") as transport, patch.object(self.adb, "_request"), \
                window.installed(a, TARGET, self.source.policy, grant({"action": "observe"}), None):
            transport.return_value.__enter__.return_value.read.return_value = HEADER+PNG+b"scene"
            b.settimeout(2)
            b.sendall(b"?")
            self.assertEqual(b.recv(64), b"READY 1")
            b.sendall(b"@1")
            self.assertEqual(b.recv(1024), PNG+b"scene")
        self.assertFalse(any(b"screencap" in cmd or b"uninstall" in cmd for cmd in self.commands))

"""External Android QA must never enter the destructive disposable-APK path."""
import json
import socket
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.android_grants import installed_grant, resolve_grant
from project_os_bridge.authenticated import AndroidQA
from project_os_bridge.visual import PNG, MAX_IMAGE
from project_os_bridge import android_window as window

PACKAGE = "org.example.game"
TARGET = {"package": PACKAGE, "usb_id": "auto"}
ACTION = {"action": "observe", "version_code": 35, "source": "play"}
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
    return resolve_grant(None, {}, spec.model_dump(exclude_none=True))


class InstalledTests(unittest.TestCase):
    def test_status_does_not_grant_screens_and_play_is_never_disposable(self):
        self.assertIsNone(resolve_grant(None, {}, TARGET))
        self.assertIsNone(grant().apk)
        for field in ("apk_id", "receipt_id"):
            with self.assertRaises((ValueError, OSError)):
                resolve_grant(None, {}, TARGET | {field: "0"*32, "actions": {"installed": ACTION}})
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

    def test_update_is_not_a_general_installer(self):
        spec = {"action": "update_helper", "previous": "a"*64, "candidate": "b"*64}
        target = dict(package="dev.luchtar.window", usb_id="auto", actions=dict(installed=spec))
        valid = AndroidQA.model_validate(target).model_dump(exclude_none=True)
        self.assertEqual(installed_grant(valid).update, ("a"*64, "b"*64))
        for changes in (dict(package="org.example.game"), dict(receipt_id="0"*32), dict(emulator="auto"),
                        dict(actions=dict(installed=spec, jump={"action": "tap", "pixels": [1, 1]}))):
            with self.assertRaises(ValueError):
                installed_grant(valid | changes)

    def test_failed_provider_check_never_starts_replacement(self):
        from project_os_bridge.android_window import _update_helper

        window = Mock()
        window.grant.update = ("a"*64, "b"*64)
        with patch("project_os_bridge.android_window.private_directory", side_effect=PermissionError), \
                patch("project_os_bridge.android._transport") as transport:
            with self.assertRaises(PermissionError):
                _update_helper(window)
            transport.assert_not_called()

    def test_reject_legacy_controls_at_admission_and_from_stored_jobs(self):
        for spec in (dict(action="live", source="play", version_code=7, taps={"jump": [300, 800]}, limit=2),
                     dict(action="explore", limit=3), dict(action="interact")):
            target = TARGET | {"actions": {"installed": spec}}
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                AndroidQA.model_validate(target)
            with self.assertRaises(PermissionError):
                resolve_grant(None, {}, target)

    def test_only_bound_viewer_can_observe_changes(self):
        source = Mock(closed=False)
        source.capture.side_effect = [PNG+b"before", PNG+b"after", ValueError("ANDROID_FOCUS")]
        stream = window.AndroidVisual(source, binding="chat", ttl_ms=30000)
        with self.assertRaises(PermissionError):
            stream.exchange("another", None, 1, lambda: 2)
        first = stream.exchange("chat", None, 1, lambda: 2)
        second = stream.exchange("chat", None, 1, lambda: 2)
        self.assertNotEqual(first["frames"][0]["png_base64"], second["frames"][0]["png_base64"])
        with self.assertRaisesRegex(ValueError, "ANDROID_FOCUS"):
            stream.exchange("chat", None, 1, lambda: 2)
        self.assertTrue(source.closed)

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
        self.enterContext(patch.object(self.adb, "_shell", side_effect=self.shell))
        self.provider = self.enterContext(patch.object(window, "check_provider", return_value=b"a"*64))

    def shell(self, transport, command, emulator, *, allowed, **options):
        self.assertTrue(allowed())
        self.assertEqual(transport, 7)
        self.commands.append(command)
        if command.startswith(b"pm list packages -3 "):
            return INFO
        if command.startswith(b"sha256sum "):
            self.assertEqual(command.count(b".apk"), 4)
            return b"\n".join([self.digest]*4)
        return self.focus

    def test_wrong_focus_never_starts_the_app(self):
        self.focus = FOCUS.replace(b".game", b".other")
        with self.assertRaisesRegex(ValueError, "FOCUS"):
            self.source.verify()
        self.assertFalse(any(b"am start" in cmd or b"resolve-activity" in cmd for cmd in self.commands))

    def test_different_helper_invalidates_the_current_session(self):
        self.source.verify()
        self.provider.return_value = b"b"*64
        with self.assertRaisesRegex(ValueError, "PROVIDER_CHANGED"):
            self.source.capture()

    def test_transport_and_split_substitution_block_observation(self):
        self.source.verify()
        with patch.object(window.Window, "shell") as shell:
            shell.side_effect = [FOCUS, INFO.replace(b"config.es", b"config.en")]
            with self.assertRaisesRegex(ValueError, "INSTALLATION_CHANGED"):
                self.source.capture()
        self.transport.return_value = self.adb.Observation("READY", 8)
        with self.assertRaisesRegex(ValueError, "TRANSPORT_CHANGED"):
            self.source.capture()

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
            for packet in (b"!1 555 tap", b"!1 300 500"):
                b.sendall(packet)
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

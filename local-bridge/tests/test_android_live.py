"""A live decision must use one fresh frame and one authorized control."""
import io
import struct
import time
import unittest
from unittest.mock import Mock

from project_os_bridge.android_apk import Installation
from project_os_bridge.android_input import installed_grant
from project_os_bridge.authenticated import AndroidQA
from project_os_bridge.android_live import Device, LiveSession, StaleFrame, read_frame


def grant(**changes):
    spec = dict(action="live", source="play", version_code=7, taps={"jump": [300, 800]}, limit=2)
    target = AndroidQA.model_validate(dict(package="org.example.test", usb_id="auto",
                                          actions={"installed": spec | changes}))
    return installed_grant(target.model_dump(exclude_none=True))


def stream(payload):
    return io.BytesIO(struct.pack(">I", len(payload)) + payload)


APP = Installation("org.example.game", ".Main", 35, "1", 7, "play", ("base.apk",))
FOCUS = b"mCurrentFocus=Window{abc u0 org.example.game/.Main}"
IMAGE = b"OK 7 0 0 100 200 2 4\n" + b"x" * 16


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.device.capture.side_effect = lambda: read_frame(stream(IMAGE))
        self.session = LiveSession(self.device, grant().live)

    def test_bounded_named_taps_and_pinned_installation(self):
        for bad in (dict(limit=0), dict(limit=101), dict(taps={}), dict(taps={"a": [0, 1001]}),
                    dict(taps={"a": [True, 0]}), dict(source="any"), dict(version_code=None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                grant(**bad)
        with self.assertRaises(ValueError):
            installed_grant(dict(actions={"installed": {"action": "live"}}))

    def test_explore_is_an_explicit_grant_without_position_lists(self):
        spec = dict(action="explore", limit=3)
        target = dict(package=APP.package, usb_id="auto", actions={"installed": spec})
        validated = AndroidQA.model_validate(target).model_dump(exclude_none=True)
        self.assertTrue(installed_grant(validated).live.dynamic)
        for invalid in (dict(limit=0), dict(limit=True), dict(limit=101), dict(taps={"x": [1, 1]})):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                AndroidQA.model_validate(target | {"actions": {"installed": spec | invalid}})
        for invalid in (dict(apk_id="a"*32), dict(receipt_id="a"*32), dict(package="dev.luchtar.window")):
            with self.assertRaises(ValueError):
                installed_grant(validated | invalid)
        self.session.exchange(b"@")
        with self.assertRaisesRegex(ValueError, "DENIED"):
            self.session.exchange(b"!1 123 456")
        self.device.perform.assert_not_called()

    def test_dynamic_coordinates_use_the_current_frame_once_and_preserve_the_limit(self):
        target = dict(package=APP.package, actions={"installed": dict(action="explore", limit=2)})
        session = LiveSession(self.device, installed_grant(target).live)
        def gesture(frame, coords):
            return session.exchange(b"!" + frame.split(b" ")[0] + b" " + coords)

        old = session.exchange(b"@")
        session.exchange(b"@")
        with self.assertRaises(StaleFrame):
            gesture(old, b"250 500")
        self.device.perform.assert_not_called()
        first = gesture(session.exchange(b"@"), b"250 500")
        self.assertEqual(self.device.perform.call_args.args[1], (25, 100))
        second = gesture(first, b"1000 0 0 1000 240")
        self.assertEqual(self.device.perform.call_args.args[1], (99, 0, 0, 199, 240))
        with self.assertRaisesRegex(ValueError, "DENIED"):
            gesture(second, b"20 30")
        self.assertEqual(self.device.perform.call_count, 2)

    def test_dynamic_rejects_invalid_coordinates_and_durations(self):
        spec = dict(package=APP.package, actions={"installed": dict(action="explore", limit=1)})
        session = LiveSession(self.device, installed_grant(spec).live)
        for value in (b"-1 5", b"0 1001", b"0 0 500 500 0", b"0 0 0 1001 60", b"one", b"1 2 3"):
            frame = session.exchange(b"@")
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "DENIED"):
                session.exchange(b"!" + frame.split(b" ")[0] + b" " + value)
        self.device.perform.assert_not_called()

    def test_decode_requires_a_bounded_complete_frame(self):
        for payload in (b"", IMAGE[:-1], IMAGE + b"1", IMAGE.replace(b"100", b"0"),
                        IMAGE.replace(b"2 4", b"999 999"), b"ANDROID_SECURE"):
            with self.subTest(data=payload[:20]), self.assertRaises((ValueError, OSError)):
                read_frame(stream(payload))
        with self.assertRaises(OSError):
            read_frame(io.BytesIO(struct.pack(">I", 2**31)))

    def test_consumption_and_fresh_effect(self):
        first = self.session.exchange(b"@")
        second = self.session.exchange(b"!1 jump")
        self.assertTrue(first.startswith(b"1 2 4\n"))
        self.assertTrue(second.startswith(b"2 2 4\n"))
        self.assertEqual(self.device.capture.call_count, 2)
        self.assertEqual(self.device.perform.call_args.args[1], (30, 159))
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.session.exchange(b"!1 jump")
        self.device.perform.assert_called_once()

    def test_no_guessing_and_no_unbounded_play(self):
        with self.assertRaises(ValueError):
            self.session.exchange(b"!1 jump")
        self.session.exchange(b"@")
        with self.assertRaises(ValueError):
            self.session.exchange(b"!1 buy")
        self.device.perform.assert_not_called()
        for i in range(2):
            self.session.exchange(b"@")
            self.session.exchange(f"!{self.session.number} jump".encode())
        with self.assertRaisesRegex(ValueError, "DENIED"):
            self.session.exchange(f"!{self.session.number} jump".encode())
        self.assertEqual(self.device.perform.call_count, 2)

    def test_uncertain_actions_never_replay(self):
        self.session.exchange(b"@")
        self.device.capture.side_effect = OSError
        with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
            self.session.exchange(b"!1 jump")
        with self.assertRaises(ValueError):
            self.session.exchange(b"!1 jump")
        self.device.perform.assert_called_once()

    def test_expired_frame_only_discards_that_decision(self):
        self.session.exchange(b"@")
        self.session.deadline = 0
        with self.assertRaisesRegex(StaleFrame, "VISUAL_STALE_FRAME"):
            self.session.exchange(b"!1 jump")
        self.device.perform.assert_not_called()
        self.assertEqual(self.session.remaining, 2)
        self.assertTrue(self.session.exchange(b"@").startswith(b"2 "))
        self.session.exchange(b"!2 jump")
        self.device.perform.assert_called_once()


class ProviderTests(unittest.TestCase):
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
        from unittest.mock import patch
        from project_os_bridge.android_window import _update_helper

        window = Mock()
        window.grant.update = ("a"*64, "b"*64)
        with patch("project_os_bridge.android_window.private_directory", side_effect=PermissionError), \
                patch("project_os_bridge.android._transport") as transport:
            with self.assertRaises(PermissionError):
                _update_helper(window)
            transport.assert_not_called()

    def test_changed_installation_or_revocation_discards_sample(self):
        window = Mock(package="org.example.game")
        window.identity = APP
        channel = Mock()
        channel.read.side_effect = stream(IMAGE).read
        window.shell.return_value = b""
        with self.assertRaisesRegex(ValueError, "CHANGED"):
            Device(window, channel).capture()
        window.allowed.return_value = False
        with self.assertRaisesRegex(ValueError, "REVOKED"):
            Device(window, channel).capture()
        channel.write.assert_called_once_with(b"F")

    def test_activity_transition_never_delivers_foreign_or_sensitive_pixels(self):
        for focus, code in ((FOCUS.replace(b"game", b"other"), "FOCUS"),
                            (FOCUS.replace(b".Main", b".Login"), "SENSITIVE"),
                            (FOCUS.replace(b"u0 ", b"u1 "), "FOCUS")):
            with self.subTest(focus=focus), self.assertRaisesRegex(ValueError, code):
                window = Mock(package="org.example.game")
                window.identity = APP
                window.shell.return_value = focus
                channel = Mock()
                channel.read.side_effect = stream(IMAGE).read
                Device(window, channel).capture()

    def test_swipe_requires_full_path_authorization_before_dispatch(self):
        from unittest.mock import patch

        window = Mock(package=APP.package, identity=APP)
        window.provider.return_value = b"provider/touch"
        window.shell.return_value = b"OK 7 0 0 100 200"
        device = Device(window, Mock())
        frame = read_frame(stream(IMAGE)).frame
        with patch("project_os_bridge.android.device_deadline", return_value=1200), \
                patch("project_os_bridge.android._shell", return_value=b"SENT") as shell:
            device.perform(frame, (2, 3, 45, 67, 200), time.monotonic_ns() + 10**9)
            window.shell.assert_called_once_with(b"provider/touch/2/3/45/67")
            self.assertIn(b"input swipe 2 3 45 67 200", shell.call_args.args[1])
            window.shell.return_value = b"ANDROID_OVERLAY"
            with self.assertRaises(ValueError):
                device.perform(frame, (2, 3, 45, 67, 200), time.monotonic_ns() + 10**9)
            shell.assert_called_once()


    def test_touch_checks_same_window_and_deadline_on_device(self):
        from unittest.mock import patch

        window = Mock(package="org.example.game", transport=5, emulator=None)
        window.identity = APP
        window.allowed.return_value = True
        channel = Mock()
        frame = read_frame(stream(IMAGE)).frame
        device = Device(window, channel)
        deadline = time.monotonic_ns() + 10**9
        with patch("project_os_bridge.android.device_deadline", return_value=1199), \
                patch("project_os_bridge.android._shell", return_value=b"SENT") as shell:
            channel.read.side_effect = stream(b"OK 9 0 0 100 200\n").read
            with self.assertRaisesRegex(StaleFrame, "CHANGED"):
                device.perform(frame, (12, 30), deadline)
            shell.assert_not_called()
            channel.read.side_effect = stream(b"OK 7 0 0 100 200\n").read
            device.perform(frame, (12, 30), deadline)
            command = shell.call_args.args[1]
            self.assertIn(b" u0 org.example.game/.Main}", command)
            self.assertIn(b"cmd package path --user 0 org.example.game", command)
            self.assertLess(command.index(b"/proc/uptime"), command.index(b"input tap 12 30"))


class ChannelTests(unittest.TestCase):
    def test_client_resumes_after_stale_tap_only_with_a_fresh_frame(self):
        import importlib.util
        import os
        from pathlib import Path
        import socket
        import threading
        from unittest.mock import patch

        from project_os_bridge.android_live import serve

        path = Path(__file__).resolve().parents[2] / "tools/qa_android.py"
        spec = importlib.util.spec_from_file_location("qa_android", path)
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        window = Mock(package="org.example.game", transport=7, emulator=None)
        window.grant = grant(limit=1)
        window.identity = APP
        window.verify.return_value = window.identity
        detail = FOCUS.replace(b".Main", b".Detail")
        window.shell.side_effect = [b"luchtar-" + b"f"*32, FOCUS, detail, detail, detail]
        owner, scenario = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, scenario, patch.dict(os.environ, {"PROJECT_OS_ANDROID_FD": str(scenario.fileno())}), \
                patch("project_os_bridge.android._transport") as transport, \
                patch("project_os_bridge.android._request") as request, \
                patch("project_os_bridge.android.device_deadline", return_value=1099), \
                patch("project_os_bridge.android._shell", return_value=b"SENT") as shell:
            source = transport.return_value.__enter__.return_value
            data = b"".join(stream(packet).getvalue() for packet in (
                IMAGE, b"OK 9 0 0 100 200\n", IMAGE, IMAGE.replace(b"x", b"y"),
                b"OK 7 0 0 100 200\n", IMAGE.replace(b"x", b"z")))
            source.read.side_effect = io.BytesIO(data).read
            scenario.settimeout(2)
            thread = threading.Thread(target=serve, args=(owner, window), daemon=True)
            thread.start()
            self.assertEqual(client.describe()["activity"], ".Main")
            frame = client.live_frame()
            self.assertEqual(frame.pixels, b"x"*16)
            with self.assertRaisesRegex(RuntimeError, "VISUAL_STALE_FRAME"):
                frame.tap("jump")
            shell.assert_not_called()
            frame = client.live_frame()
            self.assertEqual(frame.pixels, b"y"*16)
            self.assertEqual(client.describe()["activity"], ".Detail")
            after = frame.tap("jump")
            self.assertEqual(after.pixels, b"z"*16)
            with self.assertRaises(ValueError):
                frame.tap("jump")
            with self.assertRaisesRegex(RuntimeError, "DENIED"):
                after.tap("unauthorized")
            thread.join(1)
            self.assertFalse(thread.is_alive())
            request.assert_called_once_with(source, b"localabstract:luchtar-" + b"f"*32)
            shell.assert_called_once()
            self.assertIn(b"input tap 30 159", shell.call_args.args[1])
            self.assertIn(b" u0 org.example.game/.Detail}", shell.call_args.args[1])

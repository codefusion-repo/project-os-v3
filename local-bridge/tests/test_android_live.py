"""A live decision must use one fresh frame and one authorized control."""
import io
import struct
import time
import unittest
from unittest.mock import Mock

from project_os_bridge.android_input import installed_grant
from project_os_bridge.authenticated import AndroidQA
from project_os_bridge.android_live import LiveSession, read_frame


def grant(**changes):
    spec = dict(action="live", source="play", version_code=7, taps={"jump": [300, 800]}, limit=2)
    target = AndroidQA.model_validate(dict(package="org.example.test", usb_id="auto",
                                          actions={"installed": spec | changes}))
    return installed_grant(target.model_dump(exclude_none=True))


def stream(payload):
    return io.BytesIO(struct.pack(">I", len(payload)) + payload)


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
        self.assertEqual(self.device.tap.call_args.args[1], (30, 159))
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.session.exchange(b"!1 jump")
        self.device.tap.assert_called_once()

    def test_no_guessing_and_no_unbounded_play(self):
        with self.assertRaises(ValueError):
            self.session.exchange(b"!1 jump")
        self.session.exchange(b"@")
        with self.assertRaises(ValueError):
            self.session.exchange(b"!1 buy")
        self.device.tap.assert_not_called()
        for i in range(2):
            self.session.exchange(b"@")
            self.session.exchange(f"!{self.session.number} jump".encode())
        with self.assertRaisesRegex(ValueError, "DENIED"):
            self.session.exchange(f"!{self.session.number} jump".encode())
        self.assertEqual(self.device.tap.call_count, 2)

    def test_expired_or_uncertain_actions_never_replay(self):
        self.session.exchange(b"@")
        self.session.deadline = time.monotonic_ns() - 1
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.session.exchange(b"!1 jump")
        self.device.tap.assert_not_called()
        self.session.exchange(b"@")
        self.device.capture.side_effect = OSError
        with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
            self.session.exchange(b"!2 jump")
        with self.assertRaises(ValueError):
            self.session.exchange(b"!2 jump")
        self.device.tap.assert_called_once()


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

    def test_changed_activity_or_revocation_discards_sample(self):
        from project_os_bridge.android_live import Device

        window = Mock(package="org.example.game")
        window.identity.paths = ("base.apk",)
        window.identity.activity = ".Main"
        channel = Mock()
        channel.read.side_effect = stream(IMAGE).read
        window.shell.return_value = b""
        with self.assertRaisesRegex(ValueError, "CHANGED"):
            Device(window, channel).capture()
        window.allowed.return_value = False
        with self.assertRaisesRegex(ValueError, "REVOKED"):
            Device(window, channel).capture()
        channel.write.assert_called_once_with(b"F")

    def test_touch_checks_same_window_and_deadline_on_device(self):
        from unittest.mock import patch
        from project_os_bridge.android_live import Device

        window = Mock(package="org.example.game", transport=5, emulator=None)
        window.identity.paths = ("base.apk",)
        window.identity.activity = ".Main"
        window.allowed.return_value = True
        channel = Mock()
        frame = read_frame(stream(IMAGE)).frame
        device = Device(window, channel)
        deadline = time.monotonic_ns() + 10**9
        with patch("project_os_bridge.android.device_deadline", return_value=1199), \
                patch("project_os_bridge.android._shell", return_value=b"SENT") as shell:
            channel.read.side_effect = stream(b"OK 9 0 0 100 200\n").read
            with self.assertRaisesRegex(ValueError, "CHANGED"):
                device.tap(frame, (12, 30), deadline)
            shell.assert_not_called()
            channel.read.side_effect = stream(b"OK 7 0 0 100 200\n").read
            device.tap(frame, (12, 30), deadline)
            command = shell.call_args.args[1]
            self.assertIn(b" u0 org.example.game/.Main}", command)
            self.assertIn(b"cmd package path --user 0 org.example.game", command)
            self.assertLess(command.index(b"/proc/uptime"), command.index(b"input tap 12 30"))


class ChannelTests(unittest.TestCase):
    def test_real_client_receives_fresh_pixels_and_only_named_input(self):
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
        window.grant = grant()
        window.identity.paths = ("base.apk",)
        window.identity.activity = ".Main"
        window.verify.return_value.public.return_value = {"package": window.package}
        window.shell.side_effect = [b"luchtar-" + b"f"*32, b"OK", b"OK"]
        owner, scenario = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, scenario, patch.dict(os.environ, {"PROJECT_OS_ANDROID_FD": str(scenario.fileno())}), \
                patch("project_os_bridge.android._transport") as transport, \
                patch("project_os_bridge.android._request") as request, \
                patch("project_os_bridge.android.device_deadline", return_value=1099), \
                patch("project_os_bridge.android._shell", return_value=b"SENT") as shell:
            source = transport.return_value.__enter__.return_value
            data = b"".join(stream(packet).getvalue() for packet in (
                IMAGE, b"OK 7 0 0 100 200\n", IMAGE.replace(b"x", b"z")))
            source.read.side_effect = io.BytesIO(data).read
            thread = threading.Thread(target=serve, args=(owner, window), daemon=True)
            thread.start()
            self.assertEqual(client.describe(), {"package": window.package})
            frame = client.live_frame()
            self.assertEqual(frame.pixels, b"x"*16)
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

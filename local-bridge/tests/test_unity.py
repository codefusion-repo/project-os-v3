import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from project_os_bridge.unity import AndroidMailbox, DirectoryMailbox, UnityPlayer
from project_os_bridge.visual import PNG


class UnitySessionTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.mail = DirectoryMailbox(self.directory)
        self.ready = self.directory / "ready"
        self.ready.write_bytes(b"a" * 32)
        self.active = Mock(return_value=True)
        self.player = UnityPlayer(self.mail, self.active)

    def test_replaced_session_revocation_and_invalid_step_do_not_submit(self):
        for steps in (0, True, 61, -1):
            self.assertFalse(self.player.control({"action": "step", "ticks": steps}, self.active))
        self.ready.write_bytes(b"b" * 32)
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.player.capture()
        self.active.return_value = False
        self.player.mode = "paused"
        self.player.close()
        self.assertFalse((self.directory / "in").exists())

    def test_step_and_close_address_only_the_same_player(self):
        actions = []

        def reply(request):
            session, token, action, count = request.split()
            self.assertEqual(session, self.ready.read_bytes())
            actions.append((action, count))
            mode = b"normal" if action == b"resume" else b"paused"
            (self.directory / "out").write_bytes(token + b" ok " + mode + b" 5")

        with patch.object(self.mail, "submit", side_effect=reply):
            self.assertTrue(self.player.control({"action": "step", "ticks": 5}, self.active))
            self.assertEqual((self.player.mode, self.player.tick), ("paused", 5))
            (self.directory / "frame.png").write_bytes(PNG + b"test")
            self.assertEqual(self.player.capture(), PNG + b"test")
            self.player.close()
        self.assertEqual(actions, [(b"step", b"5"), (b"capture", b"1"), (b"resume", b"1")])

    def test_android_only_uses_pinned_private_files(self):
        run_as = Mock()
        mailbox = AndroidMailbox(run_as)
        with self.assertRaises(ValueError):
            mailbox.read("../other")
        with self.assertRaises(ValueError):
            mailbox.submit(b"resume; echo")
        run_as.assert_not_called()
        mailbox.read("ready")
        run_as.assert_called_once_with("cat", "files/luchtar/ready")
        mailbox.submit(b"a" * 32 + b" " + b"b" * 32 + b" step 1")
        self.assertEqual(run_as.call_args.args[:2], ("sh", "-c"))

    def test_android_delivers_without_hard_links_and_preserves_pending_request(self):
        inbox = self.directory / "files/luchtar"
        inbox.mkdir(parents=True)

        def run_as(shell, flag, script, *args):
            # Some Android app directories deny hard links even for the app's own files.
            subprocess.run([shell, flag, "ln() { return 1; }\n" + script, *args],
                           cwd=self.directory, check=True, capture_output=True)

        mailbox = AndroidMailbox(run_as)
        session = b"a" * 32
        first = session + b" " + b"b" * 32 + b" pause 1"
        second = session + b" " + b"c" * 32 + b" resume 1"
        mailbox.submit(first)
        with self.assertRaises(subprocess.CalledProcessError):
            mailbox.submit(second)
        self.assertEqual(list(inbox.iterdir()), [inbox / "in"])
        self.assertEqual((inbox / "in").read_bytes(), first)
        (inbox / "in").unlink()
        mailbox.submit(second)
        self.assertEqual((inbox / "in").read_bytes(), second)

    def test_never_retry_or_overwrite_unconfirmed_action(self):
        (self.directory / "out").write_bytes(b"old ok normal 5")
        with patch("project_os_bridge.unity.time.monotonic", side_effect=[1, 6]):
            with self.assertRaises(TimeoutError):
                self.player.capture()
        previous = self.mail.read("in")
        with self.assertRaises(FileExistsError):
            self.mail.submit(b"new")
        self.assertEqual(self.mail.read("in"), previous)

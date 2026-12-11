import base64
from contextlib import redirect_stderr, redirect_stdout
import errno
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from project_os_bridge import drive_setup
from project_os_bridge.drive_setup import authorization_url, callback_code
from project_os_bridge.drive_delivery import SCOPE


class DriveSetupTests(unittest.TestCase):
    def test_import_checks_existing_destination_before_oauth(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "drive/session.json"
            path.parent.mkdir(mode=0o700)
            client_path = path.with_name("client.json")
            candidate = {"client_id": "fixture", "client_secret": "fixture", "refresh_token": "fixture"}
            with (patch.object(drive_setup, "secure_import", return_value=candidate) as import_client,
                  patch.object(drive_setup, "authorize", return_value=candidate) as authorize,
                  patch.object(drive_setup, "verify") as verify):
                for mode, raw in ((0o644, b"original"), (0o200, b"write-only"), (0o600, b"x" * 16385)):
                    with self.subTest(mode=mode, size=len(raw)):
                        path.write_bytes(raw)
                        path.chmod(mode)
                        with self.assertRaises(PermissionError):
                            drive_setup.configure(path, client_path)
                        self.assertEqual(path.stat().st_mode & 0o777, mode)
                        path.chmod(0o600)
                        self.assertEqual(path.read_bytes(), raw)
                path.unlink()
                for target in (path.with_name("missing.json"), path.parent):
                    path.symlink_to(target)
                    with self.assertRaises(OSError):
                        drive_setup.configure(path, client_path)
                    self.assertEqual(path.readlink(), target)
                    path.unlink()
                path.mkdir(mode=0o700)
                with self.assertRaises(PermissionError):
                    drive_setup.configure(path, client_path)
                path.rmdir()
                import_client.assert_not_called()
                authorize.assert_not_called()
                verify.assert_not_called()

                drive_setup.save(path, {**candidate, "refresh_token": "old-fixture"})
                drive_setup.configure(path, client_path)
                import_client.assert_called_once_with(client_path)
                authorize.assert_called_once()
                verify.assert_called_once()
                self.assertEqual(drive_setup.read_json(path), candidate)
                path.write_bytes(b"not JSON")
                drive_setup.configure(path, client_path)
                self.assertEqual(drive_setup.read_json(path), candidate)

                def destination_changes(_client):
                    path.chmod(0o644)
                    return {**candidate, "refresh_token": "unpublished-fixture"}

                raw = path.read_bytes()
                authorize.side_effect = destination_changes
                with self.assertRaises(PermissionError):
                    drive_setup.configure(path, client_path)
                self.assertEqual(path.read_bytes(), raw)
                path.chmod(0o600)
            drive_setup.disconnect(path)
            self.assertFalse(path.exists())

    def test_disconnect_serializes_with_configure_and_validates_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "drive/session.json"
            path.parent.mkdir(mode=0o700)
            path.touch(mode=0o600)
            path.write_text('{"client_id":"synthetic","client_secret":"synthetic"}')
            candidate = {"client_id": "synthetic", "client_secret": "synthetic", "refresh_token": "fixture"}

            def authorize(_client):
                with self.assertRaises(drive_setup.DriveSetupBusy):
                    drive_setup.disconnect(path)
                self.assertTrue(path.exists())
                return candidate

            with (patch.object(drive_setup, "authorize", side_effect=authorize),
                  patch.object(drive_setup, "verify")):
                drive_setup.configure(path)
            self.assertEqual(drive_setup.read_json(path), candidate)
            path.chmod(0o644)
            with self.assertRaises(PermissionError):
                drive_setup.disconnect(path)
            path.chmod(0o600)
            drive_setup.disconnect(path)
            self.assertFalse(path.exists())
            self.assertTrue((path.parent / ".setup.lock").is_file())

    def test_disconnect_cli_confirms_only_after_directory_sync(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "drive/session.json"
            sync_dir = drive_setup.sync_dir

            def cli(exit_code):
                stdout, stderr = io.StringIO(), io.StringIO()
                with (patch.object(sys, "argv", ["drive_setup", "disconnect"]),
                      redirect_stdout(stdout), redirect_stderr(stderr)):
                    if exit_code:
                        with self.assertRaises(SystemExit) as status:
                            drive_setup.main()
                        self.assertEqual(status.exception.code, exit_code)
                        self.assertEqual(stdout.getvalue(), "")
                        self.assertIn("DRIVE_SETUP_BUSY" if exit_code == 4 else "DRIVE_SESSION_UNAVAILABLE",
                                      stderr.getvalue())
                    else:
                        drive_setup.main()
                        self.assertEqual(stdout.getvalue().strip(), "DRIVE_OPERATION_CONFIRMED")

            def fail_sync(directory):
                self.assertEqual(directory, path.parent)
                self.assertFalse(path.exists())
                with self.assertRaises(drive_setup.DriveSetupBusy), drive_setup.setup_lock(path):
                    self.fail("Directory sync must hold the setup lock")
                raise OSError(errno.EIO, "fixture Drive directory sync failure")

            with (patch.object(drive_setup, "credential_path", return_value=path),
                  patch.object(sys.stdin, "isatty", return_value=True), patch.object(drive_setup.os, "umask"),
                  patch.object(drive_setup, "sync_dir", side_effect=fail_sync) as sync,
                  patch.object(drive_setup, "authorize") as authorize, patch.object(drive_setup, "verify") as verify):
                cli(0)
                self.assertFalse(path.parent.exists())
                sync.assert_not_called()
                path.parent.mkdir(mode=0o700)
                path.touch(mode=0o600)
                path.write_bytes(b'{"client_id":"synthetic"}')
                config = path.with_name("client.json")
                config.touch(mode=0o600)
                config.write_bytes(b'{"installed":"synthetic"}')
                with drive_setup.setup_lock(path):
                    cli(4)
                self.assertTrue(path.exists())
                for _ in range(3):
                    cli(1)
                    self.assertFalse(path.exists())
                self.assertEqual(sync.call_count, 3)
                with drive_setup.setup_lock(path):
                    cli(4)
                self.assertEqual(sync.call_count, 3)
                sync.side_effect = sync_dir
                cli(0)
                self.assertEqual(sync.call_count, 4)
                self.assertFalse(path.exists())
                self.assertEqual(config.read_bytes(), b'{"installed":"synthetic"}')
                authorize.assert_not_called()
                verify.assert_not_called()

    @unittest.skipUnless(Path("/").stat().st_uid == 0, "Requires native root-owned directory chain")
    def test_secure_import_normalizes_only_owned_regular_json(self):
        import json
        import os
        import tempfile
        from project_os_bridge import drive_setup as e
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            directory = home / ".config/project-os/drive"
            directory.mkdir(parents=True, mode=0o700)
            path = directory / "client.json"
            path.write_text(json.dumps({"installed": {"client_id": "fixture", "client_secret": "fixture",
                "token_uri": e.TOKEN, "auth_uri": e.AUTH}}))
            path.chmod(0o644)
            self.assertEqual(e.secure_import(path, home=home), {"client_id": "fixture", "client_secret": "fixture"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            link = directory / "link.json"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                e.secure_import(link, home=home)
            link.unlink()
            os.link(path, link)
            with self.assertRaises(PermissionError):
                e.secure_import(path, home=home)
            link.unlink()
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "DRIVE_DESKTOP_CLIENT_REQUIRED"):
                e.secure_import(path, home=home)

    @unittest.skipUnless(Path("/").stat().st_uid == 0, "Requires native root-owned directory chain")
    def test_import_rejects_unsafe_ancestors_and_replaced_file(self):
        import json
        import os
        import tempfile
        from unittest.mock import patch
        from project_os_bridge import drive_setup as e
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            directory = home / ".config/project-os/drive"
            directory.mkdir(parents=True, mode=0o700)
            path = directory / "client.json"
            payload = {"installed": {"client_id": "fixture", "client_secret": "fixture",
                                    "token_uri": e.TOKEN, "auth_uri": e.AUTH}}
            path.write_text(json.dumps(payload))
            (home / ".config").chmod(0o777)
            with self.assertRaises(PermissionError):
                e.secure_import(path, home=home)
            (home / ".config").chmod(0o700)
            fifo = directory / "fifo.json"
            os.mkfifo(fifo)
            with self.assertRaises(PermissionError):
                e.secure_import(fifo, home=home)
            (directory / ".git").mkdir()
            with self.assertRaises(PermissionError):
                e.secure_import(path, home=home)
            (directory / ".git").rmdir()
            chmod = os.fchmod
            def replace(fd, mode):
                chmod(fd, mode)
                path.rename(directory / "old.json")
                path.write_text(json.dumps(payload))
            with patch.object(e.os, "fchmod", side_effect=replace):
                with self.assertRaisesRegex(PermissionError, "DRIVE_IMPORT_FILE_CHANGED"):
                    e.secure_import(path, home=home)

    def test_pkce_offline_minimal_scope(self):
        verifier = "a" * 64
        url = authorization_url("client", "http://127.0.0.1:1234/callback", "state", verifier)
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["scope"], [SCOPE])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["code_challenge"], [base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()])

    def test_callback_rejects_wrong_state_and_duplicates(self):
        self.assertEqual(callback_code("/callback?state=good&code=abc", "good"), "abc")
        for url in ("/callback?state=bad&code=abc",
                    "/callback?state=good&code=abc&code=def",
                    "/callback?state=good&code=abc&error=denied",
                    "/other?state=good&code=abc",
                    "http://other/callback?state=good&code=abc"):
            self.assertIsNone(callback_code(url, "good"))

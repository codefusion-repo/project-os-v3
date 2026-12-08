import base64
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from project_os_bridge import drive_setup
from project_os_bridge.drive_setup import authorization_url, callback_code
from project_os_bridge.drive_delivery import SCOPE


class DriveSetupTests(unittest.TestCase):
    @unittest.skipIf(os.getuid() == 0, "Requires unprivileged user")
    def test_profile_drive_setup_in_empty_home_and_failed_reconnect(self):
        kit = Path(__file__).resolve().parents[2]
        with patch.object(sys, "path", [str(kit / "tools"), *sys.path]):
            import provider_setup
        accounts = provider_setup.account_profiles()
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ui = Mock()
        with patch.dict(os.environ, {"HOME": str(home)}):
            registry = accounts.Profiles(provider_setup, kit)
            imported = provider_setup.drive_import_directory() / "fixture.json"
            imported.touch(mode=0o600)
            ui.menu.return_value = imported
            fixture = """
import sys
from unittest.mock import patch
sys.path.insert(0, sys.argv.pop(1))
from project_os_bridge import drive_setup
scenario = sys.argv.pop(1)

def import_client(path, *, home):
    assert path.is_file() and path == home / ".config/project-os/drive/fixture.json"
    assert drive_setup.credential_path().parent.stat().st_mode & 0o777 == 0o700
    return {"client_id": "fixture", "client_secret": "fixture"}

def authorize(client):
    if scenario == "fail":
        raise drive_setup.DriveDeliveryError("FIXTURE_OAUTH_FAILED")
    return {**client, "refresh_token": "fixture", "scope": drive_setup.SCOPE}

def verify(path):
    assert drive_setup.read_json(path)["refresh_token"] == "fixture"
    return "fixture-permission"

with patch.object(sys.stdin, "isatty", return_value=True), \\
        patch.object(drive_setup, "secure_import", side_effect=import_client), \\
        patch.object(drive_setup, "authorize", side_effect=authorize), \\
        patch.object(drive_setup, "verify", side_effect=verify):
    drive_setup.main()
"""
            scenario = "ok"

            def command(key, args, *, admin=False):
                self.assertEqual((key, admin), ("drive", True))
                package_root = Path(drive_setup.__file__).resolve().parents[1]
                return [sys.executable, "-I", "-B", "-c", fixture, str(package_root), scenario, *args]

            with patch.object(registry, "command", side_effect=command), \
                    patch.object(sys.stdin, "isatty", return_value=True):
                self.assertTrue(registry.configure("drive", ui))
                [(profile, _)] = registry.list("drive")
                path = registry.directory("drive") / profile
                first, _, _, _ = registry.read(path)
                self.assertTrue(registry.configure("drive", ui, profile))
                second, _, _, _ = registry.read(path)
                self.assertNotEqual(first, second)
                session = second / ".config/project-os/drive/session.json"
                previous = session.read_bytes()
                self.assertEqual(session.stat().st_mode & 0o777, 0o600)
                scenario = "fail"
                self.assertFalse(registry.configure("drive", ui, profile))
                self.assertEqual(registry.read(path)[0], second)
                self.assertEqual(session.read_bytes(), previous)
                self.assertEqual(set(path.iterdir()), {second, path / "current.json"})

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

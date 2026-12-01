import base64
import hashlib
import unittest
from urllib.parse import parse_qs, urlsplit

from project_os_bridge.drive_enroll import authorization_url, callback_code
from project_os_bridge.drive_delivery import SCOPE


class DriveEnrollmentTests(unittest.TestCase):
    def test_secure_import_normalizes_only_owned_regular_json(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from project_os_bridge import drive_enroll as e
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

    def test_import_rejects_unsafe_ancestors_and_replaced_file(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from project_os_bridge import drive_enroll as e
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


    def test_reauthorize_wrong_owner_preserves_existing_credentials(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock, patch
        from project_os_bridge import drive_enroll as enrollment

        old = {"client_id": "fixture-client", "client_secret": "fixture-secret",
               "refresh_token": "old-fixture", "scope": SCOPE}
        new = {**old, "refresh_token": "new-fixture"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials.json"
            enrollment.save(path, old)
            previous = path.read_bytes()
            publisher = Mock(owner="owner")
            publisher._json.return_value = {"user": {"permissionId": "other"}}
            plan = {"folder_id": "folder", "owner_permission_id": "owner", "state": "READY"}
            with patch.object(enrollment, "authorize", return_value=new), patch.object(
                    enrollment, "DrivePublisher", return_value=publisher):
                with self.assertRaisesRegex(PermissionError, "DRIVE_OWNER_CHANGED"):
                    enrollment.reauthorize(path, plan)
                self.assertEqual(path.read_bytes(), previous)
                publisher.require_folder.assert_not_called()
                publisher._json.return_value = {"user": {"permissionId": "owner"}}
                enrollment.reauthorize(path, plan)
                self.assertEqual(json.loads(path.read_bytes()), new)
                publisher.require_folder.assert_called_once()


    def test_disconnect_denies_access_and_keeps_folder_client_for_reconnect(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock, patch
        from project_os_bridge import drive_enroll as enrollment
        from project_os_bridge.drive_delivery import DrivePublisher
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / enrollment.DIRECTORY
            directory.mkdir(mode=0o700)
            credential = directory / "credentials.json"
            binding = directory / "binding.json"
            original = {"client_id": "fixture-client", "client_secret": "fixture-secret",
                        "refresh_token": "fixture-refresh", "scope": SCOPE}
            plan = {"folder_id": "folder", "owner_permission_id": "owner", "state": "READY"}
            enrollment.save(credential, original)
            enrollment.save(binding, plan)
            self.assertTrue(enrollment.disconnect(root))
            self.assertFalse(enrollment.disconnect(root))
            self.assertEqual(enrollment.read_json(credential), {**original, "client_secret": "", "refresh_token": ""})
            self.assertEqual(enrollment.read_json(binding), plan)
            with self.assertRaisesRegex(ValueError, "DRIVE_CREDENTIAL_INVALID"):
                DrivePublisher(credential, "folder", "owner")
            with self.assertRaisesRegex(ValueError, "DRIVE_CLIENT_JSON_REQUIRED"):
                enrollment.reauthorize(credential, plan)
            publisher = Mock(owner="owner")
            publisher._json.return_value = {"user": {"permissionId": "owner"}}
            with patch.object(enrollment, "desktop_client", return_value={"client_id": "another", "client_secret": "fixture"}), patch.object(enrollment, "authorize") as auth:
                with self.assertRaisesRegex(PermissionError, "DRIVE_EXISTING_CLIENT_REQUIRED"):
                    enrollment.reauthorize(credential, plan, Path("fixture.json"))
                auth.assert_not_called()
            with patch.object(enrollment, "desktop_client", return_value={"client_id": original["client_id"], "client_secret": original["client_secret"]}), patch.object(enrollment, "authorize", return_value=original), patch.object(enrollment, "DrivePublisher", return_value=publisher):
                enrollment.reauthorize(credential, plan, Path("fixture.json"))
            self.assertEqual(enrollment.read_json(credential), original)
            self.assertEqual(enrollment.read_json(binding), plan)

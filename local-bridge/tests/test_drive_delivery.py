import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from project_os_bridge.drive_delivery import DriveDeliveryError, DrivePublisher, FOLDER_MIME, SCOPE

BODY = b"Synthetic private artifact, not an APK"
SHA = hashlib.sha256(BODY).hexdigest()


class DriveDeliveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = root / "bytes"
        self.file.write_bytes(BODY)
        self.credential = root / "session.json"
        self.credential.touch(mode=0o600)
        self.credential.write_text(json.dumps({"client_id": "synthetic", "client_secret": "synthetic",
                                               "refresh_token": "synthetic", "scope": SCOPE}))
        self.uploads = []
        self.visible = False
        self.corrupt = False
        self.shared = False

    def handle(self, req):
        path = req.url.path
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "synthetic", "token_type": "Bearer"})
        if path.endswith("/about"):
            return httpx.Response(200, json={"user": {"permissionId": "owner"}})
        if path.endswith("/permissions"):
            perms = [{"id": "owner", "type": "user", "role": "owner"}]
            if self.shared:
                perms.append({"id": "other", "type": "anyone", "role": "reader"})
            return httpx.Response(200, json={"permissions": perms})
        if path.endswith("/folder"):
            return httpx.Response(200, json={"id": "folder", "mimeType": FOLDER_MIME, "trashed": False,
                                             "ownedByMe": True, "capabilities": {"canAddChildren": True}})
        if path.endswith("/files/file"):
            if not self.visible:
                return httpx.Response(404)
            if req.url.params.get("alt") == "media":
                return httpx.Response(200, content=BODY if not self.corrupt else b"x" * len(BODY))
            return httpx.Response(200, json={"id": "file", "name": "artifact.bin",
                "ownedByMe": True, "trashed": False, "parents": ["folder"], "size": str(len(BODY)),
                "sha256Checksum": SHA})
        if path.startswith("/upload/") and req.method == "POST":
            return httpx.Response(200, headers={"Location": "https://www.googleapis.com/upload/drive/v3/files?upload_id=fixture"})
        if path.startswith("/upload/") and req.method == "PUT":
            self.assertNotIn("Authorization", req.headers)
            self.uploads.append(req.read())
            self.visible = True
            return httpx.Response(200)
        self.fail(f"Unexpected fixture request: {req.method} {path}")

    def deliver(self):
        client = DrivePublisher(self.credential, transport=httpx.MockTransport(self.handle))
        try:
            return client.deliver("file", self.file, SHA, "folder", "artifact.bin")
        finally:
            client.close()

    def test_private_exact_bytes_and_same_id_reconciliation(self):
        sent = self.deliver()
        self.assertEqual(sent, {"file_id": "file", "sha256": SHA, "size": len(BODY),
                                "url": "https://drive.google.com/file/d/file/view",
                                "access": "owner_only", "copy_verified": True, "receipt": "unverified"})
        self.assertEqual(self.deliver(), sent)
        self.assertEqual(self.uploads, [BODY])

    def test_readback_and_privacy_failure_preserve_local_bytes(self):
        self.corrupt = True
        with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_BYTES_MISMATCH"):
            self.deliver()
        self.assertEqual(self.file.read_bytes(), BODY)
        self.shared = True
        with self.assertRaisesRegex(PermissionError, "DRIVE_NOT_OWNER_PRIVATE"):
            self.deliver()
        self.assertEqual(self.uploads, [BODY])

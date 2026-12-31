import hashlib
from concurrent.futures import ThreadPoolExecutor
import threading
import json
import os
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest

import httpx

from project_os_bridge.drive_delivery import (DriveDeliveryError, DrivePublisher, FOLDER_MIME, SCOPE,
    record_delivery, record_folder, notification_deliveries, main)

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
        self.denied = False
        self.folders = {"root-id": {"id": "root-id", "name": "My Drive", "parents": []}}
        self.folder_creates = []
        self.reservations = 0
        self.root_metadata_reads = 0
        self.checksum = SHA
        self.media_reads = 0

    def handle(self, req):
        path = req.url.path
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "synthetic", "token_type": "Bearer"})
        if path.endswith("/permissions") or path.endswith("/about"):
            self.fail("Delivery must not inspect identities or ACLs")
        if path.endswith("/files/generateIds"):
            self.reservations += 1
            return httpx.Response(200, json={"ids": ["reserved-"+str(self.reservations)]})
        if path.endswith("/files") and req.method == "GET":
            query = req.url.params["q"]
            matches = [{"id": x["id"], "name": x["name"]} for x in self.folders.values()
                       if ("name = '"+x["name"]+"'") in query and
                       any(("'"+p+"' in parents") in query or
                           (p == "root-id" and "'root' in parents" in query) for p in x["parents"])]
            return httpx.Response(200, json={"files": matches})
        if path.endswith("/files") and req.method == "POST" and not path.startswith("/upload/"):
            obj = json.loads(req.read())
            self.folder_creates.append(obj)
            self.folders[obj["id"]] = {"parents": ["root-id"], **obj}
            return httpx.Response(200, json={"id": obj["id"]})
        if path.endswith("/files/root"):
            self.root_metadata_reads += 1
            return httpx.Response(404)
        if "/files/" in path and path.rsplit("/",1)[-1] in self.folders:
            obj = self.folders[path.rsplit("/",1)[-1]]
            return httpx.Response(200, json={**obj, "mimeType": FOLDER_MIME, "trashed": False})
        if "/files/reserved-" in path:
            return httpx.Response(404)
        if path.endswith("/folder"):
            return httpx.Response(200, json={"id": "folder", "mimeType": FOLDER_MIME, "trashed": False,
                                             "ownedByMe": True, "capabilities": {"canAddChildren": True}})
        if path.endswith("/files/file"):
            if self.denied:
                return httpx.Response(403)
            if not self.visible:
                return httpx.Response(404)
            if req.url.params.get("alt") == "media":
                self.media_reads += 1
                return httpx.Response(200, content=BODY if not self.corrupt else b"x" * len(BODY))
            return httpx.Response(200, json={"id": "file", "name": "artifact.bin",
                "ownedByMe": True, "trashed": False, "parents": ["folder"], "size": str(len(BODY)),
                "sha256Checksum": self.checksum})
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

    def test_destination_requires_owner_folder_and_capability_without_mutating(self):
        good = dict(id="folder", mimeType=FOLDER_MIME, trashed=False, capabilities={"canAddChildren": True})
        for owner, delta in (("other", {}), ("me", {"id": "other"}), ("me", {"trashed": True}),
                             ("me", {"capabilities": {}}), ("me", {"capabilities": "invalid"}),
                             ("me", {"capabilities": {"canAddChildren": False}}),
                             ("me", {})):
            client = DrivePublisher(self.credential, transport=httpx.MockTransport(self.handle))
            self.addCleanup(client.close)
            with patch.object(client, "_json", side_effect=[{"user": {"permissionId": owner}}, {**good, **delta}]) as get:
                if owner == "me" and not delta:
                    self.assertFalse(client.check_destination("me", "folder")["uploaded"])
                else:
                    with self.assertRaises(DriveDeliveryError):
                        client.check_destination("me", "folder")
                self.assertEqual(get.call_count, 2 if owner == "me" else 1)
                self.assertTrue(all(call.args[0] == "GET" for call in get.call_args_list))

    def test_private_exact_bytes_and_same_id_reconciliation(self):
        sent = self.deliver()
        self.assertEqual(sent, {"file_id": "file", "sha256": SHA, "size": len(BODY),
                                "url": "https://drive.google.com/file/d/file/view",
                                "access": "provider_managed", "copy_verified": True, "receipt": "unverified"})
        self.assertEqual(self.deliver(), sent)
        self.assertEqual(self.uploads, [BODY])

    def test_readback_and_native_denial_preserve_local_bytes(self):
        self.corrupt = True
        with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_BYTES_MISMATCH"):
            self.deliver()
        self.assertEqual(self.file.read_bytes(), BODY)
        self.denied = True
        with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_HTTP_403"):
            self.deliver()
        self.assertEqual(self.uploads, [BODY])

    def test_notification_is_offline_and_bound_to_preferences(self):
        self.deliver()
        root = self.file.parent / "state"
        path = root / "logs" / ("a" * 32)
        path.mkdir(parents=True, mode=0o700)
        prefs = {"recipient": "other-account@example.test", "jobs": True,
                 "maintenance": True, "since": "2026-01-01T00:00:00+00:00"}
        record = {"file_id": "file", "folder": "folder",
                  "name": "artifact.bin", "sha256": SHA, "size": len(BODY)}
        with patch.dict(os.environ, {"PROJECT_OS_JOB_EVIDENCE": str(path)}):
            self.assertFalse(record_delivery(record, None))
            self.assertTrue(record_delivery({**record, "owner": "legacy"}, prefs))
            self.assertTrue(record_folder("folder", prefs))
            self.assertTrue(record_folder("folder", prefs))
            with patch("project_os_bridge.drive_delivery.notification_preferences", return_value=prefs), \
                 patch("project_os_bridge.drive_delivery.DrivePublisher", side_effect=AssertionError("No Drive client")), \
                 patch("sys.argv", ["project-os-drive", "notify-folder", "--folder", "folder"]), \
                 patch("builtins.print"):
                main()
        with patch("project_os_bridge.drive_delivery.DrivePublisher", side_effect=AssertionError("No Drive client")):
            self.assertEqual(notification_deliveries(root, path.name, prefs), [record, {"folder": "folder"}])
            self.assertEqual(notification_deliveries(root, path.name,
                {**prefs, "recipient": "changed@example.test"}), [])
        self.assertEqual(len(list(path.glob("*.json"))), 2)
        self.assertEqual(self.uploads, [BODY])
        self.assertEqual(self.media_reads, 1)
        self.assertTrue(all(prefs["recipient"] not in x.read_text() for x in path.glob("*.json")))

    def test_project_folder_reuse_and_ambiguity(self):
        client = DrivePublisher(self.credential, transport=httpx.MockTransport(self.handle))
        try:
            first = client.project_folder("demo")
            self.assertEqual(client.project_folder("demo"), first)
            self.assertEqual(len(self.folder_creates), 2)
            self.assertEqual(self.folder_creates[0]["name"], "Project-OS")
            self.assertEqual(self.folder_creates[1]["parents"], [first["root_id"]])
            self.assertEqual(client.create_folder(first["folder_id"], "demo", parent=first["root_id"])["folder_id"], first["folder_id"])
            self.assertEqual(len(self.folder_creates), 2)
            self.folders["duplicate"] = {**self.folders[first["folder_id"]], "id": "duplicate"}
            with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_FOLDER_AMBIGUOUS"):
                client.project_folder("demo")
            self.assertEqual(len(self.folder_creates), 2)
        finally:
            client.close()

    def test_root_creation_with_unavailable_root_metadata(self):
        client = DrivePublisher(self.credential, transport=httpx.MockTransport(self.handle))
        try:
            with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_HTTP_404"):
                client._file("root", "id")
            self.root_metadata_reads = 0
            result = client.project_folder("demo")
            self.assertNotIn("parents", self.folder_creates[0])
            self.assertEqual(self.folder_creates[1]["parents"], [result["root_id"]])
            self.assertEqual(client.create_folder(result["root_id"], "Project-OS"),
                             {"folder_id": result["root_id"]})
            self.assertEqual(client.project_folder("demo"), result)
            self.assertEqual(self.root_metadata_reads, 0)
            self.assertEqual(len(self.folder_creates), 2)
            with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_FOLDER_IDENTITY_MISMATCH"):
                client.create_folder(result["folder_id"], "demo")
            self.assertEqual(len(self.folder_creates), 2)
        finally:
            client.close()

    def test_project_folder_concurrent_lookup_create(self):
        first_lookup = threading.Event()
        second_started = threading.Event()
        def create(first=False):
            client = DrivePublisher(self.credential, transport=httpx.MockTransport(self.handle))
            lookup = client.find_folder
            if first:
                def pause(name, parent="root"):
                    result = lookup(name, parent)
                    if name == "Project-OS":
                        first_lookup.set()
                        self.assertTrue(second_started.wait(5))
                    return result
                client.find_folder = pause
            else:
                self.assertTrue(first_lookup.wait(5))
                second_started.set()
            try:
                return client.project_folder("demo")
            finally:
                client.close()
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(create, True)
            second = executor.submit(create)
            self.assertEqual(first.result(timeout=10), second.result(timeout=10))
        self.assertEqual(len(self.folder_creates), 2)

    def test_existing_checksum_mismatch_and_denial(self):
        self.visible = True
        client = DrivePublisher(self.credential, transport=httpx.MockTransport(self.handle))
        try:
            self.assertEqual(client.verify_existing("file", "folder", "artifact.bin", SHA, len(BODY))["sha256"], SHA)
            self.checksum = "0" * 64
            with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_FILE_IDENTITY_MISMATCH"):
                client.verify_existing("file", "folder", "artifact.bin", SHA, len(BODY))
            self.denied = True
            with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_HTTP_403"):
                client.verify_existing("file", "folder", "artifact.bin", SHA, len(BODY))
            self.assertEqual(self.uploads, [])
            self.assertEqual(self.media_reads, 0)
        finally:
            client.close()

    def test_verify_existing_does_not_create_missing_file(self):
        client = DrivePublisher(self.credential, transport=httpx.MockTransport(self.handle))
        try:
            with self.assertRaisesRegex(DriveDeliveryError, "DRIVE_HTTP_404"):
                client.verify_existing("file", "folder", "artifact.bin", SHA, len(BODY))
        finally:
            client.close()
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.media_reads, 0)

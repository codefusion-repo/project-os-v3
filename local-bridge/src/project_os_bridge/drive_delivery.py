"""Native Drive client for a verified owner-private copy."""
import hashlib
import json
import logging
import os
import re
import stat
from urllib.parse import urlsplit

import httpx

from .maintenance import private_bytes, unique

SCOPE = "https://www.googleapis.com/auth/drive.file"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
FIELDS = "id,name,mimeType,size,sha256Checksum,parents,trashed,ownedByMe,driveId"
ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
SHA = re.compile(r"[0-9a-f]{64}")
MAX_FILE = 256 * 1024 * 1024


class DriveDeliveryError(RuntimeError):
    """Fixed sanitized category, not an upstream payload or credential."""


def drive_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("DRIVE_ID_INVALID")
    return value


class DrivePublisher:
    def __init__(self, credential_path, *, transport=None):
        self.credential_path = credential_path
        self._credential = private_bytes(credential_path, 16384)
        config = json.loads(self._credential, object_pairs_hook=unique)
        if (not isinstance(config, dict)
                or set(config) != {"client_id", "client_secret", "refresh_token", "scope"}
                or config["scope"] != SCOPE
                or not all(isinstance(v, str) and 0 < len(v) <= 4096 for v in config.values())):
            raise ValueError("DRIVE_CREDENTIAL_INVALID")
        self.config = config
        # Request URLs can include bearer-like resumable upload session IDs.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        self.http = httpx.Client(transport=transport, trust_env=False, follow_redirects=False,
                                 timeout=httpx.Timeout(90, connect=15))
        self._token = None

    def close(self):
        self.http.close()

    def _check(self):
        if private_bytes(self.credential_path, 16384) != self._credential:
            raise PermissionError("DRIVE_CREDENTIAL_CHANGED")

    def _request(self, method, url, *, expected=(200,), headers=None, limit=1048576,
                 auth=True, **kwargs):
        self._check()
        headers = dict(headers or {})
        if auth:
            if self._token is None:
                self._refresh()
            headers["Authorization"] = "Bearer " + self._token
        try:
            with self.http.stream(method, url, headers=headers, **kwargs) as response:
                if response.status_code not in expected:
                    raise DriveDeliveryError("DRIVE_HTTP_" + str(response.status_code))
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise DriveDeliveryError("DRIVE_RESPONSE_LIMIT")
                self._check()
                return response.status_code, dict(response.headers), bytes(body)
        except httpx.HTTPError:
            raise DriveDeliveryError("DRIVE_TRANSPORT_UNCERTAIN") from None

    def _json(self, method, url, **kwargs):
        _, _, body = self._request(method, url, **kwargs)
        try:
            obj = json.loads(body, object_pairs_hook=unique)
            if not isinstance(obj, dict):
                raise ValueError()
            return obj
        except (ValueError, UnicodeError):
            raise DriveDeliveryError("DRIVE_RESPONSE_INVALID") from None

    def _refresh(self):
        data = self._json("POST", TOKEN, auth=False, data={
            "client_id": self.config["client_id"], "client_secret": self.config["client_secret"],
            "refresh_token": self.config["refresh_token"], "grant_type": "refresh_token"})
        token = data.get("access_token")
        if (not isinstance(token, str) or not 0 < len(token) <= 8192
                or any(ord(c) <= 32 or ord(c) >= 127 for c in token)
                or data.get("token_type", "").lower() != "bearer"
                or ("scope" in data and data["scope"] != SCOPE)):
            raise DriveDeliveryError("DRIVE_TOKEN_INVALID")
        self._token = token

    def _file(self, file_id, fields=FIELDS):
        return self._json("GET", API + "/files/" + drive_id(file_id),
                          params={"fields": fields})

    def owner(self):
        data = self._json("GET", API + "/about", params={"fields": "user(permissionId)"})
        return drive_id(data.get("user", {}).get("permissionId"))

    def require_private(self, file_id, owner):
        fields = "nextPageToken,permissions(id,type,role,deleted)"
        obj = self._json("GET", API + "/files/" + drive_id(file_id) + "/permissions",
                         params={"fields": fields, "pageSize": 100})
        entries = obj.get("permissions")
        if (obj.get("nextPageToken") or not isinstance(entries, list) or len(entries) != 1
                or entries[0].get("id") != owner or entries[0].get("type") != "user"
                or entries[0].get("role") != "owner" or entries[0].get("deleted", False)):
            raise PermissionError("DRIVE_NOT_OWNER_PRIVATE")

    def require_folder(self, folder, owner):
        obj = self._file(folder, "id,mimeType,trashed,ownedByMe,driveId,capabilities(canAddChildren)")
        if (obj.get("id") != folder or obj.get("mimeType") != FOLDER_MIME
                or obj.get("trashed") is not False or obj.get("ownedByMe") is not True
                or obj.get("driveId") or obj.get("capabilities", {}).get("canAddChildren") is not True):
            raise PermissionError("DRIVE_FOLDER_UNAVAILABLE")
        self.require_private(folder, owner)

    def reserve(self):
        obj = self._json("GET", API + "/files/generateIds",
                         params={"count": 1, "space": "drive", "type": "files"})
        ids = obj.get("ids")
        if not isinstance(ids, list) or len(ids) != 1:
            raise DriveDeliveryError("DRIVE_ID_UNAVAILABLE")
        return drive_id(ids[0])

    def create_folder(self, file_id, name):
        file_id = drive_id(file_id)
        if not name or not name.isprintable() or len(name.encode()) > 255:
            raise ValueError("INVALID_FOLDER_NAME")
        owner = self.owner()
        try:
            info = self._file(file_id)
        except DriveDeliveryError as exc:
            if str(exc) != "DRIVE_HTTP_404":
                raise
            self._json("POST", API + "/files", expected=(200, 201), params={"fields": "id"},
                       json={"id": file_id, "name": name, "mimeType": FOLDER_MIME})
            info = self._file(file_id)
        if info.get("name") != name:
            raise DriveDeliveryError("DRIVE_FOLDER_IDENTITY_MISMATCH")
        self.require_folder(file_id, owner)
        return {"folder_id": file_id, "verified_private": True}

    def upload(self, file_id, raw, name, folder, owner):
        mime = "application/octet-stream"
        _, headers, _ = self._request("POST", UPLOAD, expected=(200, 201),
            params={"uploadType": "resumable", "fields": "id"},
            headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(len(raw))},
            json={"id": file_id, "name": name, "mimeType": mime, "parents": [folder]})
        location = headers.get("location", "")
        u = urlsplit(location)
        if (u.scheme != "https" or u.netloc != "www.googleapis.com"
                or u.path != "/upload/drive/v3/files" or not u.query or u.fragment):
            raise DriveDeliveryError("DRIVE_SESSION_INVALID")
        self.require_folder(folder, owner)
        self._request("PUT", location, expected=(200, 201), auth=False,
                      headers={"Content-Type": mime, "Content-Length": str(len(raw)),
                               "Content-Range": f"bytes 0-{len(raw)-1}/{len(raw)}"},
                      content=raw)

    def deliver(self, file_id, source, sha256, folder, name):
        file_id, folder = drive_id(file_id), drive_id(folder)
        if not SHA.fullmatch(sha256) or not name or not name.isprintable() or len(name.encode()) > 255:
            raise ValueError("INVALID_FILE_IDENTITY")
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as data:
            info = os.fstat(data.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE:
                raise ValueError("DRIVE_FILE_LIMIT")
            raw = data.read(MAX_FILE + 1)
        if len(raw) != info.st_size or hashlib.sha256(raw).hexdigest() != sha256:
            raise ValueError("DRIVE_SOURCE_DIGEST_MISMATCH")
        owner = self.owner()
        self.require_folder(folder, owner)
        try:
            obj = self._file(file_id)
        except DriveDeliveryError as exc:
            if str(exc) != "DRIVE_HTTP_404":
                raise
            self.upload(file_id, raw, name, folder, owner)
            obj = self._file(file_id)
        if (obj.get("id") != file_id or obj.get("parents") != [folder]
                or obj.get("name") != name or obj.get("trashed") is not False
                or obj.get("ownedByMe") is not True or obj.get("driveId")
                or obj.get("size") != str(len(raw))
                or obj.get("sha256Checksum") not in (None, sha256)):
            raise DriveDeliveryError("DRIVE_FILE_IDENTITY_MISMATCH")
        self.require_private(file_id, owner)
        size = len(raw)
        del raw
        _, _, received = self._request("GET", API + "/files/" + file_id,
                                       params={"alt": "media"}, limit=size)
        if len(received) != size or hashlib.sha256(received).hexdigest() != sha256:
            raise DriveDeliveryError("DRIVE_BYTES_MISMATCH")
        if self._file(file_id) != obj:
            raise DriveDeliveryError("DRIVE_FILE_CHANGED")
        self.require_folder(folder, owner)
        self.require_private(file_id, owner)
        return {"file_id": file_id, "sha256": sha256, "size": size,
                "url": "https://drive.google.com/file/d/" + file_id + "/view",
                "access": "owner_only", "copy_verified": True, "receipt": "unverified"}


def main():
    import argparse
    from pathlib import Path
    from .drive_setup import credential_path

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("reserve")
    folder = commands.add_parser("create-folder")
    folder.add_argument("--file-id", required=True)
    folder.add_argument("--name", required=True)
    deliver = commands.add_parser("deliver", help="Verify an owner-only copy. Recipient receipt is unverified.")
    deliver.add_argument("--file-id", required=True, help="Reuse this reserved ID to reconcile a lost reply")
    deliver.add_argument("--folder", required=True, help="Existing owner-private Drive folder ID")
    deliver.add_argument("--sha256", required=True)
    deliver.add_argument("--name", required=True)
    deliver.add_argument("source", type=Path)
    args = parser.parse_args()
    try:
        client = DrivePublisher(credential_path())
        try:
            if args.action == "reserve":
                result = {"file_id": client.reserve()}
            elif args.action == "create-folder":
                result = client.create_folder(args.file_id, args.name)
            else:
                result = client.deliver(args.file_id, args.source, args.sha256, args.folder, args.name)
            print(json.dumps(result))
        finally:
            client.close()
    except DriveDeliveryError as exc:
        parser.exit(1, str(exc) + "\n")
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError):
        parser.exit(1, "DRIVE_UNAVAILABLE: preserve source and reconcile the reserved file ID.\n")


if __name__ == "__main__":
    main()

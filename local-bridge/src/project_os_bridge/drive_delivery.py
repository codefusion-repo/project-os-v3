"""Native Drive folders, verified copies and optional Job notification evidence."""
import hashlib
import fcntl
import json
import logging
import os
import re
import stat
from urllib.parse import urlsplit
from pathlib import Path

import httpx

from .maintenance import private_bytes, private_dir, read_json, save, unique
from .core import digest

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


def valid_name(value):
    if (not isinstance(value, str) or not value or not value.isprintable()
            or len(value.encode()) > 255):
        raise ValueError("INVALID_NAME")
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

    def check_destination(self, owner, folder):
        """Bind the OAuth user and the exact folder without reserving an ID or uploading."""
        if self.owner() != drive_id(owner):
            raise DriveDeliveryError("DRIVE_ACCOUNT_MISMATCH")
        obj = self._file(folder, "id,mimeType,trashed,capabilities(canAddChildren)")
        if (obj.get("id") != folder or obj.get("mimeType") != FOLDER_MIME
                or obj.get("trashed") is not False):
            raise DriveDeliveryError("DRIVE_FOLDER_UNAVAILABLE")
        capabilities = obj.get("capabilities")
        if not isinstance(capabilities, dict) or capabilities.get("canAddChildren") is not True:
            raise DriveDeliveryError("DRIVE_ADD_UNCONFIRMED")
        return {"owner_match": True, "folder_match": True, "can_add_children": True, "uploaded": False}

    def require_folder(self, folder):
        obj = self._file(folder, "id,name,parents,mimeType,trashed")
        if (obj.get("id") != folder or obj.get("mimeType") != FOLDER_MIME
                or obj.get("trashed") is not False):
            raise DriveDeliveryError("DRIVE_FOLDER_UNAVAILABLE")
        return obj

    def find_folder(self, name, parent="root"):
        """Resolve a unique native child folder; never silently choose duplicates."""
        parent = drive_id(parent)
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        query = (f"'{parent}' in parents and trashed = false and "
                 f"mimeType = '{FOLDER_MIME}' and name = '{escaped}'")
        params = {"q": query, "fields": "nextPageToken,files(id,name)",
                  "pageSize": 100}
        found = []
        while True:
            result = self._json("GET", API + "/files", params=params)
            found.extend(result["files"])
            if len(found) > 1:
                raise DriveDeliveryError("DRIVE_FOLDER_AMBIGUOUS")
            token = result.get("nextPageToken")
            if not token:
                break
            params["pageToken"] = token
        return drive_id(found[0]["id"]) if found else None

    def project_folder(self, project):
        """Optional organization by explicit name, independent of Git/registry."""
        valid_name(project)
        # Serialize native lookup/create across local Jobs and CLI invocations.
        # No persisted mapping: Drive remains the source of truth.
        private_dir(self.credential_path.parent)
        fd = os.open(self.credential_path.with_name("folders.lock"),
                     os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077):
                raise PermissionError("DRIVE_UNSAFE_LOCK")
            fcntl.flock(fd, fcntl.LOCK_EX)
            self._check()
            root = self.find_folder("Project-OS")
            if root is None:
                root = self.create_folder(self.reserve(), "Project-OS")["folder_id"]
            folder = self.find_folder(project, root)
            if folder is None:
                folder = self.create_folder(self.reserve(), project, parent=root)["folder_id"]
            return {"root_id": root, "folder_id": folder,
                    "url": "https://drive.google.com/drive/folders/" + folder}
        finally:
            os.close(fd)

    def reserve(self):
        obj = self._json("GET", API + "/files/generateIds",
                         params={"count": 1, "space": "drive", "type": "files"})
        ids = obj.get("ids")
        if not isinstance(ids, list) or len(ids) != 1:
            raise DriveDeliveryError("DRIVE_ID_UNAVAILABLE")
        return drive_id(ids[0])

    def create_folder(self, file_id, name, *, parent="root"):
        file_id, parent = drive_id(file_id), drive_id(parent)
        valid_name(name)
        try:
            info = self.require_folder(file_id)
        except DriveDeliveryError as exc:
            if str(exc) != "DRIVE_HTTP_404":
                raise
            metadata = {"id": file_id, "name": name, "mimeType": FOLDER_MIME}
            # With drive.file, root metadata may be inaccessible. Omitting
            # parents creates directly in My Drive; explicit children use IDs.
            if parent != "root":
                metadata["parents"] = [parent]
            self._json("POST", API + "/files", expected=(200, 201), params={"fields": "id"},
                       json=metadata)
            info = self.require_folder(file_id)
        if info.get("name") != name:
            raise DriveDeliveryError("DRIVE_FOLDER_IDENTITY_MISMATCH")
        # Resolve root membership through the same native child query used
        # for reuse; never fetch metadata of the root itself.
        if parent == "root":
            matches_parent = self.find_folder(name, parent) == file_id
        else:
            matches_parent = info.get("parents") == [parent]
        if not matches_parent:
            raise DriveDeliveryError("DRIVE_FOLDER_IDENTITY_MISMATCH")
        return {"folder_id": file_id}

    def upload(self, file_id, raw, name, folder):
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
        self._request("PUT", location, expected=(200, 201), auth=False,
                      headers={"Content-Type": mime, "Content-Length": str(len(raw)),
                               "Content-Range": f"bytes 0-{len(raw)-1}/{len(raw)}"},
                      content=raw)

    def verify_existing(self, file_id, folder, name, sha256, size):
        """Explicit read-only integrity check, not a prerequisite to notification."""
        file_id, folder = drive_id(file_id), drive_id(folder)
        valid_name(name)
        if (not isinstance(sha256, str) or not SHA.fullmatch(sha256)
                or type(size) is not int or not 0 < size <= MAX_FILE):
            raise ValueError("INVALID_FILE_IDENTITY")
        obj = self._file(file_id)
        if (obj.get("id") != file_id or obj.get("parents") != [folder]
                or obj.get("name") != name or obj.get("trashed") is not False
                or obj.get("size") != str(size) or obj.get("sha256Checksum") != sha256):
            raise DriveDeliveryError("DRIVE_FILE_IDENTITY_MISMATCH")
        return {"file_id": file_id, "folder": folder,
                "name": name, "size": size, "sha256": sha256}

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
        try:
            obj = self._file(file_id)
        except DriveDeliveryError as exc:
            if str(exc) != "DRIVE_HTTP_404":
                raise
            self.require_folder(folder)
            self.upload(file_id, raw, name, folder)
            obj = self._file(file_id)
        if (obj.get("id") != file_id or obj.get("parents") != [folder]
                or obj.get("name") != name or obj.get("trashed") is not False
                or obj.get("size") != str(len(raw))
                or obj.get("sha256Checksum") not in (None, sha256)):
            raise DriveDeliveryError("DRIVE_FILE_IDENTITY_MISMATCH")
        size = len(raw)
        del raw
        _, _, received = self._request("GET", API + "/files/" + file_id,
                                       params={"alt": "media"}, limit=size)
        if len(received) != size or hashlib.sha256(received).hexdigest() != sha256:
            raise DriveDeliveryError("DRIVE_BYTES_MISMATCH")
        if self._file(file_id) != obj:
            raise DriveDeliveryError("DRIVE_FILE_CHANGED")
        return {"file_id": file_id, "sha256": sha256, "size": size,
                "url": "https://drive.google.com/file/d/" + file_id + "/view",
                "access": "provider_managed", "copy_verified": True, "receipt": "unverified"}


def notification_preferences():
    from . import resend
    try:
        prefs = resend.preferences(resend.session_path())
        return prefs if prefs and prefs["jobs"] else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def delivery_filename(record):
    # Separate folder locators from file evidence; filenames never contain Drive IDs.
    key = record.get("file_id")
    if key is None:
        return "drive-folder-" + hashlib.sha256(drive_id(record["folder"]).encode()).hexdigest() + ".json"
    return "drive-delivery-" + hashlib.sha256(drive_id(key).encode()).hexdigest() + ".json"


def record_delivery(record, prefs):
    """Explicit permission to mail this locator; not a grant of Drive access."""
    if not prefs or not prefs["jobs"]:
        return False
    try:
        path = Path(os.environ["PROJECT_OS_JOB_EVIDENCE"])
        if not re.fullmatch(r"[0-9a-f]{32}", path.name):
            return False
        private_dir(path)
        filename = delivery_filename(record)
        save(path / filename, {**record, "preferences_sha256": digest(prefs)})
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def record_folder(folder, prefs):
    """Record an explicitly requested folder link, without asserting byte integrity."""
    return record_delivery({"folder": drive_id(folder)}, prefs)


def notification_deliveries(root, ident, prefs):
    """Use durable evidence and current consent; Drive decides access when opened."""
    if not re.fullmatch(r"[0-9a-f]{32}", ident):
        return []
    path = root / "logs" / ident
    try:
        private_dir(path)
        records = sorted(path.glob("drive-delivery-*.json"))[:5] + sorted(path.glob("drive-folder-*.json"))[:5]
    except OSError:
        return []
    verified = []
    for file in records:
        try:
            item = read_json(file, 4096)
            if not isinstance(item, dict) or item.get("preferences_sha256") != digest(prefs):
                continue
            drive_id(item["folder"])
            if file.name != delivery_filename(item):
                continue
            if set(item) == {"folder", "preferences_sha256"}:
                verified.append({"folder": item["folder"]})
                continue
            if set(item) not in ({"file_id", "folder", "name", "size", "sha256", "preferences_sha256"},
                                 {"file_id", "folder", "owner", "name", "size", "sha256", "preferences_sha256"}):
                continue
            valid_name(item["name"])
            if (not isinstance(item["sha256"], str) or not SHA.fullmatch(item["sha256"])
                    or type(item["size"]) is not int or not 0 < item["size"] <= MAX_FILE):
                continue
            verified.append({k: item[k] for k in ("file_id", "folder", "name", "size", "sha256")})
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return verified


def main():
    import argparse
    from .drive_setup import credential_path

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("verify", help="Check my permission ID and an existing destination without upload")
    check.add_argument("--owner", required=True)
    check.add_argument("--folder", required=True)
    commands.add_parser("reserve")
    folder = commands.add_parser("create-folder")
    folder.add_argument("--file-id", required=True)
    folder.add_argument("--name", required=True)
    folder.add_argument("--parent", default="root")
    project = commands.add_parser("project-folder", help="Find or create a reusable Project-OS child folder")
    project.add_argument("name")
    deliver = commands.add_parser("deliver", help="Verify transferred bytes; native Drive permissions apply.")
    deliver.add_argument("--file-id", required=True, help="Reuse this reserved ID to reconcile a lost reply")
    deliver.add_argument("--folder", required=True, help="Authorized Drive destination folder ID")
    deliver.add_argument("--sha256", required=True)
    deliver.add_argument("--name", required=True)
    deliver.add_argument("source", type=Path)
    deliver.add_argument("--notify", action="store_true",
                         help="Authorize verified links in this Job's existing notification")
    existing = commands.add_parser("verify-existing", help="Reconcile an existing copy without transfer")
    for option in ("file-id", "folder", "sha256", "name"):
        existing.add_argument("--" + option, required=True)
    existing.add_argument("--size", required=True, type=int)
    existing.add_argument("--notify", action="store_true")
    notice = commands.add_parser("notify-folder", help="Include an authorized folder link without Drive queries")
    notice.add_argument("--folder", required=True)
    args = parser.parse_args()
    prefs = notification_preferences() if getattr(args, "notify", False) or args.action == "notify-folder" else None
    try:
        if args.action == "notify-folder":
            recorded = record_folder(args.folder, prefs)
            if not recorded:
                parser.exit(1, "DRIVE_NOTIFICATION_CONTEXT_UNAVAILABLE\n")
            print(json.dumps({"notification_context": "recorded"}))
            return
        client = DrivePublisher(credential_path())
        try:
            if args.action == "verify":
                result = client.check_destination(args.owner, args.folder)
            elif args.action == "reserve":
                result = {"file_id": client.reserve()}
            elif args.action == "create-folder":
                result = client.create_folder(args.file_id, args.name, parent=args.parent)
            elif args.action == "project-folder":
                result = client.project_folder(args.name)
            elif args.action == "deliver":
                result = client.deliver(args.file_id, args.source, args.sha256, args.folder, args.name)
                if args.notify:
                    record = {"file_id": args.file_id, "folder": args.folder,
                              "name": args.name, "sha256": args.sha256, "size": result["size"]}
                    recorded = record_delivery(record, prefs)
                    result["notification_context"] = "recorded" if recorded else "unavailable"
            else:
                record = client.verify_existing(args.file_id, args.folder, args.name, args.sha256, args.size)
                result = {"file_id": record["file_id"], "size": record["size"], "sha256": record["sha256"],
                          "url": "https://drive.google.com/file/d/" + record["file_id"] + "/view",
                          "access": "provider_managed", "remote_checksum_verified": True, "receipt": "unverified"}
                if args.notify:
                    result["notification_context"] = "recorded" if record_delivery(record, prefs) else "unavailable"
            print(json.dumps(result))
        finally:
            client.close()
    except DriveDeliveryError as exc:
        parser.exit(1, str(exc) + "\n")
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError):
        parser.exit(1, "DRIVE_UNAVAILABLE: preserve source and reconcile the reserved file ID.\n")


if __name__ == "__main__":
    main()

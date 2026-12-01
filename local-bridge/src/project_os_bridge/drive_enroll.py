"""One-time local OAuth enrollment, never a remote MCP handler.

Run from the reviewed installed interpreter as the existing service owner.
The Desktop client JSON is local input; no tokens, codes, or IDs are printed.
"""
import argparse
import base64
import fcntl
import hashlib
import json
import os
import secrets
import stat
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .drive_delivery import API, SCOPE, TOKEN, DrivePublisher, DriveDeliveryError, drive_id
from .github_operational import _private_bytes, _unique_object
from .maintenance import save, sync_dir
from .workos_auth import private_directory, private_file

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
FOLDER_MIME = "application/vnd.google-apps.folder"
FOLDER_NAME = "Project OS QA"
DIRECTORY = "drive-delivery"


def read_json(path):
    return json.loads(_private_bytes(path, 16384), object_pairs_hook=_unique_object)


def desktop_client(path):
    return validate_desktop_client(read_json(path))


def validate_desktop_client(raw):
    installed = raw.get("installed") if isinstance(raw, dict) else None
    if not isinstance(installed, dict):
        raise ValueError("DRIVE_DESKTOP_CLIENT_REQUIRED")
    if (installed.get("token_uri") != TOKEN
            or installed.get("auth_uri") not in (AUTH, "https://accounts.google.com/o/oauth2/auth")):
        raise ValueError("DRIVE_OAUTH_ENDPOINT_INVALID")
    result = {key: installed.get(key) for key in ("client_id", "client_secret")}
    if not all(isinstance(v, str) and 0 < len(v) <= 4096 for v in result.values()):
        raise ValueError("DRIVE_DESKTOP_CLIENT_INVALID")
    return result


class DriveImportError(ValueError):
    """A rejected import before any OAuth or remote Drive effect."""


def secure_import(path, *, home=None):
    """Read the selected Desktop client once, through a verified private chain."""
    home = Path.home() if home is None else Path(home)
    directory = home / ".config/project-os/drive"
    if (not home.is_absolute() or ".." in home.parts or path.parent != directory
            or path.suffix.casefold() != ".json"):
        raise PermissionError("DRIVE_IMPORT_PATH_INVALID")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    chain = []
    fd = None

    def identity(info):
        return info.st_dev, info.st_ino

    def file_stamp(info):
        return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def directory_check(descriptor, location):
        info = os.fstat(descriptor)
        # Root-owned sticky ancestors (e.g. /tmp) protect entries owned by
        # this user; neither the home nor its descendants may be writable
        # by another user.
        owned = location == home or location.is_relative_to(home)
        trusted_sticky = not owned and info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
        if (info.st_uid not in ({os.getuid()} if owned else {0, os.getuid()})
                or (info.st_mode & 0o022 and not trusted_sticky)
                or (location == directory and stat.S_IMODE(info.st_mode) != 0o700)):
            raise PermissionError("DRIVE_IMPORT_DIRECTORY_UNSAFE")
        try:
            os.stat(".git", dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise PermissionError("DRIVE_IMPORT_PATH_INVALID")

    def check_chain():
        for index, (location, descriptor) in enumerate(chain):
            directory_check(descriptor, location)
            if index:
                current = os.stat(location.name, dir_fd=chain[index - 1][1], follow_symlinks=False)
                if not stat.S_ISDIR(current.st_mode) or identity(current) != identity(os.fstat(descriptor)):
                    raise PermissionError("DRIVE_IMPORT_DIRECTORY_CHANGED")

    try:
        location = Path(directory.anchor)
        chain.append((location, os.open(location, flags)))
        directory_check(chain[-1][1], location)
        for component in directory.parts[1:]:
            location = location / component
            child = os.open(component, flags, dir_fd=chain[-1][1])
            chain.append((location, child))
            directory_check(child, location)
        parent = chain[-1][1]
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=parent)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_size > 16384):
            raise PermissionError("DRIVE_IMPORT_FILE_UNSAFE")
        check_chain()
        if file_stamp(os.stat(path.name, dir_fd=parent, follow_symlinks=False)) != file_stamp(info):
            raise PermissionError("DRIVE_IMPORT_FILE_CHANGED")
        os.fchmod(fd, 0o600)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_size > 16384):
            raise PermissionError("DRIVE_IMPORT_FILE_UNSAFE")
        check_chain()
        if file_stamp(os.stat(path.name, dir_fd=parent, follow_symlinks=False)) != file_stamp(info):
            raise PermissionError("DRIVE_IMPORT_FILE_CHANGED")
        with os.fdopen(os.dup(fd), "rb") as stream:
            payload = stream.read(16385)
        check_chain()
        if (len(payload) != info.st_size or file_stamp(os.fstat(fd)) != file_stamp(info)
                or file_stamp(os.stat(path.name, dir_fd=parent, follow_symlinks=False)) != file_stamp(info)):
            raise PermissionError("DRIVE_IMPORT_FILE_CHANGED")
        return validate_desktop_client(json.loads(payload, object_pairs_hook=_unique_object))
    finally:
        if fd is not None:
            os.close(fd)
        for _, descriptor in reversed(chain):
            os.close(descriptor)


def authorization_url(client_id, redirect, state, verifier):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return AUTH + "?" + urlencode({"client_id": client_id, "redirect_uri": redirect,
        "response_type": "code", "scope": SCOPE, "access_type": "offline",
        "prompt": "consent", "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256"})


def callback_code(path, state):
    url = urlsplit(path)
    if url.path != "/callback" or url.netloc or url.scheme or url.fragment or len(path) > 8192:
        return None
    try:
        query = parse_qs(url.query, strict_parsing=True, max_num_fields=12)
    except ValueError:
        return None
    states = query.get("state", [])
    codes = query.get("code", [])
    if (len(states) != 1 or not secrets.compare_digest(states[0], state)
            or len(codes) != 1 or "error" in query or not 0 < len(codes[0]) <= 4096):
        return None
    return codes[0]


def authorize(client):
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            code = callback_code(self.path, state)
            message = b"Authorization received. Return to the terminal." if code else b"Invalid authorization callback."
            self.send_response(200 if code else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            self.wfile.write(message)
            if code:
                received.append(code)

    # Ephemeral loopback only; no LAN binding, tunnel, or OAuth out-of-band flow.
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 1
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        print("Open this one-time Google authorization URL in your local browser:")
        print(authorization_url(client["client_id"], redirect, state, verifier), flush=True)
        deadline = time.monotonic() + 300
        while not received and time.monotonic() < deadline:
            server.handle_request()
        if not received:
            raise DriveDeliveryError("DRIVE_AUTHORIZATION_TIMEOUT")

    with httpx.Client(trust_env=False, follow_redirects=False, timeout=30) as http:
        response = http.post(TOKEN, data={**client, "grant_type": "authorization_code",
            "code": received[0], "code_verifier": verifier, "redirect_uri": redirect})
        if response.status_code != 200:
            raise DriveDeliveryError("DRIVE_AUTHORIZATION_FAILED")
        data = response.json()
    if (not isinstance(data, dict) or data.get("scope") != SCOPE
            or not isinstance(data.get("refresh_token"), str)
            or not 0 < len(data["refresh_token"]) <= 4096):
        raise DriveDeliveryError("DRIVE_REFRESH_CREDENTIAL_MISSING")
    return {**client, "refresh_token": data["refresh_token"], "scope": SCOPE}


def reauthorize(credential, plan, client_path=None, *, imported_client=None):
    """Replace only after the same owner and existing folder are verified."""
    previous = read_json(credential) if os.path.lexists(credential) else None
    if imported_client is not None:
        client = imported_client
    elif client_path is None:
        if previous is None or not previous.get("client_secret"):
            raise ValueError("DRIVE_CLIENT_JSON_REQUIRED")
        client = {key: previous[key] for key in ("client_id", "client_secret")}
    else:
        client = desktop_client(client_path)
    # Existing delivery receipts include the OAuth client in their binding.
    if plan is not None and previous is not None and client["client_id"] != previous["client_id"]:
        raise PermissionError("DRIVE_EXISTING_CLIENT_REQUIRED")
    candidate = authorize(client)
    with tempfile.TemporaryDirectory(dir=credential.parent, prefix=".reauthorize-") as folder:
        staged = Path(folder) / "credentials.json"
        save(staged, candidate)
        if plan is not None:
            publisher = DrivePublisher(staged, plan["folder_id"], plan["owner_permission_id"])
            try:
                user = publisher._json("GET", API + "/about", params={"fields": "user(permissionId)"})
                if user.get("user", {}).get("permissionId") != publisher.owner:
                    raise PermissionError("DRIVE_OWNER_CHANGED")
                try:
                    publisher.require_folder()
                except DriveDeliveryError as exc:
                    if plan["state"] != "RESERVED" or str(exc) != "DRIVE_HTTP_404":
                        raise
            finally:
                publisher.close()
        else:
            publisher = DrivePublisher(staged, "pending", "pending")
            try:
                user = publisher._json("GET", API + "/about", params={"fields": "user(permissionId)"})
                drive_id(user.get("user", {}).get("permissionId"))
            finally:
                publisher.close()
        # The lock covers all owner-local enrollment writers.
        save(credential, candidate)


def disconnect(state):
    """Elimina credenciales OAuth locales sin cambiar el cliente ni la carpeta."""
    directory = state / DIRECTORY
    if not os.path.lexists(directory):
        return False
    private_directory(directory)
    fd = os.open(directory / "enroll.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        private_file(directory / "enroll.lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        credential = directory / "credentials.json"
        if not os.path.lexists(credential):
            return False
        data = read_json(credential)
        if (set(data) != {"client_id", "client_secret", "refresh_token", "scope"}
                or data["scope"] != SCOPE or not isinstance(data["client_id"], str)
                or not data["client_id"]):
            raise ValueError("DRIVE_CREDENTIAL_INVALID")
        if not data["client_secret"] and not data["refresh_token"]:
            return False
        save(credential, {**data, "client_secret": "", "refresh_token": ""})
        return True
    finally:
        os.close(fd)


def enroll(root, client_path=None, *, edit=False, import_client=False):
    if os.getuid() == 0:
        raise PermissionError("DRIVE_UNPRIVILEGED_OWNER_REQUIRED")
    private_directory(root)
    for parent in (root, *root.parents):
        if os.path.lexists(parent / ".git"):
            raise PermissionError("DRIVE_STATE_OUTSIDE_GIT_REQUIRED")
    state = root / "state"
    private_directory(state)
    private_file(root / "oauth.json")
    private_file(state / "jobs.sqlite3")
    private_file(root / "service" / "runtime.json")
    directory = state / DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    private_directory(directory)
    sync_dir(state)
    fd = os.open(directory / "enroll.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        private_file(directory / "enroll.lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        credential = directory / "credentials.json"
        binding = directory / "binding.json"
        plan = None
        if os.path.lexists(binding):
            plan = read_json(binding)
            if (set(plan) != {"folder_id", "owner_permission_id", "state"}
                    or plan["state"] not in {"RESERVED", "READY"}):
                raise ValueError("DRIVE_ENROLLMENT_INVALID")
        if edit or not os.path.lexists(credential) or not read_json(credential).get("refresh_token"):
            if import_client:
                try:
                    imported = secure_import(client_path)
                except (OSError, ValueError, TypeError) as exc:
                    raise DriveImportError("DRIVE_IMPORT_REJECTED") from None
                reauthorize(credential, plan, imported_client=imported)
            else:
                reauthorize(credential, plan, client_path)
        elif client_path is not None:
            raise ValueError("DRIVE_EDIT_REQUIRED")
        if plan is None:
            p = DrivePublisher(credential, "pending", "pending")
            try:
                user = p._json("GET", API + "/about", params={"fields": "user(permissionId)"})
                ids = p._json("GET", API + "/files/generateIds",
                               params={"count": 1, "space": "drive", "type": "files"}).get("ids")
                if not isinstance(ids, list) or len(ids) != 1:
                    raise DriveDeliveryError("DRIVE_ID_UNAVAILABLE")
                plan = {"folder_id": drive_id(ids[0]),
                        "owner_permission_id": drive_id(user.get("user", {}).get("permissionId")),
                        "state": "RESERVED"}
            finally:
                p.close()
            save(binding, plan)
        p = DrivePublisher(credential, plan["folder_id"], plan["owner_permission_id"])
        try:
            user = p._json("GET", API + "/about", params={"fields": "user(permissionId)"})
            if user.get("user", {}).get("permissionId") != p.owner:
                raise PermissionError("DRIVE_OWNER_CHANGED")
            if plan["state"] == "RESERVED":
                # A pre-generated ID makes retry of the same create safe.
                # Do not allocate another ID after an ambiguous create.
                try:
                    p.require_folder()
                except DriveDeliveryError as exc:
                    if str(exc) != "DRIVE_HTTP_404":
                        raise
                    try:
                        p._json("POST", API + "/files", params={"fields": "id"},
                                json={"id": p.folder, "name": FOLDER_NAME, "mimeType": FOLDER_MIME})
                    except DriveDeliveryError as create_error:
                        if str(create_error) != "DRIVE_HTTP_409":
                            raise
                p.require_folder()
                save(binding, {**plan, "state": "READY"})
            else:
                p.require_folder()
        finally:
            p.close()
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--client-json", type=Path)
    parser.add_argument("--edit", action="store_true")
    parser.add_argument("--import-client", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if not sys.stdin.isatty():
        parser.exit(1, "DRIVE_LOCAL_INTERACTIVE_OWNER_REQUIRED\n")
    if args.import_client and args.client_json is None:
        parser.exit(1, "DRIVE_IMPORT_FILE_REQUIRED\n")
    try:
        enroll(args.root, args.client_json, edit=args.edit, import_client=args.import_client)
    except DriveImportError:
        parser.exit(3, "DRIVE_IMPORT_REJECTED; no OAuth attempted\n")
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, httpx.HTTPError, KeyboardInterrupt):
        parser.exit(1, "DRIVE_ENROLLMENT_BLOCKED; preserve local state and retry only the same enrollment\n")
    print("DRIVE_ENROLLMENT_READY; owner-private folder verified; no upload or grant activated.")


if __name__ == "__main__":
    main()

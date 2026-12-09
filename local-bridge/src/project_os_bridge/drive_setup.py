"""Configure and verify the installation owner’s native Google Drive OAuth session."""
import argparse
import base64
from contextlib import contextmanager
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

from .drive_delivery import SCOPE, TOKEN, DrivePublisher, DriveDeliveryError
from .maintenance import private_bytes, unique
from .maintenance import save, sync_dir
from .workos_auth import private_directory, private_file

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"


def read_json(path):
    return json.loads(private_bytes(path, 16384), object_pairs_hook=unique)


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
        return validate_desktop_client(json.loads(payload, object_pairs_hook=unique))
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


def credential_path(home=None):
    return (Path.home() if home is None else Path(home)) / ".config/project-os/drive/session.json"


def verify(credential):
    client = DrivePublisher(credential)
    try:
        client.owner()
    finally:
        client.close()


class DriveSetupBusy(RuntimeError):
    pass


@contextmanager
def setup_lock(path):
    if os.getuid() == 0:
        raise PermissionError("DRIVE_UNPRIVILEGED_OWNER_REQUIRED")
    if any(os.path.lexists(p / ".git") for p in (path.parent, *path.parents)):
        raise PermissionError("DRIVE_STATE_OUTSIDE_GIT_REQUIRED")
    private_directory(path.parent)
    fd = os.open(path.parent / ".setup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        private_file(path.parent / ".setup.lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DriveSetupBusy from None
        yield
    finally:
        os.close(fd)


def configure(path, client_path=None):
    with setup_lock(path):
        if client_path is not None:
            if os.path.lexists(path) and private_file(path).st_size > 16384:
                raise PermissionError("DRIVE_SESSION_TOO_LARGE")
            try:
                client = secure_import(client_path)
            except (OSError, ValueError, TypeError):
                raise DriveImportError("DRIVE_IMPORT_REJECTED") from None
        else:
            previous = read_json(path)
            client = {key: previous[key] for key in ("client_id", "client_secret")}
        candidate = authorize(client)
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            staged = Path(folder) / "session.json"
            save(staged, candidate)
            verify(staged)
            save(path, candidate)


def disconnect(path):
    if not os.path.lexists(path.parent):
        return
    with setup_lock(path):
        if os.path.lexists(path):
            private_file(path)
            path.unlink()
            sync_dir(path.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("configure", "verify", "disconnect", "status"))
    parser.add_argument("--client-json", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    path = credential_path()
    try:
        if args.action in ("status", "verify") and os.path.lexists(path):
            private_directory(path.parent)
            private_file(path)
        if args.action == "status":
            print(json.dumps({"configured": path.is_file()}))
            return
        if args.action == "verify":
            verify(path)
        elif not sys.stdin.isatty() or os.getuid() == 0:
            raise PermissionError("DRIVE_LOCAL_INTERACTIVE_OWNER_REQUIRED")
        elif args.action == "disconnect":
            disconnect(path)
        else:
            configure(path, args.client_json)
    except DriveImportError:
        parser.exit(3, "DRIVE_IMPORT_REJECTED; no OAuth attempted\n")
    except DriveSetupBusy:
        parser.exit(4, "DRIVE_SETUP_BUSY; configure, reconnect or disconnect is in progress.\n")
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, httpx.HTTPError, KeyboardInterrupt):
        parser.exit(1, "DRIVE_SESSION_UNAVAILABLE; verify native OAuth and configured account.\n")
    print("DRIVE_OPERATION_CONFIRMED")


if __name__ == "__main__":
    main()

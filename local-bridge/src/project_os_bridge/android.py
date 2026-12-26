"""Read-only Android QA channel. Only the dispatcher speaks to the ADB server."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
import fcntl
import hashlib
import os
from pathlib import Path
import re
import socket
import stat
import threading


ANDROID_FD = "PROJECT_OS_ANDROID_FD"
POLICY = Path("/etc/luchtar-android-usb")
_PHONE = threading.Lock()


def isolated():
    return os.environ.get("LUCHTAR_ADB_ISOLATION") == "1"


@dataclass(frozen=True)
class Observation:
    status: str
    transport: int | None = field(default=None, repr=False)


def _request(stream, service):
    stream.write(b"%04x" % len(service) + service)
    stream.flush()
    if stream.read(4) != b"OKAY":
        raise OSError


def _query(service):
    with socket.create_connection(("127.0.0.1", 5037), timeout=2) as connection:
        with connection.makefile("rwb") as stream:
            _request(stream, service)
            header = stream.read(4)
            if not re.fullmatch(rb"[0-9a-fA-F]{4}", header):
                raise OSError
            size = int(header, 16)
            data = stream.read(size)
            if len(data) != size:
                raise OSError
            return data


def _foreground(transport, package):
    # tport returns the actual USB transport on this same connection.
    with socket.create_connection(("127.0.0.1", 5037), timeout=2) as connection:
        with connection.makefile("rwb") as stream:
            _request(stream, b"host:tport:usb")
            if stream.read(8) != transport.to_bytes(8, "little"):
                raise ConnectionAbortedError
            _request(stream, b"shell:getprop sys.boot_completed; am get-current-user; "
                     b"dumpsys window | grep -F 'mCurrentFocus='")
            data = stream.read(4097)
            lines = data.splitlines()
            return (len(data) <= 4096 and len(lines) == 3 and lines[:2] == [b"1", b"0"]
                    and b" u0 " + package.encode("ascii") + b"/" in lines[2])


def _select(inventory, usb_id, expected):
    prefix = usb_id.lower().encode("ascii") + b":"
    rows = [line.split() for line in inventory.splitlines() if line.strip()]
    matches = [row for row in rows
               if hashlib.sha256(prefix + row[0].lower()).hexdigest().encode() == expected]
    if not matches:
        return Observation("WAITING_DEVICE"), None
    if len(matches) != 1:
        return Observation("AMBIGUOUS"), None
    row = matches[0]
    if len(row) < 2 or row[1] != b"device":
        state = {b"unauthorized": "RSA_PENDING", b"offline": "OFFLINE"}.get(
            row[1] if len(row) > 1 else None, "UNAVAILABLE")
        return Observation(state), None
    ids = [v for v in row[2:] if v.startswith(b"transport_id:")]
    if (len(ids) != 1 or not re.fullmatch(rb"transport_id:[1-9][0-9]{0,19}", ids[0])
            or sum(other.count(ids[0]) for other in rows) != 1):
        return Observation("AMBIGUOUS"), None
    transport = int(ids[0].split(b":")[1])
    if transport >= 1 << 64:
        return Observation("AMBIGUOUS"), None
    return Observation("READY", transport), row[0]


def _observe(usb_id, package, expected, query, foreground):
    def current():
        return _select(query(b"host:devices-l"), usb_id, expected)

    candidate, serial = current()
    if serial is None:
        return candidate
    if query(b"host-usb:get-serialno") != serial:
        return Observation("UNSTABLE")
    ready = foreground(candidate.transport, package)
    if current() != (candidate, serial):
        return Observation("UNSTABLE")
    return candidate if ready else Observation("APP_NOT_READY")


def observe(usb_id, package, *, policy, query=_query, foreground=_foreground):
    expected = policy()
    if expected is None:
        return Observation("INACTIVE")
    try:
        result = _observe(usb_id, package, expected, query, foreground)
    except ConnectionAbortedError:
        result = Observation("UNSTABLE")
    except TimeoutError:
        result = Observation("TIMEOUT")
    except OSError:
        result = Observation("ADB_UNAVAILABLE")
    return result if policy() == expected else Observation("INACTIVE")


def _registered(file):
    info = os.fstat(file.fileno())
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o640
            or info.st_uid != 0 or info.st_gid != os.getgid() or info.st_nlink != 1
            or not os.path.samestat(info, POLICY.lstat())):
        return None
    data = os.pread(file.fileno(), 66, 0)
    return data[:-1] if re.fullmatch(rb"[0-9a-f]{64}\n", data) else None


def _serve(channel, target, policy):
    generation = 0
    previous = None
    try:
        while channel.recv(2) == b"?":
            state = observe(**target, policy=policy)
            if state.transport is not None and previous != state.transport:
                generation += 1
            previous = state.transport
            channel.sendall(f"{state.status} {generation}".encode("ascii"))
            if state.status == "INACTIVE":
                break
        channel.shutdown(socket.SHUT_WR)
    except OSError:
        return


@contextmanager
def attach_android(target, active):
    if not isolated() or not _PHONE.acquire(blocking=False):
        raise OSError(errno.EBUSY, "Android unavailable")
    try:
        with POLICY.open("rb") as file:
            # Exclude usb-session and any grant still restoring its node.
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.lockf(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            expected = _registered(file)
            if expected is None:
                raise OSError(errno.EACCES, "Registration unavailable")

            def policy():
                return expected if active() and _registered(file) == expected else None

            bridge, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with bridge, client:
                thread = threading.Thread(target=_serve, args=(bridge, target, policy), daemon=True)
                thread.start()
                try:
                    yield client
                finally:
                    bridge.shutdown(socket.SHUT_RDWR)
                    thread.join()
    finally:
        _PHONE.release()

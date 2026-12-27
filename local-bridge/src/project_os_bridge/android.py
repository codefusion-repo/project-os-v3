"""Protected Android QA channel. Only the dispatcher speaks to the ADB server."""
from contextlib import contextmanager, suppress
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
import time

from .android_input import guarded_input, integrity_check


ANDROID_FD = "PROJECT_OS_ANDROID_FD"
POLICY = Path("/etc/luchtar-android-usb")
_ANDROID = threading.Lock()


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


def _shell(transport, command, emulator=None, *, allowed=lambda: True):
    service = b"host:tport:serial:" + emulator.encode("ascii") if emulator else b"host:tport:usb"
    with socket.create_connection(("127.0.0.1", 5037), timeout=2) as connection:
        with connection.makefile("rwb") as stream:
            _request(stream, service)
            if stream.read(8) != transport.to_bytes(8, "little"):
                raise ConnectionAbortedError
            if not allowed():
                raise PermissionError
            _request(stream, b"shell:" + command)
            data = stream.read(4097)
            if len(data) > 4096:
                raise OSError
            return data.strip()


def _foreground(transport, package, emulator=None):
    lines = _shell(transport, b"getprop sys.boot_completed; am get-current-user; "
                   b"dumpsys window | grep -F 'mCurrentFocus='", emulator).splitlines()
    return (len(lines) == 3 and lines[:2] == [b"1", b"0"]
            and b" u0 " + package.encode("ascii") + b"/" in lines[2])


def _select(inventory, usb_id, expected, emulator=None):
    rows = [line.split() for line in inventory.splitlines() if line.strip()]
    if emulator:
        matches = [row for row in rows if row[0] == emulator.encode("ascii")]
    else:
        prefix = usb_id.lower().encode("ascii") + b":"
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


def _observe(usb_id, package, expected, query, foreground, emulator):
    def current():
        return _select(query(b"host:devices-l"), usb_id, expected, emulator)

    candidate, serial = current()
    if serial is None:
        return candidate
    if emulator:
        identity = _shell(candidate.transport, b"getprop ro.boot.qemu.avd_name; "
                          b"cat /proc/sys/kernel/random/boot_id", emulator)
        if len(identity.splitlines()) != 2 or hashlib.sha256(identity).hexdigest() != expected:
            return Observation("UNSTABLE")
        ready = foreground(candidate.transport, package, emulator)
    else:
        if query(b"host-usb:get-serialno") != serial:
            return Observation("UNSTABLE")
        ready = foreground(candidate.transport, package)
    if current() != (candidate, serial):
        return Observation("UNSTABLE")
    return candidate if ready else Observation("APP_NOT_READY")


def observe(usb_id=None, package=None, *, policy, query=_query, foreground=_foreground, emulator=None):
    expected = policy()
    if expected is None:
        return Observation("INACTIVE")
    try:
        result = _observe(usb_id, package, expected, query, foreground, emulator)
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


def _dispatch(packet, state, generation, target, policy, grant):
    # Only an approved name can cross the channel. Never retry a possibly sent input.
    request = re.fullmatch(rb"!(\d{1,12}) (\d{1,20}) ([\w.-]{1,48})", packet)
    if not request or grant is None or state.transport is None or int(request[1]) != generation:
        return "DENIED"
    digest, commands = grant
    key = request[3].decode("ascii")
    deadline = int(request[2])

    def allowed():
        return policy() is not None and time.monotonic_ns() < deadline

    if key not in commands or deadline > time.monotonic_ns() + 30_000_000_000 or not allowed():
        return "DENIED"
    package = target["package"]
    emulator = target.get("emulator")
    actual = _shell(state.transport, integrity_check(package), emulator).split()
    if not actual or actual[0] != digest.encode("ascii"):
        return "DENIED"
    command = guarded_input(package, commands.pop(key))
    response = _shell(state.transport, command, emulator, allowed=allowed)
    return "SENT" if response == b"SENT" else "UNCONFIRMED"


def _serve(channel, target, policy, grant):
    generation = 0
    previous = None
    try:
        while packet := channel.recv(128):
            state = observe(**target, policy=policy)
            changed = previous != state.transport
            if state.transport is not None and changed:
                generation += 1
            previous = state.transport
            status = state.status
            if packet != b"?":
                status = "DENIED" if changed else _dispatch(packet, state, generation, target, policy, grant)
            channel.sendall(f"{status} {generation}".encode("ascii"))
            if state.status == "INACTIVE" or status == "UNCONFIRMED":
                break
    except OSError:
        return
    finally:
        with suppress(OSError):
            channel.shutdown(socket.SHUT_RDWR)


@contextmanager
def _registration(instance):
    if instance:
        yield lambda: instance
        return
    with POLICY.open("rb") as file:
        # Exclude usb-session and any grant still restoring its node.
        fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.lockf(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        expected = _registered(file)
        if expected is None:
            raise OSError(errno.EACCES, "Registration unavailable")
        yield lambda: expected if _registered(file) == expected else None


@contextmanager
def attach_android(target, active, grant=None):
    target = dict(target)
    instance = target.pop("instance", None)
    if bool(target.get("emulator")) != bool(instance) or bool(instance) == bool(target.get("usb_id")):
        raise OSError(errno.EINVAL, "Invalid Android destination")
    if not isolated() or not _ANDROID.acquire(blocking=False):
        raise OSError(errno.EBUSY, "Android unavailable")
    try:
        with _registration(instance) as registered:
            def policy():
                return registered() if active() else None

            bridge, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with bridge, client:
                args = bridge, target, policy, grant
                thread = threading.Thread(target=_serve, args=args, daemon=True)
                thread.start()
                try:
                    yield client
                finally:
                    with suppress(OSError):
                        bridge.shutdown(socket.SHUT_RDWR)
                    thread.join()
    finally:
        _ANDROID.release()

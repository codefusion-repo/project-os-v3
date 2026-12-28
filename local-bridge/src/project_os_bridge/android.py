"""Protected Android QA channel. Only the dispatcher speaks to the ADB server."""
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
import errno
import fcntl
import hashlib
import os
import re
import shlex
import socket
import struct
import threading
import time

from .android_input import guarded_input, integrity_check, unlocked
from .android_usb import POLICY, read_hint, registered
from .process_owner import network_ruleset
from .visual import MAX_IMAGE, PNG


ANDROID_FD = "PROJECT_OS_ANDROID_FD"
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


@contextmanager
def _transport(transport, emulator, allowed, *, timeout=2):
    service = b"host:tport:serial:" + emulator.encode("ascii") if emulator else b"host:tport:usb"
    with socket.create_connection(("127.0.0.1", 5037), timeout=timeout) as connection:
        with connection.makefile("rwb") as stream:
            _request(stream, service)
            if stream.read(8) != transport.to_bytes(8, "little"):
                raise ConnectionAbortedError
            if not allowed():
                raise PermissionError
            yield stream


def _shell(transport, command, emulator=None, *, allowed=lambda: True, timeout=2):
    with _transport(transport, emulator, allowed, timeout=timeout) as stream:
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
        if _emulator_boot(candidate.transport, emulator) != expected:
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
    return registered(file, POLICY)


def _emulator_boot(transport, emulator):
    data = _shell(transport, b"getprop ro.boot.qemu.avd_name; cat /proc/sys/kernel/random/boot_id", emulator)
    if not re.fullmatch(rb"[^\r\n]+\r?\n[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", data):
        raise ConnectionAbortedError
    return hashlib.sha256(data).hexdigest()


def _emulator_candidate(selection):
    inventory = _query(b"host:devices-l")
    name = selection
    if selection == "auto":
        names = [row[0] for row in map(bytes.split, inventory.splitlines())
                 if row and re.fullmatch(rb"emulator-[0-9]{4,5}", row[0])]
        if len(names) != 1:
            raise ValueError("ANDROID_EMULATOR_NOT_UNIQUE")
        name = names[0].decode("ascii")
    candidate, serial = _select(inventory, None, None, name)
    if serial is None:
        raise ValueError("ANDROID_" + candidate.status)
    return name, candidate


def pin_target(target):
    """Resolve once at admission. Never switch between USB and emulator."""
    emulator = target.get("emulator")
    usb = target.get("usb_id")
    if bool(emulator) == bool(usb) or (usb and "instance" in target):
        raise ValueError("ANDROID_SELECT_ONE_TARGET")
    if usb:
        with _registration(None) as policy:
            expected = policy()
            if expected is None:
                raise PermissionError
            if usb == "auto":
                usb = read_hint(expected)
                if usb is None:
                    raise ValueError("ANDROID_USB_INVENTORY_PENDING")
            return dict(target, usb_id=usb, registration=expected.decode("ascii"))

    if emulator != "auto" and "instance" in target:
        return target
    name, candidate = _emulator_candidate(emulator)
    instance = _emulator_boot(candidate.transport, name)
    if (target.get("instance", instance) != instance
            or _emulator_candidate(emulator) != (name, candidate)):
        raise ValueError("ANDROID_UNSTABLE")
    return dict(target, emulator=name, instance=instance)


def _verified(state, target, grant, *, screen=False):
    package = target["package"]
    check = integrity_check(package)
    if screen:
        check = unlocked(package) + b" && " + check
    result = _shell(state.transport, check, target.get("emulator")).split()
    return bool(result and result[0] == grant.digest.encode("ascii"))


_FRAME = struct.Struct("!iqi")  # App render number, encoding duration (ns), PNG length.


def _read_frame(stream, previous):
    header = stream.read(_FRAME.size)
    if len(header) != _FRAME.size:
        raise OSError
    number, elapsed, size = _FRAME.unpack(header)
    if number <= previous or not 0 <= elapsed <= 300_000_000 or not 0 < size <= MAX_IMAGE:
        raise OSError
    data = stream.read(size)
    if len(data) != size or not data.startswith(PNG):
        raise OSError
    return number, data


def _frame(state, target, policy, grant, previous):
    """One app-only frame. The producer drops its backlog on each connection."""
    if not _verified(state, target, grant, screen=True):
        raise OSError
    with _transport(state.transport, target.get("emulator"), lambda: policy() is not None) as stream:
        _request(stream, b"localabstract:lab" + grant.frame_channel.encode("ascii"))
        # A render could already have started when the app accepted the connection.
        number, _ = _read_frame(stream, previous)
        number, png = _read_frame(stream, number)
    if (observe(**target, policy=policy) != state or not _verified(state, target, grant, screen=True)
            or policy() is None):
        raise OSError
    return number, png


def _dispatch(packet, state, generation, target, policy, grant):
    # Only an approved name can cross the channel. Never retry a possibly sent input.
    request = re.fullmatch(rb"!(\d{1,12}) (\d{1,20}) ([\w.-]{1,48})", packet)
    if not request or grant is None or state.transport is None or int(request[1]) != generation:
        return "DENIED"
    commands = grant.commands
    key = request[3].decode("ascii")
    deadline = int(request[2])

    def allowed():
        return policy() is not None and time.monotonic_ns() < deadline

    if key not in commands or deadline > time.monotonic_ns() + 30_000_000_000 or not allowed():
        return "DENIED"
    package = target["package"]
    emulator = target.get("emulator")
    if not _verified(state, target, grant):
        return "DENIED"
    # Sample the device clock first. Charging the round trip against the
    # remaining budget makes the bound conservative across the two clocks.
    uptime = _shell(state.transport, b"cat /proc/uptime", emulator, allowed=allowed)
    stamp = re.fullmatch(rb"([0-9]{1,10})\.([0-9]{2}) [0-9]+\.[0-9]{2}", uptime)
    budget = (deadline - time.monotonic_ns()) // 10_000_000
    if not stamp or budget <= 0:
        return "DENIED"
    until = int(stamp[1]) * 100 + int(stamp[2]) + budget
    command = guarded_input(package, commands.pop(key), until)
    response = _shell(state.transport, command, emulator, allowed=allowed)
    return "SENT" if response == b"SENT" and policy() is not None else "UNCONFIRMED"


def _serve(channel, target, policy, grant):
    generation = 0
    previous = None
    last_frame = 0
    try:
        while packet := channel.recv(129):
            state = observe(**target, policy=policy)
            changed = previous != state.transport
            if state.transport is not None and changed:
                generation += 1
            previous = state.transport
            status = state.status
            if packet.startswith(b"@"):
                if (changed or state.transport is None or not grant or not grant.frame_channel
                        or packet != f"@{generation}".encode("ascii")):
                    return
                last_frame, png = _frame(state, target, policy, grant, last_frame)
                channel.sendall(png)
                continue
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


class AndroidUnconfirmed(OSError):
    """The owner must reconcile the package before using the target again."""


def _install(state, emulator, grant, allowed):
    # Use the already selected transport. A native adb client could start or
    # replace the shared server. -R rejects races with another installation.
    with grant.apk.path.open("rb") as apk:
        if hashlib.file_digest(apk, "sha256").hexdigest() != grant.digest:
            raise PermissionError
        size = os.fstat(apk.fileno()).st_size
        apk.seek(0)
        with _transport(state.transport, emulator, allowed, timeout=60) as stream:
            try:
                _request(stream, b"exec:cmd package install -R --user 0 -S %d" % size)
                while block := apk.read(1024 * 1024):
                    if not allowed():
                        raise PermissionError
                    stream.write(block)
                stream.flush()
                reply = stream.read(4097).strip()
            except OSError as exc:
                raise AndroidUnconfirmed from exc
    if reply.startswith(b"Failure"):
        raise PermissionError(errno.EACCES, "Installation rejected")
    if reply != b"Success":
        raise AndroidUnconfirmed


@contextmanager
def _prepared(target, grant, registered, policy):
    if not grant or grant.apk is None:
        yield
        return
    package = target["package"].encode("ascii")
    emulator = target.get("emulator")

    def selected(check):
        return observe(**target, policy=check, foreground=lambda *_: True)

    state = selected(policy)
    if state.status != "READY":
        raise PermissionError(errno.ENODEV, "Target unavailable")

    def allowed():
        return policy() is not None

    def run(command, *, cleanup=False):
        check = registered if cleanup else policy
        return _shell(state.transport, command, emulator, allowed=lambda: check() is not None, timeout=30)

    def absent(*, cleanup=False):
        return run(b"pm list packages -u " + package + b" && echo END", cleanup=cleanup) == b"END"

    if (run(b"test \"$(getprop sys.boot_completed)\" = 1 && " + unlocked() + b" && echo OK") != b"OK"
            or not absent() or selected(policy) != state):
        raise PermissionError(errno.EACCES, "A clean, unlocked Android target is required")
    _install(state, emulator, grant, allowed)
    try:
        if selected(policy) != state or not _verified(state, target, grant):
            raise PermissionError(errno.EACCES, "Installed APK mismatch")
        component = shlex.quote(target["package"] + "/" + grant.apk.activity)
        start = b"am start -W --user 0 -n " + component.encode("ascii")
        if grant.frame_channel:
            start += b" --es channel lab" + grant.frame_channel.encode("ascii")
        if (b"Status: ok" not in run(start).splitlines() or observe(**target, policy=policy) != state
                or not _verified(state, target, grant, screen=True)):
            raise PermissionError(errno.EIO, "QA application not ready")
        yield
    finally:
        # Cancellation ends input immediately. Only rollback of our own exact
        # bytes is allowed, and only while the original registration still holds.
        try:
            if (selected(registered) != state or not _verified(state, target, grant)
                    or run(b"pm uninstall --user 0 " + package, cleanup=True) != b"Success"
                    or not absent(cleanup=True)):
                raise AndroidUnconfirmed
        except OSError as exc:
            raise AndroidUnconfirmed from exc


@contextmanager
def attach_android(target, active, grant=None):
    target = dict(target)
    instance = target.pop("instance", None)
    fingerprint = target.pop("registration", None)
    if bool(target.get("emulator")) != bool(instance) or bool(instance) == bool(target.get("usb_id")):
        raise OSError(errno.EINVAL, "Invalid Android destination")
    # Check support before opening a device or installing an APK. The owner
    # applies its own deny-all TCP rule before executing the scenario.
    os.close(network_ruleset())
    if not _ANDROID.acquire(blocking=False):
        raise OSError(errno.EBUSY, "Android unavailable")
    try:
        with _registration(instance) as registered:
            if fingerprint is not None and registered() != fingerprint.encode("ascii"):
                raise PermissionError(errno.EACCES, "Android registration changed")

            def policy():
                return registered() if active() else None

            bridge, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with bridge, client, _prepared(target, grant, registered, policy):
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

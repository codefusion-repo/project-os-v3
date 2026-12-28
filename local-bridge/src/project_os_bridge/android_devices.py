"""Read the running ADB server without starting a client or changing a transport."""
from dataclasses import dataclass, field
import hashlib
import re
import socket


@dataclass(frozen=True)
class Observation:
    status: str
    transport: int | None = field(default=None, repr=False)


def request(stream, service):
    stream.write(b"%04x" % len(service) + service)
    stream.flush()
    if stream.read(4) != b"OKAY":
        raise OSError


def query(service):
    with socket.create_connection(("127.0.0.1", 5037), timeout=2) as connection:
        with connection.makefile("rwb") as stream:
            request(stream, service)
            header = stream.read(4)
            if not re.fullmatch(rb"[0-9a-fA-F]{4}", header):
                raise OSError
            size = int(header, 16)
            data = stream.read(size)
            if len(data) != size:
                raise OSError
            return data


def select_transport(inventory, usb_id, expected, emulator=None):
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


def emulators(inventory):
    names = {fields[0] for fields in map(bytes.split, inventory.splitlines())
             if fields and re.fullmatch(rb"emulator-[0-9]{4,5}", fields[0])}
    return {name.decode("ascii"): select_transport(inventory, None, None, name.decode("ascii"))[0]
            for name in sorted(names)}


def phone(inventory, enrollment, pair, *, verify=False):
    if not pair:
        return "PENDING"
    state, serial = select_transport(inventory, pair, enrollment)
    if verify and serial is not None:
        if query(b"host-usb:get-serialno") != serial:
            return "AMBIGUOUS"
        if select_transport(query(b"host:devices-l"), pair, enrollment) != (state, serial):
            return "UNSTABLE"
    return state.status

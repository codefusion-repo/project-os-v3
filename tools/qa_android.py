"""Observe the registered USB target on an existing loopback ADB server."""
import argparse
from dataclasses import dataclass, field
import hashlib
import re
import socket
import subprocess
import time


@dataclass(frozen=True)
class Observation:
    status: str
    transport: int | None = field(default=None, repr=False)


def reservation():
    result = subprocess.run(
        ["/usr/local/sbin/luchtar", "usb-state"], stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=2, check=True,
    )
    value = result.stdout.strip()
    return value if re.fullmatch(rb"[0-9a-f]{64}", value) else None


def _query(service):
    # Do not spawn an adb client. It could start or replace the shared server.
    with socket.create_connection(("127.0.0.1", 5037), timeout=2) as connection:
        connection.sendall(b"%04x" % len(service) + service)
        with connection.makefile("rb") as stream:
            if stream.read(4) != b"OKAY":
                raise OSError
            header = stream.read(4)
            if not re.fullmatch(rb"[0-9a-fA-F]{4}", header):
                raise OSError
            size = int(header, 16)
            data = stream.read(size)
            if len(data) != size:
                raise OSError
            return data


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
    return Observation("USB_ADB_OBSERVED", int(ids[0].split(b":")[1])), row[0]


def _observe(usb_id, expected, query):
    def current():
        return _select(query(b"host:devices-l"), usb_id, expected)

    candidate, serial = current()
    if serial is None:
        return candidate
    # The unique USB transport must agree with the inventory on both sides.
    if query(b"host-usb:get-serialno") != serial or current() != (candidate, serial):
        return Observation("UNSTABLE")
    return candidate


def observe(usb_id, wait=0, *, policy=reservation, query=_query):
    """Return an observation, never an authorization or an input handle."""
    if not re.fullmatch(r"[a-fA-F0-9]{4}:[a-fA-F0-9]{4}", usb_id) or not 0 <= wait <= 60:
        raise ValueError("Invalid USB selection or wait")
    deadline = time.monotonic() + wait
    try:
        expected = policy()
        if expected is None:
            return Observation("INACTIVE")
        while True:
            try:
                result = _observe(usb_id, expected, query)
            except TimeoutError:
                result = Observation("TIMEOUT")
            except OSError:
                result = Observation("ADB_UNAVAILABLE")
            if policy() != expected:
                return Observation("INACTIVE")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or result.status not in {"WAITING_DEVICE", "OFFLINE", "ADB_UNAVAILABLE"}:
                return result
            time.sleep(min(1, remaining))
            if policy() != expected:
                return Observation("INACTIVE")
    except (OSError, subprocess.SubprocessError):
        return Observation("POLICY_UNAVAILABLE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--usb-id", required=True)
    parser.add_argument("--wait", type=int, default=0)
    args = parser.parse_args()
    try:
        observation = observe(args.usb_id, args.wait)
    except ValueError:
        parser.error("Expected VID:PID and 0..60 seconds")
    print(observation.status)
    raise SystemExit(0 if observation.transport is not None else 1)

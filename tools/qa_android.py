"""Use only the status, app frames and gestures granted to this Android QA Job."""
import argparse
from contextlib import suppress
import json
import os
import re
import select
import socket
import time


def _request(packet, size):
    fd = os.environ.get("PROJECT_OS_ANDROID_FD")
    if fd is None:
        return b""
    with socket.socket(fileno=os.dup(int(fd))) as channel:
        channel.settimeout(10)
        try:
            channel.sendall(packet)
            return channel.recv(size)
        except OSError:
            with suppress(OSError):
                channel.shutdown(socket.SHUT_RDWR)
            return b""


def _exchange(packet):
    reply = _request(packet, 64)
    if not reply:
        return "INACTIVE", 0
    status, generation = reply.decode("ascii").split()
    return status, int(generation)


def frame(generation):
    """Use as an observation in Session.run. No fallback to the device screen."""
    from project_os_bridge.qa_actions import Observation
    from project_os_bridge.visual import MAX_IMAGE, PNG

    started = time.monotonic_ns()
    data = _request(f"@{generation}".encode("ascii"), MAX_IMAGE + 1)
    if not data.startswith(PNG) or len(data) > MAX_IMAGE:
        if re.fullmatch(rb"ANDROID_[A-Z0-9_]{1,64}", data):
            raise RuntimeError(data.decode("ascii"))
        raise RuntimeError("ANDROID_FRAME_UNAVAILABLE")
    return Observation(started, data)


def current(wait=0):
    if not 0 <= wait <= 60:
        raise ValueError("Invalid wait")
    deadline = time.monotonic() + wait
    while True:
        status, generation = _exchange(b"?")
        remaining = deadline - time.monotonic()
        if remaining <= 0 or status not in {"WAITING_DEVICE", "OFFLINE", "ADB_UNAVAILABLE", "UNSTABLE", "TIMEOUT"}:
            return status, generation
        time.sleep(min(1, remaining))


def action(generation, select):
    """Use as the perform argument of Session.run. Only the observed effect confirms success."""
    from project_os_bridge.qa_actions import TimedAction

    def send(frame, deadline):
        packet = f"!{generation} {deadline} {select(frame)}".encode("ascii")
        if _exchange(packet) != ("SENT", generation):
            raise RuntimeError("ANDROID_INPUT_UNCONFIRMED")

    return TimedAction(send)


class LiveFrame:
    """One-use reference and row-major, big-endian RGB565 samples for a local policy."""

    def __init__(self, packet):
        header, _, pixels = packet.partition(b"\n")
        if re.fullmatch(rb"(ANDROID|VISUAL)_[A-Z0-9_]{1,48}", header):
            raise RuntimeError(header.decode("ascii"))
        if not re.fullmatch(rb"[1-9]\d{0,28} [1-9]\d{0,2} [1-9]\d{0,2}", header):
            raise RuntimeError("ANDROID_LIVE_CLOSED")
        self.number, self.width, self.height = map(int, header.split())
        if len(pixels) != self.width * self.height * 2:
            raise RuntimeError("ANDROID_INVALID_SAMPLE")
        self.pixels = pixels

    def tap(self, name):
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", name):
            raise ValueError("ANDROID_INVALID_ACTION")
        return self._send(name)

    def gesture(self, x, y, *, end=None, duration_ms=300):
        """Tap or drag inside this frame. Coordinates are normalized to 0..1000."""
        coords = (x, y) if end is None else (x, y, *end)
        if len(coords) != (2 if end is None else 4) or any(type(v) is not int or not 0 <= v <= 1000 for v in coords):
            raise ValueError("ANDROID_COORDINATES")
        if end is not None:
            if type(duration_ms) is not int or not 50 <= duration_ms <= 1000:
                raise ValueError("ANDROID_DURATION")
            coords += (duration_ms,)
        return self._send(" ".join(map(str, coords)))

    def _send(self, action):
        if not self.number:
            raise ValueError("ANDROID_INVALID_ACTION")
        number, self.number = self.number, None
        try:
            return LiveFrame(_request(f"!{number} {action}".encode("ascii"), 131200))
        except RuntimeError as exc:
            if str(exc) in ("VISUAL_STALE_FRAME", "ANDROID_INPUT_DENIED"):
                raise
            raise RuntimeError("ANDROID_INPUT_UNCONFIRMED") from exc


def live_frame():
    """Request a fresh window sample. Never retry an uncertain tap."""
    return LiveFrame(_request(b"@", 131200))


def describe():
    """Installed-window sessions only. The dispatcher strips paths, hashes and device IDs."""
    reply = _request(b"#", 2048)
    if re.fullmatch(rb"ANDROID_[A-Z0-9_]{1,64}", reply):
        raise RuntimeError(reply.decode("ascii"))
    if not reply.startswith(b"{"):
        raise RuntimeError("ANDROID_WINDOW_SESSION_REQUIRED")
    return json.loads(reply)


def installed(seconds=0):
    """Hold the Job open for visual_exchange. This process cannot issue ADB operations."""
    if not 0 <= seconds <= 600:
        raise ValueError("ANDROID_SESSION_DURATION")
    try:
        info = describe()
    except RuntimeError as exc:
        print(str(exc), flush=True)
        return 1
    print(json.dumps({"status": "READY", **info}), flush=True)
    if seconds:
        fd = int(os.environ["PROJECT_OS_ANDROID_FD"])
        if select.select([fd], [], [], seconds)[0]:
            print("ANDROID_SESSION_ENDED", flush=True)
            return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait", type=int, default=30)
    parser.add_argument("--installed", action="store_true")
    parser.add_argument("--serve", type=int, default=0)
    args = parser.parse_args()
    if args.installed or args.serve:
        raise SystemExit(installed(args.serve))
    status, _ = current(args.wait)
    print(status)
    raise SystemExit(0 if status == "READY" else 1)

"""Use only the status, app frames and named inputs granted to this Android QA Job."""
import argparse
from contextlib import suppress
import os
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait", type=int, default=30)
    args = parser.parse_args()
    status, _ = current(args.wait)
    print(status)
    raise SystemExit(0 if status == "READY" else 1)

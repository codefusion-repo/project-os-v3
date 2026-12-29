"""Read device status and authorized app frames for assisted Android QA."""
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
    """Read the authorized app only. No fallback to the device screen."""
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


def describe():
    """Installed-window sessions only. The dispatcher strips paths, hashes and device IDs."""
    reply = _request(b"#", 2048)
    if re.fullmatch(rb"ANDROID_[A-Z0-9_]{1,64}", reply):
        raise RuntimeError(reply.decode("ascii"))
    if not reply.startswith(b"{"):
        raise RuntimeError("ANDROID_WINDOW_SESSION_REQUIRED")
    return json.loads(reply)


def helper_result():
    """The dispatcher owns setup. The client can only read its result."""
    with socket.socket(fileno=os.dup(int(os.environ["PROJECT_OS_ANDROID_FD"]))) as channel:
        channel.settimeout(10)
        result = channel.recv(64)
    if not re.fullmatch(rb"HELPER_[A-Z_]+", result):
        return 1
    print(result.decode("ascii"))
    return 0 if result in (b"HELPER_PRESENT", b"HELPER_INSTALLED") else 1


def record():
    """The Bridge controls the duration, device and private evidence location."""
    fd = os.environ.get("PROJECT_OS_ANDROID_FD")
    if fd is None:
        print("ANDROID_RECORD_SESSION_REQUIRED")
        return 1
    with socket.socket(fileno=os.dup(int(fd))) as channel:
        channel.settimeout(180)
        channel.sendall(b"record")
        while packet := channel.recv(2048):
            print(packet.decode("ascii"), flush=True)
            if packet.startswith((b"COMPLETE ", b"PARTIAL ")):
                return 0
            if packet not in (b"CONSENT", b"RECORDING"):
                return 1
    print("ANDROID_RECORD_INTERRUPTED")
    return 1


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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--installed", action="store_true")
    mode.add_argument("--record", action="store_true")
    mode.add_argument("--helper-result", action="store_true")
    parser.add_argument("--serve", type=int, default=0)
    args = parser.parse_args()
    if args.helper_result:
        raise SystemExit(helper_result())
    if args.record:
        if args.serve:
            parser.error("--record uses the duration authorized by the Job")
        raise SystemExit(record())
    if args.installed or args.serve:
        raise SystemExit(installed(args.serve))
    status, _ = current(args.wait)
    print(status)
    raise SystemExit(0 if status == "READY" else 1)

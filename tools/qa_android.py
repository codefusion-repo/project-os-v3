"""Request only this Job's QA status. A new generation requires a fresh binding."""
import argparse
from contextlib import suppress
import os
import socket
import time


def current(wait=0):
    if not 0 <= wait <= 60:
        raise ValueError("Invalid wait")
    fd = os.environ.get("PROJECT_OS_ANDROID_FD")
    if fd is None:
        return "INACTIVE", 0
    deadline = time.monotonic() + wait
    with socket.socket(fileno=os.dup(int(fd))) as channel:
        channel.settimeout(10)
        while True:
            try:
                channel.sendall(b"?")
                reply = channel.recv(64)
            except OSError:
                with suppress(OSError):
                    channel.shutdown(socket.SHUT_RDWR)
                return "INACTIVE", 0
            if not reply:
                return "INACTIVE", 0
            status, generation = reply.decode("ascii").split()
            remaining = deadline - time.monotonic()
            if remaining <= 0 or status not in {"WAITING_DEVICE", "OFFLINE", "ADB_UNAVAILABLE", "UNSTABLE"}:
                return status, int(generation)
            time.sleep(min(1, remaining))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait", type=int, default=30)
    args = parser.parse_args()
    status, _ = current(args.wait)
    print(status)
    raise SystemExit(0 if status == "READY" else 1)

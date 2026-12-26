"""Demand-driven frames and single-use gestures on a private Job socket."""
import base64
from contextlib import contextmanager
import json
import os
import secrets
import socket
import threading
import time

VISUAL_FD = "PROJECT_OS_VISUAL_FD"
MAX_IMAGE = 128 * 1024
PNG = b"\x89PNG\r\n\x1a\n"


@contextmanager
def attach_visual(jobs, ident, options):
    # Only the explicit producer inherits a descriptor. There is no listening
    # socket, pathname or reusable bearer capability in the Job's output.
    bridge, producer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with bridge, producer:
        bridge.settimeout(6)
        jobs.visual_channels[ident] = VisualChannel(bridge, **options)
        try:
            yield producer
        finally:
            jobs.visual_channels.pop(ident, None)


class VisualChannel:
    def __init__(self, connection, binding, ttl_ms):
        self.connection = connection
        self.binding = binding
        self.ttl_ms = ttl_ms
        self.lock = threading.Lock()
        self.frame_id = None
        self.frame_revision = None
        self.deadline = 0

    def exchange(self, binding, gesture, samples, authorize):
        if binding != self.binding:
            raise PermissionError
        if not self.lock.acquire(blocking=False):
            raise ValueError("VISUAL_BUSY")
        try:
            revision = authorize()
            if gesture is not None and (gesture["frame_id"] != self.frame_id
                                        or revision != self.frame_revision
                                        or time.monotonic_ns() >= self.deadline):
                raise ValueError("VISUAL_STALE_FRAME")
            # Consume before sending. Failure after send must never replay the action.
            self.frame_id = None
            frames = []
            for index in range(samples):
                if index:
                    time.sleep(0.15)
                if authorize() != revision:
                    raise PermissionError
                frames.append(self._sample(gesture if index == 0 else None))
            if authorize() != revision:
                raise PermissionError
            if time.monotonic_ns() >= self.deadline:
                # The producer may already have acted before feedback expired.
                raise ValueError("VISUAL_UNCONFIRMED" if gesture is not None else "VISUAL_STALE_FRAME")
            self.frame_revision = revision
            self.frame_id = secrets.token_hex(16)
            return {"frame_id": self.frame_id, "frames": frames,
                    "remaining_ms": (self.deadline - time.monotonic_ns()) // 1_000_000}
        finally:
            self.lock.release()

    def _sample(self, gesture):
        request = {"gesture": gesture, "deadline_ns": self.deadline}
        started = time.monotonic_ns()
        try:
            self.connection.send(json.dumps(request).encode())
            image = self.connection.recv(MAX_IMAGE + 1)
            if not image.startswith(PNG) or len(image) > MAX_IMAGE:
                raise ValueError("VISUAL_INVALID_OR_CLOSED")
        except (OSError, ValueError):
            # A delayed reply must not become the next request's response.
            self.connection.close()
            raise ValueError("VISUAL_UNCONFIRMED") from None
        self.deadline = started + self.ttl_ms * 1_000_000
        return {"sample_ms": started // 1_000_000,
                "png_base64": base64.b64encode(image).decode("ascii")}


def serve_visual(capture, apply_gesture, active):
    """Cooperative producer. Both callbacks must check the scoped target at use."""
    with socket.socket(fileno=int(os.environ.pop(VISUAL_FD))) as channel:
        channel.settimeout(0.25)
        while active():
            try:
                packet = channel.recv(1024)
            except TimeoutError:
                continue
            if not packet or not active():
                return
            request = json.loads(packet)
            if request["gesture"] is not None:
                if time.monotonic_ns() >= request["deadline_ns"]:
                    return
                apply_gesture(request["gesture"])
                if not active():
                    return
            image = capture()
            if not active() or not image.startswith(PNG) or len(image) > MAX_IMAGE:
                return
            channel.send(image)

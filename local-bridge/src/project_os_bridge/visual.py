"""Demand-driven frames and single-use gestures on a private Job socket."""
import base64
from collections import deque
from contextlib import contextmanager
import json
import os
import secrets
import socket
import struct
import threading
import time

VISUAL_FD = "PROJECT_OS_VISUAL_FD"
MAX_IMAGE = 128 * 1024
PNG = b"\x89PNG\r\n\x1a\n"
# Optional fixed-size prefix. Never forward arbitrary producer metadata to MCP.
CLOCK_TAG = b"CLK1"
# Only a producer with a durable pending action asks for a receipt.
PENDING = b"QA01"
CONFIRMED = b"ACK1"
CLOCK = struct.Struct("!4sQBB")
MODES = ("normal", "slow", "paused")


@contextmanager
def producer_channel(**options):
    # Only the explicit producer inherits a descriptor. There is no listening
    # socket, pathname or reusable bearer capability in the Job's output.
    bridge, producer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with bridge, producer:
        bridge.settimeout(6)
        yield VisualChannel(bridge, **options), producer


@contextmanager
def attach_visual(jobs, ident, options):
    with producer_channel(**options) as (channel, producer):
        jobs.visual_channels[ident] = channel
        try:
            yield producer
        finally:
            jobs.visual_channels.pop(ident, None)


class LatestFrame:
    """Single consumer for a live app-only render feed, in the producer process."""

    def __init__(self):
        self._ready = threading.Condition()
        self._since = None
        self._image = None

    def publish(self, started_ns, png):
        """Stamp at capture start, before encoding, with time.monotonic_ns()."""
        with self._ready:
            if self._since is None or not self._since < started_ns <= time.monotonic_ns():
                return
            if not isinstance(png, bytes) or len(png) > MAX_IMAGE or not png.startswith(PNG):
                raise ValueError("Invalid live frame")
            self._since = started_ns
            self._image = png
            self._ready.notify()

    def capture(self):
        # Discard work in flight before this request (including pre-input renders).
        with self._ready:
            if self._since is not None:
                raise RuntimeError("Concurrent frame request")
            self._since = time.monotonic_ns()
            self._ready.notify_all()
            try:
                if not self._ready.wait_for(lambda: self._image is not None, timeout=1):
                    raise TimeoutError("No fresh frame")
                return self._image
            finally:
                self._since = self._image = None


class FrameStream:
    """One live producer, one reader. Bound both backlog and age at the source."""

    def __init__(self, gesture, *, max_age_ms):
        if type(max_age_ms) is not int or not 1 <= max_age_ms <= 30_000:
            raise ValueError("Invalid live frame age")
        self._gesture = gesture
        self._age = max_age_ms * 1_000_000
        self._ready = threading.Condition()
        self._frames = deque(maxlen=4)
        self._after = self._displayed = 0

    def publish(self, started_ns, png):
        if not isinstance(png, bytes) or len(png) > MAX_IMAGE or not png.startswith(PNG):
            raise ValueError("Invalid live frame")
        with self._ready:
            if self._after < started_ns <= time.monotonic_ns():
                self._after = started_ns
                self._frames.append((started_ns, png))
                self._ready.notify()

    def capture(self):
        with self._ready:
            if not self._ready.wait_for(lambda: self._frames, timeout=2):
                raise TimeoutError("No live frame")
            self._displayed, png = self._frames.popleft()
            if time.monotonic_ns() - self._displayed >= self._age:
                raise TimeoutError("Stale live frame")
            return png

    def apply(self, event):
        # The Bridge also checks its own request TTL. A queued frame can be older.
        with self._ready:
            if not self._displayed or time.monotonic_ns() - self._displayed >= self._age:
                raise TimeoutError("Stale gesture")
            self._displayed = 0
        try:
            self._gesture(event)
        finally:
            with self._ready:
                self._frames.clear()
                self._after = time.monotonic_ns()


def validate_playback(action, ticks, gesture):
    if action != "step" and (gesture is not None or ticks != 1):
        raise ValueError("VISUAL_INVALID_PLAYBACK")


class VisualChannel:
    def __init__(self, connection, binding, ttl_ms):
        self.connection = connection
        self.binding = binding
        self.ttl_ms = ttl_ms
        self.lock = threading.Lock()
        self.frame_id = None
        self.frame_revision = None
        self.deadline = 0
        self.has_clock = False

    def _validate(self, gesture, playback, revision):
        for action in (gesture, playback):
            if action is not None and (action["frame_id"] != self.frame_id
                                       or revision != self.frame_revision
                                       or time.monotonic_ns() >= self.deadline):
                raise ValueError("VISUAL_STALE_FRAME")
        if playback is not None:
            if not self.has_clock:
                raise ValueError("VISUAL_PLAYBACK_UNAVAILABLE")
            validate_playback(playback["action"], playback["ticks"], gesture)

    def exchange(self, binding, gesture, samples, authorize, *, playback=None, interval_ms=None):
        if binding != self.binding:
            raise PermissionError
        if not self.lock.acquire(blocking=False):
            raise ValueError("VISUAL_BUSY")
        pending = False
        try:
            revision = authorize()
            self._validate(gesture, playback, revision)
            # A combined gesture and step consumes a single reference, even on failure.
            self.frame_id = None
            frames = []
            for index in range(samples):
                if index:
                    self._pace(frames[-1], interval_ms)
                if authorize() != revision:
                    raise PermissionError
                frame, reserved = self._sample(gesture if not index else None, playback if not index else None)
                pending |= reserved
                frames.append(frame)
            if authorize() != revision:
                raise PermissionError
            if time.monotonic_ns() >= self.deadline:
                # The producer may already have acted before feedback expired.
                acted = gesture is not None or playback is not None
                raise ValueError("VISUAL_UNCONFIRMED" if acted else "VISUAL_STALE_FRAME")
            if pending:
                try:
                    self.connection.send(CONFIRMED)
                except OSError:
                    raise ValueError("VISUAL_UNCONFIRMED") from None
                pending = False
            self.frame_revision = revision
            self.frame_id = secrets.token_hex(16)
            return {"frame_id": self.frame_id, "frames": frames,
                    "remaining_ms": (self.deadline - time.monotonic_ns()) // 1_000_000}
        finally:
            if pending:
                # A later request cannot acknowledge a failed exchange.
                self.connection.close()
            self.lock.release()

    @staticmethod
    def _pace(previous, interval_ms):
        # Measure start-to-start. A slow capture already paid the interval.
        if interval_ms is None:
            interval_ms = 33 if "clock" in previous else 150
        remaining = previous["sample_ms"] + interval_ms - time.monotonic_ns() // 1_000_000
        if remaining > 0:
            time.sleep(remaining / 1000)

    def _sample(self, gesture, playback):
        request = {"gesture": gesture, "deadline_ns": self.deadline, "clock": True}
        if playback is not None:
            request["playback"] = playback
        started = time.monotonic_ns()
        try:
            self.connection.send(json.dumps(request).encode())
            image = self.connection.recv(MAX_IMAGE + CLOCK.size + len(PENDING) + 1)
            pending = gesture is not None and image.startswith(PENDING)
            frame = self._decode(image[len(PENDING):] if pending else image, started)
        except (OSError, ValueError):
            # A delayed reply must not become the next request's response.
            self.connection.close()
            raise ValueError("VISUAL_UNCONFIRMED") from None
        self.deadline = started + self.ttl_ms * 1_000_000
        return frame, pending

    def _decode(self, image, started):
        frame = {"sample_ms": started // 1_000_000}
        if image.startswith(CLOCK_TAG):
            if len(image) < CLOCK.size:
                raise ValueError("VISUAL_INVALID_OR_CLOSED")
            _, tick, hz, mode = CLOCK.unpack_from(image)
            if mode >= len(MODES) or not 10 <= hz <= 240:
                raise ValueError("VISUAL_INVALID_OR_CLOSED")
            frame["clock"] = {"tick": tick, "hz": hz, "mode": MODES[mode]}
            image = image[CLOCK.size:]
        elif self.has_clock:
            raise ValueError("VISUAL_INVALID_OR_CLOSED")
        if not image.startswith(PNG) or len(image) > MAX_IMAGE:
            raise ValueError("VISUAL_INVALID_OR_CLOSED")
        self.has_clock = "clock" in frame
        frame["elapsed_ms"] = (time.monotonic_ns() - started) // 1_000_000
        frame["png_base64"] = base64.b64encode(image).decode("ascii")
        return frame


def _apply(request, apply_gesture, active, clock, actions=None):
    playback = request.get("playback")
    if playback is not None and clock is None:
        return False
    if request["gesture"] is None and playback is None:
        return True
    # A rejected command must not leave half of a combined action applied.
    can_control = getattr(clock, "can_control", None)
    if playback is not None and can_control is not None and not can_control(playback):
        return False
    # The last focus lookup can block. Only the transport owns the frame deadline.
    if not active() or time.monotonic_ns() >= request["deadline_ns"]:
        return False
    if request["gesture"] is not None:
        if actions is not None:
            actions.begin()
            if time.monotonic_ns() >= request["deadline_ns"]:
                actions.confirm()  # The callback has not run.
                return False
        apply_gesture(request["gesture"])
    if playback is not None and not clock.control(playback, active):
        return False
    return active()


def serve_visual(capture, apply_gesture, active, *, clock=None, actions=None):
    """Sample the current render only on request. Callbacks must guard the target."""
    with socket.socket(fileno=int(os.environ.pop(VISUAL_FD))) as channel:
        channel.settimeout(0.25)
        pending = False
        while active():
            if clock is not None:
                if not clock.sync(active):
                    return
                channel.settimeout(clock.wait_seconds())
            try:
                packet = channel.recv(1024)
            except TimeoutError:
                continue
            if not packet or not active():
                return
            if pending and packet == CONFIRMED:
                actions.confirm()
                pending = False
                continue
            request = json.loads(packet)
            if pending and (request["gesture"] is not None or request.get("playback") is not None):
                return
            if clock is not None and not clock.sync(active):
                return
            if not _apply(request, apply_gesture, active, clock, actions):
                return
            image = capture()
            if not active() or not image.startswith(PNG) or len(image) > MAX_IMAGE:
                return
            if clock is not None and request.get("clock"):
                image = CLOCK.pack(CLOCK_TAG, clock.tick, clock.hz, MODES.index(clock.mode)) + image
            channel.settimeout(0.25)
            if actions is not None and request["gesture"] is not None:
                pending = True
                image = PENDING + image
            channel.send(image)

"""Short, named Android feedback loops. No ADB or arbitrary input in the Job."""
from contextlib import suppress
import json
import re
import shlex
import struct
import time
from typing import NamedTuple

from . import android
from .android_apk import focused_activity
from .android_input import timed_input
from .android_window import Frame
from .visual import MAX_IMAGE


class Sample(NamedTuple):
    frame: Frame
    width: int
    height: int
    pixels: bytes


def _read(stream, maximum):
    header = stream.read(4)
    if len(header) != 4 or not 0 < (size := int.from_bytes(header)) <= maximum:
        raise OSError
    data = stream.read(size)
    if len(data) != size:
        raise OSError
    if re.fullmatch(rb"ANDROID_[A-Z0-9_]{1,48}", data):
        raise ValueError(data.decode("ascii"))
    return data


def read_frame(stream):
    header, _, data = _read(stream, MAX_IMAGE + 128).partition(b"\n")
    if not re.fullmatch(rb"OK(?: [0-9]{1,10}){7}", header):
        raise ValueError("ANDROID_INVALID_SAMPLE")
    window, x, y, w, h, width, height = map(int, header.split()[1:])
    if (not w or not h or x + w > 16384 or y + h > 16384 or not 0 < width <= 400
            or not 0 < height <= 400 or len(data) != 2 * width * height or len(data) > MAX_IMAGE):
        raise ValueError("ANDROID_WINDOW_SIZE")
    return Sample(Frame(window, x, y, w, h, b""), width, height, data)


class StaleFrame(ValueError):
    """The gesture was discarded before dispatch. The next decision needs a fresh frame."""


class Device:
    """Pin one provider process and the immutable package-manager installation paths."""

    def __init__(self, window, stream):
        self.window = window
        self.stream = stream
        package = window.package
        paths = shlex.quote("\n".join("package:" + p for p in window.identity.paths))
        self.focus_query = (
            f'test "$(cmd activity get-current-user)" = 0 && '
            f'test "$(cmd package path --user 0 {package} | sort)" = {paths} && '
            'dumpsys window | grep -F mCurrentFocus='
        ).encode("ascii")

    def check(self):
        if not self.window.allowed():
            raise ValueError("ANDROID_REVOKED")

    def capture(self):
        # On an activity change discard the in-flight sample and confirm the new focus once.
        for _ in range(2):
            self.check()
            self.stream.write(b"F")
            self.stream.flush()
            sample = read_frame(self.stream)
            focus = self.window.shell(self.focus_query)
            self.check()
            if not focus:
                raise ValueError("ANDROID_INSTALLATION_CHANGED")
            activity = focused_activity(self.window.package, focus)
            if activity == self.window.identity.activity:
                return sample
            self.window.identity = self.window.identity._replace(activity=activity)
        raise ValueError("ANDROID_WINDOW_CHANGED")

    def tap(self, frame, point, deadline):
        self.check()
        self.stream.write(struct.pack(">cHH", b"T", *point))
        self.stream.flush()
        reply = _read(self.stream, 128)
        if not re.fullmatch(rb"OK(?: [0-9]{1,10}){5}\n", reply):
            raise ValueError("ANDROID_INVALID_SAMPLE")
        if reply != b"OK %d %d %d %d %d\n" % frame[:5]:
            raise StaleFrame("ANDROID_WINDOW_CHANGED")
        window = self.window

        def allowed():
            return window.allowed() and time.monotonic_ns() < deadline

        until = android.device_deadline(window.transport, window.emulator, allowed, deadline)
        self.check()
        if until is None or time.monotonic_ns() >= deadline:
            raise StaleFrame("VISUAL_STALE_FRAME")
        component = shlex.quote(f" u0 {window.package}/{window.identity.activity}" + "}")
        focus = f" | grep -F {component} >/dev/null && ".encode("ascii")
        cmd = self.focus_query + focus + timed_input("tap %d %d" % point, until)
        result = android._shell(window.transport, cmd, window.emulator, allowed=allowed, timeout=3)
        if result != b"SENT" or not window.allowed():
            raise ValueError("ANDROID_INPUT_UNCONFIRMED")


class LiveSession:
    def __init__(self, device, grant):
        self.device = device
        self.taps = grant.taps
        self.remaining = grant.limit
        self.number = 0
        self.last = None
        self.deadline = 0

    def _consume(self, packet):
        frame, self.last = self.last, None
        match = re.fullmatch(rb"!([1-9][0-9]{0,8}) ([a-zA-Z0-9_.-]{1,48})", packet)
        if not match:
            raise ValueError("ANDROID_INPUT_DENIED")
        if not frame or int(match[1]) != self.number or time.monotonic_ns() >= self.deadline:
            raise StaleFrame("VISUAL_STALE_FRAME")
        point = self.taps.get(match[2].decode("ascii"))
        if not self.remaining or not point:
            raise ValueError("ANDROID_INPUT_DENIED")
        return frame, frame.point(dict(x=point[0], y=point[1]))

    def exchange(self, packet):
        gesture = packet != b"@"
        if gesture:
            frame, point = self._consume(packet)
        self.last = None
        try:
            if gesture:
                self.device.tap(frame, point, self.deadline)
                self.remaining -= 1
            started = time.monotonic_ns()
            sample = self.device.capture()
        except StaleFrame:
            raise
        except (ValueError, OSError) as exc:
            if gesture:
                raise ValueError("ANDROID_INPUT_UNCONFIRMED") from exc
            raise
        self.deadline = started + 1_500_000_000
        self.last = sample.frame
        self.number += 1
        return b"%d %d %d\n" % (self.number, sample.width, sample.height) + sample.pixels


def _run(channel, window):
    window.verify()
    address = window.shell(window.provider("live"))
    if not re.fullmatch(rb"luchtar-[a-f0-9]{32}", address):
        raise ValueError("ANDROID_LIVE_PROVIDER_REQUIRED")
    with android._transport(window.transport, window.emulator, window.allowed, timeout=4) as stream:
        android._request(stream, b"localabstract:" + address)
        session = LiveSession(Device(window, stream), window.grant.live)
        while packet := channel.recv(129):
            if packet == b"#":
                channel.sendall(json.dumps(window.identity.public()).encode("ascii"))
                continue
            try:
                channel.sendall(session.exchange(packet))
            except StaleFrame:
                channel.sendall(b"VISUAL_STALE_FRAME")


def serve(channel, window):
    try:
        _run(channel, window)
    except (ValueError, OSError) as exc:
        code = str(exc)
        if not re.fullmatch(r"(ANDROID|VISUAL)_[A-Z0-9_]{1,48}", code):
            code = "ANDROID_LIVE_CLOSED"
        with suppress(OSError):
            channel.sendall(code.encode("ascii"))

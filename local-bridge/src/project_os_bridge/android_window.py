"""Opt-in Android window QA. All ADB access and gesture authority stay in the dispatcher."""
from contextlib import contextmanager, suppress
import json
from pathlib import Path
import re
import shlex
import socket
import threading
import time
from typing import NamedTuple

from . import android
from .android_apk import focused_activity, identify, installation
from .android_input import guarded_input, integrity_check, unlocked
from .private_paths import private_directory, private_file
from .visual import MAX_IMAGE, PNG, VisualChannel


class Frame(NamedTuple):
    window: int
    x: int
    y: int
    width: int
    height: int
    png: bytes

    def point(self, pos):
        x, y = pos["x"], pos["y"]
        if not all(type(v) is int and 0 <= v <= 1000 for v in (x, y)):
            raise ValueError("ANDROID_COORDINATES")
        return self.x + round(x*(self.width-1)/1000), self.y + round(y*(self.height-1)/1000)


def decode(data):
    if data in (b"ANDROID_ACCESSIBILITY_DISABLED", b"ANDROID_SECURE", b"ANDROID_WINDOW",
                b"ANDROID_LOCKED", b"ANDROID_FOCUS", b"ANDROID_WINDOW_SIZE", b"ANDROID_OVERLAY",
                b"ANDROID_RATE_LIMIT", b"ANDROID_SENSITIVE", b"ANDROID_WINDOW_CHANGED",
                b"ANDROID_WINDOW_COMPLEX", b"ANDROID_WINDOW_UNAVAILABLE", b"ANDROID_PNG_SIZE"):
        raise ValueError(data.decode("ascii"))
    header, _, png = data.partition(b"\n")
    if not re.fullmatch(rb"OK(?: [0-9]{1,10}){5}", header):
        raise ValueError("ANDROID_PROVIDER_UNAVAILABLE")
    frame = Frame(*map(int, header.split()[1:]), png)
    if not (frame.width and frame.height and frame.x+frame.width <= 16384 and frame.y+frame.height <= 16384):
        raise ValueError("ANDROID_WINDOW")
    if not png.startswith(PNG) or len(png) > MAX_IMAGE:
        raise ValueError("ANDROID_PNG")
    return frame


def check_provider(shell):
    fields = shell(integrity_check("dev.luchtar.window")).split()
    if not fields or not re.fullmatch(b"[a-f0-9]{64}", fields[0]):
        raise ValueError("ANDROID_PROVIDER_MISSING")
    root = Path.home() / ".local/state/luchtar/window-signing"
    try:
        private_directory(root)
        private_file(root / (fields[0].decode("ascii") + ".approved"))
    except (OSError, ValueError):
        raise ValueError("ANDROID_PROVIDER_UNVERIFIED") from None
    return fields[0]


class Window:
    def __init__(self, target, policy, grant):
        self.target, self.policy, self.grant = target, policy, grant
        self.package = target["package"]
        self.emulator = target.get("emulator")
        self.transport = self.identity = self.digests = None
        self.closed = False
        self.lock = threading.Lock()
        self.provider_digest = None

    def allowed(self):
        return not self.closed and self.policy() is not None

    def shell(self, command):
        return android._shell(self.transport, command, self.emulator, allowed=self.allowed, timeout=6)

    def _launch(self, app):
        intent = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
        resolve = f"cmd package resolve-activity --components --user 0 {intent} -p {self.package}"
        component = self.shell(resolve.encode("ascii")).decode("ascii", errors="replace")
        if not re.fullmatch(re.escape(self.package) + r"/[a-zA-Z0-9_.$]+", component):
            raise ValueError("ANDROID_NO_LAUNCHER")
        paths = shlex.quote("\n".join("package:" + path for path in app.paths))
        command = (f'test "$(cmd package path --user 0 {self.package} | sort)" = {paths} && '
                   f'am start -W --user 0 {intent} -f 0x10200000 -n {shlex.quote(component)}')
        self.shell(unlocked() + b" && " + command.encode("ascii"))
        # The launcher may return before the new window takes focus. Never start twice.
        until = time.monotonic() + 2
        while self.allowed():
            focus = self.shell(b"dumpsys window | grep -F mCurrentFocus=")
            if f" u0 {self.package}/".encode("ascii") in focus:
                return app._replace(activity=focused_activity(self.package, focus))
            if time.monotonic() >= until:
                raise ValueError("ANDROID_LAUNCH_FAILED")
            time.sleep(0.1)
        raise ValueError("ANDROID_REVOKED")

    def verify(self, *, hashes=False):
        if not self.allowed():
            raise ValueError("ANDROID_REVOKED")
        selected = android.observe(**self.target, policy=self.policy, foreground=lambda *_: True)
        if selected.status != "READY":
            raise ValueError("ANDROID_" + selected.status)
        if self.transport is not None and self.transport != selected.transport:
            raise ValueError("ANDROID_TRANSPORT_CHANGED")
        self.transport = selected.transport
        pkg = self.package.encode("ascii")
        focus = self.shell(b'test "$(getprop sys.boot_completed)" = 1 && ' + unlocked()
                           + b" && dumpsys window | grep -F 'mCurrentFocus='")
        if not focus:
            raise ValueError("ANDROID_LOCKED")
        data = self.shell(b"pm list packages -3 --user 0 " + pkg + b" | grep -Fx package:" + pkg +
                          b" >/dev/null && { getprop ro.build.version.sdk; dumpsys package " + pkg +
                          b" | grep -E '^[[:space:]]*(versionName|versionCode|installerPackageName)='; "
                          b"pm path --user 0 " + pkg + b" && echo END; }")
        if not data:
            raise ValueError("ANDROID_APP_NOT_INSTALLED")
        launch = (self.identity is None and self.grant.live and self.grant.live.dynamic
                  and b" u0 " + pkg + b"/" not in focus)
        current = (installation(self.package, data, "", self.grant) if launch
                   else identify(self.package, data, focus, self.grant))
        if self.identity is not None and current != self.identity:
            raise ValueError("ANDROID_INSTALLATION_CHANGED")
        if hashes or self.identity is None:
            # Package manager paths are immutable during an installation. Rehash all splits before input.
            command = "sha256sum " + shlex.join(current.paths) + " | cut -c 1-64"
            digests = self.shell(command.encode("ascii")).splitlines()
            if len(digests) != len(current.paths) or not all(re.fullmatch(rb"[a-f0-9]{64}", d) for d in digests):
                raise ValueError("ANDROID_APK_UNVERIFIED")
            if self.digests is not None and digests != self.digests:
                raise ValueError("ANDROID_APK_CHANGED")
            self.digests = digests
        provider_digest = check_provider(self.shell)
        if self.provider_digest is not None and self.provider_digest != provider_digest:
            raise ValueError("ANDROID_PROVIDER_CHANGED")
        self.provider_digest = provider_digest
        if launch:
            current = self._launch(current)
        self.identity = current
        if not self.allowed():
            raise ValueError("ANDROID_REVOKED")
        return current

    def provider(self, operation):
        return f"content read --user 0 --uri content://dev.luchtar.window/{operation}/{self.package}".encode("ascii")

    def capture(self):
        with self.lock:
            self.verify()
            with android._transport(self.transport, self.emulator, self.allowed, timeout=6) as stream:
                android._request(stream, b"exec:" + self.provider("frame"))
                data = stream.read(MAX_IMAGE + 128)
            frame = decode(data)
            self.verify()
            return frame

    def send(self, frame, gesture, deadline):
        with self.lock:
            if not self.grant.interactive or not self.allowed():
                raise ValueError("ANDROID_INPUT_DENIED")
            self.verify(hashes=True)
            if "text_action" in gesture:
                command = self.grant.texts.pop(gesture["text_action"], None)
                if not command:
                    raise ValueError("ANDROID_TEXT_UNAVAILABLE")
                confirm = self.provider("text")
            else:
                start = frame.point(gesture["start"])
                end = frame.point(gesture["end"]) if gesture.get("end") else start
                confirm = self.provider("touch") + b"/%d/%d/%d/%d" % (*start, *end)
                command = ("swipe %d %d %d %d" % (*start, *end) if gesture.get("end")
                           else "tap %d %d" % start)

            def allowed():
                return self.allowed() and time.monotonic_ns() < deadline

            until = android.device_deadline(self.transport, self.emulator, allowed, deadline)
            if until is None:
                raise ValueError("VISUAL_STALE_FRAME")
            # Recheck the same secure-window policy, geometry and activity on the device.
            expected = b"OK %d %d %d %d %d" % frame[:5]
            component = shlex.quote(" u0 " + self.package + "/" + self.identity.activity + "}").encode("ascii")
            guard = (b'test "$(' + confirm + b')" = "' + expected +
                     b'" && dumpsys window | grep -F mCurrentFocus= | grep -F ' + component + b" >/dev/null && ")
            request = guarded_input(self.package, command, until, verify=guard)
            reply = android._shell(self.transport, request, self.emulator, allowed=allowed, timeout=8)
            if reply != b"SENT" or not self.allowed():
                raise ValueError("ANDROID_INPUT_UNCONFIRMED")


class AndroidVisual(VisualChannel):
    """The Job never gets the visual socket or the ability to manufacture gestures."""
    supports_text = True

    def __init__(self, source, binding, ttl_ms):
        super().__init__(None, binding, ttl_ms)
        self.source = source
        self.last = None

    def _sample(self, gesture, playback):
        if gesture and not self.source.grant.interactive:
            raise ValueError("ANDROID_INPUT_DENIED")
        started = time.monotonic_ns()
        try:
            if gesture:
                self.source.send(self.last, gesture, self.deadline)
            self.last = self.source.capture()
            frame = self._decode(self.last.png, started)
            frame["android"] = self.source.identity.public()
            self.deadline = started + self.ttl_ms * 1_000_000
            return frame, False
        except (OSError, ValueError, RuntimeError) as exc:
            self.source.closed = True
            if gesture:
                raise ValueError("ANDROID_INPUT_UNCONFIRMED") from None
            if isinstance(exc, ValueError):
                raise
            raise ValueError("ANDROID_TRANSPORT_UNAVAILABLE") from None


def _update_helper(window):
    """Only the locally signed, explicitly requested companion, never the tested app."""
    import hashlib
    import subprocess

    from .android_apk import build_tools, identity

    previous, candidate = window.grant.update
    root = Path.home() / ".local/state/luchtar/window-signing"
    path = root / (candidate + ".apk")
    try:
        private_directory(root)
        private_file(root / (candidate + ".approved"))
        private_file(path)
        if path.stat().st_size > 2_000_000:
            raise ValueError
        metadata, badge = identity(path, build_tools())
        data = path.read_bytes()
        if (metadata["package"] != "dev.luchtar.window" or hashlib.sha256(data).hexdigest() != candidate
                or "uses-permission:" in badge):
            raise ValueError
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        raise PermissionError("Unverified helper") from None
    state = android.observe(**window.target, policy=window.policy, foreground=lambda *_: True)
    if state.status != "READY":
        raise PermissionError("Phone unavailable")
    window.transport = state.transport
    if (window.shell(unlocked() + b" && echo OK") != b"OK"
            or check_provider(window.shell) != previous.encode("ascii")):
        raise PermissionError("Current helper mismatch")
    # Android enforces signing continuity on replacement. Never uninstall, downgrade or grant permissions.
    with android._transport(state.transport, None, window.allowed, timeout=30) as stream:
        try:
            android._request(stream, b"exec:cmd package install -r --user 0 -S %d" % len(data))
            stream.write(data)
            stream.flush()
            if stream.read(4097).strip() != b"Success" or check_provider(window.shell) != candidate.encode("ascii"):
                raise android.AndroidUnconfirmed
        except (OSError, ValueError):
            raise android.AndroidUnconfirmed from None


def _control(channel, window, visual):
    try:
        if window.grant.live:
            from .android_live import serve
            serve(channel, window)
            return
        while packet := channel.recv(129):
            try:
                if packet in (b"?", b"#"):
                    with window.lock:
                        info = window.verify().public()
                    data = b"READY 1" if packet == b"?" else json.dumps(info).encode("ascii")
                elif packet == b"@1" and not visual:
                    data = window.capture().png
                else:
                    data = b"ANDROID_USE_VISUAL_EXCHANGE" if packet.startswith(b"@") else b"DENIED 1"
            except ValueError as exc:
                window.closed = True
                code = str(exc) if re.fullmatch(r"ANDROID_[A-Z0-9_]{1,64}", str(exc)) else "ANDROID_WINDOW"
                data = (code + (" 0" if packet == b"?" else "")).encode("ascii")
            channel.sendall(data)
            if window.closed:
                break
    except (OSError, RuntimeError):
        pass
    finally:
        window.closed = True
        with suppress(OSError):
            channel.shutdown(socket.SHUT_RDWR)


@contextmanager
def installed(channel, target, policy, grant, viewer):
    window = Window(target, policy, grant)
    if grant.update:
        if viewer:
            raise PermissionError
        try:
            _update_helper(window)
        except ValueError:
            raise PermissionError("Helper verification failed") from None
        channel.shutdown(socket.SHUT_RDWR)
        yield
        return
    if grant.live and viewer:
        raise PermissionError("ANDROID_INVALID_SESSION")
    if viewer:
        jobs, ident, options = viewer
        jobs.visual_channels[ident] = AndroidVisual(window, **options)
    thread = threading.Thread(target=_control, args=(channel, window, bool(viewer)), daemon=True)
    thread.start()
    try:
        yield
    finally:
        window.closed = True
        if viewer:
            jobs.visual_channels.pop(ident, None)
        with suppress(OSError):
            channel.shutdown(socket.SHUT_RDWR)
        thread.join()

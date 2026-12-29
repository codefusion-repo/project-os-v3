"""First installation from the local TUI. Runs under the dispatcher's Android reservation."""
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import android, distribution
from .android_apk import build_tools, identity
from .android_grants import HELPER, unlocked
from .android_window import check_provider, _helper_permissions
from .private_paths import private_directory, private_file


def build(path):
    kit = distribution.managed_path()
    (head, bound, _), _, _ = distribution.checkout(kit)
    if head != bound:
        raise ValueError("Unverified kit")
    cmd = [sys.executable, "-IB", str(kit / "tools/android-window/build.py"), "--out", str(path)]
    result = subprocess.run(cmd, check=True, capture_output=True, timeout=180)
    size, digest = result.stdout.split()
    if not re.fullmatch(rb"[0-9a-f]{64}", digest):
        raise ValueError("Invalid build receipt")
    digest = digest.decode("ascii")
    root = Path.home() / ".local/state/luchtar/window-signing"
    private_directory(root)
    private_file(root / (digest + ".approved"))
    length = private_file(path).st_size
    if not 0 < length <= 2_000_000 or length != int(size) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("APK mismatch")
    fields, badge = identity(path, build_tools())
    if fields["package"] != HELPER or not _helper_permissions(badge):
        raise ValueError("Unexpected APK")
    return digest


def inspect(window):
    state = android.observe(**window.target, policy=window.policy, foreground=lambda *_: True)
    if state.status != "READY" or (window.transport is not None and window.transport != state.transport):
        raise ValueError("ANDROID_DEVICE_UNAVAILABLE")
    window.transport = state.transport
    if window.shell(b'test "$(getprop sys.boot_completed)" = 1 && '
                    b'test "$(getprop ro.build.version.sdk)" -ge 34 && ' + unlocked() + b" && echo OK") != b"OK":
        raise ValueError("ANDROID_DEVICE_LOCKED")
    # Also reject retained packages. A missing response is not evidence of absence.
    listing = window.shell(b"pm list packages -u --user 0 dev.luchtar.window && echo END")
    if listing == b"END":
        return state, None
    if listing != b"package:dev.luchtar.window\nEND":
        raise ValueError("ANDROID_PROVIDER_UNVERIFIED")
    return state, check_provider(window.shell)


def setup(window):
    try:
        state, present = inspect(window)
        if present:
            version = window.shell(b"dumpsys package dev.luchtar.window | grep -E '^[[:space:]]*versionCode='")
            match = re.match(rb"versionCode=(\d+)\b", version.strip())
            if not match:
                return b"HELPER_UNVERIFIED"
            return b"HELPER_PRESENT" if int(match[1]) >= 4 else b"HELPER_OLD"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "LuchtarQA.apk"
            try:
                digest = build(path)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                return b"HELPER_BUILD_FAILED"
            if inspect(window) != (state, None) or not window.allowed():
                return b"HELPER_DEVICE_CHANGED"
            android.install_new(state, window.emulator, path, digest, window.allowed)
            try:
                if inspect(window) != (state, digest.encode("ascii")):
                    raise android.AndroidUnconfirmed
            except (OSError, ValueError) as exc:
                raise android.AndroidUnconfirmed from exc
        return b"HELPER_INSTALLED"
    except android.AndroidUnconfirmed:
        raise
    except ValueError as exc:
        return {"ANDROID_DEVICE_LOCKED": b"HELPER_LOCKED",
                "ANDROID_DEVICE_UNAVAILABLE": b"HELPER_UNAVAILABLE"}.get(str(exc), b"HELPER_UNVERIFIED")
    except OSError:
        return b"HELPER_UNAVAILABLE"

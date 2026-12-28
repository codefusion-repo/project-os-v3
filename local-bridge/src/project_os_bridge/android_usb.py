"""Unprivileged Windows inventory hint. Only the root-owned enrollment grants access."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

POLICY = Path("/etc/luchtar-android-usb")
HINT = Path(f"/run/user/{os.getuid()}/luchtar-android-usb-id")
USB_ID = re.compile(rb"[0-9a-f]{4}:[0-9a-f]{4}")


def registered(file, path):
    info = os.fstat(file.fileno())
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o640
            or info.st_uid != 0 or info.st_gid != os.getgid() or info.st_nlink != 1
            or not os.path.samestat(info, path.lstat())):
        return None
    data = os.pread(file.fileno(), 66, 0)
    return data[:-1] if re.fullmatch(rb"[0-9a-f]{64}\n", data) else None


@contextmanager
def enrollment(*, reserve=False):
    """Absence, an unreadable policy and an occupied USB session are distinct."""
    try:
        fd = os.open(POLICY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        yield None
        return
    with os.fdopen(fd, "rb") as stream:
        if reserve:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        expected = registered(stream, POLICY)
        if expected is None:
            raise PermissionError
        yield expected


def read_hint(expected):
    try:
        fd = os.open(HINT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError
        enrollment, _, pair = stream.read(75).partition(b" ")
        if enrollment == expected and USB_ID.fullmatch(pair):
            return pair.decode("ascii")
    return None


def inventory(args):
    """The existing Windows monitor resolves VID:PID without a USB/IP attachment."""
    if os.getuid() == 0:
        raise PermissionError
    with POLICY.open("rb") as file:
        expected = registered(file, POLICY)
        if expected is None:
            raise PermissionError
        if not args:
            return "ready" if read_hint(expected) else expected.decode("ascii")
        if len(args) != 2 or args[0] != expected.decode("ascii"):
            raise PermissionError
        pair = args[1].encode("ascii")
        if not USB_ID.fullmatch(pair):
            raise ValueError
        with tempfile.TemporaryDirectory(dir=HINT.parent) as work:
            path = Path(work) / "id"
            with path.open("xb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(expected + b" " + pair)
            if registered(file, POLICY) != expected:
                raise PermissionError
            os.replace(path, HINT)
        return "ready"


if __name__ == "__main__":
    try:
        print(inventory(sys.argv[1:]))
    except (OSError, ValueError):
        raise SystemExit("Android inventory unavailable") from None

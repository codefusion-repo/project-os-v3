"""Own one Linux process tree, including descendants that start new sessions."""
import ctypes
import errno
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time


def identity(pid):
    path = Path("/proc") / str(pid) / "stat"
    try:
        fields = path.read_bytes().rsplit(b") ", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return {"pid": pid, "start": int(fields[19]), "boot": boot}


def publish(path, code, error):
    pending = path.with_suffix(".tmp")
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({"exit": code, "error": error}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    pending.rename(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


CONNECT_TCP = 1 << 1


def checked(result):
    if result < 0:
        raise OSError(ctypes.get_errno(), "ADB isolation unavailable")
    return result


def network_ruleset():
    """Create a TCP connect ruleset without restricting the calling process."""
    if os.uname().machine not in ("x86_64", "aarch64"):
        raise OSError(errno.ENOSYS, "Landlock unsupported")
    libc = ctypes.CDLL(None, use_errno=True)

    # Linux landlock_create_ruleset, landlock_add_rule, landlock_restrict_self.
    rules = (ctypes.c_uint64 * 2)(0, CONNECT_TCP)
    return checked(libc.syscall(444, rules, ctypes.sizeof(rules), 0))


def ordinary_ruleset():
    """Build the allowlist once in the dispatcher, excluding the shared ADB port."""
    fd = network_ruleset()
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        rule = (ctypes.c_uint64 * 2)(CONNECT_TCP, 0)
        for port in range(65536):
            if port != 5037:
                rule[1] = port
                checked(libc.syscall(445, fd, 2, rule, 0))
        return fd
    except BaseException:
        os.close(fd)
        raise


def restrict_network(fd):
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        checked(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
        checked(libc.syscall(446, fd, 0))
    finally:
        os.close(fd)


def own(control, outcome, ruleset, argv):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "Subreaper unavailable")
    stopping = False

    def request_stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    os.set_inheritable(control, False)
    # EOF before the start byte means no job was launched. The Bridge sends
    # the byte only after committing this owner's identity to the queue.
    if os.read(control, 1) != b"1" or stopping:
        publish(outcome, None, None)
        return
    try:
        required = os.environ.pop("LUCHTAR_ADB_ISOLATION", None) == "1"
        if "PROJECT_OS_ANDROID_FD" in os.environ:
            restrict_network(network_ruleset())
        elif ruleset >= 0:
            restrict_network(ruleset)
        elif required:
            # An explicit requirement never permits an unrestricted child.
            restrict_network(ordinary_ruleset())
        inherited = tuple(int(os.environ[key]) for key in ("PROJECT_OS_VISUAL_FD", "PROJECT_OS_ANDROID_FD")
                          if key in os.environ)
        child = subprocess.Popen(argv, pass_fds=inherited)
        for fd in inherited:
            os.close(fd)
    except OSError as exc:
        # Report the native errno without including paths or command arguments.
        publish(outcome, None, "EXEC_ERRNO_" + str(exc.errno))
        return
    os.close(0)
    os.close(1)
    os.close(2)
    code = None
    deadline = None
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    while True:
        try:
            while True:
                pid, result = os.waitpid(-1, os.WNOHANG)
                if not pid:
                    break
                if pid == child.pid:
                    child.returncode = code = os.waitstatus_to_exitcode(result)
        except ChildProcessError:
            publish(outcome, code, None)
            return
        if not stopping and select.select([control], [], [], 0.05)[0]:
            stopping = True
        if code is None and not stopping:
            continue
        if deadline is None:
            deadline = time.monotonic() + 3
        sig = signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL
        for raw in children.read_text().split():
            try:
                # A direct child cannot reuse its PID until we reap it above.
                os.kill(int(raw), sig)
            except ProcessLookupError:
                pass
        time.sleep(0.05)


if __name__ == "__main__":
    own(int(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4:])

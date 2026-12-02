"""Single durable dispatcher. Recovery observes existing work and never replays it."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time

from .core import LOG_LIMIT, now
from .process_owner import identity
from .workos_auth import private_directory, private_file


@contextmanager
def exclusive_worker(jobs):
    path = jobs.root / "worker.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        private_file(path)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def outcome(path):
    try:
        if private_file(path).st_size > 256:
            return None
        result = json.loads(path.read_bytes())
        if (set(result) == {"exit", "error"} and
                (result["exit"] is None or type(result["exit"]) is int) and
                (result["error"] is None or isinstance(result["error"], str))):
            return result
    except (OSError, ValueError, TypeError):
        pass
    return None


def observe(jobs, row):
    if row["process"] is None:
        return "not_started", None
    result = outcome(jobs.logs / row["id"] / "outcome.json")
    if result is not None:
        return "confirmed", result
    saved = json.loads(row["process"])
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if boot != saved["boot"]:
        return "boot_changed", None
    return "unconfirmed", None


def recovered_result(result):
    code = result["exit"] if result else None
    return {"exit_code": code if code is not None and code >= 0 else None,
            "signal": -code if code is not None and code < 0 else None}


def reconcile(jobs, actor, ident, *, authorize=lambda: None):
    with jobs.transaction() as conn:
        authorize()
        row = jobs.owned(conn, actor, ident)
        if row["state"] == "INTERRUPTED" and row["cleanup"] == "unconfirmed":
            cleanup, result = observe(jobs, row)
            if cleanup != "unconfirmed":
                observed = recovered_result(result)
                conn.execute("""UPDATE jobs SET cleanup=?,exit_code=?,signal=? WHERE id=?""",
                             (cleanup, observed["exit_code"], observed["signal"], ident))
            conn.execute("UPDATE jobs SET last_observed_at=? WHERE id=?", (now(), ident))
            row = jobs.owned(conn, actor, ident)
        result = jobs.status(row)
        if row["state"] == "INTERRUPTED":
            result["effects"] = "verification_required"
            if row["cleanup"] == "unconfirmed":
                saved = json.loads(row["process"])
                result["owner_observed"] = identity(saved["pid"]) == saved
        return result


def recover(jobs):
    # Only run with the exclusive worker lock. A launch is never repeated.
    for row in jobs.running():
        cleanup, result = observe(jobs, row)
        jobs.finish(row["id"], "INTERRUPTED", cleanup=cleanup, error="WORKER_INTERRUPTED",
                    **recovered_result(result))


def dispatch(jobs, job, enabled):
    ident = job["id"]
    path = jobs.logs / ident
    path.mkdir(mode=0o700)
    private_directory(path)
    payload = json.loads(job["input"])
    retained = {"stdout": 0, "stderr": 0}
    truncated = dict.fromkeys(retained, False)
    input_value = payload["stdin"]
    result_path = path / "outcome.json"
    control, start = os.pipe()
    owner = None
    started = False
    stop_requested = None
    try:
        with ExitStack() as resources:
            logs = {}
            for name in retained:
                fd = os.open(path / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                logs[name] = resources.enter_context(os.fdopen(fd, "wb", buffering=0))
            stdinput = subprocess.DEVNULL
            if input_value is not None:
                stdinput = resources.enter_context(tempfile.TemporaryFile(dir=path))
                stdinput.write(input_value.encode())
                stdinput.seek(0)
            # Service environment deliberately excludes tunnel and control-plane
            # credentials. Native home, config paths and tool PATH are retained.
            env = dict(os.environ)
            for key in ("INVOCATION_ID", "CONTROL_PLANE_API_KEY", "CONTROL_PLANE_TUNNEL_ID"):
                env.pop(key, None)
            owner = subprocess.Popen(
                [sys.executable, "-I", str(Path(__file__).with_name("process_owner.py")),
                 str(control), str(result_path), *payload["argv"]],
                cwd=job["cwd"], env=env, stdin=stdinput, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, pass_fds=(control,), start_new_session=True)
            resources.enter_context(owner.stdout)
            resources.enter_context(owner.stderr)
            os.close(control)
            control = None
            process = identity(owner.pid)
            effective_cwd = os.readlink(f"/proc/{owner.pid}/cwd") if process is not None else None
            if process is not None and enabled() and jobs.attach(ident, process, effective_cwd):
                try:
                    os.write(start, b"1")
                    started = True
                except BrokenPipeError:
                    os.close(start)
                    start = None
            else:
                os.close(start)
                start = None
            with selectors.DefaultSelector() as selector:
                selector.register(owner.stdout, selectors.EVENT_READ, "stdout")
                selector.register(owner.stderr, selectors.EVENT_READ, "stderr")
                next_check = 0
                cleanup_deadline = None if start is not None else time.monotonic() + 8
                while selector.get_map() or owner.poll() is None:
                    if start is not None and time.monotonic() >= next_check:
                        if owner.poll() is None:
                            if jobs.cancellation_requested(ident):
                                stop_requested = "CANCELLED"
                            elif not enabled():
                                stop_requested = "INTERRUPTED"
                        if stop_requested is not None:
                            os.close(start)
                            start = None
                            cleanup_deadline = time.monotonic() + 8
                        next_check = time.monotonic() + 0.2
                    if owner.poll() is not None and cleanup_deadline is None:
                        # An unexpectedly dead owner may have descendants still
                        # holding output descriptors. Do not keep the worker stuck.
                        cleanup_deadline = time.monotonic() + 1
                    if cleanup_deadline is not None and time.monotonic() >= cleanup_deadline:
                        break
                    for key, _ in selector.select(0.1):
                        raw = os.read(key.fd, 16384)
                        if not raw:
                            selector.unregister(key.fileobj)
                            continue
                        name = key.data
                        data = raw[:LOG_LIMIT - retained[name]]
                        if data:
                            retained[name] += logs[name].write(data)
                        truncated[name] |= len(raw) != len(data)
            for handle in logs.values():
                os.fsync(handle.fileno())
    except OSError as exc:
        if owner is None:
            jobs.finish(ident, "FAILED", cleanup="not_started", error="START_ERRNO_" + str(exc.errno))
            return
        raise
    finally:
        if control is not None:
            os.close(control)
        if start is not None:
            os.close(start)
    result = outcome(result_path)
    if result is None:
        jobs.finish(ident, "INTERRUPTED", cleanup="unconfirmed" if started else "not_started", error="PROCESS_OWNER_LOST",
                    truncated=tuple(truncated.values()))
        return
    code = result["exit"]
    if not started:
        stop_requested = ("CANCELLED" if jobs.cancellation_requested(ident) else "INTERRUPTED")
    final = stop_requested or ("SUCCEEDED" if code == 0 else "FAILED")
    error = result["error"]
    if final == "INTERRUPTED":
        error = "SERVICE_STOPPED_OR_REVOKED"
    jobs.finish(ident, final, cleanup="confirmed" if started else "not_started", error=error,
                truncated=tuple(truncated.values()), **recovered_result(result))


def run_pending(jobs, *, enabled):
    with exclusive_worker(jobs):
        recover(jobs)
        while enabled():
            if any(identity(saved["pid"]) == saved for saved in jobs.unconfirmed_owners()):
                return
            job = jobs.claim()
            if job is None:
                return
            dispatch(jobs, job, enabled)

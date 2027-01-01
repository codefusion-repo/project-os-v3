"""Single durable dispatcher. Recovery observes existing work and never replays it."""
import atexit
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
import fcntl
from functools import cache
import json
import os
from pathlib import Path
import selectors
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time

from .android import ANDROID_FD, AndroidUnconfirmed, attach_android
from .android_grants import InstalledGrant, resolve_grant
from .core import (DB_TIMEOUT, LOG_INCOMPLETE, LOG_LIMIT, LOG_TRUNCATED, LOG_WITHHELD, SLOT_LIMIT,
                   WORKER_DB_TIMEOUT, checkout_scope, database_busy, now)
from .credential_output import OutputGuard
from .job_tracking import delegation
from . import methodology_store, operators
from .lifecycle import UNIT
from .private_paths import private_directory, private_file
from .process_owner import identity, ordinary_ruleset
from .visual import VISUAL_FD, attach_visual

CGROUP_ROOT = Path("/sys/fs/cgroup")


def cgroup_path(pid):
    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            path = Path(line[3:])
            if path.is_absolute() and path.name == UNIT and ".." not in path.parts:
                return str(path)
    return None


def record_boundary(path, owner_pid):
    """Record containment before releasing the owner to launch the command."""
    try:
        group = cgroup_path("self")
        if group is None or group != cgroup_path(owner_pid):
            return
        if not (CGROUP_ROOT / "cgroup.controllers").is_file():
            return
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            info = (CGROUP_ROOT / group.lstrip("/")).stat()
            json.dump({"group": group, "device": info.st_dev, "inode": info.st_ino,
                       "root_inode": CGROUP_ROOT.stat().st_ino}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        # An unavailable boundary leaves outcome/boot-based proof in place.
        return


def boundary_quiescent(path):
    try:
        if private_file(path).st_size > 4096 or not (CGROUP_ROOT / "cgroup.controllers").is_file():
            return False
        saved = json.loads(path.read_bytes())
        group = Path(saved["group"])
        root = CGROUP_ROOT.stat()
        if (not group.is_absolute() or group.name != UNIT or ".." in group.parts
                or (saved["device"], saved["root_inode"]) != (root.st_dev, root.st_ino)):
            return False
        try:
            fd = os.open(CGROUP_ROOT / group.relative_to("/"), os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            # The kernel permits removing the cgroup only after its live tasks
            # and child cgroups are gone. A recreated directory has a new inode.
            return True
        try:
            info = os.fstat(fd)
            return info.st_dev == saved["device"] and (
                info.st_ino != saved["inode"] or
                "populated 0" in Path(f"/proc/self/fd/{fd}/cgroup.events").read_text().splitlines())
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, TypeError):
        return False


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
    if saved.get("isolated"):
        from . import isolation
        if isolation.quiescent(jobs.logs / row["id"] / "isolated.json"):
            return "confirmed", None
        return "unconfirmed", None
    if boundary_quiescent(jobs.logs / row["id"] / "boundary.json"):
        return "confirmed", None
    return "unconfirmed", None


def recovered_result(result):
    code = result["exit"] if result else None
    return {"exit_code": code if code is not None and code >= 0 else None,
            "signal": -code if code is not None and code < 0 else None}


def reconcile(jobs, actor, ident, *, authorize=lambda: None, automatic=False):
    with jobs.transaction(timeout=WORKER_DB_TIMEOUT if automatic else DB_TIMEOUT) as conn:
        authorize()
        row = jobs.owned(conn, actor, ident)
        if row["state"] == "INTERRUPTED" and row["cleanup"] == "unconfirmed":
            cleanup, result = observe(jobs, row)
            if cleanup != "unconfirmed":
                observed = recovered_result(result)
                conn.execute("""UPDATE jobs SET cleanup=?,exit_code=?,signal=? WHERE id=?""",
                             (cleanup, observed["exit_code"], observed["signal"], ident))
            if not automatic or cleanup != "unconfirmed":
                conn.execute("UPDATE jobs SET last_observed_at=? WHERE id=?", (now(), ident))
            row = jobs.owned(conn, actor, ident)
        result = jobs.status(row)
        if row["state"] == "INTERRUPTED" and row["cleanup"] == "unconfirmed" and row["process"] is not None:
            saved = json.loads(row["process"])
            result["owner_observed"] = identity(saved["pid"]) == {
                key: value for key, value in saved.items() if key != "isolated"}
        return result


def recover(jobs):
    # Only run with the exclusive worker lock. A launch is never repeated.
    for row in jobs.running():
        cleanup, result = observe(jobs, row)
        jobs.finish(row["id"], "INTERRUPTED", cleanup=cleanup, error="WORKER_INTERRUPTED",
                    **recovered_result(result))
    reconcile_unconfirmed(jobs)


def reconcile_unconfirmed(jobs):
    for actor, ident in jobs.unconfirmed_jobs():
        try:
            reconcile(jobs, actor, ident, automatic=True)
        except sqlite3.OperationalError as exc:
            if not database_busy(exc):
                raise
            # The reservation remains in force until the next observation.
            return


def poll_stop(jobs, ident, enabled, busy_since):
    # Only after launch. Keep draining the pipes and checking revocation even
    # during a short exclusive lock. A persistent loss of visibility is fatal.
    if not enabled():
        return "INTERRUPTED", busy_since
    try:
        cancelled = jobs.cancellation_requested(ident, timeout=0.05)
    except sqlite3.OperationalError as exc:
        now = time.monotonic()
        if not database_busy(exc) or (busy_since is not None and now - busy_since >= WORKER_DB_TIMEOUT):
            raise
        return None, now if busy_since is None else busy_since
    return "CANCELLED" if cancelled else None, None


@cache
def shared_ruleset():
    """Each ordinary owner gets its own copy of this descriptor, never the command."""
    try:
        fd = ordinary_ruleset()
    except OSError:
        return None
    atexit.register(os.close, fd)
    return fd


def dispatch(jobs, job, enabled, ruleset=None):
    ident = job["id"]

    def finish(state, **result):
        # Retry only the terminal transaction. Keep the reservation and the
        # original outcome without stopping other owners or repeating effects.
        while True:
            try:
                return jobs.finish(ident, state, **result)
            except sqlite3.OperationalError as exc:
                if not database_busy(exc) or not enabled():
                    raise
                time.sleep(0.25)

    path = jobs.logs / ident
    payload = json.loads(job["input"])
    actor = job["principal"]
    profile = None
    if actor.startswith(operators.PREFIX):
        service_enabled = enabled
        try:
            profile = operators.job_access(jobs.root.parent, actor, payload)
            if profile and payload["cwd"] != job["cwd"]:
                raise PermissionError("DENIED")
        except (OSError, ValueError):
            finish("FAILED", cleanup="not_started", error="OPERATOR_UNAVAILABLE")
            return

        def enabled():
            if not service_enabled():
                return False
            try:
                return (operators.tunnel_active(jobs.root, payload)
                        and operators.job_access(jobs.root.parent, actor, payload) == profile)
            except (OSError, ValueError):
                return False

        if not enabled():
            finish("INTERRUPTED", cleanup="not_started", error="SERVICE_STOPPED_OR_REVOKED")
            return
    prefix = bytearray() if delegation(payload["argv"]) else None
    retained = {"stdout": 0, "stderr": 0}
    capture = dict.fromkeys(retained, 0)
    guards = {name: OutputGuard() for name in retained}
    input_value = payload["stdin"]
    result_path = path / "outcome.json"
    control = start = None
    owner = None
    started = False
    stop_requested = None
    capture_error = None
    try:
        path.mkdir(mode=0o700)
        private_directory(path)
        control, start = os.pipe()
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
            # Native clients can preserve structured evidence in the existing Job directory.
            env["PROJECT_OS_JOB_EVIDENCE"] = str(path)
            env[methodology_store.PIN] = payload.get("methodology_version", methodology_store.OFFICIAL)
            env["LUCHTAR_MEMORY_BINDING"] = payload.get("memory_binding", "")
            for key in (ANDROID_FD, VISUAL_FD, "LUCHTAR_TERMINAL_AGENT", "INVOCATION_ID", "CONTROL_PLANE_API_KEY", "CONTROL_PLANE_TUNNEL_ID"):
                env.pop(key, None)
            directory = Path(job["cwd"])
            created = None
            if payload.get("create_cwd"):
                try:
                    created = jobs.prepare_cwd(ident, directory, payload["cwd_parent_identity"], enabled=enabled)
                except ValueError as exc:
                    finish("FAILED", cleanup="not_started", error=str(exc))
                    return
                if created is None:
                    active = enabled()
                    finish("CANCELLED" if active else "INTERRUPTED", cleanup="not_started",
                           error=None if active else "SERVICE_STOPPED_OR_REVOKED")
                    return
            inherited = (control,)
            producer = None
            target = payload.get("android_qa")
            grant = resolve_grant(jobs, job, target) if target is not None else None
            window = isinstance(grant, InstalledGrant)
            if "visual" in payload and not window:
                producer = resources.enter_context(attach_visual(jobs, ident, payload["visual"]))
                env[VISUAL_FD] = str(producer.fileno())
                inherited += (producer.fileno(),)
            android = None
            if "android_qa" in payload:
                def active():
                    return enabled() and not jobs.cancellation_requested(ident)

                viewer = (jobs, ident, payload["visual"]) if window and "visual" in payload else None
                selection = {k: v for k, v in target.items() if k not in ("receipt_id", "apk_id", "actions")}
                android = resources.enter_context(attach_android(selection, active, grant, viewer, path))
                env[ANDROID_FD] = str(android.fileno())
                inherited += (android.fileno(),)
            elif ruleset is not None and not profile:
                inherited += (ruleset,)
            if profile:
                from . import isolation
                env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
                command = isolation.owner_command(profile, job["cwd"], control, result_path, payload["argv"])
            else:
                command = [sys.executable, "-I", str(Path(__file__).with_name("process_owner.py")),
                           str(control), str(result_path), str(ruleset if ruleset is not None else -1),
                           *payload["argv"]]
            owner = subprocess.Popen(
                command,
                cwd=job["cwd"], env=env, stdin=stdinput, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, pass_fds=inherited, start_new_session=True)
            for client in (producer, android):
                if client is not None:
                    client.close()
            resources.enter_context(owner.stdout)
            resources.enter_context(owner.stderr)
            os.close(control)
            control = None
            process = identity(owner.pid)
            effective_cwd = os.readlink(f"/proc/{owner.pid}/cwd") if process is not None else None
            if process is not None and profile:
                process["isolated"] = True
            elif process is not None and enabled():
                record_boundary(path / "boundary.json", owner.pid)
            cwd_matches = True
            if created is not None and effective_cwd == str(directory):
                try:
                    cwd_matches = (stat.S_ISDIR(created.st_mode)
                                   and os.path.samestat(created, os.stat(f"/proc/{owner.pid}/cwd"))
                                   and os.path.samestat(created, directory.lstat())
                                   and not os.path.lexists(directory / ".git")
                                   and checkout_scope(directory) == directory)
                except OSError:
                    cwd_matches = False
            if (cwd_matches and process is not None and jobs.attach(ident, process, effective_cwd, enabled=enabled)
                    and not jobs.cancellation_requested(ident, timeout=WORKER_DB_TIMEOUT) and enabled()):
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
                busy_since = None
                cleanup_deadline = None if start is not None else time.monotonic() + 8
                while selector.get_map() or owner.poll() is None:
                    if start is not None and time.monotonic() >= next_check:
                        if owner.poll() is None:
                            stop_requested, busy_since = poll_stop(jobs, ident, enabled, busy_since)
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
                        chunk = os.read(key.fd, 16384)
                        if not chunk:
                            selector.unregister(key.fileobj)
                        name = key.data
                        guard = guards[name]
                        if guard.blocked:
                            continue
                        raw = guard.feed(chunk)
                        if guard.blocked:
                            capture[name] |= LOG_WITHHELD
                            logs[name].truncate(0)
                            if start is not None:
                                # Only this owner's control pipe requests cleanup of its process tree.
                                os.close(start)
                                start = None
                                stop_requested = "FAILED"
                                cleanup_deadline = time.monotonic() + 8
                            continue
                        if prefix is not None and name == "stdout" and len(prefix) < 1024:
                            prefix.extend(raw[:1024 - len(prefix)])
                        data = raw[:LOG_LIMIT - retained[name]]
                        if data:
                            written = logs[name].write(data)
                            retained[name] += written
                            if written != len(data):
                                capture[name] |= LOG_INCOMPLETE
                        if len(raw) != len(data):
                            capture[name] |= LOG_TRUNCATED
                for key in selector.get_map().values():
                    capture[key.data] |= LOG_INCOMPLETE
            for handle in logs.values():
                os.fsync(handle.fileno())
    except sqlite3.OperationalError as exc:
        if not database_busy(exc):
            raise
        if owner is None:
            finish("INTERRUPTED", cleanup="not_started", error="WORKER_DATABASE_BUSY")
            return
        # Retain ownership through cleanup even if attach or observation timed out.
        stop_requested = "INTERRUPTED"
        capture_error = "WORKER_DATABASE_BUSY"
        capture = {name: flags | LOG_INCOMPLETE for name, flags in capture.items()}
    except OSError as exc:
        uncertain = isinstance(exc, AndroidUnconfirmed)
        if owner is None:
            if uncertain:
                finish("INTERRUPTED", cleanup="not_started", error="ANDROID_PACKAGE_UNCONFIRMED")
            else:
                finish("FAILED", cleanup="not_started", error="START_ERRNO_" + str(exc.errno))
            return
        # Closing control below requests cleanup even when capture failed.
        stop_requested = "INTERRUPTED"
        capture_error = "ANDROID_PACKAGE_UNCONFIRMED" if uncertain else "CAPTURE_ERRNO_" + str(exc.errno)
        capture = {name: flags | LOG_INCOMPLETE for name, flags in capture.items()}
    finally:
        if control is not None:
            os.close(control)
        if start is not None:
            os.close(start)
    try:
        owner.wait(timeout=8)
    except subprocess.TimeoutExpired:
        pass  # A missing durable outcome keeps the launched slot reserved.
    result = outcome(result_path)
    if result is None:
        finish("INTERRUPTED", cleanup="unconfirmed" if started else "not_started",
               error="PROCESS_OWNER_LOST", truncated=tuple(capture.values()))
        return
    code = result["exit"]
    if not started and stop_requested is None:
        if jobs.cancellation_requested(ident):
            stop_requested = "CANCELLED"
        elif not enabled():
            stop_requested = "INTERRUPTED"
    final = stop_requested or ("SUCCEEDED" if code == 0 else "FAILED")
    error = result["error"]
    if final == "INTERRUPTED":
        error = capture_error or "SERVICE_STOPPED_OR_REVOKED"
    elif final == "FAILED" and any(guard.blocked for guard in guards.values()):
        error = "CREDENTIAL_OUTPUT_BLOCKED"
    elif final == "FAILED" and not started:
        error = "OWNER_OR_CWD_CHANGED_BEFORE_START"
    finish(final, agent_start=prefix, cleanup="confirmed" if started else "not_started", error=error,
           truncated=tuple(capture.values()), **recovered_result(result))


def run_pending(jobs, *, enabled):
    stopped = threading.Event()

    def active():
        return not stopped.is_set() and enabled()

    with exclusive_worker(jobs):
        recover(jobs)
        ruleset = None if os.environ.get("LUCHTAR_ADB_ISOLATION") == "0" else shared_ruleset()
        with ThreadPoolExecutor(max_workers=SLOT_LIMIT) as owners:
            pending = set()
            android_owner = None
            try:
                while True:
                    while len(pending) < SLOT_LIMIT and active():
                        job = jobs.claim(enabled=active, reserve_android=ruleset is None,
                                         android_busy=android_owner in pending)
                        if job is None:
                            break
                        if "android_qa" in json.loads(job["input"]):
                            if ruleset is None:
                                dispatch(jobs, job, active)
                                continue
                            # Keep the channel reserved through cleanup, even after input is erased.
                            android_owner = owners.submit(dispatch, jobs, job, active)
                            pending.add(android_owner)
                        else:
                            pending.add(owners.submit(dispatch, jobs, job, active, ruleset))
                    if not pending:
                        return
                    done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                    for future in done:
                        future.result()
                    if len(pending) < SLOT_LIMIT:
                        reconcile_unconfirmed(jobs)
            finally:
                stopped.set()

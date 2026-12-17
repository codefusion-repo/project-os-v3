"""Local-only maintenance of the one permanent Bridge checkout.

Never start, stop, rebind, grant access, or migrate state here. The operator
must first stop the exact supervised instance using its reviewed lifecycle.
Explicit fence/release operations change only the exact stopped unit definition
and reload the user manager, never start it. Run with host Python.
"""
import argparse
from contextlib import ExitStack, closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
from runpy import run_path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import uuid

INSTALL_REF = "refs/project-os/installed-v1"
INTEGRATED_REF = "refs/project-os/integrated-main-v1"
ORIGIN = "https://github.com/codefusion-repo/project-os-v3.git"
UNIT = "project-os-bridge.service"
BACKUP = ".venv-install.rollback"
ARCHIVE_PREFIX = ".venv-install.archive-"
GUARD = ".venv-install.guard"
ACTIVE = "active.json"
TRANSACTION = "transaction.json"
RECEIPT = ".project-os-bridge-install.json"
STATES = ("SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED")
PROPERTIES = ("Id", "LoadState", "FragmentPath", "DropInPaths",
              "NeedDaemonReload", "ActiveState", "UnitFileState", "Job",
              "MainPID", "ControlPID", "RefuseManualStart")
SAFE_PATH = re.compile(r"/[A-Za-z0-9_./-]+")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
BOOT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
INTERPRETER_FIELDS = ("dev", "ino", "uid", "mode", "size", "sha256")
OPT_INS = ("allow-browser",)
INSTALL_STAGES = ("installer_preflight", "installer_venv", "installer_source", "installer_bootstrap",
                  "installer_download", "installer_dependencies", "installer_wheel_build",
                  "installer_wheel_verify", "installer_project_install", "installer_regressions",
                  "installer_receipt", "installer_smoke")


class InstallFailure(RuntimeError):
    def __init__(self, stage, cause, rollback="none"):
        self.stage, self.cause, self.rollback = stage, cause, rollback
        super().__init__(stage)


def report_failure(stage, exc):
    rollback = "none"
    if isinstance(exc, InstallFailure):
        stage, exc, rollback = exc.stage, exc.cause, exc.rollback
    exit_code = "-"
    if isinstance(exc, subprocess.CalledProcessError):
        code = "COMMAND_FAILED"
        if type(exc.returncode) is int and -255 <= exc.returncode <= 255:
            exit_code = str(exc.returncode)
            if stage == "installer_launch" and 40 <= exc.returncode < 40 + len(INSTALL_STAGES):
                stage = INSTALL_STAGES[exc.returncode - 40]
    elif isinstance(exc, subprocess.TimeoutExpired):
        code = "COMMAND_TIMEOUT"
    elif isinstance(exc, PermissionError):
        code = "PERMISSION_DENIED"
    elif isinstance(exc, (OSError, sqlite3.Error)):
        code = "IO_ERROR"
    elif isinstance(exc, (ValueError, KeyError, TypeError)):
        code = "INVALID_DATA"
    else:
        code = "CHECK_FAILED"
    print(f"BRIDGE_DIAGNOSTIC {stage} {code} {exit_code} {rollback}", file=sys.stderr)


def directory(path, *, private=True):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("Canonical directory required")
    info = path.lstat()
    mask = 0o077 if private else 0o022
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & mask:
        raise PermissionError("Unsafe directory")
    return info


def file_info(path, *, limit=None):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077
            or (limit is not None and info.st_size > limit)):
        raise PermissionError("Unsafe private file")
    return info


@contextmanager
def lock(path):
    directory(path.parent)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise PermissionError("Unsafe maintenance lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def git(kit, *args, input=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.check_output(["/usr/bin/git", "-C", str(kit), "-c", "core.hooksPath=/dev/null",
                                    "-c", "core.fsmonitor=false", "-c", "http.followRedirects=false", *args],
                                   env=env, stderr=subprocess.DEVNULL, text=True, input=input, timeout=45).strip()


def verify_checkout(kit, sha):
    directory(kit, private=False)
    directory(kit / ".git", private=False)
    directory(kit / "local-bridge", private=False)
    keys = git(kit, "config", "--local", "--name-only", "--list").lower().splitlines()
    if (any(key.startswith(("url.", "include.", "includeif.", "http.", "filter.")) for key in keys)
            or any(not row.startswith("H ") for row in git(kit, "ls-files", "-v").splitlines())):
        raise ValueError("Unexpected Git configuration or index flags")
    if not SHA.fullmatch(sha) or git(kit, "rev-parse", "HEAD") != sha:
        raise ValueError("HEAD mismatch.")
    if (git(kit, "rev-parse", "--show-toplevel") != str(kit)
            or git(kit, "config", "--local", "--get-all", "remote.origin.url") != ORIGIN):
        raise ValueError("Unexpected origin.")
    if git(kit, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("Dirty checkout; preserved.")
    for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG"):
        if os.path.lexists(kit / ".git" / name):
            raise ValueError("Git operation in progress")
    # Do not allow tracked files under the maintenance paths, even if ignored.
    for path in ("local-bridge/.venv", "local-bridge/" + BACKUP, "local-bridge/" + GUARD,
                 "local-bridge/" + ARCHIVE_PREFIX + "*"):
        if git(kit, "ls-files", "--", path):
            raise ValueError("Runtime path tracked in Git")


def unit_text(root, python):
    # Keep identical to service_setup.render_unit; regression tested against it.
    return f"""[Unit]
Description=Project OS Local Bridge
After=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=3

[Service]
Type=simple
ExecStart={python} -I -m project_os_bridge.supervised --root {root}
UMask=0077
KillMode=mixed
TimeoutStopSec=120
Restart=no
NoNewPrivileges=yes
TasksMax=1024

[Install]
WantedBy=default.target
"""


def fenced_unit_text(root, python):
    # The lifecycle rejects the changed definition. Even dependency
    # activation cannot run Bridge: the only ExecStart is a failing command.
    return unit_text(root, python).replace(
        "StartLimitBurst=3\n", "StartLimitBurst=3\nRefuseManualStart=yes\n").replace(
        f"ExecStart={python} -I -m project_os_bridge.supervised --root {root}\n",
        f"# Maintenance binding: {python}\nExecStart=/usr/bin/false\n")


def systemctl(*args, call=subprocess.run):
    uid = os.getuid()
    runtime = f"/run/user/{uid}"
    return call(["/usr/bin/systemctl", "--user", "--no-pager", *args],
                env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
                     "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus"},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=30, check=False)


def check_unit(root, python, call=subprocess.run, *, fenced=False, pending_reload=False):
    if not SAFE_PATH.fullmatch(str(root)) or not SAFE_PATH.fullmatch(str(python)):
        raise ValueError("Unsupported unit paths")
    if (python.name != "python" or python.parent.name != "bin"
            or python.parent.parent.name != ".venv"
            or python.parent.parent.parent.name != "local-bridge"):
        raise ValueError("Expected exact reviewed Bridge Python path")
    unit = root / "service" / UNIT
    file_info(unit, limit=8192)
    expected = fenced_unit_text(root, python) if fenced else unit_text(root, python)
    if unit.read_text(encoding="utf-8") != expected:
        raise PermissionError("Unexpected prepared unit")
    result = systemctl("show", "--all", *("--property=" + p for p in PROPERTIES), UNIT, call=call)
    fields = {}
    for line in result.stdout.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in PROPERTIES or key in fields:
            raise RuntimeError("Invalid unit status")
        fields[key] = value
    if (result.returncode or set(fields) != set(PROPERTIES)
            or fields["Id"] != UNIT or fields["LoadState"] != "loaded"
            or not fields["FragmentPath"] or Path(fields["FragmentPath"]).resolve(strict=True) != unit
            or fields["DropInPaths"]
            or (fields["NeedDaemonReload"] != "no" and not
                (pending_reload and fields["NeedDaemonReload"] == "yes"))
            or (fields["RefuseManualStart"] != ("yes" if fenced else "no") and not
                (pending_reload and fields["NeedDaemonReload"] == "yes"
                 and fields["RefuseManualStart"] in ("yes", "no")))
            or fields["ActiveState"] != "inactive" or fields["UnitFileState"] not in ("linked", "disabled")
            or fields["Job"] not in ("", "0") or fields["MainPID"] != "0" or fields["ControlPID"] != "0"):
        raise RuntimeError("Exact unit must be stopped, linked, disabled and quiescent")
    return fields


def write_unit(root, python, *, fenced):
    unit = root / "service" / UNIT
    data = fenced_unit_text(root, python) if fenced else unit_text(root, python)
    fd, name = tempfile.mkstemp(prefix=".maintenance-unit-", dir=unit.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, unit)
        sync_directory(unit.parent)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def reload_unit(root, python, fenced, call=subprocess.run):
    if systemctl("daemon-reload", call=call).returncode:
        raise RuntimeError("Unit reload unconfirmed")
    check_unit(root, python, call, fenced=fenced)


def fence_unit(root, python, call=subprocess.run):
    unit = root / "service" / UNIT
    file_info(unit, limit=8192)
    fenced = unit.read_text(encoding="utf-8") == fenced_unit_text(root, python)
    check_unit(root, python, call, fenced=fenced, pending_reload=True)
    if not fenced:
        write_unit(root, python, fenced=True)
    reload_unit(root, python, True, call)


def release_unit(root, python, call=subprocess.run):
    check_unit(root, python, call, fenced=True)
    write_unit(root, python, fenced=False)
    reload_unit(root, python, False, call)


def check_jobs(state):
    db = state / "jobs.sqlite3"
    file_info(db)
    # A lingering journal may require recovery, which maintenance must not do.
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(db) + suffix):
            raise RuntimeError("SQLite recovery or active connection possible")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        core = Path(__file__).resolve().parents[1] / "src/project_os_bridge/core.py"
        run_path(str(core))["verify_jobs_schema"](conn)
        marks = ",".join("?" for _ in STATES)
        if conn.execute(f"SELECT 1 FROM jobs WHERE state IS NULL OR state NOT IN ({marks}) LIMIT 1",
                        STATES).fetchone():
            raise RuntimeError("Pending or unknown jobs")
        if conn.execute("SELECT 1 FROM jobs WHERE cleanup='unconfirmed' LIMIT 1").fetchone():
            raise RuntimeError("Unconfirmed process cleanup")


def suspended_request(root, request_id, *, recovering=False):
    """Authorize only the active runner's exact, still-suspended opt-ins."""
    state = root / "state"
    record = private_json(root / "service/maintenance/active.json", 16384)
    expected_state = "LOCAL_RECOVERY_REQUIRED" if recovering else "RUNNING"
    if (record["request"]["id"] != request_id or record["state"] != expected_state
            or type(record["flags"]) is not list or OPT_INS[0] not in record["flags"]
            or not set(record["flags"]) <= set(OPT_INS)
            or len(set(record["flags"])) != len(record["flags"])):
        raise PermissionError("Unexpected maintenance record")
    marker = state / "allow-remote-maintenance"
    if file_info(marker, limit=0).st_size != 0:
        raise PermissionError("Maintenance admission changed")
    token = ("maintenance:" + request_id + "\n").encode("ascii")
    for name in OPT_INS:
        path = state / name
        if name in record["flags"]:
            file_info(path, limit=len(token))
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                if stream.read(len(token) + 1) != token:
                    raise PermissionError("Suspended opt-in changed")
        elif os.path.lexists(path):
            raise PermissionError("Unexpected opt-in")
    return record


@contextmanager
def maintenance(root, bound_python, *, action, request_id=None):
    directory(root)
    if any(os.path.lexists(p / ".git") for p in (root, *root.parents)):
        raise PermissionError("Instance must be outside Git")
    state, service = root / "state", root / "service"
    directory(state)
    directory(service)
    with ExitStack() as stack:
        # Same locks as the integrated lifecycle, supervisor, HTTP and worker.
        fds = []
        for path in (Path(f"/run/user/{os.getuid()}") / "project-os-bridge-lifecycle.lock",
                     service / "supervisor.lock", state / "http-service.lock", state / "worker.lock"):
            fds.append(stack.enter_context(lock(path)))
        # Load the stdlib guard from the reviewed checkout, outside the venv.
        guard = Path(__file__).resolve().parents[1] / "src/project_os_bridge/maintenance_guard.py"
        run_path(str(guard))["require_no_local_recovery"](root)
        if action in ("fence", "recover"):
            unit = service / UNIT
            file_info(unit, limit=8192)
            check_unit(root, bound_python, fenced=unit.read_text(encoding="utf-8") ==
                       fenced_unit_text(root, bound_python), pending_reload=True)
        else:
            check_unit(root, bound_python, fenced=True)
        for name in OPT_INS if request_id is None or action == "recover" else ():
            if os.path.lexists(state / name):
                raise PermissionError("Browser access must be disconnected")
        if request_id is not None and action != "recover":
            suspended_request(root, request_id, recovering=action == "recover-release")
        check_jobs(state)
        yield tuple(fds)


def validate_venv(path):
    directory(path)
    file_info(path / "pyvenv.cfg", limit=8192)
    directory(path / "bin", private=False)
    executable = path / "bin/python"
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("Incomplete virtual environment")


def interpreter_identity(venv, *, executable=None):
    # Use relative labels inside the venv: a backup rename must not change
    # the recorded identity. Never execute a relocated interpreter.
    def label(path):
        return ("venv:" + str(path.relative_to(venv)) if venv is not None and path.is_relative_to(venv)
                else "host:" + str(path))

    def parent_policy(item, info, in_venv):
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()):
            raise PermissionError("Unsafe host interpreter parent")
        if info.st_mode & 0o022:
            # A root-owned sticky ancestor of the canonical private venv
            # (e.g. /tmp in tests) protects existing trusted-owned children.
            # Each child is checked before following it. Never extend this
            # exception to host interpreter paths or directories in the venv.
            if not (in_venv and item != venv and venv.is_relative_to(item)
                    and info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
                raise PermissionError("Unsafe host interpreter parent")

    path = venv / "bin/python" if executable is None else executable
    links = []
    seen = set()
    while True:
        if path.anchor != "/" or ".." in path.parts or len(path.parts) < 2:
            raise ValueError("Absolute interpreter path required without traversal")
        in_venv = venv is not None and path.is_relative_to(venv)
        parent = Path("/")
        parent_policy(parent, parent.lstat(), in_venv)
        # Inspect each lexical component before traversing it. On every
        # directory or file link, restart at root for the destination chain.
        parts = path.parts[1:]
        for index, part in enumerate(parts):
            actual = parent / part
            info = actual.lstat()
            remaining = parts[index + 1:]
            if stat.S_ISLNK(info.st_mode):
                if info.st_uid not in (0, os.getuid()):
                    raise PermissionError("Untrusted interpreter owner")
                if remaining and in_venv:
                    if actual == venv:
                        raise ValueError("Canonical directory required")
                    raise PermissionError("Unexpected venv interpreter parent link")
                if actual in seen:
                    raise ValueError("Interpreter link cycle")
                if len(links) >= 16:
                    raise ValueError("Interpreter link limit exceeded")
                seen.add(actual)
                target = os.readlink(actual)
                target_path = Path(target)
                if (".." in target_path.parts or target_path.anchor not in ("", "/")
                        or (not remaining and target.rsplit("/", 1)[-1] in ("", "."))):
                    raise ValueError("Unsupported interpreter link traversal")
                next_path = target_path if target_path.is_absolute() else parent / target_path
                path = next_path.joinpath(*remaining)
                if (venv is not None and path.is_relative_to(venv)
                        and (target_path.is_absolute() or not actual.is_relative_to(venv))):
                    raise ValueError("Absolute or external link into relocated venv")
                links.append({"path": label(actual), "resolved_parent": label(parent),
                              "target": target, "uid": info.st_uid})
                break
            if remaining:
                parent_policy(actual, info, in_venv)
                parent = actual
                continue
            if info.st_uid not in (0, os.getuid()):
                raise PermissionError("Untrusted interpreter owner")
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o6022
                    or not info.st_mode & 0o111 or info.st_size > 128 * 1024 * 1024):
                raise PermissionError("Unsafe interpreter executable")
            fd = os.open(actual, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if before != info:
                    raise RuntimeError("Interpreter changed during inspection")
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
                if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise RuntimeError("Interpreter changed during inspection")
            return {"links": links, "path": label(actual), "resolved": label(actual),
                    "dev": info.st_dev, "ino": info.st_ino, "uid": info.st_uid,
                    "mode": stat.S_IMODE(info.st_mode), "size": info.st_size, "sha256": digest}


def host_interpreter_identity(executable=None):
    # Same policy as the installed venv target, before creating a journal or
    # moving the previous environment. Do not resolve away launcher links.
    return interpreter_identity(None, executable=Path(sys.executable) if executable is None else executable)


def validated_host_python(expected):
    # Revalidate the original launcher and canonical target, and bind both
    # to the running coordinator. The trusted root/current UID boundary
    # excludes concurrent mutation by those principals.
    if host_interpreter_identity() != expected:
        raise RuntimeError("Host interpreter identity changed")
    canonical = Path(expected["resolved"].removeprefix("host:"))
    current = host_interpreter_identity(canonical)
    if current["links"] or any(current[key] != expected[key] for key in INTERPRETER_FIELDS):
        raise RuntimeError("Host interpreter identity changed")
    running = os.stat("/proc/self/exe")
    if (running.st_dev, running.st_ino, running.st_uid, stat.S_IMODE(running.st_mode), running.st_size) != (
            expected["dev"], expected["ino"], expected["uid"], expected["mode"], expected["size"]):
        raise RuntimeError("Running host interpreter identity mismatch")
    return canonical


def build_runner():
    expected = host_interpreter_identity()
    validated_host_python(expected)

    def run(kit, sha, wheel, active, tx, fds):
        launch_build(kit, sha, wheel, active, tx, fds, host=expected)

    return run


def identity(path):
    # Bind the directory inode and receipt/config bytes without executing a
    # relocated interpreter. Not tamper resistance against the trusted UID.
    interpreter = interpreter_identity(path)
    validate_venv(path)
    st = path.lstat()
    receipt = path / RECEIPT
    value = None
    if os.path.lexists(receipt):
        value = private_json(receipt, 1024)
        if (not isinstance(value, dict) or set(value) != {"sha", "wheel_sha256"}
                or not isinstance(value["sha"], str) or not SHA.fullmatch(value["sha"])
                or not isinstance(value["wheel_sha256"], str) or not DIGEST.fullmatch(value["wheel_sha256"])):
            raise ValueError("Invalid previous installation receipt")
    return {"dev": st.st_dev, "ino": st.st_ino,
            "config_sha256": hashlib.sha256((path / "pyvenv.cfg").read_bytes()).hexdigest(),
            "receipt": value, "interpreter": interpreter}


def prior_identity(venv, bound_python, previous_sha, previous_wheel):
    if not SHA.fullmatch(previous_sha or "") or not DIGEST.fullmatch(previous_wheel or ""):
        raise ValueError("Reviewed previous SHA and wheel required")
    bound_venv = bound_python.parent.parent
    previous = identity(venv)
    expected = {"sha": previous_sha, "wheel_sha256": previous_wheel}
    if bound_venv != venv or previous["receipt"] != expected:
        raise ValueError("Previous runtime receipt or binding mismatch")
    return {"identity": previous, "reviewed": expected}


def validate_receipt(venv, sha, wheel):
    path = venv / RECEIPT
    if private_json(path, 1024) != {"sha": sha, "wheel_sha256": wheel}:
        raise ValueError("Installation receipt mismatch")


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def move(source, target):
    if os.path.lexists(target):
        raise FileExistsError("Maintenance destination already exists")
    source.rename(target)
    sync_directory(source.parent)
    if source.parent != target.parent:
        sync_directory(target.parent)


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def group_busy(group, boot):
    if group is None:
        return False
    if type(group) is not int or group <= 1 or not isinstance(boot, str):
        raise ValueError("Invalid writer identity")
    if boot != boot_id():
        return False  # no processes survive a kernel reboot
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    return True  # includes zombies / PID reuse: block conservatively


def no_writers(tx):
    if group_busy(tx["group"], tx["boot"]):
        raise RuntimeError("Installation process group still exists")


def read_json(path):
    file_info(path, limit=16384)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid transaction")
    return data


def save_json(path, data):
    fd, name = tempfile.mkstemp(prefix=".txn-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        sync_directory(path.parent)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


@contextmanager
def checkout_guard(kit):
    parent = kit / "local-bridge"
    directory(parent, private=False)
    guard = parent / GUARD
    try:
        guard.mkdir(mode=0o700)
    except FileExistsError:
        pass
    directory(guard)
    with lock(guard / "lock") as fd:
        yield guard, fd


def new_transaction(venv, sha, wheel, prior=None, root=None):
    return {"format": 1, "path": str(venv), "sha": sha, "wheel": wheel,
            "prior": prior, "candidate_identity": None, "root": str(root) if root is not None else None,
            "phase": "prepared", "group": None, "boot": boot_id()}


def verify_transaction(tx, venv, sha, root=None):
    if (set(tx) != {"format", "path", "sha", "wheel", "prior", "candidate_identity", "root", "phase", "group", "boot"}
            or type(tx["format"]) is not int or tx["format"] != 1
            or tx["path"] != str(venv) or tx["sha"] != sha or not SHA.fullmatch(sha)
            or tx["root"] != (str(root) if root is not None else None)
            or not isinstance(tx["boot"], str) or not BOOT.fullmatch(tx["boot"])
            or tx["phase"] not in ("prepared", "writing", "installed", "restoring", "restored")
            or (tx["wheel"] is not None and (not isinstance(tx["wheel"], str)
                                             or not DIGEST.fullmatch(tx["wheel"])))):
        raise ValueError("Transaction identity mismatch")
    no_writers(tx)


def launch_build(kit, sha, wheel, active, tx, fds, *, host):
    # The session leader waits for a byte until the group identity is durable.
    # If the coordinator dies before that, EOF prevents any installation.
    # If it dies later, inherited flock descriptions and the recorded process
    # group fence recovery. Reviewed build descendants must not daemonize or
    # leave the session/process group; this is not a sandbox against same UID.
    host_python = validated_host_python(host)
    expected_host = json.dumps({key: host[key] for key in INTERPRETER_FIELDS}, sort_keys=True)
    reader, writer = os.pipe()
    child = None
    try:
        cmd = ["/bin/bash", "-c",
               'IFS= read -r -n 1 -u "$1" permit && [ "$permit" = Y ] || exit 1; '
               'shift; exec /bin/bash "$@"',
               "bridge-build", str(reader), str(kit / "local-bridge/scripts/install-build.sh"),
               str(fds[0]), str(host_python), expected_host, sha]
        if wheel is not None:
            cmd.append(wheel)
        child = subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 pass_fds=(*fds, reader))
        os.close(reader)
        reader = None
        tx.update(group=child.pid, boot=boot_id(), phase="writing")
        save_json(active, tx)
        os.write(writer, b"Y")
    finally:
        os.close(writer)
        if reader is not None:
            os.close(reader)
    code = child.wait()
    no_writers(tx)
    if code:
        raise subprocess.CalledProcessError(code, cmd[:1])


def validate_prior(prior, venv, path, bound_python):
    if (not isinstance(prior, dict) or set(prior) != {"identity", "reviewed"}
            or identity(path) != prior["identity"] or bound_python != venv / "bin/python"
            or prior["identity"]["receipt"] != prior["reviewed"]):
        raise ValueError("Rollback identity mismatch")


def finish(active, tx, backup=None):
    if backup is not None:
        save_json(backup / TRANSACTION, tx)
    active.unlink()
    sync_directory(active.parent)



def private_json(path, limit=256 * 1024):
    directory(path.parent)
    expected = file_info(path, limit=limit)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != (
                expected.st_dev, expected.st_ino, expected.st_size, expected.st_mtime_ns):
            raise RuntimeError("Private file changed")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(limit + 1)
        current = file_info(path, limit=limit)
        if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
                info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) or len(raw) > limit:
            raise RuntimeError("Private file changed")
    finally:
        os.close(fd)

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate JSON key")
            value[key] = item
        return value

    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("Invalid JSON object")
    return data


def require_production_revision(kit, target):
    if not isinstance(target, str) or not SHA.fullmatch(target):
        raise ValueError("Invalid production revision")
    source = git(kit, "show", target + ":local-bridge/src/project_os_bridge/core.py")
    if "PRODUCTION_STATE_SCHEMA = 1" not in source.splitlines():
        raise PermissionError("Incompatible production state schema")


def restore(venv, backup, active, sha, bound_python, root=None):
    tx = private_json(active if os.path.lexists(active) else backup / TRANSACTION, 16384)
    verify_transaction(tx, venv, sha, root)
    prior = tx["prior"]
    if prior is None:
        raise ValueError("Initial installation has no rollback")
    no_rollback_mounts(venv, backup)
    if not os.path.lexists(backup):
        # The journal precedes creation of the slot and the first rename.
        validate_prior(prior, venv, venv, bound_python)
        backup.mkdir(mode=0o700)
    directory(backup)
    previous, candidate = backup / "previous", backup / "candidate"
    if os.path.lexists(candidate):
        directory(candidate)
    previous_present = os.path.lexists(previous)
    if previous_present:
        validate_prior(prior, venv, previous, bound_python)
        if os.path.lexists(venv):
            directory(venv)
            if os.path.lexists(candidate):
                raise ValueError("Ambiguous candidate paths")
            if tx["candidate_identity"] is not None and identity(venv) != tx["candidate_identity"]:
                raise ValueError("Candidate identity mismatch")
    else:
        validate_prior(prior, venv, venv, bound_python)
    tx["phase"] = "restoring"
    save_json(active, tx)
    if previous_present:
        if os.path.lexists(venv):
            move(venv, candidate)
        move(previous, venv)
    validate_prior(prior, venv, venv, bound_python)
    # A prior rename may be visible after power loss or a failed directory sync.
    sync_directory(backup)
    sync_directory(venv.parent)
    tx["phase"] = "restored"
    finish(active, tx, backup)


def validate_backup(venv, backup, bound_python, root):
    # A superseded slot is immutable history. It never participates in a
    # chain of executable fallback versions or has to move a second time.
    directory(backup)
    tx = private_json(backup / TRANSACTION, 16384)
    return validate_completed(venv, backup, tx["sha"], bound_python, root)


def replace(kit, sha, wheel, guard, fds, bound_python,
            previous_sha, previous_wheel, run=None, root=None):
    if run is None:
        run = build_runner()
    venv = kit / "local-bridge" / ".venv"
    backup = venv.parent / BACKUP
    active = guard / ACTIVE
    if os.path.lexists(active):
        raise FileExistsError("Unresolved maintenance")
    require_production_revision(kit, sha)
    require_production_revision(kit, previous_sha)
    prior = prior_identity(venv, bound_python, previous_sha, previous_wheel)
    if os.path.lexists(backup):
        completed = validate_backup(venv, backup, bound_python, root)
        move(backup, backup.with_name(ARCHIVE_PREFIX + completed["sha"] + "-" + uuid.uuid4().hex))
    # A cut after archiving leaves the current runtime intact. After the
    # journal is durable, only this attempt can change its runtime path.
    sync_directory(venv.parent)
    tx = new_transaction(venv, sha, wheel, prior, root)
    save_json(active, tx)
    stage = "installer_launch"
    try:
        backup.mkdir(mode=0o700)
        sync_directory(backup.parent)
        move(venv, backup / "previous")
        run(kit, sha, wheel, active, tx, fds)
        stage = "candidate_validation"
        no_writers(tx)
        validate_venv(venv)
        validate_receipt(venv, sha, wheel)
        tx["candidate_identity"] = identity(venv)
    except BaseException as original:
        try:
            restore(venv, backup, active, sha, bound_python, root)
        except Exception:
            if isinstance(original, Exception):
                raise InstallFailure(stage, original, "restore_unconfirmed") from None
            raise
        print("BRIDGE VENV PHYSICALLY RESTORED; prior runtime requires start review", flush=True)
        if isinstance(original, Exception):
            raise InstallFailure(stage, original, "restored") from None
        raise
    tx["phase"] = "installed"
    finish(active, tx, backup)
    print("BRIDGE UPGRADE PASS; previous venv retained offline; unit remains fenced", flush=True)


def initial_transaction(venv, journal, sha, wheel):
    if os.path.lexists(venv.parent / BACKUP) or any(venv.parent.glob(ARCHIVE_PREFIX + "*")):
        raise RuntimeError("Retained maintenance backup")
    if not os.path.lexists(journal):
        return None
    tx = private_json(journal, 16384)
    verify_transaction(tx, venv, sha)
    if (tx["prior"] is not None or tx["wheel"] != wheel or tx["candidate_identity"] is not None
            or tx["phase"] not in ("prepared", "writing")):
        raise ValueError("Operation must match the original initial installation")
    return tx


def initial_candidate_receipt(venv, sha, wheel):
    directory(venv)
    try:
        receipt = private_json(venv / RECEIPT, 1024)
    except (FileNotFoundError, ValueError):
        # The build may have stopped before publishing a complete receipt.
        return None
    if receipt != {"sha": sha, "wheel_sha256": wheel}:
        raise ValueError("Existing bridge receipt preserved")
    return receipt


def initial_install(kit, sha, wheel, guard, fd, run=None):
    if run is None:
        run = build_runner()
    venv = kit / "local-bridge" / ".venv"
    active = guard / ACTIVE
    tx = initial_transaction(venv, active, sha, wheel)
    if tx is not None:
        no_rollback_mounts(venv)
        if os.path.lexists(venv) and initial_candidate_receipt(venv, sha, wheel) is None:
            move(venv, guard / ("candidate-" + uuid.uuid4().hex))
        # Confirm prior renames even if their fsync was interrupted.
        sync_directory(venv.parent)
        sync_directory(guard)
    if os.path.lexists(venv):
        observed = identity(venv)["receipt"]
        if (observed is None or observed["sha"] != sha
                or (wheel is not None and observed["wheel_sha256"] != wheel)):
            raise ValueError("Existing bridge environment preserved.")
        if tx is not None:
            sync_directory(venv)
            finish(active, tx)
        print("BRIDGE INSTALL ALREADY VERIFIED; existing runtime preserved.", flush=True)
        return
    if tx is None:
        tx = new_transaction(venv, sha, wheel)
        save_json(active, tx)
    try:
        run(kit, sha, wheel, active, tx, (fd,))
    except Exception as exc:
        raise InstallFailure("installer_launch", exc) from None
    no_writers(tx)
    observed = identity(venv)["receipt"]
    if observed is None or observed["sha"] != sha or (wheel is not None and observed["wheel_sha256"] != wheel):
        raise ValueError("Installation receipt mismatch")
    sync_directory(venv)
    sync_directory(venv.parent)
    finish(active, tx)
    print("BRIDGE INSTALL PASS; TUI available; no service started.", flush=True)


def retire_initial_install(kit, sha, wheel, guard):
    if not DIGEST.fullmatch(wheel or "") or kit != Path.home() / ".local/share/luchtar":
        raise ValueError("Managed installation and original wheel digest required")
    local = run_path(str(kit / "tools/project_local.py"))
    if local["managed_revision"](kit) != sha or local["canonical_main"]() == sha:
        raise ValueError("Expected an obsolete managed installation")
    # The managed service and its data require this instance. Its presence
    # excludes retirement even if the runtime or unit is now unavailable.
    if os.path.lexists(Path.home() / ".project-os-bridge"):
        raise RuntimeError("Existing Bridge instance preserved")

    venv = kit / "local-bridge/.venv"
    active = guard / ACTIVE
    archived = guard / f"retired-{sha}-{wheel}.json"
    candidate = guard / f"candidate-{sha}-{wheel}"
    pending = os.path.lexists(active)
    if pending and os.path.lexists(archived):
        raise ValueError("Conflicting initial journals")
    tx = initial_transaction(venv, active if pending else archived, sha, wheel)
    if tx is None or (tx["phase"] == "prepared") != (tx["group"] is None):
        raise ValueError("Expected the exact initial journal")

    no_rollback_mounts(venv, candidate)
    present = os.path.lexists(venv)
    moved = os.path.lexists(candidate)
    if (present and (moved or not pending)) or ((present or moved) and tx["phase"] != "writing"):
        raise ValueError("Conflicting initial candidate")
    for path, exists in ((venv, present), (candidate, moved)):
        if exists:
            initial_candidate_receipt(path, sha, wheel)
    if present:
        move(venv, candidate)
    else:
        # Confirm any interrupted rename before releasing the journal barrier.
        sync_directory(venv.parent)
        sync_directory(guard)
    if pending:
        move(active, archived)
    print("BRIDGE INITIAL INSTALL RETIRED; archived evidence preserved; update the distribution normally.")


@contextmanager
def ui_installation_lock(kit):
    fd = os.open(kit / ".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def approved_direct_install(kit, sha, wheel, *, initial):
    if initial and wheel is not None or not initial and not DIGEST.fullmatch(wheel or ""):
        raise ValueError("Initial install selects the CI wheel; upgrade requires its exact digest")
    if kit != Path.home() / ".local/share/luchtar":
        raise PermissionError("Managed installation required")
    keys = git(kit, "config", "--local", "--name-only", "--list").splitlines()
    if any(key.startswith(("url.", "include.", "includeif.", "http.", "filter.")) for key in keys):
        raise PermissionError("Unexpected Git transport configuration")
    require_production_revision(kit, sha)
    helper = run_path(str(kit / "tools/project_local.py"))
    installed = helper["managed_revision"](kit)
    if not installed or initial and installed != sha:
        raise PermissionError("Managed installation receipt mismatch")
    approved = helper["approved_bootstrap"](sha)
    if not initial and approved != wheel:
        raise ValueError("Unapproved CI wheel digest")
    # The transport must independently resolve the same main as the CI API.
    if git(kit, "ls-remote", "--exit-code", ORIGIN, "refs/heads/main") != f"{sha}\trefs/heads/main":
        raise ValueError("Main moved")
    return approved


def check_release(kit, sha, guard, bound_python, root=None):
    try:
        (guard / ACTIVE).lstat()
    except FileNotFoundError:
        pass
    else:
        raise RuntimeError("Unresolved maintenance")
    venv = kit / "local-bridge/.venv"
    backup = venv.parent / BACKUP
    tx = None
    if os.path.lexists(backup):
        tx = validate_completed(venv, backup, sha, bound_python, root)
    else:
        installed = identity(venv)["receipt"]
        if bound_python != venv / "bin/python" or installed is None or installed["sha"] != sha:
            raise ValueError("Released runtime is unverified")
    sync_directory(venv.parent)
    return tx


def validate_completed(venv, backup, sha, bound_python, root):
    directory(backup)
    tx = private_json(backup / TRANSACTION, 16384)
    verify_transaction(tx, venv, sha, root)
    no_rollback_mounts(venv, backup)
    previous, candidate = backup / "previous", backup / "candidate"
    if tx["phase"] == "installed":
        if os.path.lexists(candidate):
            raise ValueError("Ambiguous installed rollback")
        validate_receipt(venv, sha, tx["wheel"])
        if identity(venv) != tx["candidate_identity"]:
            raise ValueError("Candidate identity mismatch")
        validate_prior(tx["prior"], venv, backup / "previous", bound_python)
    elif tx["phase"] == "restored":
        if os.path.lexists(previous):
            raise ValueError("Ambiguous restored rollback")
        if os.path.lexists(candidate):
            directory(candidate)
        validate_prior(tx["prior"], venv, venv, bound_python)
    else:
        raise RuntimeError("Incomplete maintenance")
    return tx


def no_rollback_mounts(*paths):
    # ismount alone misses same-filesystem bind mounts and mounted descendants.
    with open("/proc/self/mountinfo", "rb") as mounts:
        for line in mounts:
            name = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), line.split()[4])
            mount = Path(os.fsdecode(name))
            if any(mount == path or path in mount.parents for path in paths):
                raise RuntimeError("Rollback mount present")


def verify_failed_restore(kit, sha, guard, bound_python, root, request_id):
    record = suspended_request(root, request_id, recovering=True)
    req = record["request"]
    if (record["stage"] != "installing" or req["action"] != "update"
            or req["target_sha"] != sha or req["expected_sha"] != record["previous"]["sha"]):
        raise PermissionError("Unexpected failed update")
    tx = check_release(kit, sha, guard, bound_python, root)
    if (tx is None or tx["phase"] != "restored" or tx["wheel"] != req["wheel_sha256"]
            or tx["prior"]["reviewed"] != record["previous"]):
        raise RuntimeError("Exact prior runtime restore is unconfirmed")


def distribution_refs(kit, target):
    bound = git(kit, "show-ref", "--verify", "--hash", INSTALL_REF)
    integrated = git(kit, "show-ref", "--verify", "--hash", INTEGRATED_REF)
    launcher = git(kit, "ls-tree", bound, "--", "tools/launcher.py")
    if (bound not in git(kit, "rev-list", "--first-parent", integrated).splitlines()
            or bound not in git(kit, "rev-list", "--first-parent", target).splitlines()
            or not launcher.startswith(("100644 blob ", "100755 blob "))
            or os.path.lexists(kit / ".git/project-os-ui-pending")):
        raise PermissionError("Unexpected distribution binding")
    return bound, integrated


def distribution_ui(kit, sha):
    # The coordinator is loaded from an accredited checkout. Load these
    # helpers as Git blobs as well, including when UI/wheel paths are absent.
    helper = run_path(str(kit / "tools/project_local.py"))
    relative = "local-bridge/src/project_os_bridge/distribution.py"
    filename = str(kit / relative)
    scope = {"__name__": "distribution", "__file__": filename}
    source = helper["git_document"](kit, sha, relative, isolated=True)
    exec(compile(source, filename, "exec"), scope)
    return scope["load_blob"](kit, sha, scope["UI"])


def local_restore(kit, guard, bound_python, root, request_id):
    record = private_json(root / "service/maintenance/active.json", 16384)
    req = record["request"]
    if (record["state"] != "LOCAL_RECOVERY_REQUIRED" or OPT_INS[0] not in record["flags"]
            or req["id"] != request_id
            or req["expected_sha"] != record["previous"]["sha"]):
        raise PermissionError("Unexpected local recovery request")
    venv = kit / "local-bridge/.venv"
    backup, active = venv.parent / BACKUP, guard / ACTIVE
    if req["action"] == "rollback":
        stage = record["stage"]
        before_restore = stage in ("quiescing", "stopped", "fenced")
        if not before_restore and stage not in ("restoring", "starting"):
            raise RuntimeError("Rollback runtime state is unconfirmed")
        head = req["expected_sha"]
        bound, _ = distribution_refs(kit, head)
        if bound != head or git(kit, "rev-parse", "HEAD") != head:
            raise PermissionError("Unverified rollback checkout")
        require_production_revision(kit, req["target_sha"])
        try:
            active.lstat()
        except FileNotFoundError:
            interrupted = False
            tx = validate_completed(venv, backup, head, bound_python, root)
            # The installed transaction proves both the live candidate and
            # its untouched predecessor before any physical restore.
            if (before_restore and tx["phase"] != "installed"
                    or stage == "starting" and tx["phase"] == "installed"):
                raise RuntimeError("Rollback runtime state is unconfirmed")
        else:
            if stage != "restoring":
                raise RuntimeError("Unexpected restore journal outside rollback")
            interrupted = True
            directory(backup)
            tx = private_json(active, 16384)
            verify_transaction(tx, venv, head, root)
            if tx["phase"] != "restoring":
                raise RuntimeError("Unexpected rollback phase")
            no_rollback_mounts(venv, backup)
            # restore() verifies the predecessor at either location. Bind the
            # displaced runtime too, including the gap between the two renames.
            candidate = backup / "candidate"
            if os.path.lexists(backup / "previous"):
                check_unit(root, bound_python, fenced=True)
                if os.path.lexists(venv):
                    candidate = venv
            observed = identity(candidate)
            if observed != tx["candidate_identity"] or observed["receipt"] != record["previous"]:
                raise ValueError("Rollback candidate identity mismatch")
        target = {"sha": req["target_sha"], "wheel_sha256": req["wheel_sha256"]}
        if tx["wheel"] != record["previous"]["wheel_sha256"] or tx["prior"]["reviewed"] != target:
            raise ValueError("Exact rollback target is unconfirmed")
        if interrupted:
            restore(venv, backup, active, head, bound_python, root)
        unit = root / "service" / UNIT
        fenced = unit.read_text(encoding="utf-8") == fenced_unit_text(root, bound_python)
        if check_unit(root, bound_python, fenced=fenced, pending_reload=True)["NeedDaemonReload"] == "yes":
            reload_unit(root, bound_python, fenced)
        if fenced:
            release_unit(root, bound_python)
        return
    if req["action"] != "update":
        raise PermissionError("Unexpected local recovery action")
    bound, _ = distribution_refs(kit, req["target_sha"])
    if (git(kit, "rev-parse", "HEAD") not in (bound, req["target_sha"])
            or req["expected_sha"] not in git(kit, "rev-list", "--first-parent", bound).splitlines()):
        raise PermissionError("Unverified recovery checkout")
    require_production_revision(kit, req["expected_sha"])
    no_rollback_mounts(venv, backup)
    fence_unit(root, bound_python)
    if os.path.lexists(active) or os.path.lexists(backup):
        journal = active if os.path.lexists(active) else backup / TRANSACTION
        tx = private_json(journal, 16384)
        if tx["sha"] == req["target_sha"]:
            if tx["prior"]["reviewed"] != record["previous"] or tx["wheel"] != req["wheel_sha256"]:
                raise ValueError("Recovery transaction differs from the requested update")
            if os.path.lexists(active) or tx["phase"] != "restored":
                restore(venv, backup, active, req["target_sha"], bound_python, root)
            else:
                validate_completed(venv, backup, tx["sha"], bound_python, root)
        elif os.path.lexists(active):
            raise ValueError("Another installation is unfinished")
        else:
            validate_completed(venv, backup, tx["sha"], bound_python, root)
    prior_identity(venv, bound_python, req["expected_sha"], record["previous"]["wheel_sha256"])
    sync_directory(venv.parent)
    release_unit(root, bound_python)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "retire-initial", "fence", "upgrade", "restore", "release",
                                           "recover-release", "recover"))
    parser.add_argument("reviewed_sha")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--bound-python", type=Path)
    parser.add_argument("--expected-wheel")
    parser.add_argument("--previous-sha")
    parser.add_argument("--previous-wheel")
    parser.add_argument("--maintenance-request")
    args = parser.parse_args()
    os.umask(0o077)
    stage = "coordinator_preflight"
    try:
        if (os.getuid() == 0 or sys.prefix != sys.base_prefix
                or sys.version_info[:2] != (3, 12) or sys.platform != "linux"):
            raise PermissionError("Unprivileged host Python 3.12 required")
        kit = Path(__file__).resolve().parents[2]
        verify_checkout(kit, args.reviewed_sha)
        if args.expected_wheel is not None and not DIGEST.fullmatch(args.expected_wheel):
            raise ValueError("Invalid expected wheel digest")
        if (args.maintenance_request is not None and
                (not DIGEST.fullmatch(args.maintenance_request) or args.action in ("install", "retire-initial"))
                or args.action in ("recover-release", "recover") and args.maintenance_request is None):
            raise ValueError("Invalid maintenance request selection")
        stage = "coordinator_host"
        run = build_runner() if args.action in ("install", "upgrade") else None
        stage = "coordinator_guard"
        with ExitStack() as stack:
            if args.action in ("install", "retire-initial", "upgrade", "recover"):
                ui_fd = stack.enter_context(ui_installation_lock(kit))
                verify_checkout(kit, args.reviewed_sha)
            if args.action == "install":
                stage = "coordinator_install_provenance"
                args.expected_wheel = approved_direct_install(kit, args.reviewed_sha, args.expected_wheel, initial=True)
            elif args.action == "upgrade" and args.maintenance_request is None:
                stage = "coordinator_install_provenance"
                approved_direct_install(kit, args.reviewed_sha, args.expected_wheel, initial=False)
            stage = "coordinator_guard"
            guard, fd = stack.enter_context(checkout_guard(kit))
            verify_checkout(kit, args.reviewed_sha)
            if args.action in ("install", "retire-initial"):
                if any((args.root, args.bound_python, args.previous_sha, args.previous_wheel)):
                    raise ValueError("Initial install has no maintenance parameters")
                if args.action == "install":
                    stage = "coordinator_install"
                    initial_install(kit, args.reviewed_sha, args.expected_wheel, guard, fd, run=run)
                else:
                    stage = "coordinator_retire_initial"
                    retire_initial_install(kit, args.reviewed_sha, args.expected_wheel, guard)
                return
            if args.root is None or args.bound_python is None:
                raise ValueError("Exact instance and bound Python required")
            with maintenance(args.root, args.bound_python, action=args.action,
                             request_id=args.maintenance_request) as service_fds:
                verify_checkout(kit, args.reviewed_sha)
                stage = "coordinator_" + args.action.replace("-", "_")
                if args.action in ("fence", "release", "recover-release"):
                    if any((args.expected_wheel, args.previous_sha, args.previous_wheel)):
                        raise ValueError("Unexpected fence parameters")
                    if args.action == "fence":
                        fence_unit(args.root, args.bound_python)
                        print("BRIDGE UNIT FENCED; no service started")
                    else:
                        if args.action == "recover-release":
                            verify_failed_restore(kit, args.reviewed_sha, guard, args.bound_python,
                                                  args.root, args.maintenance_request)
                        else:
                            check_release(kit, args.reviewed_sha, guard, args.bound_python, args.root)
                            if args.maintenance_request is not None:
                                req = suspended_request(args.root, args.maintenance_request)["request"]
                                venv = kit / "local-bridge/.venv"
                                directory(venv.parent / BACKUP)
                                validate_receipt(venv, req["target_sha"], req["wheel_sha256"])
                        release_unit(args.root, args.bound_python)
                        print("BRIDGE UNIT RELEASED; no service started")
                elif args.action == "recover":
                    if any((args.expected_wheel, args.previous_sha, args.previous_wheel)):
                        raise ValueError("Recovery uses the recorded request")
                    local_restore(kit, guard, args.bound_python, args.root, args.maintenance_request)
                elif args.action == "upgrade":
                    if not DIGEST.fullmatch(args.expected_wheel or ""):
                        raise ValueError("Expected CI wheel SHA-256 required")
                    if args.maintenance_request is not None:
                        request = suspended_request(args.root, args.maintenance_request)["request"]
                        if (request["action"] != "update" or request["expected_sha"] != args.previous_sha
                                or request["target_sha"] != args.reviewed_sha
                                or request["wheel_sha256"] != args.expected_wheel):
                            raise PermissionError("Maintenance request differs from verified candidate")
                    bound, integrated = distribution_refs(kit, args.reviewed_sha)
                    ui = distribution_ui(kit, args.reviewed_sha)
                    launcher = ui.policy.launcher_path()
                    ui.check_launcher(kit, launcher, bound)
                    if args.maintenance_request is None:
                        ui.prepare(kit, args.reviewed_sha, previous=bound, lock_fd=ui_fd)
                    python = ui.environment(kit, args.reviewed_sha)
                    replace(kit, args.reviewed_sha, args.expected_wheel, guard,
                            (fd, *service_fds), args.bound_python, args.previous_sha,
                            args.previous_wheel, run=run, root=args.root)
                    ui.verify_import(python)
                    # The verified integrated ref lets the new launcher
                    # recover the predecessor until the installed ref commits.
                    git(kit, "-c", "core.fsync=reference", "update-ref", INTEGRATED_REF,
                        args.reviewed_sha, integrated)
                    ui.publish(kit, args.reviewed_sha, launcher, bound)
                    if args.maintenance_request is not None:
                        message = f"CI {request['ci_run_id']} wheel {args.expected_wheel}"
                    else:
                        message = f"Wheel {args.expected_wheel}"
                    git(kit, "-c", "core.fsync=reference", "update-ref", "--create-reflog",
                        "-m", message, INSTALL_REF, args.reviewed_sha, bound)

                else:
                    if any((args.expected_wheel, args.previous_sha, args.previous_wheel)):
                        raise ValueError("Restore uses recorded transaction")
                    venv = kit / "local-bridge/.venv"
                    restore(venv, venv.parent / BACKUP, guard / ACTIVE,
                            args.reviewed_sha, args.bound_python, args.root)
                    print("BRIDGE VENV PHYSICALLY RESTORED; unit remains fenced")
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, sqlite3.Error,
            subprocess.SubprocessError, KeyboardInterrupt) as exc:
        # Stable existing CI rejection messages; do not print exception data.
        for message in ("HEAD mismatch.", "Unexpected origin.", "Dirty checkout; preserved.",
                        "Existing bridge environment preserved."):
            if type(exc) is ValueError and str(exc) == message:
                print(message, file=sys.stderr)
        # Fixed diagnostic categories only; no paths or exception payloads.
        if isinstance(exc, PermissionError) and str(exc) in (
                "Unsafe host interpreter parent", "Untrusted interpreter owner",
                "Unsafe interpreter executable", "Unexpected venv interpreter parent link"):
            print("BRIDGE INTERPRETER REJECTED: " + str(exc), file=sys.stderr)
        print("BRIDGE MAINTENANCE BLOCKED OR INTERRUPTED; preserve files and inspect locally",
              file=sys.stderr)
        report_failure(stage, exc)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

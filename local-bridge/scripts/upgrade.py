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


def git(kit, *args):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.check_output(["/usr/bin/git", "-C", str(kit), "-c", "core.hooksPath=/dev/null",
                                    "-c", "core.fsmonitor=false", "-c", "http.followRedirects=false", *args],
                                   env=env, stderr=subprocess.DEVNULL, text=True, timeout=45).strip()


def verify_checkout(kit, sha):
    directory(kit, private=False)
    directory(kit / ".git", private=False)
    directory(kit / "local-bridge", private=False)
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
    file_info(db, limit=128 * 1024 * 1024)
    # A lingering journal may require recovery, which maintenance must not do.
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(db) + suffix):
            raise RuntimeError("SQLite recovery or active connection possible")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        marks = ",".join("?" for _ in STATES)
        if conn.execute(f"SELECT count(*) FROM jobs WHERE state IS NULL OR state NOT IN ({marks})",
                        STATES).fetchone()[0]:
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
        if action == "fence":
            unit = service / UNIT
            file_info(unit, limit=8192)
            check_unit(root, bound_python, fenced=unit.read_text(encoding="utf-8") ==
                       fenced_unit_text(root, bound_python), pending_reload=True)
        else:
            check_unit(root, bound_python, fenced=True)
        for name in OPT_INS if request_id is None else ():
            if os.path.lexists(state / name):
                raise PermissionError("Browser access must be disconnected")
        if request_id is not None:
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
        tx.update(group=child.pid, phase="writing")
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
    directory(backup)
    tx = read_json(active if os.path.lexists(active) else backup / TRANSACTION)
    verify_transaction(tx, venv, sha, root)
    prior = tx["prior"]
    if prior is None:
        raise ValueError("Initial installation has no rollback")
    previous = backup / "previous"
    candidate = backup / "candidate"
    # Recognize both interruption boundaries, including a completed physical
    # rename before the journal was finalized. Never move an unknown backup.
    if os.path.lexists(previous):
        validate_prior(prior, venv, previous, bound_python)
        if os.path.lexists(candidate) and os.path.lexists(venv):
            raise ValueError("Ambiguous candidate paths")
        if os.path.lexists(candidate):
            directory(candidate)
        if os.path.lexists(venv):
            directory(venv)
        tx["phase"] = "restoring"
        save_json(active, tx)
        if os.path.lexists(venv):
            move(venv, candidate)
        move(previous, venv)
    else:
        validate_prior(prior, venv, venv, bound_python)
        tx["phase"] = "restoring"
        save_json(active, tx)
    validate_prior(prior, venv, venv, bound_python)
    tx["phase"] = "restored"
    finish(active, tx, backup)


def restore_candidate(venv, backup, active, sha, bound_python, root=None):
    tx = validate_completed(venv, backup, sha, bound_python, root)
    archive_transaction(venv, backup, sha, bound_python, root)
    if tx["phase"] != "restored" or tx["candidate_identity"] is None:
        raise ValueError("No verified retained candidate")
    tx["phase"] = "restoring"
    save_json(active, tx)
    try:
        move(venv, backup / "previous")
        move(backup / "candidate", venv)
        validate_receipt(venv, sha, tx["wheel"])
        if identity(venv) != tx["candidate_identity"]:
            raise ValueError("Retained candidate identity mismatch")
        validate_prior(tx["prior"], venv, backup / "previous", bound_python)
        tx["phase"] = "installed"
        finish(active, tx, backup)
    except BaseException as original:
        try:
            restore(venv, backup, active, sha, bound_python, root)
        except Exception:
            if isinstance(original, Exception):
                raise InstallFailure("candidate_validation", original, "restore_unconfirmed") from None
            raise
        if isinstance(original, Exception):
            raise InstallFailure("candidate_validation", original, "restored") from None
        raise
    print("BRIDGE RETURN PASS; retained candidate restored; unit remains fenced", flush=True)


def replace(kit, sha, wheel, guard, fds, bound_python,
            previous_sha, previous_wheel, run=None, root=None):
    if run is None:
        run = build_runner()
    venv = kit / "local-bridge" / ".venv"
    backup = venv.parent / BACKUP
    active = guard / ACTIVE
    if os.path.lexists(active) or os.path.lexists(backup):
        raise FileExistsError("Unresolved maintenance or retained backup")
    require_production_revision(kit, sha)
    require_production_revision(kit, previous_sha)
    prior = prior_identity(venv, bound_python, previous_sha, previous_wheel)
    retained = venv.parent / (ARCHIVE_PREFIX + sha)
    if os.path.lexists(retained):
        # Reuse a complete approved candidate; a failed one is history only.
        tx = archive_transaction(venv, retained, sha, bound_python, root)
        if tx["phase"] != "restored" or tx["prior"] != prior or tx["wheel"] != wheel:
            raise ValueError("Retained return identity mismatch")
        if tx["candidate_identity"] is None:
            validate_archives(venv, bound_python, root, prior["identity"], selected=retained)
            failed = retained.with_name(retained.name + "-failed-" + uuid.uuid4().hex)
            move(retained, failed)
            # The exact failed bytes and journal stay in the existing archive
            # namespace; never execute them or mistake them for a candidate.
            archive_transaction(venv, failed, sha, bound_python, root)
        else:
            relocate_backup(kit, guard, sha, bound_python, root, unarchive=True)
            try:
                return restore_candidate(venv, backup, active, sha, bound_python, root)
            except InstallFailure as exc:
                if exc.rollback == "restored":
                    try:
                        relocate_backup(kit, guard, sha, bound_python, root)
                    except Exception:
                        raise InstallFailure(exc.stage, exc.cause, "restore_unconfirmed") from None
                raise
    validate_archives(venv, bound_python, root, prior["identity"], next_sha=sha)
    tx = new_transaction(venv, sha, wheel, prior, root)
    # Journal must be durable before the first destructive rename.
    backup.mkdir(mode=0o700)
    sync_directory(backup.parent)
    save_json(active, tx)
    move(venv, backup / "previous")
    stage = "installer_launch"
    try:
        run(kit, sha, wheel, active, tx, fds)
        stage = "candidate_validation"
        no_writers(tx)
        validate_venv(venv)
        validate_receipt(venv, sha, wheel)
        tx["candidate_identity"] = identity(venv)
    except BaseException as original:
        # Do not claim rollback while any installation descendant can write.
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


def initial_install(kit, sha, wheel, guard, fd, run=None):
    if run is None:
        run = build_runner()
    venv = kit / "local-bridge" / ".venv"
    active = guard / ACTIVE
    if (os.path.lexists(active) or os.path.lexists(venv.parent / BACKUP)
            or any(venv.parent.glob(ARCHIVE_PREFIX + "*"))):
        raise RuntimeError("Unresolved maintenance or retained backup")
    if os.path.lexists(venv):
        observed = identity(venv)["receipt"]
        if (observed is None or observed["sha"] != sha
                or (wheel is not None and observed["wheel_sha256"] != wheel)):
            raise ValueError("Existing bridge environment preserved.")
        print("BRIDGE INSTALL ALREADY VERIFIED; existing runtime preserved.", flush=True)
        return
    tx = new_transaction(venv, sha, wheel)
    save_json(active, tx)
    try:
        run(kit, sha, wheel, active, tx, (fd,))
    except Exception as exc:
        raise InstallFailure("installer_launch", exc) from None
    observed = identity(venv)["receipt"]
    if observed is None or observed["sha"] != sha or (wheel is not None and observed["wheel_sha256"] != wheel):
        raise ValueError("Installation receipt mismatch")
    finish(active, tx)
    print("BRIDGE INSTALL PASS; TUI available; no service started.", flush=True)


@contextmanager
def ui_installation_lock(kit):
    fd = os.open(kit / ".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def approved_direct_install(kit, sha, wheel, *, initial):
    if not DIGEST.fullmatch(wheel or ""):
        raise ValueError("Expected CI wheel SHA-256 required")
    if kit != Path.home() / "project-os-v3":
        raise PermissionError("Managed installation required")
    keys = git(kit, "config", "--local", "--name-only", "--list").splitlines()
    if any(key.startswith(("url.", "include.", "includeif.", "http.", "filter.")) for key in keys):
        raise PermissionError("Unexpected Git transport configuration")
    require_production_revision(kit, sha)
    helper = run_path(str(kit / "tools/project_local.py"))
    installed = helper["managed_revision"](kit)
    if not installed or initial and installed != sha:
        raise PermissionError("Managed installation receipt mismatch")
    if helper["approved_bootstrap"](sha) != wheel:
        raise ValueError("Unapproved CI wheel digest")
    # The transport must independently resolve the same main as the CI API.
    if git(kit, "ls-remote", "--exit-code", ORIGIN, "refs/heads/main") != f"{sha}\trefs/heads/main":
        raise ValueError("Main moved")


def check_release(kit, sha, guard, bound_python, root=None):
    if os.path.lexists(guard / ACTIVE):
        raise RuntimeError("Unresolved maintenance")
    venv = kit / "local-bridge/.venv"
    backup = venv.parent / BACKUP
    if not os.path.lexists(backup):
        # An archived-only transaction must not be followed by
        # activation without its rollback metadata at the original location.
        if any(venv.parent.glob(ARCHIVE_PREFIX + "*")):
            retained = venv.parent / (ARCHIVE_PREFIX + sha)
            if not os.path.lexists(retained):
                raise RuntimeError("Restore rollback slot before release or complete upgrade")
            tx = archive_transaction(venv, retained, sha, bound_python, root)
            if tx["phase"] != "restored" or tx["candidate_identity"] is None:
                raise RuntimeError("Restore rollback slot before release or complete upgrade")
            validate_completed(venv, retained, sha, bound_python, root)
            validate_archives(venv, bound_python, root, tx["prior"]["identity"], selected=retained)
        return
    tx = validate_completed(venv, backup, sha, bound_python, root)
    validate_archives(venv, bound_python, root, tx["prior"]["identity"])


def validate_completed(venv, backup, sha, bound_python, root):
    directory(backup)
    tx = private_json(backup / TRANSACTION, 16384)
    verify_transaction(tx, venv, sha, root)
    if tx["phase"] == "installed":
        validate_receipt(venv, sha, tx["wheel"])
        if identity(venv) != tx["candidate_identity"]:
            raise ValueError("Candidate identity mismatch")
        validate_prior(tx["prior"], venv, backup / "previous", bound_python)
    elif tx["phase"] == "restored":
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


def archive_transaction(venv, location, sha, bound_python, root):
    """Check retained bytes and journal identity without executing a backup."""
    directory(location)
    tx = private_json(location / TRANSACTION, 16384)
    verify_transaction(tx, venv, sha, root)
    prior = tx["prior"]
    if (not isinstance(prior, dict)
            or set(prior) != {"identity", "reviewed"}
            or bound_python != venv / "bin/python"
            or prior["identity"]["receipt"] != prior["reviewed"]
            or not SHA.fullmatch(prior["reviewed"]["sha"])
            or not DIGEST.fullmatch(prior["reviewed"]["wheel_sha256"])):
        raise ValueError("Archived rollback provenance mismatch")
    candidate = tx["candidate_identity"]
    failed = tx["phase"] == "restored" and candidate is None
    if (not DIGEST.fullmatch(tx["wheel"] or "")
            or (not failed and (not isinstance(candidate, dict)
                                or candidate.get("receipt") != {"sha": sha, "wheel_sha256": tx["wheel"]}))):
        raise ValueError("Archived candidate lacks completed identity")
    if failed and prior["reviewed"]["sha"] == sha:
        raise ValueError("Failed candidate and prior runtime must differ")
    previous, saved = location / "previous", location / "candidate"
    no_rollback_mounts(location)
    if tx["phase"] == "installed":
        if os.path.lexists(saved):
            raise RuntimeError("Ambiguous installed rollback")
        validate_prior(prior, venv, previous, bound_python)
    elif tx["phase"] == "restored":
        if os.path.lexists(previous):
            raise RuntimeError("Ambiguous restored rollback")
        if failed:
            # The failed build might have left nothing or an incomplete tree.
            # Preserve it opaquely without treating it as an interpreter/receipt.
            if os.path.lexists(saved):
                directory(saved)
        elif identity(saved) != candidate:
            raise RuntimeError("Ambiguous restored candidate")
    else:
        raise RuntimeError("Incomplete archived maintenance")
    return tx


def validate_archives(venv, bound_python, root, current, *, next_sha=None, selected=None):
    # Installed archives form a linear recovery chain; restored archives are
    # retained history, not active fallback edges. No separate registry.
    pending = []
    for path in venv.parent.glob(ARCHIVE_PREFIX + "*"):
        if path == selected:
            continue
        name = path.name[len(ARCHIVE_PREFIX):]
        match = re.fullmatch(r"([0-9a-f]{40})(?:-failed-([0-9a-f]{32}))?", name)
        if not match:
            raise ValueError("Unknown archived transaction")
        sha, failed = match.groups()
        if not failed and sha == next_sha:
            raise ValueError("Conflicting archived transaction")
        tx = archive_transaction(venv, path, sha, bound_python, root)
        if failed:
            if tx["phase"] != "restored" or tx["candidate_identity"] is not None:
                raise ValueError("Invalid failed attempt archive")
        elif tx["phase"] == "installed":
            pending.append(tx)
    while pending:
        matches = [tx for tx in pending if tx["candidate_identity"] == current]
        if len(matches) != 1:
            raise RuntimeError("Disconnected or ambiguous rollback chain")
        tx = matches[0]
        pending.remove(tx)
        current = tx["prior"]["identity"]
    # A relocation syncs after rename. Other callers also persist a preceding
    # same-parent archive rename if its coordinator was interrupted.
    if selected is None:
        sync_directory(venv.parent)


def relocate_backup(kit, guard, rollback_sha, bound_python, root, *, unarchive=False):
    """Move the entire completed transaction, not an executable environment."""
    if not SHA.fullmatch(rollback_sha or ""):
        raise ValueError("Exact rollback transaction SHA required")
    if os.path.lexists(guard / ACTIVE):
        raise RuntimeError("Unresolved maintenance")
    venv = kit / "local-bridge/.venv"
    backup = venv.parent / BACKUP
    archived = venv.parent / (ARCHIVE_PREFIX + rollback_sha)
    source, target = (archived, backup) if unarchive else (backup, archived)
    present = [path for path in (source, target) if os.path.lexists(path)]
    if len(present) != 1:
        raise RuntimeError("Missing or conflicting rollback locations")
    location = present[0]
    no_rollback_mounts(venv, location)
    tx = validate_completed(venv, location, rollback_sha, bound_python, root)
    archive_transaction(venv, location, rollback_sha, bound_python, root)
    validate_archives(venv, bound_python, root, tx["prior"]["identity"], selected=archived)
    if location == source:
        move(source, target)
    # A retry after a completed rename (including a failed fsync) verifies the
    # destination again and makes the same-directory rename durable.
    validate_completed(venv, target, rollback_sha, bound_python, root)
    archive_transaction(venv, target, rollback_sha, bound_python, root)
    sync_directory(target.parent)


def verify_failed_restore(kit, sha, guard, bound_python, root, request_id):
    # Called under the checkout and service locks, with a stopped/fenced unit.
    record = suspended_request(root, request_id, recovering=True)
    req = record["request"]
    if (record["stage"] != "installing" or req["action"] != "update"
            or req["target_sha"] != sha or req["expected_sha"] != record["previous"]["sha"]):
        raise PermissionError("Unexpected failed update")
    venv = kit / "local-bridge/.venv"
    backup = venv.parent / BACKUP
    retained = venv.parent / (ARCHIVE_PREFIX + sha)
    location = backup if os.path.lexists(backup) else retained
    no_rollback_mounts(venv, location)
    check_release(kit, sha, guard, bound_python, root)
    tx = archive_transaction(venv, location, sha, bound_python, root)
    # A failed build retains opaque partial bytes in the active slot. A
    # failed return retains a verified candidate in the archived transaction.
    if (tx["phase"] != "restored"
            or (tx["candidate_identity"] is None) != (location == backup)
            or tx["wheel"] != req["wheel_sha256"] or tx["prior"]["reviewed"] != record["previous"]):
        raise RuntimeError("Exact prior runtime restore is unconfirmed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "fence", "upgrade", "restore", "release", "recover-release",
                                           "archive", "unarchive"))
    parser.add_argument("reviewed_sha")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--bound-python", type=Path)
    parser.add_argument("--expected-wheel")
    parser.add_argument("--previous-sha")
    parser.add_argument("--previous-wheel")
    parser.add_argument("--rollback-sha")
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
                (not DIGEST.fullmatch(args.maintenance_request) or args.action == "install")
                or args.action == "recover-release" and args.maintenance_request is None):
            raise ValueError("Invalid maintenance request selection")
        if (args.action in ("archive", "unarchive") and args.rollback_sha is None
                or args.rollback_sha is not None and
                (args.action not in ("archive", "unarchive", "restore", "release")
                 or not SHA.fullmatch(args.rollback_sha))):
            raise ValueError("Invalid rollback transaction selection")
        transaction_sha = args.rollback_sha or args.reviewed_sha
        stage = "coordinator_host"
        run = build_runner() if args.action in ("install", "upgrade") else None
        stage = "coordinator_guard"
        with ExitStack() as stack:
            if args.action == "install":
                stack.enter_context(ui_installation_lock(kit))
                verify_checkout(kit, args.reviewed_sha)
                stage = "coordinator_install_provenance"
                approved_direct_install(kit, args.reviewed_sha, args.expected_wheel, initial=True)
            elif args.action == "upgrade" and args.maintenance_request is None:
                stage = "coordinator_install_provenance"
                approved_direct_install(kit, args.reviewed_sha, args.expected_wheel, initial=False)
            stage = "coordinator_guard"
            guard, fd = stack.enter_context(checkout_guard(kit))
            verify_checkout(kit, args.reviewed_sha)
            if args.action == "install":
                if any((args.root, args.bound_python, args.previous_sha, args.previous_wheel)):
                    raise ValueError("Initial install has no maintenance parameters")
                stage = "coordinator_install"
                initial_install(kit, args.reviewed_sha, args.expected_wheel, guard, fd, run=run)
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
                        if (args.rollback_sha is not None and
                                not os.path.lexists(kit / "local-bridge" / BACKUP)):
                            raise RuntimeError("Explicit rollback transaction missing")
                        if args.action == "recover-release":
                            verify_failed_restore(kit, transaction_sha, guard, args.bound_python,
                                                  args.root, args.maintenance_request)
                        else:
                            check_release(kit, transaction_sha, guard, args.bound_python, args.root)
                        if args.maintenance_request is not None:
                            suspended_request(args.root, args.maintenance_request,
                                              recovering=args.action == "recover-release")
                        release_unit(args.root, args.bound_python)
                        print("BRIDGE UNIT RELEASED; no service started")
                elif args.action in ("archive", "unarchive"):
                    if any((args.expected_wheel, args.previous_sha, args.previous_wheel)):
                        raise ValueError("Archive uses recorded transaction")
                    relocate_backup(kit, guard, args.rollback_sha, args.bound_python, args.root,
                                    unarchive=args.action == "unarchive")
                    print("BRIDGE ROLLBACK RECONCILED; unit remains fenced")
                elif args.action == "upgrade":
                    if not DIGEST.fullmatch(args.expected_wheel or ""):
                        raise ValueError("Expected CI wheel SHA-256 required")
                    if args.maintenance_request is not None:
                        request = suspended_request(args.root, args.maintenance_request)["request"]
                        if (request["action"] != "update" or request["expected_sha"] != args.previous_sha
                                or request["target_sha"] != args.reviewed_sha
                                or request["wheel_sha256"] != args.expected_wheel):
                            raise PermissionError("Maintenance request differs from verified candidate")
                    replace(kit, args.reviewed_sha, args.expected_wheel, guard,
                            (fd, *service_fds), args.bound_python, args.previous_sha,
                            args.previous_wheel, run=run, root=args.root)
                else:
                    if any((args.expected_wheel, args.previous_sha, args.previous_wheel)):
                        raise ValueError("Restore uses recorded transaction")
                    if os.path.lexists(args.root / "state/oauth-audit.jsonl"):
                        raise RuntimeError("Archive OAuth sidecar before restore")
                    venv = kit / "local-bridge/.venv"
                    restore(venv, venv.parent / BACKUP, guard / ACTIVE,
                                       transaction_sha, args.bound_python, args.root)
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

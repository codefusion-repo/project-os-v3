"""One socket-activated system service per restricted Job, never a root command broker.

The Bridge only owns a local proxy and its ordinary control pipe. The system
manager selects a fixed UID and filesystem view *before* accepting argv. The
command inherits three descriptors, not the socket, environment or checkout of
the Bridge. Releasing the queue reservation requires observing the remote cgroup.
"""
import argparse
import errno
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import select
import socket
import stat
import struct
import subprocess
import sys
import time


BASE = Path("/var/lib/luchtar-operators")
UNITS = Path("/etc/systemd/system")
PROGRAM = Path("/usr/local/libexec/luchtar-operator.py")
CGROUP = Path("/sys/fs/cgroup")
USER = re.compile(r"lu_[0-9a-f]{20}")
UNIT = re.compile(r"luchtar-op-[0-9a-f]{32}@[^/]+[.]service")
CREDENTIALS = struct.Struct("3i")
EXIT = struct.Struct("!i")


def require(ok):
    if not ok:
        raise PermissionError(errno.EPERM, "RESTRICTED_EXECUTION_UNAVAILABLE")


def identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def account(user, bridge_uid):
    require(USER.fullmatch(user) and bridge_uid > 0)
    record = pwd.getpwnam(user)
    require(record.pw_uid not in (0, bridge_uid) and record.pw_gid != 0
            and grp.getgrgid(record.pw_gid).gr_name == user
            and record.pw_shell == "/usr/sbin/nologin"
            and record.pw_dir == str(BASE / user / "home")
            and set(os.getgrouplist(user, record.pw_gid)) == {record.pw_gid})
    return record


def unit_name(record, bridge_uid, project, binding):
    # Never reuse a socket after a change of account, directory or runner.
    version = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    key = [record.pw_name, record.pw_uid, record.pw_gid, bridge_uid, str(project), binding, version]
    return "luchtar-op-" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:32]


def endpoint(operator, project):
    require(operator["restricted"] and not operator["revoked"] and project in operator["projects"])
    binding = operator["bindings"][project]
    directory = Path(project)
    require(directory.is_dir() and str(directory.resolve(strict=True)) == project
            and identity(directory) == binding)
    record = account(operator["linux_user"], os.getuid())
    name = unit_name(record, os.getuid(), directory, binding)
    info = Path(f"/run/{name}.sock").lstat()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600)
    return [name, record.pw_uid, record.pw_gid, *binding]


def available(operator, project):
    try:
        endpoint(operator, str(project))
        return True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def owner_command(operator, project, control, result_path, argv):
    try:
        target = endpoint(operator, str(project))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise PermissionError(errno.EPERM, "RESTRICTED_EXECUTION_UNAVAILABLE") from exc
    return [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "own",
            str(control), str(result_path), json.dumps(target), *argv]


def record_group(channel, target, marker):
    name, uid, gid, dev, ino = target
    data, ancillary, flags, _ = channel.recvmsg(1, socket.CMSG_SPACE(CREDENTIALS.size))
    require(data == b"1" and not flags & socket.MSG_CTRUNC and len(ancillary) == 1)
    level, kind, raw = ancillary[0]
    require((level, kind) == (socket.SOL_SOCKET, socket.SCM_CREDENTIALS))
    pid, sender_uid, sender_gid = CREDENTIALS.unpack(raw)
    require((uid, gid) == (sender_uid, sender_gid) and identity(Path.cwd()) == [dev, ino])
    proc = Path("/proc") / str(pid)
    status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
    require(int(status["NoNewPrivs"]) == 1 and int(status["Seccomp"]) == 2
            and int(status["CapEff"], 16) == 0)
    group = Path(next(line[3:] for line in (proc / "cgroup").read_text().splitlines()
                      if line.startswith("0::")))
    require(group.is_absolute() and ".." not in group.parts and UNIT.fullmatch(group.name)
            and group.name.startswith(name + "@"))
    path = CGROUP / group.relative_to("/")
    with marker.open("x") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump([str(group), identity(CGROUP), identity(path)], stream)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(marker.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def quiescent(marker):
    """The service may outlive both the Bridge and its local proxy."""
    try:
        info = marker.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 4096
                or info.st_mode & 0o077 or info.st_nlink != 1):
            return False
        saved, root, original = json.loads(marker.read_text())
        group = Path(saved)
        if (not isinstance(original, list) or len(original) != 2
                or any(type(i) is not int or i < 0 for i in original)
                or not group.is_absolute() or ".." in group.parts or not UNIT.fullmatch(group.name)
                or identity(CGROUP) != root or not (CGROUP / "cgroup.controllers").is_file()):
            return False
        path = CGROUP / group.relative_to("/")
        try:
            fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return True
        try:
            pinned = Path(f"/proc/self/fd/{fd}")
            return (identity(pinned) != original
                    or "populated 0" in (pinned / "cgroup.events").read_text().splitlines())
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError):
        return False


def read_exact(channel, size):
    data = bytearray()
    while len(data) < size:
        chunk = channel.recv(size - len(data))
        require(chunk)
        data.extend(chunk)
    return bytes(data)


def proxy(control, result, target, argv):
    # Executed with -I from the same verified wheel as process_owner.
    from runpy import run_path
    publish = run_path(str(Path(__file__).with_name("process_owner.py")))["publish"]
    if os.read(control, 1) != b"1":
        publish(result, None, None)
        return
    marker = result.with_name("isolated.json")
    released = False
    code = error = None
    stage = "CONNECT"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(4)
            channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            channel.connect(f"/run/{target[0]}.sock")
            stage = "PEER"
            record_group(channel, target, marker)
            if not select.select([control], [], [], 0)[0]:
                payload = json.dumps(argv).encode()
                stage = "LAUNCH"
                released = True
                require(socket.send_fds(channel, [b"J"], [0, 1, 2]) == 1)
                channel.sendall(EXIT.pack(len(payload)) + payload)
                if channel in select.select([control, channel], [], [])[0]:
                    code, = EXIT.unpack(read_exact(channel, EXIT.size))
    except (OSError, ValueError, KeyError, StopIteration, struct.error) as exc:
        error = f"ISOLATION_{stage}_{getattr(exc, 'errno', None) or 0}"
    if released:
        deadline = time.monotonic() + 5
        while not quiescent(marker):
            if time.monotonic() >= deadline:
                return  # Keep the slot reserved for recovery.
            time.sleep(0.05)
    publish(result, code, error)


def validate_view(user, dev, ino):
    home = Path("/home") / user
    require(USER.fullmatch(user) and os.getuid() != 0 and os.getgid() != 0
            and not set(os.getgroups()) - {os.getgid()} and home.stat().st_uid == os.getuid()
            and identity(Path("/project")) == [dev, ino])
    for path in (home, Path("/project"), Path("/tmp")):
        require(os.statvfs(path).f_flag & os.ST_NOEXEC)
    require(not any(os.access(path, os.F_OK) for path in
                    ("/proc/self/status", "/init", "/run/WSL", "/mnt/c", "/sys/kernel", "/usr/lib/wsl/lib")))
    try:
        probe = socket.socket(socket.AF_UNIX)
    except PermissionError as exc:
        require(exc.errno == errno.EPERM)
    else:
        probe.close()
        require(False)
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(home),
            "USER": user, "LOGNAME": user}


def serve(channel, env):
    """Run once as the unprivileged account inside the system manager's sandbox."""
    channel.settimeout(6)
    channel.sendall(b"1")
    data, fds, flags, _ = socket.recv_fds(channel, 1, 3, socket.MSG_CMSG_CLOEXEC)
    require(data == b"J" and len(fds) == 3 and not flags & socket.MSG_CTRUNC)
    length, = EXIT.unpack(read_exact(channel, EXIT.size))
    require(0 < length <= 32768)
    argv = json.loads(read_exact(channel, length))
    require(isinstance(argv, list) and argv and all(isinstance(arg, str) for arg in argv))
    # Never pass the socket to the command. On EOF or main command exit,
    # systemd kills the entire service cgroup, including detached descendants.
    child = subprocess.Popen(argv, cwd="/project", env=env, stdin=fds[0], stdout=fds[1], stderr=fds[2])
    for fd in fds:
        os.close(fd)
    while child.poll() is None:
        if select.select([channel], [], [], 0.05)[0]:
            return
    channel.sendall(EXIT.pack(child.returncode))


def units(record, bridge_uid, project, binding):
    user = record.pw_name
    name = unit_name(record, bridge_uid, project, binding)
    listener = f"""[Unit]
Description=Luchtar restricted Job socket

[Socket]
ListenStream=/run/{name}.sock
SocketUser={bridge_uid}
SocketMode=0600
Accept=yes
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
"""
    service = f"""[Unit]
Description=Luchtar restricted Job
CollectMode=inactive-or-failed

[Service]
User={user}
Group={user}
RootDirectory={BASE}/{user}/root
BindReadOnlyPaths=/usr/bin /usr/lib /usr/lib64 /usr/share {PROGRAM}:/operator.py
BindPaths={project}:/project:norbind {record.pw_dir}:/home/{user}:norbind
TemporaryFileSystem=/tmp:mode=1777,size=256M,noexec,nosuid,nodev
# RootDirectory has a private /run. Leave /run/host/os-release to systemd.
InaccessiblePaths=-+/proc -+/sys -+/run/WSL -+/run/systemd/private -+/usr/lib/wsl
InaccessiblePaths=-+/project/.git -+/project/.project-os -+/project/.luchtar -+/project/.ssh
InaccessiblePaths=-+/project/.env -+/project/.env.local -+/project/.git-credentials
NoExecPaths=+/project +/home/{user}
ExecStart=/usr/bin/python3 -I -B /operator.py serve {user} {binding[0]} {binding[1]}
StandardInput=socket
StandardOutput=null
StandardError=journal
UMask=0077
NoNewPrivileges=yes
CapabilityBoundingSet=
PrivateDevices=yes
PrivateNetwork=yes
PrivateIPC=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
SystemCallFilter=~@mount @privileged @debug @keyring socket socketpair connect io_uring_setup io_uring_enter io_uring_register memfd_create
# A command must not suspend its own supervisor or signal another Job.
SystemCallFilter=~kill tkill tgkill pidfd_send_signal rt_sigqueueinfo rt_tgsigqueueinfo process_vm_readv process_vm_writev
SystemCallErrorNumber=EPERM
KillMode=control-group
TimeoutStopSec=2s
TasksMax=128
MemoryMax=1G
LimitCORE=0
"""
    return {name + "@.service": service, name + ".socket": listener}


def trusted(path):
    info = path.lstat()
    require(info.st_uid == 0 and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode))


def create(path, data):
    if os.path.lexists(path):
        trusted(path)
        require(path.is_file() and path.read_text() == data)
        return
    with path.open("x") as stream:
        stream.write(data)
        os.fchmod(stream.fileno(), 0o644)


def prepare():
    """Local root only. Create new, immutable grants; never chmod the user's checkout."""
    parser = argparse.ArgumentParser()
    parser.add_argument("user")
    parser.add_argument("project", type=Path)
    parser.add_argument("--bridge-user", required=True)
    args = parser.parse_args(sys.argv[2:])
    require(os.getuid() == 0 and Path(__file__) == PROGRAM and USER.fullmatch(args.user))
    for path in (PROGRAM, *PROGRAM.parents, UNITS, *UNITS.parents, *BASE.parents):
        trusted(path)
    os.umask(0o022)
    bridge = pwd.getpwnam(args.bridge_user)
    project = args.project
    require(bridge.pw_uid > 0 and project.is_dir() and project == project.resolve(strict=True)
            and re.fullmatch(r"(/[A-Za-z0-9_+-][A-Za-z0-9_+.-]*)+", str(project))
            and Path(bridge.pw_dir) in project.parents
            and (project / ".git").is_dir() and not (project / ".git").is_symlink()
            and project.stat().st_uid == bridge.pw_uid)
    binding = identity(project)
    user = args.user
    base = BASE / user
    root = base / "root"
    # systemd resolves NoExecPaths while establishing the mount namespace.
    # Pre-create fixed targets, including /tmp, before the first activation.
    targets = ("etc", "tmp", "run", "project", "home", "home/" + user, "usr", "usr/bin",
               "usr/lib", "usr/lib64", "usr/share")
    for path in (BASE, base, root, *(root / target for target in targets)):
        path.mkdir(exist_ok=True)
        trusted(path)
    try:
        pwd.getpwnam(user)
    except KeyError:
        require(not os.path.lexists(base / "home"))
        subprocess.run(["/usr/sbin/useradd", "--system", "--user-group", "--no-create-home",
                        "--home-dir", str(base / "home"), "--shell", "/usr/sbin/nologin", user],
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, check=True)
        new = account(user, bridge.pw_uid)
        (base / "home").mkdir(mode=0o700)
        os.chown(base / "home", new.pw_uid, new.pw_gid)
    record = account(user, bridge.pw_uid)
    info = (base / "home").lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == record.pw_uid and not info.st_mode & 0o077)
    for folder in ("bin", "lib", "lib64"):
        target = root / folder
        if not os.path.lexists(target):
            target.symlink_to("usr/" + folder)
        require(os.readlink(target) == "usr/" + folder)
    create(root / "etc/passwd", f"{user}:x:{record.pw_uid}:{record.pw_gid}::/home/{user}:/usr/sbin/nologin\n")
    create(root / "etc/group", f"{user}:x:{record.pw_gid}:\n")
    for filename, data in units(record, bridge.pw_uid, project, binding).items():
        create(UNITS / filename, data)
        print(filename)


if __name__ == "__main__":
    if sys.argv[1] == "own":
        proxy(int(sys.argv[2]), Path(sys.argv[3]), json.loads(sys.argv[4]), sys.argv[5:])
    elif sys.argv[1] == "serve":
        try:
            environment = validate_view(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
            with socket.socket(fileno=0) as client:
                serve(client, environment)
        except Exception as exc:
            # Only an internal line number and errno. Never log arguments, paths or child output.
            frame = exc.__traceback__
            while frame.tb_next and frame.tb_next.tb_frame.f_code.co_filename == __file__:
                frame = frame.tb_next
            print("ISOLATION_STOP", frame.tb_lineno, getattr(exc, "errno", None) or 0, file=sys.stderr)
            sys.exit(1)
    elif sys.argv[1] == "prepare":
        prepare()

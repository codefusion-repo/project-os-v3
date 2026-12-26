#!/usr/bin/python3.12 -ISB
"""Ubuntu WSL2 preparation and protected dispatch for the Windows entry."""
import configparser
from contextlib import contextmanager, nullcontext, suppress
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import select
import shlex
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

CONSOLE = Path("/usr/local/sbin/luchtar")
CONF = Path("/etc/wsl.conf")
HOMES = Path("/home")
SYSTEM = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LC_ALL": "C.UTF-8",
          "TERM": "xterm-256color"}
# No command or configuration from the user installation runs as root.
PACKAGES = {("git",), ("gh",), ("adb",), ("unzip",), ("gpg",), ("unzip", "gpg")}
BASE = ("git", "python3.12", "python3.12-venv", "ca-certificates")
RESTART = 75
PRIVILEGED = {
    "root", "sudo", "admin", "adm", "wheel", "docker", "lxd", "incus", "incus-admin",
    "libvirt", "disk", "shadow", "podman", "systemd-journal", "kvm", "tty", "input",
}


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def trusted_parent(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            f"Directorio de sistema inseguro: {path}. Se conserva.")


def trusted(path, *, missing=False):
    for parent in reversed(path.parents):
        trusted_parent(parent)
    if not missing or os.path.lexists(path):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and not info.st_mode & 0o022, "Archivo de sistema ajeno o inseguro. Se conserva.")
        return info


def command(*argv, capture=False, check=True, detached=False, pass_fds=(), timeout=None):
    options = {"pass_fds": pass_fds} if pass_fds else {}
    if timeout is not None:
        options["timeout"] = timeout
    return subprocess.run(argv, cwd="/", env=SYSTEM, check=check, text=True,
                          stdin=subprocess.DEVNULL if capture or detached else None, capture_output=capture,
                          start_new_session=capture or detached, **options)


def console():
    require(os.getuid() == os.geteuid() == 0 and all(os.isatty(fd) for fd in range(3)),
            "Inicia la preparación desde Windows.")
    os.chdir("/")
    os.environ.clear()
    os.environ.update(SYSTEM)
    os.umask(0o022)


def sudo_access(name):
    result = command("/usr/bin/sudo", "-n", "-l", "-U", name, capture=True, check=False)
    listing = (result.stdout + "\n" + result.stderr).strip()
    # Accept the complete native denial for this account, with either observed
    # exit status. Additional diagnostics or grants never establish denial.
    if result.returncode in (0, 1) and re.fullmatch(
            rf"User {re.escape(name)} is not allowed to run sudo on [^\r\n]+\.", listing):
        return False
    require(result.returncode == 0, f"Política sudo indeterminada para {name}.")
    return True  # Any grant disqualifies the account, including partial and passwordless rules.


def account(name):
    require(re.fullmatch(r"[a-z_][a-z0-9_-]*", name), "Nombre de cuenta incompatible.")
    entry = pwd.getpwnam(name)
    require(1000 <= entry.pw_uid < 65534 and entry.pw_dir == "/home/" + name
            and entry.pw_shell == "/bin/bash", "Se requiere una cuenta humana con Bash y home propio.")
    home = Path(entry.pw_dir)
    info = home.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == entry.pw_uid
            and home.resolve(strict=True) == home, "Home ajeno o enlazado. Se conserva.")
    trusted_parent(home.parent)
    return entry


def check_groups(gids):
    groups = PRIVILEGED.intersection(grp.getgrgid(g).gr_name for g in gids)
    require(not groups, "Grupos incompatibles: " + ", ".join(sorted(groups)) + ".")


def policy_changed():
    # sudo -l as an unprivileged user can require a password even for a
    # denial. Invalidate the root check on local sudoers or identity changes.
    directory = Path("/etc/sudoers.d")
    stamp = CONSOLE.stat().st_ctime_ns
    return any(path.lstat().st_ctime_ns >= stamp for path in (
        Path("/etc/sudoers"), directory, *directory.iterdir(), Path("/etc/group"), Path("/etc/passwd")))


def operational(entry, *, native=False):
    name = entry.pw_name
    require(native or all(os.fstat(fd).st_uid != entry.pw_uid for fd in range(3)),
            "Terminal operativa incompatible. Repite desde Windows.")
    require(sum(p.pw_uid == entry.pw_uid for p in pwd.getpwall()) == 1, "UID compartido.")
    require(stat.S_IMODE(Path(entry.pw_dir).lstat().st_mode) == 0o700,
            "Se requiere home privado (0700). Se mantienen los permisos existentes.")
    groups = set(os.getgrouplist(name, entry.pw_gid))
    if native:
        groups.update([os.getgid(), *os.getgroups()])
    check_groups(groups)
    if native:
        require(not policy_changed(), "Cambió la política local. Revalida sudo con luchtar -Reparar.")
    else:
        require(not sudo_access(name), "La política sudo permite ejecutar comandos.")
    # Inspect effective access (including ACLs) only as the operator.
    drop = () if native else ("/usr/bin/setpriv", "--reuid", name, "--regid", str(entry.pw_gid),
                              "--init-groups", "--no-new-privs")
    check = command(*drop, "/usr/bin/python3.12", "-ISB", "-c", """
import os, pwd, sys
from pathlib import Path
sockets = ('docker.sock', 'podman/podman.sock', 'containerd/containerd.sock',
           'libvirt/libvirt-sock', 'lxd/unix.socket', 'incus/unix.socket', 'systemd/private')
paths = ['/run/' + name for name in sockets] + [
    '/var/snap/lxd/common/lxd/unix.socket', '/etc', '/etc/sudoers', '/etc/sudoers.d',
    '/etc/wsl.conf', '/etc/apt', '/usr/bin', '/usr/local/sbin', '/usr/local/sbin/luchtar']
paths.extend(p.pw_dir for p in pwd.getpwall() if p.pw_uid != os.getuid()
             and (p.pw_uid == 0 or 1000 <= p.pw_uid < 65534) and p.pw_dir.startswith('/'))
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
if (os.getuid() != os.geteuid() or not os.getuid()
        or any(int(status[key], 16) for key in ('CapEff', 'CapPrm', 'CapAmb'))):
    sys.exit(2)
for path in paths:
    if os.access(path, os.W_OK):
        print(ascii(path))
        sys.exit(3)
""", capture=True, check=False)
    if check.returncode == 2:
        raise SystemExit("Identidad o capacidades privilegiadas.")
    if check.returncode == 3:
        raise SystemExit("Acceso de escritura incompatible: " + check.stdout.strip())
    require(check.returncode == 0, "Acceso indeterminado. Revisa grupos, ACL y sockets.")


def operator(default, fresh):
    users = pwd.getpwall()
    candidates = []
    for user in users:
        if not 1000 <= user.pw_uid < 65534:
            continue
        require(not fresh, "Alta inesperada durante la inicialización. Revisa Ubuntu desde Windows.")
        if user.pw_shell != "/bin/bash":
            continue
        try:
            entry = account(user.pw_name)
            operational(entry)
        except (SystemExit, KeyError, FileNotFoundError) as error:
            print(f"Se conserva {user.pw_name} sin usarla: {error}")
            continue
        candidates.append(user.pw_name)
    if not candidates:
        name = "projectos"
        taken = PRIVILEGED | {p.pw_name for p in users} | {g.gr_name for g in grp.getgrall()}
        if name in taken or os.path.lexists("/home/" + name):
            require(not fresh, "Cuenta, grupo o home projectos ocupado. Revisa la inicialización de Ubuntu.")
            name = input("projectos ocupado. Nombre libre para una cuenta nueva sin sudo (Intro cancela): ")
            require(name, "Preparación cancelada. Se conservan las cuentas y los datos.")
            require(re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", name),
                    "Usa hasta 32 letras minúsculas, cifras, _ o -, empezando por una letra.")
            require(name not in taken and not os.path.lexists("/home/" + name),
                    "Cuenta, grupo o home ocupado. Repite con otro nombre libre.")
        return name, True
    if default in candidates:
        return default, False
    if len(candidates) == 1:
        return candidates[0], False
    name = input(f"Cuenta operativa ({', '.join(candidates)}): ")
    require(name in candidates, "Selección de identidad cancelada.")
    return name, False


def prepare_operator(name, create, fresh):
    if create:
        # Never adopt or chmod a pre-existing home, even after a delayed confirmation.
        home = HOMES / name
        trusted_parent(home.parent)
        require(not os.path.lexists(home), "Home ocupado. Se conserva. Repite con otro nombre libre.")
        # Never let useradd recycle an orphan's owner or private group.
        used = {p.pw_uid for p in pwd.getpwall()} | {g.gr_gid for g in grp.getgrall()}
        for path in HOMES.iterdir():
            info = path.lstat()
            require(not stat.S_ISLNK(info.st_mode), "Home enlazado. Revisa los propietarios antes del alta.")
            used.update((info.st_uid, info.st_gid))
        uid = next((n for n in range(1000, 60001) if n not in used), None)
        require(uid and (not fresh or uid == 1000), "Sin UID libre seguro. Revisa los homes de Ubuntu.")
        command("/usr/sbin/useradd", "--uid", str(uid), "--create-home", "--home-dir", str(home), "--user-group",
                "--shell", "/bin/bash", "-K", "HOME_MODE=0700", name)
    user = account(name)
    require(not create or user.pw_uid == user.pw_gid == uid, "UID o GID de alta distinto del previsto.")
    require(not fresh or user.pw_uid == 1000, "UID inicial inesperado. Revisa OOBE desde Windows.")
    operational(user)


def config(text):
    # WSL accepts '=' and '#' comments, not ConfigParser's full INI grammar.
    # Reject ambiguous physical lines before relying on the native interop policy.
    require(not re.search(r"\\\r?\n|[\x00-\x08\x0b\x0c\x0e-\x1f]|\r(?!\n)|[^\S \t\r\n]", text)
            and all(re.fullmatch(r"[ \t]*(?:[#;].*|\[[A-Za-z][A-Za-z0-9]*\][ \t]*(?:#.*)?|"
                                 r"[A-Za-z][A-Za-z0-9]*[ \t]*=.*)?", line)
                    for line in text.replace("\r\n", "\n").split("\n")),
            "Sintaxis ambigua en /etc/wsl.conf. Se conserva.")
    parsed = configparser.ConfigParser(interpolation=None, delimiters=("=",), inline_comment_prefixes=("#",))
    try:
        parsed.read_string(text)
    except configparser.Error:
        raise ValueError("Revisa la sintaxis de /etc/wsl.conf.") from None
    require(not parsed.defaults() and len({s.lower() for s in parsed}) == len(parsed)
            and all("\n" not in value for section in parsed.sections() for value in parsed[section].values()),
            "Secciones ambiguas en /etc/wsl.conf. Se conserva.")
    return {s.lower(): parsed[s] for s in parsed.sections()}


def configured(text, operator):
    # Preserve foreign sections, comments, key spelling and compatible values.
    settings = {"boot": {"systemd": "true"}, "automount": {"enabled": "false"},
                "interop": {"enabled": "false", "appendWindowsPath": "false"},
                "user": {"default": operator}}
    sections = config(text)
    lines = text.splitlines(keepends=True)
    for section, keys in settings.items():
        for key, value in keys.items():
            current = sections.get(section, {}).get(key.lower())
            if current == value or section != "user" and current and current.lower() == value:
                continue
            inside = False
            for i, line in enumerate(lines):
                header = re.match(r"^\s*\[([^]]+)\]", line)
                if header:
                    if inside:
                        break
                    inside = header[1].lower() == section
                elif inside and (match := re.match(rf"^(\s*{key}\s*=\s*)[^#;\r\n]*?(\s*(?:[#;].*)?\s*)\Z", line, re.I)):
                    lines[i] = match[1] + value + match[2]
                    break
            else:
                i = len(lines)
            if current is None:
                if i and not lines[i - 1].endswith("\n"):
                    lines[i - 1] += "\n"
                lines.insert(i, ("" if inside else f"[{section}]\n") + f"{key}={value}\n")
    result = "".join(lines)
    actual = config(result)
    require(all(actual[s][k].lower() == v for s in settings for k, v in settings[s].items()),
            "No se pudo modificar wsl.conf sin ambigüedad.")
    return result


def apt(packages):
    if not packages:
        return
    command("/usr/bin/apt-get", "update", detached=True)
    command("/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", "/usr/bin/apt-get", "install", "--no-install-recommends", "--no-remove",
            "--no-upgrade", "-y", *packages, detached=True)


def apt_candidate(package):
    output = command("/usr/bin/apt-cache", "policy", package, capture=True).stdout
    versions = re.findall(r"(?m)^  Candidate: ([0-9][a-zA-Z0-9.+:~-]*)$", output)
    require(len(versions) == 1, "No se confirmó la candidata APT.")
    return versions[0]


@contextmanager
def apt_lifecycle(user):
    # Cooperate with the exact native per-user Bridge lifecycle lock. Open
    # user-owned paths only with the operator's effective UID, not root.
    directory = Path(f"/run/user/{user.pw_uid}")
    fd = None
    try:
        os.seteuid(user.pw_uid)
        try:
            info = directory.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == user.pw_uid
                    and not info.st_mode & 0o077 and directory.resolve(strict=True) == directory,
                    "Runtime de usuario inseguro.")
            fd = os.open(directory / "project-os-bridge-lifecycle.lock",
                         os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == user.pw_uid
                    and info.st_nlink == 1 and not info.st_mode & 0o077,
                    "Lock de lifecycle inseguro.")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.seteuid(0)
        yield fd
    except BlockingIOError:
        raise SystemExit("Lifecycle ocupado. Revisa Local Bridge y vuelve a confirmar.")
    finally:
        if fd is not None:
            os.close(fd)


def change_provider(package, version, user, *, upgrade):
    def installed():
        return command("/usr/bin/dpkg-query", "-W", "-f=${Version}", package, capture=True).stdout

    # The candidate is selected by Windows from system APT metadata and shown
    # in the native confirmation. Never refresh indexes in this transaction.
    with (apt_lifecycle(user) if upgrade else nullcontext()) as lock:
        # Recheck while holding the lock, after the Windows consent.
        require(apt_candidate(package) == version, "Cambió la candidata. Consulta la nueva versión y confirma otra vez.")
        if upgrade:
            command("/usr/bin/dpkg", "--compare-versions", installed(), "lt", version, detached=True)
            uid = str(user.pw_uid)
            operator = ("/usr/bin/setpriv", "--reuid", uid, "--regid", str(user.pw_gid), "--init-groups",
                        "--no-new-privs", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "HOME=" + user.pw_dir,
                        "LC_ALL=C", "XDG_RUNTIME_DIR=/run/user/" + uid,
                        "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/" + uid + "/bus")
            service = command(*operator, "/usr/bin/systemctl", "--user", "show", "--all",
                              "project-os-bridge.service", "--property=ActiveState", "--property=Job", capture=True, timeout=15)
            fields = service.stdout.splitlines()
            require(len(fields) == 2 and "ActiveState=inactive" in fields
                    and ("Job=" in fields or "Job=0" in fields),
                    "Detén Local Bridge y espera que terminen sus transiciones antes de actualizar.")
            # Re-observe the existing runtime as the unprivileged operator.
            # A stopped unit alone does not establish cleanup of prior Jobs.
            home = Path(user.pw_dir)
            instance = home / ".project-os-bridge"
            if os.path.lexists(instance):
                python = home / ".local/share/luchtar/local-bridge/.venv/bin/python"
                observed = command(*operator, str(python), "-I", "-B", "-m", "project_os_bridge.admin",
                                   "--root", str(instance), "status", capture=True, timeout=30)
                try:
                    state = json.loads(observed.stdout)
                    safe = (state.get("prepared") is False or (
                        state.get("prepared") is True and state.get("jobs_unverified") is False
                        and state.get("active_jobs") == 0 and state.get("unconfirmed_process_trees") == 0
                        and state.get("service", {}).get("active") == "inactive"
                        and state["service"].get("pending_job") is False
                        and state.get("maintenance_state") in (
                            "idle", "SUCCEEDED", "BLOCKED", "FAILED", "ROLLED_BACK")))
                except (ValueError, TypeError, AttributeError, KeyError):
                    safe = False
                require(safe, "Jobs o mantenimiento sin confirmar. Revisa Local Bridge antes de actualizar.")
        else:
            require(not os.access("/usr/bin/" + package, os.X_OK), "El paquete ya está disponible. Consulta otra vez.")
        # Inherit the lock in apt-get so an interrupted parent cannot allow a
        # cooperative lifecycle operation while the package transaction lives.
        options = {"pass_fds": (lock,)} if upgrade else {}
        command("/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", "/usr/bin/apt-get", "install", "--no-install-recommends", "--no-remove",
                "--only-upgrade" if upgrade else "--no-upgrade", "-y", package + "=" + version,
                detached=True, **options)
        require(installed() == version, "No se confirmó la versión instalada.")


def base_missing():
    return tuple(p for p in BASE if command("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status}", p,
                                           capture=True, check=False).stdout != "installed")


def shared_windows_mounts(mountinfo):
    """Recognize only the read-only usbipd helper export alongside WSL drivers."""
    target = "/run/usbipd-win"
    source = r"C:\Program Files\usbipd-win\WSL"
    # mountinfo escapes the source field, but 9p renders its aname literally.
    encoded = source.replace("\\", r"\134").replace(" ", r"\040")
    export = f"aname=drvfs;path={source};umask=222;symlinkroot=/mnt/"
    seen = False
    for line in mountinfo.splitlines():
        left, separator, right = line.partition(" - ")
        fields = left.split()
        if not separator or len(fields) < 6:
            return True
        root, path, flags = fields[3:6]
        fs, _, details = right.partition(" ")
        if path == target:
            device, _, options = details.partition(" ")
            vfs, superblock = flags.split(","), options.split(",")
            if (seen or fs != "9p" or root != "/" or device != encoded
                    or any("ro" not in opts or "rw" in opts for opts in (vfs, superblock))
                    or [opt for opt in superblock if opt.startswith("aname=")] != [export]):
                return True
            seen = True
        elif path.startswith(target + "/"):
            return True
        elif fs in {"9p", "drvfs", "virtiofs"} and path != "/usr/lib/wsl/drivers":
            return True
    return not mountinfo


def effective(since, expected, *, quiet=False):
    # PID 1 may have restarted long after the shared WSL VM booted.
    start = int(Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19])
    boot = time.time() - float(Path("/proc/uptime").read_text().split()[0])
    shared = shared_windows_mounts(Path("/proc/self/mountinfo").read_text())
    # WSL2's VM-wide binfmt handler is not the distro's interop permission.
    # Validate the protected per-distro policy at provision/dispatch, and
    # verify boot time and actual shared mounts here. Do not touch VM handlers.
    reasons = []
    if Path("/proc/1/comm").read_text().strip() != "systemd":
        reasons.append("PID 1 todavía no es systemd")
    if shared:
        reasons.append("hay montajes compartidos con Windows")
    if since > boot + start / os.sysconf("SC_CLK_TCK") + 1:
        reasons.append("/etc/wsl.conf es posterior al inicio de PID 1")
    if reasons:
        print("Arranque sin validar. " + ". ".join(reasons) + ".", file=sys.stderr)
        raise SystemExit(RESTART)
    memory = int(re.search(r"^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1])
    swap = int(re.search(r"^SwapTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1])
    processors = len(os.sched_getaffinity(0))
    if not quiet:
        print(f"Recursos efectivos: {memory} KiB de RAM, {processors} CPU, {swap} KiB de swap.")
    require(memory > 0 and processors > 0 and any(p.name != "lo" for p in Path("/sys/class/net").iterdir()),
            "Revisa los recursos y la red de WSL desde Windows.")
    if expected:
        mode, ram, cpu, disk = (v if v != "-" else "" for v in expected)
        if mode:
            observed = command("/usr/bin/wslinfo", "--networking-mode", capture=True).stdout.strip().lower()
            require(mode == observed, f"Red efectiva {observed}. Revisa .wslconfig y reinicia WSL.")
        # Linux reserves part of guest RAM and swap for its own metadata.
        require((not cpu or processors == int(cpu))
                and (not ram or int(ram) * 0.8 <= memory <= int(ram))
                and (not disk or int(disk) * 0.98 <= swap <= int(disk)),
                "Recursos distintos de .wslconfig. Revisa los límites y reinicia WSL cuando sea seguro.")


# Move only the runuser child out of the admin's user slice before
# runuser-l opens PAM. The scope execs runuser and preserves its status.
RUNUSER = ("/usr/bin/systemd-run", "--system", "--scope", "--slice=system.slice",
           "--quiet", "--no-ask-password", "--expand-environment=no", "--", "/usr/sbin/runuser")


def login_checks(name, *, native=False):
    uid = account(name).pw_uid
    # WSL starts a separate /bin/login per UID. Its --exec process need not
    # belong to that session. runuser-l, in contrast, must register itself.
    registered = f'test "$(/usr/bin/loginctl show-session self -p User --value)" = {uid}'
    if native:
        registered = f"""
registered=0
for session in $(/usr/bin/loginctl show-user {uid} -p Sessions --value); do
    if test "$(/usr/bin/loginctl show-session "$session" -p Service --value)" = login; then
        registered=1
        break
    fi
done
test "$registered" = 1
"""
    return f"""
set -eu
test "$UID" = {uid} && test "$EUID" = {uid} && test "$HOME" = /home/{name} || exit 1
{registered}
XDG_RUNTIME_DIR="${{XDG_RUNTIME_DIR-}}"
XDG_RUNTIME_DIR="${{XDG_RUNTIME_DIR%/}}"
test "$XDG_RUNTIME_DIR" = /run/user/{uid}
test -d "$XDG_RUNTIME_DIR" && test -O "$XDG_RUNTIME_DIR" || exit 1
test "${{DBUS_SESSION_BUS_ADDRESS-}}" = "unix:path=$XDG_RUNTIME_DIR/bus"
test -S "$XDG_RUNTIME_DIR/bus" && test -O "$XDG_RUNTIME_DIR/bus" || exit 1
/usr/bin/busctl --user call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.DBus.Peer Ping || exit 1
/usr/bin/timeout 15 /usr/bin/systemctl --user is-system-running --wait >/dev/null || exit 1
"""


def as_operator(name, script):
    return command(*RUNUSER, "--pty", "--login", "--shell", "/bin/bash",
                   "--command", login_checks(name) + script, name, check=False).returncode


def verify_session(name):
    require(as_operator(name, """
case ":$PATH:" in *:/mnt/[a-z]/*|*:/mnt/[a-z]:*) exit 1;; esac
test -z "${WSL_INTEROP-}" || exit 1
if command -v cmd.exe >/dev/null; then exit 1; fi
/usr/bin/git --version
test -s /etc/ssl/certs/ca-certificates.crt
""") == 0, "Revisa HOME, PATH Windows, interop, logind, D-Bus, systemd de usuario, Git y certificados.")


def installed_source(data, name):
    # Bind the protected entry to the prepared account. The operator need not
    # read a private /etc/wsl.conf and cannot select a different role.
    digest = hashlib.sha256(name.encode() + b"\0" + data).hexdigest().encode()
    return data + b"\n# Luchtar SHA256 " + digest + b"\n"


def entry_bytes(name, *, renewing=False):
    info = trusted(CONSOLE, missing=True)
    if not info:
        return None
    data = CONSOLE.read_bytes()
    code = data.rpartition(b"\n# Luchtar SHA256 ")[0]
    # Only preparation may replace a binding to a prior account or orphaned home.
    # wsl.conf may already contain the new name after an interrupted write.
    if renewing:
        names = {p.pw_name for p in pwd.getpwall() if 1000 <= p.pw_uid < 65534}
        names.update(p.name for p in HOMES.iterdir() if re.fullmatch(r"[a-z_][a-z0-9_-]*", p.name))
    else:
        names = [name]
    require(stat.S_IMODE(info.st_mode) == 0o755 and any(installed_source(code, n) == data for n in names),
            "Vínculo de entrada inválido. Se conserva. Revisa la cuenta desde Windows.")
    return data


def launcher(*, repair=False):
    require(os.getuid() == os.geteuid() != 0, "Se requiere el operador.")
    # provision.sh includes the pinned policy for offline verification.
    scope = {"__name__": "distribution"}
    exec(compile(POLICY, "distribution.py", "exec"), scope)
    policy = SimpleNamespace(**scope)
    try:
        return checked_launcher(policy, repair=repair)
    except policy.ProjectError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit("Revisa el origen, bloqueo, refs, recibo y comando de la instalación. Se conserva.") from None


def checked_launcher(policy, *, repair=False):
    kit = policy.managed_path()
    policy.installation_parent(kit, Path.home())
    with policy.installation_lock(kit) as lock:
        path = policy.launcher_path()
        snapshot = policy.checkout(kit, launcher=path)
        (head, bound, integrated), attempt, _ = snapshot
        if not attempt and not policy.present(path):
            require(head == bound == integrated, "Falta el launcher y los refs difieren. Revisa la recuperación.")
            require(policy.terminal_consent("Falta el launcher. ¿Restaurar solo " + str(path) + "?",
                                            ["Revisión instalada " + bound]), "Restauración cancelada.")
            require(policy.checkout(kit, launcher=path) == snapshot and not policy.present(path)
                    and policy.launcher_path() == path, "Cambió la instalación. Se conserva.")
            policy.load_blob(kit, bound, policy.UI).publish(kit, bound, path, bound, missing=True)
        if attempt or repair:
            # Repair the installed UI or reconcile the pending publication.
            require(not (attempt and policy.bridge_present(kit)), "Intento de distribución en conflicto con Bridge. Se conserva.")
            os.umask(0o077)
            require(policy.standalone(kit, path, policy.terminal_consent, snapshot, lock, recover=bound),
                    "Recuperación pendiente. Repite la entrada.")
            (head, bound, integrated), attempt, _ = policy.checkout(kit, launcher=path)
            require(not attempt and head == bound == integrated, "Publicación pendiente. Revisa los refs.")
        ui = policy.load_blob(kit, bound, policy.UI)
        return path, ui.check_launcher(kit, path, bound)


def install(name, source, sha, *, approved=False, ci_run=None):
    require(re.fullmatch("[0-9a-f]{40}", sha), "SHA inválido.")
    # The protected stage contains the canonical policy verified by provision.sh.
    code = """
import runpy, sys
from pathlib import Path
source = Path(sys.argv.pop(1))
sha = sys.argv.pop(1)
approved = sys.argv.pop(1) == "1"
ci_run = int(sys.argv.pop(1)) or None
check_only = sys.argv.pop(1) == "check"
gate = runpy.run_path(str(source / "local-bridge/src/project_os_bridge/distribution.py"))
if check_only:
    gate["check_git_main"](source, sha)
else:
    raise SystemExit(0 if gate["main"](source=source, expected_revision=sha, initial_approved=approved, ci_run=ci_run) else 1)
"""
    entry = (f"/usr/bin/python3 -I -B -c {shlex.quote(code)} {shlex.quote(str(source))} "
             f"{sha} {int(approved)} {ci_run or 0}")
    # Never drive product maintenance just to finish system preparation.
    require(as_operator(name, f"""
kit="$HOME/.local/share/luchtar"
if ! test -e "$kit" || (test -f "$kit/.git/project-os-ui-pending" &&
    ! test -e "$HOME/.local/bin/luchtar" && ! test -L "$HOME/.local/bin/luchtar" &&
    ! test -e "$HOME/.local/bin/project-os" && ! test -L "$HOME/.local/bin/project-os"); then
    cd {shlex.quote(str(source))}
    {entry} install
    test "$(/usr/bin/git -C "$kit" rev-parse refs/project-os/installed-v1)" = {sha}
else
    {entry} check
fi
exec /usr/bin/python3.12 -ISB -c 'import runpy; runpy.run_path("/usr/local/sbin/luchtar")["launcher"]()'
""") == 0, "Instalación pendiente. Consulta el diagnóstico del instalador y repite la entrada.")


def provision(source, sha, atomic_file, expected, *, ci_run=None):
    console()
    info = trusted(CONF, missing=True)
    old = CONF.read_bytes().decode() if info else ""
    *limits, initial = expected
    fresh = initial in ("new", "new-approved")
    approved = initial == "new-approved"
    if initial == "approved:1000":
        name = "projectos"
        user = account(name)
        require(info and user.pw_uid == 1000 and configured(old, name) == old,
                "Cambió la cuenta o configuración del alta. Repite la preparación desde Windows.")
        require(entry_bytes(name) == installed_source((source / "wsl.py").read_bytes(), name)
                and not policy_changed() and not base_missing(),
                "Cambió la preparación del alta. Repite desde Windows.")
        operational(user)
        effective(info.st_mtime, limits)
        verify_session(name)
        install(name, source, sha, approved=True, ci_run=ci_run)
        return
    name, create = operator(config(old).get("user", {}).get("default"), fresh)
    new = configured(old, name)
    if info and new != old:
        # atomic_file creates a new inode in /etc and copies only the mode.
        parent = CONF.parent.stat()
        gid = parent.st_gid if parent.st_mode & stat.S_ISGID else os.getegid()
        require(info.st_gid == gid and "system.posix_acl_access" not in os.listxattr(CONF)
                and "system.posix_acl_default" not in os.listxattr(CONF.parent),
                "No se puede conservar el grupo o la ACL de /etc/wsl.conf. Se conserva el archivo.")
    packages = base_missing()
    code = (source / "wsl.py").read_bytes()
    entry = installed_source(code, name)
    prior = entry_bytes(name, renewing=True)
    publish = (entry != prior or new != old or policy_changed()
               or (info.st_ctime_ns >= CONSOLE.stat().st_ctime_ns
                   and (not info.st_mode & stat.S_IROTH or "system.posix_acl_access" in os.listxattr(CONF))))
    print("Crear" if create else "Reutilizar", f"cuenta operativa sin sudo: {name} (home privado).")
    if new != old:
        print(f"/etc/wsl.conf: systemd activo, sin automount, interop ni PATH Windows. Usuario {name}.")
    if packages:
        print("APT de Ubuntu y dependencias necesarias:", *packages)
    if publish:
        print("Vincular la entrada protegida", CONSOLE, "a", name)
    if (new != old or publish or packages or create) and not approved:
        require(input("¿Aplicar estos cambios en Ubuntu? [s/N] ") == "s", "Preparación cancelada.")
    prepare_operator(name, create, fresh)
    apt(packages)
    require(not base_missing(), "Faltan paquetes base. Revisa APT.")
    if packages:
        operational(account(name))
    if new != old:
        atomic_file(CONF, new.encode(), mode=info.st_mode & 0o777 if info else 0o644, replace=True)
    # Publish the consented system changes together, before the distro restart.
    # Both session and APT check effective isolation before use.
    if publish:
        # Only replace the protected binding observed before consent.
        require(entry_bytes(name, renewing=True) == prior,
                "Cambió la entrada protegida. Repite la preparación.")
        atomic_file(CONSOLE, entry, mode=0o755, replace=prior is not None)
    require(entry_bytes(name) == entry, "No se confirmó la entrada administrativa.")
    if new != old or initial != str(account(name).pw_uid):
        print("Reinicia la distribución para aplicar el usuario operativo y el aislamiento.")
        raise SystemExit(RESTART)
    effective(CONF.stat().st_mtime, limits)
    verify_session(name)
    install(name, source, sha, ci_run=ci_run)


def bridge_pid():
    # Maintenance can stop and replace the supervisor. Query without starting either unit.
    result = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", "--property=MainPID", "--value",
         "project-os-bridge.service", "project-os-bridge-maintenance.service"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=5)
    bridge, maintenance = map(int, result.stdout.split())
    return bridge or maintenance


def hold_bridge():
    pid = bridge_pid()
    if not pid:
        return
    # Only one closed UI needs to retain its wsl.exe. Never take the lifecycle lock.
    lock = Path(f"/run/user/{os.getuid()}/luchtar-session.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        announced = False
        while pid:
            try:
                process = os.pidfd_open(pid)
            except ProcessLookupError:
                previous, pid = pid, bridge_pid()
                if pid == previous:
                    raise
                continue
            try:
                # Recheck the unit after opening to exclude a recycled PID.
                current = bridge_pid()
                if current != pid:
                    pid = current
                    continue
                if not announced:
                    with suppress(BrokenPipeError):  # Windows may have closed already.
                        os.write(1, b"+")
                    announced = True
                select.select([process], [], [])
            finally:
                os.close(process)
            pid = bridge_pid()
    finally:
        os.close(fd)


# The Windows owner provisions one opt-in device per distribution. The
# protected file doubles as a lease: process exit releases the lock in-kernel.
USB_POLICY = Path("/etc/luchtar-android-usb")
USB_SYS = Path("/sys/bus/usb/devices")


def usb_device(fingerprint):
    """Resolve a fresh, unique USB/IP device, never a cached bus or node."""
    matches = []
    for link in USB_SYS.iterdir():
        if not re.fullmatch(r"\d+-\d+(?:\.\d+)*", link.name):
            continue
        device = link.resolve(strict=True)
        if not any(p.name.startswith("vhci_hcd.") for p in device.parents):
            continue
        if not (device / "serial").is_file():
            continue
        vendor, product, serial = [(device / field).read_text().strip().lower()
                                   for field in ("idVendor", "idProduct", "serial")]
        if not re.fullmatch(r"[a-z0-9._-]{6,128}", serial):
            continue
        identity = f"{vendor}:{product}:{serial}".encode("ascii")
        if hashlib.sha256(identity).hexdigest() == fingerprint:
            matches.append(device)
    require(len(matches) == 1, "USB ausente o ambiguo.")
    device = matches[0]
    fields = ("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol")
    interfaces = [entry for entry in device.glob(device.name + ":*")
                  if [(entry / key).read_text().strip() for key in fields] == ["ff", "42", "01"]]
    require(len(interfaces) == 1, "Interfaz ADB ausente o ambigua.")
    bus, number = [int((device / field).read_text()) for field in ("busnum", "devnum")]
    major, minor = map(int, (device / "dev").read_text().split(":"))
    require(major == 189 and 1 <= bus <= 999 and 1 <= number <= 127, "Nodo USB inválido.")
    return Path(f"/dev/bus/usb/{bus:03d}/{number:03d}"), os.makedev(major, minor)


def check_usb_group(user):
    group = grp.getgrgid(user.pw_gid)
    require(user.pw_gid >= 1000 and group.gr_name == user.pw_name
            and not set(group.gr_mem) - {user.pw_name}
            and not any(p.pw_gid == user.pw_gid and p.pw_uid != user.pw_uid for p in pwd.getpwall()),
            "USB requiere un grupo privado para la cuenta operativa.")


def enroll_usb(user, fingerprint):
    require(re.fullmatch("[0-9a-f]{64}", fingerprint), "Identidad USB inválida.")
    require(not trusted(USB_POLICY, missing=True), "Revoca primero el dispositivo anterior.")
    # Windows may report attach before sysfs has published the interfaces.
    for attempt in range(6):
        try:
            usb_device(fingerprint)
            break
        except (OSError, SystemExit):
            if attempt == 5:
                raise
            time.sleep(0.5)
    with USB_POLICY.open("xb") as policy:
        try:
            os.fchown(policy.fileno(), 0, user.pw_gid)
            policy.write((fingerprint + "\n").encode("ascii"))
            policy.flush()
            os.fchmod(policy.fileno(), 0o640)
        except OSError:
            USB_POLICY.unlink()
            raise


def usb_registered(policy):
    info = os.fstat(policy.fileno())
    return info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o640


def revoke_usb(policy):
    # Withdraw access first. Keep this inode as the enrollment barrier until
    # the supervisor releases its record lock after restoring the USB node.
    os.fchmod(policy.fileno(), 0o600)
    for attempt in range(21):
        try:
            fcntl.lockf(policy, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if attempt == 20:
                raise SystemExit("Restauración USB pendiente. Repite Revocar.") from None
            time.sleep(0.1)
        else:
            if os.fstat(policy.fileno()).st_nlink:
                USB_POLICY.unlink()
            return


def usb_requested(policy):
    if not usb_registered(policy):
        return False
    try:
        fcntl.flock(policy, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    fcntl.flock(policy, fcntl.LOCK_UN)
    return False


@contextmanager
def usb_access(fd, expected, gid):
    # Pin the opened node through cleanup. A new enumeration can reuse its path.
    info = os.fstat(fd)
    mode = stat.S_IMODE(info.st_mode)
    require(stat.S_ISCHR(info.st_mode) and info.st_rdev == expected and info.st_uid == 0
            and info.st_gid in (0, gid) and mode in (0o600, 0o640, 0o644, 0o660, 0o664)
            and "system.posix_acl_access" not in os.listxattr(fd), "Permisos USB ajenos.")
    try:
        os.fchown(fd, -1, gid)
        os.fchmod(fd, 0o660)
        yield
    finally:
        os.fchown(fd, -1, info.st_gid)
        os.fchmod(fd, mode)


def grant_usb(policy, fingerprint, user):
    require(usb_requested(policy), "Sesión USB inactiva.")
    node, expected = usb_device(fingerprint)
    for parent in reversed(node.parents):
        trusted_parent(parent)
    fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        require(usb_device(fingerprint) == (node, expected) and usb_requested(policy),
                "Cambió el dispositivo o terminó la sesión.")
        with usb_access(fd, expected, user.pw_gid):
            while usb_requested(policy) and os.fstat(fd).st_nlink:
                time.sleep(1)
                if usb_device(fingerprint) != (node, expected):
                    break
    finally:
        os.close(fd)


def usb_session(policy, fingerprint, duration):
    require(1 <= duration <= 3600, "Duración USB inválida.")
    try:
        fcntl.flock(policy, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Ya hay una sesión USB activa.") from None
    deadline = time.monotonic() + duration
    previous = None
    while usb_registered(policy) and time.monotonic() < deadline:
        try:
            node, _ = usb_device(fingerprint)
            state = "USB_READY" if os.access(node, os.R_OK | os.W_OK) else "USB_WAITING_ACCESS"
        except (OSError, SystemExit):
            state = "USB_WAITING_DEVICE"
        if state != previous:
            print(state, flush=True)
            previous = state
        time.sleep(1)


def usb_action(user, action, args):
    admin = action in ("usb-enroll", "usb-revoke", "usb-grant")
    uid = 0 if admin else user.pw_uid
    require(os.getuid() == os.geteuid() == uid and not os.environ.get("WSL_INTEROP"),
            "Contexto USB inválido.")
    require(len(args) == int(action in ("usb-enroll", "usb-session")), "Argumentos USB inválidos.")
    os.umask(0o077)
    if admin:
        os.environ.clear()
        os.environ.update(SYSTEM)
    if action != "usb-revoke":
        check_usb_group(user)
    if action in ("usb-enroll", "usb-grant", "usb-session"):
        operational(user, native=not admin)
        effective(CONF.stat().st_mtime, [], quiet=True)
    if action == "usb-enroll":
        return enroll_usb(user, args[0])
    revoking = action == "usb-revoke"
    try:
        info = trusted(USB_POLICY)
    except FileNotFoundError:
        if revoking:
            return  # Windows may still need to remove its scheduled task.
        raise
    allowed_modes = (0o640, 0o600) if revoking else (0o640,)
    require(info.st_gid == user.pw_gid and stat.S_IMODE(info.st_mode) in allowed_modes
            and info.st_size == 65, "Registro USB inválido.")
    with USB_POLICY.open("r+" if admin else "r", encoding="ascii") as policy:
        require(os.path.samestat(info, os.fstat(policy.fileno())), "Cambió el registro USB.")
        fingerprint = policy.read().strip()
        require(re.fullmatch("[0-9a-f]{64}", fingerprint), "Registro USB inválido.")
        if revoking:
            revoke_usb(policy)
        elif action == "usb-state":
            print(fingerprint if usb_requested(policy) else "idle")
        elif action == "usb-grant":
            # POSIX record locks are independent of the operator's flock on Linux.
            # Two supervisors must never save and restore each other's permissions.
            fcntl.lockf(policy, fcntl.LOCK_EX | fcntl.LOCK_NB)
            grant_usb(policy, fingerprint, user)
        elif action == "usb-session":
            usb_session(policy, fingerprint, int(args[0]))


def dispatch(name, action, args):
    user = account(name)
    if action in ("usb-enroll", "usb-state", "usb-session", "usb-revoke", "usb-grant"):
        return usb_action(user, action, args)
    if action == "apt":
        versioned = (len(args) == 3 and args[0] in ("install", "upgrade")
                     and args[1] in ("git", "gh", "adb")
                     and re.fullmatch(r"[0-9][a-zA-Z0-9.+:~-]{0,255}", args[2]))
        require(os.getuid() == os.geteuid() == 0 and (tuple(args) in PACKAGES or versioned or args == ["refresh"])
                and not os.isatty(0), "Solicitud de paquetes inválida.")
        os.chdir("/")
        os.environ.clear()
        os.environ.update(SYSTEM)
        os.umask(0o022)
        operational(user)
        effective(CONF.stat().st_mtime, [])
        if args == ["refresh"]:
            command("/usr/bin/apt-get", "update", "--error-on=any", detached=True)
            return
        if versioned:
            action, package, version = args
            change_provider(package, version, user, upgrade=action == "upgrade")
            args = [package]
        else:
            apt(tuple(p for p in args if not os.access("/usr/bin/" + p, os.X_OK)))
        require(all(os.access("/usr/bin/" + p, os.X_OK) for p in args),
                "No se confirmó la instalación de los paquetes.")
        return

    require(os.getuid() == os.geteuid() == user.pw_uid and not os.environ.get("WSL_INTEROP"),
            "Revisa el usuario predeterminado y el aislamiento de Ubuntu.")
    require(not re.search(r"(?:^|:)/mnt/[a-z](?:/|:|$)", os.environ.get("PATH", "")),
            "Se detectó PATH de Windows.")
    require((action == "session" and not args) or
            (action == "open" and len(args) == 1 and all(os.isatty(fd) for fd in range(3))),
            "Abre Luchtar desde Windows.")
    operational(user, native=True)
    checks = login_checks(name, native=True)
    if action == "session":
        # An open wsl.exe keeps the distro alive while the GUI awaits consent.
        effective(CONF.stat().st_mtime, [], quiet=True)
        checks += "printf .; read -r _ || :"
    result = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", "-c", checks])
    if action == "session":
        if result.returncode:
            print("Sesión de usuario sin validar. Revisa login, D-Bus y systemd de usuario.", file=sys.stderr)
            raise SystemExit(76)
        hold_bridge()
        return
    require(result.returncode == 0, "Revisa la sesión de usuario.")
    if not os.access("/usr/bin/git", os.X_OK):
        raise SystemExit(41)
    repair = args[0] == "repair"
    path, actual = launcher(repair=repair)
    os.environ["LUCHTAR_CONSOLE"] = "1"
    os.environ["LUCHTAR_RETURN"] = "" if repair else args[0]
    # Execute the checked bytes, never reopen a mutable path for code.
    sys.argv = [str(path)]
    exec(compile(actual, str(path), "exec"), {"__name__": "__main__", "__file__": str(path)})


def main():
    info = trusted(CONF)
    uid = os.getuid()
    try:
        text = CONF.read_bytes().decode()
    except PermissionError:
        # A private config need not be made readable. Its root-validated state
        # must predate the protected entry; an ambiguous timestamp blocks.
        require(uid != 0 and info.st_ctime_ns < CONSOLE.stat().st_ctime_ns,
                "No se confirmó wsl.conf privado. Revalida con luchtar -Reparar.")
        text = None
    name = config(text)["user"]["default"] if uid == 0 else pwd.getpwuid(uid).pw_name
    if text is not None:
        require(configured(text, name) == text, "Revisa el aislamiento de wsl.conf con luchtar -Reparar.")
    require(len(sys.argv) >= 2 and Path(__file__) == CONSOLE and entry_bytes(name),
            "Usa la entrada instalada de Luchtar.")
    dispatch(name, sys.argv[1], sys.argv[2:])


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError, EOFError, KeyboardInterrupt):
        raise SystemExit("Revisa los requisitos y vuelve a abrir Luchtar.") from None

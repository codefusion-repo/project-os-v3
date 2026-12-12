#!/usr/bin/python3.12 -ISB
"""Ubuntu WSL2 preparation and protected dispatch for the Windows entry."""
import configparser
import grp
import hashlib
import os
from pathlib import Path
import pwd
import re
import shlex
import stat
import subprocess
import sys
import time

CONSOLE = Path("/usr/local/sbin/luchtar")
CONF = Path("/etc/wsl.conf")
SYSTEM = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LC_ALL": "C.UTF-8",
          "TERM": "xterm-256color"}
# No command or configuration from the user installation runs as root.
PACKAGES = {("git",), ("gh",), ("adb",), ("unzip",), ("gpg",), ("unzip", "gpg")}
BASE = ("git", "python3.12", "python3.12-venv", "ca-certificates")
RESTART = 75


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def trusted(path, *, missing=False):
    for parent in reversed(path.parents):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                "Directorio de sistema inseguro. Se conserva.")
    if not missing or os.path.lexists(path):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and not info.st_mode & 0o022, "Archivo de sistema ajeno o inseguro. Se conserva.")
        return info


def command(*argv, capture=False, check=True, detached=False):
    return subprocess.run(argv, cwd="/", env=SYSTEM, check=check, text=True,
                          stdin=subprocess.DEVNULL if capture or detached else None, capture_output=capture,
                          start_new_session=capture or detached)


def console():
    require(os.getuid() == os.geteuid() == 0 and all(os.isatty(fd) for fd in range(3)),
            "Inicia la consola local desde una sesión administrativa de WSL.")
    os.chdir("/")
    os.environ.clear()
    os.environ.update(SYSTEM)
    os.umask(0o022)


def sudo_access(name):
    result = command("/usr/bin/sudo", "-n", "-l", "-U", name, capture=True, check=False)
    listing = result.stdout + result.stderr
    if result.returncode == 1 and re.search(rf"User {re.escape(name)} is not allowed to run sudo on ", listing):
        return False
    require(result.returncode == 0 and "NOPASSWD" not in listing and "!authenticate" not in listing
            and re.search(r"\(ALL(?:\s*:\s*ALL)?\)\s+(?:PASSWD:\s*)?ALL\s*$", listing, re.M),
            f"Política sudo incompatible o indeterminada para {name}. Revisa la cuenta desde administración.")
    return True


def account(name):
    require(re.fullmatch(r"[a-z_][a-z0-9_-]*", name), "Nombre de cuenta incompatible.")
    entry = pwd.getpwnam(name)
    require(1000 <= entry.pw_uid < 65534 and entry.pw_dir == "/home/" + name
            and entry.pw_shell == "/bin/bash", "Se requiere una cuenta humana con Bash y home propio.")
    home = Path(entry.pw_dir)
    info = home.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == entry.pw_uid
            and home.resolve(strict=True) == home, "Home ajeno o enlazado. Se conserva.")
    parent = home.parent.lstat()
    require(parent.st_uid == 0 and not parent.st_mode & 0o022, "Directorio de homes inseguro.")
    return entry


def operational(entry):
    name = entry.pw_name
    require(all(os.fstat(fd).st_uid != entry.pw_uid for fd in range(3)),
            "Terminal operativa incompatible. Abre una sesión administrativa independiente.")
    groups = {grp.getgrgid(g).gr_name for g in os.getgrouplist(name, entry.pw_gid)}
    require(not sudo_access(name) and not groups.intersection({
        "root", "sudo", "admin", "adm", "wheel", "docker", "lxd", "incus", "incus-admin",
        "libvirt", "disk", "shadow", "podman", "systemd-journal", "kvm", "tty", "input"}),
        "La cuenta operativa tiene privilegios incompatibles. Se conservan sus permisos.")
    # Inspect effective access (including ACLs) after dropping all identities.
    check = command("/usr/bin/setpriv", "--reuid", name, "--regid", str(entry.pw_gid), "--init-groups",
                    "--no-new-privs", "/usr/bin/python3.12", "-ISB", "-c", """
import os, sys
from pathlib import Path
sockets = ('docker.sock', 'podman/podman.sock', 'containerd/containerd.sock',
           'libvirt/libvirt-sock', 'lxd/unix.socket', 'incus/unix.socket', 'systemd/private')
paths = ['/run/' + name for name in sockets] + [
    '/var/snap/lxd/common/lxd/unix.socket', '/etc', '/etc/sudoers', '/etc/sudoers.d',
    '/etc/wsl.conf', '/etc/apt', '/usr/bin', '/usr/local/sbin', '/usr/local/sbin/luchtar']
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
if (os.getuid() != os.geteuid() or not os.getuid()
        or any(int(status[key], 16) for key in ('CapEff', 'CapPrm', 'CapAmb'))
        or any(os.access(p, os.W_OK) for p in paths)):
    sys.exit(1)
""", capture=True, check=False)
    require(check.returncode == 0, "Acceso privilegiado o indeterminado. Revisa grupos, ACL y sockets.")


def choose(candidates, preferred, role):
    if preferred in candidates:
        return preferred
    if len(candidates) == 1:
        return candidates[0]
    name = input(f"Cuenta {role} ({', '.join(candidates)}): ")
    require(name in candidates, "Selección de identidad cancelada.")
    return name


def identities(default):
    users = [p for p in pwd.getpwall() if 1000 <= p.pw_uid < 65534
             and p.pw_shell not in ("/usr/sbin/nologin", "/bin/false")]
    roles = {p.pw_name: sudo_access(p.pw_name) for p in users}
    admins = [n for n in roles if roles[n]]
    normal = [n for n in roles if not roles[n]]
    admin = choose(admins, None, "administrativa") if admins else "wsladmin"
    operator = choose(normal, default, "operativa") if normal else "projectos"
    require(roles.get(admin, True) and not roles.get(operator, False),
            "Nombre de alta ocupado por otro rol. Se conservan cuentas y permisos.")
    existing = {n: account(n) for n in (admin, operator) if n in roles}
    for name in (admin, operator):
        if name not in existing:
            require(not any(p.pw_name == name for p in pwd.getpwall())
                    and not os.path.lexists("/home/" + name), "Cuenta o home ya ocupado.")
    if admin in existing:
        require(not Path(existing[admin].pw_dir).lstat().st_mode & 0o022,
                "Home administrativo con escritura externa. Revisa su integridad antes de continuar.")
    if len(existing) == 2:
        require(existing[admin].pw_uid != existing[operator].pw_uid, "Se requieren UID distintos.")
    if operator in existing:
        operational(existing[operator])
    return admin, operator, roles


def prepare_accounts(admin, operator, roles):
    for name in (admin, operator):
        if name not in roles:
            command("/usr/sbin/adduser", "--disabled-password", "--gecos", "", name)
            if name == admin:
                command("/usr/sbin/adduser", name, "sudo")
                command("/usr/bin/passwd", name)
        user = account(name)
        if stat.S_IMODE(Path(user.pw_dir).lstat().st_mode) != 0o700:
            os.chmod(user.pw_dir, 0o700, follow_symlinks=False)
    require(sudo_access(admin) and account(admin).pw_uid != account(operator).pw_uid
            and command("/usr/bin/passwd", "-S", admin, capture=True).stdout.split()[1] == "P",
            "Se requiere una cuenta administrativa independiente con sudo autenticado.")
    operational(account(operator))


def config(text):
    parsed = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#", ";"))
    try:
        parsed.read_string(text)
    except configparser.Error:
        raise ValueError("Revisa la sintaxis de /etc/wsl.conf.") from None
    require(not parsed.defaults() and len({s.lower() for s in parsed}) == len(parsed),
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
    command("/usr/bin/apt-get", "install", "--no-install-recommends", "--no-remove",
            "--no-upgrade", "-y", *packages, detached=True)


def base_missing():
    return tuple(p for p in BASE if command("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status}", p,
                                           capture=True, check=False).stdout != "installed")


def effective(since, expected, *, quiet=False):
    # PID 1 may have restarted long after the shared WSL VM booted.
    start = int(Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19])
    boot = time.time() - float(Path("/proc/uptime").read_text().split()[0])
    mounts = [line.split(" - ", 1) for line in Path("/proc/self/mountinfo").read_text().splitlines()]
    shared = any(right.split()[0] in {"9p", "drvfs", "virtiofs"} and left.split()[4] != "/usr/lib/wsl/drivers"
                 for left, right in mounts)
    interop = any(p.read_text().startswith("enabled")
                  for p in Path("/proc/sys/fs/binfmt_misc").glob("WSLInterop*"))
    if (Path("/proc/1/comm").read_text().strip() != "systemd" or shared or interop
            or since > boot + start / os.sysconf("SC_CLK_TCK") + 1):
        restart()
    memory = int(re.search(r"^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1])
    swap = int(re.search(r"^SwapTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1])
    processors = len(os.sched_getaffinity(0))
    if not quiet:
        print(f"Recursos efectivos: {memory} KiB de RAM, {processors} CPU, {swap} KiB de swap.")
    require(memory > 0 and processors > 0 and any(p.name != "lo" for p in Path("/sys/class/net").iterdir()),
            "Revisa los recursos y la red de WSL desde Windows.")
    if expected:
        mode, ram, cpu, disk, stamp = (v if v != "-" else "" for v in expected)
        require(int(stamp) <= boot + 1, "Cambio global pendiente. Guarda el trabajo y reinicia la VM WSL.")
        if mode:
            observed = command("/usr/bin/wslinfo", "--networking-mode", capture=True).stdout.strip().lower()
            require(mode == observed, f"Red efectiva {observed}. Revisa .wslconfig y reinicia WSL.")
        # Linux reserves part of guest RAM and swap for its own metadata.
        require((not cpu or processors == int(cpu))
                and (not ram or int(ram) * 0.8 <= memory <= int(ram))
                and (not disk or int(disk) * 0.98 <= swap <= int(disk)),
                "Recursos distintos de .wslconfig. Revisa los límites y reinicia WSL cuando sea seguro.")


def restart():
    print("Revisa montajes e interop. Guarda el trabajo y termina solo esta distribución desde Windows "
          "con wsl --terminate <nombre>. Vuelve a abrirla y repite la entrada.")
    raise SystemExit(RESTART)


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
test "${{XDG_RUNTIME_DIR-}}" = /run/user/{uid}
test -d "$XDG_RUNTIME_DIR" && test -O "$XDG_RUNTIME_DIR" || exit 1
test "${{DBUS_SESSION_BUS_ADDRESS-}}" = "unix:path=$XDG_RUNTIME_DIR/bus"
test -S "$XDG_RUNTIME_DIR/bus" && test -O "$XDG_RUNTIME_DIR/bus" || exit 1
/usr/bin/busctl --user call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.DBus.Peer Ping || exit 1
/usr/bin/systemctl --user is-system-running --wait >/dev/null || exit 1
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
d=$(/usr/bin/mktemp -d)
trap 'rm -rf -- "$d"' EXIT
/usr/bin/python3.12 -I -m venv "$d/env"
"$d/env/bin/python" -I -c 'import sys,pip; assert sys.prefix != sys.base_prefix and sys.version_info[:2] == (3,12)'
""") == 0, "Revisa HOME, PATH Windows, interop, logind, D-Bus y systemd de usuario, Git y venv.")


def installed_source(data, name):
    # Bind the protected entry to the prepared account. The operator need not
    # read a private /etc/wsl.conf and cannot select a different role.
    digest = hashlib.sha256(name.encode() + b"\0" + data).hexdigest().encode()
    return data + b"\n# Luchtar SHA256 " + digest + b"\n"


def entry_bytes(name):
    info = trusted(CONSOLE, missing=True)
    if info:
        data = CONSOLE.read_bytes()
        require(stat.S_IMODE(info.st_mode) == 0o755 and
                installed_source(data.rpartition(b"\n# Luchtar SHA256 ")[0], name) == data,
                "La entrada es ajena, cambió la cuenta o hay daños. Revisa la preparación.")
        return data


def install(name, source, sha):
    require(re.fullmatch("[0-9a-f]{40}", sha), "SHA inválido.")
    require(as_operator(name, "cd " + shlex.quote(str(source)) + " && exec ./install.sh") == 0,
            "Instalación pendiente. Consulta el diagnóstico del instalador y repite la entrada.")
    require(as_operator(name, f"""
set -eu
test "$(command -v project-os-v3)" = "$HOME/.local/bin/project-os-v3"
test "$(/usr/bin/git -C "$HOME/.local/share/luchtar" rev-parse refs/project-os/installed-v1)" = {sha}
""") == 0, "Launcher o revisión pendiente. Revisa el perfil y el estado de mantenimiento.")
    print("Instalación verificada.")


def provision(source, sha, atomic_file, expected):
    console()
    info = trusted(CONF, missing=True)
    old = CONF.read_bytes().decode() if info else ""
    admin, name, roles = identities(config(old).get("user", {}).get("default"))
    new = configured(old, name)
    packages = base_missing()
    entry = installed_source((source / "wsl.py").read_bytes(), name)
    publish = entry != entry_bytes(name)
    print(f"Administración: {admin}. Operación sin sudo: {name}. Homes privados (0700).")
    if new != old:
        print(f"/etc/wsl.conf: systemd activo, sin automount, interop ni PATH Windows. Usuario {name}.")
    if packages:
        print("APT de Ubuntu y dependencias necesarias:", *packages)
    if publish:
        print("Publicar la entrada local protegida", CONSOLE)
    if new != old or publish or packages or any(n not in roles or
            stat.S_IMODE(Path(account(n).pw_dir).stat().st_mode) != 0o700 for n in (admin, name)):
        require(input("¿Preparar esta distribución y crear solo las cuentas indicadas que falten? [s/N] ") == "s",
                "Preparación cancelada.")
    prepare_accounts(admin, name, roles)
    apt(packages)
    require(not base_missing(), "Faltan paquetes base. Revisa APT.")
    if new != old:
        atomic_file(CONF, new.encode(), mode=info.st_mode & 0o777 if info else 0o644, replace=True)
        restart()
    effective(CONF.stat().st_mtime, expected)
    verify_session(name)
    if publish:
        atomic_file(CONSOLE, entry, mode=0o755, replace=True)
    require(entry_bytes(name) == entry, "No se confirmó la entrada administrativa.")
    install(name, source, sha)
    if not expected:
        print("Abre Luchtar desde Windows con el nombre de esta distribución.")


def dispatch(name, action, args):
    user = account(name)
    if action == "apt":
        require(os.getuid() == os.geteuid() == 0 and tuple(args) in PACKAGES
                and not os.isatty(0), "Solicitud de paquetes inválida.")
        os.chdir("/")
        os.environ.clear()
        os.environ.update(SYSTEM)
        os.umask(0o022)
        operational(user)
        effective(CONF.stat().st_mtime, [])
        apt(tuple(p for p in args if not os.access("/usr/bin/" + p, os.X_OK)))
        require(all(os.access("/usr/bin/" + p, os.X_OK) for p in args),
                "No se confirmó la instalación de los paquetes.")
        return

    require(os.getuid() == os.geteuid() == user.pw_uid and not os.environ.get("WSL_INTEROP"),
            "Revisa el usuario predeterminado y el aislamiento de Ubuntu.")
    checks = login_checks(name, native=True)
    if action == "session" and not args:
        # An open wsl.exe keeps the distro alive while the GUI awaits consent.
        effective(CONF.stat().st_mtime, [], quiet=True)
        checks += "printf .; read -r _ || :"
    else:
        require(action == "open" and len(args) == 1 and all(os.isatty(fd) for fd in range(3)),
                "Abre Luchtar desde Windows.")
        if not os.access("/usr/bin/git", os.X_OK):
            raise SystemExit(41)
        os.environ["LUCHTAR_CONSOLE"] = "1"
        os.environ["LUCHTAR_RETURN"] = args[0]
        checks += 'exec "$HOME/.local/bin/project-os-v3"'
    os.execl("/bin/bash", "bash", "--noprofile", "--norc", "-p", "-c", checks)


def main():
    trusted(CONF)
    name = (config(CONF.read_text())["user"]["default"] if os.getuid() == 0
            else pwd.getpwuid(os.getuid()).pw_name)
    require(len(sys.argv) >= 2 and Path(__file__) == CONSOLE and entry_bytes(name),
            "Usa la entrada instalada de Luchtar.")
    dispatch(name, sys.argv[1], sys.argv[2:])


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError, EOFError, KeyboardInterrupt):
        raise SystemExit("Revisa los requisitos y vuelve a abrir Luchtar.") from None

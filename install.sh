#!/bin/sh
# Bootstraps the private distribution and configures the installation user's Bash PATH.
set -eu
umask 077
# Host tools may not be resolved from the caller's directory or project PATH.
PATH=/usr/bin:/bin
export PATH
case "$(uname -s)" in Linux) ;; *) printf '%s\n' 'Se requiere Linux o WSL.' >&2; exit 1;; esac
command -v git >/dev/null 2>&1 || { printf '%s\n' 'Falta Git.' >&2; exit 1; }
# Offer only missing Ubuntu prerequisites in an interactive first installation.
# Maintenance and noninteractive execution never request sudo.
if ! command -v python3 >/dev/null 2>&1 || ! python3 -I -c 'import venv, ensurepip' >/dev/null 2>&1; then
    if [ "${1-}" != '--project-os-internal' ] && [ "${1-}" != '--prepare-current' ] && [ "${1-}" != '--launcher-text' ] &&
       [ -t 0 ] && [ -t 1 ] && [ "$(id -u)" -ne 0 ] &&
       grep -Eq '^ID="?ubuntu"?$' /etc/os-release && command -v sudo >/dev/null 2>&1; then
        packages=python3-venv
        command -v python3 >/dev/null 2>&1 || packages="python3 python3-venv"
        printf 'Faltan prerrequisitos de Python. Instalar %s desde apt oficial con sudo? [s/N]: ' "$packages"
        read -r answer
        case "$answer" in s|S) sudo apt-get update && sudo apt-get install $packages ;; *) exit 1 ;; esac
    fi
fi
command -v python3 >/dev/null 2>&1 || { printf '%s\n' 'Falta Python 3.9 o superior.' >&2; exit 1; }
python3 -I -B -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { printf '%s\n' 'Se requiere Python 3.9 o superior.' >&2; exit 1; }
SOURCE=$(python3 -I -B -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$0")
KIT_DIR=${HOME:?}/project-os-v3
# One canonical launcher body, reused by installation and recovery.
launcher_text() {
    python3 -I -B - "$KIT_DIR" "$1" <<'PY_LAUNCHER'
import hashlib, os, pathlib, shlex, sys
kit, version = pathlib.Path(sys.argv[1]), sys.argv[2]
kit_id = hashlib.sha256(os.fsencode(kit)).hexdigest()
quote = shlex.quote
git = ('/usr/bin/env -i PATH=/usr/bin:/bin HOME=' + quote(str(kit.parent)) +
       ' LC_ALL=C GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null'
       ' GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1 /usr/bin/git -C ' + quote(str(kit)) +
       ' -c core.fsmonitor=false')
selector = quote(str(kit / 'tools/select.py'))
python = quote(str(kit / '.venv/bin/python'))
print('#!/bin/sh\n# project-os-v3 launcher\n# kit-id: ' + kit_id + '\nset -eu')
if version == 'current':
    # Explicit local recovery is independent of HEAD, the UI and the wheel.
    recovery = """
import os, stat, sys, subprocess, re, types, json
from pathlib import Path
kit = Path(sys.argv.pop(1))
if kit != Path.home() / "project-os-v3" or kit.resolve(strict=True) != kit:
    raise SystemExit(2)
for folder in (kit, kit / ".git"):
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit(2)
env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
       "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
def git(*args):
    return subprocess.check_output(["/usr/bin/git", "-C", str(kit), "-c", "core.fsmonitor=false", *args],
                                   env=env, stderr=subprocess.DEVNULL, timeout=10)
keys = git("config", "--local", "--no-includes", "--name-only", "--list").lower().splitlines()
if (any(k.startswith((b"url.", b"include.", b"includeif.", b"http.", b"filter.")) for k in keys)
        or git("rev-parse", "--show-toplevel").strip() != os.fsencode(kit)
        or git("config", "--local", "--get-all", "remote.origin.url").strip()
        != b"https://github.com/codefusion-repo/project-os-v3.git"):
    raise SystemExit(2)
bound = git("show-ref", "--verify", "--hash", "refs/project-os/installed-v1").strip()
if not re.fullmatch(b"[0-9a-f]{40}", bound) or bound not in git(
        "rev-list", "--first-parent", "refs/project-os/integrated-main-v1").splitlines():
    raise SystemExit(2)
revision = bound.decode("ascii")
relative = "tools/provider_setup.py"
entry = git("ls-tree", "-z", revision, "--", relative)
if not entry.startswith((b"100644 blob ", b"100755 blob ")) or not entry.endswith(b"\\t" + relative.encode() + b"\\0"):
    raise SystemExit(2)
action = sys.argv[1:]
routes = {("status",): ("status",), ("disconnect",): ("disconnect",), ("stop",): ("service", "stop")}
if tuple(action) not in routes:
    raise SystemExit("Uso: project-os-v3 bridge-local status|disconnect|stop")
provider = types.ModuleType("provider_setup")
provider.__file__ = str(kit / relative)
exec(compile(git("show", revision + ":" + relative), provider.__file__, "exec"), provider.__dict__)
rc, result = provider.bridge_local(kit, Path.home() / ".project-os-bridge", *routes[tuple(action)])
print(json.dumps(result))
raise SystemExit(rc)
"""
    print('if [ "${1-}" = bridge-local ]; then')
    print('    shift')
    print('    exec /usr/bin/python3 -I -B -c ' + quote(recovery) + ' ' + quote(str(kit)) + ' "$@"')
    print('fi')
print('bound=$(' + git + ' show-ref --verify --hash refs/project-os/installed-v1)')
print(git + ' show "$bound:tools/select.py" | /usr/bin/cmp -s ' + selector + ' - || exit 2')
print('exec ' + python + ' -I -B ' + selector + ' "$@"')
PY_LAUNCHER
}
if [ "${1-}" = '--launcher-text' ]; then
    [ "$#" -eq 1 ] || exit 2
    launcher_text current
    exit
fi

if [ "${1-}" != '--project-os-internal' ]; then
    # Load the script before a fast-forward can replace this file on disk.
    exec /bin/sh -c "$(cat -- "$SOURCE")" project-os-install --project-os-internal "$SOURCE" "$@"
fi
SOURCE=$2
shift 2
EXTERNAL_GATE=
if [ "${1-}" = '--gate' ]; then
    [ "$#" -ge 3 ] || exit 1
    EXTERNAL_GATE=$2
    shift 2
fi
PREPARE_CURRENT=no
WRITER_FD=
if [ "${1-}" = '--prepare-current' ]; then
    PREPARE_CURRENT=yes
    shift
    [ "$#" -eq 2 ] || exit 1
    WRITER_FD=$2
    set -- "$1"
fi
REVIEWED=${1-}
MODE=${2-}
[ "$#" -le 2 ] || exit 1
printf '%s\n' "$REVIEWED" | grep -Eq '^[a-f0-9]{40}$' || { echo 'Se requiere el SHA integrado completo revisado.' >&2; exit 1; }
case "$MODE" in ''|terminal|chatgpt|both) ;; *) echo 'Modo inválido.' >&2; exit 1;; esac
ORIGIN=https://github.com/codefusion-repo/project-os-v3.git
INSTALL_REF=refs/project-os/installed-v1
MAIN_REF=refs/project-os/integrated-main-v1
PENDING=$KIT_DIR/.git/project-os-ui-pending
BIN_DIR=${PROJECT_OS_BIN_DIR:-"$HOME/.local/bin"}
case "$BIN_DIR" in /*) ;; *) printf '%s\n' 'La carpeta del launcher debe ser absoluta.' >&2; exit 1;; esac
git() {
    env -i PATH="$PATH" HOME="$HOME" LC_ALL=C GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
        GIT_NO_REPLACE_OBJECTS=1 GIT_TERMINAL_PROMPT=0 \
        git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c http.followRedirects=false \
        -c http.lowSpeedLimit=1 -c http.lowSpeedTime=30 "$@"
}
check_main() {
    [ "$(git -C "$HOME" ls-remote --exit-code "$ORIGIN" refs/heads/main)" = "$(printf '%s\trefs/heads/main' "$REVIEWED")" ] ||
        { echo 'main no se pudo confirmar o cambió; se conserva la instalación anterior.' >&2; exit 1; }
}
approve() {
    [ -n "$1" ] && [ -f "$1" ] && [ ! -L "$1" ] || {
        echo 'Se requiere el archivo bootstrap_gate.py revisado (--gate RUTA).' >&2; exit 1;
    }
    python3 -I -B "$1" "$REVIEWED" >/dev/null
}
verify_blob() {
    git -C "$1" show "$2:$3" | cmp -s "$4" - ||
        { echo 'El material de arranque difiere del SHA revisado.' >&2; exit 1; }
}
FIRST=no
STAGE=
TEMP_LAUNCHER=
TEMP_PENDING=
EMPTY_VENV=
trap 'if [ -n "$STAGE" ]; then rm -rf -- "$STAGE"; fi; if [ -n "$TEMP_LAUNCHER" ]; then rm -f -- "$TEMP_LAUNCHER"; fi; if [ -n "$TEMP_PENDING" ]; then rm -f -- "$TEMP_PENDING"; fi; if [ -n "$EMPTY_VENV" ]; then rm -rf -- "$EMPTY_VENV"; fi' EXIT
python3 -I -B - "$SOURCE" "$HOME" "$KIT_DIR" <<'PATHS'
import os, sys
from pathlib import Path
source, home, kit = map(Path, sys.argv[1:])
for path in (source, home, kit):
    if not path.is_absolute() or path.resolve() != path:
        raise SystemExit('Ruta de instalación o launcher con alias; se conserva.')
if any(os.path.lexists(parent / '.git') for parent in (home, *home.parents)):
    raise SystemExit('Instalación dentro de un proyecto Git; se conserva.')
info = home.stat()
if info.st_uid != os.getuid() or info.st_mode & 0o022:
    raise SystemExit('Home ajeno o inseguro; se conserva.')
PATHS
if [ ! -e "$KIT_DIR" ]; then
    [ "$PREPARE_CURRENT" = no ] || exit 1
    if [ -e "$HOME/.project-os-bridge" ] || [ -L "$HOME/.project-os-bridge" ]; then
        echo 'Ya existe una instancia privada sin distribución vinculada; se conserva.' >&2
        exit 1
    fi
    FIRST=yes
    check_main
    STAGE=$(mktemp -d "$HOME/.project-os-bootstrap.XXXXXXXX")
    git -C "$STAGE" -c init.templateDir= init --quiet --initial-branch=main
    git -C "$STAGE" remote add origin "$ORIGIN"
    git -C "$STAGE" fetch --no-tags --no-recurse-submodules "$ORIGIN" refs/heads/main
    [ "$(git -C "$STAGE" rev-parse --verify 'FETCH_HEAD^{commit}')" = "$REVIEWED" ] ||
        { echo 'main cambió respecto al SHA revisado.' >&2; exit 1; }
    verify_blob "$STAGE" "$REVIEWED" install.sh "$SOURCE"
    verify_blob "$STAGE" "$REVIEWED" tools/bootstrap_gate.py "$EXTERNAL_GATE"
    approve "$EXTERNAL_GATE"
    check_main
    git -C "$STAGE" reset --quiet --hard "$REVIEWED"
    git -C "$STAGE" update-ref "$INSTALL_REF" "$REVIEWED"
    git -C "$STAGE" update-ref "$MAIN_REF" "$REVIEWED"
fi
# Validate the private binding before reading helpers or touching the launcher.
CHECKOUT=$KIT_DIR
[ "$FIRST" = no ] || CHECKOUT=$STAGE
BOUND=$(git -C "$CHECKOUT" show-ref --verify --hash "$INSTALL_REF" 2>/dev/null || :)
python3 -I -B - "$CHECKOUT" "$BOUND" <<'BOUNDARY'
import os, re, stat, sys
from pathlib import Path
kit = Path(sys.argv[1])
for folder in (kit, kit / '.git'):
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit('Raíz ajena o insegura; se conserva.')
if not re.fullmatch(r'[a-f0-9]{40}', sys.argv[2]):
    raise SystemExit('Raíz sin recibo de instalación v1; se conserva.')
BOUNDARY
# Refuse symlinked or traversal paths and check hard-link / no-follow support.
python3 -I -B - "$CHECKOUT" "$BIN_DIR" <<'PY'
import os, pathlib, stat, tempfile, sys
for value in sys.argv[1:]:
    p = pathlib.Path(value)
    if '..' in p.parts:
        raise SystemExit('Ruta inválida.')
    current = pathlib.Path(p.anchor)
    for part in p.parts[1:]:
        current /= part
        if current.is_symlink():
            raise SystemExit('Ruta con enlace simbólico no permitida.')
if not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_DIRECTORY'):
    raise SystemExit('El filesystem no ofrece las capacidades requeridas.')
fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
try:
    current = pathlib.Path('/')
    for part in pathlib.Path(sys.argv[2]).parts[1:]:
        current /= part
        try:
            os.mkdir(part, 0o700, dir_fd=fd)
        except FileExistsError:
            pass
        child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        info = os.fstat(child)
        if info.st_mode & 0o022 and not (info.st_mode & stat.S_ISVTX and (info.st_uid == 0 or current == pathlib.Path('/tmp'))):
            os.close(child)
            raise SystemExit('Directorio de launcher inseguro; se conserva.')
        os.close(fd)
        fd = child
    if os.fstat(fd).st_uid != os.getuid():
        raise SystemExit('La carpeta del launcher no pertenece al usuario.')
finally:
    os.close(fd)
with tempfile.TemporaryDirectory(prefix='.project-os-check-', dir=sys.argv[1]) as d:
    a, b = pathlib.Path(d)/'a', pathlib.Path(d)/'b'
    a.write_text('check')
    os.link(a, b)
PY
LAUNCHER=$BIN_DIR/project-os-v3
KIT_ID=$(python3 -I -B -c 'import hashlib,os,sys; print(hashlib.sha256(os.fsencode(sys.argv[1])).hexdigest())' "$KIT_DIR")
LAUNCHER_TEXT=$(launcher_text current)
LAUNCHER_PREVIOUS=$(launcher_text legacy)
validate_launcher() {
    python3 -I -B - "$KIT_DIR" "$LAUNCHER" "$KIT_ID" "$1" "$LAUNCHER_TEXT" "$LAUNCHER_PREVIOUS" <<'PY'
import os, pathlib, shlex, stat, sys
kit, launcher, kit_id = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
gitdir = pathlib.Path(sys.argv[4]) / '.git'
if gitdir.is_symlink() or not gitdir.is_dir():
    raise SystemExit('La instalación central requiere un clon Git propio, sin enlaces.')
gitinfo = gitdir.stat()
if gitinfo.st_uid != os.getuid() or gitinfo.st_mode & 0o022:
    raise SystemExit('Directorio Git inseguro; se conserva.')
if any((gitdir / name).exists() for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'BISECT_LOG')):
    raise SystemExit('Hay una operación Git en curso; termínala antes de actualizar.')
if launcher.is_symlink():
    raise SystemExit('El launcher es un enlace; se conserva.')
if launcher.exists():
    info = launcher.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise SystemExit('Launcher inseguro o ajeno; se conserva.')
    prefix = '#!/bin/sh\n# project-os-v3 launcher\n# kit-id: ' + kit_id + '\nexec '
    suffix = ' ' + shlex.quote(str(kit / 'tools/select.py')) + ' "$@"\n'
    allowed = {prefix + shlex.quote(python) + flags + suffix
               for python in ('python3', str(kit / '.venv/bin/python')) for flags in ('', ' -I -B')}
    allowed.update((sys.argv[5] + '\n', sys.argv[6] + '\n'))
    if launcher.read_text(encoding='utf-8', errors='replace') not in allowed:
        raise SystemExit('Launcher ajeno o modificado; se conserva.')
PY
}
# Lock the Git directory before publishing a first installation. Its inode
# stays locked across the rename. Subsequent writers lock that same directory.
if [ "$PREPARE_CURRENT" = no ]; then
    exec 9<"$CHECKOUT/.git"
    flock -xn 9 || { echo 'Instalación ocupada; se conserva.' >&2; exit 1; }
    BOUND=$(git -C "$CHECKOUT" show-ref --verify --hash "$INSTALL_REF")
fi
validate_launcher "$CHECKOUT"
if [ "$FIRST" = yes ]; then
    printf 'initial %s %s\n' "$REVIEWED" "$LAUNCHER" > "$STAGE/.git/project-os-ui-pending"
    sync -f "$STAGE"
    mv -T -n -- "$STAGE" "$KIT_DIR"
    [ ! -d "$STAGE" ] || { echo 'La raíz de instalación está ocupada; se conserva.' >&2; exit 1; }
    STAGE=
    sync -f "$HOME"
fi
# Only the canonical main branch is an update source. Never merge local work.
[ "$(git -C "$KIT_DIR" rev-parse --show-toplevel)" = "$KIT_DIR" ] || exit 1
[ "$(git -C "$KIT_DIR" config --local --get-all remote.origin.url)" = "$ORIGIN" ] ||
    { echo 'Origen no esperado; se conserva la instalación.' >&2; exit 1; }
# Never use URL rewrites or includes from the distribution's local config.
if git -C "$KIT_DIR" config --local --name-only --get-regexp '^(url|include|includeif|http|filter)\.'; then
    echo 'Configuración Git inesperada; se conserva la instalación.' >&2; exit 1
fi
HEAD=$(git -C "$KIT_DIR" rev-parse --verify HEAD)
[ -z "$(git -C "$KIT_DIR" ls-files -v | sed -n '/^H /!p')" ] ||
    { echo 'Git oculta archivos rastreados; se conserva la instalación.' >&2; exit 1; }
CHANGES=$(git -C "$KIT_DIR" status --porcelain --untracked-files=normal) ||
    { echo 'No se pudo comprobar el checkout; se conserva.' >&2; exit 1; }
[ -z "$CHANGES" ] || { echo 'Hay cambios locales; se conserva la instalación.' >&2; exit 1; }
TARGET=$REVIEWED
if [ "$PREPARE_CURRENT" = yes ]; then
    # Internal UI preparation runs inside the verified Bridge writer.
    [ "$HEAD" = "$TARGET" ] || { echo 'HEAD no coincide con SHA revisado.' >&2; exit 1; }
    python3 -I -B - "$KIT_DIR" "$TARGET" "$WRITER_FD" <<'TRANSACTION'
import fcntl, json, os, re, stat, sys
from pathlib import Path
kit = Path(sys.argv[1])
source = kit / "local-bridge/.venv-install.guard/active.json"
lock = source.with_name("lock")
writer = int(sys.argv[3])
with os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as other:
    info = os.fstat(other.fileno())
    inherited = os.fstat(writer)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or info.st_mode & 0o077 or (info.st_dev, info.st_ino) != (inherited.st_dev, inherited.st_ino)):
        raise SystemExit('Lock del coordinador no verificado.')
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        raise SystemExit('Falta el lock del coordinador.')
with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
    info = os.fstat(stream.fileno())
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or info.st_mode & 0o077 or info.st_size > 16384):
        raise SystemExit('Transacción Bridge no verificada.')
    tx = json.load(stream)
if (tx["sha"] != sys.argv[2] or tx["path"] != str(kit / "local-bridge/.venv")
        or tx["phase"] != "writing" or tx["group"] != os.getpgrp() or tx["root"] is None
        or not re.fullmatch(r"[a-f0-9]{64}", tx["wheel"] or "")
        or tx["boot"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip()):
    raise SystemExit('Transacción Bridge no verificada.')
TRANSACTION
else
    [ "$(git -C "$KIT_DIR" symbolic-ref --quiet --short HEAD)" = main ] ||
        { echo 'La distribución requiere su rama main gestionada.' >&2; exit 1; }
    RESUMING=no
    if [ -e "$PENDING" ] || [ -L "$PENDING" ]; then
        python3 -I -B - "$PENDING" "$BOUND" "$HEAD" "$TARGET" "$LAUNCHER" "$SOURCE" "$KIT_DIR" <<'PENDING'
import os, stat, sys
from pathlib import Path
file, bound, head, target, launcher, source, kit = sys.argv[1:]
with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'r') as stream:
    info = os.fstat(stream.fileno())
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 8192):
        raise SystemExit('Intento de instalación sin verificar; se conserva.')
    record = stream.read()
initial = record == f'initial {target} {launcher}\n' and head == bound == target
previous, _, _ = record.partition(' ')
update = (record == f'{previous} {target} {launcher}\n'
          and head in {previous, target} and bound in {previous, target}
          and (head == target or bound == previous)
          and source == str(Path(kit) / 'install.sh'))
if not (initial or update):
    raise SystemExit('El reintento debe coincidir con el intento original; se conserva.')
PENDING
        RESUMING=yes
    elif [ "$HEAD" != "$BOUND" ] || [ "$SOURCE" != "$KIT_DIR/install.sh" ]; then
        echo 'Raíz ocupada o HEAD distinto del recibo; se conserva.' >&2
        exit 1
    fi
    if [ "$FIRST" = no ]; then
        if [ "$SOURCE" = "$KIT_DIR/install.sh" ]; then
            verify_blob "$KIT_DIR" "$HEAD" install.sh "$SOURCE"
            GATE=$KIT_DIR/tools/bootstrap_gate.py
            verify_blob "$KIT_DIR" "$HEAD" tools/bootstrap_gate.py "$GATE"
        else
            GATE=$EXTERNAL_GATE
            verify_blob "$KIT_DIR" "$TARGET" install.sh "$SOURCE"
            verify_blob "$KIT_DIR" "$TARGET" tools/bootstrap_gate.py "$GATE"
        fi
        if [ "$RESUMING" = yes ]; then
            [ "$(git -C "$KIT_DIR" show-ref --verify --hash "$MAIN_REF")" = "$TARGET" ] ||
                { echo 'Falta la evidencia integrada del intento; se conserva.' >&2; exit 1; }
        else
            check_main
            approve "$GATE"
            git -C "$KIT_DIR" fetch --no-tags --no-recurse-submodules "$ORIGIN" refs/heads/main ||
                { echo 'No se pudo consultar main; se conserva la instalación anterior.' >&2; exit 1; }
            [ "$(git -C "$KIT_DIR" rev-parse --verify 'FETCH_HEAD^{commit}')" = "$TARGET" ] ||
                { echo 'main cambió respecto al SHA revisado; se conserva la instalación anterior.' >&2; exit 1; }
        fi
    fi
    if [ -e "$KIT_DIR/local-bridge/.venv" ] || [ -L "$KIT_DIR/local-bridge/.venv" ] ||
       [ -e "$KIT_DIR/local-bridge/.venv-install.guard/active.json" ]; then
        echo 'Actualiza la instalación completa mediante mantenimiento Bridge autorizado.' >&2
        exit 1
    fi
fi
git -C "$KIT_DIR" rev-list --first-parent "$TARGET" | grep -Fxq "$HEAD" ||
    { echo 'main no avanza limpiamente; se conserva la instalación anterior.' >&2; exit 1; }
if [ "$PREPARE_CURRENT" = no ] && [ "$RESUMING" = no ]; then
    check_main
    git -C "$KIT_DIR" update-ref "$MAIN_REF" "$TARGET"
    TEMP_PENDING=$(mktemp "$KIT_DIR/.git/.project-os-ui.XXXXXXXX")
    printf '%s %s %s\n' "$BOUND" "$TARGET" "$LAUNCHER" > "$TEMP_PENDING"
    sync -f "$TEMP_PENDING"
    mv -T -- "$TEMP_PENDING" "$PENDING"
    TEMP_PENDING=
    sync -f "$KIT_DIR/.git"
fi
# The environment is created at its final path. Publish proof of ownership
# with the empty directory, so even a cut before venv finishes is retryable.
VENV=$KIT_DIR/.venv
PYTHON=$VENV/bin/python
READY=$VENV/.project-os-v3
BUILDING=$VENV/.project-os-v3-building
if [ ! -e "$VENV" ] && [ ! -L "$VENV" ]; then
    EMPTY_VENV=$(mktemp -d "$KIT_DIR/.git/.project-os-venv.XXXXXXXX")
    printf 'project-os-v3 UI venv at %s\n' "$VENV" > "$EMPTY_VENV/.project-os-v3-building"
    sync -f "$EMPTY_VENV"
    mv -T -n -- "$EMPTY_VENV" "$VENV"
    [ ! -d "$EMPTY_VENV" ] || exit 1
    EMPTY_VENV=
    sync -f "$KIT_DIR"
fi
venv_marker() {
    [ ! -L "$VENV" ] && [ -d "$VENV" ] && [ "$(stat -c '%u:%a' "$VENV")" = "$(id -u):700" ] &&
    [ ! -L "$1" ] && [ -f "$1" ] && [ "$(stat -c '%u:%a:%h' "$1")" = "$(id -u):600:1" ] &&
    printf '%s\n' "$2" | cmp -s - "$1"
}
ui_dependency() {
    "$PYTHON" -I -B -c 'import importlib.metadata as m; import prompt_toolkit; assert m.version("prompt_toolkit") == "3.0.53"'
}
if venv_marker "$READY" 'project-os-v3 isolated environment'; then
    [ -x "$PYTHON" ] && [ "$(readlink -f "$PYTHON")" = "$(readlink -f /usr/bin/python3)" ] &&
        ui_dependency >/dev/null 2>&1 ||
        { echo 'Entorno UI acreditado, pero incompatible; se conserva.' >&2; exit 1; }
    if venv_marker "$BUILDING" "project-os-v3 UI venv at $VENV"; then
        rm -f -- "$BUILDING"
        sync -f "$VENV"
    fi
elif venv_marker "$BUILDING" "project-os-v3 UI venv at $VENV"; then
    find "$VENV" -mindepth 1 -maxdepth 1 ! -name .project-os-v3-building -exec rm -rf -- {} +
    if python3 -I -B -m venv "$VENV" &&
       "$PYTHON" -I -B -m pip install 'prompt_toolkit==3.0.53' && ui_dependency; then
        temp_ready=$(mktemp "$VENV/.project-os-ready.XXXXXXXX")
        printf '%s\n' 'project-os-v3 isolated environment' > "$temp_ready"
        sync -f "$temp_ready"
        mv -T -- "$temp_ready" "$READY"
        rm -f -- "$BUILDING"
        sync -f "$VENV"
    else
        echo 'Falló la dependencia requerida. Reintenta el mismo SHA cuando esté disponible.' >&2
        exit 1
    fi
else
    echo 'Entorno UI sin acreditar; se conserva.' >&2
    exit 1
fi
TEMP_LAUNCHER=$(mktemp "$BIN_DIR/.project-os-v3.XXXXXXXX")
printf '%s\n' "$LAUNCHER_TEXT" > "$TEMP_LAUNCHER"
chmod 700 "$TEMP_LAUNCHER"
# Prepare both prerequisites before exposing the new selector to the old launcher.
if [ "$PREPARE_CURRENT" = yes ]; then
    git -C "$KIT_DIR" update-ref "$MAIN_REF" "$TARGET"
fi
if [ "$PREPARE_CURRENT" = no ] && ! git -C "$KIT_DIR" merge --ff-only --no-overwrite-ignore "$TARGET"; then
    rm -- "$TEMP_LAUNCHER"
    printf '%s\n' 'No se pudo actualizar; revisa el checkout central.' >&2
    exit 1
fi
[ "$(git -C "$KIT_DIR" rev-parse HEAD)" = "$TARGET" ] || { rm -- "$TEMP_LAUNCHER"; printf '%s\n' 'No se pudo verificar la versión instalada.' >&2; exit 1; }
validate_launcher "$KIT_DIR"
if [ ! -e "$LAUNCHER" ]; then
    mv -nT -- "$TEMP_LAUNCHER" "$LAUNCHER"
    [ ! -e "$TEMP_LAUNCHER" ] || { echo 'La ruta del launcher se ocupó; se conserva.' >&2; exit 1; }
    sync -f "$BIN_DIR"
elif cmp -s "$TEMP_LAUNCHER" "$LAUNCHER" && [ "$(stat -c %a "$LAUNCHER")" = 700 ]; then
    rm -- "$TEMP_LAUNCHER"
else
    mv -fT -- "$TEMP_LAUNCHER" "$LAUNCHER"
    sync -f "$BIN_DIR"
fi
# The launcher must be durable before the managed ref is published.
sync -f "$BIN_DIR"
if [ "$BOUND" != "$TARGET" ]; then
    git -C "$KIT_DIR" update-ref "$INSTALL_REF" "$TARGET" "$BOUND"
fi
printf '%s\n' "Launcher instalado: $LAUNCHER"
if [ "$PREPARE_CURRENT" = no ]; then
    python3 -I -B - "$HOME" "$KIT_DIR" "$BIN_DIR" <<'PY'
import os, shlex, stat, sys
from pathlib import Path

home, kit, bin_dir = sys.argv[1:]
home = Path(home)
script = shlex.quote(kit + '/tools/native-path.sh')
begin = b'# Project OS v3 managed tool PATH\n'
hook = begin + (
    f'case "$-" in *i*) if [ -n "${{BASH_VERSION:-}}" ] && [ -r {script} ]; then\n'
    f'    . {script} {shlex.quote(kit)} {shlex.quote(bin_dir)}\n'
    'fi ;; esac\n'
).encode()
profiles = [home / name for name in ('.bash_profile', '.bash_login', '.profile')]
for path in (home / '.bashrc', next((p for p in profiles if os.path.lexists(p)), profiles[-1])):
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, 'r+b') as profile:
            import fcntl
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_mode & 0o022 or info.st_size > 1024 * 1024):
                raise PermissionError()
            fcntl.flock(fd, fcntl.LOCK_EX)
            content = profile.read(1024 * 1024 + 1)
            if len(content) > 1024 * 1024 or (begin in content and hook not in content):
                raise ValueError()
            if hook not in content:
                profile.write(b'\n' + hook)
    except (OSError, ValueError):
        print(f'Se conserva {path.name}. Revisa la activación Bash del PATH gestionado.', file=sys.stderr)
PY
    rm -f -- "$PENDING"
    sync -f "$KIT_DIR/.git"
fi
if [ -n "$MODE" ]; then
    "$PYTHON" -I -B "$KIT_DIR/tools/select.py" --providers "$MODE"
fi

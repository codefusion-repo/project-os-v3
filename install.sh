#!/bin/sh
# Bootstraps the private distribution and configures the installation user's Bash PATH.
set -eu
umask 077
case "$(uname -s)" in Linux) ;; *) printf '%s\n' 'Se requiere Linux o WSL.' >&2; exit 1;; esac
command -v git >/dev/null 2>&1 || { printf '%s\n' 'Falta Git.' >&2; exit 1; }
# Offer only missing Ubuntu prerequisites in an interactive first installation.
# Maintenance and noninteractive execution never request sudo.
if ! command -v python3 >/dev/null 2>&1 || ! python3 -I -c 'import venv, ensurepip' >/dev/null 2>&1; then
    if [ "${1-}" != '--project-os-internal' ] && [ "${1-}" != '--prepare-current' ] &&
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
if [ "${1-}" != '--project-os-internal' ]; then
    # Load the script before a fast-forward can replace this file on disk.
    exec /bin/sh -c "$(cat -- "$SOURCE")" project-os-install --project-os-internal "$SOURCE" "$@"
fi
SOURCE=$2
shift 2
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
    python3 -I -B - "$1" "$REVIEWED" <<'GATE'
import runpy, sys
tool = runpy.run_path(sys.argv[1])
try:
    tool['approved_bootstrap'](sys.argv[2])
except tool['ProjectError'] as exc:
    raise SystemExit(str(exc))
GATE
}
FIRST=no
STAGE=
TEMP_LAUNCHER=
trap 'if [ -n "$STAGE" ]; then rm -rf -- "$STAGE"; fi; if [ -n "$TEMP_LAUNCHER" ]; then rm -f -- "$TEMP_LAUNCHER"; fi' EXIT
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
    git -C "$STAGE" show "$REVIEWED:install.sh" > "$STAGE/.git/bootstrap.sh"
    cmp -s "$SOURCE" "$STAGE/.git/bootstrap.sh" ||
        { echo 'El bootstrap debe proceder del SHA integrado revisado.' >&2; exit 1; }
    git -C "$STAGE" show "$REVIEWED:tools/project_local.py" > "$STAGE/.git/bootstrap.py"
    approve "$STAGE/.git/bootstrap.py"
    check_main
    git -C "$STAGE" reset --quiet --hard "$REVIEWED"
    git -C "$STAGE" update-ref "$INSTALL_REF" "$REVIEWED"
    rm -- "$STAGE/.git/bootstrap.sh" "$STAGE/.git/bootstrap.py"
elif [ "$SOURCE" != "$KIT_DIR/install.sh" ]; then
    echo 'Raíz ocupada. Usa Actualización desde la instalación gestionada; se conserva el destino.' >&2
    exit 1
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
python3 -I -B - "$KIT_DIR" "$LAUNCHER" "$KIT_ID" "$CHECKOUT" <<'PY'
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
    if launcher.read_text(encoding='utf-8', errors='replace') not in allowed:
        raise SystemExit('Launcher ajeno o modificado; se conserva.')
PY
if [ "$FIRST" = yes ]; then
    mv -T -n -- "$STAGE" "$KIT_DIR"
    [ ! -d "$STAGE" ] || { echo 'La raíz de instalación está ocupada; se conserva.' >&2; exit 1; }
    STAGE=
fi
# Serialize UI changes and first Bridge installation on the private Git directory.
if [ "$PREPARE_CURRENT" = no ]; then
    exec 9<"$KIT_DIR/.git"
    flock -xn 9 || { echo 'Instalación ocupada; se conserva.' >&2; exit 1; }
    BOUND=$(git -C "$KIT_DIR" show-ref --verify --hash "$INSTALL_REF")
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
    [ "$HEAD" = "$BOUND" ] && [ "$(git -C "$KIT_DIR" symbolic-ref --quiet --short HEAD)" = main ] ||
        { echo 'HEAD o rama difieren del recibo; se conserva la instalación.' >&2; exit 1; }
    if [ "$FIRST" = no ]; then
        # This helper comes from the clean, previously installed revision.
        approve "$KIT_DIR/tools/project_local.py"
        git -C "$KIT_DIR" fetch --no-tags --no-recurse-submodules "$ORIGIN" refs/heads/main ||
            { echo 'No se pudo consultar main; se conserva la instalación anterior.' >&2; exit 1; }
        [ "$(git -C "$KIT_DIR" rev-parse --verify 'FETCH_HEAD^{commit}')" = "$TARGET" ] ||
            { echo 'main cambió respecto al SHA revisado; se conserva la instalación anterior.' >&2; exit 1; }
    fi
    if [ -e "$KIT_DIR/local-bridge/.venv" ] || [ -L "$KIT_DIR/local-bridge/.venv" ] ||
       [ -e "$KIT_DIR/local-bridge/.venv-install.guard/active.json" ]; then
        echo 'Actualiza la instalación completa mediante mantenimiento Bridge autorizado.' >&2
        exit 1
    fi
fi
git -C "$KIT_DIR" merge-base --is-ancestor HEAD "$TARGET" ||
    { echo 'main no avanza limpiamente; se conserva la instalación anterior.' >&2; exit 1; }
# Prepare the required UI runtime before advancing the checkout. A dependency
# failure must leave a previously working launcher and revision intact.
PYTHON=$KIT_DIR/.venv/bin/python
if [ -L "$KIT_DIR/.venv" ]; then
    printf '%s\n' 'El entorno .venv es un enlace; se conserva. Repara la instalación.' >&2; exit 1
elif [ -e "$KIT_DIR/.venv" ]; then
    if [ ! -f "$KIT_DIR/.venv/.project-os-v3" ] || [ -L "$KIT_DIR/.venv/.project-os-v3" ] || [ "$(cat "$KIT_DIR/.venv/.project-os-v3")" != 'project-os-v3 isolated environment' ] || [ ! -x "$PYTHON" ] || ! "$PYTHON" -I -c 'import importlib.metadata as m; import prompt_toolkit; assert m.version("prompt_toolkit") == "3.0.53"' >/dev/null 2>&1; then
        printf '%s\n' 'Entorno existente incompleto o incompatible; se conserva. Repara la instalación.' >&2; exit 1
    fi
else
    python3 -I -c 'import venv, ensurepip' >/dev/null 2>&1 || { printf '%s\\n' 'Falta soporte venv; instala python3-venv desde los paquetes oficiales de Ubuntu.' >&2; exit 1; }
    # A venv embeds its creation path in its entry points.
    if python3 -I -B -m venv "$KIT_DIR/.venv" &&
       "$PYTHON" -I -B -m pip install 'prompt_toolkit==3.0.53' &&
       "$PYTHON" -I -B -c 'import importlib.metadata as m; import prompt_toolkit; assert m.version("prompt_toolkit") == "3.0.53"'; then
        printf '%s\n' 'project-os-v3 isolated environment' > "$KIT_DIR/.venv/.project-os-v3"
    else
        printf '%s\n' 'Falló la dependencia requerida; entorno parcial conservado para diagnóstico.' >&2; exit 1
    fi
fi
TEMP_LAUNCHER=$(mktemp "$BIN_DIR/.project-os-v3.XXXXXXXX")
python3 -I -B - "$TEMP_LAUNCHER" "$PYTHON" "$KIT_DIR/tools/select.py" "$KIT_ID" <<'PY'
import shlex, sys
with open(sys.argv[1], 'w', encoding='utf-8') as f:
    f.write('#!/bin/sh\n# project-os-v3 launcher\n# kit-id: ' + sys.argv[4] + '\nexec ' + shlex.quote(sys.argv[2]) + ' -I -B ' + shlex.quote(sys.argv[3]) + ' "$@"\n')
PY
chmod 700 "$TEMP_LAUNCHER"
# Prepare both prerequisites before exposing the new selector to the old launcher.
if [ "$PREPARE_CURRENT" = no ]; then check_main; fi
if [ "$PREPARE_CURRENT" = no ] && ! git -C "$KIT_DIR" merge --ff-only --no-overwrite-ignore "$TARGET"; then
    rm -- "$TEMP_LAUNCHER"
    printf '%s\n' 'No se pudo actualizar; revisa el checkout central.' >&2
    exit 1
fi
[ "$(git -C "$KIT_DIR" rev-parse HEAD)" = "$TARGET" ] || { rm -- "$TEMP_LAUNCHER"; printf '%s\n' 'No se pudo verificar la versión instalada.' >&2; exit 1; }
git -C "$KIT_DIR" update-ref "$INSTALL_REF" "$TARGET" "$BOUND"
if [ -f "$LAUNCHER" ] && cmp -s "$TEMP_LAUNCHER" "$LAUNCHER" && [ "$(stat -c %a "$LAUNCHER")" = 700 ]; then
    rm -- "$TEMP_LAUNCHER"
else
    mv -f -- "$TEMP_LAUNCHER" "$LAUNCHER"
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
fi
if [ -n "$MODE" ]; then
    "$PYTHON" -I -B "$KIT_DIR/tools/select.py" --providers "$MODE"
fi

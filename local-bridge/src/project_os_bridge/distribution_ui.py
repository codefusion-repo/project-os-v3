"""Publish the UI environment and launcher within the distribution's existing lock."""
import fcntl
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile

if __package__:
    from . import distribution as policy

LOCK = "tools/requirements-ui.lock"
READY = b"project-os-v3 isolated environment\n"
MARKER = ".project-os-v3"
BUILDING = ".project-os-v3-building"


def launcher_directory(path, *, create=False):
    for parent in reversed(path.parents):
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or
                (info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
            raise PermissionError("Directorio de launcher inseguro.")
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    policy.private_dir(path, mask=0o022)


def check_launcher(kit, launcher, bound, alternate=None, *, missing=False):
    # A historical installer can call this target UI with its own policy.
    other = "project-os" if launcher.name == "project-os-v3" else "project-os-v3"
    if policy.present(launcher.with_name(other)):
        raise policy.ProjectError("Conflicto de comandos. Se conservan ambos archivos.")
    try:
        launcher_directory(launcher.parent)
        actual = policy.private_file(launcher, 65536, mode=0o700)
    except FileNotFoundError:
        if missing:
            return None
        raise
    if actual != policy.blob(kit, bound, policy.LAUNCHER) and (
            not alternate or actual != policy.blob(kit, alternate, policy.LAUNCHER)):
        raise policy.ProjectError("Launcher ajeno o alterado. Se conserva.")
    return actual


def publish(kit, target, launcher, bound, *, missing=False):
    # A retry may see the complete candidate launcher before the installed ref.
    actual = check_launcher(kit, launcher, bound, target, missing=missing)
    candidate = policy.blob(kit, target, policy.LAUNCHER)
    if actual != candidate:
        for directory in (launcher.parent.parent, launcher.parent):
            launcher_directory(directory, create=True)
        policy.atomic_file(launcher, candidate, mode=0o700, replace=actual is not None)


def ready(venv):
    policy.private_dir(venv)
    try:
        return policy.private_file(venv / MARKER, len(READY), mode=0o600) == READY
    except FileNotFoundError:
        return False


def python_at(venv):
    python = venv / "bin/python"
    policy.private_file(venv / "pyvenv.cfg", 8192)
    policy.private_dir(venv / "bin")
    if not os.access(python, os.X_OK) or python.resolve(strict=True) != Path(policy.HOST).resolve(strict=True):
        raise policy.ProjectError("Intérprete UI incompatible.")
    return python


def lock_key(lock):
    return hashlib.sha256(lock).hexdigest()


def environment(kit, revision):
    base = kit / ".venv"
    env = base / lock_key(policy.blob(kit, revision, LOCK))
    if not ready(base) or not policy.present(env) or not ready(env):
        raise policy.ProjectError("Falta el entorno UI acreditado para este lock.")
    return python_at(env)


def verify_import(python):
    subprocess.run([python, "-I", "-B", "-c", "import prompt_toolkit"], check=True,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(python.parent.parent)},
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


def prepare(kit, target, *, previous=None, lock_fd, confirm_repair=None):
    base = kit / ".venv"
    lock = policy.blob(kit, target, LOCK)
    key = lock_key(lock)
    env = base / key
    previous_key = lock_key(policy.blob(kit, previous, LOCK)) if previous else None
    if not os.path.lexists(base):
        if previous:
            raise policy.ProjectError("Falta el entorno UI anterior.")
        base.mkdir(mode=0o700)
        policy.sync_dir(kit)
    policy.private_dir(base)
    published = policy.present(base / MARKER)
    if published and not ready(base):
        raise policy.ProjectError("Entorno UI sin acreditar.")
    if previous_key == key and (not published or not policy.present(env)):
        raise policy.ProjectError("Falta el entorno UI acreditado para este lock.")
    if previous and previous_key != key:
        # The update consent covers preparation of both locks. Repair the
        # installed environment with its own verified code before building the next.
        installed_ui = policy.load_blob(kit, previous, policy.UI)
        installed_ui.prepare(kit, previous, previous=previous, lock_fd=lock_fd)
    elif not published and any(entry.name != key for entry in base.iterdir()):
        raise policy.ProjectError("Entorno UI ajeno; se conserva.")
    if not os.path.lexists(env):
        with tempfile.TemporaryDirectory(prefix=".project-os-venv.", dir=kit / ".git") as temporary:
            stage = Path(temporary)
            policy.atomic_file(stage / BUILDING, (key + "\n").encode())
            policy.publish_new(stage, env)
            policy.sync_dir(base)
    policy.private_dir(env)
    marker = env / MARKER
    marked = policy.present(marker)
    build = True
    if marked:
        if not ready(env):
            raise policy.ProjectError("Entorno UI incompleto.")
        try:
            verify_import(python_at(env))
        except subprocess.CalledProcessError:
            pass
        else:
            build = False
    if build:
        if policy.private_file(env / BUILDING, 65, mode=0o600) != (key + "\n").encode():
            raise policy.ProjectError("Entorno UI ajeno; se conserva.")
        if confirm_repair is not None and not confirm_repair(
                "Reparar entorno UI", ["Reinstalar las dependencias del lock instalado."]):
            return None
        if marked:
            marker.unlink()
            policy.sync_dir(env)
        for entry in env.iterdir():
            if entry.name != BUILDING:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
        subprocess.run([policy.HOST, "-I", "-B", "-m", "venv", str(env)],
                       check=True, env={"PATH": "/usr/bin:/bin", "HOME": str(env)}, umask=0o077, timeout=120, pass_fds=(lock_fd,))
        python = python_at(env)
        pip_env = {"PATH": "/usr/bin:/bin", "HOME": str(env), "PIP_CONFIG_FILE": os.devnull}
        pip = [str(python), "-I", "-B", "-m", "pip", "--isolated", "--no-input",
               "--disable-pip-version-check", "--no-cache-dir"]
        subprocess.run([*pip, "install", "--index-url", "https://pypi.org/simple",
                        "--only-binary=:all:", "--require-hashes", "-r", "/dev/stdin"],
                       input=lock, check=True, env=pip_env, timeout=180, pass_fds=(lock_fd,))
        subprocess.run([*pip, "check"], check=True, env=pip_env, timeout=30)
        verify_import(python)
        policy.atomic_file(marker, READY)
    if not published:
        policy.atomic_file(base / MARKER, READY)
    return build


def configure_bash(kit, bin_dir):
    home = Path.home()
    script = shlex.quote(str(kit / "tools/native-path.sh"))
    begin = b"# Project OS v3 managed tool PATH\n"
    hook = begin + (
        f'case "$-" in *i*) if [ -n "${{BASH_VERSION:-}}" ] && [ -r {script} ]; then\n'
        f'    . {script} {shlex.quote(str(kit))} {shlex.quote(str(bin_dir))}\n'
        'fi ;; esac\n'
    ).encode()
    profiles = [home / name for name in (".bash_profile", ".bash_login", ".profile")]
    for path in (home / ".bashrc", next((p for p in profiles if os.path.lexists(p)), profiles[-1])):
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "r+b") as profile:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_nlink != 1 or info.st_mode & 0o022 or info.st_size > 1024 * 1024):
                    raise PermissionError()
                fcntl.flock(fd, fcntl.LOCK_EX)
                content = profile.read(1024 * 1024 + 1)
                if len(content) > 1024 * 1024 or (begin in content and hook not in content):
                    raise ValueError()
                if hook not in content:
                    profile.write(b"\n" + hook)
        except (OSError, ValueError):
            print(f"Se conserva {path.name}. Revisa la activación Bash del PATH gestionado.")

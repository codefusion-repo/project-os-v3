"""Operator-controlled setup helpers; never execute workflows or enable services."""
import hashlib
import json
import os
import platform
import re
import selectors
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
import zipfile
from pathlib import Path
from contextlib import contextmanager

MODES = ("terminal", "chatgpt", "both")
ORIGIN = "https://github.com/codefusion-repo/project-os-v3.git"


def native_environment(args):
    if Path(args[0]).name != "gh":
        return None
    # Native gh configuration, not inherited token overrides or debug output.
    return {key: value for key, value in os.environ.items() if key not in {
        "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
        "GH_HOST", "GH_DEBUG", "GH_PROMPT_DISABLED"}}


@contextmanager
def codex_environment(saved_home=None):
    """Reuse the existing selected native home if the operator did not override it."""
    added = bool(saved_home and not os.environ.get("CODEX_HOME"))
    previous = os.environ.get("CODEX_HOME")
    if added:
        os.environ["CODEX_HOME"] = saved_home
    try:
        yield
    finally:
        if added:
            if previous is None:
                os.environ.pop("CODEX_HOME", None)
            else:
                os.environ["CODEX_HOME"] = previous


def probe(args, timeout=10, *, cwd=None):
    """Return exit status and bounded-use output; never print raw tool output."""
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=timeout, check=False, cwd=cwd, env=native_environment(args))
        return result.returncode, result.stdout
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return 1, ""


def approved(question, ask):
    return ask(question + " [s/N]: ").strip().lower() == "s"


def reviewed_checkout(root, sha, run=probe):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    prefix = ["git", "-C", str(root)]
    for command, expected in (
        (["rev-parse", "--show-toplevel"], str(root)),
        (["rev-parse", "HEAD"], sha),
        (["config", "--local", "--get", "remote.origin.url"], ORIGIN),
        (["status", "--porcelain", "--untracked-files=normal"], ""),
    ):
        code, output = run(prefix + command)
        if code or output.strip() != expected:
            return False
    return True


def execute(args, *, cwd=None):
    # Interactive local process: no shell, no capture or persistence of credentials.
    return subprocess.run(args, check=False, cwd=cwd, env=native_environment(args)).returncode


def drive_import_directory(home=None):
    """Create the dedicated directory through owner-checked directory descriptors."""
    home = Path.home() if home is None else Path(home)
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise PermissionError("DRIVE_IMPORT_HOME_UNSAFE")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    uid = os.getuid()
    descriptors = [os.open(home.anchor, flags)]
    parts = (*home.parts[1:], ".config", "project-os", "drive")
    try:
        for index, part in enumerate(parts):
            parent = descriptors[-1]
            if index >= len(home.parts) - 1:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=parent)
                except FileExistsError:
                    pass
            fd = os.open(part, flags, dir_fd=parent)
            descriptors.append(fd)
            info = os.fstat(fd)
            owned = index >= len(home.parts) - 2
            sticky = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            if ((owned and info.st_uid != uid)
                    or (not owned and info.st_uid not in (0, uid))
                    or (info.st_mode & 0o022 and (owned or not sticky))):
                raise PermissionError("DRIVE_IMPORT_DIRECTORY_UNSAFE")
            try:
                os.stat(".git", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise PermissionError("DRIVE_IMPORT_DIRECTORY_UNSAFE")
        # Ensure the pathname still identifies the opened directory chain.
        for index, part in enumerate(parts):
            current = os.stat(part, dir_fd=descriptors[index], follow_symlinks=False)
            opened = os.fstat(descriptors[index + 1])
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise PermissionError("DRIVE_IMPORT_DIRECTORY_CHANGED")
        os.fchmod(descriptors[-1], 0o700)
    finally:
        for fd in reversed(descriptors):
            os.close(fd)
    return home / ".config/project-os/drive"


def drive_import_candidates(directory):
    return sorted(path for path in directory.iterdir() if path.suffix.casefold() == ".json")


def private_setup(root, sha, run, out, ask, launch):
    """Delegate private configuration to the installed, reviewed Bridge."""
    if not approved("¿Inicializar una instancia privada nueva de WorkOS?", ask):
        return 0
    value = ask("Ruta absoluta nueva fuera de Git (vacío cancela): ").strip()
    if not value:
        return 0
    instance = Path(value)
    if not instance.is_absolute() or os.path.lexists(instance):
        out("BLOCKED: instancia existente o ruta no absoluta; se conserva.")
        return 1
    python = root / "local-bridge/.venv/bin/python"
    if not reviewed_checkout(root, sha, run) or not python.is_file():
        out("BLOCKED: instalación revisada no verificable.")
        return 1
    command = [str(python), "-I", "-m", "project_os_bridge.setup_instance", "--root", str(instance)]
    if launch(command):
        out("BLOCKED: inicialización fallida; conserva el estado parcial.")
        return 1
    if approved("¿Preparar HTTPS y túnel privado sin iniciar servicios ni activar acceso?", ask):
        if not reviewed_checkout(root, sha, run):
            out("BLOCKED: checkout cambió.")
            return 1
        if launch(command + ["--prepare-service"]):
            out("BLOCKED: preparación fallida; conserva la instancia.")
            return 1
    out("Verifica el conector OAuth desde ChatGPT mediante health; no equivale a activar acceso.")
    return 0



def enroll_project(root, project, local, *, interactive, out=print, ask=input,
                   launch=execute, run=probe):
    """Reuse the existing project-local preference writer and installed setup."""
    if not interactive:
        out("Sin TTY: no se modifica la configuración ni se conceden grants.")
        return 1
    try:
        project = local.path(project)
        if project == root or local.git_root(project) != project:
            out("Selecciona el checkout Git del proyecto, separado de la instalación central.")
            return 1
        if local.private_tracked(project / ".project-os"):
            out("BLOCKED: configuración privada rastreada.")
            return 1
        config = local.read_config(project)
        if config is None or config["version"] != 2:
            out("Configura/adopta primero el proyecto mediante el selector existente.")
            return 1
        instance = local.path(ask("Instancia Bridge existente [~/.project-os-bridge]: ").strip()
                              or "~/.project-os-bridge")
        python = root / "local-bridge/.venv/bin/python"
        if not python.is_file() or not instance.is_dir():
            out("BLOCKED: falta la instalación o instancia existente; no se reinstalará.")
            return 1
        receipt = python.parent.parent / ".project-os-bridge-install.json"
        try:
            if receipt.is_symlink() or receipt.stat().st_size > 1024:
                raise ValueError("Invalid receipt")
            installed = json.loads(receipt.read_text(encoding="utf-8"))
            sha = installed["sha"]
            if (not isinstance(installed["wheel_sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", installed["wheel_sha256"])
                    or not reviewed_checkout(root, sha, run)):
                raise ValueError("Unverified installation")
        except (OSError, ValueError, KeyError, TypeError):
            out("BLOCKED: instalación revisada no verificable; no se modificó el proyecto.")
            return 1
        command = [str(python), "-I", "-m", "project_os_bridge.setup_instance", "--root", str(instance)]
        binding = config.get("github_context")
        if binding is None:
            for index, repository in enumerate(config["repositories"], 1):
                out(f"{index}. {repository}")
            choice = ask("Repositorio autorizado (número, vacío cancela): ").strip()
            if not choice:
                return 0
            if not choice.isascii() or not choice.isdecimal() or not 1 <= int(choice) <= len(config["repositories"]):
                out("Selección inválida.")
                return 1
            repository = config["repositories"][int(choice) - 1]
            default = repository.rsplit("/", 1)[-1]
            alias = ask(f"Identificador MCP [{default}]: ").strip() or default
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", alias):
                out("Identificador inválido.")
                return 1
            if not approved("¿Verificar la credencial dedicada existente para " + repository + "?", ask):
                return 0
            rc, output = run(command + ["--github-repository", repository], timeout=25)
            value = output.strip()
            if rc or not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > 2**63 - 1:
                out("BLOCKED: la credencial dedicada no acredita ese repositorio.")
                return 1
            binding = {"project": alias, "repository": repository, "repository_id": int(value)}
        if not approved("¿Preparar lectura MCP de " + binding["repository"]
                        + " como " + binding["project"]
                        + ", con credencial dedicada read-only y controles aplicables satisfechos?", ask):
            return 0
        if config.get("github_context") != binding:
            updated = {**config, "github_context": binding}
            out(local.save_config(project, updated, expected=config))
        rc = launch(command + ["--github-project", str(project / ".project-os/config.json")])
        if rc:
            out("Grant no confirmado; se conserva la preferencia local. No se modifican credenciales ni se reinicia.")
            return 1
        out("Usa el identificador del proyecto en las herramientas MCP. No se amplió el token ni se activaron marcadores.")
        return 0
    except (OSError, ValueError, EOFError, KeyboardInterrupt):
        out("Configuración interrumpida o bloqueada; conserva el estado y revisa antes de reintentar.")
        return 1


def guide(mode, root, run=probe, out=print, ask=input, interactive=False, launch=execute, project=None, local=None):
    if mode not in MODES:
        raise ValueError("Modo inválido")
    root = Path(root).resolve()
    out("Project OS — configuración de proveedores de la instalación")
    if project is not None:
        if mode == "terminal" or local is None:
            return 1
        return enroll_project(root, project, local, interactive=interactive,
                              out=out, ask=ask, launch=launch, run=run)
    out("Los proveedores se configuran una vez por instalación. Para autorizar acceso a un repositorio concreto: --providers chatgpt --project RUTA")
    out("Reutiliza configuración válida; descubre requisitos nativos y conserva datos reutilizables durante el enrolamiento. No solicites datos recuperables ni dupliques permisos del proveedor.")
    out("Python: " + ("AVAILABLE" if sys.version_info >= (3, 9) else "BLOCKED"))
    for name in ("git", "gh", "python3"):
        rc, _ = run([name, "--version"])
        out(name + ": " + ("AVAILABLE" if rc == 0 else "UNAVAILABLE_OR_FAILED"))
    out("GitHub: verifica identidad y alcance autorizado; no compartas tokens.")
    out("Consulta README.md y docs/PRODUCT.md para instalación y adopción.")
    if mode in ("terminal", "both"):
        out("Terminal: utiliza un agente autorizado en el checkout; el selector no ejecuta workflows.")
    if mode in ("chatgpt", "both"):
        out("ChatGPT: conecta GitHub Connector y comprueba lectura del repositorio autorizado.")
        out("Local Bridge es opcional; GitHub Connector funciona independientemente.")
        for name in ("codex", "adb", "tunnel-client", "systemctl"):
            rc, _ = run([name, "--version"])
            out(name + ": " + ("AVAILABLE" if rc == 0 else "UNAVAILABLE_OR_FAILED"))
        out("Local Bridge: sigue local-bridge/README.md para instalación por SHA y preflight.")
        out("WorkOS y túnel: sigue local-bridge/WORKOS.md; consentimiento OAuth externo y privado.")
        out("HTTPS: usa --bridge-setup únicamente con instancia privada existente e instalación revisada.")
        out("Verifica health autenticado y evidencia descartable según local-bridge/WSL-VALIDATION.md.")
        out("ADB y Codex: disponibilidad del binario no acredita autenticación, dispositivos ni autorización de ejecución.")
    out("AVAILABLE indica comando exitoso; versiones exactas, autenticación y aislamiento no verificados.")
    if not interactive:
        out("Sin TTY: no se solicitaron credenciales ni se iniciaron instalaciones.")
        return 0
    try:
        if approved("¿Comprobar autenticación GitHub CLI (consulta a github.com)?", ask):
            rc, _ = run(["gh", "auth", "status", "--hostname", "github.com"])
            out("GitHub CLI auth: " + ("PASS" if rc == 0 else "BLOCKED; usa gh auth login --hostname github.com en tu terminal"))
            out("No acredita permisos sobre un repo ni conexión GitHub Connector.")
        if mode == "terminal":
            return 0
        if not approved("¿Configurar Local Bridge opcional?", ask):
            return 0
        sha = ask("SHA completo revisado por el PM (vacío cancela): ").strip()
        if not sha:
            out("Cancelado.")
            return 0
        if not reviewed_checkout(root, sha, run):
            out("BLOCKED: SHA, origen o checkout limpio no verificados.")
            return 1
        rc, _ = run(["python3", "-I", "-c",
                     "import sys,platform; sys.exit(not (sys.version_info[:2]==(3,12) and sys.platform=='linux' and platform.machine()=='x86_64'))"])
        if rc or os.getuid() == 0:
            out("BLOCKED: Bridge requiere Python 3.12, Linux x86_64 y usuario no root.")
            return 1
        venv = root / "local-bridge/.venv"
        if os.path.lexists(venv):
            out("Entorno Bridge existente o parcial preservado. No se ejecutará ni sobrescribirá; usa el runbook para verificarlo.")
            return 1
        if not approved("¿Ejecutar instalador Bridge revisado? Descarga paquetes con locks y crea el entorno privado, sin iniciar servicios", ask):
            out("Cancelado.")
            return 0
        if not reviewed_checkout(root, sha, run) or os.path.lexists(venv):
            out("BLOCKED: estado cambió; no se instala.")
            return 1
        rc = launch(["bash", str(root / "local-bridge/scripts/install.sh"), sha])
        if rc:
            out("BLOCKED: instalación parcial posible; conserva el entorno y sigue WSL-VALIDATION.md. No reintentar automáticamente.")
            return 1
        out("Instalador Bridge completado. No se activó acceso.")
        if approved("¿Ejecutar preflight existente? Puede iniciar el servidor local ADB; no autoriza dispositivos", ask):
            if launch(["bash", str(root / "local-bridge/scripts/preflight.sh")]):
                out("BLOCKED: preflight falló.")
                return 1
        out("Configura WorkOS y el túnel mediante WORKOS.md; no copies secretos al chat.")
        return private_setup(root, sha, run, out, ask, launch)
    except (EOFError, KeyboardInterrupt):
        out("Interrumpido: revisa el estado antes de reintentar; no se realiza rollback destructivo.")
        return 1
    except OSError:
        out("BLOCKED: no se pudo iniciar la acción; conserva el estado.")
        return 1


# Catalog entries describe the native tool. The same flow drives detection,
# selected setup, verification and repair; none of these steps needs a project.
NATIVE = {
    "Git": {"tool": "git", "verify": ("git", "var", "GIT_AUTHOR_IDENT"),
            "install": ("sudo", "apt-get", "install", "git")},
    "GitHub CLI": {"tool": "gh", "verify": ("gh", "auth", "status", "--hostname", "github.com"),
                   "login": ("gh", "auth", "login", "--hostname", "github.com", "--web", "--git-protocol", "https"),
                   "logout": ("gh", "auth", "logout", "--hostname", "github.com"),
                   "install": ("sudo", "apt-get", "install", "gh")},
    "Codex": {"tool": "codex", "verify": ("codex", "login", "status"),
              "login": ("codex", "login"), "logout": ("codex", "logout"), "package": "@openai/codex@0.172.0", "node_min": 16},
    "Supabase": {"tool": "supabase", "release": "supabase", "verify": ("supabase", "projects", "list"),
                 "login": ("supabase", "login"), "logout": ("supabase", "logout")},
    "Vercel": {"tool": "vercel", "verify": ("vercel", "whoami"),
               "login": ("vercel", "login"), "logout": ("vercel", "logout"), "package": "vercel@68.0.0", "node_min": 20},
    "ADB": {"tool": "adb", "install": ("sudo", "apt-get", "install", "adb"),
            "help": "Inicia únicamente el emulador autorizado en Windows y utiliza el transporte ya configurado. La detección no concede acceso."},
}

# Descripción declarativa: referencias a secretos, nunca sus valores.
# Las sesiones CLI y archivos privados existentes siguen siendo sus propietarios.
PROVIDERS = {
    "git": {"name": "Git y GitHub", "purpose": "Identidad y acceso a repositorios",
            "states": ("Git", "GitHub CLI"), "secrets": ("sesión nativa gh",),
            "fields": ("user.name", "user.email"), "handler": "github_operation",
            "disconnect": True},
    **{name: {"name": name, "purpose": purpose, "states": (name,),
              "secrets": ("sesión nativa " + NATIVE[name]["tool"],),
              "fields": (), "handler": "native_operation", "disconnect": True}
       for name, purpose in (("Codex", "Implementación local"), ("Supabase", "Backend y bases de datos"),
                             ("Vercel", "Infraestructura web"))},
    "ADB": {"name": "ADB", "purpose": "Dispositivos Android", "states": ("ADB",),
            "secrets": (), "fields": ("transporte TCP",), "handler": "native_operation", "disconnect": True},
    "Local Bridge": {"name": "Local Bridge", "purpose": "Acceso remoto de agentes",
                     "states": ("Local Bridge",), "secrets": ("runtime-key", "server-key.pem"),
                     "fields": ("issuer", "resource", "subject"), "handler": "bridge_operation",
                     "disconnect": True, "extra": (("complete", "Completar configuración — Revisar permisos"),
                                                   ("consent", "Permisos de instalación"))},
    "Infisical": {"name": "Infisical", "purpose": "Secretos y variables", "states": ("Infisical",),
                  "secrets": ("clientId", "clientSecret"), "fields": ("region", "organization_slug", "organization_id"),
                  "handler": "infisical_operation", "disconnect": True, "requires_bridge": True},
    "Resend": {"name": "Resend", "purpose": "Notificaciones", "states": ("Resend",),
               "secrets": ("api_key",), "fields": ("from",), "handler": "resend_operation", "disconnect": True,
               "requires_bridge": True, "extra": (("recipients", "Ver destinatarios autorizados"),
                                                 ("enable", "Autorizar destinatario — Mantenimiento"),
                                                 ("revoke", "Revocar destinatario — Mantenimiento"))},
    "Google Drive": {"name": "Google Drive", "purpose": "Entrega privada de compilaciones",
                     "states": ("Google Drive",), "secrets": ("client_secret", "refresh_token"),
                     "fields": ("client_id",), "handler": "drive_operation", "disconnect": True,
                     "requires_bridge": True},
}
BRIDGE_PROVIDERS = tuple(name for name, provider in PROVIDERS.items()
                         if name == "Local Bridge" or provider.get("requires_bridge"))


def native_detect(provider, *, run=probe, which=shutil.which):
    tool = provider["tool"]
    if not which(tool):
        return "Ausente"
    return "Instalado" if run([tool, provider.get("version", "--version")])[0] == 0 else "Incompatible"


def ubuntu():
    try:
        return platform.freedesktop_os_release().get("ID") == "ubuntu"
    except (AttributeError, OSError):
        return False


# Official, versioned Linux archives. Pin the published digests before extracting.
NODE_VERSION = "24.22.3"
SUPABASE_VERSION = "3.4.0"
TUNNEL_VERSION = "0.0.21"
RELEASES = {
    "tunnel-client": {
        "x86_64": ("amd64", "9e91a539e3ae1c436d499f216a1d7514b3c86cc7779032f41b2a05821d74b03a"),
        "aarch64": ("arm64", "78a5202e0737199208a0c3e8f7c123805634546b0a587b83303b973b7f56aca6"),
    },
    "node": {
        "x86_64": ("x64", "4f2b175a6d53a5c617a80dba2676238a0688cef28c6da4eba35c7d844e66fcfb"),
        "aarch64": ("arm64", "6e51a2ada00f0011cc266f65d98922b403d7ad88f809ca2aa615a5fe1ce6e86c"),
    },
    "supabase": {
        "x86_64": ("amd64", "d82f8fc8a1611c45b9422b10378f61df614325f7e25624acda3704544513d6ac"),
        "aarch64": ("arm64", "35f211ede3b4b6ae479cb6aaf6f323dbf56f7268dab503cf4f549b2973580402"),
    },
}


def owned_directory(path, *, create=False, private=False):
    """Use only real, protected directories inside the current user's home."""
    home = Path.home()
    ancestors = (home, *(home.joinpath(*path.relative_to(home).parts[:index])
                         for index in range(1, len(path.relative_to(home).parts) + 1)))
    try:
        for parent in ancestors:
            if create and parent != home:
                parent.mkdir(mode=0o700, exist_ok=True)
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                return False
        return not private or not (info.st_mode & 0o077)
    except OSError:
        return False


def prepare_native_gh(ui, *, verify_only=False, approved=False):
    """Protege la configuración nativa sin leer ni copiar credenciales."""
    home = Path.home()
    directory = Path(os.environ.get("GH_CONFIG_DIR") or
                     (Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config")) / "gh"))
    try:
        if not directory.is_absolute() or directory.resolve() != directory:
            raise PermissionError()
        inside = directory.is_relative_to(home) and directory != home
        if not inside and not directory.exists():
            raise PermissionError()
        if not directory.exists():
            if verify_only:
                return False
            if not approved and not ui.confirm("Preparar sesión GitHub", [
                    "Crea el directorio de configuración nativo de gh con permisos privados (0700).",
                    "No crea otra sesión ni almacén de tokens."]):
                return False
            if not owned_directory(directory, create=True, private=True):
                raise PermissionError()
        if inside and not owned_directory(directory):
            raise PermissionError()
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise PermissionError()
            if info.st_mode & 0o077:
                if verify_only or not inside or (not approved and not ui.confirm("Proteger sesión GitHub", [
                        "Restringe el directorio nativo de gh a su propietario (0700).",
                        "No cambia credenciales, cuentas ni archivos de otros proveedores."])):
                    return False
                os.fchmod(fd, 0o700)
            try:
                hosts = os.stat("hosts.yml", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return not verify_only  # Before login, gh will create it.
            if (not stat.S_ISREG(hosts.st_mode) or hosts.st_uid != os.getuid()
                    or hosts.st_nlink != 1 or hosts.st_mode & 0o077):
                raise PermissionError()
            return True
        finally:
            os.close(fd)
    except (OSError, ValueError):
        ui.show("Git y GitHub", [
            "Configuración nativa no privada o no verificable.",
            "Revisa GH_CONFIG_DIR/XDG_CONFIG_HOME y permisos del directorio (0700) y hosts.yml (0600).",
            "No se copiaron ni reemplazaron credenciales."])
        return False


def provider_directory():
    return Path.home() / ".local/share/project-os-v3/providers"


def activate_native_paths():
    if sys.platform != "linux":
        return
    root = provider_directory()
    if not owned_directory(root, private=True):
        return
    paths = [str(path) for path in (root / "node/bin", root / "npm/bin", root / "supabase")
             if owned_directory(path)]
    current = os.environ.get("PATH", os.defpath).split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys([*paths, *current]))


def installed_tunnel(*, run=probe):
    """Reuse the managed binary only if its verified release receipt matches."""
    directory = provider_directory() / "tunnel-client"
    binary = directory / "tunnel-client"
    receipt = directory / "release.json"
    try:
        arch = RELEASES["tunnel-client"].get(platform.machine())
        if not arch or not owned_directory(directory, private=True):
            return None
        for path in (binary, receipt):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                return None
        if receipt.stat().st_size > 1024 or binary.stat().st_size > 128 * 1024 * 1024:
            return None
        data = json.loads(receipt.read_text(encoding="utf-8"))
        if (data.get("version") != TUNNEL_VERSION or data.get("archive_sha256") != arch[1]
                or data.get("binary_sha256") != hashlib.sha256(binary.read_bytes()).hexdigest()):
            return None
        rc, version = run([str(binary), "--version"])
        if rc or not re.search(r"(?<![0-9.])" + re.escape(TUNNEL_VERSION) + r"(?![0-9.])", version):
            return None
        return binary
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def ensure_tunnel(ui, *, run=probe, launch=execute):
    binary = installed_tunnel(run=run)
    if binary:
        return binary
    if not install_release("tunnel-client", ui, launch, confirm=False, run=run):
        return None
    binary = installed_tunnel(run=run)
    if not binary:
        ui.show("Local Bridge", ["No se confirmó la versión del cliente del túnel. Se conserva la instalación."])
    return binary


def install_release(tool, ui, launch, *, confirm=True, run=probe):
    arch = RELEASES[tool].get(platform.machine())
    if not arch or not ubuntu() or os.getuid() == 0 or (tool != "tunnel-client" and not shutil.which("tar")):
        ui.show(tool, ["Se requiere Ubuntu Linux x64/ARM64, tar y un usuario sin privilegios."])
        return False
    suffix, expected = arch
    if tool == "node":
        name = f"node-v{NODE_VERSION}-linux-{suffix}"
        url = f"https://nodejs.org/dist/v{NODE_VERSION}/{name}.tar.xz"
    elif tool == "tunnel-client":
        name = None
        url = (f"https://github.com/openai/tunnel-client/releases/download/v{TUNNEL_VERSION}/"
               f"tunnel-client-v{TUNNEL_VERSION}-linux-{suffix}.zip")
    else:
        name = None
        url = (f"https://github.com/supabase/cli/releases/download/v{SUPABASE_VERSION}/"
               f"supabase_{SUPABASE_VERSION}_linux_{suffix}.tar.gz")
    root = provider_directory()
    destination = root / tool
    if os.path.lexists(destination):
        ui.show(tool, ["Conserva la instalación existente. Verifica su binario o repara el PATH."])
        return False
    if confirm and not ui.confirm("Instalar " + tool, [url, "Descarga oficial con SHA-256 fijado en el prefijo privado del usuario."]):
        return False
    try:
        if not owned_directory(root, create=True, private=True):
            raise PermissionError("Unsafe provider directory")
        with tempfile.TemporaryDirectory(dir=root, prefix=".release-") as directory:
            stage = Path(directory)
            archive = stage / "release.tar"
            digest = hashlib.sha256()
            size = 0
            if hasattr(ui, "progress"):
                ui.progress("Descargando " + tool + " desde la fuente oficial…")
            with urllib.request.urlopen(url, timeout=30) as response, archive.open("xb") as stream:
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    size += len(chunk)
                    if size > 128 * 1024 * 1024:
                        raise ValueError("Release download exceeds limit")
                    digest.update(chunk)
                    stream.write(chunk)
            if hasattr(ui, "progress"):
                ui.progress("Verificando SHA-256 de " + tool + "…")
            if digest.hexdigest() != expected:
                raise ValueError("Release digest mismatch")
            content = stage / "content"
            content.mkdir(mode=0o700)
            if tool == "tunnel-client":
                # Extract only the executable to a fixed path, never archive-controlled paths.
                with zipfile.ZipFile(archive) as bundle:
                    members = [item for item in bundle.infolist()
                               if Path(item.filename).name == "tunnel-client" and not item.is_dir()]
                    if len(members) != 1:
                        raise ValueError("Unexpected tunnel-client archive")
                    item = members[0]
                    kind = stat.S_IFMT(item.external_attr >> 16)
                    if kind not in (0, stat.S_IFREG) or not 0 < item.file_size <= 128 * 1024 * 1024:
                        raise ValueError("Unsafe tunnel-client archive member")
                    binary = content / "tunnel-client"
                    with bundle.open(item) as src, binary.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    binary.chmod(0o700)
                    rc, version = run([str(binary), "--version"])
                    if rc or not re.search(r"(?<![0-9.])" + re.escape(TUNNEL_VERSION) + r"(?![0-9.])", version):
                        raise ValueError("Release executable version mismatch")
                    (content / "release.json").write_text(json.dumps({
                        "version": TUNNEL_VERSION, "archive_sha256": expected,
                        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()
                    }), encoding="utf-8")
                    (content / "release.json").chmod(0o600)
                source = content
            else:
                if launch(["tar", "-xf", str(archive), "-C", str(content), "--no-same-owner", "--no-same-permissions"]):
                    raise ValueError("Release extraction failed")
                source = content / name if name else content
                binary = source / ("bin/node" if name else "supabase")
            if not binary.is_file() or not os.access(binary, os.X_OK) or os.path.lexists(destination):
                raise ValueError("Release binary unavailable")
            source.rename(destination)
    except (OSError, ValueError, zipfile.BadZipFile):
        ui.show(tool, ["Falló la descarga, verificación o instalación. Revisa la conectividad y vuelve a seleccionar."])
        return False
    activate_native_paths()
    return True


def install_npm_provider(provider, ui, run, launch, which):
    def compatible():
        if not which("node") or not which("npm"):
            return False
        rc, version = run(["node", "--version"])
        match = re.fullmatch(r"v([0-9]+)\.[0-9]+\.[0-9]+", version.strip())
        return not rc and bool(match) and int(match[1]) >= provider["node_min"] and run(["npm", "--version"])[0] == 0

    if not compatible() and (not install_release("node", ui, launch) or not compatible()):
        return False
    if platform.system() != "Linux" or os.getuid() == 0:
        return False
    rc, output = run(["npm", "prefix", "-g"])
    prefix = Path(output.strip())
    if (rc or not prefix.is_relative_to(Path.home()) or not owned_directory(prefix / "bin")
            or str(prefix / "bin") not in os.environ.get("PATH", "").split(os.pathsep)):
        prefix = provider_directory() / "npm"
    registry = "https://registry.npmjs.org"
    command = ["npm", "install", "--global", "--prefix", str(prefix), "--engine-strict",
               "--registry", registry, provider["package"]]
    if not ui.confirm("Instalar " + provider["tool"], [" ".join(command)]):
        return False
    if prefix == provider_directory() / "npm":
        if not (owned_directory(prefix.parent, create=True, private=True)
                and owned_directory(prefix / "bin", create=True, private=True)):
            raise PermissionError("Unsafe npm prefix")
    if launch(command):
        return False
    activate_native_paths()
    return True


def git_identity(run):
    values = []
    for key in ("user.name", "user.email"):
        code, value = run(["git", "config", "--global", "--get", key])
        values.append(value.strip() if code == 0 else "")
    return tuple(values)


def valid_git_name(value):
    return bool(value and len(value) <= 200 and all(c.isprintable() and c not in "<>" for c in value))


def valid_git_email(value):
    return bool(len(value) <= 254 and re.fullmatch(
        r"[^\s@<>]+@[^\s@<>.]+(?:\.[^\s@<>.]+)+", value))


def edit_git_identity(ui, run, launch):
    name, email = git_identity(run)
    code, output = (1, "") if valid_git_name(name) and valid_git_email(email) else run(
        ["gh", "api", "--hostname", "github.com", "--method", "GET", "user"])
    if code == 0:
        try:
            account = json.loads(output)
            if isinstance(account, dict):
                if not valid_git_name(name):
                    suggestion = account.get("name") or account.get("login")
                    if isinstance(suggestion, str) and valid_git_name(suggestion):
                        name = suggestion
                if not valid_git_email(email):
                    suggestion = account.get("email")
                    if isinstance(suggestion, str) and valid_git_email(suggestion):
                        email = suggestion
        except (ValueError, TypeError):
            pass
    while True:
        name = ui.entry("Nombre de tu cuenta de GitHub (autor Git; vacío cancela)", default=name)
        if not name:
            return False
        if valid_git_name(name):
            break
        ui.show("Git y GitHub", ["Introduce un nombre válido, sin caracteres de control ni < >."])
    while True:
        email = ui.entry("Correo de tu cuenta de GitHub (también noreply; vacío cancela)", default=email)
        if not email:
            return False
        if valid_git_email(email):
            break
        ui.show("Git y GitHub", ["Introduce un correo válido, por ejemplo usuario@dominio.com."])
    if not ui.confirm("Guardar identidad Git", [
            "Se modifica user.name y user.email globales del usuario WSL.",
            "La identidad de autor no acredita por sí sola la titularidad de la cuenta."]):
        return False
    previous = git_identity(run)
    try:
        saved_name = launch(["git", "config", "--global", "user.name", name]) == 0
        saved_email = saved_name and launch(["git", "config", "--global", "user.email", email]) == 0
        saved = saved_email and git_identity(run) == (name, email)
    except (OSError, KeyboardInterrupt, subprocess.SubprocessError):
        saved = False
    if not saved:
        for key, old, observed in zip(("user.name", "user.email"), previous, git_identity(run)):
            if old != observed:
                args = [key, old] if old else ["--unset", key]
                launch(["git", "config", "--global", *args])
        ui.show("Git y GitHub", ["No se confirmó la identidad nueva. " + (
            "Se conservaron los valores anteriores." if git_identity(run) == previous else
            "Revisa la identidad antes de reintentar.")])
        return False
    ui.show("Git y GitHub", ["Identidad Git configurada. No equivale a una cuenta autenticada."])
    return True


def native_verify(name, provider, ui, *, root, run=None, which=None):
    run = run or (lambda args: probe(args, cwd=root))
    if name == "Git":
        name_value, email = git_identity(run)
        ok = valid_git_name(name_value) and valid_git_email(email)
        ui.show("Git y GitHub", ["Identidad Git configurada." if ok else "Identidad pendiente o inválida."])
        return ok
    if name == "ADB":
        if not (which or shutil.which)("adb"):
            ui.show(name, ["ADB no está disponible en el PATH."])
            return False
        if not ui.confirm("Consultar dispositivos ADB", [
                "adb devices puede iniciar el servidor ADB local.", provider["help"]]):
            return False
        rc, output = run(["adb", "devices"])
        states = [line.split()[1] for line in output.splitlines()[1:] if len(line.split()) >= 2]
        ui.show(name, ["Dispositivos activos: " + str(states.count("device")),
                       "Offline: " + str(states.count("offline")),
                       "Sin autorización: " + str(states.count("unauthorized"))]
                if not rc else ["Consulta ADB fallida."])
        return rc == 0
    ok = run(list(provider["verify"]))[0] == 0
    if name == "Codex" and ok:
        if not codex_permissions_ready(root):
            ui.show(name, ["Sesión verificada; perfiles pendientes. Abre Configurar para reconciliarlos."])
            return False
        ui.show(name, ["Perfiles nativos de implementación y review verificados."])
    ui.show(name, ["Autenticación verificada. El acceso depende del recurso nativo." if ok else
                   "No se confirmó la sesión. Edita la configuración y revisa la conectividad."])
    return ok


def native_disconnect(name, provider, ui, *, root, run=None, launch=None):
    run = run or (lambda args: probe(args, cwd=root))
    launch = launch or (lambda args: execute(args, cwd=root))
    if name == "ADB":
        if not ui.confirm("Desconectar ADB", [
                "Desconecta los transportes TCP del servidor ADB local.",
                "No apaga emuladores, no desconecta USB y no revoca permisos de proyectos."]):
            return False
        if launch(["adb", "disconnect"]):
            ui.show(name, ["Desconexión TCP no confirmada."])
            return False
        ui.show(name, ["ADB confirmó la desconexión TCP."])
        return True
    command = provider.get("logout")
    if not command:
        return False
    # Comprueba la capacidad de la versión instalada sin ejecutar la desconexión.
    if run([*(command[:3] if name == "GitHub CLI" else command), "--help"])[0]:
        ui.show(name, ["La versión instalada no confirma soporte para desconectar."])
        return False
    if not ui.confirm("Desconectar " + name, [
            "Cierra la sesión nativa mediante el proveedor. Puede requerir iniciar sesión nuevamente.",
            "No se eliminan proyectos ni se modifican permisos del Bridge."]):
        return False
    if launch(list(command)):
        ui.show(name, ["Desconexión no confirmada. Comprueba el estado antes de reintentar."])
        return False
    if run(list(provider["verify"]))[0] == 0:
        ui.show(name, ["No se confirmó la desconexión. Revisa el estado en la CLI oficial."])
        return False
    ui.show(name, ["Logout ejecutado; ya no se verifica una sesión nativa.",
                   "La revocación en el proveedor se administra por separado."])
    return True


def github_https_ready(run, which):
    rc, protocol = run(["gh", "config", "get", "git_protocol", "--host", "github.com"])
    if rc or protocol.strip() != "https":
        return False
    rc, helpers = run(["git", "config", "--global", "--get-all", "credential.https://github.com.helper"])
    executable = which("gh")
    expected = {"!gh auth git-credential"}
    if executable:
        expected.add("!" + executable + " auth git-credential")
    # El valor vacío restablece los helpers anteriores; no se aceptan otros.
    values = helpers.splitlines()
    return rc == 0 and len(values) == 2 and values[0] == "" and values[1] in expected


# Native permission profiles, independent of project registration or trust.
CODEX_PERMISSIONS = {
    "project-os-implement": {
        "extends": ":workspace",
        "filesystem": {":workspace_roots": {
            ".": "write", ".git": "write", ".git/hooks": "read",
            ".git/config": "read", ".git/config.worktree": "read", ".codex": "read"}},
        "network": {"enabled": True, "allow_local_binding": True},
    },
    "project-os-review": {
        "extends": ":read-only",
        "filesystem": {":tmpdir": "write", ":slash_tmp": "write",
                       ":workspace_roots": {".": "read"}},
        "network": {"enabled": True, "allow_local_binding": True},
    },
}


def reconcile_codex_permissions(rpc, *, verify_only=False, confirm=None, temporary_selector=False):
    """Use Codex's native config editor; do not parse or rewrite its TOML."""
    config = rpc("config/read", {"includeLayers": True})
    user = next(layer for layer in config["layers"] if layer["name"]["type"] == "user")
    current = user["config"].get("permissions", {})
    edits = [{"keyPath": "permissions." + name, "value": value, "mergeStrategy": "replace"}
             for name, value in CODEX_PERMISSIONS.items() if current.get(name) != value]
    # Named profiles require a native selector. Keep an explicit default
    # or legacy sandbox selection; otherwise use the native workspace default.
    sources = (user["config"], config.get("config", {}))
    if temporary_selector:
        # Exclude the retry's session flag while preserving selectors from active layers.
        sources = (layer["config"] for layer in config["layers"]
                   if layer["name"]["type"] != "sessionFlags" and not layer.get("disabledReason"))
    if not any(source.get(key) is not None
               for source in sources
               for key in ("default_permissions", "sandbox_mode")):
        edits.append({"keyPath": "default_permissions", "value": ":workspace",
                      "mergeStrategy": "replace"})
    if verify_only:
        return not edits
    if not edits:
        return False
    if confirm is not None and not confirm():
        raise PermissionError("CODEX_PROFILE_CONFIGURATION_CANCELLED")
    result = rpc("config/batchWrite", {"edits": edits, "expectedVersion": user["version"]})
    if result["status"] != "ok":
        raise ValueError("CODEX_PERMISSION_CONFIGURATION_NOT_APPLIED")
    return True


_CODEX_DIAGNOSTIC_LIMIT = 4096
_CODEX_PRIVATE_DIAGNOSTIC = re.compile(
    r"-----BEGIN [^\n]{0,80}PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|"
    r"sk-[A-Za-z0-9_-]{16,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"xox[baprs]-[A-Za-z0-9-]{15,}|AIza[A-Za-z0-9_-]{30,})\b|"
    r"\bBearer\s+\S+|(?<![A-Za-z0-9])(?:password|passwd|secret|credential|token|authorization|"
    r"api[_ -]?key|access[_ -]?token|client[_ -]?secret|private[_ -]?key)\b[\"']?\s*[:=]|"
    r"\b[a-z][a-z0-9+.-]*://[^/\s@]+:[^/\s@]+@|(?:/home/|/mnt/|/root/|[A-Za-z]:\\)|"
    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",
    re.IGNORECASE,
)


def _codex_config_diagnostic(value):
    if not isinstance(value, str):
        return ""
    if (len(value) > _CODEX_DIAGNOSTIC_LIMIT
            or len(value.encode("utf-8", errors="surrogatepass")) > _CODEX_DIAGNOSTIC_LIMIT):
        return "[OMITTED: TEXT_LIMIT]"
    if (_CODEX_PRIVATE_DIAGNOSTIC.search(value)
            or any(c not in "\n\t" and unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value)):
        return "[OMITTED: PRIVATE_OR_UNBOUNDED]"
    return " ".join(value.split())


class _CodexConfigError(ValueError):
    def __init__(self, method, reason, error=None):
        self.stderr = ""
        code = error.get("code") if isinstance(error, dict) else None
        status = f"{method}: {reason}"
        if type(code) is int and -(2**31) <= code < 2**31:
            status += f" ({code})"
        message = _codex_config_diagnostic(error.get("message")) if isinstance(error, dict) else ""
        super().__init__(status + (f" — {message}" if message else ""))

    def __str__(self):
        return super().__str__() + (f" | stderr: {self.stderr}" if self.stderr else "")


class _CodexMissingPermissionSelector(_CodexConfigError):
    pass


def configure_codex_permissions(root, *, verify_only=False, confirm=None):
    try:
        return _codex_permissions_session(root, verify_only=verify_only, confirm=confirm)
    except _CodexMissingPermissionSelector:
        # Verification can report the missing selector without starting another session.
        if verify_only:
            return False
        return _codex_permissions_session(root, verify_only=False, confirm=confirm,
                                          temporary_selector=True)


def _codex_permissions_session(root, *, verify_only, confirm, temporary_selector=False):
    """Short-lived local JSON-RPC session, not another provider or login."""
    command = ["codex", "app-server"]
    if temporary_selector:
        command.extend(["--config", 'default_permissions=":workspace"'])
    with subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process, \
            selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")
        pending = b""
        stderr = bytearray()
        stderr_truncated = False
        request_id = 0

        def send(method, message):
            try:
                process.stdin.write(json.dumps(message).encode() + b"\n")
                process.stdin.flush()
            except OSError:
                raise _CodexConfigError(method, "CODEX_CONFIG_RPC_INCOMPLETE") from None

        def read_ready(timeout, *, closing=False):
            nonlocal pending, stderr_truncated
            for key, _ in selector.select(timeout):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif key.data == "stderr":
                    room = _CODEX_DIAGNOSTIC_LIMIT - len(stderr)
                    stderr.extend(chunk[:room])
                    stderr_truncated |= len(chunk) > room
                elif not closing:
                    pending += chunk

        def wait_for_exit(timeout):
            deadline = time.monotonic() + timeout
            while selector.get_map() and process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                read_ready(min(0.1, remaining), closing=True)
            process.wait(timeout=max(0, deadline - time.monotonic()))
            # The child can exit before the last bytes become visible to the loop.
            read_ready(0, closing=True)

        def rpc(method, params):
            nonlocal pending, request_id
            request_id += 1
            send(method, {"id": request_id, "method": method, "params": params})
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if b"\n" in pending:
                    raw, pending = pending.split(b"\n", 1)
                    try:
                        message = json.loads(raw)
                    except (ValueError, RecursionError):
                        raise _CodexConfigError(method, "CODEX_CONFIG_RPC_INVALID") from None
                    if not isinstance(message, dict):
                        raise _CodexConfigError(method, "CODEX_CONFIG_RPC_INVALID")
                    if type(message.get("id")) is not int or message["id"] != request_id:
                        continue
                    error = message.get("error")
                    if (method == "config/read" and isinstance(error, dict)
                            and type(error.get("code")) is int
                            and error.get("code") == -32603
                            and error.get("message") == (
                                "failed to resolve feature override precedence: config defines "
                                "`[permissions]` profiles but does not set `default_permissions`")):
                        raise _CodexMissingPermissionSelector(method, "CODEX_CONFIG_RPC_FAILED", error)
                    if "error" in message or not isinstance(message.get("result"), dict):
                        raise _CodexConfigError(method, "CODEX_CONFIG_RPC_FAILED", error)
                    return message["result"]
                if process.stdout not in selector.get_map():
                    break
                try:
                    read_ready(max(0, deadline - time.monotonic()))
                except OSError:
                    raise _CodexConfigError(method, "CODEX_CONFIG_RPC_INCOMPLETE") from None
                if len(pending) > 8 * 1024 * 1024:
                    raise _CodexConfigError(method, "CODEX_CONFIG_RESPONSE_TOO_LARGE")
            raise _CodexConfigError(method, "CODEX_CONFIG_RPC_INCOMPLETE")

        failure = None
        try:
            rpc("initialize", {"clientInfo": {"name": "project-os", "version": "3"},
                               "capabilities": {"experimentalApi": True}})
            send("initialize", {"method": "initialized"})
            return reconcile_codex_permissions(rpc, verify_only=verify_only, confirm=confirm,
                                               temporary_selector=temporary_selector)
        except _CodexConfigError as error:
            failure = error
            raise
        finally:
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            try:
                wait_for_exit(5)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    wait_for_exit(5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    read_ready(0, closing=True)
            if failure is not None:
                failure.stderr = ("[OMITTED: STDERR_LIMIT]" if stderr_truncated else
                                  _codex_config_diagnostic(stderr.decode("utf-8", errors="replace")))


def codex_permissions_ready(root):
    try:
        return configure_codex_permissions(root, verify_only=True)
    except (OSError, ValueError, TypeError, KeyError, StopIteration, subprocess.SubprocessError):
        return False


def native_setup(name, provider, ui, *, root, run=None, launch=None, which=shutil.which, edit=False, reconnect=None):
    if run is None:
        run = lambda args: probe(args, cwd=root)
    if launch is None:
        launch = lambda args: execute(args, cwd=root)
    status = native_detect(provider, run=run, which=which)
    ui.show(name, [status])
    if status == "Ausente":
        command = provider.get("install")
        if provider.get("package"):
            ok = install_npm_provider(provider, ui, run, launch, which)
        elif provider.get("release"):
            ok = install_release(provider["release"], ui, launch)
        elif command and platform.system() == "Linux" and ubuntu():
            if not ui.confirm("Instalar " + name, [" ".join(command)]):
                return
            ok = launch(list(command)) == 0
        else:
            ok = False
        if not ok or native_detect(provider, run=run, which=which) != "Instalado":
            ui.show(name, ["Instalación pendiente o binario fuera del PATH. Puedes reanudar desde Integraciones."])
            return
    elif status != "Instalado":
        ui.show(name, ["Repara la versión en el PATH antes de autenticar."])
        return
    if name == "Git":
        current_name, current_email = git_identity(run)
        if edit or not (valid_git_name(current_name) and valid_git_email(current_email)):
            return edit_git_identity(ui, run, launch)
        return native_verify(name, provider, ui, root=root, run=run)
    if name == "ADB":
        return native_verify(name, provider, ui, root=root, run=run, which=which)
    # Repair incomplete native configuration before login/status: those
    # operations themselves require a usable config.toml.
    if name == "Codex":
        try:
            configure_codex_permissions(root, confirm=lambda: ui.confirm(
                "Configurar perfiles Codex", [
                    "Crea o actualiza project-os-implement y project-os-review en config.toml.",
                    "Si no existe una selección nativa, usa :workspace como default_permissions.",
                    "Conserva la sesión, selectores existentes, otras preferencias y confianza de proyectos; ambos perfiles tienen red."]))
        except _CodexConfigError as error:
            ui.show(name, ["Configuración de perfiles Codex pendiente. Revisa la configuración nativa.",
                           str(error)])
            return False
        except (OSError, ValueError, TypeError, KeyError, StopIteration, subprocess.SubprocessError):
            ui.show(name, ["Configuración de perfiles Codex pendiente. Revisa la configuración nativa."])
            return False
        ui.show(name, ["Perfiles nativos de implementación y review configurados."])
    verify = list(provider["verify"])
    initially_authenticated = run(verify)[0] == 0
    if reconnect is None:
        reconnect = name != "Codex"
    needs_login = (edit and reconnect) or not initially_authenticated
    if needs_login:
        if not ui.confirm("Editar configuración" if edit else "Autenticar " + name,
                          ["Completa el consentimiento en la CLI o navegador oficial.",
                           "La sesión nativa puede cambiar; el proveedor puede no conservarla si falla el proceso.",
                           "No se garantiza rollback de la sesión nativa. Verifica el resultado antes de operar.",
                           *(["Git HTTPS reutilizará esta sesión y configurará su helper global; prepara o restringe el directorio gh del propietario a 0700 si hace falta."] if name == "GitHub CLI" else [])]):
            return
        if edit and run([*(provider["login"][:3] if name == "GitHub CLI" else provider["login"]), "--help"])[0]:
            ui.show(name, ["La versión instalada no confirma el flujo de reconexión."])
            return False
        if name == "GitHub CLI" and not prepare_native_gh(ui, approved=True):
            return False
        if launch(list(provider["login"])):
            ui.show(name, ["Autenticación interrumpida o fallida."])
            return
    authenticated = run(verify)[0] == 0 if needs_login else initially_authenticated
    if authenticated:
        if name == "GitHub CLI" and not prepare_native_gh(ui, verify_only=needs_login):
            return False
        if name == "GitHub CLI" and (needs_login or not github_https_ready(run, which)):
            if not needs_login and not ui.confirm("Configurar acceso Git HTTPS", [
                    "Reutiliza la cuenta gh ya autenticada; configura su helper global para github.com.",
                    "No vuelve a iniciar sesión, no cambia remotos ni autor Git."]):
                return False
            if launch(["gh", "config", "set", "git_protocol", "https", "--host", "github.com"]) or launch(
                    ["gh", "auth", "setup-git", "--hostname", "github.com"]):
                ui.show(name, ["Cuenta autenticada; configuración HTTPS de Git pendiente."])
                return False
        ui.show(name, ["Autenticación verificada. El acceso depende del recurso nativo."])
        return True
    ui.show(name, ["Autenticación o consulta fallida. Revisa la sesión y conectividad del proveedor."])
    return False


def codex_session(root):
    return shutil.which("codex") is not None and probe(["codex", "login", "status"], cwd=root)[0] == 0


def installed_revision(root, *, run=probe):
    code, output = run(["git", "-C", str(root), "rev-parse", "HEAD"])
    sha = output.strip()
    if code or not reviewed_checkout(root, sha, run):
        return None
    code, branch = run(["git", "-C", str(root), "symbolic-ref", "--quiet", "--short", "HEAD"])
    if code or branch.strip() != "main":
        return None
    return sha


def bridge_runtime(root, *, run=probe):
    """Reuse exactly the reviewed wheel bound to this central checkout."""
    venv = root / "local-bridge/.venv"
    python = venv / "bin/python"
    receipt = venv / ".project-os-bridge-install.json"
    try:
        if venv.is_symlink() or receipt.is_symlink() or not python.is_file() or receipt.stat().st_size > 1024:
            return None
        installed = json.loads(receipt.read_text(encoding="utf-8"))
        if (not re.fullmatch(r"[0-9a-f]{64}", installed["wheel_sha256"])
                or not reviewed_checkout(root, installed["sha"], run)):
            return None
        return python
    except (OSError, ValueError, KeyError, TypeError):
        return None


def bridge_query(python, instance, *args, run=probe):
    rc, output = run([str(python), "-I", "-m", "project_os_bridge.local_enrollment",
                      "--root", str(instance), *args], timeout=60)
    if rc:
        return None
    try:
        return json.loads(output)
    except ValueError:
        return None


def bridge_action(python, instance, *args, launch=execute):
    return launch([str(python), "-I", "-m", "project_os_bridge.local_enrollment",
                   "--root", str(instance), *args])

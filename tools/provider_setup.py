"""Operator-controlled setup helpers; never execute workflows or enable services."""
import importlib.util
import hashlib
import json
import os
import platform
import re
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile
import unicodedata
import urllib.request
import urllib.error
from urllib.parse import urlsplit, urlencode
import zipfile
from pathlib import Path

MODES = ("terminal", "chatgpt", "both")
ORIGIN = "https://github.com/codefusion-repo/project-os-v3.git"


def native_environment(args):
    tool = Path(args[0]).name
    if tool == "infisical":
        # TUI chooses a native session explicitly; ambient tokens/passwords
        # must not silently select a different account or domain.
        excluded = {"INFISICAL_TOKEN", "INFISICAL_UNIVERSAL_AUTH_ACCESS_TOKEN",
                    "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
                    "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET", "INFISICAL_EMAIL",
                    "INFISICAL_PASSWORD", "INFISICAL_DOMAIN", "INFISICAL_API_URL",
                    "INFISICAL_PROFILE", "INFISICAL_LOG_LEVEL"}
        return {key: value for key, value in os.environ.items() if key not in excluded}
    web_overrides = {
        "wrangler": {"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_KEY", "CLOUDFLARE_EMAIL", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_PROFILE", "WRANGLER_LOG"},
        "netlify": {"NETLIFY_AUTH_TOKEN", "NETLIFY_SITE_ID", "NETLIFY_API_HOST", "NETLIFY_API_URL"},
        "firebase": {"FIREBASE_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT"},
    }
    if tool in web_overrides:
        # Administrative session actions must not silently select an ambient token or destination.
        return {key: value for key, value in os.environ.items() if key not in web_overrides[tool]}
    if tool != "gh":
        return None
    # Native gh configuration, not inherited token overrides or debug output.
    return {key: value for key, value in os.environ.items() if key not in {
        "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
        "GH_HOST", "GH_DEBUG", "GH_PROMPT_DISABLED"}}


def probe(args, timeout=10, *, cwd=None):
    """Return exit status and bounded-use output; never print raw tool output."""
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=timeout, check=False, cwd=cwd, env=native_environment(args))
        return result.returncode, result.stdout
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return 1, ""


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


def guide(mode, run=probe, out=print):
    """Print installation capabilities for noninteractive setups."""
    if mode not in MODES:
        raise ValueError("Modo inválido")
    out("Project OS — configuración de proveedores de la instalación")
    for name in ("git", "gh", "python3", "codex", "infisical", "vercel", "wrangler", "netlify", "firebase", "aws", "oci", "gcloud", "adb", "systemctl"):
        rc, _ = run([name, "--version"])
        out(name + ": " + ("AVAILABLE" if rc == 0 else "UNAVAILABLE_OR_FAILED"))
    if mode in ("terminal", "both"):
        out("Terminal: utiliza un agente autorizado en el checkout; el selector no ejecuta workflows.")
    if mode in ("chatgpt", "both"):
        out("ChatGPT: usa GitHub Connector para trabajo remoto. Local Bridge es opcional.")
        out("En Integraciones → Local Bridge prepara HTTPS y WorkOS y comprueba health autenticado.")
    out("Consulta README.md, local-bridge/WORKOS.md y WSL-VALIDATION.md.")
    out("AVAILABLE indica que se pudo ejecutar el binario. Verifica la sesión nativa en Integraciones.")
    return 0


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
    "Cloudflare": {"tool": "wrangler", "verify": ("wrangler", "whoami", "--json"),
                   "login": ("wrangler", "login"), "logout": ("wrangler", "logout"),
                   "package": "wrangler@4.171.0", "node_min": (22, 12, 0)},
    "Netlify": {"tool": "netlify",
                "package": "netlify-cli@27.23.0", "node_min": (22, 13, 0)},
    "Firebase": {"tool": "firebase", "verify": ("firebase", "projects:list", "--non-interactive"),
                 "login": ("firebase", "login", "--no-localhost"), "logout": ("firebase", "logout"),
                 "package": "firebase-tools@15.38.1", "node_min": 20},
    "AWS CLI v2": {"tool": "aws"},
    "OCI CLI": {"tool": "oci"},
    "Google Cloud CLI": {"tool": "gcloud"},
    "Infisical": {"tool": "infisical", "verify": ("infisical", "login", "status"),
                  "login": ("infisical", "login"), "logout": ("infisical", "logout"),
                  "package": "@infisical/cli@0.45.15", "node_min": 18},
    "ADB": {"tool": "adb", "install": ("sudo", "apt-get", "install", "adb"),
            "help": "Inicia únicamente el emulador autorizado en Windows y utiliza el transporte ya configurado. La detección no concede acceso."},
}

# Administrative navigation only. The terminal can use any native tool.
INTEGRATIONS = ("Git y GitHub", "Codex", "Local Bridge", "Infisical", "Resend",
                "Google Drive", "Supabase", "Vercel", "Cloudflare", "Netlify", "Firebase",
                "AWS CLI v2", "OCI CLI", "Google Cloud CLI", "ADB")


# Operational guidance, not new actions, grants or authentication flows.
PROVIDER_GUIDANCE = {
    "Git y GitHub": (
        "Usa la cuenta GitHub autorizada y completa el login en el navegador oficial.",
        "Git HTTPS reutiliza gh; el autor Git es independiente de la cuenta autenticada.",
        "Configurar y Reconectar preparan el directorio privado de gh automáticamente."),
    "Codex": (
        "CLI opcional. Completa el login nativo con la cuenta autorizada.",
        "El acceso a recursos depende del entorno y la cuenta; no se conceden permisos desde esta pantalla."),
    "Local Bridge": (
        "Prepara AuthKit y el usuario dedicado en WorkOS Connect; habilita CIMD.",
        "Resource Indicator: URL MCP pública exacta del conector. Clave runtime del túnel: Read + Use.",
        "Configura OAuth/CIMD en ChatGPT con el dominio AuthKit sin barra final.",
        "Introduce los valores privados solo en la TUI local. Reconectar reutiliza la instancia.",
        "Comprueba health autenticado desde Browser. Guía: local-bridge/WORKOS.md."),
    "Infisical": (
        "Usuario: navegador/SSO o CLI. Machine Identity: habilita Universal Auth en Infisical.",
        "Selecciona la instancia HTTPS correcta y prepara Client ID y Client Secret.",
        "Roles, acceso a proyectos y rotación se administran en Infisical; no pegues secretos en el chat."),
    "Resend": (
        "En Resend verifica el dominio del remitente y crea una API Key con acceso nativo apropiado.",
        "Introduce un remitente autorizado y la API Key oculta en Configurar.",
        "Verificar consulta dominios; una clave de envío puede tener consulta restringida. No requiere acceso completo ni acredita envío o entrega."),
    "Google Drive": (
        "En Google Cloud Console habilita Google Drive API.",
        "Google Auth Platform → Clients: crea un cliente OAuth Desktop app y descarga su JSON.",
        "Autoriza la cuenta dedicada del agente con scope drive.file; conserva el JSON fuera de Git."),
    "Supabase": (
        "Completa login con la cuenta autorizada en la CLI oficial.",
        "Verificar consulta los proyectos accesibles; no vincula ni modifica un proyecto."),
    "Vercel": (
        "Completa login nativo con la cuenta autorizada y comprueba el equipo en Vercel.",
        "Verificar consulta la identidad; no vincula proyectos ni ejecuta despliegues."),
    "Cloudflare": (
        "Autentica Wrangler con la cuenta dedicada; completa OAuth nativo.",
        "Verificar consulta la identidad; comprueba cuenta, Worker y plan antes de desplegar."),
    "Netlify": (
        "Conecta el perfil con OAuth nativo. Las referencias PAT existentes en Infisical se administran aparte.",
        "Verificar consulta la identidad real; los sitios, permisos y créditos se comprueban al desplegar."),
    "Firebase": (
        "Completa el login Google de Firebase CLI con la cuenta dedicada.",
        "Verificar consulta proyectos accesibles; no crea proyectos ni activa facturación."),
    "AWS CLI v2": (
        "Usa IAM Identity Center o credenciales existentes mediante la CLI oficial.",
        "Verificar consulta STS; selecciona región y recurso en cada operación."),
    "OCI CLI": (
        "Usa una clave API autorizada y el perfil DEFAULT del directorio dedicado.",
        "Verificar consulta el namespace del tenancy; selecciona región y recurso en cada operación."),
    "Google Cloud CLI": (
        "Completa el login de gcloud en la cuenta Google autorizada.",
        "Selecciona el proyecto de destino explícitamente en cada operación."),
    "ADB": (
        "Inicia únicamente el emulador o dispositivo autorizado y prepara el transporte nativo.",
        "Configurar admite host:puerto para TCP; vacío comprueba el transporte actual.",
        "Verificar distingue dispositivos activos y pendientes; no habilita acceso adicional."),
}


def native_detect(provider, *, run=probe, which=shutil.which):
    tool = provider["tool"]
    if not which(tool):
        return "Ausente"
    code, output = run([tool, provider.get("version", "--version")])
    compatible = code == 0 and (tool != "aws" or output.strip().startswith("aws-cli/2."))
    return "Instalado" if compatible else "Incompatible"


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
    """Prepare only the effective gh directory, through trusted descriptors."""
    home = Path.home()
    directory = Path(os.environ.get("GH_CONFIG_DIR") or
                     (Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config")) / "gh"))
    descriptors = []
    try:
        if (not directory.is_absolute() or ".." in directory.parts
                or directory == home or directory in home.parents
                or any(os.path.lexists(parent / ".git") for parent in (directory, *directory.parents))):
            raise PermissionError("Unsafe gh configuration directory")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        uid = os.getuid()
        descriptors.append(os.open(directory.anchor, flags))
        parts = directory.parts[1:]
        for index, part in enumerate(parts):
            parent = descriptors[-1]
            final = index == len(parts) - 1
            try:
                fd = os.open(part, flags, dir_fd=parent)
            except FileNotFoundError:
                if verify_only or os.fstat(parent).st_uid != uid:
                    return False
                if not approved:
                    if not ui.confirm("Preparar sesión GitHub", [
                            "Project OS crea el directorio nativo de gh con permisos privados (0700).",
                            "No crea otra sesión ni almacén de tokens."]):
                        return False
                    approved = True
                try:
                    os.mkdir(part, mode=0o700, dir_fd=parent)
                except FileExistsError:
                    pass
                fd = os.open(part, flags, dir_fd=parent)
            descriptors.append(fd)
            info = os.fstat(fd)
            if final:
                if info.st_uid != uid:
                    raise PermissionError("Foreign gh configuration directory")
            elif (info.st_uid not in (0, uid)
                  or (info.st_mode & 0o022 and not
                      (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
                raise PermissionError("Unsafe gh configuration parent")
        fd = descriptors[-1]
        # Check path identity before changing a directory, not just its name.
        for index, part in enumerate(parts):
            named = os.stat(part, dir_fd=descriptors[index], follow_symlinks=False)
            opened = os.fstat(descriptors[index + 1])
            if (named.st_dev, named.st_ino) != (opened.st_dev, opened.st_ino):
                raise PermissionError("gh configuration directory changed")
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            if verify_only:
                return False
            if not approved and not ui.confirm("Proteger sesión GitHub", [
                    "Project OS restringe el directorio nativo de gh a su propietario (0700).",
                    "No cambia credenciales ni permisos de otros archivos."]):
                return False
            os.fchmod(fd, 0o700)
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            raise PermissionError("gh configuration mode unconfirmed")
        # Existing entries could have been planted while this directory was
        # writable. Refuse unsafe credential or CLI configuration files.
        for filename, forbidden in (("config.yml", 0o022), ("hosts.yml", 0o077)):
            try:
                info = os.stat(filename, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                if filename == "hosts.yml":
                    return not verify_only
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                    or info.st_nlink != 1 or info.st_mode & forbidden):
                raise PermissionError("Unsafe gh configuration file")
        return True
    except (OSError, ValueError):
        if ui is not None:
            ui.show("Git y GitHub", [
                "Project OS no pudo preparar la configuración nativa de forma segura.",
                "Comprueba GH_CONFIG_DIR/XDG_CONFIG_HOME: directorio propio fuera de Git, hosts.yml privado y config.yml seguro.",
                "No se copiaron ni reemplazaron credenciales."])
        return False
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


INFISICAL_MACHINE_KEYS = ("INFISICAL_DOMAIN", "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
                          "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET")


def infisical_machine_path(home=None):
    # One private file of native CLI environment inputs, not a token cache,
    # provider policy, service, or per-project binding.
    return (Path.home() if home is None else home) / ".config/project-os/infisical-machine.env"


def infisical_domain(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or parts.username
                or parts.password or parts.query or parts.fragment
                or parts.path not in ("", "/") or any(c.isspace() for c in value)):
            return None
        if parts.port is not None and not 0 < parts.port <= 65535:
            return None
        return "https://" + parts.netloc
    except ValueError:
        return None


def infisical_credential(value):
    return bool(value and len(value) <= 2048 and value.isascii()
                and all(32 < ord(c) < 127 for c in value))


def private_infisical_machine(*, home=None):
    """Return a safe existing path, without reading credentials."""
    path = infisical_machine_path(home)
    if not os.path.lexists(path):
        return None
    if not owned_directory(path.parent) or any(os.path.lexists(p / ".git") for p in path.parents):
        raise PermissionError("Unsafe Infisical configuration directory")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 16384):
        raise PermissionError("Unsafe Infisical configuration file")
    return path


def read_infisical_machine(*, home=None):
    path = private_infisical_machine(home=home)
    if path is None:
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 16384):
            raise PermissionError("Unsafe Infisical configuration file")
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("Invalid Infisical configuration")
    values = {}
    for line in raw.decode("utf-8").splitlines():
        fields = shlex.split(line)
        if len(fields) != 1:
            raise ValueError("Invalid Infisical configuration")
        key, sep, value = fields[0].partition("=")
        if not sep or key not in INFISICAL_MACHINE_KEYS or key in values:
            raise ValueError("Invalid Infisical configuration")
        values[key] = value
    if (set(values) != set(INFISICAL_MACHINE_KEYS)
            or infisical_domain(values["INFISICAL_DOMAIN"]) != values["INFISICAL_DOMAIN"]
            or not all(infisical_credential(values[key]) for key in INFISICAL_MACHINE_KEYS[1:])):
        raise ValueError("Invalid Infisical configuration")
    return values


def save_infisical_machine(values, *, home=None):
    path = infisical_machine_path(home)
    if any(os.path.lexists(p / ".git") for p in path.parents):
        raise PermissionError("Infisical configuration must be outside Git")
    if not owned_directory(path.parent, create=True):
        raise PermissionError("Unsafe Infisical configuration directory")
    private_infisical_machine(home=home)  # Refuse unsafe metadata; explicit repair may replace malformed contents.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".infisical-", delete=False) as stream:
        candidate = Path(stream.name)
        try:
            for key in INFISICAL_MACHINE_KEYS:
                stream.write(key + "=" + shlex.quote(values[key]) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(candidate, path)
        finally:
            candidate.unlink(missing_ok=True)


def infisical_machine_login(values, root):
    args = ["infisical", "login", "--method=universal-auth", "--silent", "--plain",
            "--domain", values["INFISICAL_DOMAIN"]]
    # The pinned CLI returns an access token on stdout. Never expose or save
    # that output. Credentials are scoped to this one subprocess.
    env = {**native_environment(args), **values}
    try:
        result = subprocess.run(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=30, check=False)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# Installation-wide Netlify secret locator, not a project binding or
# token cache. The existing Universal Auth inputs remain the only machine login.
def netlify_reference_path():
    return infisical_machine_path().with_name("netlify-infisical.json")


def validate_netlify_reference(data):
    if (not isinstance(data, dict) or set(data) != {"project_id", "environment"}
            or not isinstance(data["project_id"], str)
            or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", data["project_id"])
            or not isinstance(data["environment"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", data["environment"])):
        raise ValueError("NETLIFY_REFERENCE_INVALID")
    return data


def private_netlify_reference():
    path = netlify_reference_path()
    if not os.path.lexists(path):
        return None
    if not owned_directory(path.parent) or any(os.path.lexists(p / ".git") for p in path.parents):
        raise PermissionError("NETLIFY_REFERENCE_UNSAFE")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        raise PermissionError("NETLIFY_REFERENCE_UNSAFE")
    return path


def read_netlify_reference():
    path = private_netlify_reference()
    if path is None:
        return None
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 4096):
            raise PermissionError("NETLIFY_REFERENCE_UNSAFE")
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("NETLIFY_REFERENCE_INVALID")
    return validate_netlify_reference(json.loads(raw))


def save_netlify_reference(data):
    validate_netlify_reference(data)
    path = netlify_reference_path()
    if any(os.path.lexists(p / ".git") for p in path.parents) or not owned_directory(path.parent, create=True):
        raise PermissionError("NETLIFY_REFERENCE_UNSAFE")
    # Validate metadata without preventing explicit repair of malformed JSON.
    private_netlify_reference()
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".netlify-", delete=False) as stream:
        candidate = Path(stream.name)
        try:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(candidate, path)
        finally:
            candidate.unlink(missing_ok=True)


def infisical_json(domain, endpoint, *, payload=None, token=None):
    # Use the configured HTTPS origin; do not follow redirects with credentials.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(domain + endpoint,
        data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=20) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("INFISICAL_RESPONSE_INVALID")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("INFISICAL_RESPONSE_INVALID")
        return data
    except urllib.error.HTTPError as exc:
        # Do not propagate remote body, URLs, or credential-bearing exceptions.
        raise ValueError("INFISICAL_HTTP_" + str(exc.code)) from None
    except (OSError, ValueError):
        raise ValueError("INFISICAL_REQUEST_FAILED") from None


def infisical_access(*, values=None):
    values = read_infisical_machine() if values is None else values
    if not values:
        raise ValueError("INFISICAL_MACHINE_UNCONFIGURED")
    domain = values["INFISICAL_DOMAIN"]
    auth = infisical_json(domain, "/api/v1/auth/universal-auth/login", payload={
        "clientId": values["INFISICAL_UNIVERSAL_AUTH_CLIENT_ID"],
        "clientSecret": values["INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET"]})
    access = auth.get("accessToken")
    if not isinstance(access, str) or not infisical_credential(access):
        raise ValueError("INFISICAL_AUTH_UNCONFIRMED")
    return domain, access


def netlify_secret_record(reference, session, *, view_value=False):
    validate_netlify_reference(reference)
    domain, access = session
    query = urlencode({"projectId": reference["project_id"], "environment": reference["environment"],
                       "secretPath": "/", "viewSecretValue": str(view_value).lower()})
    response = infisical_json(domain, "/api/v4/secrets/NETLIFY_AUTH_TOKEN?" + query, token=access)
    secret = response.get("secret")
    if not isinstance(secret, dict) or secret.get("secretKey") != "NETLIFY_AUTH_TOKEN":
        raise ValueError("NETLIFY_SECRET_UNAVAILABLE")
    return secret


def netlify_secret(reference):
    secret = netlify_secret_record(reference, infisical_access(), view_value=True)
    if secret.get("secretValueHidden") is True:
        raise ValueError("NETLIFY_SECRET_UNAVAILABLE")
    value = secret.get("secretValue")
    if (not isinstance(value, str) or not infisical_credential(value)
            or value == "<hidden-by-infisical>"):
        raise ValueError("NETLIFY_SECRET_UNAVAILABLE")
    return value


def netlify_command(args, *, reference=None, verify=False):
    """Only the selected Netlify subprocess receives the managed Infisical secret."""
    try:
        reference = read_netlify_reference() if reference is None else reference
        if reference is None:
            raise ValueError("NETLIFY_REFERENCE_UNCONFIGURED")
        if not verify and (not args or args[0] in {"login", "logout", "switch"} or any(
                arg == "--auth" or arg.startswith("--auth=") or arg == "--debug" for arg in args)):
            return 2
        token = netlify_secret(reference)
        env = native_environment(["netlify"])
        # Machine identity inputs are not needed by Netlify or its children.
        for key in (*INFISICAL_MACHINE_KEYS, "INFISICAL_TOKEN", "INFISICAL_UNIVERSAL_AUTH_ACCESS_TOKEN"):
            env.pop(key, None)
        env["NETLIFY_AUTH_TOKEN"] = token
        if verify:
            # No project-local configuration, interactive prompts or raw identity output.
            with tempfile.TemporaryDirectory() as directory:
                result = subprocess.run(["netlify", "api", "getCurrentUser"], cwd=directory,
                    env={**env, "CI": "true"}, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=25, check=False)
            identity = json.loads(result.stdout) if result.returncode == 0 else None
            return 0 if isinstance(identity, dict) and bool(identity.get("id")) else 1
        # An explicit native command, not a generic shell, global injection or fallback.
        return subprocess.run(["netlify", *args], env=env, check=False).returncode
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        if not verify:
            print("NETLIFY_ACCESS_UNCONFIRMED: revisa la referencia y ejecuta project-os-v3 netlify --verify", file=sys.stderr)
        return 1


def netlify_status():
    """Report only the managed Infisical authentication, never external sessions."""
    try:
        reference = read_netlify_reference()
    except (OSError, ValueError):
        return "No verificado"
    if reference is None:
        return "Sin configurar"
    return "Identidad verificada" if netlify_command([], reference=reference, verify=True) == 0 else "No verificado"


def infisical_projects(session):
    domain, access = session
    projects = []
    offset = 0
    while True:
        response = infisical_json(domain, "/api/v1/projects?" + urlencode({
            "type": "secret-manager", "limit": 25, "offset": offset}), token=access)
        page = response.get("projects")
        if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
            raise ValueError("INFISICAL_PROJECTS_UNCONFIRMED")
        total = response.get("totalCount")
        if type(total) is not int or total < 0:
            raise ValueError("INFISICAL_PROJECTS_UNCONFIRMED")
        projects.extend(page)
        ids = [item.get("id") for item in projects]
        if any(not isinstance(value, str) for value in ids) or len(set(ids)) != len(ids):
            raise ValueError("INFISICAL_PROJECTS_UNCONFIRMED")
        if len(projects) == total:
            return projects
        if not page or len(projects) > total:
            raise ValueError("INFISICAL_PROJECTS_UNCONFIRMED")
        offset += len(page)
        if offset > 1000:
            raise ValueError("INFISICAL_PROJECT_LIST_TOO_LARGE")


def select_netlify_project(ui, session):
    domain, access = session
    projects = infisical_projects(session)
    choices = [(i, str(project.get("name") or project.get("slug") or "Proyecto"))
               for i, project in enumerate(projects)]
    choice = ui.menu("Proyecto Infisical", choices + [
        ("create", "Crear proyecto — Secret Manager"), ("back", "Volver")])
    if choice in (None, "back"):
        return None
    if choice == "create":
        name = ui.entry("Nombre del proyecto", default="project-os-v3")
        if not name:
            return None
        matches = [item for item in infisical_projects(session)
                   if name.casefold() in (str(item.get("name", "")).casefold(), str(item.get("slug", "")).casefold())]
        if matches:
            ui.show("Infisical", ["Ya existe un proyecto con ese nombre o slug. Selecciónalo; no se creó otro."])
            return None
        if not ui.confirm("Crear proyecto Infisical", [
                "Instancia: " + domain, "Proyecto: " + name,
                "Crea un Secret Manager con entornos predeterminados en la organización de la Machine Identity.",
                "No modifica roles, facturación ni otros proyectos."]):
            return None
        # Create only, never upsert. Do not retry an uncertain remote mutation.
        try:
            response = infisical_json(domain, "/api/v1/projects", token=access, payload={
                "projectName": name, "type": "secret-manager", "shouldCreateDefaultEnvs": True})
            project = response.get("project")
        except (OSError, ValueError):
            ui.show("Infisical", ["Creación no confirmada. Revisa la lista o el dashboard antes de reintentar.",
                                  domain])
            return None
        if not isinstance(project, dict) or not project.get("id"):
            ui.show("Infisical", ["Proyecto no confirmado. Revisa el dashboard antes de reintentar.", domain])
            return None
    else:
        project = projects[choice]
    environments = project.get("environments")
    if not isinstance(environments, list):
        raise ValueError("INFISICAL_ENVIRONMENTS_UNCONFIRMED")
    envs = [(item["slug"], str(item.get("name") or item["slug"]) + " (" + item["slug"] + ")")
            for item in environments if isinstance(item, dict) and isinstance(item.get("slug"), str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", item["slug"])]
    if not envs:
        raise ValueError("INFISICAL_ENVIRONMENTS_UNCONFIRMED")
    environment = ui.menu("Entorno de Infisical", envs + [("back", "Volver")],
                          focus="dev" if any(key == "dev" for key, _ in envs) else envs[0][0])
    if environment in (None, "back"):
        return None
    return validate_netlify_reference({"project_id": project.get("id"), "environment": environment})


def prepare_netlify_secret(ui, reference, session):
    """Only create on explicit 404; never change an existing secret value."""
    domain, access = session
    try:
        netlify_secret_record(reference, session)
        return True
    except ValueError as exc:
        if str(exc) != "INFISICAL_HTTP_404":
            raise
    if not ui.confirm("Preparar NETLIFY_AUTH_TOKEN", [
            "Proyecto: " + reference["project_id"], "Entorno: " + reference["environment"] + " · raíz /",
            "Crea solo una variable compartida vacía. No sustituye ni elimina valores existentes."]):
        return False
    try:
        response = infisical_json(domain, "/api/v4/secrets/NETLIFY_AUTH_TOKEN", token=access, payload={
            "projectId": reference["project_id"], "environment": reference["environment"],
            "secretPath": "/", "secretValue": "", "type": "shared"})
        if response.get("approval"):
            ui.show("Infisical", ["Solicitud de creación pendiente de aprobación nativa."])
            return False
    except (OSError, ValueError):
        # A concurrent create or a lost response can mean the key exists.
        # Observe it once; never repeat the POST or use an update.
        pass
    try:
        netlify_secret_record(reference, session)
        return True
    except (OSError, ValueError):
        ui.show("Infisical", ["Variable no confirmada. Comprueba permisos o estado en el dashboard antes de reintentar."])
        return False


def configure_netlify_reference(ui, *, root, reconnect=False):
    try:
        try:
            previous = read_netlify_reference()
        except ValueError:
            previous = None  # Explicit repair may replace malformed private JSON.
        if previous and not reconnect and netlify_command([], reference=previous, verify=True) == 0:
            ui.show("Netlify", ["Identidad verificada. Se reutilizó la configuración existente."])
            return True
        try:
            session = infisical_access()
        except (OSError, ValueError) as exc:
            if str(exc) not in {"INFISICAL_MACHINE_UNCONFIGURED", "INFISICAL_AUTH_UNCONFIRMED",
                                "INFISICAL_HTTP_401", "INFISICAL_HTTP_403"}:
                raise
            if not ui.confirm("Conectar Infisical", [
                    "Netlify requiere una Machine Identity con acceso a NETLIFY_AUTH_TOKEN.",
                    "Si es necesario, reemplaza la Machine Identity local usando Universal Auth.",
                    "No cambia roles ni la sesión de usuario; otras referencias pueden depender de esta identidad."]):
                return False
            if not prepare_native_tool("Infisical", NATIVE["Infisical"], ui,
                                       run=lambda args: probe(args, cwd=root),
                                       launch=lambda args: execute(args, cwd=root), which=shutil.which):
                return False
            if configure_infisical(ui, root, lambda args: execute(args, cwd=root), machine_only=True) != "machine":
                return False
            session = infisical_access()
        domain, _ = session
        reference = previous
        if previous:
            choice = ui.menu("Proyecto Infisical", [
                ("reuse", "Reutilizar referencia actual — " + previous["environment"]),
                ("select", "Elegir o crear otro proyecto"), ("back", "Volver")])
            if choice in (None, "back"):
                return False
            if choice == "select":
                reference = None
        if reference is None:
            reference = select_netlify_project(ui, session)
        if reference is None:
            return False
        if not ui.confirm("Configurar Netlify", [
                "Proyecto: " + reference["project_id"], "Entorno: " + reference["environment"],
                "Consulta únicamente NETLIFY_AUTH_TOKEN en la raíz. Solo se conserva la referencia privada.",
                "No modifica la sesión nativa de Netlify."]):
            return False
        if not prepare_netlify_secret(ui, reference, session):
            return False
        # Reuse valid values without asking the operator to copy or rotate them.
        ok = netlify_command([], reference=reference, verify=True) == 0
        if not ok:
            # Persist a pending locator only if there is no prior configuration.
            # Switching away from an existing locator requires successful verification.
            if previous is None:
                save_netlify_reference(reference)
            if not ui.guide("Completar autenticación Netlify", [
                    "Si falta el PAT o está rechazado, genera uno: https://app.netlify.com/user/applications#personal-access-tokens",
                    "Abre el proyecto en Infisical: " + domain + "/project/" + reference["project_id"] + "/settings",
                    "En Secrets selecciona " + reference["environment"] + " y la raíz /.",
                    "Conserva un PAT válido; ante un fallo de conexión, vuelve a verificar sin cambiarlo. Guarda el PAT solo en NETLIFY_AUTH_TOKEN.",
                    "Continuar vuelve a consultar el acceso real; Volver conserva la configuración anterior o pendiente."]):
                return False
            ok = netlify_command([], reference=reference, verify=True) == 0
        if not ok:
            ui.show("Netlify", ["Acceso no confirmado. Comprueba el PAT, los permisos y la conexión; puedes reanudar."])
            return False
        save_netlify_reference(reference)
    except (OSError, ValueError, TypeError, KeyError):
        ui.show("Netlify", ["Operación no confirmada. Comprueba acceso, proyecto, entorno y configuración privada. No se modificaron roles ni sesiones nativas."])
        return False
    ui.show("Netlify", ["Identidad remota verificada mediante Infisical.",
                        "Usa project-os-v3 netlify para operar desde el terminal o Bridge."])
    return True


def disconnect_netlify_reference(ui):
    if not ui.confirm("Retirar referencia Infisical de Netlify", [
            "Elimina solo la referencia local. No elimina el secreto, no revoca el token ni cierra sesiones nativas."]):
        return False
    try:
        path = private_netlify_reference()
        if path is not None:
            path.unlink()
    except (OSError, ValueError):
        ui.show("Netlify", ["No se confirmó la retirada de la referencia."])
        return False
    return True


def infisical_user_verified(run):
    code, output = run(["infisical", "login", "status", "--json"])
    try:
        sessions = json.loads(output)["sessions"]
        return code == 0 and any(
            item.get("principalType") == "user"
            and item.get("status") == "authenticated"
            and item.get("verification", {}).get("state") == "verified"
            for item in sessions)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def configure_infisical(ui, root, launch, *, run=None, reuse=False, machine_only=False):
    method = "machine" if machine_only else ui.menu("Autenticación Infisical", [
        ("browser", "Usuario — Navegador / SSO (incluye cuentas sociales)"),
        ("machine", "Machine Identity — Universal Auth"),
        ("interactive", "Usuario — Credenciales en la CLI"), ("back", "Volver")],
        descriptions=PROVIDER_GUIDANCE["Infisical"])
    if method in (None, "back"):
        return None
    if method != "machine":
        if reuse and run is not None and infisical_user_verified(run):
            return "user"
        if not ui.confirm("Autenticar usuario Infisical", [
                "Completa el consentimiento en la CLI o navegador oficial.",
                "La sesión de usuario puede cambiar; la Machine Identity no se reemplaza."]):
            return None
        if launch(["infisical", "login"] + (["-i"] if method == "interactive" else [])):
            getattr(ui, "command_result", ui.show)("Infisical", ["Autenticación de usuario interrumpida o fallida."])
            return None
        return "user"
    try:
        private_infisical_machine()
        if reuse:
            try:
                values = read_infisical_machine()
            except ValueError:
                values = None  # An explicitly confirmed setup can replace malformed private inputs.
            if values is not None and infisical_machine_login(values, root):
                ui.show("Infisical", ["Machine Identity existente verificada; no se modificó."])
                return "machine"
    except OSError:
        ui.show("Infisical", ["La configuración local de Machine Identity no es segura. No se reemplazó."])
        return None
    region = ui.menu("Instancia Infisical", [
        ("https://app.infisical.com", "Cloud US"),
        ("https://eu.infisical.com", "Cloud EU"),
        ("custom", "Instancia propia HTTPS"), ("back", "Volver")],
        descriptions=["Usa la misma instancia donde existe la Machine Identity.",
                      "Universal Auth debe estar habilitado; prepara Client ID y Client Secret."])
    if region in (None, "back"):
        return None
    domain = infisical_domain(ui.entry("URL HTTPS de la instancia") if region == "custom" else region)
    if not domain:
        ui.show("Infisical", ["URL HTTPS inválida; no se enviaron credenciales."])
        return None
    client_id = ui.entry("Universal Auth Client ID (vacío cancela)", secret=True)
    secret = ui.entry("Universal Auth Client Secret (vacío cancela)", secret=True)
    if not all(infisical_credential(value) for value in (client_id, secret)):
        ui.show("Infisical", ["Credenciales incompletas o inválidas; no se guardaron cambios."])
        return None
    values = dict(zip(INFISICAL_MACHINE_KEYS, (domain, client_id, secret)))
    if not ui.confirm("Configurar Machine Identity", [
            "La CLI autenticará la identidad en " + domain + ".",
            "Si funciona, Project OS guardará únicamente los inputs nativos en un archivo 0600 del usuario.",
            "No se guarda un token ni se alteran las sesiones de usuario o el entorno global."]):
        return None
    if not infisical_machine_login(values, root):
        ui.show("Infisical", ["Universal Auth no confirmado. Revisa dominio y credenciales; se conserva la configuración anterior."])
        return None
    save_infisical_machine(values)
    ui.show("Infisical", ["Machine Identity autenticada. La CLI puede renovar el acceso cuando lo necesite.",
                         "Consulta el uso nativo en local-bridge/WSL-VALIDATION.md."])
    return "machine"


def native_session_state(name, provider):
    if name == "ADB":
        return "Consulta los dispositivos con Verificar."
    if name == "GitHub CLI" and not prepare_native_gh(None, verify_only=True):
        return "Configuración privada o sesión pendiente"
    if name == "Infisical":
        user = "Usuario verificado" if infisical_user_verified(probe) else "Usuario no confirmado"
        try:
            machine = "Machine Identity guardada" if private_infisical_machine() else "Machine Identity sin configurar"
        except OSError:
            machine = "Machine Identity no verificable"
        return user + " · " + machine
    return "Sesión verificada" if probe(list(provider["verify"]))[0] == 0 else "Sesión no confirmada"


def provider_directory():
    return Path.home() / ".local/share/project-os-v3/providers"


def use_service_environment(*, run=probe):
    """Use the user manager's tool paths and native session locations in the TUI."""
    if sys.platform != "linux":
        return
    manager = "org.freedesktop.systemd1"
    code, output = run(["/usr/bin/busctl", f"--address=unix:path=/run/user/{os.getuid()}/bus",
                        "--json=short", "get-property", manager, "/org/freedesktop/systemd1",
                        manager + ".Manager", "Environment"])
    if code:
        return
    try:
        result = json.loads(output)
        if result["type"] != "as" or not isinstance(result["data"], list):
            return
        values = dict(entry.split("=", 1) for entry in result["data"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return
    # Keep only the variables used by the Bridge. Never forward manager tokens
    # or evaluate its values as shell input.
    for name in ("PATH", "GH_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                 "CODEX_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT", "JAVA_HOME"):
        if values.get(name):
            os.environ[name] = values[name]
        else:
            os.environ.pop(name, None)


def activate_native_paths(kit=None):
    if sys.platform != "linux":
        return
    root = provider_directory()
    managed = tuple(root / entry for entry in MANAGED_TOOL_PATHS)
    paths = ([str(path) for path in managed if owned_directory(path)]
             if owned_directory(root, private=True) else [])
    native = [entry for entry in os.get_exec_path() if os.path.isabs(entry)]
    fallback = (str(Path.home() / ".local/bin"), "/usr/local/bin", "/usr/bin", "/bin")
    entries = [*paths, *native, *fallback]
    if kit is not None:
        client_bin = str(kit / "local-bridge/.venv/bin")
        entries = [entry for entry in entries if entry != client_bin] + [client_bin]
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys(entries))
    for variable, directory, executable in TOOLCHAIN_ENV:
        location = root / directory
        if owned_directory(location) and (location / executable).is_file():
            os.environ[variable] = str(location)
        elif os.environ.get(variable) == str(location):
            os.environ.pop(variable, None)


MANAGED_TOOL_PATHS = ("aws/bin", "oci/bin", "gcloud/bin", "node/bin", "npm/bin", "supabase", "flutter/bin", "jdk/bin",
                      "android/cmdline-tools/latest/bin", "android/platform-tools", "gradle/bin")
TOOLCHAIN_ENV = (("JAVA_HOME", "jdk", "bin/javac"),
                 ("ANDROID_HOME", "android", "cmdline-tools/latest/bin/sdkmanager"),
                 ("ANDROID_SDK_ROOT", "android", "cmdline-tools/latest/bin/sdkmanager"))


def build_toolchains():
    """Load the adjacent administration helpers without shadowing stdlib select."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("project_os_toolchains",
                                                  Path(__file__).with_name("build_toolchains.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
            if tool == "node":
                marker = source / ".project-os-toolchain.json"
                fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w") as stream:
                    json.dump({"tool": tool, "version": "v" + NODE_VERSION, "sha256": expected, "url": url}, stream)
                source.chmod(0o700)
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
        match = re.fullmatch(r"v([0-9]+)\.([0-9]+)\.([0-9]+)", version.strip())
        minimum = provider["node_min"]
        minimum = (minimum, 0, 0) if isinstance(minimum, int) else minimum
        return (not rc and bool(match) and tuple(map(int, match.groups())) >= minimum
                and run(["npm", "--version"])[0] == 0)

    if not compatible() and (not install_release("node", ui, launch) or not compatible()):
        return False
    if platform.system() != "Linux" or os.getuid() == 0:
        return False
    prefix = provider_directory() / "npm"
    registry = "https://registry.npmjs.org"
    command = ["npm", "install", "--global", "--prefix", str(prefix), "--engine-strict",
               "--registry", registry, provider["package"]]
    if not ui.confirm("Instalar " + provider["tool"], [" ".join(command)]):
        return False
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
        return rc == 0 and "device" in states
    if name == "GitHub CLI" and not prepare_native_gh(ui, verify_only=True):
        ui.show(name, ["Configuración privada o sesión pendiente. Usa Configurar o Reconectar."])
        return False
    if name == "Infisical":
        user_ok = infisical_user_verified(run)
        try:
            values = read_infisical_machine()
        except (OSError, ValueError):
            ui.show(name, ["Usuario: " + ("verificado" if user_ok else "no confirmado"),
                           "Machine Identity: configuración local no verificable."])
            return user_ok
        machine_ok = values is not None and infisical_machine_login(values, root)
        ui.show(name, ["Usuario: " + ("verificado" if user_ok else "no confirmado"),
                       "Machine Identity: " + ("verificada" if machine_ok else
                                                "no confirmada" if values else "sin configurar")])
        return user_ok or machine_ok
    ok = run(list(provider["verify"]))[0] == 0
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
    if name == "Infisical" and os.path.lexists(infisical_machine_path()):
        method = ui.menu("Desconectar Infisical", [
            ("machine", "Retirar Machine Identity local"), ("user", "Cerrar sesión de usuario"),
            ("back", "Volver")])
        if method in (None, "back"):
            return False
        if method == "machine":
            if not ui.confirm("Retirar Machine Identity", [
                    "Elimina los inputs de Universal Auth guardados por Project OS.",
                    "No revoca las credenciales en el proveedor ni cierra la sesión de usuario."]):
                return False
            try:
                path = private_infisical_machine()
                if path is not None:
                    path.unlink()
            except OSError:
                ui.show(name, ["Configuración Machine Identity insegura o no retirada; no se confirmó la desconexión."])
                return False
            ui.show(name, ["Configuración Machine Identity retirada. Revocación remota no realizada."])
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
            "No se eliminan proyectos ni se modifican permisos del Bridge.",
            *(["Firebase logout sin correo cierra todas las cuentas CLI guardadas del agente."]
              if name == "Firebase" else [])]):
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


def prepare_native_tool(name, provider, ui, *, run, launch, which):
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
                return False
            ok = launch(list(command)) == 0
        else:
            ok = False
        if not ok or native_detect(provider, run=run, which=which) != "Instalado":
            ui.show(name, ["Instalación pendiente o binario fuera del PATH. Puedes reanudar desde Integraciones."])
            return False
    elif status != "Instalado":
        ui.show(name, ["Repara la versión en el PATH antes de autenticar."])
        return False
    return True


def native_setup(name, provider, ui, *, root, run=None, launch=None, which=shutil.which, edit=False, reconnect=None):
    if run is None:
        run = lambda args: probe(args, cwd=root)
    if launch is None:
        launch = lambda args: execute(args, cwd=root)
    if not prepare_native_tool(name, provider, ui, run=run, launch=launch, which=which):
        return
    if name == "Git":
        current_name, current_email = git_identity(run)
        if edit or not (valid_git_name(current_name) and valid_git_email(current_email)):
            return edit_git_identity(ui, run, launch)
        return native_verify(name, provider, ui, root=root, run=run)
    if name == "ADB":
        endpoint = ui.entry("Dispositivo TCP host:puerto (vacío para verificar USB o transporte actual)")
        if endpoint:
            if (not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]):[0-9]{1,5}", endpoint)
                    or not 1 <= int(endpoint.rsplit(":", 1)[1]) <= 65535):
                ui.show(name, ["Dirección TCP inválida."])
                return False
            if launch(["adb", "connect", endpoint]):
                return False
        return native_verify(name, provider, ui, root=root, run=run, which=which)
    # Prepare before reading/authenticating the native session. A selected
    # setup/repair can create or tighten the directory; Verify never does.
    if name == "GitHub CLI" and not prepare_native_gh(ui, approved=True):
        return False
    if name == "Infisical":
        method = configure_infisical(ui, root, launch, run=run, reuse=not edit)
        if method == "machine":
            return True
        if method is None:
            return False
        ok = infisical_user_verified(run)
        ui.show(name, ["Autenticación verificada. El acceso depende del recurso nativo." if ok else
                       "No se confirmó la sesión de usuario. Revisa la conectividad o reconecta."])
        return ok
    verify = list(provider["verify"])
    initially_authenticated = run(verify)[0] == 0
    if reconnect is None:
        reconnect = True
    needs_login = (edit and reconnect) or not initially_authenticated
    if needs_login:
        if not ui.confirm("Editar configuración" if edit else "Autenticar " + name,
                          ["Completa el consentimiento en la CLI o navegador oficial.",
                           "La sesión nativa puede cambiar; el proveedor puede no conservarla si falla el proceso.",
                           "No se garantiza rollback de la sesión nativa. Verifica el resultado antes de operar.",
                           *(["Git HTTPS reutilizará esta sesión y configurará su helper global. Project OS prepara los permisos del directorio nativo."] if name == "GitHub CLI" else [])]):
            return
        login = list(provider["login"])
        if edit and name == "Firebase":
            login.append("--reauth")
        if edit and run([*(login[:3] if name == "GitHub CLI" else login), "--help"])[0]:
            ui.show(name, ["La versión instalada no confirma el flujo de reconexión."])
            return False
        if launch(login):
            getattr(ui, "command_result", ui.show)(name, ["Autenticación interrumpida o fallida."])
            return
        if name == "GitHub CLI" and not prepare_native_gh(ui, approved=True):
            return False
    authenticated = run(verify)[0] == 0 if needs_login else initially_authenticated
    if authenticated:
        if name == "GitHub CLI" and not prepare_native_gh(ui, verify_only=True):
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
        info = receipt.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            return None
        installed = json.loads(receipt.read_text(encoding="utf-8"))
        sha = installed["sha"]
        if (set(installed) != {"sha", "wheel_sha256"} or not re.fullmatch(r"[0-9a-f]{40}", sha)
                or not re.fullmatch(r"[0-9a-f]{64}", installed["wheel_sha256"])):
            return None
        if not reviewed_checkout(root, sha, run):
            # A compatible rollback restores the wheel while retaining the
            # clean integrated Git objects needed to read their methodology.
            prefix = ["git", "-C", str(root)]
            code, head = run(prefix + ["rev-parse", "HEAD"])
            if (code or not reviewed_checkout(root, head.strip(), run)
                    or run(prefix + ["merge-base", "--is-ancestor", sha, head.strip()])[0]):
                return None
            schema = "local-bridge/src/project_os_bridge/core.py"
            for revision in (sha, head.strip()):
                code, source = run(prefix + ["show", revision + ":" + schema])
                if code or "PRODUCTION_STATE_SCHEMA = 1" not in source.splitlines():
                    return None
        return python
    except (OSError, ValueError, KeyError, TypeError):
        return None


def bridge_query(python, instance, *args, run=probe):
    rc, output = run([str(python), "-I", "-m", "project_os_bridge.admin",
                      "--root", str(instance), *args], timeout=5 if "--snapshot" in args else 60)
    if rc:
        return None
    try:
        return json.loads(output)
    except ValueError:
        return None


def bridge_action(python, instance, *args, launch=execute):
    return launch([str(python), "-I", "-m", "project_os_bridge.admin",
                   "--root", str(instance), *args])


def bridge_local(root, instance, *args, run=probe):
    # Use the TUI's own interpreter and the fixed checkout source for local
    # withdrawal. Installed-wheel checks still gate runtime operations.
    bootstrap = ("import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
                 "runpy.run_module('project_os_bridge.admin', run_name='__main__')")
    status = args == ("status",)
    local_only = ("--local-only",) if status else ()
    rc, output = run([sys.executable, "-I", "-B", "-c", bootstrap, str(root / "local-bridge/src"),
                      "--root", str(instance), *local_only, *args], timeout=10 if status else None)
    try:
        result = json.loads(output)
        return rc, result if isinstance(result, dict) else {}
    except ValueError:
        return rc, {}


def bridge_local_diagnostics(root, instance, section, *, run=probe):
    bootstrap = ("import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
                 "runpy.run_module('project_os_bridge.diagnostics', run_name='__main__')")
    rc, output = run([sys.executable, "-I", "-B", "-c", bootstrap,
                      str(root / "local-bridge/src"), "--root", str(instance),
                      "--local-only", "--section", section], timeout=15)
    try:
        result = json.loads(output)
        return result[0] if not rc and isinstance(result, list) and len(result) == 1 else None
    except ValueError:
        return None


def account_profiles():
    spec = importlib.util.spec_from_file_location("account_profiles", Path(__file__).with_name("account_profiles.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

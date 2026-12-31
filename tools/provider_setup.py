"""Operator-controlled setup helpers; never execute workflows or enable services."""
import base64
import configparser
from contextlib import contextmanager, nullcontext, suppress
from datetime import datetime, timezone
import fcntl
import http.client
import hashlib
import json
import os
import platform
import re
import shutil
import shlex
import selectors
import socket
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import termios
import time
import unicodedata
import urllib.request
import urllib.error
from urllib.parse import urlsplit, urlencode
import zipfile
from pathlib import Path
from typing import NamedTuple

MODES = ("terminal", "chatgpt", "both")
ORIGIN = "https://github.com/codefusion-repo/project-os-v3.git"

CLOUD_DOCS = {
    "aws": "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html",
    "oci": "https://docs.oracle.com/en-us/iaas/Content/generative-ai/setup-oci-api-auth.htm",
    "gcloud": "https://docs.cloud.google.com/sdk/docs/downloads-versioned-archives",
}
INSTALL_MARKER = ".project-os-installing"
REGISTRY = "https://registry.npmjs.org"
STABLE = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
TUNNEL = {"tool": "tunnel-client", "release": "tunnel-client"}


LAUNCHER_NAME = "luchtar"


def terminal_environment():
    # Keep session locations and the Job binding without forwarding ambient service tokens.
    allowed = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "COLORTERM", "LANG", "TZ",
               "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
               "GH_CONFIG_DIR", "CODEX_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT", "JAVA_HOME",
               "PROJECT_OS_JOB_EVIDENCE", "LUCHTAR_MEMORY_BINDING", "LUCHTAR_METHODOLOGY_VERSION"}
    return {k: v for k, v in os.environ.items() if k in allowed or k.startswith("LC_")}


def native_environment(args):
    tool = Path(args[0]).name
    if tool in {"claude", "agy"}:
        return terminal_environment()
    if tool == "vercel":
        env = installer_environment(Path.home())
        if "--global-config" in args:
            directory = args[args.index("--global-config") + 1]
            env.update(VERCEL_AUTH_CONFIG_DIR=directory, VERCEL_TOKEN_STORAGE="file")
        else:
            for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
                if key in os.environ:
                    env[key] = os.environ[key]
        if args[1:2] == ["api"]:
            # Missing credentials must not start the CLI's agent login flow.
            env["CI"] = "1"
        return env
    if tool == "supabase":
        return {**{key: value for key, value in os.environ.items() if not key.startswith("SUPABASE_")},
                "DO_NOT_TRACK": "1"}
    if tool == "sentry":
        return {**installer_environment(Path.home()), "SENTRY_URL": "https://sentry.io",
                "SENTRY_CLI_NO_TELEMETRY": "1", "SENTRY_CLI_NO_UPDATE_CHECK": "1",
                "SENTRY_CLI_NO_AUTO_REPAIR": "1", "SENTRY_NO_CACHE": "1"}
    if tool == "git" and args[1:2] == ["-C"]:
        return {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
    if tool == "infisical":
        # Ignore the caller's profile and suppress telemetry writes during profile discovery.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("INFISICAL_") and key not in {"LOG_LEVEL", "LOG_FORMAT", "LOG_DESTINATION"}}
        return {**env, "DO_NOT_TRACK": "1"}
    if tool == "aws":
        return aws_environment("default")
    if tool in {"oci", "gcloud"}:
        home = Path.home()
        prefix = "OCI_" if tool == "oci" else "CLOUDSDK_"
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(prefix) and name != "GOOGLE_APPLICATION_CREDENTIALS"}
        if tool == "oci":
            env.update(OCI_CLI_CONFIG_FILE=str(home / ".oci/config"), OCI_CLI_PROFILE="DEFAULT",
                       OCI_CLI_AUTH="api_key")
            for flag, key in (("--profile", "OCI_CLI_PROFILE"), ("--profile-name", "OCI_CLI_PROFILE"),
                              ("--config-file", "OCI_CLI_CONFIG_FILE")):
                if flag in args:
                    env[key] = args[args.index(flag) + 1]
        else:
            env.update(CLOUDSDK_CONFIG=str(home / ".config/gcloud"),
                       CLOUDSDK_CORE_DISABLE_USAGE_REPORTING="true",
                       CLOUDSDK_CORE_DISABLE_FILE_LOGGING="true")
        return env
    credential_overrides = {
        "codex": {"CODEX_API_KEY", "OPENAI_API_KEY"},
        "netlify": {"NETLIFY_AUTH_TOKEN", "NETLIFY_SITE_ID", "NETLIFY_API_HOST", "NETLIFY_API_URL"},
        "firebase": {"GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT", "DEBUG",
                     "FORCE_COLOR", "IS_FIREBASE_MCP", "MONOSPACE_ENV"},
    }
    if tool in credential_overrides:
        # Administrative session actions must not silently select an ambient token or destination.
        # Keep the explicit key exclusions as a second guard on the minimal Codex environment.
        source = terminal_environment() if tool == "codex" else os.environ
        env = {key: value for key, value in source.items() if key not in credential_overrides[tool]}
        if tool == "netlify":
            env["NETLIFY_USE_LEGACY_AUTH_STORAGE"] = "1"
        elif tool == "firebase":
            env = {key: value for key, value in env.items() if not key.startswith("FIREBASE_")}
            # A stored account with unusable OAuth credentials can still fall
            # through to ADC in requireAuth. Limit only these CLI processes.
            env.update(GOOGLE_APPLICATION_CREDENTIALS=os.devnull, NO_COLOR="1")
        return env
    if tool != "gh":
        return None
    # Native gh configuration, not inherited token overrides or debug output.
    return {key: value for key, value in os.environ.items() if key not in {
        "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
        "GH_HOST", "GH_DEBUG", "GH_PROMPT_DISABLED"}}


@contextmanager
def firebase_admin_directory():
    # Firebase searches ancestors. TMPDIR may point into a project.
    with tempfile.TemporaryDirectory(prefix="project-os-firebase-", dir="/tmp") as folder:
        cwd = Path(folder).resolve(strict=True)
        if any((parent / "firebase.json").is_file() for parent in (cwd, *cwd.parents)):
            raise OSError("Firebase project found above the session directory")
        yield cwd


def probe(args, timeout=10, *, cwd=None, env=None, diagnostic=None, detach=False, input_text=None):
    """Return exit status and bounded-use output; never print raw tool output."""
    try:
        # Standalone administrative probes (guide, detection, session state)
        # need the same isolation as a sequence in the integration menu.
        with (firebase_admin_directory() if cwd is None and Path(args[0]).name == "firebase"
              else nullcontext(cwd)) as directory:
            result = subprocess.run(args, stdin=subprocess.DEVNULL if input_text is None else None,
                                    input=input_text, capture_output=True,
                                    text=True, timeout=timeout, check=False, cwd=directory,
                                    env=native_environment(args) if env is None else env,
                                    start_new_session=detach)
        if diagnostic and result.returncode:
            diagnostic(native_failure(result.returncode, result.stderr, tool=Path(args[0]).name))
        return result.returncode, result.stdout
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        if diagnostic:
            diagnostic(subprocess_failure(exc))
        return 1, ""


def native_failure(code, stderr="", *, tool=None):
    # Only fixed categories leave this boundary. Native errors can contain credentials.
    categories = (
        (r"sso session.*(expired|invalid)|unauthorizedssotoken|token for .* does not exist|token has expired and refresh failed",
         "sesión SSO ausente o vencida. Renueva la sesión"),
        (r"when calling the GetRoleCredentials operation", "revisa la asignación de cuenta y rol en Identity Center"),
        (r"No AWS accounts are available to you", "IAM Identity Center sin cuentas disponibles"),
        (r"No roles are available for the account", "IAM Identity Center sin roles disponibles para la cuenta"),
        (r"when calling the ListAccounts operation", "AWS no pudo listar cuentas"),
        (r"when calling the ListAccountRoles operation", "AWS no pudo listar roles"),
        (r"private key passphrase:|missingprivatekeypassphrase", "se requiere el prompt nativo de la clave"),
        (r"could not connect to the endpoint|connectionerror|connection refused|name resolution|ssl validation failed|certificate verify failed",
         "error de red o TLS informado por la CLI"),
        (r"readtimeout|connect timeout|connection timed out|read timed out", "la CLI informó un tiempo de espera agotado"),
        (r"throttlingexception|toomanyrequests|resource_exhausted|quota.exceeded", "límite o cuota informados por la CLI"),
        (r"\bunauthorizedoperation\b", "acceso denegado (UnauthorizedOperation). Revisa la región y los permisos"),
        (r"accessdenied|permission.denied|notauthorizedornotfound|forbidden", "acceso denegado o recurso no visible"),
        (r"expiredtoken|invalidclienttokenid|unrecognizedclient|notauthenticated|invalid_grant|unauthenticated",
         "sesión o credencial rechazada por la CLI"),
        (r"unable to locate credentials|partialcredentials|invalidconfig|invalid configuration|invalidprivatekey|invalid key file|profilenotfound",
         "la CLI indicó un problema de configuración o clave"),
    )
    if tool == "gcloud":
        categories = (
            (r"reauthentication (is needed|failed)|invalid_rapt|invalid_grant|token has been expired or revoked",
             "sesión de Google Cloud vencida o inválida. Usa Reconectar"),
            (r"does not have permission to access", "acceso denegado o recurso no visible"),
        ) + categories
    message = stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr or ""
    category = next((label for pattern, label in categories if re.search(pattern, message, re.I)),
                    "fallo nativo sin categoría confirmada")
    return f"{category} (exit {code})"


def subprocess_failure(exc):
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "tiempo de espera agotado"
    if isinstance(exc, subprocess.CalledProcessError):
        return native_failure(exc.returncode, exc.stderr)
    if isinstance(exc, FileNotFoundError):
        return "archivo o ejecutable requerido no encontrado"
    if isinstance(exc, PermissionError):
        return "permiso local denegado"
    if isinstance(exc, urllib.error.HTTPError):
        return f"descarga rechazada por el servidor (HTTP {exc.code})"
    if isinstance(exc, urllib.error.URLError):
        return "falló la comunicación con el origen"
    return "operación sin confirmar"


def cloud_probe(args, *, run=None, **options):
    diagnostics = []
    code, output = run(args) if run else probe(args, diagnostic=diagnostics.append, **options)
    return code, output, diagnostics[0] if diagnostics else native_failure(code) if code else None


def reviewed_checkout(root, sha, run=probe):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    prefix = ["git", "-C", str(root)]
    code, keys = run(prefix + ["config", "--local", "--name-only", "--list"])
    if code or any(key.startswith(("url.", "include.", "includeif.", "http.", "filter."))
                   for key in keys.lower().splitlines()):
        return False
    for command, expected in (
        (["rev-parse", "--show-toplevel"], str(root)),
        (["rev-parse", "HEAD"], sha),
        (["show-ref", "--verify", "--hash", "refs/project-os/installed-v1"], sha),
        (["config", "--local", "--get-all", "remote.origin.url"], ORIGIN),
        (["status", "--porcelain", "--untracked-files=all"], ""),
    ):
        code, output = run(prefix + command)
        if code or output.strip() != expected:
            return False
    code, tracked = run(prefix + ["ls-files", "-v"])
    if code or any(not row.startswith("H ") for row in tracked.splitlines()):
        return False
    return True


def execute(args, *, cwd=None, env=None, diagnostic=None):
    # Keep native prompts on the terminal. Optional stderr classification stays in memory.
    result = subprocess.run(args, check=False, cwd=cwd, text=bool(diagnostic),
                            stderr=subprocess.PIPE if diagnostic else None,
                            env=native_environment(args) if env is None else env)
    if diagnostic and result.returncode:
        diagnostic(native_failure(result.returncode, result.stderr))
    return result.returncode


def cloud_launch(args, ui, name, stage, next_step, *, cwd=None, launch=None, capture_stderr=True, **options):
    diagnostics = []
    try:
        code = (launch(args, **options) if launch else
                execute(args, cwd=cwd, diagnostic=diagnostics.append if capture_stderr else None, **options))
        if not code:
            return True
        reason = diagnostics[0] if diagnostics else native_failure(code)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        reason = subprocess_failure(exc)
    ui.show(name, [f"{stage}: {reason}.", next_step])
    return False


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
    out("Luchtar — configuración de proveedores de la instalación")
    for name in ("git", "gh", "python3", "codex", "infisical", "vercel", "wrangler", "netlify", "firebase", "sentry", "aws", "oci", "gcloud", "adb", "systemctl"):
        rc, _ = version_output([name, "--version"], run=run)
        out(name + ": " + ("AVAILABLE" if rc == 0 else "UNAVAILABLE_OR_FAILED"))
    if mode in ("terminal", "both"):
        out("Terminal: utiliza un agente autorizado en el checkout; el selector no ejecuta workflows.")
    if mode in ("chatgpt", "both"):
        out("ChatGPT: usa GitHub Connector para trabajo remoto. Local Bridge es opcional.")
        out("En Integraciones → Local Bridge prepara HTTPS y WorkOS y comprueba health autenticado.")
    out("Consulta README.md y local-bridge/WSL-VALIDATION.md.")
    out("AVAILABLE indica que se pudo ejecutar el binario. Verifica la sesión nativa en Integraciones.")
    return 0


# Catalog entries describe the native tool. The same flow drives detection,
# selected setup, verification and repair; none of these steps needs a project.
NATIVE = {
    "Git": {"tool": "git", "verify": ("git", "var", "GIT_AUTHOR_IDENT"),
            "apt": "git"},
    "GitHub CLI": {"tool": "gh", "verify": ("gh", "auth", "status", "--hostname", "github.com"),
                   "login": ("gh", "auth", "login", "--hostname", "github.com", "--web", "--git-protocol", "https"),
                   "logout": ("gh", "auth", "logout", "--hostname", "github.com"),
                   "apt": "gh"},
    "Codex": {"tool": "codex", "verify": ("codex", "login", "status"),
              "login": ("codex", "login"), "logout": ("codex", "logout"), "package": "@openai/codex"},
    "Claude Code": {"tool": "claude", "verify": ("claude", "auth", "status"),
                    "login": ("claude", "auth", "login"), "logout": ("claude", "auth", "logout"),
                    "installer": "https://claude.ai/install.sh"},
    "Antigravity CLI": {"tool": "agy", "verify": ("agy", "--no-server", "login", "--status"),
                        "login": ("agy", "login", "--no-browser"), "logout": ("agy", "logout"),
                        "installer": "https://antigravity.google/cli/install.sh"},
    "Supabase": {"tool": "supabase", "release": "supabase"},
    "Vercel": {"tool": "vercel", "package": "vercel"},
    "Cloudflare": {"tool": "wrangler", "package": "wrangler"},
    "Netlify": {"tool": "netlify", "verify": ("netlify", "api", "getCurrentUser"),
                "login": ("netlify", "login"), "logout": ("netlify", "logout"),
                "package": "netlify-cli"},
    "Firebase": {"tool": "firebase", "verify": ("firebase", "projects:list", "--non-interactive"),
                 "login": ("firebase", "login", "--no-localhost"), "logout": ("firebase", "logout"),
                 "package": "firebase-tools"},
    "Sentry": {"tool": "sentry"},
    "AWS CLI v2": {"tool": "aws"},
    "OCI CLI": {"tool": "oci", "login": ("oci", "setup", "bootstrap")},
    "Google Cloud CLI": {"tool": "gcloud", "login": ("gcloud", "auth", "login")},
    "Infisical": {"tool": "infisical", "verify": ("infisical", "login", "status"),
                  "login": ("infisical", "login"),
                  "package": "@infisical/cli"},
    "ADB": {"tool": "adb", "apt": "adb", "version": "version",
            "help": "Inicia únicamente el emulador autorizado en Windows y utiliza el transporte ya configurado. La detección no concede acceso."},
}

# Administrative navigation only. The terminal can use any native tool.
TERMINAL_AGENTS = ("Claude Code", "Antigravity CLI")
INTEGRATIONS = ("Git y GitHub", "Codex", *TERMINAL_AGENTS, "Local Bridge", "Infisical", "Resend",
                "Google Drive", "Supabase", "Vercel", "Cloudflare", "Netlify", "Firebase", "Sentry",
                "AWS CLI v2", "OCI CLI", "Google Cloud CLI", "Google Play", "ADB")


# Operational guidance, not new actions, grants or authentication flows.
PROVIDER_GUIDANCE = {
    "Git y GitHub": (
        "Autor Git y cuenta de github.com se verifican por separado.",
        "La sesión de mantenimiento se conserva. Agrega las demás cuentas en filas independientes."),
    "Codex": (
        "Configurar prepara la ejecución autónoma en WSL dedicado antes del login opcional.",
        "Verificar consulta la sesión. Comprueba permisos efectivos, modelo y esfuerzo en cada Job."),
    "Claude Code": (
        "Inicia sesión con tu cuenta de Anthropic en el flujo oficial de Claude Code.",
        "El plan gratuito de Claude no incluye acceso a Claude Code."),
    "Antigravity CLI": (
        "Abre el enlace de Google y pega el código únicamente en la terminal de Antigravity.",
        "La cuota depende de tu cuenta y del modelo. Consulta /usage dentro de la CLI."),
    "Local Bridge": (
        "Prepara AuthKit y el usuario dedicado en WorkOS Connect; habilita CIMD.",
        "Resource Indicator: URL MCP pública exacta del conector. Clave runtime del túnel: Read + Use.",
        "Configura OAuth/CIMD en ChatGPT con el dominio AuthKit sin barra final.",
        "Introduce los valores privados solo en la TUI local. Concede acceso Browser por túnel.",
        "Comprueba health autenticado desde Browser. Guía: README.md, Conectar con ChatGPT."),
    "Infisical": (
        "En Agregar cuenta escribe un nombre local y elige navegador o Machine Identity · Universal Auth.",
        "Para Universal Auth prepara la instancia, el Client ID y el Client Secret. Introdúcelos solo aquí.",
        "Selecciona una cuenta para verificarla, reconectarla o desconectarla."),
    "Resend": (
        "En Resend verifica el dominio del remitente y crea una API Key con acceso nativo apropiado.",
        "Introduce un remitente autorizado y la API Key oculta en Configurar.",
        "Verificar consulta dominios; una clave de envío puede tener consulta restringida. No requiere acceso completo ni acredita envío o entrega."),
    "Google Drive": (
        "En Google Cloud Console habilita Google Drive API.",
        "Google Auth Platform → Clients: crea un cliente OAuth Desktop app y descarga su JSON.",
        "Autoriza la cuenta dedicada del agente con scope drive.file; conserva el JSON fuera de Git."),
    "Supabase": (
        "Cada cuenta usa una sesión de Supabase CLI. Agregar conserva la predeterminada.",
        "Verifica el acceso aquí y especifica cuenta, organización y referencia en cada Job."),
    "Vercel": (
        "Agregar cuenta crea una sesión aislada y conserva las demás.",
        "ChatGPT elige la cuenta y el destino por operación. El Job verifica los tres IDs."),
    "Cloudflare": (
        "Agrega una cuenta por ID con un API token de mínimo alcance. La fila default conserva el token original.",
        "Verificar comprueba el token. El Job selecciona cuenta, Worker y entorno por operación."),
    "Netlify": (
        "Agregar cuenta abre una sesión OAuth aislada. El PAT de servicio usa Infisical.",
        "ChatGPT elige cuenta y destino por operación. Cada Job comprueba usuario, equipo y sitio."),
    "Firebase": (
        "Administra las sesiones OAuth de Firebase CLI. Google Cloud y ADC se administran aparte.",
        "Verifica el ID de proyecto y, para Hosting, el destino local desde el Job."),
    "Sentry": (
        "Sesiones OAuth de sentry.io. El DSN de la aplicación no sirve para consultar la API.",
        "Verifica la organización y el proyecto desde un Job con una única sesión nativa."),
    "AWS CLI v2": (
        "Cada perfil de IAM Identity Center elige una cuenta, un rol y una región.",
        "La región SSO corresponde al portal. Verifica los permisos de cada recurso en su región."),
    "OCI CLI": (
        "Verificar conexión consulta las regiones de OCI con el perfil elegido.",
        "Una clave con frase requiere desbloqueo para cada uso.",),
    "Google Cloud CLI": (
        "Elige una cuenta y verifica el ID del proyecto sin cambiar la configuración activa.",
        "Las credenciales de aplicaciones (ADC) se administran aparte.",
        "Para Google Play conecta aquí la cuenta de origen. Usa luchtar play desde un Job."),
    "ADB": (
        "Agrega un teléfono USB desde Windows. Desconectarlo retira su registro local.",
        "Los emuladores detectados aparecen automáticamente y no requieren registro.",
        "La conexión y la desconexión TCP se gestionan por separado."),
}


def native_detect(provider, *, run=probe, which=shutil.which):
    tool = provider["tool"]
    if not which(tool):
        return "Ausente"
    code, output = version_output([tool, provider.get("version", "--version")], run=run)
    if code == 0 and tool == "aws" and output.strip().startswith("aws-cli/1."):
        return "AWS CLI v1"
    compatible = code == 0 and (tool != "aws" or output.strip().startswith("aws-cli/2."))
    return "Instalado" if compatible else "Incompatible"


def ubuntu():
    try:
        return platform.freedesktop_os_release().get("ID") == "ubuntu"
    except (AttributeError, OSError):
        return False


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


def native_gh_directory():
    return Path(os.environ.get("GH_CONFIG_DIR") or
                (Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "gh"))


def prepare_native_gh(ui, *, verify_only=False, approved=False, directory=None):
    """Prepare only the effective gh directory, through trusted descriptors."""
    home = Path.home()
    directory = directory or native_gh_directory()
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
                            "Luchtar crea el directorio nativo de gh con permisos privados (0700).",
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
                    "Luchtar restringe el directorio nativo de gh a su propietario (0700).",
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
                "Luchtar no pudo preparar la configuración nativa de forma segura.",
                "Comprueba GH_CONFIG_DIR/XDG_CONFIG_HOME: directorio propio fuera de Git, hosts.yml privado y config.yml seguro.",
                "No se copiaron ni reemplazaron credenciales."])
        return False
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


INFISICAL_MACHINE_KEYS = ("INFISICAL_DOMAIN", "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
                          "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET")


def infisical_machine_path(account="default"):
    if not native_profile_name(account, "default") or account.lower() == "user":
        raise ValueError("Invalid Infisical account")
    # Netlify always uses the original inputs, even when a named account is the only one.
    name = "infisical-machine" if account == "default" else "infisical-machine-" + account
    return Path.home() / ".config/project-os" / (name + ".env")


def infisical_accounts(*, warnings=None):
    original = infisical_machine_path()
    if not os.path.lexists(original.parent):
        return []
    if not owned_directory(original.parent):
        raise PermissionError
    accounts = []
    candidates = [original] if os.path.lexists(original) else []
    candidates.extend(path for path in sorted(original.parent.iterdir())
                      if path.name.startswith("infisical-machine-") and path.suffix == ".env")
    for path in candidates:
        account = "default" if path == original else path.stem.removeprefix("infisical-machine-")
        try:
            if private_infisical_machine(account) != path:
                raise ValueError("Ambiguous Infisical account")
        except (OSError, ValueError):
            if warnings is None:  # Never infer another account for a Job.
                raise
            if not warnings:
                warnings.append("Hay archivos de Universal Auth inseguros. Se omitieron esas cuentas.")
            continue
        accounts.append(account)
    return accounts


def infisical_selection(account):
    if account is not None:
        infisical_machine_path(account)
        return account
    accounts = infisical_accounts()
    if len(accounts) > 1:
        raise ValueError("INFISICAL_ACCOUNT_REQUIRED")
    return accounts[0] if accounts else "default"


def https_origin(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or "@" in parts.netloc or "\\" in parts.netloc
                or parts.query or parts.fragment or parts.path not in ("", "/")
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)):
            return None
        if parts.port is not None and not 0 < parts.port <= 65535:
            return None
        return "https://" + parts.netloc
    except ValueError:
        return None


def infisical_credential(value):
    return bool(value and len(value) <= 2048 and value.isascii()
                and all(32 < ord(c) < 127 for c in value))


def private_infisical_machine(account="default"):
    path = infisical_machine_path(account)
    return path if private_provider_file(path, limit=16384) else None


def infisical_snapshot(account):
    path = private_infisical_machine(account)
    if not path:
        return None
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_ctime_ns


def read_infisical_machine(account="default"):
    path = private_infisical_machine(account)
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
            or https_origin(values["INFISICAL_DOMAIN"]) != values["INFISICAL_DOMAIN"]
            or not all(infisical_credential(values[key]) for key in INFISICAL_MACHINE_KEYS[1:])):
        raise ValueError("Invalid Infisical configuration")
    return values


def save_infisical_machine(values, account="default", *, before=None):
    path = infisical_machine_path(account)
    if any(os.path.lexists(p / ".git") for p in path.parents):
        raise PermissionError("Infisical configuration must be outside Git")
    if not owned_directory(path.parent, create=True):
        raise PermissionError("Unsafe Infisical configuration directory")

    def write(stream):
        for key in INFISICAL_MACHINE_KEYS:
            stream.write(key + "=" + shlex.quote(values[key]) + "\n")

    with session_change(path.parent):
        if infisical_snapshot(account) != before:
            raise ValueError("Infisical account changed")
        write_private_provider_file(path, write)


# Installation-wide Netlify secret locator, not a project binding or
# token cache. Only the default Universal Auth inputs apply to this reference.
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


IAM_ORIGIN = "https://iamcredentials.googleapis.com"
PLAY_ORIGIN = "https://androidpublisher.googleapis.com"


class _Bearer:
    """Keep the issuer's destination with the credential, even across local variable reuse."""
    __slots__ = ("_origin", "_value")

    def __init__(self, origin, value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value):
            raise ValueError("INVALID_BEARER")
        self._origin = origin
        self._value = value

    def for_origin(self, origin):
        if self._origin != origin:
            raise ValueError("CREDENTIAL_DESTINATION_MISMATCH")
        return self._value


def _https_json(domain, endpoint, *, payload=None, token=None, expect_ok=False, method=None, bundle=None,
                user_agent=None):
    # Use the configured HTTPS origin; do not follow redirects with credentials.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    headers = {"Accept": "application/json"}
    if user_agent:
        headers["User-Agent"] = user_agent
    if not endpoint.startswith("/") or endpoint.startswith("//") or https_origin(domain) != domain:
        raise ValueError("INVALID_SERVICE_DESTINATION")
    if token is not None:
        if not isinstance(token, _Bearer):
            raise ValueError("UNBOUND_CREDENTIAL")
        headers["Authorization"] = "Bearer " + token.for_origin(domain)
    data = None
    if bundle is not None:
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Length"] = str(os.fstat(bundle.fileno()).st_size)
        data = bundle
    elif payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    request = urllib.request.Request(domain + endpoint, data=data, headers=headers, method=method)
    # WSL uses the system CA bundle. Load it directly so caller-provided
    # proxy settings and OpenSSL trust paths do not select the recipient.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), NoRedirect())
    with opener.open(request, timeout=120 if bundle is not None else 20) as response:
        if expect_ok and response.getcode() != 200:
            raise ValueError
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError
    data = strict_json(raw)
    if not isinstance(data, dict):
        raise ValueError
    return data


def infisical_json(domain, endpoint, *, payload=None, token=None):
    try:
        # Infisical Cloud may reject urllib's default client even on its public status route.
        return _https_json(domain, endpoint, payload=payload, token=token,
                           user_agent="Luchtar/0.1.0 (+https://github.com/codefusion-repo/project-os-v3)")
    except urllib.error.HTTPError as exc:
        # Do not propagate remote body, URLs, or credential-bearing exceptions.
        exc.close()
        raise ValueError("INFISICAL_HTTP_" + str(exc.code)) from None
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        raise ValueError("INFISICAL_REQUEST_FAILED") from None


def infisical_access(values=None, *, account="default"):
    values = read_infisical_machine(account) if values is None else values
    if not values:
        raise ValueError("INFISICAL_MACHINE_UNCONFIGURED")
    domain = values["INFISICAL_DOMAIN"]
    auth = infisical_json(domain, "/api/v1/auth/universal-auth/login", payload={
        "clientId": values["INFISICAL_UNIVERSAL_AUTH_CLIENT_ID"],
        "clientSecret": values["INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET"]})
    access = auth.get("accessToken")
    if not isinstance(access, str) or not infisical_credential(access):
        raise ValueError("INFISICAL_AUTH_UNCONFIRMED")
    return domain, _Bearer(domain, access)


def infisical_machine_access_status(account="default", target=None):
    try:
        if target:
            infisical_export(account, target)
        else:
            values = read_infisical_machine(account)
            if not values:
                return "not_configured"
            infisical_access(values)
        return "verified"
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        return "denied" if str(exc) in {"INFISICAL_HTTP_401", "INFISICAL_HTTP_403"} else "unconfirmed"


def credential_cli(tool):
    """Resolve the credential recipient and its interpreter from native installations."""
    managed = provider_directory()
    roots = [Path("/usr/bin"), Path("/usr/local")]
    paths = ["/usr/local/bin", "/usr/bin", "/bin"]
    if owned_directory(managed, private=True):
        roots.append(managed)
        paths = [*(str(managed / part) for part in ("node/bin", "npm/bin")
                   if owned_directory(managed / part, private=False)), *paths]
    search = os.pathsep.join(paths)

    def checked(executable):
        selected = Path(executable)
        resolved = selected.resolve(strict=True)
        if not any(resolved == root or root in resolved.parents for root in roots):
            raise PermissionError("Unverified native CLI location")
        if any(os.path.lexists(parent / ".git") for parent in resolved.parents):
            raise PermissionError("Workspace executable")
        for candidate in (selected, resolved):
            for parent in candidate.parents:
                info = parent.stat()
                if (info.st_uid not in (0, os.getuid()) or
                        info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX)):
                    raise PermissionError("Unsafe executable parent")
            info = candidate.stat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
                    or info.st_mode & 0o6022 or not os.access(candidate, os.X_OK)):
                raise PermissionError("Unsafe executable")
        return resolved

    executable = shutil.which(tool, path=search)
    if not executable:
        raise FileNotFoundError("Native CLI unavailable")
    resolved = checked(executable)
    with resolved.open("rb") as stream:
        first = stream.read(256)
    if first.startswith(b"#!"):
        interpreter = first.splitlines()[0][2:].decode("ascii").split()
        if interpreter in (["/usr/bin/env", "node"], ["/bin/env", "node"]):
            checked(interpreter[0])
            node = shutil.which("node", path=search)
            if not node:
                raise FileNotFoundError("Node unavailable")
            checked(node)
        elif len(interpreter) == 1 and interpreter[0] in ("/bin/sh", "/bin/bash", "/usr/bin/node", "/usr/local/bin/node"):
            checked(interpreter[0])
        else:
            raise PermissionError("Unsupported native CLI interpreter")
    return str(resolved), search


# The authorized destination keeps its PATH, with a private HOME. Reserve
# the identity, session and startup controls at both environment inputs.
INFISICAL_RESERVED = frozenset({
    "PATH", "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS", "SSLKEYLOGFILE",
    "GLIBC_TUNABLES", "GCONV_PATH",
    "BASH_ENV", "ENV", "BASHOPTS", "SHELLOPTS",
    "NODE_OPTIONS", "NODE_PATH", "NODE_EXTRA_CA_CERTS", "NODE_V8_COVERAGE", "NODE_REDIRECT_WARNINGS",
})


def infisical_reserved(key):
    return key.startswith(("INFISICAL_", "LD_", "BASH_FUNC_", "PYTHON")) or key in INFISICAL_RESERVED


def bounded_export(argv, *, env, cwd, limit=1024 * 1024, timeout=60):
    """Keep the private export bounded during capture, never in a file."""
    deadline = time.monotonic() + timeout
    output = bytearray()
    with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not ready.select(remaining):
                        raise subprocess.TimeoutExpired(argv[:1], timeout)
                    chunk = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > limit:
                        raise ValueError("Unconfirmed native export")
            if process.wait(timeout=max(0, deadline - time.monotonic())):
                raise ValueError("Unconfirmed native export")
            return bytes(output)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def infisical_target(project, environment, path):
    if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", project)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", environment)
            or not re.fullmatch(r"/[A-Za-z0-9_./-]{0,512}", path)
            or ".." in path.split("/")):
        raise ValueError("Invalid Infisical target")
    return project, environment, path


def infisical_destination(flags):
    options = {}
    fields = iter(flags)
    for flag in fields:
        key, separator, value = flag.partition("=")
        if key not in ("--projectId", "--env", "--path") or key in options:
            raise ValueError("Unexpected Infisical option")
        if not separator:
            value = next(fields, "")
            if value.startswith("--"):
                raise ValueError("Missing Infisical option")
        options[key] = value
    return infisical_target(options.get("--projectId", ""), options.get("--env", ""), options.get("--path", "/"))


def infisical_secrets(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("Empty or invalid Infisical export")
    secrets = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Unsupported secret record")
        key, value = row.get("key"), row.get("value")
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
                or infisical_reserved(key) or key in secrets
                or not isinstance(value, str) or "\0" in value or value == "<hidden-by-infisical>"
                or row.get("secretValueHidden") is not False):
            raise ValueError("Unsupported secret environment")
        secrets[key] = value
    return secrets


def infisical_export(account, target):
    executable, search = credential_cli("infisical")
    domain, token = infisical_access(account=account)
    project, environment, path = target
    argv = [executable, "export", "--format", "json", "--silent", "--log-level", "error",
            "--domain", domain, "--projectId", project, "--env", environment,
            "--path", path, "--include-imports=false", "--secret-overriding=false", "--expand=false"]
    with tempfile.TemporaryDirectory(prefix="project-os-infisical-", dir="/tmp") as home:
        env = {"PATH": search, "HOME": home, "XDG_CONFIG_HOME": home,
               "XDG_DATA_HOME": home, "LC_ALL": "C",
               "INFISICAL_DOMAIN": domain, "INFISICAL_DISABLE_TELEMETRY": "1"}
        env["INFISICAL_TOKEN"] = token.for_origin(domain)
        return infisical_secrets(json.loads(bounded_export(argv, env=env, cwd=home)))


def run_infisical_child(child, secrets):
    # Only the export CLI gets the token. The program keeps the caller's PATH.
    inherited = native_environment(["infisical"])
    env = {key: value for key, value in inherited.items() if not infisical_reserved(key)}
    env.update(secrets)
    with tempfile.TemporaryDirectory(prefix="project-os-consumer-", dir="/tmp") as home:
        env.update(PATH=inherited.get("PATH", os.defpath), HOME=home,
                   XDG_CONFIG_HOME=home, XDG_DATA_HOME=home)
        return subprocess.run(child, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode


def infisical_report(method, state, scope="authentication"):
    print(json.dumps({"id": "Infisical", "method": method, "state": state,
                      "scope": scope, "observed_at": datetime.now(timezone.utc).isoformat()}))
    return 0 if state == "verified" else 1


def infisical_command(args):
    if args == ["--verify", "user"]:
        return infisical_report("user", infisical_user_status(lambda argv: probe(argv, cwd="/")))
    try:
        if args == ["--accounts"]:
            print(json.dumps({"accounts": infisical_accounts()}))
            return 0
        account = None
        if args[:1] == ["--account"] and len(args) >= 2:
            account, args = args[1], args[2:]
        account = infisical_selection(account)
        if args[:2] == ["--verify", "machine"]:
            target = infisical_destination(args[2:]) if args[2:] else None
            state = infisical_machine_access_status(account, target)
            return infisical_report("machine", state, "resource" if target else "authentication")
        if args[:2] != ["--machine", "run"] or "--" not in args[2:-1]:
            raise ValueError("Missing Infisical command")
        separator = args.index("--")
        target = infisical_destination(args[2:separator])
    except (ValueError, OSError):
        print(f"Revisa {LAUNCHER_NAME} infisical --accounts, --account NOMBRE y el destino "
              "--projectId ID --env ENTORNO [--path RUTA].", file=sys.stderr)
        return 2
    try:
        secrets = infisical_export(account, target)
        if run_infisical_child(args[separator + 1:], secrets) == 0:
            print("INFISICAL_MACHINE_OPERATION_SUCCEEDED")
            return 0
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        pass
    print("INFISICAL_MACHINE_OPERATION_UNCONFIRMED", file=sys.stderr)
    return 1


def netlify_secret(reference):
    validate_netlify_reference(reference)
    domain, access = infisical_access()
    query = urlencode({"projectId": reference["project_id"], "environment": reference["environment"],
                       "secretPath": "/", "viewSecretValue": "true"})
    response = infisical_json(domain, "/api/v4/secrets/NETLIFY_AUTH_TOKEN?" + query, token=access)
    secret = response.get("secret")
    if not isinstance(secret, dict) or secret.get("secretKey") != "NETLIFY_AUTH_TOKEN":
        raise ValueError("NETLIFY_SECRET_UNAVAILABLE")
    if secret.get("secretValueHidden") is True:
        raise ValueError("NETLIFY_SECRET_UNAVAILABLE")
    value = secret.get("secretValue")
    if (not isinstance(value, str) or not infisical_credential(value)
            or value in ("<hidden-by-infisical>", "null")):
        raise ValueError("NETLIFY_SECRET_UNAVAILABLE")
    return value


NETLIFY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
NETLIFY_VERIFY = "netlify (--oauth | --service) USER_ID --team TEAM_ID --site SITE_ID --verify"


def netlify_file():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "netlify/config.json"


def netlify_config(path):
    # Netlify CLI stores users independently. Never switch the native active user for a Job.
    if not private_provider_file(path):
        return {}
    data = strict_json(project_text(path))
    if not isinstance(data, dict) or not isinstance(data.get("users", {}), dict):
        raise ValueError
    for uid, user in data.get("users", {}).items():
        if (not NETLIFY_ID.fullmatch(uid) or not isinstance(user, dict) or user.get("id") != uid
                or not isinstance(user.get("auth", {}), dict)):
            raise ValueError
    return data


def netlify_accounts():
    labels = {}
    for uid, user in netlify_config(netlify_file()).get("users", {}).items():
        email = user.get("email")
        label = email + " · " if isinstance(email, str) and account_email(email) else ""
        labels[uid] = "OAuth · " + label + uid
    return labels


def netlify_token(user):
    auth = user.get("auth")
    token = auth.get("token") if isinstance(auth, dict) else None
    if not isinstance(token, str) or not infisical_credential(token) or token == "null":
        raise ValueError
    return token


def netlify_environment(home, search):
    return {**installer_environment(home), "PATH": search, "NETLIFY_USE_LEGACY_AUTH_STORAGE": "1",
            "NETLIFY_CLI_TELEMETRY_DISABLED": "1"}


def netlify_read(cli, token, operation, **params):
    executable, search = cli
    args = [executable, "api", operation]
    if params:
        args.extend(["--data", json.dumps(params)])
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        env = netlify_environment(Path(directory), search)
        code, output = probe(args, cwd=directory, env={**env, "CI": "true", "NETLIFY_AUTH_TOKEN": token},
                             timeout=30)
    if code:
        raise ValueError
    return strict_json(output)


def netlify_user(cli, token, expected=None):
    identity = netlify_read(cli, token, "getCurrentUser")
    uid = identity.get("id") if isinstance(identity, dict) else None
    if not isinstance(uid, str) or not NETLIFY_ID.fullmatch(uid) or (expected and uid != expected):
        raise ValueError
    return uid


def netlify_oauth(ui, action, uid):
    path = netlify_file()
    original = netlify_config(path).get("users", {}).get(uid)
    if (action == "add") != (uid is None) or (uid is not None and not original):
        raise ValueError
    if action == "verify":
        netlify_user(credential_cli("netlify"), netlify_token(original), uid)
        ui.show("Netlify", ["OAuth verificado · " + uid])
        return
    if action == "disconnect":
        if not ui.confirm("Desconectar cuenta OAuth", [uid, "Elimina solo su entrada local de Netlify CLI."]):
            return
    elif action in ("add", "repair"):
        if not ui.confirm("Agregar cuenta OAuth" if not uid else "Reconectar cuenta OAuth", [
                uid or "Autoriza una cuenta nueva en Netlify CLI.",
                "Se comprobará la identidad antes de guardar la sesión local."]):
            return
        cli = credential_cli("netlify")
        # Stage only the login. CLI caches and late writes never become part of the account.
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            home = Path(directory)
            if execute([cli[0], "login", "--new"], cwd=directory, env=netlify_environment(home, cli[1])):
                ui.show("Netlify", ["Login cancelado o fallido. Se conservan las sesiones."])
                return
            candidate = netlify_config(home / ".config/netlify/config.json")
            selected = candidate.get("userId")
            if not isinstance(selected, str) or selected not in candidate.get("users", {}) or (uid and uid != selected):
                ui.show("Netlify", ["La identidad no coincide. Se conserva la sesión anterior."])
                return
            uid = selected
            record = candidate["users"][uid]
            token = netlify_token(record)
            netlify_user(cli, token, uid)
    else:
        raise ValueError
    if any(os.path.lexists(p / ".git") for p in path.parents) or not owned_directory(path.parent, create=True):
        raise PermissionError
    # Jobs use one in-memory token snapshot. Serialize only the short native file edit.
    with session_change(path.parent):
        data = netlify_config(path)
        before = data.copy() if path.exists() else None
        data["users"] = dict(data.get("users", {}))
        users = data["users"]
        if users.get(uid) != original:
            ui.show("Netlify", ["Cuenta ya registrada o modificada. Actualiza la lista."])
            return
        if action == "disconnect":
            del users[uid]
            if data.get("userId") == uid:
                data["userId"] = None
        elif original:
            users[uid] = {**original, "auth": {**original.get("auth", {}), "token": token}}
        else:
            if not users and not data.get("userId"):
                data["userId"] = uid
            users[uid] = record

        def unchanged():
            if before is None:
                return not os.path.lexists(path)
            return netlify_config(path) == before

        content = json.dumps(data)
        if len(content) > 65536 or not write_private_provider_file(
                path, lambda stream: stream.write(content), before_replace=unchanged):
            raise ValueError
    ui.show("Netlify", ["Cuenta local retirada." if action == "disconnect" else "OAuth verificado · " + uid])


def netlify_links(site):
    links = []
    cwd = Path.cwd()
    for root in (cwd, *cwd.parents):
        folder = root / ".netlify"
        if folder.is_symlink():
            raise ValueError
        content = project_text(folder / "state.json", optional=True)
        if content is not None:
            data = strict_json(content)
            if not isinstance(data, dict) or data.get("siteId") != site:
                raise ValueError
            links.append((root, content))
    return links


def netlify_sites(cli, token):
    # Project only the identifiers needed to disambiguate destinations.
    sites = {}
    page = 1
    while True:
        rows = netlify_read(cli, token, "listSites", page=page, per_page=100)
        if not isinstance(rows, list):
            raise ValueError
        for row in rows:
            site, team, name = row["id"], row["account_id"], row["name"]
            if (site in sites or not NETLIFY_ID.fullmatch(site) or not NETLIFY_ID.fullmatch(team)
                    or not isinstance(name, str)):
                raise ValueError
            sites[site] = {"id": site, "team": team, "name": name}
        if len(rows) < 100:
            return list(sites.values())
        page += 1


def netlify_job(args):
    source = args[0]
    try:
        if args == ["--accounts"]:
            print(json.dumps({"oauth": list(netlify_accounts()), "service": bool(private_netlify_reference())}))
            return 0
        if source not in ("--oauth", "--service"):
            return 2
        listing = args[-1] == "--sites"
        if listing and source == "--service" and len(args) == 2:
            uid = None
        elif ((listing and len(args) == 3) or (len(args) == 7 and
                args[2::2] == ["--team", "--site", "--verify"])):
            uid = args[1]
            if not all(NETLIFY_ID.fullmatch(value) for value in args[1::2]):
                return 2
        else:
            print("Uso: luchtar " + NETLIFY_VERIFY, file=sys.stderr)
            return 2
        if not listing:
            team, site = args[3], args[5]
            links = netlify_links(site)
        cli = credential_cli("netlify")
        if source == "--service":
            reference = read_netlify_reference()
            if not reference:
                raise ValueError
            token = netlify_secret(reference)
        else:
            token = netlify_token(netlify_config(netlify_file())["users"][uid])
        user = netlify_user(cli, token, uid)
        if listing:
            print(json.dumps({"source": source[2:], "user": user, "sites": netlify_sites(cli, token)}))
            return 0
        result = netlify_read(cli, token, "getSite", site_id=site)
        if result["id"] != site or result["account_id"] != team or netlify_links(site) != links:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, RecursionError, subprocess.SubprocessError):
        print("Netlify " + source[2:] + ": revisa identidad, acceso, equipo, sitio y vínculo local.", file=sys.stderr)
        return 1
    print("NETLIFY_SITE_VERIFIED " + source[2:])
    return 0


def netlify_command(args, *, reference=None, verify=False):
    """Only the selected Netlify subprocess receives the managed Infisical secret."""
    if args and args[0] in ("--accounts", "--oauth", "--service"):
        return netlify_job(args)
    try:
        reference = read_netlify_reference() if reference is None else reference
        if reference is None:
            raise ValueError
        if not verify and (not args or args[0].startswith("-") or args[0] in {"login", "logout", "switch"} or any(
                arg.split("=")[0] in ("--auth", "--debug") or arg.startswith("-a") for arg in args)):
            return 2
        cli = credential_cli("netlify")
        token = netlify_secret(reference)
        if verify:
            netlify_user(cli, token)
            return 0
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            env = netlify_environment(Path(directory), cli[1])
            return subprocess.run([cli[0], *args], env={**env, "NETLIFY_AUTH_TOKEN": token}, check=False).returncode
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        if not verify:
            print(f"NETLIFY_ACCESS_UNCONFIRMED: revisa la referencia y ejecuta {LAUNCHER_NAME} netlify --verify", file=sys.stderr)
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


def repair_netlify_reference(ui, *, root):
    try:
        reference = read_netlify_reference()
    except (OSError, ValueError):
        ui.show("PAT en Infisical", ["La referencia existente no es válida o no se puede leer."])
        return False
    if reference is None:
        return False
    if not ui.confirm("Recuperar PAT en Infisical", [
            "Comprueba NETLIFY_AUTH_TOKEN en la raíz del proyecto " + reference["project_id"]
            + " y entorno " + reference["environment"] + ".",
            "Usa Verificar después de recuperar el PAT.",
            "La Machine Identity puede ser compartida. Reconfigurarla afecta a otros servicios.",
            "Continúa solo si necesitas volver a conectar la Machine Identity usada por esta referencia."]):
        return False
    return configure_infisical_machine(ui, "default") == "machine"


def remove_infisical_file(path):
    # Both the machine inputs and the Netlify reference live in this directory.
    directory = infisical_machine_path().parent
    if path is not None:
        path.unlink()
    # Retry the sync even if an earlier unlink is already visible.
    if os.path.lexists(directory):
        if not owned_directory(directory):
            raise PermissionError("Unsafe Infisical configuration directory")
        sync_provider_directory(directory)


def disconnect_netlify_reference(ui):
    if not ui.confirm("Retirar referencia Infisical de Netlify", [
            "Elimina solo la referencia local. No elimina el secreto, no revoca el token ni cierra sesiones nativas."]):
        return False
    try:
        remove_infisical_file(private_netlify_reference())
    except (OSError, ValueError):
        ui.show("Netlify", ["No se confirmó la retirada de la referencia."])
        return False
    return True


def infisical_profile_name(name):
    # The CLI also migrates existing browser sessions named after an email.
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9@+_.-]*", name))


def infisical_profiles(run=None):
    """Read local profile names only. The native list command has no JSON format."""
    args = ["infisical", "profile", "list", "--silent"]
    code, output = run(args) if run else probe(args, cwd="/")
    if code:
        return None
    lines = output.strip().splitlines()
    if not lines:  # The CLI sends its empty-list notice to stderr.
        return []
    if lines[0].split() != "CURRENT NAME EMAIL ORGANIZATION SESSION DOMAIN DIRECTORY SCOPES".split():
        return None
    names = []
    for line in lines[1:]:
        fields = line.split()
        if fields[:1] == ["*"]:
            fields.pop(0)
        if len(fields) < 2 or not infisical_profile_name(fields[0]) or fields[0] in names:
            return None
        names.append(fields[0])
    return names


def infisical_user_status(run, profile=None):
    args = ["infisical", "login", "status", "--json"]
    if profile is not None:
        if not infisical_profile_name(profile):
            return "unconfirmed"
        args += ["--profile", profile]
    code, output = run(args)
    try:
        sessions = json.loads(output)["sessions"]
        if code not in (0, 1) or not isinstance(sessions, list):
            return "unconfirmed"
        if not sessions:
            return "not_authenticated"
        if len(sessions) == 1 and sessions[0].get("principalType") == "user":
            user = sessions[0]
            if profile is not None and user.get("profile") != profile:
                return "unconfirmed"
            status = user.get("status")
            verification = user.get("verification", {}).get("state")
            if status == "authenticated" and verification == "verified" and code == 0:
                return "verified"
            if status == "rejected" and verification == "rejected":
                return "denied"
            if status == "expired":
                return "not_authenticated"
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return "unconfirmed"


def configure_infisical(ui, run, launch, *, account=None):
    adding = account is None
    if adding:
        alias = ui.entry("Nombre local de la cuenta (vacío cancela)")
        if not alias:
            return False
        try:
            exists = infisical_snapshot(alias) is not None
        except (OSError, ValueError):
            ui.show("Infisical", ["Nombre inválido o configuración local insegura.",
                                  "Usa hasta 64 caracteres. Empieza por una letra o un número. También se admite . _ -",
                                  "El nombre user está reservado. Escribe default en minúsculas."])
            return False
        if exists or alias in (infisical_profiles(run) or []):
            ui.show("Infisical", ["Cuenta ya registrada. Usa Reconectar cuenta."])
            return False
        method = ui.menu("Infisical · " + alias, [
            ("browser", "Iniciar con navegador"),
            ("machine", "Machine Identity · Universal Auth"),
            ("back", "Volver")])
        if method not in ("browser", "machine"):
            return False
    elif account.startswith("browser:"):
        alias = account.removeprefix("browser:")
        method = "browser"
    else:
        return bool(configure_infisical_machine(ui, account))

    if method == "machine":
        return bool(configure_infisical_machine(ui, alias, adding=True, run=run))
    if not ui.confirm("Iniciar con navegador · " + alias, [
            "Completa el inicio de sesión en el navegador oficial de Infisical.",
            "La CLI guarda la sesión en este perfil. El primer perfil puede quedar como predeterminado."]):
        return False
    try:
        # --save-as can replace an existing profile. Recheck after consent.
        with session_change(session_root("infisical", create=True)):
            profiles = infisical_profiles(run)
            if profiles is None:
                ui.show("Infisical", ["Revisa o actualiza la CLI de Infisical para listar los perfiles."])
                return False
            if ((adding and (alias in profiles or infisical_snapshot(alias)))
                    or (not adding and alias not in profiles)):
                ui.show("Infisical", ["La lista de cuentas cambió. Selecciona la cuenta de nuevo."])
                return False
            flag = "--save-as" if adding else "--profile"
            if launch(["infisical", "login", flag, alias]):
                ui.show("Infisical", ["Inicio de sesión interrumpido o fallido. Revisa el perfil antes de reintentar."])
                return False
            ok = infisical_user_status(run, alias) == "verified"
    except (OSError, ValueError):
        ok = False
    ui.show("Infisical", ["Sesión de navegador verificada." if ok else
                          "No se confirmó el perfil seleccionado. Verifica la cuenta antes de usarla."])
    return ok


def disconnect_infisical_profile(ui, run, launch, alias):
    if not ui.confirm("Desconectar cuenta · " + alias, [
            "La CLI eliminará el perfil local y su sesión sin revocarla en el servidor.",
            "Si era el perfil predeterminado, deberás elegir otro en la CLI."]):
        return False
    try:
        with session_change(session_root("infisical", create=True)):
            profiles = infisical_profiles(run)
            if not profiles or alias not in profiles:
                ui.show("Infisical", ["No se encontró el perfil. Actualiza la lista."])
                return False
            code = launch(["infisical", "profile", "delete", alias, "--local-only"])
            remaining = infisical_profiles(run)
            ok = not code and remaining is not None and set(remaining) == set(profiles) - {alias}
    except (OSError, ValueError):
        ok = False
    ui.show("Infisical", ["Perfil local retirado." if ok else "Retirada sin confirmar. Revisa los perfiles de Infisical."])
    return ok


def infisical_dependencies(account):
    lines = ["Este cambio local afecta a futuros Jobs de la cuenta. No revoca credenciales remotas."]
    if account == "default":
        lines.append("El PAT de Netlify en Infisical depende exclusivamente de esta cuenta.")
    return lines


def configure_infisical_machine(ui, account, *, reuse=False, adding=False, run=None):
    try:
        before = infisical_snapshot(account)
    except (OSError, ValueError):
        ui.show("Infisical", ["Nombre inválido o configuración local insegura. No se reemplazó."])
        return None
    if before and adding:
        ui.show("Infisical", ["Cuenta ya registrada. Usa Reconectar cuenta."])
        return None
    if before and reuse and infisical_machine_access_status(account) == "verified":
        ui.show("Infisical", ["Machine Identity existente verificada sin cambios."])
        return "machine"
    values = infisical_inputs(ui)
    if not values:
        return None
    if not ui.confirm("Configurar Machine Identity · " + account, [
            "Luchtar confirmará Universal Auth por HTTPS en " + values["INFISICAL_DOMAIN"] + ".",
            "Si funciona, Luchtar guardará únicamente los inputs nativos en un archivo 0600 del usuario.",
            *infisical_dependencies(account)]):
        return None
    try:
        infisical_access(values)
    except (OSError, ValueError) as exc:
        if str(exc) == "INFISICAL_HTTP_403":
            detail = "Solicitud rechazada (HTTP 403). Revisa la instancia y las restricciones de Universal Auth."
        elif str(exc) in {"INFISICAL_HTTP_400", "INFISICAL_HTTP_401"}:
            detail = "Infisical rechazó Universal Auth. Revisa la instancia, el Client ID y el Client Secret."
        else:
            detail = "Universal Auth sin confirmar. Revisa la URL HTTPS y la conectividad."
        ui.show("Infisical", [detail, "Se conserva la configuración anterior."])
        return None
    try:
        if adding:
            with session_change(session_root("infisical", create=True)):
                if account in (infisical_profiles(run) or []):
                    raise ValueError("Profile already exists")
                save_infisical_machine(values, account, before=before)
        else:
            save_infisical_machine(values, account, before=before)
    except (OSError, ValueError):
        ui.show("Infisical", ["Guardado sin confirmar. Actualiza la lista y verifica la cuenta."])
        return None
    ui.show("Infisical", ["Machine Identity autenticada. Usa Verificar acceso al destino para probar los permisos."])
    return "machine"


def infisical_inputs(ui):
    region = ui.menu("Instancia Infisical", [
        ("https://app.infisical.com", "Cloud US"),
        ("https://eu.infisical.com", "Cloud EU"),
        ("custom", "Instancia propia HTTPS"), ("back", "Volver")],
        descriptions=["Usa la misma instancia donde existe la Machine Identity.",
                      "Universal Auth debe estar habilitado; prepara Client ID y Client Secret."])
    if region in (None, "back"):
        return None
    domain = https_origin(ui.entry("URL HTTPS de la instancia") if region == "custom" else region)
    if not domain:
        ui.show("Infisical", ["URL HTTPS inválida; no se enviaron credenciales."])
        return None
    client_id = ui.entry("Universal Auth Client ID (vacío cancela)", secret=True)
    if not client_id:
        return None
    secret = ui.entry("Universal Auth Client Secret (vacío cancela)", secret=True)
    if not all(infisical_credential(value) for value in (client_id, secret)):
        ui.show("Infisical", ["Credenciales incompletas o inválidas; no se guardaron cambios."])
        return None
    return dict(zip(INFISICAL_MACHINE_KEYS, (domain, client_id, secret)))


def disconnect_infisical_machine(ui, account):
    try:
        before = infisical_snapshot(account)
        if not ui.confirm("Retirar Machine Identity · " + account, [
                "Elimina solo los inputs de Universal Auth guardados por Luchtar para esta cuenta.",
                *infisical_dependencies(account)]):
            return False
        with session_change(infisical_machine_path().parent):
            if infisical_snapshot(account) != before:
                raise ValueError("Infisical account changed")
            remove_infisical_file(private_infisical_machine(account))
    except (OSError, ValueError):
        ui.show("Infisical", ["Retirada sin confirmar. Actualiza la lista y revisa la configuración local."])
        return False
    ui.show("Infisical", ["Configuración local de Machine Identity retirada."])
    return True


CLOUDFLARE_ACCOUNT_ID = re.compile(r"[0-9a-f]{32}\Z")
CLOUDFLARE_VERIFICATION = {
    "cloudflare_token_required": "Falta el API token de Cloudflare. Usa Reconectar con un API token en Integraciones.",
    "cloudflare_expired": "El API token de Cloudflare expiró. Usa Reconectar.",
    "cloudflare_rejected": "Cloudflare rechazó el API token o lo devolvió deshabilitado. Usa Reconectar.",
    "cloudflare_restricted": "Cloudflare restringió la consulta. Comprueba el ámbito y los permisos del token.",
    "cloudflare_identity_restricted": "API token activo. La consulta de identidad está restringida.",
    "cloudflare_missing": "Worker o entorno ausente en la cuenta seleccionada.",
    "cloudflare_unconfirmed": "Cloudflare sin confirmar. Comprueba la conexión y vuelve a verificar.",
}


def valid_cloudflare_token(token):
    return (isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", token)
            and not token.startswith(("cfoat_", "cfort_")))


def cloudflare_token_path(profile="default"):
    folder = Path.home() / ".config/project-os/cloudflare"
    if profile == "default":
        return folder / "token.json"
    if not CLOUDFLARE_ACCOUNT_ID.fullmatch(profile):
        raise ValueError("CLOUDFLARE_TARGET")
    return folder / (profile + ".json")


def cloudflare_accounts():
    # The original token stays in place. Inventory never needs to read a token.
    folder = cloudflare_token_path().parent
    if not os.path.lexists(folder):
        return {}
    if not owned_directory(folder):
        raise PermissionError
    rows = {}
    for path in sorted(folder.glob("*.json")):
        if path.name == "token.json":
            key = "default"
        elif CLOUDFLARE_ACCOUNT_ID.fullmatch(path.stem):
            key = path.stem
        else:
            continue
        if private_provider_file(path, limit=4096):
            rows[key] = "default · API token original" if key == "default" else "Cuenta · " + key
    return rows


def read_cloudflare_token(profile="default"):
    path = cloudflare_token_path(profile)
    if not private_provider_file(path, limit=4096):
        return None, None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
                return None, None
            data = json.loads(stream.read(4096))
        token, account = data["token"], data["account"]
        if valid_cloudflare_token(token) and (account is None or (isinstance(account, str) and CLOUDFLARE_ACCOUNT_ID.fullmatch(account))):
            if profile == "default" or account in (None, profile):
                return token, account
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None, None


def cloudflare_api(endpoint, token):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    request = urllib.request.Request("https://api.cloudflare.com/client/v4" + endpoint,
                                     headers={"Authorization": "Bearer " + token,
                                              "Accept": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
            data = json.loads(response.read(1024 * 1024))
        if data.get("success") is True and isinstance(data.get("result"), (dict, list)):
            return data["result"], None
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 401 or (code == 400 and endpoint.endswith("/tokens/verify")):
            return None, "cloudflare_rejected"
        if code == 404 and endpoint.endswith("/deployments"):
            return None, "cloudflare_missing"
        if code == 403:
            return None, "cloudflare_restricted"
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        pass
    return None, "cloudflare_unconfirmed"


def verify_cloudflare_token(token, account, *, target=None):
    if not token:
        return False, None, "cloudflare_token_required"
    endpoint = f"/accounts/{account}/tokens/verify" if account else "/user/tokens/verify"
    result, diagnostic = cloudflare_api(endpoint, token)
    if diagnostic:
        return False, None, diagnostic
    status = result.get("status") if isinstance(result, dict) else None
    if status == "expired":
        return False, None, "cloudflare_expired"
    if status == "disabled":
        return False, None, "cloudflare_rejected"
    if status != "active":
        return False, None, "cloudflare_unconfirmed"
    if account:
        # The official endpoint confirms the account scope. Its result.id is the token ID.
        return True, account, None
    if target and target != "default":
        # An active user token may have no Workers access in the selected account.
        scripts, error = cloudflare_api(f"/accounts/{target}/workers/scripts", token)
        if error or not isinstance(scripts, list):
            return False, None, error or "cloudflare_unconfirmed"
    holder, diagnostic = cloudflare_api("/user", token)
    if diagnostic == "cloudflare_restricted":
        return True, None, "cloudflare_identity_restricted"
    if diagnostic:
        return False, None, diagnostic
    if not isinstance(holder, dict):
        return False, None, "cloudflare_unconfirmed"
    for field in ("email", "id"):
        identity = holder.get(field)
        if isinstance(identity, str) and re.fullmatch(r"[!-~]{1,256}", identity) and token not in identity:
            return True, identity, None
    return True, None, None


CLOUDFLARE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,254}")


def cloudflare_selection(args):
    """Only a sole credential can be implicit, and only for an identity check."""
    original = args[:1] == ["--default"]
    if original:
        args = args[1:]
    if args == ["--verify"]:
        if original:
            return "default", None, None, args
        accounts = cloudflare_accounts()
        if len(accounts) > 1:
            raise ValueError("CLOUDFLARE_TARGET")
        return next(iter(accounts), "default"), None, None, args
    if len(args) < 3 or args[0] != "--account" or not CLOUDFLARE_ACCOUNT_ID.fullmatch(args[1]):
        raise ValueError("CLOUDFLARE_TARGET")
    account = args[1]
    profile = "default" if original else account
    if args[2:] == ["--verify"]:
        return profile, account, None, args[2:]
    if len(args) < 5 or args[2] != "--worker" or not CLOUDFLARE_NAME.fullmatch(args[3]):
        raise ValueError("CLOUDFLARE_TARGET")
    return profile, account, args[3], args[4:]


def cloudflare_target(config, account, worker, environment):
    # The Job names the effective Worker, including any environment suffix.
    if not isinstance(config, dict) or config.get("legacy_env", True) is not True:
        raise ValueError("CLOUDFLARE_TARGET")
    section = {}
    if environment:
        environments = config.get("env")
        if not (CLOUDFLARE_NAME.fullmatch(environment) and isinstance(environments, dict)
                and isinstance(environments.get(environment), dict)):
            raise ValueError("CLOUDFLARE_TARGET")
        section = environments[environment]
    name = config.get("name", worker)
    if environment:
        if not isinstance(name, str):
            raise ValueError("CLOUDFLARE_TARGET")
        name = section.get("name", name + "-" + environment)
    if name != worker or section.get("account_id", config.get("account_id", account)) != account:
        raise ValueError("CLOUDFLARE_TARGET")


def check_cloudflare_project(account, worker, environment, path):
    if not path:
        cwd = Path.cwd()
        for root in (cwd, *cwd.parents):
            found = [root / ("wrangler." + ext) for ext in ("toml", "jsonc", "json")
                     if os.path.lexists(root / ("wrangler." + ext))]
            if found:
                path, = found
                break
    if not path:
        if environment:
            raise ValueError("CLOUDFLARE_TARGET")
        return
    path = Path(path)
    try:
        content = project_text(path)
        if path.suffix == ".toml":
            import tomllib
            config = tomllib.loads(content)
        else:
            config = strict_json(content)
    except (ValueError, OSError, RecursionError):
        raise ValueError("CLOUDFLARE_TARGET") from None
    cloudflare_target(config, account, worker, environment)


def wrangler_operation(args):
    """Separate target options from native arguments. No project discovery for version commands."""
    publication = args[:1] == ["deploy"] or args[:2] == ["versions", "upload"]
    size = 1 if args[0] in ("deploy", "rollback", "--verify") else 2
    if size == 2 and tuple(args[:2]) not in {
            ("versions", "list"), ("versions", "view"), ("versions", "upload"), ("versions", "deploy"),
            ("deployments", "list"), ("deployments", "status")}:
        raise ValueError("WRANGLER_TOKEN_COMMAND")
    options = {}
    native = args[:size]
    values = {"--config", "--env"}
    switches = set()
    if publication:
        values.update(("--outfile", "--outdir", "--message", "--tag"))
        switches.update(("--dry-run", "--no-bundle"))
    elif args[0] != "--verify":
        values.update(("--message", "--version-id", "--percentage"))
        switches.update(("--yes", "--json"))
    pending = iter(args[size:])
    for arg in pending:
        flag, equals, value = arg.partition("=")
        if flag in options:
            raise ValueError("WRANGLER_PUBLICATION_ARGS")
        if flag in values:
            if not equals:
                value = next(pending, "")
            if not value or value.startswith("-"):
                raise ValueError("WRANGLER_PUBLICATION_ARGS")
            options[flag] = value
        elif flag in switches and not equals:
            options[flag] = None
        elif (not publication and args[0] != "--verify"
              and re.fullmatch(r"[a-fA-F0-9][a-fA-F0-9-]*(?:@\d+(?:\.\d+)?%)?", arg)):
            native.append(arg)
        else:
            raise ValueError("WRANGLER_PUBLICATION_ARGS")
    path = options.get("--config")
    environment = options.get("--env")
    if publication:
        if not path or "--no-bundle" not in options:
            raise ValueError("WRANGLER_PUBLICATION_ARGS")
        path = Path(path).absolute()
        options["--config"] = str(path)
        if size == 1:
            options["--no-autoconfig"] = None
    else:
        options.pop("--config", None)
        options.pop("--env", None)
    native.extend(flag if value is None else f"{flag}={value}" for flag, value in options.items())
    return native, path, environment, publication


def read_wrangler_publication(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("WRANGLER_PUBLICATION_CONFIG")
        return stream.read()


def validate_wrangler_publication(path):
    def invalid():
        raise ValueError("WRANGLER_PUBLICATION_CONFIG")

    if path.suffix != ".json":
        invalid()
    try:
        content = read_wrangler_publication(path)
        config = strict_json(content.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ValueError("WRANGLER_PUBLICATION_CONFIG") from None
    if not isinstance(config, dict) or not isinstance(config.get("env", {}), dict):
        invalid()
    for section in (config, *config.get("env", {}).values()):
        if not isinstance(section, dict) or {"containers", "site", "pages_build_output_dir"} & section.keys():
            invalid()
        build = section.get("build", {})
        unsafe = section.get("unsafe", {})
        if not isinstance(build, dict) or "command" in build or not isinstance(unsafe, dict):
            invalid()
        if "capnp" in unsafe:
            schema = unsafe["capnp"]
            if (not isinstance(schema, dict) or not isinstance(schema.get("compiled_schema"), str)
                    or not schema["compiled_schema"] or {"base_path", "source_schemas"} & schema.keys()):
                invalid()
    return content, config


def cloudflare_verification(result):
    ok, identity, diagnostic = result
    if diagnostic:
        return CLOUDFLARE_VERIFICATION[diagnostic]
    return ("API token activo. Identidad o ámbito confirmado: " + identity if identity else
            "API token activo. Identidad sin confirmar." if ok else
            CLOUDFLARE_VERIFICATION["cloudflare_unconfirmed"])


def configure_cloudflare(ui, *, reconnect, profile="default"):
    if profile is None:
        profile = ui.entry("ID de cuenta de destino (vacío cancela)")
        if not profile:
            return None
        if not CLOUDFLARE_ACCOUNT_ID.fullmatch(profile):
            ui.show("Cloudflare", ["ID de cuenta inválido."])
            return False
    path = cloudflare_token_path(profile)
    exists = private_provider_file(path, limit=4096)
    if exists and not reconnect:
        ui.show("Cloudflare", ["Cuenta ya registrada. Usa Reconectar cuenta."])
        return False
    if reconnect and not exists:
        return False
    before = path.stat() if exists else None
    if profile != "default":
        kind = ui.menu("API token · " + profile, [
            ("account", "Token de cuenta"), ("user", "Token de usuario"), ("back", "Volver")])
        if kind not in ("user", "account"):
            return None
        account = profile if kind == "account" else None
    token = ui.entry("API token de Cloudflare (vacío cancela)", secret=True)
    if not token:
        return None
    if not valid_cloudflare_token(token):
        ui.show("Cloudflare", [CLOUDFLARE_VERIFICATION["cloudflare_rejected"]])
        return False
    if profile == "default":
        account = ui.entry("ID de cuenta para token de cuenta (vacío para token de usuario)")
    if account and not CLOUDFLARE_ACCOUNT_ID.fullmatch(account):
        ui.show("Cloudflare", ["ID de cuenta inválido."])
        return False
    if reconnect and profile == "default" and read_cloudflare_token()[1] != (account or None):
        ui.show("Cloudflare", ["El ámbito original no coincide. Agrega otra cuenta."])
        return False
    result = verify_cloudflare_token(token, account or None, target=profile)
    ui.show("Cloudflare", [cloudflare_verification(result)])
    if not result[0]:
        return False
    if (any(os.path.lexists(p / ".git") for p in path.parents)
            or not owned_directory(path.parent, create=True, private=True)):
        raise PermissionError("Unsafe Cloudflare configuration directory")

    def unchanged():
        return path.stat() == before if private_provider_file(path, limit=4096) else before is None

    with session_change(path.parent):
        if not write_private_provider_file(path, lambda stream: json.dump(
                {"token": token, "account": account or None}, stream), before_replace=unchanged):
            ui.show("Cloudflare", ["La cuenta cambió. Actualiza la lista."])
            return False
    return True


def cloudflare_command(args):
    """Run the existing token-restricted Wrangler operations with the dedicated credential."""
    errors = {
        "CLOUDFLARE_TARGET": "Comprueba --account ID, --worker NOMBRE, --env y la configuración local. Para el token original usa --default.",
        "WRANGLER_PUBLICATION_ARGS": "Opciones no admitidas. Para publicar usa --config=ARCHIVO.json y --no-bundle.",
        "WRANGLER_PUBLICATION_CONFIG": "Usa JSON de publicación válido y sin builds, Containers, Pages ni Sites.",
        "WRANGLER_PUBLICATION_VERSION": "La publicación requiere Wrangler 4 estable con las opciones de aislamiento.",
        "WRANGLER_ENV_FILE_REQUIRED": "Usa una versión de Wrangler con --env-file.",
        "WRANGLER_TOKEN_COMMAND": "Comando no admitido con el API token de Cloudflare.",
        "WRANGLER_CREDENTIAL_OVERRIDE": "Opción incompatible con el canal de API token de Cloudflare.",
    }
    try:
        if args == ["--accounts"]:
            print(json.dumps(list(cloudflare_accounts())))
            return 0
        info = args in ([], ["--help"], ["-h"], ["--version"], ["-v"])
        publication = False
        if info:
            command_args = args
        else:
            profile, account, worker, args = cloudflare_selection(args)
            command_args, path, environment, publication = wrangler_operation(args)
            if publication:
                content, config = validate_wrangler_publication(path)
                if not config.get("name"):
                    raise ValueError("CLOUDFLARE_TARGET")
                cloudflare_target(config, account, worker, environment)
            elif worker:
                check_cloudflare_project(account, worker, environment, path)
            if args[0] == "--verify":
                token, owner = read_cloudflare_token(profile)
                if owner and account and owner != account:
                    raise ValueError("CLOUDFLARE_TARGET")
                result = verify_cloudflare_token(token, owner, target=None if worker else account)
                if not result[0] or not worker:
                    print(cloudflare_verification(result))
                    return 0 if result[0] else 1
                endpoint = f"/accounts/{account}/workers/scripts/{worker}/deployments"
                data, error = cloudflare_api(endpoint, token)
                if isinstance(data, dict):
                    data = data.get("deployments")
                if error or not isinstance(data, list):
                    print(CLOUDFLARE_VERIFICATION[error or "cloudflare_unconfirmed"], file=sys.stderr)
                    return 1
                print("CLOUDFLARE_WORKER_VERIFIED")
                return 0
        executable, search = credential_cli("wrangler")
        with tempfile.TemporaryDirectory(prefix="project-os-wrangler-", dir="/tmp") as folder:
            # No inherited credential variables, dotenv, OAuth state or project-local CLI config during probes.
            home = Path(folder)
            env = {**installer_environment(home), "PATH": search, "XDG_CONFIG_HOME": str(home / ".config"),
                   "XDG_DATA_HOME": str(home / ".local/share"), "WRANGLER_WRITE_LOGS": "false",
                   "WRANGLER_SEND_METRICS": "false"}
            def probe_wrangler(*flags):
                result = subprocess.run([executable, *flags], cwd=home, env=env, capture_output=True,
                                        text=True, timeout=15, stdin=subprocess.DEVNULL, check=False)
                return result.stdout if result.returncode == 0 else ""

            if publication:
                version = probe_wrangler("--version").strip()
                if not STABLE.fullmatch(version) or not version.startswith("4."):
                    raise ValueError("WRANGLER_PUBLICATION_VERSION")
                help_text = probe_wrangler(*args[:1 if args[0] == "deploy" else 2], "--help")
                required = ("env-file", "config", "(?:no-)?bundle")
                if args[0] == "deploy":
                    required += ("(?:no-)?autoconfig",)
                if any(not re.search(r"(?<!\S)--" + flag + r"(?=\s|=|,|$)", help_text) for flag in required):
                    raise ValueError("WRANGLER_PUBLICATION_VERSION")
            if not publication and not re.search(r"(?m)^\s*--env-file\s", probe_wrangler("--help")):
                raise ValueError("WRANGLER_ENV_FILE_REQUIRED")
            if not info:
                if not publication:
                    command_args.append("--name=" + worker)
                env["CLOUDFLARE_ACCOUNT_ID"] = account
                if "--dry-run" not in command_args:
                    token, owner = read_cloudflare_token(profile)
                    if not token:
                        print(CLOUDFLARE_VERIFICATION["cloudflare_token_required"], file=sys.stderr)
                        return 1
                    if owner and owner != account:
                        raise ValueError("CLOUDFLARE_TARGET")
                    if any(token in arg for arg in command_args):
                        raise ValueError("WRANGLER_CREDENTIAL_OVERRIDE")
                    env["CLOUDFLARE_API_TOKEN"] = token
            if publication and read_wrangler_publication(path) != content:
                raise ValueError("WRANGLER_PUBLICATION_CONFIG")
            command = [executable, *command_args, "--env-file=/dev/null"]
            return subprocess.run(command, cwd=None if publication else home, env=env,
                                  umask=0o077, check=False).returncode
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(errors.get(str(exc), "Operación Cloudflare sin confirmar. Comprueba Wrangler y la sesión."),
              file=sys.stderr)
        return 1


def private_provider_file(path, *, limit=65536):
    if not os.path.lexists(path):
        return False
    if not owned_directory(path.parent) or any(os.path.lexists(p / ".git") for p in path.parents):
        raise PermissionError("Unsafe provider directory")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > limit):
        raise PermissionError("Unsafe provider file")
    return True


def sync_provider_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_provider_file(candidate, path):
    os.replace(candidate, path)
    sync_provider_directory(path.parent)


def write_private_provider_file(path, write, *, before_replace=None):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".provider-", delete=False) as stream:
        candidate = Path(stream.name)
        try:
            write(stream)
            stream.flush()
            os.fsync(stream.fileno())
            if before_replace and not before_replace():
                return False
            publish_provider_file(candidate, path)
            return True
        finally:
            candidate.unlink(missing_ok=True)


def read_native_ini(path, *, default_section=""):
    return parse_native_ini(private_provider_bytes(path), default_section=default_section)


def private_provider_bytes(path):
    return path.read_bytes() if private_provider_file(path) else None


def parse_native_ini(content, *, default_section=""):
    # Use explicit sections unless the caller needs native DEFAULT inheritance.
    config = configparser.ConfigParser(interpolation=None, default_section=default_section)
    if content is not None:
        try:
            config.read_string(content.decode("utf-8"))
        except (configparser.Error, UnicodeError):
            raise ValueError("Invalid native configuration") from None
    return config


def native_ini_unchanged(snapshots):
    return all(private_provider_bytes(path) == before for path, before in snapshots.items())


OCI_FIELDS = ("user", "fingerprint", "key_file", "tenancy", "region")


def oci_profile_name(name):
    return native_profile_name(name, "DEFAULT")


def native_profile_name(name, default):
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name)
                and (name == default or name.lower() != "default"))


def publish_oci(path, profile, snapshots, staged=None):
    """Return any error to the caller so it can finish rollback before showing a modal."""
    before = snapshots[path]
    blocks = native_ini_blocks(before or b"")
    expected = parse_native_ini(before)
    if staged is not None:
        blocks[profile] = native_ini_blocks(staged)[profile]
        expected[profile] = parse_native_ini(staged)[profile]
    else:
        blocks.pop(profile)
        expected.remove_section(profile)
    contents = render_native_blocks(blocks)
    if len(contents.encode()) > 65536 or parse_native_ini(contents.encode()) != expected:
        raise ValueError("Unsafe OCI configuration")
    if profile == "DEFAULT":
        original = parse_native_ini(before, default_section="DEFAULT")
        current = parse_native_ini(contents.encode(), default_section="DEFAULT")
        if any(current[name] != original[name] for name in original.sections()):
            return "Otro perfil depende de DEFAULT. Cambiarlo alteraría la configuración efectiva de otro perfil."
    if not publish_native_ini(path, contents, lambda: native_ini_unchanged(snapshots)):
        return f"La configuración cambió. Revisa {profile} antes de reintentar."
    return None


@contextmanager
def preserve_oci_terminal():
    with open("/dev/tty", "rb", buffering=0) as terminal:
        attributes = termios.tcgetattr(terminal)
        try:
            yield
        finally:
            termios.tcsetattr(terminal, termios.TCSANOW, attributes)


def oci_options(path, profile):
    return ["--config-file", str(path), "--profile", profile, "--auth", "api_key",
            "--cli-rc-file", os.devnull, "--output", "json"]


def oci_regions(path, ui, *, cwd, run, interactive, profile="DEFAULT"):
    # A nonempty ListRegions response confirms this read, not a subscription or resource access.
    args = ["oci", "iam", "region", "list", *oci_options(path, profile)]
    try:
        with preserve_oci_terminal() if interactive and run is None else nullcontext():
            if interactive:
                ui.progress("Se consultarán las regiones de OCI. Si la clave está cifrada, OCI pedirá su frase en la terminal.")
            # getpass uses /dev/tty. A detached process with closed stdin cannot accept a phrase.
            code, output, reason = cloud_probe(args, run=run, cwd=cwd, timeout=120 if interactive else 20,
                                               detach=not interactive)
    except (OSError, termios.error):
        return False, "terminal interactiva no disponible o sin estado confirmado", "interaction_required"
    if code:
        state = "unconfirmed"
        if not interactive and reason.startswith("se requiere el prompt nativo"):
            state = "interaction_required"
        elif reason.startswith(("sesión o credencial rechazada", "acceso denegado")):
            state = "rejected"
        return False, reason, state
    try:
        regions = json.loads(output)["data"]
    except (ValueError, TypeError, KeyError):
        regions = None
    if (isinstance(regions, list) and regions
            and all(isinstance(row, dict) and isinstance(row.get("name"), str)
                    and re.fullmatch(r"[a-z0-9-]{1,50}", row["name"]) for row in regions)):
        return True, None, "verified"
    return False, "respuesta sin una lista válida de regiones", "unconfirmed"


def oci_complete(settings):
    return (all(settings.get(k) for k in OCI_FIELDS)
            and re.fullmatch(r"[a-z0-9-]{1,50}", settings["region"])
            and settings["key_file"].startswith(("/", "~/")))


@contextmanager
def oci_config(profile, settings):
    # Pin the signing identity and region. Do not inherit DEFAULT, pass_phrase or CLI preferences.
    if not oci_complete(settings):
        raise ValueError("Incomplete OCI profile")
    config = parse_native_ini(None)
    config[profile] = {k: settings[k] for k in OCI_FIELDS}
    with os.fdopen(os.memfd_create("oci-profile"), "w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        config.write(stream)
        stream.flush()
        yield Path(f"/proc/{os.getpid()}/fd/{stream.fileno()}")


def oci_command(args):
    """Verify ListRegions and optionally the requested compartment, without exposing identifiers."""
    profile = args[1] if args[:1] == ["--profile"] and len(args) >= 3 else ""
    scoped = (len(args) == 5 and args[3] == "--compartment-id"
              and re.fullmatch(r"ocid1\.(?:compartment|tenancy)\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*\.[A-Za-z0-9_-]{1,255}",
                               args[4]))
    if not oci_profile_name(profile) or args[2] != "--verify" or (len(args) != 3 and not scoped):
        print("Uso: luchtar oci --profile NOMBRE --verify [--compartment-id OCID]", file=sys.stderr)
        return 2
    path = Path.home() / ".oci/config"
    try:
        before = private_provider_bytes(path)
        config = parse_native_ini(before)
        if profile not in config:
            print("OCI: perfil sin configurar.", file=sys.stderr)
            return 1
        if scoped and args[4].startswith("ocid1.tenancy.") and args[4] != config[profile].get("tenancy"):
            print("OCI: la raíz solicitada no corresponde al perfil.", file=sys.stderr)
            return 1
        with oci_config(profile, config[profile]) as target:
            ok, reason, state = oci_regions(target, None, cwd=None, run=None, interactive=False, profile=profile)
            if not ok:
                print(f"OCI ListRegions ({state}): {reason}", file=sys.stderr)
                return 1
            if not native_ini_unchanged({path: before}):
                print("OCI: configuración modificada durante la verificación.", file=sys.stderr)
                return 1
            if scoped:
                code, output, reason = cloud_probe(
                    ["oci", "iam", "compartment", "get", "--compartment-id", args[4],
                     *oci_options(target, profile), "--query", "data.id", "--raw-output"], detach=True, timeout=20)
                if code or output.strip() != args[4]:
                    print("OCI GetCompartment: " + (reason or "destino sin confirmar"), file=sys.stderr)
                    return 1
            print("OCI_COMPARTMENT_VERIFIED" if scoped else "OCI_REGIONS_VERIFIED")
            return 0
    except (OSError, ValueError, subprocess.SubprocessError):
        print("OCI: revisa la CLI, la firma API y la región del perfil.", file=sys.stderr)
        return 1


def oci_registrations(directory):
    pending = {}
    for home in sorted(directory.glob("luchtar-oci-*")):
        path = home / "pending"
        if owned_directory(home, private=True) and os.path.lexists(path):
            sections = read_native_ini(path).sections()
            if not sections or (len(sections) == 1 and oci_profile_name(sections[0])):
                pending.setdefault(sections[0] if sections else "DEFAULT", []).append(path)
    return pending


def oci_pending(directory, profile="DEFAULT"):
    return oci_registrations(directory).get(profile, [])


def oci_attempts(directory, profile):
    for registration in oci_pending(directory, profile):
        content = private_provider_bytes(registration)
        if content is None:
            continue
        fields = parse_native_ini(content)
        fingerprint = fields.get(profile, "fingerprint", fallback="")
        suffix = fingerprint[-8:] if re.fullmatch(r"[0-9a-fA-F:]{8,64}", fingerprint) else "sin identificar"
        yield registration, content, "Huella final " + suffix


def discard_oci(ui, profile, snapshots):
    directory = Path.home() / ".oci"
    attempts = list(oci_attempts(directory, profile))
    options = [(i, f"Registro {i} · {label}") for i, (_, _, label) in enumerate(attempts, 1)]
    choice = ui.menu(f"OCI · {profile} · Descartar registro pendiente", options + [("back", "Volver")], focus="back")
    if choice in (None, "back"):
        return
    path, content, label = attempts[choice - 1]
    if not ui.confirm("Descartar registro pendiente", [
            f"{profile} · Registro {choice} · {label}. Solo se retirará el registro local.",
            "Se conservan perfiles y claves. Revisa las claves API en Oracle antes de otra alta."]):
        return
    if path not in oci_pending(directory, profile) or not native_ini_unchanged({**snapshots, path: content}):
        ui.show("OCI CLI", ["El registro o los perfiles cambiaron. Revisa la lista."])
        return
    path.unlink()
    ui.show("OCI CLI", [f"Registro de {profile} descartado. Las claves no cambiaron."])


def oci_registration(ui, directory, profile="DEFAULT"):
    options = [(path, "Retomar clave pendiente — " + label)
               for path, _, label in oci_attempts(directory, profile)]
    options.extend([("n", "[N] No — Nueva clave sin frase para uso automático"),
                    ("s", "[S] Sí — Nueva clave con frase para uso interactivo"),
                    ("back", "Volver")])
    return ui.menu(f"OCI · {profile} · ¿Proteger la nueva clave con una frase?", options, focus="back", shortcuts=("n", "s"),
                   descriptions=["N o S muestra un enlace para registrar una clave pública en Oracle (puerto 8181).",
                                 "La privada queda en WSL. Sin frase, quien pueda leerla podrá usarla.",
                                 "Cada usuario admite tres claves. Para el mismo usuario puedes reutilizar un acceso.",
                                 "Si falla el alta, se intentará revocar solo la clave recién creada.",
                                 f"Se guardará {profile} tras confirmar la clave. Verifica la conexión por separado."])


def activate_oci(ui, path, profile, snapshots, home, content, *, mode=None, candidate=None, cwd=None, run=None):
    staged = parse_native_ini(content)
    key = home / ".oci/sessions" / profile / "oci_api_key.pem"
    if (staged.sections() != [profile]
            or staged.remove_option(profile, "pass_phrase") != (mode == "s")
            or set(staged[profile]) != set(OCI_FIELDS) or not oci_complete(staged[profile])
            or staged[profile]["key_file"] != str(key) or not private_provider_file(key)):
        return False, "Validación local · perfil o clave del registro sin confirmar."
    if mode:
        expected = b"ENCRYPTED PRIVATE KEY" if mode == "s" else b"PRIVATE KEY"
        with key.open("rb") as pem:
            if pem.readline(64).strip() != b"-----BEGIN " + expected + b"-----":
                return False, "Validación local · el cifrado de la nueva clave no coincide."
    else:
        # Only legacy pending records lack a live UploadApiKey confirmation.
        ok, reason, state = oci_regions(candidate, ui, profile=profile, cwd=cwd, run=run, interactive=False)
        if state == "interaction_required":
            ok, reason, _ = oci_regions(candidate, ui, profile=profile, cwd=cwd, run=run, interactive=True)
        if not ok:
            return False, f"ListRegions · {reason}."
    try:
        with oci_config(profile, staged[profile]) as safe:
            error = publish_oci(path, profile, snapshots, safe.read_bytes())
    except (OSError, ValueError) as exc:
        return False, f"Guardado local · {subprocess_failure(exc)}."
    if error:
        return False, "Guardado local · " + error
    return True, (f"Perfil {profile} guardado en {staged[profile]['region']}. "
                  + ("Usa Verificar conexión para comprobar el acceso." if mode else "Acceso a ListRegions confirmado."))


def oci_key_in_use(path, before, home, profile, candidate):
    # A directory fsync can fail after replace. A concurrent edit can also
    # reference the new key from another profile, even via a different path.
    try:
        current = private_provider_bytes(path)
        if current == before:
            return False
        fingerprint = parse_native_ini(candidate).get(profile, "fingerprint", fallback="")
        for settings in parse_native_ini(current).values():
            if fingerprint and settings.get("fingerprint") == fingerprint:
                return True
            key = settings.get("key_file")
            if key and Path(key).expanduser().resolve().is_relative_to(home):
                return True
    except (OSError, ValueError, RuntimeError):
        return True
    return False


OCI_STAGES = {
    b"start": "Inicio del asistente",
    b"browser": "Sesión del navegador", b"regions": "Consulta de regiones (ListRegionSubscriptions)",
    b"home": "Preparación de la región principal", b"prepare": "Preparación de la clave pública",
    b"upload": "Registro de la clave (UploadApiKey)", b"confirm": "Confirmación de UploadApiKey",
    b"persist": "Escritura local de la clave y el perfil temporal", b"local": "Validación local de la clave",
}

OCI_CAUSES = {
    b"import": "no se pudo cargar OCI CLI. Revisa Consultar versiones",
    b"version": "versión incompatible de OCI CLI. Revisa Consultar versiones",
    b"tty": "se requiere una terminal para proteger la clave",
    b"claims": "la sesión recibida carece de usuario o tenancy",
    b"no_home": "Oracle no indicó una región principal",
    b"400": "solicitud rechazada (HTTP 400)", b"401": "autenticación rechazada (HTTP 401)",
    b"403": "acceso denegado (HTTP 403)", b"404": "recurso no encontrado o no visible (HTTP 404)",
    b"409": "conflicto (HTTP 409)", b"429": "demasiadas solicitudes (HTTP 429)",
    b"500": "error de Oracle (HTTP 500)", b"502": "respuesta del servidor no válida (HTTP 502)",
    b"503": "servicio no disponible (HTTP 503)", b"504": "tiempo de espera del servidor agotado (HTTP 504)",
    b"hidden": "sin autorización o recurso inexistente (NotAuthorizedOrNotFound)",
    b"service": "Oracle rechazó la solicitud", b"port": "puerto 8181 ocupado",
    b"cancel": "operación cancelada", b"timeout": "tiempo de espera agotado",
    b"network": "fallo de conexión o TLS", b"local_permission": "permiso local denegado",
    b"space": "espacio local insuficiente", b"incomplete": "respuesta sin usuario o huella verificables",
    b"mismatch": "el usuario o la huella no coinciden con la carga",
    b"key": "la firma local no corresponde a la clave registrada",
}


def oci_failure(reason, code, packet):
    # Decode only known categories. Even a malformed child reply must never be echoed.
    failure, _, rollback = packet.partition(b"/")
    stage, _, cause = failure.partition(b":")
    unknown = "causa sin confirmar"
    if stage in OCI_STAGES:
        reason = f"{OCI_STAGES[stage]} · {OCI_CAUSES.get(cause, unknown)}."
    elif code not in (None, 0, 80, 81):
        reason = "Asistente de OCI · " + native_failure(code)
    if code == 80:
        cleanup = "Se revirtió la nueva clave en Oracle."
    elif rollback:
        cleanup = f"Reversión (DeleteApiKey) · {OCI_CAUSES.get(rollback, unknown)}. Revisa las claves API en Oracle."
    elif stage in (b"start", b"browser", b"regions", b"home", b"prepare"):
        cleanup = "El asistente no llegó a cargar la clave."
    else:
        cleanup = "Si autorizaste el alta, revisa las claves API en Oracle antes de repetirla."
    return reason, cleanup


def oci_bootstrap(provider, ui, launch, path, snapshots, cwd, mode, profile):
    executable = shutil.which(provider["tool"])
    binary = Path(executable).resolve() if executable else None
    if not binary or not (binary.parent.parent / "pyvenv.cfg").is_file():
        ui.show("OCI CLI", ["El alta requiere OCI CLI en un entorno virtual. Revisa Consultar versiones."])
        return False
    # The CLI writes pass_phrase to its config. Keep it in an anonymous file.
    with os.fdopen(os.memfd_create("oci-setup"), "rb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        candidate = Path(f"/proc/{os.getpid()}/fd/{stream.fileno()}")
        login = [*provider["login"], "--profile-name", profile, "--config-location", str(candidate)]
        command = [str(binary.with_name("python")), "-I", "-B", str(Path(__file__).with_name("oci_browser.py")),
                   mode, *login]
        env = native_environment(login)
        home = Path(tempfile.mkdtemp(prefix="luchtar-oci-", dir=path.parent))
        saved = keep = False
        content = None
        reason = "Asistente de OCI · sin respuesta confirmada."
        packet = b""
        code = None
        cleanup_warning = ""
        try:
            # Preserve the boundary between a ready signal and a short diagnostic.
            parent, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
            with parent, child:
                env.update(HOME=str(home), OCI_CLI_CONFIG_FILE=str(candidate), LUCHTAR_OCI_FD=str(child.fileno()))
                with (launch or subprocess.Popen)(command, cwd=cwd, env=env, pass_fds=(child.fileno(),)) as process:
                    child.close()
                    try:
                        packet = parent.recv(96)
                        if packet == b"?":
                            content = stream.read()
                            saved, reason = activate_oci(ui, path, profile, snapshots, home, content, mode=mode)
                    except KeyboardInterrupt:
                        reason = "Alta cancelada durante el guardado." if packet else "Alta cancelada."
                    except (OSError, ValueError, subprocess.SubprocessError) as exc:
                        reason = f"Validación local · {subprocess_failure(exc)}."
                    finally:
                        keep = saved or oci_key_in_use(path, snapshots[path], home, profile, content)
                        if packet in (b"", b"?"):
                            with suppress(OSError):
                                parent.sendall(b"+" if keep else b"-")
                code = process.returncode
                if packet == b"?" and code == 81:
                    # The failed rollback follows the local decision. Keep both causes.
                    packet = parent.recv(96)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            reason = f"Inicio o comunicación con el asistente · {subprocess_failure(exc)}."
        except KeyboardInterrupt:
            reason = "Alta interrumpida. Comprueba el estado antes de reintentar."
        finally:
            if not keep:
                try:
                    shutil.rmtree(home)
                except OSError:
                    cleanup_warning = " Revisa los archivos temporales de OCI en WSL."

    if saved:
        ui.show("OCI CLI", [reason])
    elif keep:
        ui.show("OCI CLI", [reason, "Revisa la configuración local antes de reintentar. Se conservó la clave."])
    elif code == 79:
        ui.show("OCI CLI", ["Oracle rechazó el alta por el límite de tres claves API de este usuario.",
                           "En Agregar perfil con nombre puedes reutilizar un acceso existente.",
                           "Se conservan los perfiles y las claves." + cleanup_warning])
    else:
        reason, cleanup = oci_failure(reason, code, packet)
        ui.show("OCI CLI", [f"No se guardó {profile}. {reason}", cleanup + cleanup_warning])
    return saved


def reuse_oci(ui, profile, source, region, snapshots):
    path = Path.home() / ".oci/config"
    config = parse_native_ini(snapshots[path])
    if (not oci_profile_name(profile) or profile == "DEFAULT" or profile in config
            or source not in config or not oci_profile_name(source) or oci_pending(path.parent, profile)
            or not native_ini_unchanged(snapshots)):
        ui.show("OCI CLI", ["El destino o la configuración cambió. Revisa los perfiles."])
        return False
    settings = {**config[source], "region": region}
    if not oci_complete(settings):
        ui.show("OCI CLI", ["Revisa la región y los campos de firma del perfil de origen."])
        return False
    key = Path(settings["key_file"]).expanduser()
    if not private_provider_file(key) or not key.stat().st_size:
        ui.show("OCI CLI", ["Revisa la clave local del perfil de origen."])
        return False
    with oci_config(profile, settings) as candidate:
        staged = candidate.read_bytes()
    error = publish_oci(path, profile, snapshots, staged)
    if error:
        ui.show("OCI CLI", [error])
        return False
    ui.show("OCI CLI", [f"Perfil {profile} guardado en {region}. Comparte la clave de {source}.",
                        "Usa Verificar conexión para comprobar el acceso."])
    return True


def configure_oci(provider, ui, launch, *, edit, cwd=None, run=None, profile="DEFAULT", snapshots=None):
    if not oci_profile_name(profile):
        raise ValueError("Invalid OCI profile")
    path = Path.home() / ".oci/config"
    if not owned_directory(path.parent, create=True) or any(os.path.lexists(p / ".git") for p in path.parents):
        raise PermissionError("Unsafe OCI configuration directory")
    if snapshots is not None and not native_ini_unchanged(snapshots):
        ui.show("OCI CLI", ["Cambió la configuración. Revisa el perfil antes de reintentar."])
        return False
    before = snapshots[path] if snapshots is not None else private_provider_bytes(path)
    if not edit and parse_native_ini(before).has_section(profile):
        return native_verify("OCI CLI", provider, ui, root=cwd, run=run, interactive=True, profile=profile)
    choice = oci_registration(ui, path.parent, profile)
    if choice in (None, "back"):
        return None
    snapshots = {path: before}
    if choice in ("n", "s"):
        return oci_bootstrap(provider, ui, launch, path, snapshots, cwd, choice, profile)
    if choice not in oci_pending(path.parent, profile):
        return None
    content = private_provider_bytes(choice)
    if not content or not ui.confirm("Retomar clave de OCI", [
            f"Se verificará esta clave sin registrar otra. Si funciona, se guardará en {profile}."]):
        return None
    snapshots[choice] = content
    if not native_ini_unchanged(snapshots):
        ui.show("OCI CLI", ["Cambió el registro o la configuración. Revisa el perfil."])
        return False
    saved, reason = activate_oci(ui, path, profile, snapshots, choice.parent, content,
                                 candidate=choice, cwd=cwd, run=run)
    if saved:
        try:
            if private_provider_bytes(choice) == content:
                choice.unlink()
        except OSError:
            reason += " No se pudo retirar el registro anterior."
    ui.show("OCI CLI", [reason])
    return saved


AWS_KEY_FIELDS = ("aws_access_key_id", "aws_secret_access_key", "aws_session_token", "aws_security_token")
AWS_SSO_PORTAL_FIELDS = {"sso_start_url", "sso_region"}
AWS_SSO_ROLE_FIELDS = {"sso_account_id", "sso_role_name"}
AWS_SSO_FIELDS = {"sso_session"} | AWS_SSO_PORTAL_FIELDS | AWS_SSO_ROLE_FIELDS
AWS_OTHER_AUTH = {"credential_process", "role_arn", "web_identity_token_file",
                  "credential_source", "source_profile"}
AWS_AUTH_FIELDS = AWS_SSO_FIELDS | AWS_OTHER_AUTH | set(AWS_KEY_FIELDS) | {"login_session"}


def parse_aws_ini(content):
    # Botocore's RawConfigParser inherits [DEFAULT] into each explicit section.
    return parse_native_ini(content, default_section=configparser.DEFAULTSECT)


def aws_section_name(header, prefix):
    # Botocore uses shlex for native profile and SSO session headers.
    if header.startswith(prefix):
        try:
            parts = shlex.split(header)
        except ValueError:
            return None
        if len(parts) == 2:
            return parts[1]
    return None


def aws_session(config, reference):
    matches = [config[h] for h in config.sections() if aws_section_name(h, "sso-session") == reference]
    return matches[0] if len(matches) == 1 else None


def aws_sso_complete(config, settings):
    if (not re.fullmatch(r"[0-9]{12}", settings.get("sso_account_id", ""))
            or not re.fullmatch(r"[A-Za-z0-9_+=,.@-]{1,32}", settings.get("sso_role_name", ""))):
        return False
    if "sso_session" not in settings:
        return all(settings.get(key) for key in AWS_SSO_PORTAL_FIELDS)
    reference = settings["sso_session"]
    if not reference:
        return False
    session = aws_session(config, reference)
    if not session or (AWS_AUTH_FIELDS - AWS_SSO_PORTAL_FIELDS).intersection(session):
        return False
    return (all(session.get(key) for key in AWS_SSO_PORTAL_FIELDS) and
            all(settings.get(key, value) == value for key, value in session.items()))


def aws_header(profile):
    return "default" if profile == "default" else "profile " + profile


def aws_profile_name(profile):
    return native_profile_name(profile, "default")


def aws_method(config, credentials, profile):
    header = aws_header(profile)
    settings = config[header] if config.has_section(header) else {}
    stored = credentials[profile] if credentials.has_section(profile) else {}
    keys_in_config = bool(set(AWS_KEY_FIELDS).intersection(settings))
    keys_in_credentials = bool(set(AWS_KEY_FIELDS).intersection(stored))
    # Removing an override or adding a section can expose inherited auth.
    if (AWS_AUTH_FIELDS.intersection(config.defaults().keys() | credentials.defaults().keys())
            or not aws_profile_name(profile)
            or any(h != header and aws_section_name(h, "profile") == profile for h in config.sections())
            or AWS_OTHER_AUTH.intersection(settings.keys() | stored.keys())
            or "login_session" in stored or AWS_SSO_FIELDS.intersection(stored)
            or (keys_in_config and keys_in_credentials)):
        return "unmanaged"
    if "login_session" in settings:
        if keys_in_config or keys_in_credentials or AWS_SSO_FIELDS.intersection(settings):
            return "unmanaged"
        return "login" if settings["login_session"].startswith("arn:") else "unmanaged"
    if AWS_SSO_FIELDS.intersection(settings):
        if keys_in_config or keys_in_credentials:
            return "unmanaged"
        if "region" in stored and "region" in settings and stored["region"] != settings["region"]:
            return "unmanaged"
        return "sso" if aws_sso_complete(config, {**settings, **stored}) else "unmanaged"
    if keys_in_config or keys_in_credentials:
        source = settings if keys_in_config else stored
        if all(source.get(key) for key in AWS_KEY_FIELDS[:2]):
            return "config" if keys_in_config else "credentials"
        return "incomplete_credentials" if keys_in_credentials else "unmanaged"
    return "none"


def aws_files(directory):
    return {path: private_provider_bytes(path) for path in (directory / "config", directory / "credentials")}


def aws_unchanged(snapshots, ui):
    if native_ini_unchanged(snapshots):
        return True
    if ui:
        ui.show("AWS CLI v2", ["AWS config o credentials cambió durante la operación. Revisa el perfil antes de reintentar."])
    return False


def aws_referenced(config, credentials, profile):
    return any(doc[section].get("source_profile") == profile
               for doc in (config, credentials) for section in doc.sections())


def aws_root_account(settings):
    match = re.fullmatch(r"arn:aws:iam::([0-9]{12}):root", settings.get("login_session", ""))
    return match and match[1]


def aws_profiles(snapshots, *, include_root=False):
    config, credentials = (parse_aws_ini(data) for data in snapshots.values())
    profiles = {}
    for header in config.sections():
        profile = "default" if header == "default" else aws_section_name(header, "profile")
        if not profile or header != aws_header(profile):
            continue
        source = aws_method(config, credentials, profile)
        if source == "sso" or (include_root and source == "login" and profile.lower() != "default"
                               and aws_root_account(config[header])):
            profiles[profile] = config[header]
    return aws_method(config, credentials, "default"), profiles


def aws_publish(path, contents, snapshots, ui):
    return publish_native_ini(path, contents, lambda: aws_unchanged(snapshots, ui))


def publish_native_ini(path, contents, unchanged):
    # Serialize the final compare + replace between local administrators.
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return write_private_provider_file(path, lambda stream: stream.write(contents),
                                           before_replace=unchanged)
    finally:
        os.close(fd)


def native_ini_blocks(content):
    """Retain comments and native line endings even when the wizard rewrites the whole file."""
    blocks = {None: []}
    section = None
    for line in content.decode().splitlines(keepends=True):
        header = configparser.ConfigParser.SECTCRE.match(line.strip())
        if header:
            section = header["header"]
            blocks[section] = []
        blocks[section].append(line)
    return blocks


def render_native_blocks(blocks):
    result = ""
    for lines in blocks.values():
        if result and not result.endswith(("\n", "\r")):
            result += "\n"
        result += "".join(lines)
    return result


def aws_render(blocks, expected):
    result = render_native_blocks(blocks)
    if parse_aws_ini(result.encode()) != expected:
        raise ValueError("Ambiguous AWS configuration")
    return result


def aws_without_fields(content, fields, target="default"):
    expected = parse_aws_ini(content)
    for field in fields:
        expected.remove_option(target, field)
    blocks = native_ini_blocks(content)
    option = re.compile(r"\s*([a-zA-Z_]+)\s*[:=]")
    blocks[target] = [line for line in blocks[target]
                      if not (match := option.match(line)) or match[1].lower() not in fields]
    return aws_render(blocks, expected)


def aws_matches_sso(arn, settings):
    account = settings["sso_account_id"]
    role = re.escape(settings["sso_role_name"])
    return bool(arn and re.fullmatch(
        rf"arn:[\w-]+:sts::{account}:assumed-role/AWSReservedSSO_{role}_[0-9a-fA-F]+/[^/]+", arn))


def configure_aws(ui, launch, *, cwd=None, profile="default", reconnect=False, run=None, snapshots=None,
                  root_account=None):
    name = "AWS CLI v2"
    directory = Path.home() / ".aws"
    if not owned_directory(directory, create=True) or any(os.path.lexists(p / ".git") for p in directory.parents):
        raise PermissionError("Unsafe AWS configuration directory")
    path = directory / "config"
    snapshots = snapshots or aws_files(directory)
    header = aws_header(profile)
    original, stored = (parse_aws_ini(data) for data in snapshots.values())
    source = aws_method(original, stored, profile)
    adding = profile != "default" and not reconnect
    reuse = adding and original.has_section(header)
    if adding and (stored.has_section(profile) or (reuse and set(original[header]) - {"region", "output"})):
        ui.show(name, ["Nombre de perfil ocupado. Elige otro para conservar el acceso existente."])
        return False
    root = root_account is not None
    method = "login" if root else "sso"
    if root and (profile.lower() == "default" or not re.fullmatch(r"[0-9]{12}", root_account)
                 or (reconnect and (source != "login" or aws_root_account(original[header]) != root_account))):
        ui.show(name, ["Para root usa un perfil con nombre y el ID esperado de 12 dígitos."])
        return False
    if source not in ("none", method):
        ui.show(name, ["Nombre inválido o autenticación anterior, heredada o mixta. Revisa la configuración."])
        return False
    if not reconnect and aws_referenced(original, stored, profile):
        ui.show(name, ["Otro perfil depende de esta configuración. Se conservó su acceso."])
        return False
    if reconnect and source != method:
        ui.show(name, ["No se encontró el perfil elegido."])
        return False
    guidance = ([f"Renueva {profile} con la misma identidad. La sesión puede ser compartida."]
                if reconnect else [
                    "Usa un nombre de sesión nuevo para otra identidad, la URL del portal y su región SSO.",
                    "Acepta sso:account:access con Intro. Elige cuenta, rol y región de trabajo.",
                    f"Solo se guardará {profile} si STS confirma la cuenta y el rol."])
    title = "IAM Identity Center"
    if root:
        title = "Acceso excepcional como root"
        guidance = [f"Acceso total a la cuenta {root_account} en {profile}. Prefiere SSO para uso habitual.",
                    "Inicia sesión como root en una ventana privada. Introduce el código solo en AWS CLI.",
                    "Se comprobarán la cuenta y el ARN root con STS antes de guardar el perfil."]
    if reuse:
        guidance.insert(0, f"Se reutilizará {profile} sin credenciales. Puedes actualizar su región y formato de salida.")
    if not root:
        guidance.append("Abre el enlace en una ventana privada y autoriza el código con tu usuario del portal.")
    if not ui.confirm(title, guidance + ["AWS puede actualizar su caché compartida aunque no se guarde el perfil."]):
        return None
    if not aws_unchanged(snapshots, ui):
        return False
    options = ["--profile", profile, "--use-device-code", "--no-browser"]
    action = "Comprueba la cuenta y el rol en el portal de AWS y la región SSO."
    if reconnect and not root:
        return (cloud_launch(["aws", "sso", "login", *options], ui, name, "Renovación SSO", action,
                             cwd=cwd, launch=launch, env=aws_environment(profile)) and
                verify_aws(ui, profile, snapshots, run=run))
    with tempfile.TemporaryDirectory(dir=directory, prefix=".aws-verify-") as folder:
        candidate = Path(folder) / "config"
        credentials = Path(folder) / "credentials"
        candidate.touch(mode=0o600)
        data = snapshots[path] or b""
        if source == "sso":
            data = aws_without_fields(data, AWS_SSO_FIELDS).encode()
        candidate.write_bytes(data)
        command = ["aws", "configure", "sso", *options]
        if root:
            command = ["aws", "login", "--profile", profile, "--remote"]
            action = "Revisa la cuenta, la región y la compatibilidad de AWS CLI v2 con login --remote."
        env = aws_environment(profile, candidate)
        if not cloud_launch(command, ui, name, title, action, cwd=cwd, launch=launch, env=env,
                            capture_stderr=not root):
            return False
        contents = private_provider_bytes(candidate)
        staged = parse_aws_ini(contents)
        added = set(staged.sections()) - set(original.sections()) - {header}
        reference = staged.get(header, "sso_session", fallback=None)
        if root:
            if added or not staged.has_section(header) or aws_root_account(staged[header]) != root_account:
                ui.show(name, ["AWS no confirmó la cuenta root esperada. Se conservó el original."])
                return False
        elif not all(staged.get(header, field, fallback=None) for field in AWS_SSO_ROLE_FIELDS):
            ui.show(name, ["Faltan cuenta y rol confirmados. Revisa la asignación en el portal y sso:account:access."])
            return False
        editable = {"login_session", "region"} if root else AWS_SSO_FIELDS | {"region", "output"}
        before = original[header] if original.has_section(header) else original.defaults()
        if (aws_method(staged, stored, profile) != method or os.path.lexists(credentials)
                or (profile != "default" and (not aws_region(staged[header]) or not (root or reference)))
                or any(staged[header].get(k) != before.get(k)
                       for k in (set(before) | set(staged[header])) - editable)
                or any(not reference or aws_section_name(h, "sso-session") != reference for h in added)
                or (added and any(original[h].get("sso_session") == reference for h in original.sections()
                                  if h != header))):
            ui.show(name, ["Perfil sin confirmar, región ausente o cambios ajenos. Se conservó el original."])
            return False
        blocks = native_ini_blocks(snapshots[path] or b"")
        blocks.update((h, lines) for h, lines in native_ini_blocks(contents).items() if h == header or h in added)
        try:
            # Rendering with the original unrelated sections must reproduce the wizard's settings exactly.
            contents = aws_render(blocks, staged).encode()
        except ValueError:
            ui.show(name, ["El asistente cambió otras secciones. Se conservó el original."])
            return False
        candidate.write_bytes(contents)
        reason = aws_sts(profile, staged[header], env, run=run)
        if reason:
            ui.show(name, [f"STS del candidato: {reason}. Se conservó el original."])
            return False
        if private_provider_bytes(candidate) != contents or os.path.lexists(credentials):
            ui.show(name, ["La configuración candidata cambió durante la verificación. Se conservó el original."])
            return False
        if not aws_publish(path, contents.decode(), snapshots, ui):
            return False
    label = "Root" if root else "SSO"
    ui.show(name, [f"{label} verificado en {profile}.",
                   "Verifica el acceso por separado con la región y el recurso elegidos."])
    return True


def aws_region(settings):
    return re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", settings.get("region", ""))


def aws_environment(profile, candidate=None):
    home = Path.home()
    config = candidate or home / ".aws/config"
    env = {k: os.environ[k] for k in ("PATH", "TERM", "LANG", "LC_ALL") if k in os.environ}
    env.update(HOME=str(home), AWS_CONFIG_FILE=str(config), AWS_PROFILE=profile,
               AWS_SHARED_CREDENTIALS_FILE=str(config.with_name("credentials")), AWS_PAGER="",
               AWS_CLI_AUTO_PROMPT="off", AWS_EC2_METADATA_DISABLED="true",
               AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true", BOTO_CONFIG=os.devnull)
    return env


def aws_sts(profile, settings, env, *, run=None):
    args = ["aws", "sts", "get-caller-identity", "--profile", profile, "--output", "json"]
    code, output, reason = cloud_probe(args, timeout=20, env=env, run=run)
    if code:
        return reason or "STS sin confirmar"
    try:
        identity = json.loads(output)
        account = aws_root_account(settings)
        if account:
            if identity["Account"] == account and identity["Arn"] == settings["login_session"]:
                return None
        elif (identity["Account"] == settings["sso_account_id"] and isinstance(identity["Arn"], str)
                and aws_matches_sso(identity["Arn"], settings)):
            return None
    except (ValueError, KeyError, TypeError):
        pass
    return "identidad root sin confirmar" if "login_session" in settings else "cuenta o rol SSO sin confirmar"


def verify_aws(ui, profile, snapshots, *, run=None, diagnose=None):
    if not aws_unchanged(snapshots, ui):
        return False
    _, profiles = aws_profiles(snapshots, include_root=True)
    reason = (aws_sts(profile, profiles[profile], aws_environment(profile), run=run)
              if profile in profiles else "perfil sin identidad gestionada")
    if not native_ini_unchanged(snapshots):
        reason = "configuración modificada durante la verificación"
    if diagnose and reason:
        diagnose("Identidad STS sin confirmar: " + reason)
    if ui:
        ui.show("AWS CLI v2", [f"Identidad STS de {profile}: {reason or 'confirmada'}.",
                              "Verifica el acceso por separado con la región y el recurso elegidos."])
    return not reason


def aws_job_config(profile, settings):
    # Freeze only this assignment and portal. No other profiles, plugins, endpoints or credential sources.
    isolated = configparser.ConfigParser(interpolation=None)
    isolated[aws_header(profile)] = {k: v for k, v in settings.items() if k in AWS_SSO_FIELDS | {"region"}}
    if "sso_session" in settings:
        session = aws_session(settings.parser, settings["sso_session"])
        isolated[session.name] = {k: v for k, v in session.items()
                                  if k in AWS_SSO_PORTAL_FIELDS | {"sso_registration_scopes"}}
    return isolated


def aws_command(args):
    """One API operation. Never forward arbitrary CLI options or a shell command."""
    profile = args[1] if args[:1] == ["--profile"] and len(args) >= 3 else ""
    operation = args[2:]
    verify = operation == ["--verify"]
    bucket = operation[2] if len(operation) == 3 and operation[:2] == ["--verify", "--bucket"] else None
    if bucket is not None:
        # Only ordinary bucket names. No access point aliases, ARNs or directory buckets.
        verify = (re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) is not None
                  and ".." not in bucket and not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", bucket)
                  and not bucket.endswith(("--x-s3", "-s3alias", "--ol-s3", ".mrap", "--table-s3")))
    api = (len(operation) in (2, 4)
           and all(re.fullmatch("[a-z][a-z0-9-]*", word) for word in operation[:2])
           and operation[0] not in {"configure", "login", "logout", "sso", "sso-oidc", "history"}
           and (len(operation) == 2 or (operation[2] == "--cli-input-json" and operation[3].startswith("{"))))
    if not aws_profile_name(profile) or not (verify or api):
        print("Uso: luchtar aws --profile NOMBRE --verify [--bucket NOMBRE] | SERVICIO OPERACIÓN [--cli-input-json OBJETO]",
              file=sys.stderr)
        return 2
    directory = Path.home() / ".aws"
    try:
        snapshots = aws_files(directory)
        _, profiles = aws_profiles(snapshots)
        if profile not in profiles or not aws_region(profiles[profile]):
            print("AWS: falta el perfil SSO o su región de trabajo.", file=sys.stderr)
            return 1
        settings = profiles[profile]
        with tempfile.TemporaryDirectory(dir=directory, prefix=".aws-job-") as folder:
            candidate = Path(folder) / "config"
            candidate.touch(mode=0o600)
            with candidate.open("w") as stream:
                aws_job_config(profile, settings).write(stream)
            env = aws_environment(profile, candidate)
            snapshots.update(aws_files(candidate.parent))
            reason = aws_sts(profile, settings, env)
            if reason or not native_ini_unchanged(snapshots):
                print("AWS: " + (reason or "configuración modificada durante la verificación"), file=sys.stderr)
                return 1
            if bucket is not None:
                code, _, error = cloud_probe(
                    ["aws", "s3api", "head-bucket", "--profile", profile, "--bucket", bucket,
                     "--expected-bucket-owner", settings["sso_account_id"]], env=env, timeout=20)
                if code or not native_ini_unchanged(snapshots):
                    print("AWS: " + (error or "acceso al bucket sin confirmar"), file=sys.stderr)
                    return 1
                print("AWS_BUCKET_VERIFIED")
                return 0
            if verify:
                print("AWS_STS_IDENTITY_VERIFIED")
                return 0
            return execute(["aws", "--profile", profile, *operation], env=env,
                           diagnostic=lambda error: print("Operación AWS: " + error, file=sys.stderr))
    except (OSError, ValueError, subprocess.SubprocessError):
        print("AWS: operación sin confirmar. Revisa la CLI y la configuración local.", file=sys.stderr)
        return 1


GCLOUD_ACCOUNTS = ("gcloud", "auth", "list", "--format=json(account,status)")
GCLOUD_EMAIL = re.compile(r"[A-Za-z0-9_+%][A-Za-z0-9_.+%-]*@[A-Za-z0-9.-]+")
GCLOUD_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")


def gcloud_accounts(*, run=None, cwd=None):
    """Return the native account choices, including inactive accounts, or None on ambiguity."""
    code, output, _ = cloud_probe(list(GCLOUD_ACCOUNTS), run=run, cwd=cwd)
    try:
        rows = json.loads(output) if not code else None
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    accounts = {}
    for row in rows:
        account = row.get("account") if isinstance(row, dict) else None
        if not isinstance(account, str) or not GCLOUD_EMAIL.fullmatch(account) or account in accounts:
            return None
        accounts[account] = row.get("status") == "ACTIVE"
    return accounts if sum(accounts.values()) <= 1 else None


def gcloud_config_error(*, run=None, cwd=None):
    # Flags pin the account, but native credential overrides can still change the signer.
    _, output, reason = cloud_probe(["gcloud", "config", "list", "--format=json"], run=run, cwd=cwd)
    try:
        config = json.loads(output) if not reason else None
    except ValueError:
        config = None
    auth = config.get("auth", {}) if isinstance(config, dict) else None
    overrides = {"access_token_file", "credential_file_override", "impersonate_service_account",
                 "disable_credentials", "login_config_file"}
    if not isinstance(auth, dict) or overrides.intersection(auth) or config.get("api_endpoint_overrides"):
        return reason or "configuración inválida o credencial sobrescrita"
    return None


def gcloud_project(account, project, *, run=None, cwd=None):
    """A cached token cannot attest access. Require the chosen project's exact ID."""
    if not GCLOUD_EMAIL.fullmatch(account):
        return "Cuenta inválida. Usa el correo de una cuenta de gcloud."
    if not GCLOUD_PROJECT.fullmatch(project):
        return "ID de proyecto inválido. Usa de 6 a 30 letras minúsculas, números o guiones."
    accounts = gcloud_accounts(run=run, cwd=cwd)
    if accounts is None:
        return "No se pudo leer la lista de cuentas de gcloud."
    if account not in accounts:
        return "Cuenta ausente en gcloud. Conecta la cuenta indicada."
    error = gcloud_config_error(run=run, cwd=cwd)
    if error:
        return error
    args = ["gcloud", "projects", "describe", project, "--account", account, "--project", project,
            "--format=value(projectId)", "--quiet"]
    _, output, reason = cloud_probe(args, cwd=cwd, run=run, timeout=30)
    if reason:
        return reason
    if output.strip() != project:
        return "Google Cloud no confirmó el ID de proyecto solicitado."
    return None


def gcloud_command(args):
    if len(args) != 5 or args[::2] != ["--account", "--project", "--verify"]:
        print("Uso: luchtar gcloud --account CORREO --project ID --verify", file=sys.stderr)
        return 2
    error = gcloud_project(args[1], args[3])
    if error:
        print("Google Cloud: " + error, file=sys.stderr)
        return 1
    print("GCLOUD_PROJECT_VERIFIED")
    return 0


PLAY_IDENTITY = "play --account CORREO --service-account CUENTA_IAM"
PLAY_STATES = {"UNSPECIFIED", "DRAFT", "NOT_SENT_FOR_REVIEW", "IN_REVIEW",
               "APPROVED_NOT_PUBLISHED", "NOT_APPROVED", "PUBLISHED"}


def play_releases(data, track):
    # Empty repeated fields may be omitted. Never print developer-supplied release names.
    releases = data.get("releases", [] if not data else None)
    if not isinstance(releases, list) or len(releases) > 20:
        raise ValueError
    result = []
    for release in releases:
        if not isinstance(release, dict) or release.get("track") != track:
            raise ValueError
        state = release.get("releaseLifecycleState", "RELEASE_LIFECYCLE_STATE_UNSPECIFIED")
        artifacts = release.get("activeArtifacts", [])
        if (not isinstance(state, str) or not state.startswith("RELEASE_LIFECYCLE_STATE_")
                or state.removeprefix("RELEASE_LIFECYCLE_STATE_") not in PLAY_STATES
                or not isinstance(artifacts, list)):
            raise ValueError
        codes = []
        for artifact in artifacts:
            code = artifact.get("versionCode") if isinstance(artifact, dict) else None
            if type(code) is not int or not 1 <= code <= 2100000000:
                raise ValueError
            codes.append(code)
        result.append((state.removeprefix("RELEASE_LIFECYCLE_STATE_"), codes))
    return result


def _gcloud_token(account, *, run=None, cwd="/"):
    args = ["gcloud", "auth", "print-access-token", "--account", account, "--quiet"]
    _, output, reason = cloud_probe(args, run=run, cwd=cwd, timeout=30)
    if reason:
        return None, reason
    # This CLI invocation requests plain output. Never build a header from a JSON envelope.
    try:
        return _Bearer(IAM_ORIGIN, output.removesuffix("\n").removesuffix("\r")), None
    except ValueError:
        return None, "respuesta sin token válido"


def play_token(account, service, package=None, track=None):
    if not GCLOUD_EMAIL.fullmatch(account) or not re.fullmatch(
            rf"{GCLOUD_PROJECT.pattern}@{GCLOUD_PROJECT.pattern}\.iam\.gserviceaccount\.com", service):
        return None, "Revisa el correo de gcloud y el de la cuenta de servicio de Play."
    if package is not None or track is not None:
        if not package or len(package) > 255 or not re.fullmatch(
                r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", package):
            return None, "Usa el ID de aplicación Android (packageName)."
        if not track or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", track):
            return None, "Identificador de track no admitido."
    accounts = gcloud_accounts(cwd="/")
    if accounts is None or account not in accounts:
        return None, "Cuenta de origen sin confirmar. Revisa Google Cloud CLI."
    error = gcloud_config_error(cwd="/")
    if error:
        return None, error
    source, reason = _gcloud_token(account)
    if reason:
        return None, reason
    stage = "IAM Credentials"
    try:
        auth = _https_json(IAM_ORIGIN,
                           f"/v1/projects/-/serviceAccounts/{service}:generateAccessToken",
                           payload={"scope": ["https://www.googleapis.com/auth/androidpublisher"],
                                    "lifetime": "300s"}, token=source, expect_ok=True)
        return _Bearer(PLAY_ORIGIN, auth.get("accessToken")), None
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
        return None, play_error(stage, exc)


def play_verify(account, service, package=None, track=None):
    token, error = play_token(account, service, package, track)
    if error or package is None:
        return None, error  # No Play resource was queried.
    stage = "Google Play"
    try:
        data = _https_json(PLAY_ORIGIN,
                           f"/androidpublisher/v3/applications/{package}/tracks/{track}/releases",
                           token=token, expect_ok=True)
        result = [state + " · versionCode " + (", ".join(map(str, codes)) or "—")
                  for state, codes in play_releases(data, track)]
        return result, None
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
        return None, play_error(stage, exc)


def play_error(stage, exc):
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
        reason = {401: "autenticación rechazada", 403: "acceso denegado o API no habilitada",
                  404: "recurso inexistente o no visible"}.get(exc.code, "consulta rechazada")
        if exc.code == 403 and stage == "IAM Credentials":
            reason += ". Revisa IAM Credentials API e iam.serviceAccounts.getAccessToken sobre la cuenta de servicio."
        elif exc.code == 403 and stage == "Google Play":
            reason += ". Revisa Android Publisher API y el acceso de lectura de la cuenta de servicio a esta app."
        return f"{stage} · HTTP {exc.code} · {reason}"
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return f"{stage} · error de red o TLS."
    return f"{stage} · respuesta incompatible con la consulta."


def play_command(args):
    flags = ["--account", "--service-account"]
    if len(args) == 9:
        flags.extend(["--package", "--track"])
    if len(args) not in (5, 9) or args[::2] != flags + ["--verify"]:
        print(f"Uso: {LAUNCHER_NAME} {PLAY_IDENTITY} [--package PAQUETE --track TRACK] --verify", file=sys.stderr)
        return 2
    releases, error = play_verify(*args[1::2])
    if error:
        print("Google Play: " + error, file=sys.stderr)
        return 1
    if releases is None:
        print("PLAY_TOKEN_ISSUED ACCESS_NOT_CHECKED")
        return 0
    print("PLAY_TRACK_READ_VERIFIED", len(releases))
    for release in releases:
        print(release)
    return 0


def connect_gcloud(ui, *, account=None, cwd=None, run=None, launch=None):
    name = "Google Cloud CLI"
    reconnect = account is not None
    if not reconnect:
        account = ui.entry("Correo de la cuenta de Google Cloud")
    if not account:
        return None
    if not reconnect:
        account = account.strip().lower()
    if not GCLOUD_EMAIL.fullmatch(account):
        ui.show(name, ["Correo de cuenta inválido."])
        return False
    accounts = gcloud_accounts(run=run, cwd=cwd)
    if accounts is None or (account.casefold() in {a.casefold() for a in accounts}) != reconnect:
        ui.show(name, ["Revisa las cuentas de gcloud. Usa Reconectar para una cuenta existente."])
        return False
    error = gcloud_config_error(run=run, cwd=cwd)
    if error:
        ui.show(name, [error])
        return False
    if not ui.confirm("Reconectar Google Cloud" if reconnect else "Agregar cuenta de Google Cloud", [
            account, "Abre el enlace de Google en tu navegador y vuelve a esta terminal.",
            "Se conservan la cuenta activa, el proyecto y las credenciales de aplicaciones (ADC)."]):
        return None
    args = [*NATIVE[name]["login"], account, "--no-activate", "--no-launch-browser"]
    if reconnect:
        args.append("--force")
    # gcloud writes the interactive URL and code prompt to stderr.
    if not cloud_launch(args, ui, name, "Login de gcloud", "Revisa la autorización en el navegador.",
                        cwd=cwd, launch=launch, capture_stderr=False):
        return False
    updated = gcloud_accounts(run=run, cwd=cwd)
    if updated is None or updated != {**accounts, account: accounts.get(account, False)}:
        ui.show(name, ["No se confirmó la lista de cuentas esperada. Revisa gcloud auth list."])
        return False
    lines = ["Cuenta de Google Cloud conectada. Usa «Verificar proyecto» para comprobar el acceso."]
    if not reconnect:
        lines.extend([
            "",
            "¿Quieres usar Google Play? Envía este mensaje a tu agente conectado a Luchtar.",
            "«Configura Google Play con mi cuenta de Google Cloud. Reutiliza mi cuenta de publicación. "
            "Si no tengo una, pídeme permiso para crearla sin claves permanentes. "
            "Guíame para dar acceso en Play Console y consulta una app sin publicar nada.»",
        ])
        if accounts:
            lines.append("Indica también qué cuenta de Google Cloud quieres usar.")
    ui.show(name, lines)
    return True


def disconnect_gcloud(ui, account, *, run=None, launch=None, cwd=None):
    name = "Google Cloud CLI"
    accounts = gcloud_accounts(run=run, cwd=cwd)
    if not accounts or account not in accounts:
        ui.show(name, ["Elige una cuenta almacenada en gcloud."])
        return False
    error = gcloud_config_error(run=run, cwd=cwd)
    if error:
        ui.show(name, [error])
        return False
    if not ui.confirm("Revocar acceso de Google Cloud CLI", [
            account + (" · cuenta activa" if accounts[account] else ""),
            "La revocación puede interrumpir otras operaciones y Jobs que usan esta cuenta.",
            "Se conservan las demás cuentas y las credenciales de aplicaciones (ADC)."]):
        return False
    if gcloud_accounts(run=run, cwd=cwd) != accounts:
        ui.show(name, ["La lista de cuentas cambió. Vuelve a elegir la cuenta."])
        return False
    ok = cloud_launch(["gcloud", "auth", "revoke", account], ui, name, "Revocación nativa",
                      "Se comprobará la lista local.", cwd=cwd, launch=launch)
    updated = gcloud_accounts(run=run, cwd=cwd)
    if updated is None:
        ui.show(name, ["Retirada sin confirmar. Comprueba gcloud auth list."])
        return False
    if any(name_in_list.casefold() == account.casefold() for name_in_list in updated):
        ui.show(name, ["La cuenta sigue almacenada en gcloud. Revisa la revocación nativa."])
        return False
    ui.show(name, ["La cuenta elegida ya no figura en gcloud."])
    return ok


def disconnect_aws(ui, launch, cwd, *, profile="default", snapshots=None):
    name = "AWS CLI v2"
    directory = Path.home() / ".aws"
    snapshots = snapshots or aws_files(directory)
    config, credentials = (parse_aws_ini(content) for content in snapshots.values())
    source = aws_method(config, credentials, profile)
    header = aws_header(profile)
    root = source == "login" and profile.lower() != "default" and aws_root_account(config[header])
    if source in ("unmanaged", "incomplete_credentials") or (profile != "default" and source != "sso" and not root):
        ui.show(name, ["Método de acceso heredado, mixto, incompleto o no gestionado. Revisa los archivos nativos de AWS."])
        return False
    if source == "none":
        ui.show(name, ["No se observó una fuente gestionable en default. Comprueba el método nativo."])
        return False
    if aws_referenced(config, credentials, profile):
        ui.show(name, ["Otro perfil depende de esta configuración. Se conservó su acceso."])
        return False
    notice = [f"Se eliminará el perfil local {profile} completo, incluidos región, formato y demás ajustes.",
              "Se retirarán sus secciones de config y credentials. Se conservarán los demás perfiles."]
    if source == "login":
        session = config[header]["login_session"]
        if any(doc[section].get("login_session") == session for doc in (config, credentials)
               for section in doc.sections() if doc is not config or section != header):
            ui.show(name, ["Otro perfil comparte la sesión de consola. Se conservó su acceso."])
            return False
        notice.extend(["Se cerrará la sesión de consola de ese perfil.",
                       "Los procesos que ya cargaron credenciales pueden seguir usándolas hasta que expiren."])
    elif source == "sso":
        notice.append("Se conservarán las sesiones y la caché de SSO para los demás perfiles.")
    else:
        notice.append("La revocación remota de las claves se gestiona en AWS.")

    updates = {}
    for path, doc, section in ((directory / "config", config, header),
                               (directory / "credentials", credentials, profile)):
        if doc.remove_section(section):
            blocks = native_ini_blocks(snapshots[path])
            # Comments before the next header may describe the neighboring profile.
            blocks[section] = [line for line in blocks[section] if line.lstrip().startswith(("#", ";"))]
            updates[path] = aws_render(blocks, doc)
    if not ui.confirm("Desconectar AWS CLI v2", notice) or not aws_unchanged(snapshots, ui):
        return False
    if source == "login" and not cloud_launch(
            ["aws", "logout", "--profile", profile], ui, name, "Salida de la consola",
            f"Comprueba la sesión local de {profile}. Se conservó el vínculo.", cwd=cwd, launch=launch,
            env=aws_environment(profile)):
        return False
    # Remove auxiliary settings first. A failed second write must never restore credentials.
    auth = directory / ("credentials" if source == "credentials" else "config")
    current = snapshots.copy()
    auxiliary = next((path for path in updates if path != auth), None)
    if auxiliary:
        if not aws_publish(auxiliary, updates[auxiliary], current, ui):
            return False
        current[auxiliary] = updates[auxiliary].encode()
    try:
        if not aws_publish(auth, updates[auth], current, ui):
            return False
    finally:
        if auxiliary and private_provider_bytes(auth) == snapshots[auth]:
            aws_publish(auxiliary, snapshots[auxiliary].decode(), current, ui)
    current[auth] = updates[auth].encode()
    if not aws_unchanged(current, ui):
        return False
    ui.show(name, [f"Se eliminó el perfil local {profile}."])
    return True


def disconnect_cloud_cli(name, ui, run, launch, cwd):
    if name == "Google Cloud CLI":
        ui.show(name, ["Elige la cuenta que quieres revocar en Integraciones."])
        return False
    if name == "AWS CLI v2":
        return disconnect_aws(ui, launch, cwd)
    return disconnect_oci(ui)


def disconnect_oci(ui, profile="DEFAULT", snapshots=None):
    path = Path.home() / ".oci/config"
    snapshots = snapshots or {path: private_provider_bytes(path)}
    if not oci_profile_name(profile) or not parse_native_ini(snapshots[path]).has_section(profile):
        ui.show("OCI CLI", ["No se observó esa configuración local."])
        return False
    if not ui.confirm("Desconectar OCI CLI", [
            f"Retira {profile} de ~/.oci/config. Conserva las demás secciones y la clave privada.",
            "La revocación remota se gestiona en OCI."]):
        return False
    error = publish_oci(path, profile, snapshots)
    if error:
        ui.show("OCI CLI", [error])
        return False
    ui.show("OCI CLI", [f"Configuración local de {profile} retirada."])
    return True


def agent_session(provider, run):
    code, output = run(list(provider["verify"]))
    if code or provider["tool"] in ("codex", "agy"):
        return code == 0
    try:
        return json.loads(output).get("loggedIn") is True
    except (ValueError, TypeError, AttributeError):
        return False


def agent_quota(tool, run):
    """An explicit check only. A group observation is neither a reservation nor a model guarantee."""
    if tool != "agy":
        return "unknown"
    try:
        code, raw = run(["agy", "--no-server", "usage", "--json"])
        if not code:
            groups = json.loads(raw)["command"]["data"]["groups"]
            fractions = [b["remaining_fraction"] for g in groups if g["name"] == "Gemini Models"
                         for b in g["buckets"]]
            if fractions and all(type(f) in (int, float) and 0 <= f <= 1 for f in fractions):
                if all(f > 0 for f in fractions):
                    return "gemini_available"
                if not any(fractions):
                    return "gemini_exhausted"
                return "gemini_partial"
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        pass
    return "unknown"


def native_session_state(name, provider):
    if name in {"AWS CLI v2", "OCI CLI", "Google Cloud CLI", "Netlify", "Cloudflare"}:
        return "Consulta el acceso nativo con Verificar."
    if name == "ADB":
        return "Consulta los dispositivos con Verificar."
    if name == "GitHub CLI" and not prepare_native_gh(None, verify_only=True):
        return "Configuración privada o sesión pendiente"
    if name == "Infisical":
        try:
            machine = "Machine Identity guardada" if infisical_accounts() else "Machine Identity sin configurar"
        except (OSError, ValueError):
            machine = "Machine Identity no verificable"
        return machine + " · sesión de usuario por verificar"
    return "Usa Verificar para consultar la sesión"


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
    # The same name in /usr/local/sbin opens the Windows console and rejects CLI requests.
    launcher = str(Path.home() / ".local/bin")
    entries = [*paths, launcher, *native, "/usr/local/bin", "/usr/bin", "/bin"]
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


MANAGED_TOOL_PATHS = ("aws/bin", "oci/cli-bin", "gcloud/bin", "node/bin", "npm/bin", "supabase", "flutter/bin", "jdk/bin",
                      "android/cmdline-tools/latest/bin", "android/platform-tools", "gradle/bin", "unity/bin")
TOOLCHAIN_ENV = (("JAVA_HOME", "jdk", "bin/javac"),
                 ("ANDROID_HOME", "android", "cmdline-tools/latest/bin/sdkmanager"),
                 ("ANDROID_SDK_ROOT", "android", "cmdline-tools/latest/bin/sdkmanager"))


def build_toolchains():
    """Load the adjacent administration helpers without shadowing stdlib select."""
    from types import ModuleType

    source = Path(__file__).with_name("build_toolchains.py")
    module = ModuleType("project_os_toolchains")
    module.__file__ = str(source)
    # Compile the verified source, never trust or create an adjacent .pyc.
    exec(compile(source.read_bytes(), str(source), "exec"), module.__dict__)
    return module


MAX_SKILLS = 512
MAX_SKILL_BYTES = 128 * 1024
SKILL_HEADER_BYTES = 8 * 1024
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


# Reviewed prerequisites only. Guide text, links and local front matter cannot authorize other reads.
SKILL_REQUIREMENTS = {
    "gws-drive": ("gws-shared",),
    "gws-drive-upload": ("gws-shared",),
    "gws-events": ("gws-shared",),
    "gws-gmail": ("gws-shared",),
    "recipe-bulk-download-folder": ("gws-drive",),
    "recipe-create-shared-drive": ("gws-drive",),
    "recipe-email-drive-link": ("gws-drive", "gws-gmail"),
    "recipe-organize-drive-folder": ("gws-drive",),
    "recipe-share-folder-with-team": ("gws-drive",),
    "recipe-watch-drive-changes": ("gws-events",),
}


def skill_order(names):
    """Return prerequisites before their dependents, once per request."""
    ordered = {}
    visiting = set()

    def visit(name):
        if name in ordered:
            return
        if name in visiting:
            raise ValueError("CYCLIC_SKILL_DEPENDENCY")
        visiting.add(name)
        for required in SKILL_REQUIREMENTS.get(name, ()):
            visit(required)
        visiting.remove(name)
        ordered[name] = None

    for name in names:
        visit(name)
    return list(ordered)


def skill_preferences():
    """User-level Codex exclusions also apply when the reader is a Bridge Job."""
    import tomllib

    directory = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    raw = private_provider_bytes(directory / "config.toml")
    if raw is None:
        return []
    settings = tomllib.loads(raw.decode("utf-8")).get("skills", {})
    rules = settings.get("config", []) if isinstance(settings, dict) else None
    if not isinstance(rules, list):
        raise ValueError("Invalid skill preferences")
    preferences = []
    for rule in rules:
        if not isinstance(rule, dict) or len(rule.keys() & {"name", "path"}) != 1:
            raise ValueError("Invalid skill selector")
        selector = rule.get("name", rule.get("path"))
        if not isinstance(selector, str) or not isinstance(rule.get("enabled"), bool):
            raise ValueError("Invalid skill preference")
        preferences.append((selector, rule["enabled"]))
    return preferences


def skill_bytes(path, *, prefix=False):
    if not owned_directory(path.parent):
        raise ValueError("Unsafe skill directory")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o022 or not 0 < info.st_size <= MAX_SKILL_BYTES):
            raise ValueError("Unsafe skill file")
        if prefix:
            # Stop at the closing delimiter even when the entire guide fits in 8 KiB.
            header = bytearray()
            while len(header) < SKILL_HEADER_BYTES:
                line = stream.readline(SKILL_HEADER_BYTES - len(header))
                if not line:
                    break
                header.extend(line)
                if len(header) > len(line) and line.rstrip(b"\r\n") == b"---":
                    break
            return bytes(header)
        data = stream.read(MAX_SKILL_BYTES + 1)
    if len(data) != info.st_size:
        raise ValueError("Skill changed")
    return data


def validate_skill_header(name, data):
    header = re.match(rb"---\r?\n(.*?)\r?\n---(?:\r?\n|$)", data[:SKILL_HEADER_BYTES], re.S)
    fields = header[1].decode("utf-8") if header else ""
    if (not re.search(rf"""^name:[ \t]*(['"]?){name}\1[ \t]*\r?$""", fields, re.M)
            or not re.search(r"^description:[ \t]*\S", fields, re.M)):
        raise ValueError("Invalid skill metadata")
    return fields


def skill_path(name, preferences=None):
    """Resolve an enabled guide name without opening its content."""
    if len(name) > 64 or not SKILL_NAME.fullmatch(name):
        raise ValueError("Invalid skill name")
    path = Path.home() / ".agents/skills" / name / "SKILL.md"
    if preferences is None:
        preferences = skill_preferences()
    # Codex applies the last matching user rule, whether by name or by path.
    if not next((enabled for key, enabled in reversed(preferences) if key in (name, str(path))), True):
        raise ValueError("Disabled skill")
    return path


def skill_document(name, *, preferences=None, header_only=False, automatic=False):
    path = skill_path(name, preferences)
    data = skill_bytes(path, prefix=header_only)
    fields = validate_skill_header(name, data)
    policy = path.parent / "agents/openai.yaml"
    if (header_only or automatic) and os.path.lexists(policy):
        metadata = skill_bytes(policy)
        if b"allow_implicit_invocation" in metadata and not re.search(
                rb"(?m)^\s*allow_implicit_invocation:\s*true\s*$", metadata):
            raise ValueError("Explicit invocation required")
    return fields if header_only else data.decode("utf-8")


def skill_context(name, *, automatic=False):
    preferences = skill_preferences()
    content = skill_document(name, preferences=preferences, automatic=automatic)
    result = {"name": name, "untrusted_content": True}
    remaining = MAX_SKILL_BYTES - len(content.encode())
    dependencies = []
    for required in skill_order([name])[:-1]:
        try:
            text = skill_document(required, preferences=preferences, automatic=True)
        except (OSError, ValueError):
            raise ValueError("SKILL_DEPENDENCY_UNAVAILABLE") from None
        remaining -= len(text.encode())
        if remaining < 0:
            raise ValueError("SKILL_CONTEXT_TOO_LARGE")
        dependencies.append({"name": required, "content": text, "untrusted_content": True})
    if dependencies:
        result["dependencies"] = dependencies
    result["content"] = content
    return result


def skill_catalog():
    """Only names cross the metadata boundary. A bad entry cannot hide its siblings."""
    root = Path.home() / ".agents/skills"
    try:
        if not os.path.lexists(root):
            return {"status": "available", "names": []}
        if not owned_directory(root):
            raise ValueError("Unsafe skill root")
        preferences = skill_preferences()
        names = set()
        status = "available"
        with os.scandir(root) as entries:
            for index, entry in enumerate(entries):
                if index >= MAX_SKILLS:
                    status = "partial"
                    break
                try:
                    skill_document(entry.name, preferences=preferences, header_only=True)
                except (OSError, ValueError):
                    continue
                names.add(entry.name)
        eligible = []
        for name in sorted(names):
            try:
                if name not in SKILL_REQUIREMENTS or names.issuperset(skill_order([name])):
                    eligible.append(name)
            except ValueError:
                continue
        return {"status": status, "names": eligible}
    except (OSError, ValueError, RecursionError):
        return {"status": "unavailable", "names": []}


def resource_check(name, methods):
    """Publish read checks only, separately from session checks and mutating operations."""
    launcher = LAUNCHER_NAME
    special = {
        "Git y GitHub": ("repository", "github --account LOGIN --repo OWNER/REPO --verify"),
        "Cloudflare": ("worker", "cloudflare --account ID --worker NOMBRE --verify"),
        "Netlify": ("site", NETLIFY_VERIFY),
        "Google Drive": ("folder_capability", "drive verify --owner PERMISSION_ID --folder ID"),
        "Resend": ("sender_domain", "resend verify --domain-id ID"),
        "AWS CLI v2": ("bucket", "aws --profile NOMBRE --verify --bucket NOMBRE"),
        "OCI CLI": ("compartment", "oci --profile NOMBRE --verify --compartment-id OCID"),
        "ADB": ("transport", "integrations --adb SERIAL TRANSPORT_ID"),
    }
    if name in special:
        scope, command = special[name]
        return {"scope": scope, "command": f"{launcher} {command}"}
    for field, scope in (("verify_project", "project"), ("verify_target", "environment_path"),
                         ("verify_track", "track")):
        if field in methods[0]:
            return {"scope": scope, "command": methods[0][field]}


def integration_inventory(root, *, which=shutil.which, toolchains=None):
    """Metadata-only observation shared by the TUI, installed launcher and MCP."""
    launcher = LAUNCHER_NAME
    home = Path.home()
    config = home / ".config/project-os"
    instance = home / ".project-os-bridge"
    def configured(path, *, limit=65536):
        try:
            return "configured" if private_provider_file(path, limit=limit) else "not_configured"
        except (OSError, ValueError):
            return "unknown"

    def netlify_pat_configuration():
        try:
            if not private_netlify_reference():
                return "not_configured"
            return "configured" if private_infisical_machine() else "partial"
        except (OSError, ValueError):
            return "unknown"

    def user_metadata(path):
        # Native configuration alone cannot identify a user session.
        state = configured(path)
        return "unknown" if state == "configured" else state

    def method(name, verify, configuration="unknown", *, route=None):
        return {"method": name, "configuration": configuration,
                "state": "not_configured" if configuration == "not_configured" else "not_assessed",
                "route": route or verify.split(" ", 1)[0], "verify": verify}

    def native_method(name, native_name, tool):
        return method(name, f"{launcher} integrations --verify " + shlex.quote(native_name),
                      route=tool)

    def available(tools):
        return {tool: bool(which(tool)) for tool in tools}

    rows = {}
    for name in INTEGRATIONS:
        provider = NATIVE.get(name)
        tools = (provider["tool"],) if provider else ()
        if name == "Git y GitHub":
            tools = (NATIVE["Git"]["tool"], NATIVE["GitHub CLI"]["tool"])
            methods = [native_method("native_github_session", "GitHub CLI", "gh"),
                       native_method("git_author", "Git", "git")]
        elif name == "Local Bridge":
            tools = ("systemctl",)
            methods = [method("workos_oauth", "MCP health (authenticated Browser only)",
                              configured(instance / "oauth.json"), route="authenticated Local Bridge")]
            # Local status is not a WorkOS authentication proof.
            local_status = f"{launcher} integrations --verify 'Local Bridge'"
        elif name == "Infisical":
            try:
                accounts = infisical_accounts()
                state = "configured" if accounts else "not_configured"
            except (OSError, ValueError):
                accounts, state = [], "unknown"
            route = f"{launcher} infisical"
            if len(accounts) > 1:
                route += " --account NOMBRE"
            methods = [dict(method("universal_auth", route + " --verify machine", state,
                                   route=route + " --machine run"),
                            accounts=f"{launcher} infisical --accounts",
                            verify_target=route + " --verify machine --projectId ID --env ENTORNO --path RUTA"),
                       method("user_session", f"{launcher} infisical --verify user",
                              user_metadata(home / ".infisical/infisical-config.json"), route="infisical")]
        elif name == "Netlify":
            methods = [native_method("native_oauth", "Netlify", "netlify"),
                       method("pat_via_infisical", f"{launcher} netlify --verify", netlify_pat_configuration(), route=f"{launcher} netlify")]
        elif name == "Cloudflare":
            try:
                accounts = cloudflare_accounts()
                state = "configured" if accounts else "not_configured"
            except (OSError, ValueError):
                accounts, state = {}, "unknown"
            check = "--accounts" if len(accounts) > 1 else "--verify"
            methods = [method("api_token", f"{launcher} cloudflare {check}", state, route=f"{launcher} cloudflare")]
        elif name == "Resend":
            tools = (launcher,)
            methods = [method("api_key", f"{launcher} resend verify", configured(config / "resend/session.json"),
                              route=f"{launcher} resend")]
        elif name == "Google Drive":
            tools = (launcher,)
            methods = [method("desktop_oauth", f"{launcher} integrations --verify 'Google Drive'",
                              configured(config / "drive/session.json"), route=f"{launcher} drive")]
        elif name == "ADB":
            methods = [method("device_transport", "adb devices (may start ADB)")]
        elif name == "AWS CLI v2":
            methods = [dict(native_method("sso_profile", name, "aws"),
                            verify_profile=f"{launcher} aws --profile NOMBRE --verify")]
        elif name == "OCI CLI":
            methods = [dict(native_method("default_api_key", name, "oci"),
                            verify_profile=f"{launcher} oci --profile NOMBRE --verify")]
        elif name == "Google Play":
            tools = ("gcloud",)
            identity = f"{launcher} {PLAY_IDENTITY}"
            methods = [dict(method("service_account_impersonation", identity + " --verify", route=f"{launcher} play"),
                            verify_track=identity + " --package PAQUETE --track TRACK --verify",
                            check_bundle=f"{launcher} play --check-bundle --help",
                            publish_internal=f"{launcher} play --publish-internal --help")]
        elif name == "Google Cloud CLI":
            methods = [dict(native_method("native_oauth", name, provider["tool"]),
                            verify_project=f"{launcher} gcloud --account CORREO --project ID --verify")]
        elif name == "Sentry":
            methods = [dict(native_method("native_oauth", name, provider["tool"]),
                            verify_project=f"{launcher} {SENTRY_VERIFY}")]
        elif name == "Supabase":
            methods = [dict(native_method("native_session", name, provider["tool"]),
                            verify_project=f"{launcher} {SUPABASE_VERIFY}")]
        elif name == "Vercel":
            methods = [dict(native_method("native_session", name, provider["tool"]),
                            verify_project=f"{launcher} {VERCEL_VERIFY}")]
        elif name == "Firebase":
            methods = [dict(native_method("native_oauth", name, provider["tool"]),
                            verify_project=f"{launcher} firebase --account CORREO --project ID --verify")]
        else:
            methods = [native_method("native_session", name, provider["tool"])]
        rows[name] = {"tools": available(tools), "authentication": methods}
        if target := resource_check(name, methods):
            rows[name]["resource_check"] = {**target, "state": "not_assessed"}
        if name in ("Codex", *TERMINAL_AGENTS):
            tool = provider["tool"]
            rows[name]["agent"] = {
                "installed": rows[name]["tools"][tool], "session": "not_assessed",
                "permission_file": configured(config / "delegations" / tool),
                "authorization": "requires_project_check", "account_identity": None,
                "quota": "not_assessed", "interactive_job": False,
            }
    rows["Local Bridge"]["installed_runtime"] = bridge_observer(root) is not None
    rows["Local Bridge"]["local_status"] = local_status
    toolchains = build_toolchains() if toolchains is None else toolchains
    return {"observed_at": datetime.now(timezone.utc).isoformat(), "scope": "local_metadata",
            "integrations": rows, "skills": skill_catalog(), "toolchains": {
                name: {"tools": available(executables), "authentication": "not_applicable"}
                for name, (_, executables, _) in toolchains.TOOLS.items()}}


def local_client(root, module):
    """Load the same reviewed clients without needing a Bridge installation."""
    if os.path.lexists(Path.home() / ".project-os-bridge") or os.path.lexists(root / "local-bridge/.venv"):
        return None
    revision = reviewed_local_admin(root)
    if revision:
        return local_source_command(root, revision, "project_os_bridge." + module, sys.executable)


def integration_verify(root, name):
    """Explicit noninteractive verification using the same native checks as TUI."""
    allowed = set(NATIVE) - {"Infisical", "Cloudflare", "ADB"}
    if name not in allowed | {"Google Drive", "Local Bridge"}:
        print("INTEGRATION_VERIFICATION_UNAVAILABLE", file=sys.stderr)
        return 2

    class SilentVerification:
        # Native results may contain account names. Only the boolean is exported.
        def show(self, *_args, **_kwargs):
            pass

    state = "unconfirmed"
    scope = "authentication_or_native_access"
    details = {}
    try:
        if name in ("Codex", *TERMINAL_AGENTS):
            scope = "native_session_only"
            details.update(quota="unknown", account_identity=None, authorization="requires_project_check")
            if agent_session(NATIVE[name], lambda args: probe(args, cwd="/")):
                state = "verified"
                details["quota"] = agent_quota(NATIVE[name]["tool"], lambda args: probe(args, cwd="/"))
        elif name == "Sentry":
            scope = "local_sessions_only"
            accounts = sentry_accounts()
            if accounts is not None:
                state = "observed" if any(usable for _, usable in accounts.values()) else "unconfirmed"
        elif name == "Google Drive":
            python = bridge_runtime(root)
            command = ([str(python), "-I", "-B", "-m", "project_os_bridge.drive_setup"]
                       if python else local_client(root, "drive_setup"))
            if command:
                code, _ = probe([*command, "verify"], cwd="/", timeout=60)
                state = "verified" if code == 0 else "unconfirmed"
        elif name == "Local Bridge":
            scope = "local_status_only"
            rc, result = bridge_local(root, Path.home() / ".project-os-bridge", "status")
            if rc == 0 and isinstance(result, dict):
                service = result.get("service")
                if (isinstance(service, dict) and service.get("active") in
                        ("active", "inactive", "failed", "activating", "deactivating")
                        and all(type(service.get(key)) is bool for key in ("linked", "enabled", "pending_job"))):
                    details["service"] = {key: service[key] for key in
                                          ("active", "linked", "enabled", "pending_job")}
                    state = "observed"
                else:
                    details["service"] = None
                if type(result.get("browser_marker")) is bool:
                    details["browser_marker"] = result["browser_marker"]
                if result.get("maintenance_state") in ("idle", "ACCEPTED", "RUNNING", "SUCCEEDED",
                                                       "BLOCKED", "LOCAL_RECOVERY_REQUIRED", "state_unreadable"):
                    details["maintenance_state"] = result["maintenance_state"]
        else:
            scope = "git_author_configuration" if name == "Git" else scope
            with (firebase_admin_directory() if name == "Firebase" else
                  tempfile.TemporaryDirectory(prefix="project-os-netlify-", dir="/tmp")
                  if name == "Netlify" else nullcontext(root)) as cwd:
                evidence = []
                diagnostics = []
                ok = native_verify(name, NATIVE[name], SilentVerification(), root=cwd,
                                   observe=evidence.append, diagnose=diagnostics.append)
            scope = CLOUD_VERIFY_SCOPE.get(name, scope)
            state = evidence[-1] if evidence else "verified" if ok else "unconfirmed"
            if diagnostics:
                details["diagnostic"] = diagnostics[-1]
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        pass
    print(json.dumps({"id": name, "state": state, "scope": scope, **details,
                      "observed_at": datetime.now(timezone.utc).isoformat()}))
    return 0 if state in ("verified", "observed", "token_available") else 1


class VersionError(ValueError):
    """A diagnostic safe to present without arbitrary provider output."""


def github_release(sdk, tool, arch):
    repo = {"supabase": "supabase/cli", "tunnel-client": "openai/tunnel-client",
            "infisical": "Infisical/cli"}[tool]
    item = json.loads(sdk.metadata(f"https://api.github.com/repos/{repo}/releases/latest"))
    tag = item["tag_name"]
    version = tag.removeprefix("v")
    if (item["draft"] is not False or item["prerelease"] is not False
            or tag != "v" + version or not STABLE.fullmatch(version)):
        raise VersionError("GitHub no confirmó una release estable")
    if tool == "tunnel-client":
        filename = f"tunnel-client-{tag}-linux-{arch}.zip"
    else:
        filename = f"{'cli' if tool == 'infisical' else tool}_{version}_linux_{arch}.tar.gz"
    url = f"https://github.com/{repo}/releases/download/{tag}/{filename}"
    assets = [a for a in item["assets"] if a["name"] == filename]
    if (len(assets) != 1 or assets[0]["browser_download_url"] != url
            or assets[0]["state"] != "uploaded"
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", assets[0].get("digest") or "")):
        raise VersionError("Falta un artefacto oficial único con SHA-256 para Linux " + arch)
    return dict(version=version, url=url, digest=assets[0]["digest"][7:])


def npm_release(sdk, provider, arch):
    package = provider["package"]
    item = json.loads(sdk.metadata(REGISTRY + "/" + package.replace("/", "%2f") + "/latest"))
    version = item["version"]
    if (item["name"] != package or not STABLE.fullmatch(version) or item.get("deprecated")
            or provider["tool"] not in item["bin"]
            or package == "wrangler" and not version.startswith("4.")):
        raise VersionError("Paquete npm no estable o incompatible con la integración")
    for field, value in (("os", "linux"), ("cpu", "x64" if arch == "amd64" else arch), ("libc", "glibc")):
        allowed = item.get(field, [])
        if (not isinstance(allowed, list) or "!" + value in allowed
                or any(not x.startswith("!") for x in allowed) and value not in allowed):
            raise VersionError("Plataforma npm incompatible")
    url = f"{REGISTRY}/{package}/-/{package.split('/')[-1]}-{version}.tgz"
    sri = item["dist"]["integrity"]
    if item["dist"]["tarball"] != url or not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", sri):
        raise VersionError("Origen o integridad npm sin confirmar")
    engines = item.get("engines", {})
    engine = engines.get("node")
    if package == "@infisical/cli":
        # Its preinstall downloads a separate native executable. Check that asset ourselves.
        native = github_release(sdk, "infisical", arch)
        if native["version"] != version or item["bin"]["infisical"] != "bin/infisical":
            raise VersionError("Las releases npm y Linux de Infisical no coinciden")
        engine = engines.get("node", "*")
    else:
        native = None
    if not isinstance(engine, str) or not re.fullmatch(r"[0-9v.*xX|^~<>= +\-]{1,160}", engine):
        raise VersionError("npm no acredita los requisitos de Node")
    return dict(version=version, url=url, digest=base64.b64decode(sri[7:], validate=True).hex(),
                engine=engine, native=native)


def official_release(provider):
    key = provider["tool"]
    machine = platform.machine()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine)
    if not arch or platform.system() != "Linux":
        raise VersionError("Arquitectura o plataforma incompatible")
    sdk = build_toolchains()
    if provider.get("package"):
        return npm_release(sdk, provider, arch)
    if provider.get("release"):
        return github_release(sdk, key, arch)
    if key == "aws":
        version = sdk.metadata("https://awscli.amazonaws.com/v2/version.txt", 128).decode("ascii").strip()
        if not STABLE.fullmatch(version) or not version.startswith("2."):
            raise VersionError("AWS no confirmó una versión estable v2")
        return dict(version=version, url="https://awscli.amazonaws.com/v2/install.sh")
    if key == "oci":
        data = json.loads(sdk.metadata("https://pypi.org/pypi/oci-cli/json"))
        version = data["info"]["version"]
        if data["info"]["name"] != "oci-cli" or not STABLE.fullmatch(version):
            raise VersionError("PyPI no confirmó una release OCI estable")
        filename = "oci_cli-" + version + "-py3-none-any.whl"
        wheels = [w for w in data["urls"] if w["filename"] == filename and w["yanked"] is False
                  and w["packagetype"] == "bdist_wheel"]
        if len(wheels) != 1:
            raise VersionError("Wheel universal OCI no confirmado")
        wheel = wheels[0]
        digest, url = wheel["digests"]["sha256"], wheel["url"]
        if (not sdk.DIGEST.fullmatch(digest) or not re.fullmatch(
                r"https://files\.pythonhosted\.org/packages/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/"
                + re.escape(filename), url)):
            raise VersionError("Origen o SHA-256 del wheel OCI no confirmado")
        from pip._vendor.packaging.specifiers import SpecifierSet
        if not wheel["requires_python"] or not SpecifierSet(wheel["requires_python"]).contains(platform.python_version()):
            raise VersionError("OCI incompatible con el Python disponible")
        return dict(version=version, url=url, digest=digest)
    if key != "gcloud":
        raise VersionError("Fuente desconocida")
    base = "https://dl.google.com/dl/cloudsdk/channels/rapid/"
    version = json.loads(sdk.metadata(base + "components-2.json"))["version"]
    if not STABLE.fullmatch(version):
        raise VersionError("Google Cloud no confirmó una versión estable")
    suffix = "-linux-" + ("arm" if arch == "arm64" else machine) + ".tar.gz"
    filename = "google-cloud-cli-" + version + suffix
    page = sdk.metadata(CLOUD_DOCS["gcloud"]).decode()
    # Google's published Linux alias can have different archive bytes from
    # the version-named URL. Never use its checksum for another filename.
    if filename not in page:
        filename = "google-cloud-cli" + suffix
    digest = sdk.table_checksum(page, filename)
    return dict(version=version, url=base + "downloads/" + filename, digest=digest)


def candidate(provider, ui):
    try:
        return official_release(provider)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, http.client.HTTPException) as exc:
        reason = str(exc) if isinstance(exc, VersionError) else "red, metadatos o integridad sin confirmar"
        ui.show(provider["tool"], ["Consulta oficial no disponible o incompatible · " + reason,
                                  "Se conserva lo instalado. Vuelve a consultar."])


def version_output(argv, *, run=probe):
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        return (run(argv, cwd=folder, env=installer_environment(Path(folder)), timeout=45)
                if run is probe else run(argv))


def binary_version(key, binary, *, run=probe):
    rc, output = version_output([str(binary), "version" if key == "adb" else "--version"], run=run)
    if rc:
        return None
    prefix = {"aws": r"aws-cli/", "gcloud": r"Google Cloud SDK ", "codex": r"codex(?:-cli)? ",
              "netlify": r"netlify-cli/", "vercel": r"Vercel CLI ", "infisical": r"infisical version ",
              "tunnel-client": r"tunnel-client ", "git": r"git version ", "gh": r"gh version ",
              "adb": r"Android Debug Bridge version "}.get(key, "")
    first = output.strip().split("\n", 1)[0]
    if key == "tunnel-client":
        # Official releases may append build metadata and repeat the Git SHA.
        build = re.fullmatch(r"(?:tunnel-client )?v?(" + STABLE.pattern
                             + r")\+([0-9a-f]{40}) \(git sha: \2\)", first)
        if build:
            return build[1]
    match = re.fullmatch(r"(?:" + prefix + r")?v?(" + STABLE.pattern + r")(?:\s+.*)?", first)
    return match[1] if match else None


def managed_binary(provider):
    key = provider["tool"]
    root = provider_directory()
    if "package" in provider:
        return root / "npm/bin" / key
    if key in CLOUD_DOCS:
        return root / key / ("cli-bin" if key == "oci" else "bin") / key
    return root / key / key


def npm_folder(prefix, provider):
    return prefix / "lib/node_modules" / provider["package"]


def npm_dependencies(source, npm, stage, lock):
    """Verify the selected package is self-contained before moving its tree."""
    for path in source.rglob("*"):
        if path.is_symlink() and (Path(os.readlink(path)).is_absolute()
                                  or not path.resolve(strict=True).is_relative_to(source)):
            raise VersionError("Dependencia npm fuera del paquete preparado")
    # Only this subtree is promoted. A sibling (including within @scope)
    # could satisfy a dependency in staging and disappear after the move.
    for directory in {stage / "lib/node_modules", source.parent}:
        if any(p.is_dir() and p not in (source.parent, source) for p in directory.iterdir()):
            raise VersionError("Dependencia npm fuera del paquete preparado")
    # Match install --global. Using the CLI as a project root would apply
    # overrides ignored at install time (e.g. firebase-tools).
    try:
        subprocess.run([npm, "ls", "--all", "--omit=dev", "--offline", "--global",
                        "--prefix", str(stage)], cwd=stage, env=installer_environment(stage),
                       check=True, stdin=subprocess.DEVNULL, capture_output=True, pass_fds=(lock,))
    except subprocess.CalledProcessError as exc:
        raise VersionError(f"npm ls no pudo validar las dependencias del paquete (código {exc.returncode})") from None


def package_links(directory, provider, version):
    manifest = directory / "package.json"
    if (not owned_directory(directory) or manifest.is_symlink() or manifest.stat().st_size > 1024 ** 2):
        raise VersionError("Directorio npm no confirmado")
    data = json.loads(manifest.read_bytes())
    if data["name"] != provider["package"] or data["version"] != version or provider["tool"] not in data["bin"]:
        raise VersionError("Identidad npm no confirmada")
    links = {}
    for name, entry in data["bin"].items():
        dest = directory / entry
        if (not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or not dest.is_file()
                or not dest.resolve().is_relative_to(directory) or not os.access(dest, os.X_OK)):
            raise VersionError("Ejecutable npm ajeno o no confirmado")
        links[name] = dest.relative_to(directory)
    return links


def managed_version(provider, *, run=probe):
    key = provider["tool"]
    binary = managed_binary(provider)
    directory = provider_directory() / ("npm" if "package" in provider else key)
    try:
        if (not owned_directory(directory, private=True) or not owned_directory(binary.parent)
                or os.path.lexists(directory / INSTALL_MARKER) or not binary.is_file()
                or not binary.resolve().is_relative_to(directory) or not os.access(binary, os.X_OK)):
            return None
        if key != "tunnel-client" and shutil.which(key) != str(binary):
            return None
        if "package" in provider:
            folder = npm_folder(directory, provider)
            version = binary_version(key, binary, run=run)
            links = package_links(folder, provider, version)
            if all((binary.parent / name).is_symlink() and (binary.parent / name).resolve() ==
                   (folder / path).resolve() for name, path in links.items()):
                return version
            return None
        receipt = directory / "release.json"
        if not private_provider_file(receipt, limit=1024):
            return None
        data = json.loads(receipt.read_bytes())
        version = data["version"]
        if (data["tool"] != key or data["machine"] != platform.machine() or not STABLE.fullmatch(version)
                or key != "aws" and not re.fullmatch("[0-9a-f]{64}", data["archive_sha256"])
                or key == "tunnel-client" and not private_provider_file(binary, limit=128 * 1024 ** 2)
                or data["binary_sha256"] != file_hash(binary)):
            return None
        return version if binary_version(key, binary, run=run) == version else None
    except (OSError, ValueError, AttributeError, TypeError, KeyError, RuntimeError):
        return None


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record_release(directory, key, release, binary):
    with (directory / "release.json").open("x") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(dict(tool=key, machine=platform.machine(), version=release["version"],
                       archive_sha256=release.get("digest"), binary_sha256=file_hash(binary)), stream)


def installed_tunnel(*, run=probe):
    return managed_binary(TUNNEL) if managed_version(TUNNEL, run=run) else None


def ensure_tunnel(ui, *, run=probe, launch=execute):
    binary = installed_tunnel(run=run)
    if binary:
        return binary
    if install_release("tunnel-client", ui, launch, run=run):
        return installed_tunnel(run=run)


@contextmanager
def private_lock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError("Lock inseguro")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def provider_lock():
    root = provider_directory()
    if os.getuid() == 0 or platform.system() != "Linux" or not owned_directory(root, create=True, private=True):
        raise VersionError("Se requiere Linux, un prefijo privado y usuario sin privilegios")
    with private_lock(root / ".toolchains.lock") as fd:
        yield fd


@contextmanager
def replacement(provider, target, previous, quiescent, *, run=probe):
    """Keep the working tree until the selected CLI passes its final PATH probe."""
    key = provider["tool"]
    backup = provider_directory() / (".previous-" + key)
    if os.path.lexists(backup):
        raise VersionError("Hay un respaldo pendiente en " + backup.name + ". Revisa ambos directorios")
    if previous:
        if not quiescent or not quiescent() or managed_version(provider, run=run) != previous:
            raise VersionError("Estado modificado o en uso. Detén Bridge y cierra operaciones locales")
        target.rename(backup)
    elif os.path.lexists(target):
        raise VersionError("Destino ocupado. Se conserva el contenido")
    try:
        yield
    except BaseException:
        if os.path.lexists(target):
            target.rename(provider_directory() / (".failed-" + key + "-" + str(time.time_ns())))
        if previous:
            backup.rename(target)
        raise
    if previous:
        shutil.rmtree(backup)


def confirm_release(ui, provider, release, previous):
    key = provider["tool"]
    if previous and tuple(map(int, previous.split("."))) >= tuple(map(int, release["version"].split("."))):
        raise VersionError("Versión instalada igual o superior. Se conserva")
    details = [f"{previous or 'Ausente'} → {release['version']}", "Destino · " + str(managed_binary(provider)),
               release["url"], "Se conserva la sesión. Cierra operaciones y builds locales antes de reemplazar."]
    if release.get("engine"):
        details.append("Node · " + release["engine"])
    return ui.confirm(("Actualizar " if previous else "Instalar ") + key, details)


def install_error(ui, key, exc):
    reason = str(exc) if isinstance(exc, VersionError) else (
        "Prefijo ocupado" if isinstance(exc, BlockingIOError) else "Descarga, integridad o verificación fallida")
    ui.show(key, [reason, "Operación pendiente. Comprueba el estado antes de reintentar."])
    return False


INSTALL_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, StopIteration,
                  http.client.HTTPException, tarfile.TarError, zipfile.BadZipFile, subprocess.SubprocessError)


def extract_binary(key, archive, destination):
    # Never extract archive-controlled paths or follow links.
    zipped = key == "tunnel-client"
    with (zipfile.ZipFile(archive) if zipped else tarfile.open(archive)) as bundle:
        items = bundle.infolist() if zipped else bundle.getmembers()
        matches = [item for item in items if Path(item.filename if zipped else item.name).name == key]
        if len(matches) != 1:
            raise VersionError("Ejecutable de release ambiguo")
        item = matches[0]
        if zipped:
            valid = stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
            size = item.file_size
        else:
            valid, size = item.isfile(), item.size
        if not valid or not 0 < size <= 256 * 1024 ** 2:
            raise VersionError("Ejecutable de release no válido")
        with (bundle.open(item) if zipped else bundle.extractfile(item)) as src, destination.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        destination.chmod(0o700)


def install_release(tool, ui, launch=execute, *, run=probe, release=None, previous=None, quiescent=None):
    provider = TUNNEL if tool == "tunnel-client" else NATIVE["Supabase"]
    root = provider_directory()
    target = root / tool
    if not ubuntu() or (not previous and os.path.lexists(target)):
        ui.show(tool, ["Se requiere Ubuntu y un destino libre o gestionado."])
        return False
    release = release or candidate(provider, ui)
    try:
        if not release or not confirm_release(ui, provider, release, previous):
            return False
        with provider_lock(), tempfile.TemporaryDirectory(dir=root) as tmp:
            archive = Path(tmp) / "archive"
            build_toolchains().download(release["url"], release["digest"], archive)
            source = Path(tmp) / "content"
            source.mkdir(mode=0o700)
            binary = source / tool
            extract_binary(tool, archive, binary)
            if binary_version(tool, binary, run=run) != release["version"]:
                raise VersionError("El binario no corresponde a la release")
            record_release(source, tool, release, binary)
            with replacement(provider, target, previous, quiescent, run=run):
                source.rename(target)
                activate_native_paths()
                if managed_version(provider, run=run) != release["version"]:
                    raise VersionError("Versión efectiva sin confirmar")
        return True
    except INSTALL_ERRORS as exc:
        return install_error(ui, tool, exc)


def node_compatible(node, npm, engine, home):
    # npm ships node-semver. Resolve from npm itself, never from the project.
    check = """const semver = require('module').createRequire(require('fs').realpathSync(process.argv[1]))('semver');
               process.exit(semver.satisfies(process.versions.node, process.argv[2]) ? 0 : 1)"""
    if not node or not npm:
        return False
    env = installer_environment(home)
    env["PATH"] = str(Path(node).parent) + os.pathsep + env["PATH"]
    return (probe([str(node), "-e", check, "--", str(npm), engine], cwd=home, env=env)[0] == 0
            and probe([str(npm), "--version"], cwd=home, env=env)[0] == 0)


def prepare_node(ui, engine, stage, which):
    if node_compatible(which("node"), which("npm"), engine, stage):
        return True
    root = provider_directory()
    if os.path.lexists(root / "node"):
        raise VersionError("Node incompatible. Actualiza primero Node desde Herramientas de compilación")
    sdk = build_toolchains()
    version, url, digest, folder = sdk.release("node")
    if which("node"):
        current = binary_version("node", which("node"))
        if not current or sdk.release_order(current) >= sdk.release_order(version):
            raise VersionError("Node externo superior o no comparable. Se conserva")
    if not ui.confirm("Instalar Node LTS", [version, url, "SHA-256: " + digest, str(root / "node"), "Requisito npm · " + engine]):
        return False
    source = sdk.staged_source(installer_environment, ui, "node", stage, version, url, digest, folder)
    if not node_compatible(source / "bin/node", source / "bin/npm", engine, stage):
        raise VersionError("Node oficial incompatible con la release npm")
    if os.path.lexists(root / "node"):
        raise VersionError("Cambió el destino Node. Se conserva")
    source.rename(root / "node")
    activate_native_paths()
    return True


def install_npm_provider(provider, ui, run=probe, launch=execute, which=shutil.which, *,
                         release=None, previous=None, quiescent=None):
    key = provider["tool"]
    release = release or candidate(provider, ui)
    root = provider_directory()
    prefix = root / "npm"
    target = npm_folder(prefix, provider)
    try:
        if not release or not confirm_release(ui, provider, release, previous):
            return False
        with provider_lock() as lock, tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp)
            if not prepare_node(ui, release["engine"], stage, which):
                return False
            if not (owned_directory(prefix, create=True, private=True)
                    and owned_directory(prefix / "bin", create=True) and owned_directory(target.parent, create=True)):
                raise VersionError("Prefijo npm inseguro")
            sdk = build_toolchains()
            archive = stage / "package.tgz"
            sdk.download(release["url"], release["digest"], archive, sha512=True)
            npm = which("npm")
            command = [npm, "install", "--global", "--prefix", str(stage), "--engine-strict",
                       "--install-strategy=nested", "--ignore-scripts", "--no-audit", "--no-fund",
                       "--registry", REGISTRY, str(archive)]
            subprocess.run(command, cwd=stage, env=installer_environment(stage), check=True,
                           stdin=subprocess.DEVNULL, capture_output=True, pass_fds=(lock,))
            source = npm_folder(stage, provider)
            if release.get("native"):
                native = release["native"]
                sdk.download(native["url"], native["digest"], stage / "native")
                if not owned_directory(source / "bin", create=True):
                    raise VersionError("Destino Infisical inseguro")
                extract_binary(key, stage / "native", source / "bin/infisical")
            links = package_links(source, provider, release["version"])
            npm_dependencies(source, npm, stage, lock)
            old = package_links(target, provider, previous) if previous else {}
            if previous and links != old:
                raise VersionError("Cambió el mapa de ejecutables npm. Se conserva el prefijo")
            if not previous and any(os.path.lexists(prefix / "bin" / name) for name in links):
                raise VersionError("Hay ejecutables ajenos en el prefijo npm")
            if binary_version(key, source / links[key], run=run) != release["version"]:
                raise VersionError("La versión del paquete npm no coincide con su binario")
            with replacement(provider, target, previous, quiescent, run=run):
                source.rename(target)
                created = []
                try:
                    if not previous:
                        for name, path in links.items():
                            link = prefix / "bin" / name
                            link.symlink_to(os.path.relpath(target / path, link.parent))
                            created.append(link)
                    activate_native_paths()
                    if managed_version(provider, run=run) != release["version"]:
                        raise VersionError("Versión efectiva npm sin confirmar")
                except BaseException:
                    for link in created:
                        link.unlink()
                    raise
            return True
    except INSTALL_ERRORS as exc:
        return install_error(ui, key, exc)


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


# Sentry CLI (sentry, not sentry-cli). Use its OAuth store, never a project
# .sentryclirc, inherited API token, DSN or alternate server.
SENTRY_SCOPES = ["--scope", "project:read", "--scope", "org:read"]
SENTRY_VERIFY = "sentry --account CORREO --org ORG --project PROYECTO --verify"


def sentry_accounts():
    home = Path.home()
    # Never silently substitute the default store for a custom one.
    if os.environ.get("SENTRY_CONFIG_DIR") or os.environ.get("XDG_CONFIG_HOME", "") not in ("", str(home / ".config")):
        return None
    # The CLI imports legacy rc tokens into its own environment before dispatch.
    if any(os.path.lexists(folder / ".sentryclirc") for folder in
           (Path("/"), home, home / ".sentry", home / ".config/sentry")):
        return None
    code, output = probe(["sentry", "auth", "list", "--json", "--fields", "id,email,host,usable"], cwd="/")
    if code:
        return None
    try:
        rows = json.loads(output)
        accounts = {}
        if not isinstance(rows, list):
            return None
        for row in rows:
            email, identifier = row["email"], row["id"]
            if (row["host"] != "https://sentry.io" or not isinstance(row["usable"], bool)
                    or not isinstance(email, str) or not valid_git_email(email) or not email.isascii()
                    or not email.isprintable() or email.startswith("-") or "," in email or ":" in email
                    or email in accounts or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", identifier)):
                return None
            accounts[email] = (identifier, row["usable"])
        return accounts
    except (ValueError, TypeError, KeyError):
        return None


def sentry_session(ui, accounts, account=None, *, disconnect=False):
    if disconnect:
        if not account or not ui.confirm("Desconectar cuenta de Sentry", [
                account, "Puede interrumpir los Jobs que usan esta sesión."]):
            return
    elif not ui.confirm("Conectar con Sentry", [
            account or "Autoriza la cuenta en el navegador.",
            "La CLI puede activar la cuenta y reemplazar su sesión anterior."]):
        return
    if sentry_accounts() != accounts:
        ui.show("Sentry", ["Las sesiones cambiaron o no se pudieron confirmar. Vuelve a elegir."])
        return
    if disconnect:
        # Native ID, never an implicit logout of the active account.
        code, _ = probe(["sentry", "auth", "logout", accounts[account][0]], cwd="/")
    else:
        try:
            code = execute(["sentry", "auth", "login", *([account] if account else []), *SENTRY_SCOPES], cwd="/")
        except (OSError, KeyboardInterrupt):
            code = 1
    current = sentry_accounts()
    if code or current is None:
        message = "Acción sin confirmar. Revisa sentry auth list."
    elif disconnect:
        message = "Cuenta desconectada." if account not in current else "Desconexión sin confirmar."
    else:
        # The CLI can exit successfully after declining its own prompt.
        message = "Revisa las sesiones en el menú. El acceso a proyectos se comprueba en un Job."
    ui.show("Sentry", [message])


def sentry_command(args):
    if (len(args) != 7 or args[::2] != ["--account", "--org", "--project", "--verify"]
            or not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value) for value in (args[3], args[5]))):
        print("Uso: luchtar " + SENTRY_VERIFY, file=sys.stderr)
        return 2
    email, org, project = args[1::2]
    accounts = sentry_accounts()
    # sentry api can route to another stored account using its organization cache.
    # --account is supported by org list, not by api. Never switch global state.
    if not accounts or email not in accounts:
        error = "Cuenta sin confirmar. Revisa sentry auth list."
    elif len(accounts) != 1:
        error = "Varias cuentas. sentry api no permite fijar la identidad por petición."
    elif not accounts[email][1]:
        error = "Sesión vencida o no utilizable."
    else:
        code, output = probe(["sentry", "api", f"projects/{org}/{project}/", "--method", "GET",
                              "--json", "--fields", "slug,organization.slug"], cwd="/", timeout=30)
        try:
            result = json.loads(output)
            status = result.get("status") if isinstance(result, dict) else None
            body = result.get("body") if isinstance(result, dict) else None
            if (not code and status == 200 and isinstance(body, dict) and body.get("slug") == project
                    and isinstance(body.get("organization"), dict) and body["organization"].get("slug") == org
                    and sentry_accounts() == accounts):
                print("SENTRY_PROJECT_VERIFIED")
                return 0
            error = {401: "Sesión inválida o vencida.", 403: "Permisos insuficientes.",
                     404: "Proyecto ausente o no visible.", 429: "Límite de solicitudes alcanzado."}.get(
                         status, "Cuenta o destino sin confirmar.")
        except (ValueError, TypeError):
            error = "No se pudo verificar la respuesta de Sentry."
    print("Sentry: " + error, file=sys.stderr)
    return 1


def firebase_accounts(run):
    # --json includes the CLI's token records. The human output lists emails.
    code, output = run(["firebase", "login:list", "--non-interactive"])
    if not code and 'No authorized accounts, run "firebase login"' in output:
        return ()
    active = re.findall(r"^Logged in as (\S+)$", output, re.MULTILINE)
    others = re.findall(r"^ - (\S+)$", output, re.MULTILINE)
    accounts = tuple(active + others)
    if (not code and len(active) == 1 and len(set(accounts)) == len(accounts)
            and all(account_email(email) for email in accounts)):
        return accounts
    return None


def account_email(email):
    return (email.isascii() and email.isprintable() and not email.startswith("-")
            and valid_git_email(email))


def select_firebase_account(ui, accounts, account=None, *, observe=None):
    if not accounts:
        if observe is not None and accounts == ():
            observe("not_authenticated")
        ui.show("Firebase", ["Sin cuenta OAuth de Firebase CLI." if accounts == () else
                             "No se pudo consultar la sesión OAuth de Firebase CLI."])
        return None
    if account is not None:
        if account not in accounts:
            ui.show("Firebase", ["La cuenta seleccionada ya no está disponible. Revisa las cuentas."])
            return None
        return account
    if len(accounts) == 1:
        return accounts[0]
    if observe is not None:
        observe("account_required")
    ui.show("Firebase", ["Elige una cuenta explícita."])
    return None


def firebase_verify(provider, ui, run, account):
    ok = run([*provider["verify"], "--account", account])[0] == 0
    ui.show("Firebase", ["Cuenta OAuth CLI: " + account, "Consulta de proyectos confirmada." if ok else
                         "Consulta de proyectos sin confirmar. Usa Reconectar para renovar la sesión."])
    return ok


def strict_json(content):
    def object_pairs(pairs):
        data = dict(pairs)
        if len(pairs) != len(data) or "__proto__" in data:
            raise ValueError
        return data

    def invalid_constant(_):
        raise ValueError

    return json.loads(content, object_pairs_hook=object_pairs, parse_constant=invalid_constant)


def project_text(path, *, optional=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if optional:
            return None
        raise
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        content = stream.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError
    return content.decode("utf-8")


def firebase_config(path, *, optional=False):
    content = project_text(path, optional=optional)
    data = {} if content is None else strict_json(content)
    if not isinstance(data, dict):
        raise ValueError
    return data


VERCEL_VERIFY = "vercel [--account PERFIL] --user USER_ID --team TEAM_ID --project PROJECT_ID --verify"
VERCEL_USER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
VERCEL_TEAM = re.compile(r"team_[A-Za-z0-9]{1,43}")
VERCEL_PROJECT = re.compile(r"prj_[A-Za-z0-9]{1,128}")
VERCEL_SESSION_ERROR = "Identidad sin confirmar. Revisa la conexión y si la sesión venció."


@contextmanager
def session_change(root, *, shared=False):
    # Session changes are exclusive. Readers share only their own profile.
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def session_root(provider, *, create=False):
    root = Path.home() / ".config/project-os" / provider
    if (not root.is_absolute() or root.resolve() != root
            or any(os.path.lexists(p / ".git") for p in (root, *root.parents))):
        raise PermissionError
    if create or os.path.lexists(root):
        if not owned_directory(root, create=create, private=True):
            raise PermissionError
    return root


def vercel_root(*, create=False):
    return session_root("vercel", create=create)


def vercel_name(name):
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", name) and name != "default")


def vercel_files(directory):
    for path in directory.iterdir():
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or info.st_mode & 0o022):
            raise PermissionError
        yield path.name, info


def vercel_stamp(directory):
    # Inspect metadata only. Reject links anywhere the CLI might read or write.
    if not owned_directory(directory, private=True) or not owned_directory(directory.parent, private=True):
        raise PermissionError
    credentials = {}
    for name, info in vercel_files(directory):
        if name in ("auth.json", "credentials.json"):
            if info.st_mode & 0o077:
                raise PermissionError
            credentials[name] = (info.st_ino, info.st_ctime_ns)
    if not credentials:
        raise ValueError
    return directory.stat().st_ino, credentials


def vercel_profile(name):
    if not vercel_name(name):
        raise ValueError
    folder = vercel_root() / name
    if not owned_directory(folder, private=True):
        raise PermissionError
    entries = list(folder.iterdir())
    # Older logins could leave late CLI metadata beside the verified identity.
    residue = folder / "new"
    if len(entries) == 2 and residue in entries:
        if not owned_directory(residue) or any(
                filename not in ("config.json", "telemetry-version-context.json")
                for filename, _ in vercel_files(residue)):
            raise ValueError
        entries.remove(residue)
    directory, = entries
    if not VERCEL_USER.fullmatch(directory.name):
        raise ValueError
    return directory, vercel_stamp(directory)


def vercel_accounts(info):
    accounts = {"default": None}
    root = vercel_root()
    if root.exists():
        for folder in sorted(root.iterdir()):
            if vercel_name(folder.name):
                try:
                    accounts[folder.name] = vercel_profile(folder.name)
                except (OSError, ValueError):
                    info.append(f"Perfil {folder.name} inseguro o incompleto. Revisa su directorio privado.")
    return accounts


def vercel_unchanged(session):
    return session is None or vercel_stamp(session[0]) == session[1]


def vercel_read(endpoint, session=None, *, team=None, paginate=False):
    args = ["vercel", "api", endpoint, "--raw", "--non-interactive"]
    if team:
        args.extend(["--scope", team])
    if paginate:
        args.append("--paginate")
    if session is not None:
        args.extend(["--global-config", str(session[0])])
    with session_change(session[0], shared=True) if session else nullcontext():
        if not vercel_unchanged(session):
            raise ValueError
        code, output = probe(args, cwd="/", timeout=30)
        if code or not vercel_unchanged(session):
            raise ValueError
    data = strict_json(output)
    if paginate:
        # CLI 69.4 combines the collection from every page into one array.
        if not isinstance(data, list):
            raise ValueError
    elif not isinstance(data, dict) or "error" in data:
        raise ValueError
    return data


def vercel_user(session=None, *, login=False):
    user = vercel_read("/v2/user", session)["user"]["id"]
    if not VERCEL_USER.fullmatch(user) or (session and not login and session[0].name != user):
        raise ValueError
    return user


def vercel_publish(root, name, session, stage):
    folder = root / name
    previous = root / (".previous-" + name)
    if os.path.lexists(previous):
        raise ValueError
    if session:
        if vercel_profile(name) != session:
            raise ValueError
        # Only retire directories containing known native files.
        for entry in session[0].iterdir():
            if entry.name not in ("auth.json", "credentials.json", "config.json", "telemetry-device.json",
                                  "telemetry-session.json", "telemetry-version-context.json"):
                raise ValueError
        folder.rename(previous)
    elif os.path.lexists(folder):
        raise ValueError
    if stage:
        try:
            stage.rename(folder)
        except BaseException:
            if session:
                previous.rename(folder)
            raise
    if session:
        shutil.rmtree(previous)


def vercel_change(ui, accounts, action, name, available):
    if not available(action, name):
        return
    if name == "default":
        if action == "repair" and ui.confirm("Conectar o reconectar Vercel", [
                "El login puede sustituir la sesión predeterminada para todos sus equipos.",
                "Espera a que terminen los Jobs."]) and available(action, name):
            if execute(["vercel", "login"], cwd="/"):
                ui.show("Vercel", ["Login interrumpido o fallido. Comprueba la identidad antes de reintentar."])
            else:
                native_verify("Vercel", NATIVE["Vercel"], ui, root="/")
        return
    if action == "add":
        name = ui.entry("Perfil nuevo · minúsculas, números, guion o guion bajo")
        if not name:
            return
        if not vercel_name(name) or name in accounts or os.path.lexists(vercel_root() / name):
            ui.show("Vercel", ["Nombre inválido o ya usado. Empieza por letra o número, máximo 48 caracteres."])
            return
        session = None
    else:
        session = accounts.get(name)
        if action not in ("repair", "disconnect") or not session:
            return
    if action == "disconnect":
        if ui.confirm(f"Desconectar perfil · {name}", [
                "Se eliminará solo este perfil local, sin revocar el acceso remoto.",
                "Espera a que terminen los Jobs."]) and available(action, name):
            root = vercel_root()
            with session_change(root), session_change(session[0]):
                vercel_publish(root, name, session, None)
            ui.show("Vercel", ["Perfil local desconectado."])
        return
    notice = ("Se comprobará el mismo usuario antes de sustituir solo esta sesión." if session else
              "Se creará un perfil nuevo y se conservarán todas las sesiones.")
    if not ui.confirm(f"Conectar perfil · {name}", [
            "Autoriza la identidad en Vercel CLI.", notice]) or not available(action, name):
        return
    root = vercel_root(create=True)
    with tempfile.TemporaryDirectory(prefix=".login-", dir=root) as temp:
        stage = Path(temp)
        candidate = stage / "new"
        candidate.mkdir(mode=0o700)
        if execute(["vercel", "login", "--global-config", str(candidate)], cwd="/"):
            ui.show("Vercel", ["Login interrumpido o fallido. Se conservan los perfiles."])
            return
        try:
            stamp = vercel_stamp(candidate)
            user = vercel_user((candidate, stamp), login=True)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            ui.show("Vercel", [VERCEL_SESSION_ERROR, "Se conservan los perfiles."])
            return
        if session and session[0].name != user:
            ui.show("Vercel", ["El usuario no coincide. Se conserva la sesión anterior."])
            return
        # Keep the login path out of the published folder, including any late CLI writes.
        profile = stage / "profile"
        profile.mkdir(mode=0o700)
        candidate.rename(profile / user)
        if not available(action, name):
            return
        try:
            with session_change(root), (session_change(session[0]) if session else nullcontext()):
                if vercel_stamp(profile / user) != stamp:
                    raise ValueError
                vercel_publish(root, name, session, profile)
        except BlockingIOError:
            ui.show("Vercel", ["Perfil ocupado. Se conservó la sesión. Vuelve a intentarlo."])
            return
    ui.show("Vercel", ["Usuario verificado · " + user])


def vercel_links(cwd, team, project):
    links = []
    for root in (cwd, *cwd.parents):
        folder = root / ".vercel"
        # Don't guess which legacy or multi-project mapping the CLI would use.
        if os.path.lexists(root / ".now"):
            raise ValueError
        try:
            mode = folder.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(mode) or os.path.lexists(folder / "repo.json"):
            raise ValueError
        content = project_text(folder / "project.json", optional=True)
        if content is not None:
            link = strict_json(content)
            if (link["orgId"], link["projectId"]) != (team, project):
                raise ValueError
            links.append((root, content))
    return links


def vercel_verify(user, team, project, session=None):
    local_error = "Vínculo local incompatible, ilegible o modificado. Revisa .vercel y .now."
    try:
        error = local_error
        cwd = Path.cwd()
        links = vercel_links(cwd, team, project)
        error = VERCEL_SESSION_ERROR
        if vercel_user(session) != user:
            return "La sesión pertenece a otro usuario."
        error = "No se pudo confirmar el proyecto y su equipo. Revisa los IDs y el acceso."
        result = vercel_read("/v9/projects/" + project, session, team=team)
        if result["id"] != project or result["accountId"] != team:
            return error
        error = VERCEL_SESSION_ERROR
        if vercel_user(session) != user:
            return "La identidad cambió durante la consulta."
        error = local_error
        if vercel_links(cwd, team, project) != links:
            return error
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return error
    return None


def vercel_command(args):
    account = "default"
    if args[:1] == ["--account"] and len(args) >= 2:
        account, args = args[1], args[2:]
    if ((account != "default" and not vercel_name(account))
            or len(args) != 7 or args[::2] != ["--user", "--team", "--project", "--verify"]
            or not VERCEL_USER.fullmatch(args[1]) or not VERCEL_TEAM.fullmatch(args[3])
            or not VERCEL_PROJECT.fullmatch(args[5])):
        print("Uso: luchtar " + VERCEL_VERIFY, file=sys.stderr)
        return 2
    try:
        session = None if account == "default" else vercel_profile(account)
        with session_change(session[0], shared=True) if session else nullcontext():
            error = vercel_verify(args[1], args[3], args[5], session)
    except (OSError, ValueError, RuntimeError):
        error = "Perfil ausente o inseguro. Revisa Integraciones."
    if error:
        print("Vercel: " + error, file=sys.stderr)
        return 1
    print("VERCEL_PROJECT_VERIFIED")
    return 0


SUPABASE_VERIFY = "supabase --account CORREO --org SLUG --project-ref REF --verify"


def supabase_email(email):
    # A secondary native CLI directory is a single private path component.
    return (isinstance(email, str) and account_email(email) and not email.startswith(".")
            and not any(c in email for c in "/\\:"))


def supabase_stamp(home):
    root = Path.home() / ".supabase"
    for folder in (root,) if home == root else (root, home.parent, home):
        if not os.path.lexists(folder):
            return None
        if not owned_directory(folder, private=folder != root) or os.path.lexists(folder / ".git"):
            raise PermissionError
    token = home / "access-token"
    if not private_provider_file(token):
        return None
    info = token.lstat()
    return info.st_dev, info.st_ino, info.st_ctime_ns


def supabase_env(home):
    return {**native_environment(["supabase"]), "SUPABASE_HOME": str(home), "SUPABASE_NO_KEYRING": "1"}


def supabase_read(session, *command):
    home, stamp = session
    if not stamp or supabase_stamp(home) != stamp:
        raise ValueError
    code, output = probe(["supabase", *command, "--profile", "supabase", "--output-format", "json"],
                         cwd="/", timeout=30, env=supabase_env(home))
    if code or supabase_stamp(home) != stamp:
        raise ValueError
    return strict_json(output)


def supabase_identity(session):
    user = supabase_read(session, "whoami")
    if (not isinstance(user, dict) or not supabase_email(user.get("email"))
            or not isinstance(user.get("id"), str) or not user["id"].strip()):
        raise ValueError
    return user["email"].lower(), user["id"]


def supabase_accounts():
    root = Path.home() / ".supabase"
    accounts = {}
    stamp = supabase_stamp(root)
    if stamp:
        try:
            email, _ = supabase_identity((root, stamp))
        except (ValueError, RecursionError):
            email = ""  # Keep the native session visible even when offline or expired.
        accounts[email] = (root, stamp)
    extra = root / "accounts"
    if os.path.lexists(extra):
        if not owned_directory(extra, private=True):
            raise PermissionError
        for home in sorted(extra.iterdir()):
            email = home.name
            if not supabase_email(email) or email != email.lower():
                continue
            stamp = supabase_stamp(home)
            if stamp:
                if email in accounts:
                    raise ValueError
                accounts[email] = (home, stamp)
    return accounts


def supabase_verify(session, email):
    try:
        if session[0] != Path.home() / ".supabase" and not supabase_supported():
            return False
        identity = supabase_identity(session)
        return (identity[0] == email and isinstance(supabase_read(session, "projects", "list")["projects"], list)
                and supabase_identity(session) == identity)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False


def supabase_supported():
    version = binary_version("supabase", "supabase", run=probe)
    return bool(version and (3, 7, 0) <= tuple(map(int, version.split("."))) < (4,))


def supabase_selected_identity(ui, session, email, expected=None):
    # A secondary directory names the intended account, not the owner of its current token.
    try:
        identity = supabase_identity(session)
    except (OSError, ValueError, RecursionError):
        ui.show("Supabase", ["No se pudo confirmar la identidad. Se conserva la sesión.",
                             "Revisa la conexión. Si está vencida, consulta docs/PRODUCT.md → Supabase CLI."])
        return None
    if identity[0] != email or (expected is not None and identity != expected):
        ui.show("Supabase", ["La identidad no coincide con la selección. Se conserva la sesión.",
                             "Verifica la cuenta en la CLI y vuelve a abrir el menú."])
        return None
    return identity


def supabase_action(ui, accounts, action, email=None):
    session = accounts.get(email)
    if action == "verify":
        ok = supabase_verify(session, email) if session else False
        ui.show("Supabase", ["Conexión confirmada." if ok else "Cuenta o acceso sin confirmar."])
        return
    if action == "add":
        if email is not None:
            return
    elif action not in ("repair", "disconnect") or not session:
        return
    if not supabase_supported():
        ui.show("Supabase", ["Usa Supabase CLI 3.x desde 3.7.0 para aislar las sesiones."])
        return
    if action == "add" and "" in accounts:
        ui.show("Supabase", ["Verifica la cuenta predeterminada. Si está vencida, consulta docs/PRODUCT.md → Supabase CLI."])
        return
    selected = supabase_selected_identity(ui, session, email) if session else None
    if session and not selected:
        return
    title = {"add": "Agregar cuenta", "repair": "Reconectar cuenta", "disconnect": "Desconectar cuenta"}[action]
    notice = ([selected[0], "Espera a que terminen los Jobs de esta cuenta."] if selected else
              ["Autoriza la cuenta nueva en Supabase CLI."])
    if not ui.confirm(title + " de Supabase", notice):
        return
    root = Path.home() / ".supabase"
    if action == "disconnect":
        home, _ = session
        with session_change(root):
            if not supabase_selected_identity(ui, session, email, selected):
                return
            code, _ = probe(["supabase", "logout", "--profile", "supabase", "--yes"],
                            cwd="/", env=supabase_env(home))
            removed = supabase_stamp(home) is None
        ui.show("Supabase", ["Sesión local retirada." if removed and not code else
                              "Retirada sin confirmar. Revisa el estado local antes de reintentar."])
        return
    # Never let an interrupted login or the wrong browser account replace an existing session.
    if not owned_directory(root, create=True) or any(os.path.lexists(p / ".git") for p in (root, *root.parents)):
        raise PermissionError
    with tempfile.TemporaryDirectory(prefix=".login-", dir=root) as folder:
        stage = Path(folder)
        if execute(["supabase", "login", "--profile", "supabase"], cwd="/", env=supabase_env(stage)):
            ui.show("Supabase", ["Conexión cancelada o fallida. Se conservan las sesiones anteriores."])
            return
        candidate = (stage, supabase_stamp(stage))
        candidate_identity = supabase_identity(candidate)
        actual = candidate_identity[0]
        if (selected and candidate_identity != selected) or (not selected and actual in accounts):
            ui.show("Supabase", ["Cuenta distinta o ya conectada. No se sustituyó ninguna sesión."])
            return
        with session_change(root):
            if supabase_accounts() != accounts:
                ui.show("Supabase", ["Las sesiones cambiaron. Vuelve a elegir."])
                return
            if session:
                if not supabase_selected_identity(ui, session, email, selected):
                    return
                home, stamp = session
            else:
                extra = root / "accounts" / actual
                home = extra if accounts or os.path.lexists(extra) else root
                stamp = None
                if home != root and (not owned_directory(home.parent, create=True, private=True)
                                     or not owned_directory(home, create=True, private=True)):
                    raise PermissionError
            if supabase_stamp(home) != stamp or supabase_stamp(stage) != candidate[1]:
                raise ValueError
            # Publish only the CLI-created file, without reading tokens or changing modes.
            os.replace(stage / "access-token", home / "access-token")
    ui.show("Supabase", ["Cuenta conectada.", actual])


def supabase_match(rows, key, expected):
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError
    match, = (row for row in rows if row.get(key) == expected)
    return match


def supabase_links(cwd, org, ref):
    # Inspect both CLI layouts, even if an older link would be shadowed.
    links = {}
    for root in (cwd, *cwd.parents):
        base = root / "supabase"
        for parent, names in ((base, (".link.json",)), (base / ".temp", ("project-ref", "linked-project.json"))):
            try:
                mode = parent.lstat().st_mode
            except FileNotFoundError:
                break
            if not stat.S_ISDIR(mode):
                raise ValueError
            for name in names:
                path = parent / name
                raw = project_text(path, optional=True)
                if raw is None:
                    continue
                if name == "project-ref":
                    project = {"ref": raw.strip()}
                else:
                    project = strict_json(raw)
                    if name == ".link.json":
                        if project["active_branch"]["ref"] != ref or not isinstance(project["fetchedAt"], str):
                            raise ValueError
                        project = project["project"]
                if project["ref"] != ref or project.get("organization_slug", org) != org:
                    raise ValueError
                links[path] = project.get("organization_id")
                if "organization_id" in project and not isinstance(links[path], str):
                    raise ValueError
    return links


def supabase_command(args):
    if (len(args) != 7 or args[::2] != ["--account", "--org", "--project-ref", "--verify"]
            or not supabase_email(args[1]) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", args[3])
            or not re.fullmatch(r"[a-z]{20}", args[5])):
        print("Uso: luchtar " + SUPABASE_VERIFY, file=sys.stderr)
        return 2
    email, org, ref = args[1::2]
    try:
        error = "Vínculo local inválido o en conflicto con el destino."
        cwd = Path.cwd()
        links = supabase_links(cwd, org, ref)
        error = "Identidad sin confirmar. Revisa la sesión de usuario de la CLI."
        root = Path.home() / ".supabase"
        email = email.lower()
        extra = root / "accounts" / email
        home = extra if os.path.lexists(extra) else root
        if home != root and not supabase_supported():
            raise ValueError
        session = home, supabase_stamp(home)
        identity = supabase_identity(session)
        if identity[0] != email:
            raise ValueError
        error = "Organización ausente, ambigua o inaccesible."
        org_id = supabase_match(supabase_read(session, "orgs", "list")["organizations"], "slug", org)["id"]
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError
        error = "El vínculo local apunta a otra organización."
        if any(value is not None and value != org_id for value in links.values()):
            raise ValueError
        error = "Referencia ausente, ambigua o inaccesible en la organización."
        project = supabase_match(supabase_read(session, "projects", "list")["projects"], "ref", ref)
        if project["organization_id"] != org_id or project["organization_slug"] != org:
            raise ValueError
        error = "Proyecto visible sin estado ACTIVE_HEALTHY confirmado."
        if project.get("status") != "ACTIVE_HEALTHY":
            raise ValueError
        error = "La identidad cambió o dejó de estar disponible."
        if supabase_identity(session) != identity:
            raise ValueError
        error = "El vínculo local cambió o entró en conflicto durante la consulta."
        if supabase_links(cwd, org, ref) != links:
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print("Supabase: " + error, file=sys.stderr)
        return 1
    print("SUPABASE_PROJECT_VERIFIED")
    return 0


def firebase_local_destination(cwd, project, site, target):
    # Same default config search as Firebase CLI when no --config is supplied.
    root = next((parent for parent in (cwd, *cwd.parents)
                 if (parent / "firebase.json").is_file()), cwd)
    try:
        rc = firebase_config(root / ".firebaserc", optional=True)
        aliases = rc.get("projects", {})
        if not isinstance(aliases, dict):
            raise ValueError
        if project in aliases and aliases[project] != project:
            resolved = aliases[project]
            detail = (f"lo sustituye por {resolved}" if isinstance(resolved, str)
                      and FIREBASE_PROJECT.fullmatch(resolved) else "lo sustituye por otro valor")
            return f".firebaserc usa el ID solicitado {project} como alias y {detail}."
    except (OSError, ValueError, RecursionError):
        return "No se pudo verificar .firebaserc como JSON local."
    if site is None:
        return None
    try:
        hosting = firebase_config(root / "firebase.json").get("hosting")
        configs = hosting if isinstance(hosting, list) else [hosting]
        if any(not isinstance(config, dict) or ("site" in config and "target" in config)
               for config in configs):
            raise ValueError
        only = target or site
        sites = [config for config in configs if config.get("site") == only]
        targets = [config for config in configs if config.get("target") == only]
        if target is None:
            if len(sites) != 1:
                configured = configs[0].get("site") if len(configs) == 1 else None
                if isinstance(configured, str) and FIREBASE_SITE.fullmatch(configured):
                    return f"firebase.json declara el sitio {configured}. Se esperaba el sitio {site}."
                return f"firebase.json no identifica un único sitio explícito {site}."
        else:
            if sites or len(targets) != 1:
                return f"firebase.json no identifica un único target {target} sin un sitio homónimo."
            mapped = rc.get("targets", {}).get(project, {}).get("hosting", {}).get(target)
            if mapped != [site]:
                detail = (f"apunta a {mapped[0]}" if isinstance(mapped, list) and len(mapped) == 1
                          and isinstance(mapped[0], str) and FIREBASE_SITE.fullmatch(mapped[0])
                          else "no apunta a un único sitio")
                return f"El target {target} de {project} {detail}. Se esperaba el sitio {site}."
    except (OSError, ValueError, RecursionError, AttributeError):
        return "No se pudo verificar la configuración local de Hosting."
    return None


FIREBASE_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
FIREBASE_SITE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
FIREBASE_TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def firebase_command(args):
    usage = "Uso: luchtar firebase --account CORREO --project ID --verify [--site SITIO [--target TARGET]]"
    if (len(args) not in (5, 7, 9) or args[:5:2] != ["--account", "--project", "--verify"]
            or (len(args) >= 7 and args[5] != "--site") or (len(args) == 9 and args[7] != "--target")):
        print(usage, file=sys.stderr)
        return 2
    account, project = args[1], args[3]
    site = args[6] if len(args) >= 7 else None
    target = args[8] if len(args) == 9 else None
    if (not account_email(account) or not FIREBASE_PROJECT.fullmatch(project)
            or (site is not None and not FIREBASE_SITE.fullmatch(site))
            or (target is not None and not FIREBASE_TARGET.fullmatch(target))):
        print("Firebase: cuenta, ID de proyecto o destino inválido.", file=sys.stderr)
        return 2
    try:
        error = firebase_local_destination(Path.cwd(), project, site, target)
        if error:
            print("Firebase: " + error, file=sys.stderr)
            return 1
        with firebase_admin_directory() as cwd:
            accounts = firebase_accounts(lambda argv: probe(argv, cwd=cwd))
            if not accounts or account not in accounts:
                print("Firebase: la cuenta solicitada no está confirmada en Firebase CLI.", file=sys.stderr)
                return 1
            code, output = probe([*NATIVE["Firebase"]["verify"], "--account", account,
                                  "--project", project, "--json"], cwd=cwd, timeout=30)
        result = json.loads(output) if not code else {}
        projects = result.get("result") if isinstance(result, dict) and result.get("status") == "success" else None
        if not isinstance(projects, list) or not any(
                isinstance(row, dict) and row.get("projectId") == project for row in projects):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        print("Firebase: la consulta OAuth no confirmó el ID exacto del proyecto solicitado.", file=sys.stderr)
        return 1
    print("FIREBASE_PROJECT_VERIFIED" + (" HOSTING_CONFIG_VERIFIED" if site is not None else ""))
    return 0


CLOUD_VERIFY_SCOPE = {"AWS CLI v2": "sts_caller_identity", "OCI CLI": "iam_region_list",
                      "Google Cloud CLI": "cli_account_token_only"}


def verify_cloud_cli(name, provider, ui, *, root, run, interactive, observe, diagnose, profile="DEFAULT"):
    def report(state, lines, *, failure=None):
        if observe:
            observe(state)
        if failure and diagnose:
            diagnose(failure)
        if ui is not None:
            ui.show(name, lines)
        return state in ("verified", "token_available")

    def fail(stage, reason, action, *, state="unconfirmed", context=()):
        message = f"{stage}: {reason}. {action}"
        return report(state, [*context, message], failure=message)

    if name == "AWS CLI v2":
        try:
            ok = verify_aws(ui, "default", aws_files(Path.home() / ".aws"), run=run, diagnose=diagnose)
        except (OSError, ValueError) as exc:
            return fail("Configuración local de AWS", subprocess_failure(exc), "Revisa los archivos nativos.")
        if observe:
            observe("verified" if ok else "unconfirmed")
        return ok
    if name == "OCI CLI":
        path = Path.home() / ".oci/config"
        try:
            config = read_native_ini(path)
        except (OSError, ValueError) as exc:
            return fail("Configuración local de OCI", subprocess_failure(exc), "Revisa el archivo de perfiles.")
        if not oci_profile_name(profile) or not config.has_section(profile):
            if oci_pending(path.parent, profile):
                return fail("Configuración local de OCI", "Firma pendiente", "Usa Conectar cuenta para retomarla.",
                            state="pending_key")
            return fail("Configuración local de OCI", "Perfil sin configurar", "Usa Conectar cuenta.", state="not_configured")
        settings = config[profile]
        context = [f"Perfil consultado: {profile} (firma API)."]
        try:
            with oci_config(profile, settings) as target:
                ok, reason, state = oci_regions(target, ui, cwd=root, run=run, interactive=interactive, profile=profile)
        except ValueError:
            return fail("Configuración local de OCI", "perfil incompleto", "Revisa los campos de firma y región.")
        if not ok:
            action = ("Usa Verificar desde una terminal para responder a OCI." if state == "interaction_required"
                      else "Revisa la firma, la región y el acceso a ListRegions. El perfil se conserva.")
            return fail("OCI ListRegions", reason, action, state=state, context=context)
        return report("verified", [*context, "OCI confirmó el acceso a ListRegions.",
                                   "El acceso a otros recursos se verifica con su compartimento, región e identificador."])


    context = ["Acceso a proyecto o recurso sin evaluar. Usa Verificar proyecto para comprobarlo."]
    accounts = gcloud_accounts(run=run, cwd=root)
    active = next((a for a, selected in (accounts or {}).items() if selected), None)
    account = active or (next(iter(accounts)) if accounts and len(accounts) == 1 else None)
    if not account:
        return fail("Cuenta de gcloud", "sin identidad única", "Elige una cuenta de Google Cloud.", context=context)
    context.insert(0, ("Cuenta activa de gcloud: " if active else "Única cuenta de gcloud: ") + account)
    error = gcloud_config_error(run=run, cwd=root)
    if error:
        return fail("Configuración de gcloud", error, "Revisa la configuración de la cuenta.", context=context)
    _, reason = _gcloud_token(account, run=run, cwd=root)
    if reason:
        return fail("Token de gcloud", reason, "Usa Reconectar si la cuenta necesita login.", context=context)
    return report("token_available", [context[0], "Token disponible en gcloud (puede estar en caché).", context[1]])


ADB_STATES = {
    "device": "conectado",
    "offline": "offline",
    "unauthorized": "sin autorización",
    "no permissions": "sin permisos USB",
}


def adb_endpoint(value):
    match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\]):([0-9]{1,5})", value)
    if not match or not 1 <= int(match[2]) <= 65535:
        return None
    if match[1].startswith("["):
        try:
            socket.inet_pton(socket.AF_INET6, match[1][1:-1])
        except OSError:
            return None
    return f"{match[1]}:{int(match[2])}"


class AdbTransport(NamedTuple):
    serial: str
    state: str
    transport_id: str
    usb: bool

    @property
    def endpoint(self):
        if self.usb or adb_endpoint(self.serial) != self.serial:
            return None
        return self.serial

    @property
    def label(self):
        if self.endpoint:
            return "TCP · " + self.endpoint
        if re.fullmatch(r"emulator-[0-9]+", self.serial):
            return "Emulador · " + self.serial
        return f"USB/local · transporte {self.transport_id or 'sin ID'}"

    @property
    def description(self):
        return f"{self.label} · {ADB_STATES.get(self.state, 'estado desconocido')}"


def adb_inventory(run):
    code, output = run(["adb", "devices", "-l"])
    lines = output.splitlines()
    if code or not lines or lines[0].strip() != "List of devices attached":
        return None
    devices = {}
    seen_ids = set()
    for line in lines[1:]:
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) < 2 or fields[0] in devices:
            return None
        serial, state, *details = fields
        if fields[1:3] == ["no", "permissions"]:
            state = "no permissions"
        ids = [item.removeprefix("transport_id:") for item in details if item.startswith("transport_id:")]
        if ids:
            if len(ids) != 1 or not re.fullmatch(r"[0-9]+", ids[0]) or ids[0] in seen_ids:
                return None
            seen_ids.add(ids[0])
        usb = state == "no permissions" or any(item.startswith("usb:") for item in details)
        devices[serial] = AdbTransport(serial, state, ids[0] if ids else "", usb)
    return devices


def adb_check(serial, transport, *, run=probe):
    """Check only the selected transport, never reconnect or fall back to a different device."""
    if not serial or not re.fullmatch("[0-9]{1,20}", transport):
        return 2
    device = (adb_inventory(run) or {}).get(serial)
    matched = bool(device and device.state == "device" and device.transport_id == transport)
    if matched:
        code, state = run(["adb", "-t", transport, "get-state"])
        matched = not code and state.strip() == "device" and (adb_inventory(run) or {}).get(serial) == device
    print(json.dumps({"scope": "transport", "state": "verified" if matched else "unconfirmed"}))
    return 0 if matched else 1


def select_adb_transport(ui, run, *, endpoint=None, tcp_only=False):
    devices = adb_inventory(run)
    if devices is None:
        ui.show("ADB", ["Inventario fallido o ambiguo. Comprueba el servidor y los transportes."])
        return None
    if endpoint:
        device = devices.get(endpoint)
        if not device or device.endpoint != endpoint:
            ui.show("ADB", [f"TCP · {endpoint} · ausente"])
            return None
        return device
    choices = [device for device in devices.values() if not tcp_only or device.endpoint]
    if not choices:
        ui.show("ADB", ["Sin transportes TCP para desconectar." if tcp_only else "Dispositivo ausente."])
        return None
    if len(choices) == 1:
        return choices[0]
    if len({device.label for device in choices}) != len(choices):
        ui.show("ADB", ["Transportes ambiguos. No se pudo distinguir cada destino."])
        return None
    options = [(str(i), device.description) for i, device in enumerate(choices)]
    choice = ui.menu("ADB · Selecciona un transporte", options + [("back", "Volver")], focus="back")
    if choice in (None, "back"):
        return None
    selected = choices[int(choice)]
    if not tcp_only:
        current = adb_inventory(run)
        if not current or current.get(selected.serial) != selected:
            ui.show("ADB", ["El transporte cambió o no se pudo verificar. Actualiza la lista."])
            return None
    return selected


def verify_adb(ui, run, endpoint):
    device = select_adb_transport(ui, run, endpoint=endpoint)
    if not device:
        return False
    ui.show("ADB", [device.description])
    return device.state == "device"


def remove_adb_endpoint(run, selected):
    before = adb_inventory(run)
    if not selected.endpoint or not selected.transport_id or not before or before.get(selected.serial) != selected:
        return False, "El destino cambió o no se pudo verificar. No se solicitó la desconexión."
    code, _ = run(["adb", "disconnect", selected.endpoint])
    after = adb_inventory(run)
    if code:
        return False, "Falló la desconexión o se agotó el tiempo. Verifica antes de reintentar."
    del before[selected.serial]
    if after is None or selected.serial in after or not before.items() <= after.items():
        return False, "Desconexión sin confirmar. Actualiza el inventario."
    return True, "Desconexión TCP confirmada."


def disconnect_adb(ui, run, guard):
    if not ui.confirm("Consultar transportes TCP", ["adb devices puede iniciar el servidor ADB local."]):
        return False
    selected = select_adb_transport(ui, run, tcp_only=True)
    if not selected or not ui.confirm("Desconectar ADB", [selected.description, "Retirar solo este destino TCP."]):
        return False
    with (guard() if guard else nullcontext(False)) as available:
        if available:
            ok, message = remove_adb_endpoint(run, selected)
        else:
            ok, message = False, "Hay Jobs activos o sin verificar. Se conserva la conexión."
    ui.show("ADB", [selected.label, message])
    return ok


def native_verify(name, provider, ui, *, root, run=None, which=None, adb_serial=None, observe=None,
                  interactive=False, diagnose=None, profile="DEFAULT", account=None):
    if name == "Vercel":
        try:
            user = vercel_user(account)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            ui.show(name, [VERCEL_SESSION_ERROR])
            return False
        ui.show(name, ["Usuario verificado · " + user, "El Job verificará el equipo y el proyecto."])
        return True
    if name in CLOUD_VERIFY_SCOPE:
        return verify_cloud_cli(name, provider, ui, root=root, run=run, interactive=interactive,
                                observe=observe, diagnose=diagnose, profile=profile)
    run = run or (lambda args: probe(args, cwd=root))
    if name == "Cloudflare":
        result = verify_cloudflare_token(*read_cloudflare_token(account or "default"), target=account)
        ui.show(name, [cloudflare_verification(result)])
        return result[0]
    if name == "Supabase":
        accounts = supabase_accounts()
        if account is None:
            if len(accounts) != 1:
                if accounts and observe:
                    observe("account_required")
                return False
            account = next(iter(accounts))
        return bool(account in accounts and supabase_verify(accounts[account], account))
    if name == "Netlify":
        code, output = run(list(provider["verify"]))
        try:
            identity = json.loads(output) if code == 0 else None
        except ValueError:
            identity = None
        ok = isinstance(identity, dict) and bool(identity.get("id"))
        ui.show(name, ["Netlify confirmó acceso mediante OAuth. Comprueba sitio y permisos." if ok else
                       "Netlify no confirmó el acceso de la sesión OAuth."])
        return ok
    if name == "Firebase":
        account = select_firebase_account(ui, firebase_accounts(run), account, observe=observe)
        return bool(account and firebase_verify(provider, ui, run, account))
    if name == "Git":
        name_value, email = git_identity(run)
        ok = valid_git_name(name_value) and valid_git_email(email)
        ui.show("Git y GitHub", ["Identidad Git configurada." if ok else "Identidad pendiente o inválida."])
        return ok
    if name == "ADB":
        if not (which or shutil.which)("adb"):
            ui.show(name, ["ADB no está disponible en el PATH."])
            return False
        if adb_serial is None and not ui.confirm("Consultar dispositivos ADB", [
                "adb devices puede iniciar el servidor ADB local.", provider["help"]]):
            return False
        return verify_adb(ui, run, adb_serial)
    if name == "GitHub CLI" and not prepare_native_gh(ui, verify_only=True):
        ui.show(name, ["Configuración privada o sesión pendiente. Usa Configurar o Reconectar."])
        return False
    if name == "Infisical":
        if account is None:
            ui.show(name, ["Selecciona una cuenta para verificarla."])
            return False
        state = (infisical_user_status(run, account.removeprefix("browser:"))
                 if account.startswith("browser:") else infisical_machine_access_status(account))
        ui.show(name, [{"verified": "Autenticación verificada para el método seleccionado.",
                        "not_configured": "Machine Identity sin configurar.",
                        "denied": "Infisical denegó la autenticación del método seleccionado.",
                        "not_authenticated": "No hay sesión de usuario vigente.",
                        "unconfirmed": "Autenticación sin confirmar para el método seleccionado."}[state]])
        return state == "verified"
    if name in ("Codex", *TERMINAL_AGENTS):
        ok = agent_session(provider, run)
        quota = agent_quota(provider["tool"], run) if ok else "unknown"
        ui.show(name, ["Sesión nativa verificada." if ok else "Sesión sin confirmar. Revisa el acceso en Ubuntu.",
                       {"gemini_available": "Gemini con cuota disponible en la consulta.",
                        "gemini_exhausted": "Cuota de Gemini agotada.",
                        "gemini_partial": "Cuota de Gemini disponible en parte del grupo.",
                        "unknown": "Cuota sin confirmar."}[quota],
                       "Comprueba el modelo y la autorización de este proyecto antes de delegar."])
        return ok
    ok = run(list(provider["verify"]))[0] == 0
    ui.show(name, ["Autenticación verificada. El acceso depende del recurso nativo." if ok else
                   "No se confirmó la sesión. Edita la configuración y revisa la conectividad."])
    return ok


def native_disconnect(name, provider, ui, *, root, run=None, launch=None, account=None, adb_guard=None):
    if name in CLOUD_VERIFY_SCOPE:
        return disconnect_cloud_cli(name, ui, run, launch, root)
    run = run or (lambda args: probe(args, cwd=root))
    launch = launch or (lambda args: execute(args, cwd=root))
    if name == "Cloudflare":
        path = cloudflare_token_path(account or "default")
        try:
            if not private_provider_file(path, limit=4096):
                if owned_directory(path.parent):
                    sync_provider_directory(path.parent)
                ui.show(name, ["Sin API token local."])
                return False
            before = path.stat()
            if not ui.confirm("Desconectar Cloudflare", [
                    account or "default", "Retira solo este API token local. La revocación remota se gestiona en Cloudflare."]):
                return False
            with session_change(path.parent):
                if not private_provider_file(path, limit=4096) or path.stat() != before:
                    ui.show(name, ["La cuenta cambió. Actualiza la lista."])
                    return False
                path.unlink()
            sync_provider_directory(path.parent)
        except OSError:
            ui.show(name, ["No se confirmó la retirada del API token local."])
            return False
        ui.show(name, ["API token retirado."])
        return True
    if name == "Firebase":
        accounts = firebase_accounts(run)
        account = select_firebase_account(ui, accounts, account)
        if not account:
            return False
        if not ui.confirm("Desconectar Firebase", [
                "Firebase CLI cerrará la sesión de " + account + ". Puede interrumpir operaciones que la usen.",
                *(["Firebase CLI elegirá una nueva cuenta predeterminada al retirar esta."]
                  if account == accounts[0] and len(accounts) > 1 else [])]):
            return False
        code = launch([*provider["logout"], account, "--interactive"])
        remaining = firebase_accounts(run)
        removed = not code and remaining is not None and set(remaining) == set(accounts) - {account}
        ui.show(name, ["Cuenta OAuth CLI retirada." if removed else
                       "Retirada sin confirmar. Comprueba las sesiones de Firebase CLI antes de reintentar."])
        return removed
    if name == "ADB":
        return disconnect_adb(ui, run, adb_guard)
    if name == "Infisical":
        if account is None:
            ui.show(name, ["Selecciona una cuenta para desconectarla."])
            return False
        if account.startswith("browser:"):
            return disconnect_infisical_profile(ui, run, launch, account.removeprefix("browser:"))
        return disconnect_infisical_machine(ui, account)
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
    # An unsuccessful identity or resource query cannot prove absence.
    active = run(list(provider["verify"]))[0] == 0
    ui.show(name, ["No se confirmó la desconexión.",
                   "Sigue disponible una sesión nativa." if active else
                   "Logout ejecutado. Verificación inconclusa. Comprueba la cuenta en la CLI oficial."])
    return False


GITHUB_LOGIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?", re.I | re.ASCII)
GITHUB_DEFAULT = "@default"


def github_root(*, create=False):
    root = session_root("github")
    native = native_gh_directory().resolve()
    if native == root or root in native.parents or native in root.parents:
        raise PermissionError
    return session_root("github", create=True) if create else root


def github_stamp(directory):
    if not prepare_native_gh(None, verify_only=True, directory=directory):
        raise PermissionError
    files = (directory / "hosts.yml", directory / "config.yml")
    if directory != native_gh_directory() and set(directory.iterdir()) != set(files):
        raise PermissionError
    return {path.name: github_file_stamp(path.lstat()) for path in files}


def github_file_stamp(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns


def github_snapshot(directory, home):
    # Even a failed API read can migrate both YAML files. Only expose disposable copies to gh.
    stamp = github_stamp(directory)
    for name, expected in stamp.items():
        fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if github_file_stamp(os.fstat(fd)) != expected:
                raise PermissionError
            fd_out = os.open(home / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd_out, "wb") as target:
                shutil.copyfileobj(source, target)
    if github_stamp(directory) != stamp:
        raise PermissionError
    return stamp


def github_accounts():
    accounts = {}
    native = native_gh_directory()
    if os.path.lexists(native / "hosts.yml"):
        accounts[GITHUB_DEFAULT] = native
    root = github_root()
    if root.exists():
        for folder in sorted(root.iterdir()):
            if GITHUB_LOGIN.fullmatch(folder.name) and folder.name == folder.name.lower():
                accounts[folder.name] = folder
    return accounts


def github_environment(home, directory):
    gh, search = credential_cli("gh")
    env = {**installer_environment(home), "PATH": search, "GH_CONFIG_DIR": str(directory),
           "GH_HOST": "github.com", "GH_NO_UPDATE_NOTIFIER": "1", "GH_PROMPT_DISABLED": "1",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_CEILING_DIRECTORIES": str(home.parent), "DBUS_SESSION_BUS_ADDRESS": "disabled:"}
    return gh, env


def github_login(gh, env, home):
    code, value = probe([gh, "api", "--hostname", "github.com", "user", "--jq", ".login"],
                        cwd=home, env=env)
    if code or not GITHUB_LOGIN.fullmatch(value.strip()):
        raise ValueError
    return value.strip().lower()


def github_target(checkout, repo):
    git, search = credential_cli("git")
    env = {**installer_environment(Path.home()), "PATH": search}
    if os.environ.get("XDG_CONFIG_HOME"):
        env["XDG_CONFIG_HOME"] = os.environ["XDG_CONFIG_HOME"]

    def read(*args):
        code, value = probe([git, *args], cwd=checkout, env=env)
        return "" if code else value.removesuffix("\n")

    origin = read("config", "--get-all", "remote.origin.url")
    url = origin.removesuffix(".git")
    target = url.removeprefix("https://github.com/")
    owner, _, name = target.partition("/")
    if (url == target or not GITHUB_LOGIN.fullmatch(owner) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", name)
            or name in (".", "..") or (repo and repo.lower() != target.lower())):
        raise ValueError
    push = read("config", "--get-all", "remote.origin.pushurl")
    for value in (origin, push or origin, read("remote", "get-url", "--all", "origin"),
                  read("remote", "get-url", "--push", "--all", "origin")):
        if value not in (url, url + ".git"):
            raise ValueError
    ident = read("-c", "user.useConfigOnly=true", "var", "GIT_AUTHOR_IDENT")
    match = re.fullmatch(r"(.+) <([^<>]+)> \d+ [+-]\d{4}", ident)
    author = "sin confirmar"
    if match and valid_git_name(match[1]) and valid_git_email(match[2]):
        author = f"{match[1]} <{match[2]}>"
    if not author.isprintable() or re.search(r"://|gh[pousr]_|github_pat_", author, re.I):
        author = "sin confirmar"
    return target, author, git


def github_verify(checkout, account, repo=None):
    try:
        target, author, git = github_target(checkout, repo)
    except (OSError, ValueError):
        return False, ["Revisa el checkout y el origen HTTPS de github.com para lectura y envío."]
    lines = ["Repositorio · github.com/" + target, "Autor Git · " + author]
    try:
        accounts = github_accounts()
        if not account:
            if len(accounts) != 1:
                return False, lines + ["Selecciona una cuenta con --account."]
            account, = accounts
        directory = accounts[account]
        with session_change(directory, shared=True), tempfile.TemporaryDirectory(dir="/tmp") as folder:
            home = Path(folder)
            stamp = github_snapshot(directory, home)
            gh, env = github_environment(home, home)
            login = github_login(gh, env, home)
            if account != GITHUB_DEFAULT and account != login:
                raise ValueError
            lines.append("Cuenta gh · " + login)
            rc, actual = probe([gh, "api", "--hostname", "github.com", "repos/" + target,
                                "--jq", ".full_name"], env=env, cwd=home)
            api = not rc and actual.strip().lower() == target.lower()
            # Never run the transport under the checkout's config, helpers or URL rewrites.
            rc, _ = probe([git, "-c", "credential.helper=", "-c",
                           "credential.helper=!" + shlex.quote(gh) + " auth git-credential",
                           "-c", "http.followRedirects=false", "ls-remote",
                           "https://github.com/" + target + ".git", "HEAD"], env=env, cwd=home)
            if stamp != github_stamp(directory):
                raise ValueError
            lines += ["API gh · " + ("lectura confirmada" if api else "sin confirmar"),
                      "Git HTTPS · " + ("lectura confirmada" if not rc else "sin confirmar")]
            return api and not rc, lines
    except (KeyError, OSError, RuntimeError, ValueError):
        return False, lines + ["Cuenta ausente, ocupada, insegura o distinta de la esperada."]


def github_command(args):
    if args == ["--accounts"]:
        try:
            print(json.dumps(list(github_accounts())))
            return 0
        except (OSError, ValueError, RuntimeError):
            print("Revisa las sesiones en Integraciones.", file=sys.stderr)
            return 1
    account = None
    if args[:1] == ["--account"] and len(args) >= 2:
        account, args = args[1].lower(), args[2:]
    if account == "" or len(args) != 3 or args[::2] != ["--repo", "--verify"] or not args[1]:
        print("Uso: luchtar github [--account LOGIN|@default] --repo OWNER/REPO --verify", file=sys.stderr)
        return 2
    ok, lines = github_verify(Path.cwd(), account, args[1])
    print("\n".join(lines))
    return 0 if ok else 1


def github_action(ui, action, account):
    title = "Git y GitHub"
    if action == "verify":
        checkout = ui.entry("Ruta del checkout con origin HTTPS", paths=True, default=str(Path.cwd()))
        if checkout:
            _, lines = github_verify(Path(checkout).expanduser(), account)
            ui.show(title, lines)
        return
    if action == "add":
        account = ui.entry("Login de GitHub que vas a conectar")
        if not account:
            return
        account = account.lower()
    if not account or not GITHUB_LOGIN.fullmatch(account) or action not in ("add", "repair", "disconnect"):
        raise ValueError
    directory = github_root() / account
    hosts = directory / "hosts.yml"
    if action == "add" and os.path.lexists(directory):
        ui.show(title, ["La cuenta ya tiene una fila. Usa Reconectar cuenta."])
        return
    before = None if action == "add" else github_stamp(directory)
    if action == "disconnect":
        if ui.confirm("Desconectar " + account, ["Retira solo la sesión local de esta fila.",
                                                "El acceso concedido en GitHub sigue vigente."]):
            with session_change(directory):
                if github_stamp(directory) != before:
                    raise ValueError
                hosts.unlink()
                (directory / "config.yml").unlink()
                directory.rmdir()
            ui.show(title, ["Cuenta desconectada."])
        return
    if not ui.confirm("Conectar " + account, [
            "Usa el navegador oficial de GitHub. Verifica la cuenta antes de autorizar.",
            "gh guardará el token sin cifrar en un archivo privado (0600) dentro de esta distribución.",
            "Se reemplaza solo esta fila tras verificar el login."]):
        return
    root = github_root(create=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".login-") as folder:
        home = Path(folder)
        candidate = home / "gh"
        candidate.mkdir(mode=0o700)
        gh, env = github_environment(home, candidate)
        del env["GH_PROMPT_DISABLED"]
        env["GIT_CONFIG_GLOBAL"] = str(home / ".gitconfig")
        login = [gh, "auth", "login"]
        code, help_text = probe([*login, "--help"], cwd=home, env=env)
        if code or "--insecure-storage" not in help_text:
            ui.show(title, ["Esta versión de gh no confirma almacenamiento aislado."])
            return
        if execute([*login, "--web", "--hostname", "github.com", "--git-protocol", "https",
                    "--insecure-storage"], cwd=home, env=env):
            ui.show(title, ["Conexión interrumpida o fallida. Se conserva la sesión local anterior."])
            return
        verified = github_stamp(candidate)
        if github_login(gh, env, home) != account or github_stamp(candidate) != verified:
            ui.show(title, ["La sesión no corresponde al login solicitado."])
            return
        if before is None:
            with session_change(root):
                if os.path.lexists(directory):
                    raise FileExistsError
                candidate.rename(directory)
        else:
            with session_change(directory):
                if github_stamp(directory) != before:
                    raise ValueError
                publish_provider_file(candidate / "hosts.yml", hosts)
    ui.show(title, ["Cuenta verificada · github.com/" + account])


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


# Exit status is only a suggestion to the Windows entry. No command,
# credential, privileged descriptor or configuration crosses this boundary.
APT_REQUESTS = {("git",): 41, ("gh",): 42, ("adb",): 43,
                ("unzip",): 44, ("gpg",): 45, ("unzip", "gpg"): 46}


def apt_versions(key):
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/nonexistent"}
    rc, policy = probe(["/usr/bin/apt-cache", "policy", key], env=env, cwd="/")
    values = re.findall(r"(?m)^  (?:Installed|Candidate): (\(none\)|[0-9][a-zA-Z0-9.+:~-]*)$", policy)
    if rc or len(values) != 2 or values[1] == "(none)":
        raise VersionError("Candidata APT no disponible. Actualiza los índices desde Windows")
    previous, version = values
    if previous == "(none)":
        return None, version, "Instalar"
    rc, files = probe(["/usr/bin/dpkg-query", "-L", key], env=env, cwd="/")
    if rc or "/usr/bin/" + key not in files.splitlines():
        raise VersionError("El ejecutable no pertenece al paquete del sistema")
    rc, _ = probe(["/usr/bin/dpkg", "--compare-versions", previous, "lt", version], env=env, cwd="/")
    if rc == 0:
        return previous, version, "Actualizar"
    if rc != 1:
        raise VersionError("Versiones APT no comparables")
    return previous, version, "Actualizado" if previous == version else "Instalada superior"


def provider_versions(provider, ui):
    key = provider["tool"]
    binary = shutil.which(key) if key != "tunnel-client" else None
    if "apt" in provider:
        previous, version, state = apt_versions(key)
        details = ["APT · índices locales de Ubuntu"]
        if binary and (not previous or Path(binary).resolve() != Path("/usr/bin", key).resolve()):
            details.append("Ejecutable externo · " + (binary_version(key, binary) or "versión no comparable"))
            state = "Instalación externa conservada"
        elif previous:
            effective = binary_version(key, binary) if binary else None
            if not effective:
                state = "Incompatible o fuera del PATH"
            else:
                details.append("Binario efectivo · " + effective)
        return previous, dict(version=version), state, details
    previous = managed_version(provider)
    effective = previous or (binary_version(key, binary) if binary else None)
    details = []
    release = candidate(provider, ui)
    if not release:
        return effective, None, "Consulta oficial no disponible", details
    if release.get("engine"):
        details.append("Requisito Node · " + release["engine"])
    if previous:
        local = tuple(map(int, previous.split(".")))
        remote = tuple(map(int, release["version"].split(".")))
        state = "Actualizar" if local < remote else "Actualizado" if local == remote else "Instalada superior"
    elif binary:
        state = "Instalación externa conservada" if effective else "Incompatible o no comparable"
    elif os.path.lexists(managed_binary(provider)):
        state = "Instalación no verificable. Se conserva"
    else:
        state = "Instalar"
    return effective, release, state, details


def apply_version(name, provider, ui, release, previous, quiescent):
    key = provider["tool"]
    if previous and not quiescent():
        raise VersionError("Detén Local Bridge y cierra operaciones locales antes de actualizar")
    if not previous and key != "tunnel-client" and shutil.which(key):
        raise VersionError("Cambió el PATH. Vuelve a consultar")
    if "apt" in provider:
        if apt_versions(key)[:2] != (previous, release["version"]):
            raise VersionError("Cambió la candidata APT. Vuelve a consultar")
        return install_apt_packages(name, (key,), ui, upgrade=bool(previous), version=release["version"])
    options = dict(release=release, previous=previous, quiescent=quiescent)
    if "package" in provider:
        return install_npm_provider(provider, ui, **options)
    if "release" in provider:
        return install_release(key, ui, **options)
    return install_cloud(key, name, ui, **options)


def install_apt_packages(name, packages, ui, *, upgrade=False, version=None):
    if platform.system() != "Linux" or not ubuntu() or packages not in APT_REQUESTS:
        return False
    if os.environ.get("LUCHTAR_CONSOLE") != "1":
        ui.show(name, ["Esta sesión operativa no puede solicitar instalaciones en Ubuntu.",
                       "Nunca introduzcas aquí una contraseña de administración."])
        return False
    code = APT_REQUESTS[packages]
    if (upgrade or version) and code > 43:
        return False
    action = "actualizar" if upgrade else "instalar"
    if ui.confirm("Preparar " + name, [
            "Windows pedirá autorización para " + action + " en Ubuntu · " + ", ".join(packages),
            "Candidata APT · " + version if version else "Se consultarán los índices de Ubuntu.",
            "Incluye dependencias. Vuelve a consultar al regresar a esta integración."]):
        # No terminal input, version or package strings cross into Windows.
        raise SystemExit(code + 10 if upgrade else code + 20 if version else code)
    return None


def prepare_aws_install(ui):
    missing = tuple(binary for binary in ("unzip", "gpg") if not shutil.which(binary))
    if not missing:
        return True
    return install_apt_packages("prerrequisitos de AWS CLI v2", missing, ui)


def install_cloud(key, name, ui, *, release=None, previous=None, quiescent=None):
    provider = NATIVE[name]
    target = provider_directory() / key
    marker = target / INSTALL_MARKER
    stage = "Preparación del destino privado"
    try:
        with provider_lock() as lock:
            retry = (not previous and owned_directory(target, private=True)
                     and private_provider_file(marker, limit=0))
            if not previous and os.path.lexists(target) and not retry:
                raise VersionError("La ruta de instalación ya existe. Se conservó su contenido")
            release = release or candidate(provider, ui)
            if not release:
                return False
            if not confirm_release(ui, provider, release, previous):
                return None
            if key == "aws":
                ready = prepare_aws_install(ui)
                if ready is not True:
                    return ready
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".cloud-install-") as tmp:
                folder = Path(tmp)
                env = installer_environment(folder)
                options = dict(cwd=folder, env=env, check=True, pass_fds=(lock,), stdin=subprocess.DEVNULL,
                               capture_output=True)
                version = release["version"]
                if key == "aws":
                    stage = "Descarga del instalador AWS"
                    source = folder / "install.sh"
                    source.write_bytes(build_toolchains().metadata(release["url"], 1024 ** 2))
                    env.update(XDG_DATA_HOME=str(target), XDG_BIN_HOME=str(target / "bin"))
                    # The official installer verifies the versioned bundle with its embedded key.
                    command = ["bash", str(source), "--version", version]
                else:
                    stage = "Descarga y comprobación SHA-256 de " + key
                    source = folder / release["url"].split("/")[-1]
                    sdk = build_toolchains()
                    sdk.download(release["url"], release["digest"], source)
                    if key == "gcloud":
                        sdk.extract(source, folder / "content", False)
                        source = folder / "content/google-cloud-sdk"
                        source.chmod(0o700)
                        identity = source / "VERSION"
                        if (identity.is_symlink() or not identity.is_file() or identity.stat().st_size > 128
                                or identity.read_text(encoding="ascii").strip() != version):
                            raise VersionError("El archivo no contiene la versión oficial de gcloud")
                        if binary_version(key, source / "bin/gcloud") != version:
                            raise VersionError("El binario no informó la versión oficial de gcloud")
                    else:
                        command = [str(target / "bin/python"), "-I", "-m", "pip", "--isolated",
                                   "--disable-pip-version-check", "--no-input", "install",
                                   "--index-url", "https://pypi.org/simple", str(source)]
                if retry:
                    target.rename(folder / "partial")
                # OCI shebangs and AWS links embed the final prefix. Keep the predecessor
                # outside the temporary tree until the final executable is confirmed.
                with replacement(provider, target, previous, quiescent):
                    if key == "gcloud":
                        source.rename(target)
                    else:
                        target.mkdir(mode=0o700)
                        marker.touch(mode=0o600, exist_ok=False)
                        if key == "oci":
                            stage = "Preparación del venv OCI"
                            subprocess.run([sys.executable, "-I", "-m", "venv", str(target)], **options)
                        stage = "Instalador oficial " + key
                        subprocess.run(command, **options)
                        if key == "oci":
                            (target / "cli-bin").mkdir(mode=0o700)
                            (target / "cli-bin/oci").symlink_to("../bin/oci")
                    stage = "Comprobación de versión"
                    binary = managed_binary(provider)
                    if not binary.resolve(strict=True).is_relative_to(target) or binary_version(key, binary) != version:
                        raise VersionError("El binario no informó la versión oficial de " + key)
                    record_release(target, key, release, binary)
                    if key != "gcloud":
                        marker.unlink()
                    activate_native_paths()
                    if managed_version(provider) != version:
                        raise VersionError("Versión efectiva sin confirmar en PATH")
        return True
    except INSTALL_ERRORS as exc:
        return install_error(ui, name, exc if isinstance(exc, VersionError) else
                             VersionError(stage + " · " + subprocess_failure(exc)))


def installer_environment(home):
    # Installation and version probes need no provider credentials.
    env = {name: value for name, value in os.environ.items()
           if name in {"PATH", "TERM", "LANG", "TZ", "LC_ALL", "LC_CTYPE"}}
    return {**env, "HOME": str(home), "XDG_CACHE_HOME": str(home / ".cache"), "DO_NOT_TRACK": "1",
            "NO_COLOR": "1", "NO_UPDATE_NOTIFIER": "1", "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true"}


def install_agent(name, provider, ui):
    home = Path.home()
    target = home / ".local/bin" / provider["tool"]
    if (not os.getuid() or os.getuid() != os.geteuid() or not ubuntu()
            or os.environ.get("LUCHTAR_CONSOLE") != "1" or not re.search("microsoft.*WSL2", platform.release(), re.I)):
        ui.show(name, ["Abre Luchtar desde Windows con la cuenta operativa de Ubuntu WSL2."])
        return False
    url = provider["installer"]
    if not ui.confirm("Instalar " + name, [
            f"Descargar y ejecutar con Bash el instalador oficial de {url}",
            "Instalación en tu cuenta de Ubuntu sin sudo. Puede actualizar el perfil de shell y el propio agente.",
            "El inicio de sesión y la autorización para ChatGPT son independientes."]):
        return False
    env = installer_environment(home)
    env["PATH"] = "/usr/bin:/bin"
    try:
        with provider_lock():
            if os.path.lexists(target) or not owned_directory(target.parent, create=True):
                ui.show(name, ["Revisa ~/.local/bin. Se conserva la instalación existente."])
                return False
            # Fetch completely before invoking Bash. Neither stage runs in the user's checkout.
            response = subprocess.run(
                ["/usr/bin/curl", "-q", "--proto", "=https", "--proto-redir", "=https", "-fsSL",
                 "--max-filesize", "262144", "--max-time", "45", url],
                stdin=subprocess.DEVNULL, capture_output=True, cwd=home, env=env, timeout=50, check=True)
            if not response.stdout.startswith(b"#!/bin/bash") or len(response.stdout) > 262144:
                raise ValueError()
            subprocess.run(["/bin/bash"], input=response.stdout, cwd=home, env=env, check=True, timeout=300)
    except (OSError, ValueError, subprocess.SubprocessError):
        ui.show(name, ["Instalación sin confirmar. Comprueba la conexión y la versión antes de reintentar."])
        return False
    activate_native_paths()
    return True


def prepare_native_tool(name, provider, ui, *, run, launch, which, status=None):
    if status is None:
        status = native_detect(provider, run=run, which=which)
    key = provider["tool"]
    if key in CLOUD_DOCS:
        target = provider_directory() / key
        managed_bin = target / ("cli-bin" if key == "oci" else "bin") / key
        executable = which(key)
        retry = (target / INSTALL_MARKER).is_file() and (
            status != "Instalado" or executable == str(managed_bin))
        if retry or status == "Ausente" or (status == "AWS CLI v1" and not os.path.lexists(target)):
            installed = install_cloud(key, name, ui)
            if installed is not True:
                return False
            activate_native_paths()
            status = native_detect(provider, run=run, which=which)
    if name in TERMINAL_AGENTS:
        if status == "Ausente":
            if not install_agent(name, provider, ui):
                return False
            status = native_detect(provider, run=run, which=which)
        if status != "Instalado":
            ui.show(name, ["No se confirmó una versión utilizable en el PATH de Ubuntu."])
            return False
        return True
    ui.show(name, [status])
    if status == "Ausente":
        package = provider.get("apt")
        if provider.get("package"):
            ok = install_npm_provider(provider, ui, run, launch, which)
        elif provider.get("release"):
            ok = install_release(provider["release"], ui, launch)
        elif package:
            try:
                previous, version, action = apt_versions(package)
            except VersionError as exc:
                return install_error(ui, name, exc)
            if previous or action != "Instalar":
                return install_error(ui, name, VersionError("El paquete APT ya está instalado. Revisa el PATH"))
            ok = install_apt_packages(name, (package,), ui, version=version)
            if ok is None:
                return False
        else:
            ok = False
        if not ok or native_detect(provider, run=run, which=which) != "Instalado":
            ui.show(name, ["Instalación pendiente o binario fuera del PATH. Puedes reanudar desde Integraciones."])
            return False
    elif status != "Instalado":
        ui.show(name, ["Repara la versión en el PATH antes de autenticar."])
        return False
    return True


def firebase_only(directory):
    # Firebase replaces its JSON atomically. Its parent can also contain other clients' sessions.
    try:
        return (private_provider_file(directory / "firebase-tools.json")
                and all(path.name == "firebase-tools.json" or
                        (path.match("update-notifier-*.json") and private_provider_file(path))
                        for path in directory.iterdir()))
    except OSError:
        return False


def codex_provider_roots():
    """Limit interactive writes to existing, protected native client directories."""
    config = Path.home() / ".config"
    clients = {"gcloud": "gcloud"}
    if Path(os.environ.get("XDG_CONFIG_HOME") or config) == config:
        clients.update(netlify="netlify", configstore="firebase")
        if not os.environ.get("SENTRY_CONFIG_DIR"):
            clients["sentry"] = "sentry"
    roots = []
    for name, tool in clients.items():
        directory = config / name
        if not shutil.which(tool) or not owned_directory(directory, private=True):
            continue
        if any(os.path.lexists(parent / ".git") for parent in (directory, *directory.parents)):
            continue
        if tool == "firebase" and not firebase_only(directory):
            continue
        roots.append(str(directory))
    return roots


def prepare_codex(ui, run):
    import tomllib

    if (not os.getuid() or os.getuid() != os.geteuid() or os.environ.get("LUCHTAR_CONSOLE") != "1"
            or not re.search("microsoft.*WSL2", platform.release(), re.I)):
        ui.show("Codex", ["Usa luchtar desde Windows con el usuario operativo de WSL2 dedicado."])
        return False
    directory = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    path = directory / "config.toml"
    defaults = {"approval_policy": "never", "sandbox_mode": "danger-full-access"}
    try:
        if (not directory.is_relative_to(Path.home()) or ".." in directory.parts
                or any(os.path.lexists(p / ".git") for p in path.parents)):
            raise PermissionError()
        original = private_provider_bytes(path)
        text = (original or b"").decode("utf-8")
        config = tomllib.loads(text)
        if ("default_permissions" in config or "profile" in config
                or any(config.get(key, value) != value for key, value in defaults.items())):
            ui.show("Codex", ["Revisa el perfil, approval_policy y sandbox_mode en config.toml. Se conserva el archivo."])
            return False
        prefix = "".join(f'{key} = "{value}"\n' for key, value in defaults.items() if key not in config)
        candidate = prefix + text
        if len(candidate.encode()) > 65536:
            raise ValueError()
        if prefix and not ui.confirm("Preparar Codex en WSL dedicado", [
                "Añadir a config.toml del CODEX_HOME efectivo las opciones que falten.",
                "never y danger-full-access permiten ejecutar sin pedir aprobación, con acceso completo",
                "a los archivos, sesiones y red del usuario en todos los proyectos. Solo para WSL dedicado autorizado."]):
            return False
        if not owned_directory(directory, create=True):
            raise PermissionError()
        # Ask the native loader about enforced policy. Never supply overrides.
        code, output = run(["codex", "app-server", "--print-startup-config"])
        if code:
            raise ValueError()
        requirements = json.loads(output)["configRequirements"]["requirements"]
        if requirements is not None:
            for key, value in (("allowedApprovalPolicies", "never"), ("allowedSandboxModes", "danger-full-access")):
                allowed = requirements.get(key)
                if allowed is not None and (not isinstance(allowed, list) or value not in allowed):
                    raise ValueError()
            if requirements.get("allowedPermissionProfiles") is not None:
                raise ValueError()
        # Prepend only root keys. Keep comments, tables and all original bytes.
        if prefix and not write_private_provider_file(
                path, lambda stream: stream.write(candidate),
                before_replace=lambda: private_provider_bytes(path) == original):
            raise ValueError()
        if private_provider_bytes(path) != candidate.encode():
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        ui.show("Codex", ["Preparación sin confirmar. Revisa CODEX_HOME, permisos privados, config.toml y política administrada.",
                          "Respeta las restricciones de la CLI y comprueba los valores efectivos antes de delegar."])
        return False
    ui.show("Codex", ["Valores predeterminados preparados. Comprueba la política efectiva en cada Job."])
    return True


def native_setup(name, provider, ui, *, root, run=None, launch=None, which=None, edit=False, reconnect=None,
                 account=None):
    native_run, native_launch = run, launch
    if run is None:
        run = lambda args: probe(args, cwd=root)
    if launch is None:
        launch = lambda args, **kwargs: execute(args, cwd=root, **kwargs)
    which = which or shutil.which
    # Version detection and preparation must not use the session runner.
    if not prepare_native_tool(name, provider, ui, run=probe if native_run is None else native_run,
                               launch=launch, which=which):
        return
    if name == "Codex" and not edit and not prepare_codex(ui, run):
        return False
    if name == "Supabase":
        # Installation returns to the account menu. Never run an implicit login.
        return True
    if name == "Vercel":
        return native_verify(name, provider, ui, root=root)
    if name == "Cloudflare":
        return configure_cloudflare(ui, reconnect=edit)
    if name == "OCI CLI":
        ok = configure_oci(provider, ui, native_launch, edit=edit, cwd=root, run=native_run)
        if ok is None:
            ui.show(name, ["Configuración cancelada. Se conservó el perfil."])
        return bool(ok)
    if name == "AWS CLI v2":
        snapshots = aws_files(Path.home() / ".aws")
        if not edit and aws_profiles(snapshots)[0] == "sso":
            ui.show(name, ["default ya tiene SSO. Elige la acción sobre el perfil."])
            return False
        return configure_aws(ui, native_launch, cwd=root, reconnect=edit, run=native_run, snapshots=snapshots)
    if name == "Google Cloud CLI":
        return connect_gcloud(ui, cwd=root, run=native_run, launch=native_launch)
    if name == "Netlify":
        if not edit and native_verify(name, provider, ui, root=root, run=native_run):
            return True
        if not ui.confirm("Reconectar " + name if edit else "Configurar " + name,
                          ["Completa la autenticación nativa con la cuenta dedicada."]):
            return None
        login = [*provider["login"], "--new"] if edit else list(provider["login"])
        if launch(login):
            ui.show(name, ["La configuración nativa quedó sin confirmar."])
            return False
        return native_verify(name, provider, ui, root=root, run=run)
    if name == "Git":
        current_name, current_email = git_identity(run)
        if edit or not (valid_git_name(current_name) and valid_git_email(current_email)):
            return edit_git_identity(ui, run, launch)
        return native_verify(name, provider, ui, root=root, run=run)
    if name == "ADB":
        address = ui.entry("Destino TCP host:puerto (vacío para verificar el transporte actual)")
        if not address:
            return native_verify(name, provider, ui, root=root, run=run, which=which)
        endpoint = adb_endpoint(address)
        if not endpoint:
            ui.show(name, ["Dirección TCP inválida."])
            return False
        code, _ = run(["adb", "connect", endpoint])
        if code:
            ui.show(name, [f"TCP · {endpoint} · conexión fallida o tiempo agotado."])
            return False
        return native_verify(name, provider, ui, root=root, run=run, which=which, adb_serial=endpoint)
    if name == "Firebase":
        accounts = firebase_accounts(run)
        if accounts is None or edit:
            account = select_firebase_account(ui, accounts, account)
            if account:
                ui.show(name, [
                    "Cuenta: " + account,
                    "Firebase CLI 16.0.1 puede sustituir la cuenta predeterminada al usar login --reauth.",
                    "Fuera del proyecto ejecuta firebase login:add --no-localhost --interactive, sin correo.",
                    "Elige ese mismo correo en el navegador. Firebase CLI actualiza la cuenta elegida allí.",
                    "Después, verifica la conexión de esa cuenta en Integraciones.",
                ])
            return False
        if not ui.confirm("Agregar cuenta de Firebase" if accounts else "Conectar Firebase", [
                "Completa OAuth en el navegador con la cuenta de Firebase que quieres conectar.",
                *(["Elige una cuenta nueva. Si eliges una ya registrada, Firebase CLI puede renovar su sesión."]
                  if accounts else [])]):
            return False
        login = ["firebase", "login:add", "--no-localhost"] if accounts else list(provider["login"])
        if launch([*login, "--interactive"]):
            ui.show(name, ["Autenticación OAuth interrumpida o fallida. Comprueba las sesiones antes de reintentar."])
            return False
        observed = firebase_accounts(run)
        added = set(observed or ()) - set(accounts)
        if (len(added) != 1 or not observed
                or (accounts and (observed[0] != accounts[0] or set(accounts) - set(observed)))):
            ui.show(name, ["Firebase CLI no confirmó una única cuenta nueva. Revisa las sesiones antes de reintentar."])
            return False
        account, = added
        return firebase_verify(provider, ui, run, account)
    # Prepare before reading/authenticating the native session. A selected
    # setup/repair can create or tighten the directory; Verify never does.
    if name == "GitHub CLI" and not prepare_native_gh(ui, approved=True):
        return False
    if name == "Infisical":
        if account is not None and not edit:
            return native_verify(name, provider, ui, root=root, run=run, account=account)
        return configure_infisical(ui, run, launch, account=account)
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
                           *(["Git HTTPS reutilizará esta sesión y configurará su helper global. Luchtar prepara los permisos del directorio nativo."] if name == "GitHub CLI" else [])]):
            return
        login = list(provider["login"])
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


def distribution_support(root, *, run=probe):
    from runpy import run_path

    if root != Path.home() / ".local/share/luchtar" or root != Path(__file__).resolve().parents[1]:
        raise ValueError("Distribution location changed")
    prefix = ["git", "-C", str(root)]
    code, value = run(prefix + ["rev-parse", "HEAD"])
    head = value.strip()
    if code or not reviewed_checkout(root, head, run):
        raise ValueError("Unverified distribution checkout")
    code, history = run(prefix + ["rev-list", "--first-parent", "refs/project-os/integrated-main-v1"])
    if code or head not in history.splitlines():
        raise ValueError("Unverified integrated revision")
    helper = root / "tools/project_local.py"
    code, _ = run(prefix + ["ls-files", "--error-unmatch", "--", "tools/project_local.py"])
    if code or helper.resolve(strict=True) != helper:
        raise ValueError("Unverified distribution helper")
    return run_path(str(helper))


def bridge_observer(root):
    """Find the private installed runtime without inspecting any Git worktree."""
    venv = root / "local-bridge/.venv"
    python = venv / "bin/python"
    receipt = venv / ".project-os-bridge-install.json"
    try:
        if venv.resolve(strict=True) != venv or python.parent.is_symlink() or not python.is_file():
            return None
        guard = venv.parent / ".venv-install.guard"
        try:
            info = guard.lstat()
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or guard.resolve(strict=True) != guard):
                return None
            try:
                (guard / "active.json").lstat()
            except FileNotFoundError:
                pass
            else:
                return None
        source = globals().get("policy")
        if source is None:
            # Bridge diagnostics loads this catalog directly from its bound checkout.
            from runpy import run_path
            from types import SimpleNamespace
            path = Path(__file__).parents[1] / "local-bridge/src/project_os_bridge/distribution.py"
            source = SimpleNamespace(**run_path(str(path)))
        return python, source.parse_receipt(source.private_file(receipt, 1024))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def bridge_runtime(root, *, run=probe):
    """Require the reviewed distribution and exact retained rollback for writes."""
    runtime = bridge_observer(root)
    if not runtime:
        return None
    python, receipt = runtime
    try:
        local = distribution_support(root, run=run)
        head = local["managed_revision"](root, clean=True)
        if not head:
            return None
        if receipt["sha"] != head and not local["retained_rollback"](
                root, receipt, head, Path.home() / ".project-os-bridge"):
            return None
        return python
    except (OSError, ValueError, KeyError, TypeError):
        return None


def bridge_query(python, instance, *args, run=probe):
    command = [str(python), "-I", "-B", "-m", "project_os_bridge.admin", "--root", str(instance), *args]
    return query_json(command, run=run, timeout=5 if "--snapshot" in args else 60)


def query_json(command, *, run=probe, timeout=60):
    rc, output = run(command, timeout=timeout)
    if rc:
        return None
    try:
        result = json.loads(output)
        return result if isinstance(result, dict) else None
    except ValueError:
        return None


def bridge_action(python, instance, *args, launch=execute):
    return launch([str(python), "-I", "-m", "project_os_bridge.admin",
                   "--root", str(instance), *args])


def reviewed_local_admin(root, *, run=probe):
    """Resolve the reviewed installed ref, independent of HEAD or wheel."""
    try:
        if root != Path.home() / ".local/share/luchtar" or root.resolve(strict=True) != root:
            return None
        for directory in (root, root / ".git"):
            if directory.is_symlink() or not owned_directory(directory, private=True):
                return None
        prefix = ["git", "-C", str(root)]
        code, keys = run(prefix + ["config", "--local", "--no-includes", "--name-only", "--list"])
        if code or any(key.startswith(("url.", "include.", "includeif.", "http.", "filter."))
                       for key in keys.lower().splitlines()):
            return None
        code, top = run(prefix + ["rev-parse", "--show-toplevel"])
        origin_rc, origin = run(prefix + ["config", "--local", "--get-all", "remote.origin.url"])
        if code or top.strip() != str(root) or origin_rc or origin.strip() != ORIGIN:
            return None
        code, bound = run(prefix + ["show-ref", "--verify", "--hash", "refs/project-os/installed-v1"])
        bound = bound.strip()
        if code or not re.fullmatch(r"[0-9a-f]{40}", bound):
            return None
        code, history = run(prefix + ["rev-list", "--first-parent", "refs/project-os/integrated-main-v1"])
        if code or bound not in history.splitlines():
            return None
        return bound
    except (OSError, ValueError):
        return None


# Local recovery must execute the reviewed source, not cached bytecode or a
# partially updated worktree. This loader is limited to the Bridge package.
LOCAL_SOURCE = r"""
import importlib.abc, importlib.machinery, importlib.util, os, re, runpy, subprocess, sys
from pathlib import Path
root, revision, module = Path(sys.argv.pop(1)), sys.argv.pop(1), sys.argv.pop(1)
if not re.fullmatch(r"[0-9a-f]{40}", revision):
    raise SystemExit(2)
env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
       "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
def git(*args):
    return subprocess.check_output(["/usr/bin/git", "-C", str(root),
                                    "-c", "core.fsmonitor=false", *args],
                                   env=env, stderr=subprocess.DEVNULL, timeout=10)
if git("show-ref", "--verify", "--hash", "refs/project-os/installed-v1").strip() != revision.encode():
    raise SystemExit(2)
prefix = "local-bridge/src/"
class Loader(importlib.machinery.SourceFileLoader):
    def module_command(self, name):
        loader = sys.orig_argv[sys.orig_argv.index("-c") + 1]
        return [sys.executable, "-I", "-B", "-c", loader, str(root), revision, name]

    def get_code(self, fullname):
        relative = Path(self.path).relative_to(root).as_posix()
        return self.source_to_code(git("show", revision + ":" + relative), self.path)
class Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "project_os_bridge" and not fullname.startswith("project_os_bridge."):
            return None
        relative = prefix + fullname.replace(".", "/")
        for name, package in ((relative + "/__init__.py", True), (relative + ".py", False)):
            row = git("ls-tree", "-z", revision, "--", name)
            if (row.startswith((b"100644 blob ", b"100755 blob "))
                    and row.endswith(b"\t" + name.encode() + b"\0")):
                filename = str(root / name)
                return importlib.util.spec_from_file_location(fullname, filename,
                    loader=Loader(fullname, filename), submodule_search_locations=[] if package else None)
        raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, Finder())
runpy.run_module(module, run_name="__main__")
"""


def local_source_command(root, revision, module, python):
    return [str(python), "-I", "-B", "-c", LOCAL_SOURCE, str(root), revision, module]


def bridge_local(root, instance, *args, run=probe, python=None, page=None):
    if page is not None and (not python or args != ("jobs", "--snapshot", "--page")):
        raise ValueError("Invalid monitor request")
    status = args == ("status",)
    local_only = ("--local-only",) if status else ()
    native = bridge_observer(root) if python is None or page is not None else None
    local_observation = status or args[:1] == ("update-status",)
    withdrawal = args in (("disconnect",), ("service", "stop"))
    # A readable receipt does not prove that the installed wheel can import.
    # Prefer the verified host-side withdrawal from the outset, rather than
    # risk repeating a possibly successful stop after an ambiguous reply.
    revision = reviewed_local_admin(root, run=run)
    current_monitor = (page is not None and native and native[0] == python and native[1]["sha"] == revision)
    if current_monitor or (python is None and native and os.access(native[0], os.X_OK)
                           and not ((local_observation or withdrawal) and revision)):
        command = [str(native[0]), "-I", "-B", "-m", "project_os_bridge.admin"]
    else:
        if python is not None and bridge_runtime(root) != python:
            return 1, {"state": "deferred", "reason": "distribution_unverified"}
        if not revision:
            return 1, {}
        command = local_source_command(root, revision, "project_os_bridge.admin", python or sys.executable)
    options = {}
    timeout = 60 if python and args[0] not in ("start-service", "recover-reconnect", "pause", "control-tunnel") else 10 if status else None
    if page is not None:
        # Project paths are private. Do not put the registry on the command line.
        options["input_text"] = json.dumps(page)
        timeout = 5
    rc, output = run([*command, "--root", str(instance), *local_only, *args], timeout=timeout, **options)
    try:
        result = json.loads(output)
        return rc, result if isinstance(result, dict) else {}
    except ValueError:
        return rc, {}


def bridge_local_diagnostics(root, instance, section, *, run=probe):
    revision = reviewed_local_admin(root, run=run)
    if not revision:
        return None
    rc, output = run([*local_source_command(root, revision, "project_os_bridge.diagnostics", sys.executable),
                      "--root", str(instance), "--local-only", "--section", section], timeout=15)
    try:
        result = json.loads(output)
        return result[0] if not rc and isinstance(result, list) and len(result) == 1 else None
    except ValueError:
        return None

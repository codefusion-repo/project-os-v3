"""Select one native credential store for one command."""
import argparse
import configparser
from contextlib import contextmanager
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid

# Commands run from the profile during setup and verification, away from
# project-local CLI configuration. Operational commands retain the caller's cwd.
ACCOUNTS = {
    "github": ("Git y GitHub", "GitHub CLI",
               ("auth", "login", "--hostname", "github.com", "--web", "--git-protocol", "https", "--insecure-storage"),
               ("api", "--hostname", "github.com", "user", "--jq", '"\\(.login) [\\(.id)]"')),
    "codex": ("Codex", "Codex", ("login",), ("login", "status")),
    "supabase": ("Supabase", "Supabase", ("login",), ("projects", "list", "--output", "json")),
    "vercel": ("Vercel", "Vercel", ("login",), ("whoami",)),
    "cloudflare": ("Cloudflare", "Cloudflare", (), ()),
    "netlify": ("Netlify", "Netlify", ("login",), ("api", "getCurrentUser")),
    "firebase": ("Firebase", "Firebase", ("login", "--no-localhost"), ("projects:list", "--non-interactive")),
    "infisical": ("Infisical", "Infisical", ("login", "--save-as", "account"), ("login", "status", "--json")),
    "resend": ("Resend", None, ("configure",), ("verify",)),
    "drive": ("Google Drive", None, ("configure",), ("verify", "--identity")),
    "aws": ("AWS CLI v2", "AWS CLI v2", ("configure", "sso", "--profile", "default"),
            ("sts", "get-caller-identity", "--output", "json")),
    "oci": ("OCI CLI", "OCI CLI", ("setup", "config"), ("os", "ns", "get")),
    "gcloud": ("Google Cloud CLI", "Google Cloud CLI", ("auth", "login"),
               ("auth", "list", "--filter=status:ACTIVE", "--format=value(account)")),
}
ID = re.compile(r"[0-9a-f]{32}\Z")
GENERATION_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}\Z")
BRIDGE_MODULES = {"drive": ("drive_setup", "drive_delivery"), "resend": ("resend", "resend")}
CLOUD_DOCS = {
    "aws": "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html",
    "oci": "https://docs.oracle.com/en-us/iaas/Content/generative-ai/setup-oci-api-auth.htm",
    "gcloud": "https://docs.cloud.google.com/sdk/docs/downloads-versioned-archives",
}
INSTALL_MARKER = ".project-os-installing"
GCLOUD_ARCHIVE = {
    "x86_64": ("x86_64", "c6fdba4cb1551b0da7c1d744eb0dfaf68b59861238d6a6b5ef6bad1ba596b567"),
    "aarch64": ("arm", "af2086c0b506282003f2392d9387d909201d0f64854900f3143f843347528814"),
}


def process_env(key, home):
    # Pass terminal basics and the selected provider’s native configuration.
    env = {name: value for name, value in os.environ.items()
           if name in {"PATH", "TERM", "LANG", "DISPLAY", "WAYLAND_DISPLAY", "WSL_DISTRO_NAME",
                       "WSL_INTEROP", "XDG_RUNTIME_DIR", "TZ", "LC_ALL", "LC_CTYPE"}}
    env.update(DO_NOT_TRACK="1", HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_CACHE_HOME=str(home / ".cache"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"))
    env.update({
        "github": {"GH_CONFIG_DIR": str(home / ".config/gh"), "GH_HOST": "github.com",
                   "GH_NO_UPDATE_NOTIFIER": "1", "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1"},
        "codex": {"CODEX_HOME": str(home / ".codex"), "HOME": str(Path.home()),
                  **{name: str(Path.home() / suffix) for name, suffix in (
                      ("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
                      ("XDG_CACHE_HOME", ".cache"), ("XDG_STATE_HOME", ".local/state"))}},
        "vercel": {"VERCEL_TOKEN_STORAGE": "file"},
        "netlify": {"NETLIFY_USE_LEGACY_AUTH_STORAGE": "1"},
        "infisical": {"INFISICAL_DISABLE_TELEMETRY": "1", "INFISICAL_PROFILE": "account"},
        "supabase": {"SUPABASE_NO_KEY_RING": "1", "SUPABASE_HOME": str(home / ".supabase"),
                     "SUPABASE_TELEMETRY_DISABLED": "1"},
        "aws": {"AWS_CONFIG_FILE": str(home / ".aws/config"),
                "AWS_SHARED_CREDENTIALS_FILE": str(home / ".aws/credentials"),
                "AWS_PROFILE": "default", "AWS_EC2_METADATA_DISABLED": "true", "AWS_PAGER": ""},
        "oci": {"OCI_CLI_CONFIG_FILE": str(home / ".oci/config"), "OCI_CLI_PROFILE": "DEFAULT"},
        "gcloud": {"CLOUDSDK_CONFIG": str(home / ".config/gcloud"),
                   "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true",
                   "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
                   "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true"},
    }.get(key, {}))
    return env


RESEND_VERIFICATION = {
    "query_allowed": "Consulta administrativa permitida. Envío y entrega no verificados.",
    "query_restricted": "Clave reconocida con consulta restringida. Envío y entrega no verificados.",
    "credentials_rejected": "Resend rechazó las credenciales.",
    "unconfirmed": "Acceso de Resend sin confirmar.",
}


DRIVE_DIAGNOSTICS = {
    "drive_profile_setup_unsupported": "El runtime de Bridge disponible no admite conectar o reconectar perfiles Drive.",
    "drive_profile_verify_unsupported": "El runtime de Bridge disponible no admite verificar la identidad de perfiles Drive.",
    "drive_profile_notice_unsupported": "El runtime de Bridge disponible no admite avisos de entrega desde perfiles Drive.",
}


CLOUDFLARE_TOKEN_FILE = ".cloudflare-api-token"
CLOUDFLARE_VERIFICATION = {
    "cloudflare_token_required": "Falta el API token de Cloudflare. Usa Reconectar con un API token en Integraciones.",
    "cloudflare_expired": "El API token de Cloudflare expiró. Usa Reconectar.",
    "cloudflare_rejected": "Cloudflare rechazó el API token o lo devolvió deshabilitado. Usa Reconectar.",
    "cloudflare_restricted": "Cloudflare restringió la consulta. Comprueba el ámbito y los permisos del token.",
    "cloudflare_identity_restricted": "API token activo. La consulta de identidad está restringida.",
    "cloudflare_unconfirmed": "Cloudflare sin confirmar. Comprueba la conexión y vuelve a verificar.",
}


def valid_cloudflare_token(token):
    return (isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", token)
            and not token.startswith(("cfoat_", "cfort_")))


def read_cloudflare_token(home, method):
    if method != "api-token":
        return None, None
    try:
        fd = os.open(home / CLOUDFLARE_TOKEN_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
                return None, None
            data = json.loads(stream.read(4096))
        token, account = data["token"], data["account"]
        if valid_cloudflare_token(token) and (account is None or ID.fullmatch(account)):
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
            data = json.loads(response.read(65536))
        if data.get("success") is True and isinstance(data.get("result"), dict):
            return data["result"], None
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 401:
            return None, "cloudflare_rejected"
        if code == 403:
            return None, "cloudflare_restricted"
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        pass
    return None, "cloudflare_unconfirmed"


def verify_cloudflare(home, method):
    token, account = read_cloudflare_token(home, method)
    if not token:
        return False, None, "cloudflare_token_required"
    endpoint = f"/accounts/{account}/tokens/verify" if account else "/user/tokens/verify"
    result, diagnostic = cloudflare_api(endpoint, token)
    if diagnostic:
        return False, None, diagnostic
    status = result.get("status")
    if status == "expired":
        return False, None, "cloudflare_expired"
    if status == "disabled":
        return False, None, "cloudflare_rejected"
    if status != "active":
        return False, None, "cloudflare_unconfirmed"
    if account:
        # The official endpoint confirms the account scope. Its result.id is the token ID.
        return True, account, None
    holder, diagnostic = cloudflare_api("/user", token)
    if diagnostic == "cloudflare_restricted":
        return True, None, "cloudflare_identity_restricted"
    if diagnostic:
        return False, None, diagnostic
    identity = safe_identity(holder.get("email")) or safe_identity(holder.get("id"))
    return True, identity if identity and token not in identity else None, None


def wrangler_profile_command(args):
    # Inspect only the command path and Wrangler's credential-related global flags.
    # Publication has a separate contract; other commands with project execution
    # stay outside token dispatch.
    flags = {"--cwd", "--config", "-c", "--env", "-e"}
    blocked = {"--profile", "--no-profile", "--env-file", "--envFile", "--no-env-file", "--no-envFile",
               "--install-skills", "--installSkills"}
    if any(arg.partition("=")[0] in blocked for arg in args):
        raise ValueError("WRANGLER_PROFILE_OVERRIDE")
    if args in ([], ["--help"], ["-h"], ["--version"], ["-v"]):
        return False
    words = iter(args)
    path = []
    for arg in words:
        flag, equals, _ = arg.partition("=")
        if flag in flags:
            if not equals:
                next(words, None)
        elif arg.startswith("-"):
            break
        else:
            path.append(arg)
            if len(path) == 2:
                break
    if path[:1] == ["rollback"] or tuple(path) in {
            ("versions", "list"), ("versions", "view"), ("versions", "deploy"),
            ("deployments", "list"), ("deployments", "status")}:
        return True
    raise ValueError("WRANGLER_PROFILE_COMMAND")


def wrangler_publication_args(args):
    """Accept only the native command paths and unambiguous long options."""
    size = 1 if args[:1] == ["deploy"] else 2
    options = {}
    values = {"--config", "--env", "--outfile", "--outdir", "--message", "--tag"}
    pending = iter(args[size:])
    for arg in pending:
        flag, equals, value = arg.partition("=")
        if flag in options:
            raise ValueError("WRANGLER_PUBLICATION_ARGS")
        if flag in values:
            if not equals:
                value = next(pending, "")
            if not value or (not equals and value.startswith("-")):
                raise ValueError("WRANGLER_PUBLICATION_ARGS")
            options[flag] = value
        elif flag in {"--dry-run", "--no-bundle"} and not equals:
            options[flag] = None
        else:
            raise ValueError("WRANGLER_PUBLICATION_ARGS")
    if "--config" not in options or "--no-bundle" not in options:
        raise ValueError("WRANGLER_PUBLICATION_ARGS")
    path = Path(options["--config"]).absolute()
    options["--config"] = str(path)
    if size == 1:
        options["--no-autoconfig"] = None
    return [*args[:size], *(flag if value is None else f"{flag}={value}"
                           for flag, value in options.items())], path


def read_wrangler_publication(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("WRANGLER_PUBLICATION_CONFIG")
        return stream.read()


def validate_wrangler_publication(path):
    def invalid(*_):
        raise ValueError("WRANGLER_PUBLICATION_CONFIG")

    def object_pairs(pairs):
        data = dict(pairs)
        # jsonc-parser builds JS objects via property assignment.
        if len(pairs) != len(data) or "__proto__" in data:
            invalid()
        return data

    if path.suffix != ".json":
        invalid()
    try:
        content = read_wrangler_publication(path)
        config = json.loads(content.decode("utf-8"), object_pairs_hook=object_pairs,
                            parse_constant=invalid)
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
    return content


def netlify_has_session(home):
    # Netlify 27.23.0 dev-utils fills missing top-level config keys from
    # ~/.netlify/config.json, then selects users.<userId>.auth.token.
    def read(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise ValueError("Expected a Netlify config object")
        return data

    try:
        legacy = read(home / ".netlify/config.json")
    except (OSError, ValueError):
        legacy = {}
    try:
        config = {**legacy, **read(home / ".config/netlify/config.json")}
        user = config["userId"]
        if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", user):
            return False
        token = config["users"][user]["auth"]["token"]
        return isinstance(token, str) and bool(token)
    except (OSError, ValueError, TypeError, KeyError):
        return False


def vercel_has_session(home):
    # Vercel's Linux lookup picks the first directory (excluding symlinks).
    # process_env supplies XDG_DATA_HOME and omits XDG_DATA_DIRS.
    directories = (home / ".local/share/com.vercel.cli", home / ".now", home / ".local/share/now")
    directory = directories[0]
    for candidate in directories:
        try:
            if stat.S_ISDIR(candidate.lstat().st_mode):
                directory = candidate
                break
        except OSError:
            continue
    try:
        auth = json.loads((directory / "auth.json").read_text(encoding="utf-8-sig"))
        return isinstance(auth, dict) and isinstance(auth.get("token"), str) and bool(auth["token"])
    except (OSError, ValueError):
        return False


def child(command, key, home, *, lock=None, setup=False, capture=False, extra=None, publication=None):
    env = process_env(key, home)
    pass_fds = () if lock is None else (lock,)
    if key in {"codex", "drive"} and not setup and not capture and os.environ.get("PROJECT_OS_JOB_EVIDENCE"):
        env["PROJECT_OS_JOB_EVIDENCE"] = os.environ["PROJECT_OS_JOB_EVIDENCE"]
        if key == "drive":
            # Drive reads service preferences while retaining its selected HOME.
            env["PROJECT_OS_NOTIFICATION_HOME"] = str(Path.home())
    if not setup and ((key == "netlify" and not netlify_has_session(home))
                      or (key == "vercel" and not vercel_has_session(home))):
        message = f"{key.upper()}_PROFILE_SESSION_REQUIRED: reconecta el perfil en Integraciones."
        if not capture:
            print(message, file=sys.stderr)
        return subprocess.CompletedProcess(command, 1, stdout="", stderr=message)
    if key == "github" and not setup:
        env["GH_PROMPT_DISABLED"] = "1"
    if key == "github" and command[0] == "git":
        # Keep Git's author, repo config and remotes. Reset all inherited helpers
        # before adding gh for the GitHub HTTPS credential context.
        env["HOME"] = str(Path.home())
        env.pop("XDG_CONFIG_HOME")
        for name in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                     "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE"):
            if name in os.environ:
                env[name] = os.environ[name]
        env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="/bin/false", GIT_ALLOW_PROTOCOL="https")
        command = ["git", "-c", "credential.helper=",
                   "-c", "credential.https://github.com.username=",
                   "-c", "credential.https://github.com.helper=!gh auth git-credential",
                   "-c", "http.extraHeader=", *command[1:]]
    if key == "cloudflare":
        if publication is None:
            help_result = subprocess.run([command[0], "--help"], cwd=home, env=env,
                                         capture_output=True, text=True, timeout=15, pass_fds=pass_fds)
            if help_result.returncode or not re.search(r"(?m)^\s*--env-file\s", help_result.stdout):
                raise ValueError("WRANGLER_ENV_FILE_REQUIRED")
        # An explicit empty file replaces the default dotenv files. Put the
        # array flag last so Wrangler's parser does not consume the command.
        end = command.index("--") if "--" in command else len(command)
        command = [*command[:end], "--env-file=/dev/null", *command[end:]]
    if extra:
        env = {**env, **extra}
    if publication is not None:
        # Keep the original location and bytes so Wrangler resolves paths normally.
        # Detect replacement during preparation, just before launching the CLI.
        path, validated = publication
        if read_wrangler_publication(path) != validated:
            raise ValueError("WRANGLER_PUBLICATION_CONFIG")
    return subprocess.run(command, cwd=home if setup or capture else None, env=env,
                          umask=0o077, check=False, capture_output=capture,
                          text=capture, stdin=subprocess.DEVNULL if capture else None,
                          timeout=45 if capture else None, pass_fds=pass_fds)


def install_cloud(key, providers, ui):
    """Optional user-local installation. The currently installed tool wins."""
    if platform.system() != "Linux" or os.getuid() == 0:
        return False
    target = providers.provider_directory() / key
    if not providers.owned_directory(target.parent, create=True, private=True):
        return False
    fd = os.open(target.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _install_cloud(key, providers, ui, target, fd)
    finally:
        os.close(fd)


def _install_cloud(key, providers, ui, target, lock):
    # AWS links and OCI shebangs can embed the final path. A private marker
    # written by this installer identifies only its unfinished destinations.
    marker = target / INSTALL_MARKER
    retry = False
    if os.path.lexists(target):
        if providers.owned_directory(target, private=True):
            try:
                info = marker.lstat()
                retry = (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                         and stat.S_IMODE(info.st_mode) == 0o600
                         and info.st_nlink == 1 and info.st_size == 0)
            except FileNotFoundError:
                pass
        if not retry:
            ui.show(ACCOUNTS[key][0], [
                "La ruta de instalación ya existe. Se conservó su contenido.",
                "Reutiliza la herramienta en PATH o revisa manualmente esa ruta antes de reintentar."])
            return False
    if not ui.confirm(("Reintentar " if retry else "Instalar ") + ACCOUNTS[key][0], [
            "Instalación opcional en el espacio del usuario, sin configurar cuentas.",
            CLOUD_DOCS[key]]):
        return None
    if key == "aws":
        ready = providers.prepare_aws_install(ui)
        if ready is not True:
            return ready
    owns_target = False
    try:
        if key != "gcloud":
            if retry:
                shutil.rmtree(target)
            target.mkdir(mode=0o700)
            owns_target = True
            marker.touch(mode=0o600, exist_ok=False)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".cloud-install-") as tmp:
            folder = Path(tmp)
            env = {**process_env("", Path.home()), "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
            # Keep the lock with the installer if the TUI dies while it runs.
            run_options = {"cwd": folder, "env": env, "check": True, "pass_fds": (lock,)}
            candidate = target
            if key == "aws":
                source = folder / "install.sh"
                download("https://awscli.amazonaws.com/v2/install.sh", source)
                # AWS verifies the signed CLI bundle with its embedded signing key.
                env.update(XDG_DATA_HOME=str(target), XDG_BIN_HOME=str(target / "bin"))
                command = ["bash", str(source)]
            elif key == "oci":
                subprocess.run([sys.executable, "-m", "venv", str(target)], **run_options)
                command = [str(target / "bin/python"), "-m", "pip", "install", "oci-cli==3.97.1"]
            else:
                arch, digest = GCLOUD_ARCHIVE[platform.machine()]
                source = folder / "gcloud.tar.gz"
                url = ("https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/"
                       f"google-cloud-cli-594.0.1-linux-{arch}.tar.gz")
                download(url, source)
                with source.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                        raise ValueError("CLOUD_ARCHIVE_DIGEST_MISMATCH")
                candidate = folder / "google-cloud-sdk"
                command = ["tar", "-xzf", str(source), "-C", str(folder)]
            subprocess.run(command, **run_options)
            tool = providers.NATIVE[ACCOUNTS[key][1]]["tool"]
            version = subprocess.run([str(candidate / "bin" / tool), "--version"],
                                     env=process_env(key, folder), check=True, capture_output=True, text=True,
                                     pass_fds=(lock,), timeout=45)
            if key == "aws" and not (version.stdout or version.stderr).startswith("aws-cli/2."):
                raise ValueError("AWS_CLI_V2_REQUIRED")
            if key == "gcloud":
                if os.path.lexists(target):
                    raise FileExistsError(target)
                candidate.rename(target)
            else:
                if key == "oci":
                    binaries = target / "cli-bin"
                    binaries.mkdir(mode=0o700)
                    (binaries / tool).symlink_to("../bin/oci")
                marker.unlink()
        return True
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, KeyboardInterrupt):
        if owns_target and providers.owned_directory(target, private=True):
            shutil.rmtree(target)
        raise


def download(url, dest):
    with urllib.request.urlopen(url, timeout=45) as source, dest.open("xb") as target:
        shutil.copyfileobj(source, target)


def configure_aws_keys(home, ui):
    # aws configure prompts for the secret with terminal echo. Write only the
    # native credentials INI using the TUI's masked field instead.
    access = ui.entry("AWS Access Key ID (vacío cancela)", secret=True)
    if not access or not re.fullmatch(r"[A-Z0-9]{16,128}", access):
        return False
    secret = ui.entry("AWS Secret Access Key (vacío cancela)", secret=True)
    if not secret or not re.fullmatch(r"[A-Za-z0-9/+=]{16,256}", secret):
        return False
    fields = {"aws_access_key_id": access, "aws_secret_access_key": secret}
    if access.startswith("ASIA"):
        token = ui.entry("AWS Session Token (vacío cancela)", secret=True)
        if not token or not re.fullmatch(r"[A-Za-z0-9/+=_-]{1,8192}", token):
            return False
        fields["aws_session_token"] = token
    directory = home / ".aws"
    directory.mkdir(mode=0o700)
    config = configparser.ConfigParser(interpolation=None)
    config["default"] = fields
    fd = os.open(directory / "credentials", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        config.write(stream)
    return True


def checked_id(value):
    if not ID.fullmatch(value):
        raise ValueError("PROFILE_ID_INVALID")
    return value


def safe_identity(value):
    if isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable():
        return value
    return None


def infisical_context(identity):
    if not isinstance(identity, dict):
        return None
    fields = tuple(safe_identity(identity.get(name)) for name in ("kind", "domain", "id", "organization"))
    suborganization = identity.get("subOrganization")
    if not all(fields) or (suborganization is not None and not safe_identity(suborganization)):
        return None
    return (*fields, suborganization)


def same_identity(key, expected, observed):
    if key == "infisical":
        context = infisical_context(expected)
        return context is not None and context == infisical_context(observed)
    return expected == observed


def show_identity(identity):
    context = infisical_context(identity)
    if context:
        _, domain, principal, organization, suborganization = context
        title = safe_identity(identity.get("display"))
        holder = f"{title} [{principal}]" if title and title != principal else principal
        return " · ".join(filter(None, (holder, domain, organization, suborganization)))
    return safe_identity(identity)


class Profiles:
    def __init__(self, providers, kit):
        self.providers = providers
        self.kit = kit
        self.root = Path.home() / ".config/project-os-v3/accounts"

    def directory(self, key, create=False):
        if key not in ACCOUNTS:
            raise ValueError("PROVIDER_UNKNOWN")
        path = self.root / key
        if not create and not os.path.lexists(path):
            return None
        if (any(os.path.lexists(parent / ".git") for parent in path.parents)
                or not self.providers.owned_directory(path, create=create, private=True)):
            raise PermissionError("PROFILE_DIRECTORY_UNSAFE")
        return path

    @contextmanager
    def directory_lock(self, path, operation):
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("PROFILE_DIRECTORY_UNSAFE")
            fcntl.flock(fd, operation)
            actual = path.lstat()
            if (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                raise PermissionError("PROFILE_DIRECTORY_CHANGED")
            # The direct CLI inherits the profile's open file description.
            # Closing our copy leaves the flock held until the last copy closes.
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def open(self, key, profile, *, edit=False, create=False):
        directory = self.directory(key, create=create)
        checked_id(profile)
        if directory is None:
            raise ValueError("PROFILE_UNKNOWN")
        path = directory / profile
        if create:
            path.mkdir(mode=0o700)
        with self.directory_lock(path, (fcntl.LOCK_EX if edit else fcntl.LOCK_SH) | fcntl.LOCK_NB) as fd:
            yield path, fd

    def read(self, path):
        fd = os.open(path / "current.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise PermissionError("PROFILE_METADATA_UNSAFE")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = json.loads(stream.read(4096))
        finally:
            os.close(fd)
        generation = path / checked_id(data["generation"])
        if not self.providers.owned_directory(generation, private=True):
            raise PermissionError("PROFILE_GENERATION_UNSAFE")
        identity = data.get("identity")
        if not infisical_context(identity):
            identity = safe_identity(identity)
        return generation, identity, data.get("method"), safe_identity(data.get("label"))

    def list(self, key, *, metadata=False):
        directory = self.directory(key)
        profiles = []
        if directory:
            for path in sorted(directory.iterdir()):
                if ID.fullmatch(path.name) and self.providers.owned_directory(path, private=True):
                    try:
                        _, identity, _, label = self.read(path)
                        display = (identity, label) if metadata else " · ".join(filter(None, (label, show_identity(identity))))
                        profiles.append((path.name, display))
                    except (OSError, ValueError, KeyError, TypeError):
                        # Listing observes a snapshot without locking other profiles.
                        # Actions reopen the selected directory under the appropriate lock.
                        if self.providers.owned_directory(path, private=True):
                            profiles.append((path.name, None))
        return profiles

    def command(self, key, args, *, admin=False):
        _, name, _, _ = ACCOUNTS[key]
        if name:
            return [self.providers.NATIVE[name]["tool"], *args]
        python = self.providers.bridge_runtime(self.kit)
        if not python:
            raise ValueError("REVIEWED_BRIDGE_RUNTIME_REQUIRED")
        module = BRIDGE_MODULES[key][0 if admin else 1]
        return [str(python), "-I", "-m", "project_os_bridge." + module, *args]

    def drive_setup_supports(self, command, *options):
        code, output = self.providers.probe([*command, "--help"])
        return not code and all(option in output.split() for option in options)

    def infisical_machine_env(self, home):
        values = self.providers.read_infisical_machine(home=home)
        if not values:
            raise ValueError("INFISICAL_MACHINE_UNCONFIGURED")
        domain, token = self.providers.infisical_access(values=values)
        return {"INFISICAL_DOMAIN": domain, "INFISICAL_TOKEN": token}

    def verify(self, key, home, method, *, lock, drive_command=None):
        if key == "cloudflare":
            return verify_cloudflare(home, method)
        machine = key == "infisical" and method == "machine"
        extra = self.infisical_machine_env(home) if machine else None
        args = ACCOUNTS[key][3]
        if key == "drive":
            if drive_command is None:
                drive_command = self.command(key, (), admin=True)
                if not self.drive_setup_supports(drive_command, "--identity"):
                    return False, None, "drive_profile_verify_unsupported"
            command = [*drive_command, *args]
        else:
            command = self.command(key, args, admin=True)
        result = child(command, key, home, lock=lock, capture=True, extra=extra)
        if key == "resend":
            try:
                state = json.loads(result.stdout).get("verification")
            except (ValueError, AttributeError):
                state = None
            if state in ("query_allowed", "query_restricted") and result.returncode == 0:
                return True, None, state
            return False, None, "credentials_rejected" if state == "credentials_rejected" else "unconfirmed"
        ok, identity = self.verified_identity(key, home, result, machine, lock=lock)
        return ok, identity, None

    def verified_identity(self, key, home, result, machine, *, lock):
        if result.returncode:
            return False, None
        output = result.stdout.strip()
        try:
            if key == "gcloud":
                refreshed = child(self.command(key, ("auth", "print-access-token")), key, home, lock=lock, capture=True)
                if refreshed.returncode or not refreshed.stdout.strip():
                    return False, None
            if key in {"github", "gcloud", "vercel"}:
                identity = safe_identity(output) if "\n" not in output else None
                return bool(identity), identity
            if key == "aws":
                identity = safe_identity(json.loads(output)["Arn"])
                return bool(identity), identity
            if key == "oci":
                config = configparser.ConfigParser(interpolation=None)
                config.read(home / ".oci/config")
                identity = safe_identity(config.defaults().get("user"))
                return bool(identity), identity
            if key == "netlify":
                info = json.loads(output)
                return bool(info.get("id")), safe_identity(info.get("email") or info.get("id"))
            if key == "infisical":
                sessions = json.loads(output)["sessions"]
                kind = "machine-identity" if machine else "user"
                if len(sessions) != 1:
                    return False, None
                session = sessions[0]
                if (session.get("principalType") != kind or session.get("status") != "authenticated"
                        or session.get("verification", {}).get("state") != "verified"):
                    return False, None
                holder = session.get("identity", {}) if machine else session
                identity = {"kind": kind, "domain": session.get("domain"),
                            "id": holder.get("id" if machine else "userId"),
                            "display": safe_identity(holder.get("name" if machine else "email")),
                            "organization": session.get("organization"),
                            "subOrganization": session.get("subOrganization")}
                return (True, identity) if infisical_context(identity) else (False, None)
            if key == "drive":
                data = json.loads(output)
                return True, safe_identity(data.get("identity"))
            if key == "firebase":
                account = child(self.command(key, ("login:list", "--json")), key, home, lock=lock, capture=True)
                if account.returncode == 0:
                    rows = json.loads(account.stdout).get("result", [])
                    if len(rows) == 1:
                        return True, safe_identity(rows[0].get("user", {}).get("email"))
                return False, None
        except (ValueError, KeyError, TypeError, AttributeError, configparser.Error):
            return False, None
        # Supabase, Codex and Resend checks do not attest a principal ID.
        return True, None

    def configure(self, key, ui, profile=None):
        if not sys.stdin.isatty() or os.getuid() == 0:
            return False
        drive_command = None
        if key == "drive":
            drive_command = self.command(key, (), admin=True)
            if not self.drive_setup_supports(drive_command, "--import-home", "--identity"):
                return "drive_profile_setup_unsupported"
        create = profile is None
        profile = uuid.uuid4().hex if create else profile
        with self.open(key, profile, edit=True, create=create) as (path, lock):
            previous, expected, previous_method, label = (None, None, None, None) if create else self.read(path)
            if key == "cloudflare" and not create and previous_method != "api-token":
                if not ui.confirm("Reconectar Cloudflare con API token", [
                        "Esta sesión de perfil usa un método anterior.",
                        "Se reemplazará únicamente si Cloudflare confirma la nueva credencial."]):
                    return None
            elif not create and expected is None:
                if not label or not ui.confirm("Reconectar " + label, [
                        "El proveedor no confirma el titular. Confirma que quieres reemplazar la sesión de este perfil.",
                        "Para guardar otra credencial por separado, usa Conectar una cuenta."]):
                    return None
            home = path / uuid.uuid4().hex
            method = None
            try:
                home.mkdir(mode=0o700)
                args = ACCOUNTS[key][2]
                if key == "cloudflare":
                    token = ui.entry("API token de Cloudflare (vacío cancela)", secret=True)
                    if not token:
                        return None
                    if not valid_cloudflare_token(token):
                        return "cloudflare_rejected"
                    account = ui.entry("ID de cuenta para token de cuenta (vacío para token de usuario)")
                    if account and not ID.fullmatch(account):
                        return False
                    method = "api-token"
                    fd = os.open(home / CLOUDFLARE_TOKEN_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    with os.fdopen(fd, "w") as stream:
                        json.dump({"token": token, "account": account or None}, stream)
                if key in {"aws", "infisical"}:
                    options = ([("sso", "IAM Identity Center"), ("keys", "Credenciales AWS existentes")]
                               if key == "aws" else [("user", "Usuario / SSO"), ("machine", "Machine Identity")])
                    method = ui.menu(ACCOUNTS[key][0], options + [("back", "Volver")])
                    if method in (None, "back"):
                        return None
                    if method == "keys" and not configure_aws_keys(home, ui):
                        return None
                    if method == "machine":
                        region = ui.menu("Instancia Infisical", [
                            ("https://app.infisical.com", "Cloud US"), ("https://eu.infisical.com", "Cloud EU"),
                            ("custom", "Instancia propia HTTPS"), ("back", "Volver")])
                        if region in (None, "back"):
                            return None
                        domain = self.providers.infisical_domain(ui.entry("URL HTTPS") if region == "custom" else region)
                        cid = ui.entry("Client ID (vacío cancela)", secret=True)
                        secret = ui.entry("Client Secret (vacío cancela)", secret=True)
                        if not cid or not secret:
                            return None
                        if not domain or not all(map(self.providers.infisical_credential, (cid, secret))):
                            return False
                        values = dict(zip(self.providers.INFISICAL_MACHINE_KEYS, (domain, cid, secret)))
                        self.providers.save_infisical_machine(values, home=home)
                if key == "drive":
                    directory = self.providers.drive_import_directory()
                    if not ui.guide("Cliente OAuth Desktop", ["Copia el JSON autorizado a " + str(directory)]):
                        return None
                    source = ui.menu("Cliente OAuth Desktop", [
                        (item, item.name) for item in self.providers.drive_import_candidates(directory)] +
                        [("back", "Volver")])
                    if source in (None, "back"):
                        return None
                    args = (*args, "--client-json", str(source), "--import-home", str(directory.parents[2]))
                if key == "infisical" and method == "user":
                    result = child(self.command(key, ("vault", "set", "file")), key, home, lock=lock, capture=True)
                    if result.returncode:
                        return False
                if key == "codex":
                    config = home / ".codex"
                    config.mkdir(mode=0o700)
                    fd = os.open(config / "config.toml", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    with os.fdopen(fd, "w") as stream:
                        stream.write('cli_auth_credentials_store = "file"\n')
                if key == "oci" and not ui.guide("Clave autorizada de OCI", [
                        "Conserva la ruta de configuración y el perfil DEFAULT que propone OCI.",
                        "Responde No a la generación de claves e indica la ruta absoluta de la clave privada existente.",
                        "La clave pública correspondiente debe estar autorizada para ese usuario en OCI."]):
                    return None
                if method not in {"machine", "keys", "api-token"}:
                    command = [*drive_command, *args] if drive_command else self.command(key, args, admin=True)
                    result = child(command, key, home, lock=lock, setup=True)
                    if result.returncode in (-2, 130):
                        return None
                    if result.returncode:
                        return False
                    if key == "oci" and not (home / ".oci/config").is_file():
                        return None
                ok, identity, diagnostic = self.verify(key, home, method, lock=lock, drive_command=drive_command)
                if not ok:
                    return diagnostic or False
                if not create and not same_identity(key, expected, identity) and not (
                        key == "cloudflare" and expected is None):
                    ui.show(ACCOUNTS[key][0], [
                        "La identidad cambió o quedó sin confirmar. Se conservó la sesión anterior.",
                        "Usa Conectar una cuenta para dar de alta otra credencial."])
                    return False
                # Cloudflare can move a previously unconfirmed profile into
                # a confirmed holder's scope during reconnection.
                needs_distinction = create or (key == "cloudflare" and (not label or identity != expected))
                # Compare and publish under the same provider guard. Login and
                # prompts stay outside it, including retries after a collision.
                while True:
                    if key == "cloudflare" and label and token in label:
                        return False
                    with self.directory_lock(path.parent, fcntl.LOCK_EX):
                        if not needs_distinction or self.distinct_label(key, profile, identity, label):
                            self.write(path, home, identity, method, label)
                            break
                    label = self.ask_label(ui, conflict=label is not None)
                    if label is None:
                        return None
                return diagnostic or True
            except (KeyboardInterrupt, OSError):
                # os.replace may have completed before the exception reached us.
                try:
                    active, *_ = self.read(path)
                except (OSError, ValueError, KeyError, TypeError):
                    active = None
                if active != home:
                    raise
                return diagnostic or True
            finally:
                if not self.clean_generations(path, home, previous):
                    try:
                        ui.show(ACCOUNTS[key][0], ["Quedan entradas de perfil pendientes de limpieza local."])
                    except (OSError, KeyboardInterrupt, EOFError):
                        pass

    def clean_generations(self, path, home, previous):
        # Under the exclusive profile lock, the pointer decides what to keep.
        # UUID4 directories directly inside this private profile are reserved
        # for generations. Do not traverse other entries (including symlinks).
        try:
            try:
                active, *_ = self.read(path)
            except FileNotFoundError:
                if previous is not None:
                    return False
                active = None
            if active not in (home, previous):
                return False
            candidates = (path.iterdir() if active is not None else (home,))
            clean = True
            for candidate in candidates:
                if candidate == active or candidate.name == "current.json":
                    continue
                if candidate != previous and not GENERATION_ID.fullmatch(candidate.name):
                    clean = False
                    continue
                try:
                    candidate.lstat()
                except FileNotFoundError:
                    continue
                if not self.providers.owned_directory(candidate, private=True):
                    clean = False
                    continue
                try:
                    shutil.rmtree(candidate)
                except OSError:
                    clean = False
            if active is None:
                path.rmdir()
            return clean
        except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
            # Keep uncertain data. Cleanup failure cannot undo publication.
            return False

    def write(self, path, home, identity, method, label):
        with tempfile.NamedTemporaryFile(mode="w", dir=path, delete=False) as stream:
            candidate = Path(stream.name)
            try:
                json.dump({"generation": home.name, "identity": identity, "method": method, "label": label}, stream)
                stream.flush()
                os.replace(candidate, path / "current.json")
            finally:
                candidate.unlink(missing_ok=True)

    def distinct_label(self, key, profile, identity, label):
        # Call with the provider guard held. Unconfirmed holders are shown by
        # label alone, so their labels must distinguish them within the provider.
        if label is None and identity is None:
            return False
        for other, metadata in self.list(key, metadata=True):
            if other == profile or metadata is None:
                continue
            other_identity, other_label = metadata
            same_holder = (other_identity is None if identity is None
                           else same_identity(key, identity, other_identity))
            if same_holder and (label is None or label == other_label):
                return False
        return True

    def ask_label(self, ui, *, conflict=False):
        prefix = "Etiqueta en uso para este titular. " if conflict else ""
        value = ui.entry(prefix + "Etiqueta local para distinguir la credencial (vacío cancela, usa un nombre sin secretos)")
        label = safe_identity(value.strip() if value else None)
        return label if label and len(label) <= 48 else None

    def rename(self, key, profile, ui):
        conflict = False
        while True:
            label = self.ask_label(ui, conflict=conflict)
            if label is None:
                return None
            with self.open(key, profile, edit=True) as (path, _):
                home, identity, method, previous_label = self.read(path)
                if key == "cloudflare":
                    token, _ = read_cloudflare_token(home, method)
                    if token and token in label:
                        return False
                if label == previous_label:
                    return True
                with self.directory_lock(path.parent, fcntl.LOCK_EX):
                    if self.distinct_label(key, profile, identity, label):
                        try:
                            self.write(path, home, identity, method, label)
                        except (KeyboardInterrupt, OSError):
                            if self.read(path) != (home, identity, method, label):
                                raise
                        return True
            conflict = True

    def disconnect(self, key, profile):
        with self.open(key, profile, edit=True) as (path, _):
            pointer = path / "current.json"
            try:
                # Invalidate dispatch before touching any generation. A missing
                # or malformed pointer must not prevent explicit local removal.
                try:
                    pointer.unlink(missing_ok=True)
                except IsADirectoryError:
                    shutil.rmtree(pointer)
                shutil.rmtree(path)
                return True
            except (KeyboardInterrupt, OSError) as exc:
                try:
                    path.lstat()
                except FileNotFoundError:
                    return True
                if isinstance(exc, KeyboardInterrupt):
                    try:
                        if not stat.S_ISDIR(pointer.lstat().st_mode):
                            return None
                    except FileNotFoundError:
                        pass
                return False

    def verification(self, key, home, expected, method, *, lock):
        ok, identity, diagnostic = self.verify(key, home, method, lock=lock)
        ok = ok and ((expected is None and key != "infisical") or same_identity(key, expected, identity))
        message = (RESEND_VERIFICATION | CLOUDFLARE_VERIFICATION | DRIVE_DIAGNOSTICS).get(diagnostic)
        if key == "cloudflare" and expected is not None and identity != expected and (
                diagnostic is None or diagnostic == "cloudflare_identity_restricted"):
            return False, "Identidad de Cloudflare distinta o sin confirmar."
        if message is None:
            message = ("Comprobación nativa correcta. Identidad sin confirmar." if identity is None
                       else "Perfil verificado.") if ok else "Verificación sin confirmar."
        return ok, message

    def check(self, key, profile):
        with self.open(key, profile) as (path, lock):
            home, expected, method, _ = self.read(path)
            return self.verification(key, home, expected, method, lock=lock)

    def invoke(self, key, profile, args):
        with self.open(key, profile) as (path, lock):
            home, expected, method, _ = self.read(path)
            if args == ["--verify"]:
                ok, message = self.verification(key, home, expected, method, lock=lock)
                print(message)
                return 0 if ok else 1

            # These native switches replace the selected store or credential.
            # The caller is responsible for the commands it runs as this WSL user.
            # Vercel parses combined short flags, such as -dt TOKEN.
            if key == "vercel" and any(re.match(r"-[^-=]*[tQ]", arg) or
                    arg.partition("=")[0] in {"--token", "--global-config", "--api"} for arg in args):
                raise ValueError("VERCEL_PROFILE_OVERRIDE")
            if key == "gcloud" and any(arg.partition("=")[0] in {
                    "--flags-file", "--account", "--configuration", "--access-token-file",
                    "--impersonate-service-account"} for arg in args):
                raise ValueError("GCLOUD_PROFILE_OVERRIDE")
            # These two native options override the selected credentials directly.
            if key == "oci" and any(arg.partition("=")[0] == "--config-file" for arg in args):
                raise ValueError("OCI_PROFILE_OVERRIDE")
            if key == "netlify" and any(arg.partition("=")[0] == "--auth" for arg in args):
                raise ValueError("NETLIFY_PROFILE_OVERRIDE")
            extra = None
            if key == "infisical" and method == "machine":
                extra = self.infisical_machine_env(home)
            elif key == "gcloud" and expected:
                extra = {"CLOUDSDK_CORE_ACCOUNT": expected}
            elif key == "cloudflare":
                publication = None
                if args[:1] == ["deploy"] or args[:2] == ["versions", "upload"]:
                    publish_args, config = wrangler_publication_args(args)
                    publication = config, validate_wrangler_publication(config)
                    command = self.command(key, publish_args)
                    env = process_env(key, home)
                    executable = shutil.which(command[0], path=env.get("PATH", os.defpath))
                    if executable is None:
                        raise ValueError("WRANGLER_PUBLICATION_VERSION")
                    command[0] = str(Path(executable).absolute())
                    probe = subprocess.run([command[0], "--version"], cwd=home, env=env,
                                           capture_output=True, text=True, timeout=15, pass_fds=(lock,))
                    if probe.returncode or probe.stdout.strip() != "4.171.0":
                        raise ValueError("WRANGLER_PUBLICATION_VERSION")
                    if read_wrangler_publication(config) != publication[1]:
                        raise ValueError("WRANGLER_PUBLICATION_CONFIG")
                token, _ = read_cloudflare_token(home, method)
                if not token:
                    print(CLOUDFLARE_VERIFICATION["cloudflare_token_required"], file=sys.stderr)
                    return 1
                if publication or wrangler_profile_command(args):
                    if any(token in arg for arg in args):
                        raise ValueError("WRANGLER_PROFILE_OVERRIDE")
                    extra = {"CLOUDFLARE_API_TOKEN": token, "WRANGLER_WRITE_LOGS": "false"}
                if publication:
                    if any(token in arg for arg in command) or token.encode() in publication[1]:
                        raise ValueError("WRANGLER_PROFILE_OVERRIDE")
                    return child(command, key, home, lock=lock, publication=publication, extra=extra).returncode
            command = args if key == "github" and args[:1] == ["git"] else self.command(key, args)
            if key == "drive" and drive_notice_requested(args):
                command = drive_notice_command(command)
            return child(command, key, home, lock=lock, extra=extra).returncode


def drive_notice_command(command):
    # Resolve the capability and call the imported module in one interpreter.
    # A concurrent wheel restore can choose either runtime but cannot swap it
    # between the check and main(). Keep the normal CLI argv for argparse.
    script = """
import sys

try:
    from project_os_bridge import drive_delivery
except ImportError:
    drive_delivery = None

if not hasattr(drive_delivery, "NOTIFICATION_HOME_ENV"):
    print(sys.argv[1], file=sys.stderr)
    sys.exit(1)
sys.argv = [drive_delivery.__file__, *sys.argv[2:]]
drive_delivery.main()
"""
    return [*command[:2], "-c", script, DRIVE_DIAGNOSTICS["drive_profile_notice_unsupported"], *command[4:]]


def drive_notice_requested(args):
    if args[:1] == ["notify-folder"]:
        return True
    if args[:1] not in (["deliver"], ["verify-existing"]):
        return False
    for arg in args[1:]:
        if arg == "--":
            break
        # argparse accepts unambiguous long-option abbreviations.
        if arg.startswith("--n") and "--notify".startswith(arg.partition("=")[0]):
            return True
    return False


def cli(providers, kit, argv):
    parser = argparse.ArgumentParser(prog="project-os-v3 accounts")
    commands = parser.add_subparsers(dest="action", required=True)
    listing = commands.add_parser("list")
    listing.add_argument("provider", choices=ACCOUNTS, nargs="?")
    run = commands.add_parser("run")
    run.add_argument("provider", choices=ACCOUNTS)
    run.add_argument("profile")
    run.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    profiles = Profiles(providers, kit)
    try:
        if args.action == "list":
            for key in [args.provider] if args.provider else ACCOUNTS:
                for profile, identity in profiles.list(key):
                    display = "Perfil incompleto" if identity is None else identity or "identidad no publicada por la CLI"
                    print(f"{key}\t{profile}\t{display}")
            return 0
        return profiles.invoke(args.provider, args.profile, args.command)
    except BlockingIOError:
        print("Perfil ocupado. Vuelve a intentar cuando termine la operación.", file=sys.stderr)
        return 1
    except (TimeoutError, subprocess.TimeoutExpired):
        print("La consulta nativa agotó el tiempo de espera.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        if str(exc) == "WRANGLER_ENV_FILE_REQUIRED":
            print("La CLI Wrangler en PATH es incompatible con perfiles. Usa una versión con --env-file.",
                  file=sys.stderr)
            return 1
        publication_errors = {
            "WRANGLER_PUBLICATION_ARGS": "Usa deploy o versions upload con --config=ARCHIVO.json y --no-bundle.",
            "WRANGLER_PUBLICATION_CONFIG": "Usa un JSON de publicación válido y sin builds, Containers, Pages ni Sites.",
            "WRANGLER_PUBLICATION_VERSION": "La publicación precompilada admite Wrangler 4.171.0.",
        }
        if str(exc) in publication_errors:
            print(publication_errors[str(exc)], file=sys.stderr)
            return 1
        if str(exc) in {"WRANGLER_PROFILE_COMMAND", "WRANGLER_PROFILE_OVERRIDE"}:
            print("Comando u opción no admitidos con el API token del perfil Cloudflare. "
                  "Usa --verify para verificar el perfil.", file=sys.stderr)
            return 1
        print("Perfil u operación no disponible. Comprueba el ID explícito, la sesión y el uso concurrente.", file=sys.stderr)
        return 1

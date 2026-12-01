"""Local operator setup and explicit capability opt-in; no provider credentials provisioned."""
import argparse
import getpass
import tempfile
import warnings
import json
import os
import sys
from pathlib import Path

from .workos_auth import validate_issuer, validate_resource, private_directory


def validate_subject(subject):
    import re
    if not isinstance(subject, str) or not re.fullmatch(r"user_[A-Za-z0-9]{1,128}", subject):
        raise ValueError("Explicit WorkOS subject required")
    return subject


def guided_value(label, validator, hint, *, hidden=False):
    while True:
        prompt = label + " (Ctrl+C cancela): "
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            value = (getpass.getpass(prompt) if hidden else input(prompt)).strip()
        try:
            return validator(value)
        except ValueError:
            print("Formato inválido. " + hint, file=sys.stderr)


def initialize(root, issuer, resource, subject):
    if os.getuid()==0:
        raise PermissionError("Run as an unprivileged service user")
    validate_issuer(issuer)
    validate_resource(resource)
    validate_subject(subject)
    if not root.is_absolute() or root.parent.resolve(strict=True)!=root.parent or root.name in ("",".",".."):
        raise ValueError("Canonical new directory required")
    # Refuse any Git checkout ancestor, including linked worktrees.
    for parent in (root.parent,*root.parent.parents):
        if os.path.lexists(parent/".git"):
            raise PermissionError("Configuration must be outside Git")
    root.mkdir(mode=0o700)
    private_directory(root)
    state=root/"state"
    state.mkdir(mode=0o700)
    fd=os.open(root/"oauth.json",os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f:
        json.dump({"issuer":issuer,"resource":resource,"subject":subject},f)
        f.flush()
        os.fsync(f.fileno())
    return state


def initialize_guided(root, issuer, resource, subject):
    """Stage only newly created files; never replace an existing instance."""
    from .lifecycle import exclusive_lifecycle
    if (not root.is_absolute() or root.parent.resolve(strict=True) != root.parent
            or root.name in ("", ".", "..")):
        raise ValueError("Canonical new directory required")
    with exclusive_lifecycle():
        if os.path.lexists(root):
            raise FileExistsError("Existing instance preserved")
        with tempfile.TemporaryDirectory(prefix=".project-os-init-", dir=root.parent) as folder:
            stage = Path(folder) / "instance"
            initialize(stage, issuer, resource, subject)
            if os.path.lexists(root):
                raise FileExistsError("Existing instance preserved")
            stage.rename(root)


def enable_remote_wsl(root, *, check=None):
    """Record only installation opt-in; preserve existing credentials and grants."""
    from .diagnostics import bounded_text
    from .github_operational import registry_entries
    from .lifecycle import exclusive_lifecycle, prepared_unit, snapshot
    from .maintenance import sync_dir
    from .maintenance_guard import require_no_installation
    from .methodology import CANONICAL, checkout, document, installed_receipt
    from .remote_wsl import MANIFEST, read_manifest, sha256
    from .wsl_enrollment_v1 import SOURCE_SHA256

    kernel = bounded_text(Path("/proc/sys/kernel/osrelease"), 4096).casefold()
    if os.getuid() == 0 or "microsoft" not in kernel or "wsl2" not in kernel:
        raise PermissionError("Dedicated WSL2 profile required")
    unit = prepared_unit(root)
    with exclusive_lifecycle():
        require_no_installation(Path(sys.executable))
        if check is not None:
            check()
        status = snapshot(unit)
        if not status["linked"] or status["pending_job"] or status["active"] not in {"active", "inactive"}:
            raise RuntimeError("Stable prepared service required")
        registry_entries(root / "service/runtime.json")
        kit = Path(sys.prefix).parents[1]
        checkout(kit, CANONICAL)
        installed = installed_receipt()["sha"]
        source = document(kit, CANONICAL, installed,
                          "local-bridge/src/project_os_bridge/wsl_enrollment_v1.py")
        if sha256(source["content"].encode("utf-8")) != SOURCE_SHA256:
            raise PermissionError("Installed enrollment handler mismatch")
        state = root / "state"
        private_directory(state)
        path = state / MANIFEST
        if os.path.lexists(path):
            read_manifest(path)
            return False
        data = {"enabled": True}
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        sync_dir(state)
        read_manifest(path)
        return True


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--prepare-service", action="store_true",
                         help="Prepare a new private HTTPS service for an existing instance")
    actions.add_argument("--github-repository", help="Resolve exact repository ID using the native GitHub session")
    actions.add_argument("--github-project", type=Path, help="Enroll the explicitly selected private project configuration")
    actions.add_argument("--github-revoke", help="Revoke one locally authorized repository")
    actions.add_argument("--remote-wsl-enable", action="store_true", help="Opt in to installation-level WSL administration")
    parser.add_argument("--guided", action="store_true", help="Guided local setup")
    parser.add_argument("--tunnel-client", type=Path, help="Verified executable selected by the installer")
    args=parser.parse_args()
    if args.tunnel_client is not None and not args.prepare_service:
        parser.error("--tunnel-client requires --prepare-service")
    os.umask(0o077)
    if args.remote_wsl_enable:
        try:
            if not sys.stdin.isatty():
                raise PermissionError("Local interactive operator required")
            if input("Enable installation-level WSL administration [yes/N]: ").strip().lower() != "yes":
                print("Cancelled; no configuration changed.")
                raise SystemExit(1)
            changed = enable_remote_wsl(args.root)
            print("REMOTE_WSL_OPT_IN_CREATED" if changed else "REMOTE_WSL_OPT_IN_PRESENT")
            print("Existing resource grants and credentials unchanged. Activate through the reviewed lifecycle when idle.")
            return
        except (OSError, ValueError, RuntimeError, EOFError, KeyboardInterrupt):
            print("REMOTE_WSL_SETUP_BLOCKED; existing configuration preserved.", file=sys.stderr)
            raise SystemExit(1)
    if args.github_repository is not None or args.github_project is not None or args.github_revoke is not None:
        from .project_enrollment import repository_identity, update_runtime
        try:
            if args.github_repository is not None:
                print(repository_identity(args.root, args.github_repository))
                return
            if not sys.stdin.isatty():
                raise PermissionError("Local interactive operator required")
            action = "authorize the selected read-only project" if args.github_project else "revoke the selected project"
            if input("Confirm " + action + " within the approved scope [yes/N]: ").strip().lower() != "yes":
                print("Cancelled; no grant changed.")
                raise SystemExit(1)
            changed, migrated = update_runtime(args.root, config=args.github_project, revoke=args.github_revoke)
            print("Project grant updated." if changed else "Project grant already matches.")
            if migrated:
                print("First multi-project profile prepared; start using the existing reviewed lifecycle and applicable gates.")
            print("No credential, service, or opt-in changed.")
            return
        except (OSError, ValueError, RuntimeError, EOFError, KeyboardInterrupt):
            print("PROJECT_SETUP_BLOCKED; check the existing unit, native GitHub session, binding and first-profile migration requirements.", file=sys.stderr)
            raise SystemExit(1)
    if args.prepare_service:
        from .service_setup import interactive_prepare
        interactive_prepare(args.root, tunnel=args.tunnel_client, guided=args.guided)
        return
    if args.guided:
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise PermissionError("Interactive local terminal required")
        issuer = guided_value("Dominio AuthKit (WorkOS Dashboard; https://ejemplo.authkit.app)",
                              validate_issuer, "Usa el dominio HTTPS exacto, sin barra final.")
        resource = guided_value("URL MCP del complemento (https://api.openai.com/v1/mcp/ID_DEL_TUNEL)",
                                validate_resource, "Copia la URL completa del túnel, sin barra final.")
        subject = guided_value("ID de usuario WorkOS (Users; user_..., entrada oculta)",
                               validate_subject, "Copia el ID del usuario, no el correo ni una API key.", hidden=True)
        initialize_guided(args.root, issuer, resource, subject)
    else:
        initialize(args.root,input("Exact AuthKit issuer: ").strip(),
                   input("Exact MCP resource: ").strip(),input("WorkOS subject: ").strip())
    print("Instancia privada guardada; acceso remoto todavía deshabilitado.")


if __name__=="__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("Configuración cancelada; se conservan los pasos guardados.", file=sys.stderr)
        raise SystemExit(2) from None
    except (OSError, ValueError, RuntimeError, Warning):
        print("Configuración bloqueada; verifica requisitos y conserva los archivos existentes.", file=sys.stderr)
        raise SystemExit(1) from None

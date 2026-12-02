"""Prepare the private OAuth identity and HTTPS service under the local operator."""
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


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--prepare-service", action="store_true",
                         help="Prepare a new private HTTPS service for an existing instance")
    parser.add_argument("--guided", action="store_true", help="Guided local setup")
    parser.add_argument("--tunnel-client", type=Path, help="Verified executable selected by the installer")
    args=parser.parse_args()
    if args.tunnel_client is not None and not args.prepare_service:
        parser.error("--tunnel-client requires --prepare-service")
    os.umask(0o077)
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

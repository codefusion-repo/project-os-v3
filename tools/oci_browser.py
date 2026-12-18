"""Run only in the OCI CLI virtual environment, never in the TUI process."""
import os
import signal
import socket
import sys


def enroll(cli, client, fingerprint, service_error, control):
    """Keep the short-lived browser signer here until local activation finishes."""
    upload = client.upload_api_key
    created = None

    def upload_once(identity, user, details):
        nonlocal created
        expected = fingerprint(details.key)
        try:
            result = upload(identity, user, details)
        except service_error as exc:
            if exc.status == 409 and exc.code == "ApiKeyLimitExceeded":
                # Never let bootstrap offer to revoke another key.
                raise SystemExit(79) from None
            raise
        if not expected or result.data.user_id != user or result.data.fingerprint != expected:
            raise SystemExit(81)
        created = identity, user, expected
        return result

    client.upload_api_key = upload_once
    try:
        try:
            cli()
        except SystemExit as exc:
            if exc.code != 0:
                raise
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        if not created:
            if isinstance(exc, SystemExit) and exc.code == 79:
                raise
            raise SystemExit(81) from None
        # An error writing the new key/config after upload precedes activation.
    else:
        if not created:
            raise SystemExit(1)
        # The parent owns cancellation during verification. Never infer a
        # failed publication from a broken channel after a possible commit.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            control.sendall(b"?")
            decision = control.recv(1)
        except OSError:
            raise SystemExit(81) from None
        if decision == b"+":
            return
        if decision != b"-":
            raise SystemExit(81)

    identity, user, key = created
    try:
        identity.delete_api_key(user, key)
    except (Exception, KeyboardInterrupt):
        raise SystemExit(81) from None
    raise SystemExit(80)


def main():
    mode = sys.argv[1]
    sys.argv = sys.argv[2:]
    import click
    try:
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
        from oci.exceptions import ServiceError
        from oci_cli.cli import cli
        from oci_cli import cli_setup, cli_setup_bootstrap as bootstrap
    except ImportError:
        sys.exit("No se pudo cargar OCI CLI. Revisa Consultar versiones.")

    # This isolated process adapts the native wizard. Fail before login if
    # the callbacks change. Never feed stdin or let the wizard revoke keys.
    client = getattr(getattr(bootstrap, "identity", None), "IdentityClient", None)
    if (mode not in ("n", "s") or sys.argv[:3] != ["oci", "setup", "bootstrap"]
            or not callable(getattr(client, "upload_api_key", None))
            or not callable(getattr(client, "delete_api_key", None))
            or not callable(getattr(cli_setup, "public_key_to_fingerprint", None))
            or not callable(getattr(getattr(bootstrap, "webbrowser", None), "open_new", None))
            or not callable(getattr(bootstrap, "prompt_for_passphrase", None))
            or bootstrap.prompt_for_passphrase is not getattr(cli_setup, "prompt_for_passphrase", None)):
        sys.exit("Versión incompatible de OCI CLI. Revisa Consultar versiones.")
    phrase = None
    if mode == "s":
        if not sys.stdin.isatty():
            sys.exit("Se requiere una terminal para proteger la clave.")

        def validate(value):
            # Native serialization uses ASCII and the INI reader strips whitespace.
            if not value.isascii() or not value.isprintable() or value != value.strip() or not 1 <= len(value) <= 1023:
                raise click.UsageError("Usa caracteres ASCII visibles y evita espacios al inicio o al final.")
            return value

        try:
            phrase = click.prompt("Frase de la nueva clave", hide_input=True, value_proc=validate,
                                  confirmation_prompt="Confirma la frase")
        except click.Abort:
            sys.exit("Registro cancelado.")

    def fingerprint(pem):
        return cli_setup.public_key_to_fingerprint(load_pem_public_key(pem.encode("ascii")))

    # Choose the native manual link once. An attempted WSL opener can echo
    # the entire URL again via gio even when webbrowser reports success.
    bootstrap.webbrowser.open_new = lambda url: False
    bootstrap.prompt_for_passphrase = lambda: phrase
    with socket.socket(fileno=int(os.environ["LUCHTAR_OCI_FD"])) as control:
        enroll(cli, client, fingerprint, ServiceError, control)


if __name__ == "__main__":
    main()

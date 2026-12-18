"""Run only in the OCI CLI virtual environment, never in the TUI process."""
import sys


def main():
    mode = sys.argv[1]
    sys.argv = sys.argv[2:]
    import click
    try:
        from oci.exceptions import ServiceError
        from oci_cli.cli import cli
        from oci_cli import cli_setup, cli_setup_bootstrap as bootstrap
    except ImportError:
        sys.exit("No se pudo cargar OCI CLI. Revisa Consultar versiones.")

    # This isolated process adapts the native wizard. Fail before login if
    # the callbacks change. Never feed stdin or let the wizard revoke keys.
    client = getattr(getattr(bootstrap, "identity", None), "IdentityClient", None)
    upload = getattr(client, "upload_api_key", None)
    if (mode not in ("n", "s") or sys.argv[:3] != ["oci", "setup", "bootstrap"]
            or not callable(upload)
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

    def upload_once(*args, **kwargs):
        try:
            return upload(*args, **kwargs)
        except ServiceError as exc:
            if exc.status == 409 and exc.code == "ApiKeyLimitExceeded":
                # Stop before bootstrap lists keys and asks which one to delete.
                raise SystemExit(79) from None
            raise

    client.upload_api_key = upload_once
    # Choose the native manual link once. An attempted WSL opener can echo
    # the entire URL again via gio even when webbrowser reports success.
    bootstrap.webbrowser.open_new = lambda url: False
    bootstrap.prompt_for_passphrase = lambda: phrase
    cli()


if __name__ == "__main__":
    main()

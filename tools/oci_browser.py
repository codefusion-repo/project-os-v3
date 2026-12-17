"""Run only in the OCI CLI virtual environment, never in the TUI process."""
import sys


def main():
    mode = sys.argv[1]
    sys.argv = sys.argv[2:]
    import click
    try:
        from oci_cli.cli import cli
        from oci_cli import cli_setup, cli_setup_bootstrap as bootstrap
    except ImportError:
        sys.exit("No se pudo cargar OCI CLI. Revisa Consultar versiones.")

    # bootstrap has no public switch for its N/A prompt. Fail before browser
    # login if the internal callback has changed. Never feed stdin.
    if (mode not in ("n", "s") or sys.argv[:3] != ["oci", "setup", "bootstrap"]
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
    bootstrap.prompt_for_passphrase = lambda: phrase
    cli()


if __name__ == "__main__":
    main()

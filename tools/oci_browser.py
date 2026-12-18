"""Run only in the OCI CLI virtual environment, never in the TUI process."""
import configparser
from contextlib import redirect_stderr, redirect_stdout, suppress
import errno
import os
from pathlib import Path
import signal
import socket
import sys


def failure_kind(exc, service_error):
    # Only fixed identifiers cross the process boundary. Never serialize the
    # exception, provider message, headers, URL, request ID or response body.
    if isinstance(exc, service_error):
        if exc.code == "NotAuthorizedOrNotFound":
            return b"hidden"
        return {400: b"400", 401: b"401", 403: b"403", 404: b"404", 409: b"409",
                429: b"429", 500: b"500", 502: b"502", 503: b"503", 504: b"504"}.get(exc.status, b"service")
    if isinstance(exc, KeyboardInterrupt) or type(exc).__name__ == "Abort":
        return b"cancel"
    if isinstance(exc, TimeoutError) or type(exc).__name__ in ("ConnectTimeout", "ReadTimeout", "Timeout"):
        return b"timeout"
    if isinstance(exc, PermissionError):
        return b"local_permission"
    if isinstance(exc, OSError):
        if exc.errno == errno.EADDRINUSE:
            return b"port"
        if exc.errno == errno.ENOSPC:
            return b"space"
        if isinstance(exc, (ConnectionError, socket.gaierror)) or type(exc).__name__ in (
                "ConnectionError", "RequestException", "SSLError", "ProxyError", "SSLCertVerificationError"):
            return b"network"
    return b"unknown"


def enroll(cli, client, fingerprint, service_error, control, validate_files):
    """Keep the short-lived browser signer here until local activation finishes."""
    regions = client.list_region_subscriptions
    upload = client.upload_api_key
    created = None
    stage = b"browser"
    cause = None

    def request(operation, method, *args, **kwargs):
        nonlocal stage, cause
        stage = operation
        try:
            return method(*args, **kwargs)
        except Exception as exc:
            # Stop before the CLI reformats SDK exceptions or offers to delete another key.
            if (operation == b"upload" and isinstance(exc, service_error)
                    and exc.status == 409 and exc.code == "ApiKeyLimitExceeded"):
                raise SystemExit(79) from None
            cause = failure_kind(exc, service_error)
            raise SystemExit(81) from None

    def list_regions(*args, **kwargs):
        nonlocal stage, cause
        result = request(b"regions", regions, *args, **kwargs)
        stage = b"home"
        if not any(region.is_home_region and region.region_name for region in result.data or ()):
            cause = b"no_home"
            raise SystemExit(81)
        return result

    def upload_once(identity, user, details):
        nonlocal created, stage, cause
        stage = b"prepare"
        expected = fingerprint(details.key)
        result = request(b"upload", upload, identity, user, details)
        stage = b"confirm"
        data = getattr(result, "data", None)
        if not expected or not getattr(data, "user_id", None) or not getattr(data, "fingerprint", None):
            cause = b"incomplete"
            raise SystemExit(81)
        if data.user_id != user or data.fingerprint != expected:
            cause = b"mismatch"
            raise SystemExit(81)
        created = identity, user, expected
        stage = b"persist"
        return result

    client.list_region_subscriptions = list_regions
    client.upload_api_key = upload_once
    diagnostic = b""
    try:
        try:
            cli()
        except SystemExit as exc:
            if exc.code != 0:
                raise
        if not created:
            raise SystemExit(1)
        stage = b"local"
        if not validate_files(created[1], created[2]):
            cause = b"key"
            raise SystemExit(81)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        if not created and isinstance(exc, SystemExit) and exc.code == 79:
            raise
        # Native bootstrap may turn a callback or write error into sys.exit(text).
        if isinstance(exc, SystemExit) and exc.__context__ is not None:
            exc = exc.__context__
        if stage == b"browser" and isinstance(exc, KeyError) and exc.args in (("sub",), ("tenant",)):
            cause = b"claims"
        diagnostic = stage + b":" + (cause or failure_kind(exc, service_error))
    else:
        # The parent owns cancellation during publication. Never infer a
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

    code = 81
    if created:
        identity, user, key = created
        try:
            identity.delete_api_key(user, key)
            code = 80
        except (Exception, KeyboardInterrupt) as exc:
            diagnostic += b"/" + failure_kind(exc, service_error)
    if diagnostic:
        with suppress(OSError):
            control.sendall(diagnostic)
    raise SystemExit(code)


def main(control, terminal):
    def stop(cause):
        with suppress(OSError):
            control.sendall(b"start:" + cause)
        raise SystemExit(81)

    mode = sys.argv[1]
    sys.argv = sys.argv[2:]
    try:
        import click
        from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
        from oci.exceptions import ServiceError
        from oci_cli.cli import cli
        from oci_cli import cli_setup, cli_setup_bootstrap as bootstrap
    except ImportError:
        stop(b"import")

    # This isolated process adapts the native wizard. Fail before login if
    # the callbacks change. Never feed stdin or let the wizard revoke keys.
    client = getattr(getattr(bootstrap, "identity", None), "IdentityClient", None)
    if (mode not in ("n", "s") or sys.argv[:3] != ["oci", "setup", "bootstrap"]
            or not callable(getattr(cli_setup, "prompt_for_region", None))
            or not callable(getattr(client, "list_region_subscriptions", None))
            or not callable(getattr(client, "upload_api_key", None))
            or not callable(getattr(client, "delete_api_key", None))
            or not callable(getattr(cli_setup, "public_key_to_fingerprint", None))
            or not callable(getattr(getattr(bootstrap, "webbrowser", None), "open_new", None))
            or not callable(getattr(bootstrap, "prompt_for_passphrase", None))
            or bootstrap.prompt_for_passphrase is not getattr(cli_setup, "prompt_for_passphrase", None)):
        stop(b"version")
    phrase = None
    if mode == "s":
        if not sys.stdin.isatty():
            stop(b"tty")

        def validate(value):
            # Native serialization uses ASCII and the INI reader strips whitespace.
            if not value.isascii() or not value.isprintable() or value != value.strip() or not 1 <= len(value) <= 1023:
                raise click.UsageError("Usa caracteres ASCII visibles y evita espacios al inicio o al final.")
            return value

        try:
            with redirect_stdout(terminal):
                phrase = click.prompt("Frase de la nueva clave", hide_input=True, value_proc=validate,
                                      confirmation_prompt="Confirma la frase")
        except click.Abort:
            stop(b"cancel")

    def fingerprint(pem):
        return cli_setup.public_key_to_fingerprint(load_pem_public_key(pem.encode("ascii")))

    def validate_files(user, expected):
        # Only the new key under the disposable HOME is eligible. Never follow a path from the INI.
        profile = os.environ["OCI_CLI_PROFILE"]
        config = configparser.ConfigParser(interpolation=None, default_section="")
        config.read(os.environ["OCI_CLI_CONFIG_FILE"])
        if (config.get(profile, "user", fallback=None) != user
                or config.get(profile, "fingerprint", fallback=None) != expected):
            return False
        key = Path.home() / ".oci/sessions" / profile / "oci_api_key.pem"
        with os.fdopen(os.open(key, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            pem = stream.read(65537)
        if len(pem) > 65536:
            return False
        try:
            private = load_pem_private_key(pem, password=phrase.encode("ascii") if phrase else None)
        except (TypeError, ValueError):
            return False
        return cli_setup.public_key_to_fingerprint(private.public_key()) == expected

    # Keep native output private, including callback errors and success messages
    # with paths and fingerprints. Only the prompts and the manual link need a TTY.
    prompt_region = cli_setup.prompt_for_region

    def interactive_region():
        with redirect_stdout(terminal):
            return prompt_region()

    def manual_login(url):
        # WSL openers can repeat the entire link on stderr. Skip the opener.
        print("Abre este enlace una sola vez para iniciar sesión en Oracle:", url,
              sep="\n", file=terminal, flush=True)
        return False

    cli_setup.prompt_for_region = interactive_region
    bootstrap.webbrowser.open_new = manual_login
    bootstrap.prompt_for_passphrase = lambda: phrase
    enroll(lambda: cli(standalone_mode=False), client, fingerprint, ServiceError, control, validate_files)


if __name__ == "__main__":
    terminal = sys.stdout
    with (socket.socket(fileno=int(os.environ["LUCHTAR_OCI_FD"])) as control,
          open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink)):
        main(control, terminal)

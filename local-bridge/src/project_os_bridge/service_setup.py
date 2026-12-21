"""Local-only preparation of a private supervised HTTPS instance."""
import ctypes
import getpass
import json
import os
import re
import shutil
import ssl
import sys
import tempfile
from contextlib import closing, contextmanager
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from ipaddress import ip_address

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

from .private_paths import SAFE_PATH, checked_path, private_directory, private_file
from .maintenance import private_bytes, save, sync_dir
from .maintenance_guard import TLS_RENEWAL
from .workos_auth import load_config

TLS_FILES = ("ca.pem", "server.pem", "server-key.pem")
TLS_LIMIT = 16 * 1024


def write_new(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def generate_tls(directory):
    """Create a one-leaf local CA; never persist its signing key."""
    private_directory(directory)
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Project OS local CA")])
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Project OS loopback")])

    def cert(subject, issuer, public_key):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                .public_key(public_key).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=90)))

    ca = (cert(ca_name, ca_name, ca_key.public_key())
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    leaf = (cert(name, ca_name, key.public_key())
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, None, None), critical=True)
            .sign(ca_key, hashes.SHA256()))
    for path, data in (("ca.pem", ca.public_bytes(serialization.Encoding.PEM)),
                       ("server.pem", leaf.public_bytes(serialization.Encoding.PEM)),
                       ("server-key.pem", key.private_bytes(serialization.Encoding.PEM,
                         serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))):
        write_new(directory / path, data)


def tls_status(directory):
    private_directory(directory)
    result = {"renewal_pending": os.path.lexists(directory / TLS_RENEWAL)}
    now = datetime.now(timezone.utc)
    for label, name in zip(("ca", "server"), TLS_FILES[:2]):
        cert = x509.load_pem_x509_certificate(private_bytes(directory / name, TLS_LIMIT))
        result[label] = {
            "expires_at": cert.not_valid_after_utc.isoformat(),
            "valid_now": cert.not_valid_before_utc <= now < cert.not_valid_after_utc,
        }
    return result


def validate_tls(directory):
    # Exercise the actual trust path, server key and loopback name without
    # binding a socket or using the network.
    ca, cert, key = (directory / name for name in TLS_FILES)
    authority, = x509.load_pem_x509_certificates(private_bytes(ca, TLS_LIMIT))
    leaf, = x509.load_pem_x509_certificates(private_bytes(cert, TLS_LIMIT))
    if private_file(key).st_size > TLS_LIMIT:
        raise ValueError("TLS key exceeds size limit")
    authority.verify_directly_issued_by(authority)
    leaf.verify_directly_issued_by(authority)
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cafile=str(ca))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(str(cert), str(key), password=lambda: "")
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    peers = [
        (client.wrap_bio(client_in, client_out, server_hostname="127.0.0.1"), client_out, server_in),
        (server.wrap_bio(server_in, server_out, server_side=True), server_out, client_in),
    ]
    for _ in range(8):
        complete = True
        for peer, outbound, inbound in peers:
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                complete = False
            inbound.write(outbound.read())
        if complete:
            return
    raise ssl.SSLError("Unconfirmed loopback TLS handshake")


def exchange_tls_candidate(stage, pending):
    # On Linux/WSL atomically exchange the complete directories. A rename via
    # an intermediate name would briefly remove the existing start fence.
    renameat2 = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if renameat2 is None:
        raise OSError("Atomic TLS candidate exchange unavailable")
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                          ctypes.c_char_p, ctypes.c_uint)
    at_fdcwd, rename_exchange = -100, 2
    if renameat2(at_fdcwd, os.fsencode(stage), at_fdcwd, os.fsencode(pending), rename_exchange):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), pending)


def renew_tls(directory):
    pending = directory / TLS_RENEWAL
    private_directory(directory)
    resuming = os.path.lexists(pending)
    expired = False
    if resuming:
        try:
            validate_tls(pending)
        except ssl.SSLCertVerificationError as exc:
            if exc.verify_code != 10:  # X509_V_ERR_CERT_HAS_EXPIRED
                raise
            expired = True
    else:
        for name in TLS_FILES:
            private_bytes(directory / name, TLS_LIMIT)
    if not resuming or expired:
        stage = Path(tempfile.mkdtemp(prefix=".tls-stage-", dir=directory))
        try:
            generate_tls(stage)
            validate_tls(stage)
            sync_dir(stage)
        except BaseException:
            shutil.rmtree(stage)
            raise
        if expired:
            exchange_tls_candidate(stage, pending)
        else:
            stage.rename(pending)
    # A visible guard may follow a rename whose sync failed. Confirm its
    # link on every attempt before touching active files or an exchanged set.
    sync_dir(directory)
    if expired:
        shutil.rmtree(stage)
    # The complete candidate stays intact until all replacements are durable.
    # A killed operator leaves this directory as a start fence and replay source.
    stage = Path(tempfile.mkdtemp(prefix=".tls-stage-", dir=directory))
    try:
        for name in TLS_FILES:
            write_new(stage / name, private_bytes(pending / name, TLS_LIMIT))
            (stage / name).replace(directory / name)
        validate_tls(directory)
        sync_dir(stage)
        sync_dir(directory)
    except BaseException:
        shutil.rmtree(stage)
        raise
    # Keep the retired candidate intact until its rename is durable. After
    # an interrupted sync, the guard may return under its original name.
    pending.replace(stage)
    sync_dir(directory)
    shutil.rmtree(stage)
    return tls_status(directory)


def render_unit(root, python):
    return f"""[Unit]
Description=Project OS Local Bridge
After=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=3

[Service]
Type=simple
ExecStart={python} -I -m project_os_bridge.supervised --root {root}
UMask=0077
KillMode=mixed
TimeoutStopSec=120
Restart=no
NoNewPrivileges=yes
TasksMax=1024

[Install]
WantedBy=default.target
"""


@contextmanager
def new_service_directory(root):
    service = root / "service"
    from .lifecycle import exclusive_lifecycle
    with exclusive_lifecycle():
        if os.path.lexists(service):
            raise FileExistsError("Existing service preparation preserved")
        with tempfile.TemporaryDirectory(prefix=".service-setup-", dir=root) as folder:
            stage = Path(folder) / "service"
            stage.mkdir(mode=0o700)
            yield stage
            if os.path.lexists(service):
                raise FileExistsError("Existing service preparation preserved")
            stage.rename(service)


def prepare_initial_jobs(state):
    """Resume only a recorded first creation, before publishing the unit."""
    from .core import Jobs, verify_jobs_schema
    import sqlite3

    marker = state / ".jobs-initializing"
    db, logs = state / "jobs.sqlite3", state / "logs"
    private_directory(state)
    if not any(os.path.lexists(path) for path in (marker, db, logs)):
        save(marker, {"format": 1})
    pending = os.path.lexists(marker)
    if pending:
        # A complete marker is published atomically. Recognize the previous
        # complete marker format only to resume an interrupted initial creation.
        if private_bytes(marker, 64) not in (b"initial jobs v1\n", b'{"format": 1}'):
            raise ValueError("Unverified initial jobs creation")
        sync_dir(state)
        if os.path.lexists(logs):
            private_directory(logs)
            if any(logs.iterdir()):
                raise RuntimeError("Historical job logs preserved")
        if os.path.lexists(db):
            private_file(db)
            # CREATE IF NOT EXISTS can resume a partial schema, never
            # initialize over data or an unrelated database.
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                tables = {row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if tables - {"jobs", "job_events", "artifacts", "sqlite_sequence"}:
                    raise RuntimeError("Unknown jobs database preserved")
                for table in tables & {"jobs", "job_events", "artifacts"}:
                    if conn.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone():
                        raise RuntimeError("Historical jobs preserved")
                verify_jobs_schema(conn, initializing=True)
        Jobs(state, verify_on_create=True)
        marker.unlink()
    else:
        if not os.path.lexists(db):
            raise RuntimeError("Historical jobs database unavailable")
        Jobs(state, read_only=True).verify_schema()
    # A retry after unlink succeeded but fsync failed must confirm durability.
    sync_dir(state)


def valid_runtime_key(key):
    return isinstance(key, str) and re.fullmatch(r"[!-~]{16,4096}", key)


def prepare_service(root, tunnel, runtime_key):
    if os.getuid() == 0:
        raise PermissionError("Unprivileged account required")
    checked_path(root)
    private_directory(root)
    if any(os.path.lexists(p / ".git") for p in (root, *root.parents)):
        raise PermissionError("Instance must be outside Git")
    verifier = load_config(root / "oauth.json", root / "state")
    checked_path(tunnel)
    info = tunnel.stat()
    if not tunnel.is_file() or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022 or not os.access(tunnel, os.X_OK):
        raise PermissionError("Trusted executable required")
    if not valid_runtime_key(runtime_key):
        raise ValueError("Invalid runtime key format")
    python = Path(sys.executable)
    if not SAFE_PATH.fullmatch(str(python)) or not python.is_absolute():
        raise ValueError("Unsupported Python path")
    if sys.prefix == sys.base_prefix:
        raise ValueError("Dedicated installed virtual environment required")
    service = root / "service"
    # Guided setup publishes the completed service as one directory; interruption
    # before publication leaves the saved OAuth instance available for retry.
    with new_service_directory(root) as target:
        prepare_initial_jobs(root / "state")
        generate_tls(target)
        runtime = {"tunnel": str(tunnel), "tunnel_id": verifier.resource.rsplit("/", 1)[-1]}
        write_new(target / "runtime.json", json.dumps(runtime).encode())
        write_new(target / "tunnel.yaml", b"{}\n")
        unit = render_unit(root, python)
        write_new(target / "runtime-key", runtime_key.encode("ascii"))
        write_new(target / "project-os-bridge.service", unit.encode())
    return service


def prompt_runtime_key(guided=True):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            key = getpass.getpass("Clave runtime de OpenAI del túnel (Read + Use, entrada oculta): " if guided else "Runtime API key (Read + Use only): ")
            if not guided or valid_runtime_key(key):
                return key
            print("Formato inválido. Usa la clave runtime del túnel; Ctrl+C cancela.", file=sys.stderr)


def interactive_prepare(root, *, tunnel=None, guided=False):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("Interactive local terminal required")
    if os.path.lexists(root / "service"):
        raise FileExistsError("Existing service preparation preserved")
    if tunnel is None:
        tunnel = Path(input("Verified tunnel-client executable (absolute path): ").strip())
    key = prompt_runtime_key(guided)
    prepare_service(root, tunnel, key)
    print("Servicio privado preparado; todavía no vinculado, iniciado ni autorizado." if guided else
          "Private service prepared; not linked, enabled, started or authorized.")

"""Owner-only TLS and audit maintenance for a stopped, quiescent Bridge."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid

from .lifecycle import exclusive_lifecycle, exclusive_lock, prepared_unit, snapshot
from .maintenance import DIGEST, TERMINAL, private_bytes, read_json, save, sync_dir
from .maintenance_guard import AUDIT_ARCHIVE, require_no_installation
from .private_paths import private_directory, private_file
from .security import AUDIT_NAMES, MAX_AUDIT_BYTES


@contextmanager
def quiescent(maintenance):
    root, state = maintenance.root, maintenance.state
    service = root / "service"
    unit = prepared_unit(root)
    private_directory(state)
    with (maintenance.locked(), exclusive_lifecycle(),
          exclusive_lock(service / "supervisor.lock"), exclusive_lock(state / "http-service.lock"),
          exclusive_lock(state / "worker.lock")):
        require_no_installation(Path(sys.executable))
        status = snapshot(unit)
        if status["active"] != "inactive" or status["pending_job"]:
            raise RuntimeError("Local service stop unconfirmed")
        record = maintenance.current()
        if record and record["state"] not in TERMINAL:
            raise RuntimeError("Maintenance already in progress")
        if os.path.lexists(state / "jobs.sqlite3"):
            maintenance.idle_jobs()
        yield


def audit_capacity(state):
    private_directory(state)
    sizes = {name: private_file(state / name).st_size if os.path.lexists(state / name) else 0
             for name in AUDIT_NAMES}
    return {"limit_bytes": MAX_AUDIT_BYTES, "used_bytes": sum(sizes.values()),
            "remaining_bytes": max(0, MAX_AUDIT_BYTES - sum(sizes.values())), "files": sizes}


def audit_status(maintenance):
    private_directory(maintenance.root)
    return {**audit_capacity(maintenance.state),
            "archive_pending": os.path.lexists(maintenance.store / AUDIT_ARCHIVE)}


def audit_digest(path):
    return hashlib.sha256(private_bytes(path, MAX_AUDIT_BYTES)).hexdigest()


def archive_audit(maintenance):
    state, store = maintenance.state, maintenance.store
    pending = store / AUDIT_ARCHIVE
    if not os.path.lexists(pending):
        files = {}
        for name in AUDIT_NAMES:
            path = state / name
            if os.path.lexists(path):
                files[name] = audit_digest(path)
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())
        if not files:
            return audit_status(maintenance)
        manifest = {"id": uuid.uuid4().hex, "sha256": files}
        with tempfile.TemporaryDirectory(prefix=".audit-stage-", dir=store) as folder:
            stage = Path(folder)
            save(stage / "manifest.json", manifest)
            stage.rename(pending)
            sync_dir(store)
    manifest = read_json(pending / "manifest.json")
    files = manifest["sha256"]
    ident = manifest["id"]
    if (not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident)
            or not isinstance(files, dict) or not files or set(files) - set(AUDIT_NAMES)
            or any(not isinstance(value, str) or not DIGEST.fullmatch(value) for value in files.values())):
        raise ValueError("Invalid audit archive manifest")
    archive = store / ("audit-" + ident)
    if os.path.lexists(archive):
        raise FileExistsError("Audit archive already exists")
    # Check all sources before changing any. During recovery, a file must
    # exist exactly once, either at its live path or in the pending archive.
    for name in AUDIT_NAMES:
        live, saved = state / name, pending / name
        copies = [path for path in (live, saved) if os.path.lexists(path)]
        if name in files:
            if len(copies) != 1 or audit_digest(copies[0]) != files[name]:
                raise OSError("Audit archive integrity unconfirmed")
        elif copies:
            raise OSError("Unexpected audit file")
    for name, digest in files.items():
        live, saved = state / name, pending / name
        if os.path.lexists(live):
            live.rename(saved)
        if audit_digest(saved) != digest:
            raise OSError("Audit archive integrity unconfirmed")
    sync_dir(pending)
    sync_dir(state)
    pending.rename(archive)
    sync_dir(store)
    return {**audit_status(maintenance), "archive": archive.name, "sha256": files}

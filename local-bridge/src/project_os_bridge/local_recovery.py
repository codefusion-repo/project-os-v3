"""Owner-only TLS and audit maintenance for a stopped, quiescent Bridge."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid

from .lifecycle import exclusive_lifecycle, exclusive_lock, prepared_unit, snapshot
from .maintenance import DIGEST, TERMINAL, private_bytes, save, sync_dir, unique
from .maintenance_guard import AUDIT_ARCHIVE, require_no_installation
from .private_paths import private_directory, private_file
from .security import AUDIT_NAME, MAX_AUDIT_BYTES
from .service_setup import write_new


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
    path = state / AUDIT_NAME
    size = private_file(path).st_size if os.path.lexists(path) else 0
    return {"limit_bytes": MAX_AUDIT_BYTES, "used_bytes": size,
            "remaining_bytes": max(0, MAX_AUDIT_BYTES - size), "files": {AUDIT_NAME: size}}


def audit_status(maintenance):
    private_directory(maintenance.root)
    capacity = audit_capacity(maintenance.state)
    pending = os.path.lexists(maintenance.store / AUDIT_ARCHIVE)
    if pending:
        capacity["remaining_bytes"] = 0
    return {**capacity, "archive_pending": pending}


def audit_digest(path):
    return hashlib.sha256(private_bytes(path, MAX_AUDIT_BYTES)).hexdigest()


def sync_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def archive_audit(maintenance):
    state, store = maintenance.state, maintenance.store
    pending = store / AUDIT_ARCHIVE
    manifest_name = "manifest.json"
    if not os.path.lexists(pending):
        if not os.path.lexists(state / AUDIT_NAME):
            return audit_status(maintenance)
        manifest = {"id": uuid.uuid4().hex, "sha256": {AUDIT_NAME: audit_digest(state / AUDIT_NAME)}}
        with tempfile.TemporaryDirectory(prefix=".audit-stage-", dir=store) as folder:
            stage = Path(folder)
            save(stage / manifest_name, manifest)
            stage.rename(pending)
    raw = private_bytes(pending / manifest_name, 16384)
    manifest = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(manifest, dict) or set(manifest) != {"id", "sha256"}:
        raise ValueError("Invalid audit archive manifest")
    files = manifest["sha256"]
    ident = manifest["id"]
    if (not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident)
            or not isinstance(files, dict) or set(files) != {AUDIT_NAME}
            or not isinstance(files[AUDIT_NAME], str) or not DIGEST.fullmatch(files[AUDIT_NAME])):
        raise ValueError("Invalid audit archive manifest")
    archive = store / ("audit-" + ident)
    published = os.path.lexists(archive)
    if published and private_bytes(archive / manifest_name, 16384) != raw:
        raise OSError("Audit archive manifest conflict")
    if {p.name for p in pending.iterdir()} != {manifest_name} or (
            published and {p.name for p in archive.iterdir()} - {manifest_name, AUDIT_NAME}):
        raise OSError("Unexpected audit archive entry")
    saved = archive / AUDIT_NAME
    copies = [path for path in (state / AUDIT_NAME, saved) if os.path.lexists(path)]
    if len(copies) != 1 or audit_digest(copies[0]) != files[AUDIT_NAME]:
        raise OSError("Audit archive integrity unconfirmed")
    source = copies[0]

    # The lock can create maintenance without persisting its link from service.
    # Confirm both the guard and the destination link before moving any log.
    sync_file(pending / manifest_name)
    sync_file(source)
    sync_dir(state)
    sync_dir(pending)
    sync_dir(store)
    sync_dir(store.parent)
    if not published:
        with tempfile.TemporaryDirectory(prefix=".audit-stage-", dir=store) as folder:
            stage = Path(folder)
            write_new(stage / manifest_name, raw)
            sync_dir(stage)
            stage.rename(archive)
    sync_file(archive / manifest_name)
    sync_dir(archive)
    sync_dir(store)

    if source != saved:
        source.rename(saved)
    if audit_digest(saved) != files[AUDIT_NAME]:
        raise OSError("Audit archive integrity unconfirmed")
    sync_dir(archive)
    sync_dir(pending)
    sync_dir(state)
    sync_dir(store)

    # Retire the whole guard atomically. If the unlink of its directory entry
    # is interrupted, a guard that reappears still has the complete manifest.
    retired = Path(tempfile.mkdtemp(prefix=".audit-stage-", dir=store))
    pending.rename(retired)
    # Keep the retired manifest intact until removal of the guard is durable.
    sync_dir(store)
    (retired / manifest_name).unlink()
    retired.rmdir()
    return {**audit_status(maintenance), "archive": archive.name, "sha256": files}

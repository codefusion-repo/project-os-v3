"""Owner-only TLS renewal and read-only audit status."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys

from .lifecycle import exclusive_lifecycle, exclusive_lock, prepared_unit, snapshot
from .maintenance import TERMINAL
from .maintenance_guard import require_no_installation
from .private_paths import private_directory, private_file
from .security import AUDIT_NAME, MAX_AUDIT_BYTES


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


def audit_status(maintenance):
    private_directory(maintenance.root)
    state = maintenance.state
    private_directory(state)
    path = state / AUDIT_NAME
    size = private_file(path).st_size if os.path.lexists(path) else 0
    return {"limit_bytes": MAX_AUDIT_BYTES, "used_bytes": size,
            "remaining_bytes": max(0, MAX_AUDIT_BYTES - size), "files": {AUDIT_NAME: size}}


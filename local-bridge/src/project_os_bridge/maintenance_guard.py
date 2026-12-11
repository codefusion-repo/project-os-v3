"""Reject activation of a runtime with unfinished local installation."""
import os
from pathlib import Path
import stat

TLS_RENEWAL = ".tls-renewal"
AUDIT_ARCHIVE = ".audit-archive"


def require_no_local_recovery(root: Path):
    if any(os.path.lexists(root / path) for path in
           (f"service/{TLS_RENEWAL}", f"service/maintenance/{AUDIT_ARCHIVE}")):
        raise RuntimeError("Unfinished local TLS or audit recovery")


def installation_pending(guard: Path):
    """Observe the journal, raising if the guard or its contents are inaccessible."""
    try:
        try:
            info = guard.lstat()
        except FileNotFoundError:
            return False
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or guard.resolve(strict=True) != guard):
            raise RuntimeError("Unsafe runtime installation guard")
    except OSError:
        raise RuntimeError("Unsafe runtime installation guard") from None
    try:
        (guard / "active.json").lstat()
    except FileNotFoundError:
        return False
    except OSError:
        raise RuntimeError("Unresolved runtime installation") from None
    return True


def require_no_installation(executable: Path):
    # Do not resolve the interpreter symlink: the stable venv path is the
    # identity used in the prepared unit.
    venv = executable.parent.parent
    if (venv.name == ".venv" and venv.parent.name == "local-bridge"
            and installation_pending(venv.parent / ".venv-install.guard")):
        raise RuntimeError("Unresolved runtime installation")

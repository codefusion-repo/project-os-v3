"""One dispatch lock and recovery record per app in the private Job directory."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class JobActions:
    """Rebinding or restarting the producer must not reset an uncertain send."""

    def __init__(self, target):
        scope = json.dumps([target.device, target.app])
        self.directory = Path(os.environ["PROJECT_OS_JOB_EVIDENCE"]) / ("qa-" + _digest(scope))
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if self.directory.is_symlink():
            raise ValueError("QA_INVALID_STATE")
        self.pending = self.directory / "pending"

    @contextmanager
    def exclusive(self, reconcile=False):
        # A fresh open file description also serializes threads in the same process.
        fd = os.open(self.directory, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("QA_BUSY") from None
            if self.pending.exists() != reconcile:
                raise RuntimeError("QA_RECONCILE_REQUIRED" if not reconcile else "QA_NOT_PENDING")
            yield
        finally:
            os.close(fd)

    def consume(self, key):
        if not isinstance(key, str) or not key:
            raise ValueError("QA_INVALID_KEY")
        try:
            (self.directory / _digest(key)).touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            raise ValueError("QA_ALREADY_CONSUMED") from None

    def begin(self):
        self.pending.touch(mode=0o600, exist_ok=False)

    def confirm(self):
        self.pending.unlink()

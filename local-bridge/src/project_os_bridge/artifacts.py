"""Owner-private, content-addressed bytes independent of Git and delivery."""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import uuid

from .core import ID, now
from .workos_auth import private_directory, private_file

MAX_FILE = 1024**3
MAX_STORE = 4 * MAX_FILE
MAX_INLINE = 48 * 1024
MAX_PER_JOB = 32
BLOCK = 1024 * 1024


def stamp(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


class Artifacts:
    def __init__(self, jobs):
        self.jobs = jobs
        self.root = jobs.root / "artifacts"
        self.root.mkdir(mode=0o700, exist_ok=True)
        private_directory(self.root)

    @contextmanager
    def locked(self):
        path = self.root / ".lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            private_file(path)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("ARTIFACT_STORE_BUSY") from None
            yield
        finally:
            os.close(fd)

    def register(self, actor, job_id, path, label, *, authorize=lambda: None):
        if not path or len(path) > 4096 or "\0" in path:
            raise ValueError("INVALID_ARTIFACT_PATH")
        if label is not None and (not label.strip() or len(label) > 80 or not label.isprintable()):
            raise ValueError("INVALID_LABEL")
        source = Path(path)
        with self.jobs.transaction(write=False) as conn:
            row = self.jobs.owned(conn, actor, job_id)
            cwd = row["cwd"]
        source = Path(cwd) / source
        if not source.name.isprintable() or len(source.name.encode()) > 255:
            raise ValueError("INVALID_ARTIFACT_NAME")
        with self.locked():
            authorize()
            total = sum(item.stat().st_size for item in self.root.iterdir() if item.is_file())
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as data:
                before = os.fstat(data.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid():
                    raise ValueError("ARTIFACT_REGULAR_OWNER_FILE_REQUIRED")
                if before.st_size > MAX_FILE or total + before.st_size > MAX_STORE:
                    raise ValueError("ARTIFACT_STORAGE_LIMIT")
                fd, temp_name = tempfile.mkstemp(dir=self.root, prefix=".staged-")
                staged = Path(temp_name)
                try:
                    sha, size = hashlib.sha256(), 0
                    with os.fdopen(fd, "wb") as copy:
                        while block := data.read(BLOCK):
                            authorize()
                            size += len(block)
                            if size > before.st_size:
                                raise ValueError("ARTIFACT_SOURCE_CHANGED")
                            sha.update(block)
                            copy.write(block)
                        if stamp(before) != stamp(os.fstat(data.fileno())) or size != before.st_size:
                            raise ValueError("ARTIFACT_SOURCE_CHANGED")
                        copy.flush()
                        os.fsync(copy.fileno())
                    digest = sha.hexdigest()
                    target = self.root / digest
                    with self.jobs.transaction() as conn:
                        authorize()
                        existing = conn.execute("""SELECT * FROM artifacts WHERE job_id=? AND
                                                   name=? AND sha256=? AND label IS ?""",
                                                (job_id, source.name, digest, label)).fetchone()
                        if existing:
                            ident = existing["id"]
                        else:
                            if conn.execute("SELECT count(*) FROM artifacts WHERE job_id=?", (job_id,)).fetchone()[0] >= MAX_PER_JOB:
                                raise ValueError("ARTIFACT_JOB_LIMIT")
                            ident = uuid.uuid4().hex
                            conn.execute("INSERT INTO artifacts VALUES (?,?,?,?,?,?,?)",
                                         (ident, job_id, source.name, label, size, digest, now()))
                        if os.path.lexists(target):
                            if private_file(target).st_size != size:
                                raise ValueError("ARTIFACT_INTEGRITY_ERROR")
                        else:
                            staged.rename(target)
                            dirfd = os.open(self.root, os.O_DIRECTORY)
                            try:
                                os.fsync(dirfd)
                            finally:
                                os.close(dirfd)
                finally:
                    staged.unlink(missing_ok=True)
        return self.get(actor, ident, authorize=authorize)

    def remove(self, actor, ident):
        if not ID.fullmatch(ident):
            raise ValueError("INVALID_ARTIFACT_ID")
        with self.locked():
            with self.jobs.transaction() as conn:
                row = conn.execute("""SELECT a.sha256 FROM artifacts a JOIN jobs j ON a.job_id=j.id
                                    WHERE a.id=? AND j.principal=?""", (ident, actor)).fetchone()
                if row is None:
                    raise ValueError("ARTIFACT_NOT_FOUND")
                sha = row["sha256"]
                conn.execute("DELETE FROM artifacts WHERE id=?", (ident,))
                shared = conn.execute("SELECT 1 FROM artifacts WHERE sha256=? LIMIT 1", (sha,)).fetchone()
            if shared is None:
                (self.root / sha).unlink(missing_ok=True)

    def remove_orphans(self):
        with self.locked():
            with self.jobs.transaction(write=False) as conn:
                known = {row[0] for row in conn.execute("SELECT DISTINCT sha256 FROM artifacts")}
            for path in self.root.iterdir():
                if path.name not in known and (path.name.startswith(".staged-") or
                        len(path.name) == 64 and all(char in "0123456789abcdef" for char in path.name)):
                    private_file(path)
                    path.unlink()

    def get(self, actor, ident, *, authorize=lambda: None):
        if not ID.fullmatch(ident):
            raise ValueError("INVALID_ARTIFACT_ID")
        with self.jobs.transaction(write=False) as conn:
            row = conn.execute("""SELECT a.* FROM artifacts a JOIN jobs j ON a.job_id=j.id
                               WHERE a.id=? AND j.principal=?""", (ident, actor)).fetchone()
            if row is None:
                raise ValueError("ARTIFACT_NOT_FOUND")
        target = self.root / row["sha256"]
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o077 or info.st_size != row["size"]):
                raise ValueError("ARTIFACT_INTEGRITY_ERROR")
            sha, inline = hashlib.sha256(), bytearray()
            while block := handle.read(BLOCK):
                authorize()
                sha.update(block)
                if row["size"] <= MAX_INLINE:
                    inline.extend(block)
            if sha.hexdigest() != row["sha256"] or stamp(info) != stamp(os.fstat(handle.fileno())):
                raise ValueError("ARTIFACT_INTEGRITY_ERROR")
        result = dict(row)
        result.update(artifact_id=result.pop("id"), verified=True, location=str(target),
                      recovery="wsl_private_file", inline_base64=None)
        if row["size"] <= MAX_INLINE:
            result.update(recovery="inline_base64_or_wsl_private_file",
                          inline_base64=base64.b64encode(inline).decode("ascii"))
        return result

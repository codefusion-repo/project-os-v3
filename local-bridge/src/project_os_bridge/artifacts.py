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
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as data:
                before = os.fstat(fd)
                if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid():
                    raise ValueError("ARTIFACT_REGULAR_OWNER_FILE_REQUIRED")
                if before.st_size > MAX_FILE:
                    raise ValueError("ARTIFACT_STORAGE_LIMIT")
                digest = self.read_source(data, before, authorize)
                size = before.st_size
                target = self.root / digest
                with self.jobs.transaction(write=False) as conn:
                    existing = conn.execute("""SELECT * FROM artifacts WHERE job_id=? AND
                                               name=? AND sha256=? AND label IS ?""",
                                            (job_id, source.name, digest, label)).fetchone()
                    if existing is not None:
                        return self.read_copy(existing, authorize=authorize)
                    if conn.execute("SELECT count(*) FROM artifacts WHERE job_id=?", (job_id,)).fetchone()[0] >= MAX_PER_JOB:
                        raise ValueError("ARTIFACT_JOB_LIMIT")
                record = {"id": uuid.uuid4().hex, "job_id": job_id, "name": source.name,
                          "label": label, "size": size, "sha256": digest, "created_at": now()}
                if os.path.lexists(target):
                    result = self.read_copy(record, authorize=authorize)
                    with self.jobs.transaction() as conn:
                        authorize()
                        conn.execute("INSERT INTO artifacts VALUES (?,?,?,?,?,?,?)", tuple(record.values()))
                    return result
                files = (item.lstat() for item in self.root.iterdir())
                used = sum(info.st_size for info in files if stat.S_ISREG(info.st_mode))
                if used + size > MAX_STORE:
                    raise ValueError("ARTIFACT_STORAGE_LIMIT")

                # Stage only bytes that need storing. Reverify the same open
                # source after rewind before publishing any new reference.
                fd, temp_name = tempfile.mkstemp(dir=self.root, prefix=".staged-")
                staged = Path(temp_name)
                try:
                    with os.fdopen(fd, "wb") as copy:
                        data.seek(0)
                        if self.read_source(data, before, authorize, copy) != digest:
                            raise ValueError("ARTIFACT_SOURCE_CHANGED")
                        copy.flush()
                        os.fsync(copy.fileno())
                    result = self.read_copy(record, authorize=authorize, path=staged)
                    with self.jobs.transaction() as conn:
                        authorize()
                        staged.rename(target)
                        dirfd = os.open(self.root, os.O_DIRECTORY)
                        try:
                            os.fsync(dirfd)
                        finally:
                            os.close(dirfd)
                        conn.execute("INSERT INTO artifacts VALUES (?,?,?,?,?,?,?)", tuple(record.values()))
                    return result
                finally:
                    staged.unlink(missing_ok=True)

    @staticmethod
    def read_source(data, before, authorize, copy=None):
        sha, size = hashlib.sha256(), 0
        while block := data.read(BLOCK):
            authorize()
            size += len(block)
            if size > before.st_size:
                raise ValueError("ARTIFACT_SOURCE_CHANGED")
            sha.update(block)
            if copy is not None:
                copy.write(block)
        if stamp(before) != stamp(os.fstat(data.fileno())) or size != before.st_size:
            raise ValueError("ARTIFACT_SOURCE_CHANGED")
        return sha.hexdigest()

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

    def get(self, actor, ident, *, cursor=None, limit=16384, authorize=lambda: None):
        if not ID.fullmatch(ident):
            raise ValueError("INVALID_ARTIFACT_ID")
        with self.jobs.transaction(write=False) as conn:
            row = conn.execute("""SELECT a.* FROM artifacts a JOIN jobs j ON a.job_id=j.id
                               WHERE a.id=? AND j.principal=?""", (ident, actor)).fetchone()
            if row is None:
                raise ValueError("ARTIFACT_NOT_FOUND")
        return self.read_copy(row, cursor=cursor, limit=limit, authorize=authorize)

    def read_copy(self, row, *, cursor=None, limit=16384, authorize, path=None):
        target = self.root / row["sha256"]
        fd = os.open(path if path is not None else target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        result = dict(row)
        result.update(artifact_id=result.pop("id"), location=str(target),
                      recovery="paged_base64_or_wsl_private_file", inline_base64=None)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o077 or info.st_size != row["size"]):
                raise ValueError("ARTIFACT_INTEGRITY_ERROR")
            authorize()
            if cursor is not None:
                if not 0 <= cursor <= info.st_size or not 1 <= limit <= 16384:
                    raise ValueError("INVALID_ARTIFACT_PAGE")
                handle.seek(cursor)
                page = handle.read(limit)
                end = cursor + len(page)
                result.update(verified=False, page={"cursor": cursor, "next_cursor": end,
                               "has_more": end < info.st_size,
                               "bytes_base64": base64.b64encode(page).decode("ascii")})
            else:
                sha, inline = hashlib.sha256(), bytearray()
                while block := handle.read(BLOCK):
                    authorize()
                    sha.update(block)
                    if info.st_size <= MAX_INLINE:
                        inline.extend(block)
                if sha.hexdigest() != row["sha256"]:
                    raise ValueError("ARTIFACT_INTEGRITY_ERROR")
                result["verified"] = True
                if info.st_size <= MAX_INLINE:
                    result["recovery"] = "inline_base64_or_wsl_private_file"
                    result["inline_base64"] = base64.b64encode(inline).decode("ascii")
            if stamp(info) != stamp(os.fstat(handle.fileno())):
                raise ValueError("ARTIFACT_INTEGRITY_ERROR")
        return result

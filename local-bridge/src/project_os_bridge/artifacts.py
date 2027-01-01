"""Owner-private, content-addressed bytes independent of Git and delivery."""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import pwd
import stat
import tempfile
import uuid

from .core import ID, now
from . import operators
from .private_paths import private_directory, private_file

MAX_INLINE = 48 * 1024
BLOCK = 1024 * 1024


def stamp(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def open_source(root, actor, cwd, source):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    record = operators.access(root, actor)
    if not record or not record["restricted"]:
        return os.open(source, flags), os.getuid()
    operators.check_project(root, record, cwd)
    try:
        parts = source.relative_to(cwd).parts
        uid = pwd.getpwnam(record["linux_user"]).pw_uid
    except (KeyError, ValueError):
        raise PermissionError("DENIED") from None
    if not parts or ".." in parts or any(p.startswith(".") for p in parts) or uid in (0, os.getuid()):
        raise PermissionError("DENIED")
    # A service-side read must not follow renamed ancestors, links or mount points.
    parent = os.open(cwd, flags | os.O_DIRECTORY)
    try:
        dev, ino = record["bindings"][cwd]
        info = os.fstat(parent)
        if (info.st_dev, info.st_ino) != (dev, ino):
            raise PermissionError("DENIED")
        for name in parts[:-1]:
            child = os.open(name, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
            if os.fstat(parent).st_dev != dev:
                raise PermissionError("DENIED")
        fd = os.open(parts[-1], flags, dir_fd=parent)
        info = os.fstat(fd)
        if info.st_dev != dev or info.st_nlink != 1:
            os.close(fd)
            raise PermissionError("DENIED")
        return fd, uid
    finally:
        os.close(parent)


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
            fd, uid = open_source(self.jobs.root.parent, actor, cwd, source)
            with os.fdopen(fd, "rb") as data:
                before = os.fstat(fd)
                if not stat.S_ISREG(before.st_mode) or before.st_uid != uid:
                    raise ValueError("ARTIFACT_REGULAR_OWNER_FILE_REQUIRED")
                sha = hashlib.sha256()
                self.read_source(data, before, authorize, sha.update)
                digest = sha.hexdigest()
                with self.jobs.transaction(write=False) as conn:
                    existing = conn.execute("""SELECT * FROM artifacts WHERE job_id=? AND
                                               name=? AND sha256=? AND label IS ?""",
                                            (job_id, source.name, digest, label)).fetchone()
                if existing is not None:
                    return self.read_copy(existing, authorize=authorize)
                record = {"id": uuid.uuid4().hex, "job_id": job_id, "name": source.name,
                          "label": label, "size": before.st_size, "sha256": digest, "created_at": now()}
                target = self.root / digest
                staged = None
                try:
                    # A repeat or alias must not need space for another copy.
                    if not os.path.lexists(target):
                        fd, temp_name = tempfile.mkstemp(dir=self.root, prefix=".staged-")
                        staged = Path(temp_name)
                        with os.fdopen(fd, "wb") as copy:
                            data.seek(0)
                            self.read_source(data, before, authorize, copy.write)
                            copy.flush()
                            os.fsync(copy.fileno())
                    result = self.read_copy(record, authorize=authorize, path=staged)
                    with self.jobs.transaction() as conn:
                        authorize()
                        if staged is not None:
                            staged.rename(target)
                        # Also sync a reused blob: an earlier registration may
                        # have renamed it before directory sync or commit failed.
                        dirfd = os.open(self.root, os.O_DIRECTORY)
                        try:
                            os.fsync(dirfd)
                        finally:
                            os.close(dirfd)
                        conn.execute("INSERT INTO artifacts VALUES (?,?,?,?,?,?,?)", tuple(record.values()))
                    return result
                finally:
                    # A published blob may already have a committed reference.
                    # Only explicit orphan cleanup may remove it after failure.
                    if staged is not None:
                        staged.unlink(missing_ok=True)

    @staticmethod
    def read_source(data, before, authorize, consume):
        size = 0
        while block := data.read(BLOCK):
            authorize()
            size += len(block)
            if size > before.st_size:
                raise ValueError("ARTIFACT_SOURCE_CHANGED")
            consume(block)
        if stamp(before) != stamp(os.fstat(data.fileno())) or size != before.st_size:
            raise ValueError("ARTIFACT_SOURCE_CHANGED")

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

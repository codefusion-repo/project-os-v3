"""Private SQLite queue with per-operator ownership and shared checkout reservations."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

if __package__:
    from . import job_tracking, methodology_store
    from .private_paths import private_directory, private_file
else:
    # The stopped-unit coordinator also checks the queue with host Python.
    from runpy import run_path
    private_paths = run_path(str(Path(__file__).with_name("private_paths.py")))
    private_directory = private_paths["private_directory"]
    private_file = private_paths["private_file"]

STATES = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED")
TERMINAL = frozenset(STATES[2:])
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
ID = re.compile(r"[0-9a-f]{32}")
LOG_LIMIT = 256 * 1024
LOG_TRUNCATED = 1
LOG_INCOMPLETE = 2
LOG_WITHHELD = 4
DB_TIMEOUT = 3
# The worker cannot abandon a live process at the first busy database.
# Let SQLite wait at the lock boundary, never rerun a transaction body.
WORKER_DB_TIMEOUT = 8
QUEUE_LIMIT = 32
SLOT_LIMIT = 7
# A target revision must declare the same on-disk contract for maintenance.
PRODUCTION_STATE_SCHEMA = 1
JOBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE, principal TEXT NOT NULL,
    request_key TEXT NOT NULL, input_digest TEXT NOT NULL,
    cwd TEXT NOT NULL, input TEXT, mode TEXT NOT NULL,
    stdin_bytes INTEGER NOT NULL, label TEXT,
    state TEXT NOT NULL, created_at TEXT NOT NULL,
    started_at TEXT, ended_at TEXT, last_observed_at TEXT,
    process TEXT, cleanup TEXT NOT NULL DEFAULT 'not_started',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    exit_code INTEGER, signal INTEGER, error TEXT,
    stdout_truncated INTEGER NOT NULL DEFAULT 0,
    stderr_truncated INTEGER NOT NULL DEFAULT 0,
    logs_removed INTEGER NOT NULL DEFAULT 0,
    UNIQUE(principal, request_key)
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, sequence);
CREATE TABLE IF NOT EXISTS job_events (
    job_id TEXT NOT NULL REFERENCES jobs(id),
    at TEXT NOT NULL, state TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events(job_id);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
    name TEXT NOT NULL, label TEXT, size INTEGER NOT NULL,
    sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(job_id, sha256, name, label)
);
"""


def database_busy(exc):
    return (isinstance(exc, sqlite3.OperationalError)
            and getattr(exc, "sqlite_errorcode", 0) & 0xff == sqlite3.SQLITE_BUSY)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def date(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("INVALID_DATE")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("INVALID_DATE")
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def terminal_input(command, cwd, stdin):
    if isinstance(command, str):
        if not command.strip():
            raise ValueError("EMPTY_SCRIPT")
        argv = ["/bin/sh", "-c", command]
        mode = "shell"
    else:
        argv = command
        mode = "argv"
        if not isinstance(argv, list) or not 1 <= len(argv) <= 128 or not argv[0]:
            raise ValueError("INVALID_ARGV")
    if any(not isinstance(arg, str) or "\0" in arg for arg in argv):
        raise ValueError("INVALID_ARGV")
    if len(json.dumps(argv, ensure_ascii=True)) > 32768:
        raise ValueError("COMMAND_LIMIT")
    if stdin is not None and len(stdin.encode("utf-8")) > 16384:
        raise ValueError("STDIN_LIMIT")
    if not isinstance(cwd, str) or not cwd.startswith("/") or len(cwd) > 4096 or "\0" in cwd:
        raise ValueError("ABSOLUTE_CWD_REQUIRED")
    return {"argv": argv, "mode": mode, "cwd": cwd, "stdin": stdin}


def checkout_scope(directory):
    # A linked worktree has its own .git file. Sibling subdirectories of
    # the same checkout must not run concurrently.
    return next((parent for parent in (directory, *directory.parents)
                 if os.path.lexists(parent / ".git")), directory)


def overlaps(directory, reserved):
    return (directory in reserved or any(parent in reserved for parent in directory.parents)
            or any(directory in other.parents for other in reserved))


def verify_jobs_schema(actual, *, initializing=False):
    def indexes(conn, table):
        return {row[1]: (row[2], row[3], row[4],
                        tuple(tuple(col) for col in conn.execute(
                            "SELECT * FROM pragma_index_xinfo(?)", (row[1],))))
                for row in conn.execute(f"PRAGMA index_list({table})")}

    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(JOBS_SCHEMA)
        for table in ("jobs", "job_events", "artifacts"):
            if initializing and not actual.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            for pragma in ("table_info", "foreign_key_list"):
                sql = f"PRAGMA {pragma}({table})"
                if [tuple(row) for row in actual.execute(sql)] != expected.execute(sql).fetchall():
                    raise ValueError("Incompatible jobs schema")
            found = indexes(actual, table)
            required = indexes(expected, table)
            if table == "jobs" and ({name for name, value in found.items() if value[0]} !=
                                    {name for name, value in required.items() if value[0]}):
                raise ValueError("Incompatible jobs indexes")
            if any(found.get(name) != value for name, value in required.items()
                   if name in found or not initializing or value[0]):
                raise ValueError("Incompatible jobs indexes")


def check_jobs_files(db, *, recovering=False):
    private_file(db)
    for suffix in ("-wal", "-shm", "-journal"):
        path = db.with_name(db.name + suffix)
        if os.path.lexists(path):
            if recovering and suffix == "-journal":
                private_file(path)
                return path
            raise RuntimeError("SQLite recovery or active connection possible")


def verify_jobs_integrity(conn):
    verify_jobs_schema(conn)
    if (conn.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok"
            or conn.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise RuntimeError("Jobs integrity unconfirmed")


def check_idle_jobs(state, *, check_schema=True):
    """The early admission check and stopped coordinator share the same fence."""
    db = state / "jobs.sqlite3"
    check_jobs_files(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        if check_schema:
            verify_jobs_integrity(conn)
        marks = ",".join("?" for _ in TERMINAL)
        if conn.execute(f"SELECT 1 FROM jobs WHERE state IS NULL OR state NOT IN ({marks}) "
                        "OR cleanup='unconfirmed' LIMIT 1", tuple(TERMINAL)).fetchone():
            raise RuntimeError("Pending or unknown job or unconfirmed cleanup")


class Jobs:
    def __init__(self, root: Path, *, read_only=False, create=True, verify_on_create=False):
        private_directory(root)
        self.root = root
        self.db = root / "jobs.sqlite3"
        self.logs = root / "logs"
        self.read_only = read_only
        self.notify = lambda: None
        self.claim_deferred = False
        self.visual_channels = {}
        if not read_only:
            if verify_on_create or (create and not os.path.lexists(self.db)):
                mode = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
                if not verify_on_create:
                    mode |= os.O_EXCL
                fd = os.open(self.db, mode, 0o600)
                os.close(fd)
                self.logs.mkdir(mode=0o700, exist_ok=True)
                with self.transaction() as conn:
                    # Begin inside the script so first creation is all-or-nothing.
                    conn.executescript("BEGIN IMMEDIATE;\n" + JOBS_SCHEMA)
                    if verify_on_create:
                        verify_jobs_schema(conn)
            else:
                self.verify_schema()
        private_file(self.db)
        private_directory(self.logs)

    def verify_schema(self):
        """Validate the persisted v1 contract without writing historical state."""
        with self.transaction(write=False) as conn:
            verify_jobs_schema(conn)

    def ensure_cleanup_index(self):
        # Optional for v1 and rollback. Only the service prepares it, never a reader.
        try:
            with self.transaction(timeout=0.25) as conn:
                conn.execute("CREATE INDEX IF NOT EXISTS jobs_unconfirmed ON jobs(cleanup) "
                             "WHERE cleanup='unconfirmed'")
        except sqlite3.OperationalError as exc:
            # A concurrent writer must not block startup. Retry on the next start.
            if not database_busy(exc):
                raise

    @contextmanager
    def transaction(self, *, write=True, timeout=DB_TIMEOUT):
        private_file(self.db)
        uri = self.db.as_uri() + ("?mode=ro" if not write else "?mode=rw")
        if self.read_only and write:
            raise PermissionError("READ_ONLY_JOBS")
        with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn

    @staticmethod
    def event(conn, ident, state):
        conn.execute("INSERT INTO job_events VALUES (?, ?, ?)", (ident, now(), state))

    @staticmethod
    def status(row):
        result = {key: row[key] for key in (
            "id", "cwd", "mode", "label", "state", "created_at", "started_at", "ended_at",
            "exit_code", "signal", "error", "cleanup", "last_observed_at")}
        result["job_id"] = result.pop("id")
        if "origin" in row.keys() and row["origin"]:
            result.update({key: row[key] for key in job_tracking.COLUMNS})
        result.update(type="terminal", terminal=row["state"] in TERMINAL, evidence_available=True,
                      cancellation_requested=bool(row["cancel_requested"]))
        if row["state"] == "INTERRUPTED":
            result["effects"] = "verification_required"
        start = row["started_at"]
        result["duration_seconds"] = ((datetime.fromisoformat(row["ended_at"] or now())
                                        - datetime.fromisoformat(start)).total_seconds() if start else None)
        return result

    def submit(self, actor, command, cwd, request_key, stdin=None, label=None, *, create_cwd=False,
               visual=None, android_qa=None, resolve_android=None, memory_binding=None, origin=None,
               initiator=None, authorize=lambda: None, tunnel_grant=None):
        from . import operators
        payload = terminal_input(command, cwd, stdin)
        if type(create_cwd) is not bool:
            raise ValueError("INVALID_CREATE_CWD")
        if create_cwd:
            payload["create_cwd"] = True
        if not KEY.fullmatch(request_key):
            raise ValueError("INVALID_REQUEST_KEY")
        if label is not None and (not label.strip() or len(label) > 80 or not label.isprintable()):
            raise ValueError("INVALID_LABEL")
        if visual is not None:
            payload["visual"] = visual
        if android_qa is not None:
            payload["android_qa"] = android_qa
        fingerprint = digest([payload, label])
        # Keep the original conversation grant on replay, outside the client input fingerprint.
        if memory_binding is not None:
            payload["memory_binding"] = memory_binding
        if tunnel_grant is not None:
            payload["tunnel_grant"] = tunnel_grant
        # Check before pinning hardware, resolving any untrusted cwd or admitting a Job.
        if actor.startswith(operators.PREFIX):
            operators.job_access(self.root.parent, actor, payload)

        def replay(conn):
            authorize()
            existing = conn.execute("SELECT * FROM jobs WHERE principal COLLATE BINARY=? "
                                    "AND request_key COLLATE BINARY=?", (actor, request_key)).fetchone()
            if existing:
                if existing["input_digest"] != fingerprint:
                    raise ValueError("REQUEST_KEY_CONFLICT")
                return {**self.status(self.owned(conn, actor, existing["id"])), "reused": True}

        if android_qa is not None and resolve_android is not None:
            # Never reselect hardware on replay or hold a write lock over ADB.
            with self.transaction(write=False) as conn:
                if result := replay(conn):
                    return result
            payload["android_qa"] = resolve_android(android_qa)

        with self.transaction() as conn:
            if result := replay(conn):
                return result
            if conn.execute("SELECT count(*) FROM jobs WHERE state IN ('QUEUED','RUNNING')").fetchone()[0] >= QUEUE_LIMIT:
                raise ValueError("QUEUE_FULL")
            try:
                if create_cwd:
                    # Resolve the existing parent, never follow an entry at the new leaf.
                    path = Path(cwd)
                    leaf = cwd.rstrip("/").rsplit("/", 1)[-1]
                    if leaf.casefold() in {"", ".", "..", ".git"} or ".." in path.parts:
                        raise ValueError("CWD_UNAVAILABLE")
                    parent = path.parent.resolve(strict=True)
                    directory = parent / path.name
                    if not parent.is_dir() or not os.access(parent, os.X_OK):
                        raise ValueError("CWD_UNAVAILABLE")
                    if os.path.lexists(directory):
                        raise ValueError("CWD_ALREADY_EXISTS")
                    if checkout_scope(directory) != directory:
                        raise ValueError("CWD_INSIDE_CHECKOUT")
                    info = parent.stat()
                    # This is dispatch metadata, not part of the client's idempotency digest.
                    payload["cwd_parent_identity"] = [info.st_dev, info.st_ino]
                else:
                    directory = Path(cwd).resolve(strict=True)
                    if not directory.is_dir() or not os.access(directory, os.X_OK):
                        raise ValueError("CWD_UNAVAILABLE")
            except (OSError, RuntimeError):
                raise ValueError("CWD_UNAVAILABLE") from None
            # Resolve once, after idempotent replay. Never store the private Markdown in the queue.
            payload["methodology_version"] = methodology_store.current()
            ident = uuid.uuid4().hex
            conn.execute("""INSERT INTO jobs (id,principal,request_key,input_digest,cwd,input,mode,
                            stdin_bytes,label,state,created_at) VALUES (?,?,?,?,?,?,?,?,?,'QUEUED',?)""",
                         (ident, actor, request_key, fingerprint, str(directory), json.dumps(payload),
                          payload["mode"], len(stdin.encode()) if stdin is not None else 0, label, now()))
            if origin is not None:
                job_tracking.admit(conn, ident, origin, payload["argv"], initiator)
            self.event(conn, ident, "QUEUED")
            return {**self.status(self.owned(conn, actor, ident)), "reused": False}

    @staticmethod
    def owned(conn, actor, ident):
        if not ID.fullmatch(ident):
            raise ValueError("INVALID_JOB_ID")
        columns, join = job_tracking.join(conn)
        row = conn.execute("SELECT jobs.*" + columns + " FROM jobs" + join + " WHERE jobs.id=? AND principal=?",
                           (ident, actor)).fetchone()
        if row is None:
            raise ValueError("JOB_NOT_FOUND")
        return row

    def get(self, actor, ident):
        with self.transaction(write=False) as conn:
            return self.status(self.owned(conn, actor, ident))

    def list(self, actor, filters, cursor, limit):
        filters = filters or {}
        if not 1 <= limit <= 50 or cursor is not None and not 1 <= cursor < 2**63:
            raise ValueError("INVALID_PAGE")
        clauses, args = ["principal=?"], [actor]
        for key, column, operation in (("state", "state", "="), ("label", "label", "="),
                                        ("since", "created_at", ">="), ("before", "created_at", "<")):
            value = filters.get(key)
            if value is not None:
                clauses.append(column + operation + "?")
                args.append(date(value) if key in {"since", "before"} else value)
        if cursor is not None:
            clauses.append("sequence<?")
            args.append(cursor)
        with self.transaction(write=False) as conn:
            columns, join = job_tracking.join(conn)
            for key in ("origin", "agent"):
                if filters.get(key) is not None:
                    if not join:
                        return {"jobs": [], "next_cursor": None}
                    clauses.append("ctx." + key + "=?")
                    args.append(filters[key])
            rows = conn.execute("SELECT jobs.*" + columns + " FROM jobs" + join + " WHERE " + " AND ".join(clauses)
                                + " ORDER BY sequence DESC LIMIT ?", (*args, limit + 1)).fetchall()
        return {"jobs": [self.status(row) for row in rows[:limit]],
                "next_cursor": rows[limit - 1]["sequence"] if len(rows) > limit else None}

    @contextmanager
    def monitor(self, actor):
        """Stream one consistent snapshot. The caller consumes it before leaving."""
        with self.transaction(write=False) as conn:
            columns, join = job_tracking.join(conn)
            rows = conn.execute("SELECT id AS job_id,'terminal' AS type,cwd,label,state,created_at,started_at,ended_at"
                                + columns + " FROM jobs" + join + " WHERE principal=? ORDER BY created_at DESC,id DESC",
                                (actor,))
            reservations = self.reservations(conn)
            scopes = self.reservation_scopes(reservations)
            running = sum(row["state"] == "RUNNING" for row in reservations)
            unconfirmed = sum(row["cleanup"] == "unconfirmed" for row in reservations)
            yield rows, running, unconfirmed, scopes

    @staticmethod
    def _artifact_refs(conn, ident):
        return [dict(item) for item in conn.execute(
            "SELECT id AS artifact_id,name,label,size,sha256 FROM artifacts "
            "WHERE job_id=? ORDER BY created_at,rowid", (ident,))]

    def list_artifacts(self, actor, ident):
        with self.transaction(write=False) as conn:
            self.owned(conn, actor, ident)
            return {"job_id": ident, "artifacts": self._artifact_refs(conn, ident)}

    def evidence(self, actor, ident, stream, cursor, limit):
        if not 0 <= cursor <= LOG_LIMIT or not 1 <= limit <= 16384:
            raise ValueError("INVALID_LOG_PAGE")
        with self.transaction(write=False) as conn:
            row = self.owned(conn, actor, ident)
            events = [dict(event) for event in conn.execute(
                "SELECT at,state FROM job_events WHERE job_id=? ORDER BY rowid", (ident,))]
            artifacts = self._artifact_refs(conn, ident)
        result = {**self.status(row), "input_sha256": row["input_digest"],
                  "stdin_bytes": row["stdin_bytes"], "events": events, "artifacts": artifacts}
        if row["state"] in TERMINAL:
            from .resend import notification_status
            notice = notification_status(self.root, "jobs", ident, row["state"])
            if notice is not None:
                result["notification"] = notice
        if stream is not None:
            if stream not in ("stdout", "stderr"):
                raise ValueError("INVALID_LOG_STREAM")
            from .credential_output import contains_credential

            path = self.logs / ident / stream
            flags = row[stream + "_truncated"]
            withheld = bool(flags & LOG_WITHHELD)
            present = True
            try:
                if row["logs_removed"]:
                    raise FileNotFoundError
                private_file(path)
                # Check older logs before slicing. The caller can start inside the value.
                with path.open("rb") as handle:
                    raw = handle.read(LOG_LIMIT + 1)
                withheld = withheld or len(raw) > LOG_LIMIT or contains_credential(raw)
                if withheld:
                    raw = b""
                data, size = raw[cursor:cursor + limit], len(raw)
            except FileNotFoundError:
                data, size = b"", 0
                present = False
            end = cursor + len(data)
            truncated = bool(flags & LOG_TRUNCATED)
            complete = (row["state"] in TERMINAL and row["state"] != "INTERRUPTED" and present
                        and not flags and not withheld)
            result["log"] = {"stream": stream, "cursor": cursor, "next_cursor": end,
                             "bytes_retained": size, "has_more": end < size, "withheld": withheld,
                             "byte_limit": LOG_LIMIT, "truncated": truncated,
                             "removed": bool(row["logs_removed"]),
                             "capture_complete": complete,
                             "text": data.decode("utf-8", errors="replace"),
                             "bytes_base64": base64.b64encode(data).decode("ascii")}
        return result

    def unconfirmed_jobs(self):
        with self.transaction(write=False, timeout=WORKER_DB_TIMEOUT) as conn:
            return conn.execute("SELECT principal,id FROM jobs WHERE state='INTERRUPTED' "
                                "AND cleanup='unconfirmed'").fetchall()

    def cancel_queued(self, actor=None):
        # Local withdrawal applies to this installation, even without OAuth.
        query = "SELECT id FROM jobs WHERE state='QUEUED'"
        if actor is not None:
            query += " AND principal=?"
        with self.transaction() as conn:
            for row in conn.execute(query, () if actor is None else (actor,)):
                conn.execute("""UPDATE jobs SET state='CANCELLED', cancel_requested=1, ended_at=?,
                                input=NULL WHERE id=?""", (now(), row["id"]))
                self.event(conn, row["id"], "CANCELLED")

    def remove_logs(self, actor, ident):
        with self.transaction() as conn:
            row = self.owned(conn, actor, ident)
            if row["state"] not in TERMINAL or row["cleanup"] == "unconfirmed":
                raise ValueError("JOB_LOGS_REQUIRED_FOR_RECOVERY")
            directory = self.logs / ident
            try:
                directory.lstat()
            except FileNotFoundError:
                pass  # Cancelled before dispatch.
            else:
                from .maintenance import sync_dir
                private_directory(directory)
                for stream in ("stdout", "stderr"):
                    (directory / stream).unlink(missing_ok=True)
                sync_dir(directory)
            conn.execute("UPDATE jobs SET logs_removed=1 WHERE id=?", (ident,))

    def cancel(self, actor, ident, *, authorize=lambda: None):
        with self.transaction() as conn:
            authorize()
            row = self.owned(conn, actor, ident)
            if row["state"] == "QUEUED":
                conn.execute("""UPDATE jobs SET state='CANCELLED', cancel_requested=1, ended_at=?,
                                input=NULL WHERE id=?""", (now(), ident))
                self.event(conn, ident, "CANCELLED")
            elif row["state"] == "RUNNING" and not row["cancel_requested"]:
                conn.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (ident,))
                self.event(conn, ident, "CANCEL_REQUESTED")
            result = self.status(self.owned(conn, actor, ident))
        if row["state"] == "QUEUED":
            self.notify()
        return result

    @staticmethod
    def reservations(conn):
        return conn.execute("SELECT cwd,state,cleanup FROM jobs WHERE state='RUNNING' OR cleanup='unconfirmed'").fetchall()

    @staticmethod
    def reservation_scopes(rows):
        return {checkout_scope(Path(row["cwd"])) for row in rows}

    def claim(self, *, enabled=lambda: True, reserve_android=False, android_busy=False):
        # A hint only. An idle poll must not compete with writers or scan the
        # history for reservations. Recheck the queue and access under the lock.
        with self.transaction(write=False, timeout=WORKER_DB_TIMEOUT) as conn:
            if not conn.execute("SELECT 1 FROM jobs WHERE state='QUEUED' LIMIT 1").fetchone():
                self.claim_deferred = False
                return None
        try:
            job = self._claim(enabled, reserve_android, android_busy)
        except sqlite3.OperationalError as exc:
            # The transaction has rolled back and no process has been launched.
            # Defer admission to the next poll without stopping existing owners.
            if not database_busy(exc):
                raise
            self.claim_deferred = True
            return None
        self.claim_deferred = False
        return job

    def _claim(self, enabled, reserve_android, android_busy):
        with self.transaction(timeout=0.1) as conn:
            if not enabled():
                return None
            rows = self.reservations(conn)
            if len(rows) >= SLOT_LIMIT:
                return None
            reserved = self.reservation_scopes(rows)
            # A recovered process may predate isolation, even if its checkout differs.
            android_busy = android_busy or any(row["cleanup"] == "unconfirmed" for row in rows)
            for job in conn.execute("SELECT * FROM jobs WHERE state='QUEUED' ORDER BY sequence"):
                directory = checkout_scope(Path(job["cwd"]))
                if overlaps(directory, reserved):
                    continue
                if (android_busy or (reserve_android and rows)) and "android_qa" in json.loads(job["input"]):
                    if android_busy:
                        continue
                    # Compatibility mode drains unrestricted owners before using ADB.
                    return None
                conn.execute("UPDATE jobs SET state='RUNNING', started_at=? WHERE id=?", (now(), job["id"]))
                self.event(conn, job["id"], "RUNNING")
                return job
            return None

    def prepare_cwd(self, ident, directory, parent_identity, *, enabled):
        # Serialize mkdir with cancel and claim. The reservation is already durable.
        with self.transaction(timeout=WORKER_DB_TIMEOUT) as conn:
            row = conn.execute("SELECT state,cancel_requested,cwd FROM jobs WHERE id=?", (ident,)).fetchone()
            if row["state"] != "RUNNING" or row["cancel_requested"] or not enabled():
                return None
            if row["cwd"] != str(directory):
                raise ValueError("CWD_UNAVAILABLE")
            parent = os.open(directory.parent, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(parent)
                if ([info.st_dev, info.st_ino] != parent_identity
                        or os.readlink(f"/proc/self/fd/{parent}") != str(directory.parent)):
                    raise ValueError("CWD_UNAVAILABLE")
                if os.path.lexists(directory):
                    raise ValueError("CWD_ALREADY_EXISTS")
                if checkout_scope(directory) != directory:
                    raise ValueError("CWD_INSIDE_CHECKOUT")
                os.mkdir(directory.name, mode=0o700, dir_fd=parent)
                return os.stat(directory.name, dir_fd=parent, follow_symlinks=False)
            finally:
                os.close(parent)

    def attach(self, ident, process, cwd, *, enabled=lambda: True):
        with self.transaction(timeout=WORKER_DB_TIMEOUT) as conn:
            row = conn.execute("SELECT state,cancel_requested,cwd FROM jobs WHERE id=?", (ident,)).fetchone()
            if row["state"] != "RUNNING" or row["cancel_requested"] or not enabled() or row["cwd"] != cwd:
                return False
            conn.execute("UPDATE jobs SET process=?,cleanup='pending',input=NULL WHERE id=?",
                         (json.dumps(process), ident))
            return True

    def cancellation_requested(self, ident, *, timeout=DB_TIMEOUT):
        with self.transaction(write=False, timeout=timeout) as conn:
            return bool(conn.execute("SELECT cancel_requested FROM jobs WHERE id=?", (ident,)).fetchone()[0])

    def finish(self, ident, state, *, cleanup, exit_code=None, signal=None, error=None, truncated=(0, 0), agent_start=None):
        with self.transaction(timeout=WORKER_DB_TIMEOUT) as conn:
            row = conn.execute("SELECT state,cancel_requested FROM jobs WHERE id=?", (ident,)).fetchone()
            if row["state"] != "RUNNING":
                return
            if row["cancel_requested"] and state in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                state = "CANCELLED"
            conn.execute("""UPDATE jobs SET state=?, ended_at=?, cleanup=?, input=NULL,
                            exit_code=?, signal=?, error=?, stdout_truncated=?,stderr_truncated=? WHERE id=?""",
                         (state, now(), cleanup, exit_code, signal, error, *truncated, ident))
            if agent_start and not truncated[0] & (LOG_WITHHELD | LOG_INCOMPLETE):
                job_tracking.record_start(conn, ident, agent_start)
            self.event(conn, ident, state)
        self.notify()

    def running(self):
        with self.transaction(write=False, timeout=WORKER_DB_TIMEOUT) as conn:
            return conn.execute("SELECT * FROM jobs WHERE state='RUNNING'").fetchall()

    def recovery_count(self, *, timeout=DB_TIMEOUT):
        with self.transaction(write=False, timeout=timeout) as conn:
            return conn.execute("SELECT count(*) FROM jobs WHERE cleanup='unconfirmed'").fetchone()[0]

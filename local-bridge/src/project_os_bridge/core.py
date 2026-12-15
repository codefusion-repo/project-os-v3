"""Private SQLite queue and observations for the single authenticated operator."""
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


class Jobs:
    def __init__(self, root: Path, *, read_only=False, create=True, verify_on_create=False):
        private_directory(root)
        self.root = root
        self.db = root / "jobs.sqlite3"
        self.logs = root / "logs"
        self.read_only = read_only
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

    @contextmanager
    def transaction(self, *, write=True):
        private_file(self.db)
        uri = self.db.as_uri() + ("?mode=ro" if not write else "?mode=rw")
        if self.read_only and write:
            raise PermissionError("READ_ONLY_JOBS")
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as conn:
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
        result.update(type="terminal", terminal=row["state"] in TERMINAL, evidence_available=True,
                      cancellation_requested=bool(row["cancel_requested"]))
        if row["state"] == "INTERRUPTED":
            result["effects"] = "verification_required"
        start = row["started_at"]
        result["duration_seconds"] = ((datetime.fromisoformat(row["ended_at"] or now())
                                        - datetime.fromisoformat(start)).total_seconds() if start else None)
        return result

    def submit(self, actor, command, cwd, request_key, stdin=None, label=None, *, create_cwd=False,
               authorize=lambda: None):
        payload = terminal_input(command, cwd, stdin)
        if type(create_cwd) is not bool:
            raise ValueError("INVALID_CREATE_CWD")
        if create_cwd:
            payload["create_cwd"] = True
        if not KEY.fullmatch(request_key):
            raise ValueError("INVALID_REQUEST_KEY")
        if label is not None and (not label.strip() or len(label) > 80 or not label.isprintable()):
            raise ValueError("INVALID_LABEL")
        fingerprint = digest([payload, label])
        with self.transaction() as conn:
            authorize()
            existing = conn.execute("SELECT * FROM jobs WHERE principal COLLATE BINARY=? "
                                    "AND request_key COLLATE BINARY=?", (actor, request_key)).fetchone()
            if existing:
                if existing["input_digest"] != fingerprint:
                    raise ValueError("REQUEST_KEY_CONFLICT")
                return {**self.status(existing), "reused": True}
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
            ident = uuid.uuid4().hex
            conn.execute("""INSERT INTO jobs (id,principal,request_key,input_digest,cwd,input,mode,
                            stdin_bytes,label,state,created_at) VALUES (?,?,?,?,?,?,?,?,?,'QUEUED',?)""",
                         (ident, actor, request_key, fingerprint, str(directory), json.dumps(payload),
                          payload["mode"], len(stdin.encode()) if stdin is not None else 0, label, now()))
            self.event(conn, ident, "QUEUED")
            return {**self.status(self.owned(conn, actor, ident)), "reused": False}

    @staticmethod
    def owned(conn, actor, ident):
        if not ID.fullmatch(ident):
            raise ValueError("INVALID_JOB_ID")
        row = conn.execute("SELECT * FROM jobs WHERE id=? AND principal=?", (ident, actor)).fetchone()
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
            rows = conn.execute("SELECT * FROM jobs WHERE " + " AND ".join(clauses)
                                + " ORDER BY sequence DESC LIMIT ?", (*args, limit + 1)).fetchall()
        return {"jobs": [self.status(row) for row in rows[:limit]],
                "next_cursor": rows[limit - 1]["sequence"] if len(rows) > limit else None}

    @staticmethod
    def monitor_page(conn, actor, maintenance, *, page, state, kind, project, projects, activity, focus):
        """One read transaction; only the requested page crosses the SQLite boundary.

        actor=None represents an absent database, not an unrestricted principal.
        Maintenance records are the existing private file snapshot, not a new store.
        """
        columns = "job_id,cwd,label,state,created_at,started_at,ended_at,type"
        terminal = ("SELECT id AS job_id,cwd,label,state,created_at,started_at,ended_at,"
                    "'terminal' AS type FROM jobs WHERE principal=?" if actor is not None else
                    "SELECT NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL WHERE 0")
        params = [actor] if actor is not None else []
        params.append(json.dumps(maintenance))
        clauses = []
        for column, value in (("state", state), ("type", kind)):
            if value is not None:
                clauses.append(column + "=?")
                params.append(value)
        if activity:
            clauses.append("state IN ('QUEUED','RUNNING','ACCEPTED')")
        if project is not None:
            # Match the most specific registered ancestor, including /, without
            # treating LIKE wildcards in real paths as SQL patterns.
            clauses.append("""COALESCE((SELECT value FROM json_each(?)
                WHERE cwd=value OR substr(cwd,1,length(rtrim(value,'/')||'/'))=rtrim(value,'/')||'/'
                ORDER BY length(value) DESC LIMIT 1),'')=?""")
            params.extend((json.dumps(projects), project))
        cte = ("WITH combined(" + columns + ") AS (" + terminal + """
            UNION ALL SELECT json_extract(value,'$.job_id'),NULL,json_extract(value,'$.label'),
            json_extract(value,'$.state'),json_extract(value,'$.created_at'),NULL,NULL,'maintenance'
            FROM json_each(?)), matching AS (SELECT * FROM combined"""
            + (" WHERE " + " AND ".join(clauses) if clauses else "") + ") ")
        def select(sql, *extra):
            return conn.execute(cte + sql, (*params, *extra))

        total = select("SELECT count(*) FROM matching").fetchone()[0]
        size = 10
        if focus is not None:
            selected = select("SELECT created_at,type,job_id FROM matching WHERE type=? AND job_id=?",
                              *focus).fetchone()
            if selected is not None:
                rank = select("SELECT count(*) FROM matching WHERE (created_at,type,job_id)>(?,?,?)",
                              *selected).fetchone()[0]
                page = rank // size
        page = min(page, max(0, (total - 1) // size))
        jobs = [dict(row) for row in select(
            "SELECT * FROM matching ORDER BY created_at DESC,type DESC,job_id DESC LIMIT ? OFFSET ?",
            size, page * size)]
        counts = {"terminal": {}, "maintenance": {}}
        reservations = []
        if actor is not None:
            counts["terminal"] = dict(conn.execute(
                "SELECT state,count(*) FROM jobs WHERE principal=? GROUP BY state", (actor,)))
            reservations = Jobs.reservations(conn)
        for record in maintenance:
            key = record["state"]
            counts["maintenance"][key] = counts["maintenance"].get(key, 0) + 1
        if any(row["state"] == "QUEUED" for row in jobs):
            scopes = Jobs.reservation_scopes(reservations)
            for row in jobs:
                if row["state"] == "QUEUED" and overlaps(checkout_scope(Path(row["cwd"])), scopes):
                    row["cwd_overlap"] = True
        return {"jobs": jobs, "page": page, "total": total, "counts": counts,
                "running": sum(row["state"] == "RUNNING" for row in reservations),
                "unconfirmed": sum(row["cleanup"] == "unconfirmed" for row in reservations)}

    def monitor(self, actor):
        with self.transaction(write=False) as conn:
            rows = conn.execute("""SELECT id AS job_id,cwd,label,state,created_at,started_at,ended_at
                                  FROM jobs WHERE principal=?""", (actor,)).fetchall()
            reservations = self.reservations(conn)
            scopes = self.reservation_scopes(reservations)
            running = sum(row["state"] == "RUNNING" for row in reservations)
            unconfirmed = sum(row["cleanup"] == "unconfirmed" for row in reservations)
            jobs = [dict(row, type="terminal") for row in rows]
            for job in jobs:
                if job["state"] == "QUEUED" and overlaps(checkout_scope(Path(job["cwd"])), scopes):
                    job["cwd_overlap"] = True
        return jobs, running, unconfirmed

    def evidence(self, actor, ident, stream, cursor, limit):
        if not 0 <= cursor <= LOG_LIMIT or not 1 <= limit <= 16384:
            raise ValueError("INVALID_LOG_PAGE")
        with self.transaction(write=False) as conn:
            row = self.owned(conn, actor, ident)
            events = [dict(event) for event in conn.execute(
                "SELECT at,state FROM job_events WHERE job_id=? ORDER BY rowid", (ident,))]
            artifacts = [dict(item) for item in conn.execute(
                "SELECT id AS artifact_id,name,label,size,sha256 FROM artifacts WHERE job_id=? ORDER BY created_at", (ident,))]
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
            path = self.logs / ident / stream
            present = True
            try:
                if row["logs_removed"]:
                    raise FileNotFoundError
                info = private_file(path)
                with path.open("rb") as handle:
                    handle.seek(cursor)
                    data = handle.read(limit)
                size = info.st_size
            except FileNotFoundError:
                data, size = b"", 0
                present = False
            end = cursor + len(data)
            flags = row[stream + "_truncated"]
            truncated = bool(flags & LOG_TRUNCATED)
            complete = (row["state"] in TERMINAL and row["state"] != "INTERRUPTED" and present
                        and not flags)
            result["log"] = {"stream": stream, "cursor": cursor, "next_cursor": end,
                             "bytes_retained": max(size, end if data else 0), "has_more": end < size,
                             "byte_limit": LOG_LIMIT, "truncated": truncated,
                             "removed": bool(row["logs_removed"]),
                             "capture_complete": complete,
                             "text": data.decode("utf-8", errors="replace"),
                             "bytes_base64": base64.b64encode(data).decode("ascii")}
        return result

    def unconfirmed_jobs(self):
        with self.transaction(write=False) as conn:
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
            conn.execute("UPDATE jobs SET logs_removed=1 WHERE id=?", (ident,))
        for stream in ("stdout", "stderr"):
            (self.logs / ident / stream).unlink(missing_ok=True)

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
            return self.status(self.owned(conn, actor, ident))

    @staticmethod
    def reservations(conn):
        return conn.execute("SELECT cwd,state,cleanup FROM jobs WHERE state='RUNNING' OR cleanup='unconfirmed'").fetchall()

    @staticmethod
    def reservation_scopes(rows):
        return {checkout_scope(Path(row["cwd"])) for row in rows}

    def claim(self, *, enabled=lambda: True):
        with self.transaction() as conn:
            if not enabled():
                return None
            rows = self.reservations(conn)
            if len(rows) >= SLOT_LIMIT:
                return None
            reserved = self.reservation_scopes(rows)
            for job in conn.execute("SELECT * FROM jobs WHERE state='QUEUED' ORDER BY sequence"):
                directory = checkout_scope(Path(job["cwd"]))
                if overlaps(directory, reserved):
                    continue
                conn.execute("UPDATE jobs SET state='RUNNING', started_at=? WHERE id=?", (now(), job["id"]))
                self.event(conn, job["id"], "RUNNING")
                return job
            return None

    def prepare_cwd(self, ident, directory, parent_identity, *, enabled):
        # Serialize mkdir with cancel and claim. The reservation is already durable.
        with self.transaction() as conn:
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
        with self.transaction() as conn:
            row = conn.execute("SELECT state,cancel_requested,cwd FROM jobs WHERE id=?", (ident,)).fetchone()
            if row["state"] != "RUNNING" or row["cancel_requested"] or not enabled() or row["cwd"] != cwd:
                return False
            conn.execute("UPDATE jobs SET process=?,cleanup='pending',input=NULL WHERE id=?",
                         (json.dumps(process), ident))
            return True

    def cancellation_requested(self, ident):
        with self.transaction(write=False) as conn:
            return bool(conn.execute("SELECT cancel_requested FROM jobs WHERE id=?", (ident,)).fetchone()[0])

    def finish(self, ident, state, *, cleanup, exit_code=None, signal=None, error=None, truncated=(0, 0)):
        with self.transaction() as conn:
            row = conn.execute("SELECT state,cancel_requested FROM jobs WHERE id=?", (ident,)).fetchone()
            if row["state"] != "RUNNING":
                return
            if row["cancel_requested"] and state in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                state = "CANCELLED"
            conn.execute("""UPDATE jobs SET state=?, ended_at=?, cleanup=?, input=NULL,
                            exit_code=?, signal=?, error=?, stdout_truncated=?,stderr_truncated=? WHERE id=?""",
                         (state, now(), cleanup, exit_code, signal, error, *truncated, ident))
            self.event(conn, ident, state)

    def running(self):
        with self.transaction(write=False) as conn:
            return conn.execute("SELECT * FROM jobs WHERE state='RUNNING'").fetchall()

    def recovery_count(self):
        with self.transaction(write=False) as conn:
            return conn.execute("SELECT count(*) FROM jobs WHERE cleanup='unconfirmed'").fetchone()[0]

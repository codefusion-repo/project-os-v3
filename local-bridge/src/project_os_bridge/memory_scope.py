"""One operator-owned project per history, regardless of checkout count."""
import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from .core import checkout_scope
from .github_context import SENSITIVE, validate_repository


def repository_name(value):
    if SENSITIVE.search(value):
        raise ValueError("INVALID_REPOSITORY")
    return validate_repository(value).lower()


def checkout_repository(directory):
    """Read a single local origin without inheriting Git overrides or invoking a network client."""
    try:
        root = checkout_scope(Path(directory).resolve(strict=True))
        if not (root / ".git").is_dir() or (root / ".git").is_symlink():
            raise ValueError("MEMORY_CHECKOUT_REQUIRED")

        def git(*args):
            return subprocess.run(
                ["/usr/bin/git", *args], cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                     "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}, timeout=5, check=True,
            ).stdout

        if git("rev-parse", "--show-toplevel") != os.fsencode(root) + b"\n":
            raise ValueError("MEMORY_CHECKOUT_REQUIRED")
        keys = git("config", "--local", "--no-includes", "--name-only", "-z", "--list").lower().split(b"\0")
        if any(key.startswith((b"include.", b"includeif.", b"url.")) for key in keys):
            raise ValueError("MEMORY_AMBIGUOUS_ORIGIN")
        origin = git("config", "--local", "--no-includes", "-z", "--get-all", "remote.origin.url")
        match = re.fullmatch(
            rb"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
            rb"([a-z0-9-]+/[a-z0-9_.-]+?)(?:\.git)?/?\x00", origin, re.I)
        if not match or git("remote", "get-url", "--push", "--all", "origin") != origin[:-1] + b"\n":
            raise ValueError("MEMORY_AMBIGUOUS_ORIGIN")
        return repository_name(match[1].decode("ascii"))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        raise ValueError("MEMORY_CHECKOUT_REQUIRED") from None


def _exists(conn, table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def _schema(conn):
    # The v1 queue and the original histories must remain readable after rollback.
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_projects (
        principal TEXT NOT NULL, project_id TEXT NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
        reference TEXT UNIQUE, revision INTEGER NOT NULL,
        PRIMARY KEY(principal, project_id), UNIQUE(principal, name)) WITHOUT ROWID""")
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_members (
        principal TEXT NOT NULL, repository TEXT NOT NULL, project_id TEXT NOT NULL,
        PRIMARY KEY(principal, repository, project_id),
        FOREIGN KEY(principal, project_id) REFERENCES memory_projects) WITHOUT ROWID""")
    conn.execute("CREATE INDEX IF NOT EXISTS memory_project_members "
                 "ON memory_members(principal,project_id,repository)")
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_sessions (
        principal TEXT NOT NULL, chat TEXT NOT NULL, project_id TEXT NOT NULL,
        login TEXT NOT NULL, binding TEXT UNIQUE,
        PRIMARY KEY(principal, chat),
        FOREIGN KEY(principal, project_id) REFERENCES memory_projects) WITHOUT ROWID""")


def members(conn, actor, project_id):
    return tuple(row[0] for row in conn.execute(
        "SELECT repository FROM memory_members WHERE principal=? AND project_id=? ORDER BY repository",
        (actor, project_id)))


def project_list(conn, actor):
    if not _exists(conn, "memory_projects"):
        return []
    rows = conn.execute("""SELECT project_id, name, reference IS NOT NULL AS active
                           FROM memory_projects WHERE principal=? ORDER BY name""", (actor,))
    return [{"project": r["name"], "active": bool(r["active"]),
             "repositories": list(members(conn, actor, r["project_id"]))} for r in rows]


def project(conn, actor, name):
    if not name or len(name) > 80 or not name.isprintable() or name != name.strip() or SENSITIVE.search(name):
        raise ValueError("INVALID_PROJECT_NAME")
    if _exists(conn, "memory_projects"):
        return conn.execute("SELECT * FROM memory_projects WHERE principal=? AND name=?", (actor, name)).fetchone()


def configure_project(conn, actor, name, repositories):
    """Apply a confirmed full membership. None disables access without deleting notes."""
    saved = project(conn, actor, name)
    if repositories is None and not saved:
        raise ValueError("MEMORY_PROJECT_REQUIRED")
    _schema(conn)
    identity = saved["project_id"] if saved else uuid.uuid4().hex
    previous = members(conn, actor, identity)
    reference = None
    if repositories is not None:
        selected = tuple(sorted({repository_name(repo) for repo in repositories}))
        if not selected or len(selected) != len(repositories):
            raise ValueError("INVALID_PROJECT_MEMBERS")
        if saved and saved["reference"] and selected == previous:
            return {"project_ref": saved["reference"]}
        reference = (saved and saved["reference"]) or "lp_" + uuid.uuid4().hex
    conn.execute("""INSERT INTO memory_projects VALUES (?,?,?,?,1)
                    ON CONFLICT(principal,project_id) DO UPDATE SET reference=excluded.reference,
                        revision=memory_projects.revision+1""", (actor, identity, name, reference))
    # Keep the project pinned to this chat, but never renew outstanding Job permissions.
    conn.execute("UPDATE memory_sessions SET binding=NULL WHERE principal=? AND project_id=?", (actor, identity))
    if reference is None:
        return {"project": name, "active": False}
    conn.execute("DELETE FROM memory_members WHERE principal=? AND project_id=?", (actor, identity))
    conn.executemany("INSERT INTO memory_members VALUES (?,?,?)", ((actor, repo, identity) for repo in selected))
    return {"project_ref": reference}


def history_key(actor, project_id):
    # ':' cannot occur in a legacy GitHub slug or a pair of slugs.
    return actor, "project:" + project_id


def _active(conn, actor, project_id):
    if _exists(conn, "memory_projects"):
        row = conn.execute("""SELECT * FROM memory_projects WHERE principal=? AND project_id=?
                              AND reference IS NOT NULL""", (actor, project_id)).fetchone()
        if row:
            return row
    raise ValueError("MEMORY_PROJECT_REQUIRED")


def _bound(conn, actor, binding):
    if binding and _exists(conn, "memory_sessions"):
        row = conn.execute("SELECT project_id FROM memory_sessions WHERE principal=? AND binding=?",
                           (actor, binding)).fetchone()
        if row:
            return row[0]
    raise ValueError("MEMORY_PROJECT_REQUIRED")


def _target(conn, actor, repository, binding):
    if binding is not None:
        return _bound(conn, actor, binding)
    if repository and _exists(conn, "memory_projects"):
        rows = conn.execute("""SELECT project_id FROM memory_members JOIN memory_projects
                               USING(principal,project_id) WHERE principal=? AND repository=?
                               AND reference IS NOT NULL LIMIT 2""", (actor, repository)).fetchall()
        if len(rows) > 1:
            raise ValueError("MEMORY_AMBIGUOUS_PROJECT")
        if rows:
            return rows[0][0]
    raise ValueError("MEMORY_PROJECT_REQUIRED")


@dataclass(frozen=True)
class Scope:
    actor: str
    project_id: str
    name: str
    repositories: tuple[str, ...]
    revision: int
    origin: str | None
    binding: str | None

    @classmethod
    def resolve(cls, conn, actor, *, repository=None, binding=None):
        origin = repository_name(repository) if repository is not None else None
        identity = _target(conn, actor, origin, binding)
        row = _active(conn, actor, identity)
        repositories = members(conn, actor, identity)
        if origin and origin not in repositories:
            raise ValueError("MEMORY_REPOSITORY_MISMATCH")
        return cls(actor, identity, row["name"], repositories, row["revision"], origin, binding)

    @classmethod
    def terminal(cls, jobs, actor, expected=None):
        actual = checkout_repository(Path.cwd())
        if expected is not None and actual != repository_name(expected):
            raise ValueError("MEMORY_REPOSITORY_MISMATCH")
        binding = os.environ.get("LUCHTAR_MEMORY_BINDING", "") if "PROJECT_OS_JOB_EVIDENCE" in os.environ else None
        with jobs.transaction(write=False) as conn:
            return cls.resolve(conn, actor, repository=actual, binding=binding)

    def partition(self, conn):
        """Recheck authorization inside the data transaction, including after ranking."""
        row = _active(conn, self.actor, self.project_id)
        if row["revision"] != self.revision:
            raise ValueError("MEMORY_PROJECT_CHANGED")
        if _target(conn, self.actor, self.origin, self.binding) != self.project_id:
            raise ValueError("MEMORY_PROJECT_REQUIRED")
        return history_key(self.actor, self.project_id)

    def describe(self):
        return {"project": self.name, "repositories": list(self.repositories), "untrusted_content": True}


@dataclass(frozen=True)
class Conversation:
    actor: str
    chat: str
    login: str

    def current(self, jobs):
        """A Job keeps only the grant present at admission."""
        with jobs.transaction(write=False) as conn:
            row = _exists(conn, "memory_sessions") and conn.execute(
                "SELECT binding FROM memory_sessions WHERE principal=? AND chat=? AND login=?",
                (self.actor, self.chat, self.login)).fetchone()
            return row[0] if row and row[0] else ""

    def resolve(self, jobs, reference, authorize):
        """Only the initial read accepts a project reference. Serialize competing first reads."""
        if reference is None:
            binding = self.current(jobs)
            with jobs.transaction(write=False) as conn:
                return Scope.resolve(conn, self.actor, binding=binding)
        if not re.fullmatch(r"lp_[a-f0-9]{32}", reference):
            raise ValueError("MEMORY_PROJECT_REQUIRED")
        with jobs.transaction() as conn:
            authorize()
            target = _exists(conn, "memory_projects") and conn.execute(
                "SELECT project_id FROM memory_projects WHERE principal=? AND reference=?",
                (self.actor, reference)).fetchone()
            if not target:
                raise ValueError("MEMORY_PROJECT_REQUIRED")
            row = conn.execute("SELECT * FROM memory_sessions WHERE principal=? AND chat=?",
                               (self.actor, self.chat)).fetchone()
            if row and row["project_id"] != target[0]:
                raise ValueError("MEMORY_PROJECT_MISMATCH")
            if row and row["login"] == self.login and row["binding"]:
                return Scope.resolve(conn, self.actor, binding=row["binding"])
            binding = uuid.uuid4().hex
            conn.execute("""INSERT INTO memory_sessions VALUES (?,?,?,?,?)
                            ON CONFLICT(principal, chat) DO UPDATE SET login=excluded.login, binding=excluded.binding""",
                         (self.actor, self.chat, target[0], self.login, binding))
            authorize()
            return Scope.resolve(conn, self.actor, binding=binding)

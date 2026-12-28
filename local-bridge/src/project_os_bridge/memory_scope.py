"""Resolve an operator-owned project or local checkout, then one history."""
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from .core import checkout_scope
from .github_context import SENSITIVE, validate_repository


def _name(value):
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
        return _name(match[1].decode("ascii"))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        raise ValueError("MEMORY_CHECKOUT_REQUIRED") from None


def _exists(conn, table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def configure_project(conn, actor, operation, repository):
    """Only the interactive operator may create or revoke a project reference."""
    repository = _name(repository)
    if checkout_repository(Path.cwd()) != repository:
        raise ValueError("MEMORY_CHECKOUT_CHANGED")
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_projects (
        principal TEXT NOT NULL, repository TEXT NOT NULL, reference TEXT NOT NULL UNIQUE,
        PRIMARY KEY(principal, repository)) WITHOUT ROWID""")
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_sessions (
        principal TEXT NOT NULL, chat TEXT NOT NULL, repository TEXT NOT NULL,
        login TEXT NOT NULL, binding TEXT UNIQUE,
        PRIMARY KEY(principal, chat)) WITHOUT ROWID""")
    if operation == "bind":
        conn.execute("INSERT OR IGNORE INTO memory_projects VALUES (?,?,?)",
                     (actor, repository, "lp_" + uuid.uuid4().hex))
        reference = conn.execute("SELECT reference FROM memory_projects WHERE principal=? AND repository=?",
                                 (actor, repository)).fetchone()[0]
        return {"operation": operation, "repository": repository, "project_ref": reference}
    if operation != "unbind":
        raise ValueError("INVALID_MEMORY_OPERATION")
    if not conn.execute("DELETE FROM memory_projects WHERE principal=? AND repository=?",
                        (actor, repository)).rowcount:
        raise ValueError("MEMORY_PROJECT_REQUIRED")
    # Preserve the destination fence, including across a subsequent registration.
    conn.execute("UPDATE memory_sessions SET binding=NULL WHERE principal=? AND repository=?",
                 (actor, repository))
    return {"operation": operation, "repository": repository}


@dataclass(frozen=True)
class Conversation:
    actor: str
    chat: str
    login: str

    def current(self, jobs):
        """An ordinary Job can run without a project but cannot acquire one retroactively."""
        with jobs.transaction(write=False) as conn:
            row = _exists(conn, "memory_sessions") and conn.execute(
                "SELECT binding FROM memory_sessions WHERE principal=? AND chat=? AND login=?",
                (self.actor, self.chat, self.login)).fetchone()
            return row[0] if row and row[0] else ""

    def resolve(self, jobs, repository, reference, authorize):
        """Pin on the first matching private read. Serialize competing first requests."""
        repository = _name(repository)
        if not re.fullmatch(r"lp_[a-f0-9]{32}", reference):
            raise ValueError("MEMORY_PROJECT_REQUIRED")
        with jobs.transaction() as conn:
            authorize()
            project = _exists(conn, "memory_projects") and conn.execute(
                "SELECT repository FROM memory_projects WHERE principal=? AND reference=?",
                (self.actor, reference)).fetchone()
            if not project:
                raise ValueError("MEMORY_PROJECT_REQUIRED")
            if project[0] != repository:
                raise ValueError("MEMORY_REPOSITORY_MISMATCH")
            row = conn.execute("SELECT repository, login, binding FROM memory_sessions WHERE principal=? AND chat=?",
                               (self.actor, self.chat)).fetchone()
            if row:
                if row[0] != repository:
                    raise ValueError("MEMORY_REPOSITORY_MISMATCH")
                if row[1] == self.login and row[2]:
                    return row[2]
            binding = uuid.uuid4().hex
            conn.execute("""INSERT INTO memory_sessions VALUES (?,?,?,?,?)
                            ON CONFLICT(principal, chat) DO UPDATE SET login=excluded.login, binding=excluded.binding""",
                         (self.actor, self.chat, repository, self.login, binding))
            authorize()
            return binding


@dataclass(frozen=True)
class Scope:
    actor: str
    repository: str
    shared_with: str | None = None
    binding: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "repository", _name(self.repository))
        if self.shared_with is not None:
            object.__setattr__(self, "shared_with", _name(self.shared_with))
            if self.repository == self.shared_with:
                raise ValueError("MEMORY_DISTINCT_REPOSITORIES_REQUIRED")

    @classmethod
    def terminal(cls, actor, expected, shared_with):
        actual = checkout_repository(Path.cwd())
        if actual != _name(expected):
            raise ValueError("MEMORY_REPOSITORY_MISMATCH")
        binding = os.environ.get("LUCHTAR_MEMORY_BINDING", "") if "PROJECT_OS_JOB_EVIDENCE" in os.environ else None
        return cls(actor, actual, shared_with, binding)

    def partition(self, conn):
        """Use the same transaction for authorization and data, including after ranking."""
        if self.binding is not None:
            row = self.binding and _exists(conn, "memory_sessions") and conn.execute(
                "SELECT repository FROM memory_sessions WHERE principal=? AND binding=?",
                (self.actor, self.binding)).fetchone()
            if not row:
                raise ValueError("MEMORY_PROJECT_REQUIRED")
            if row[0] != self.repository:
                raise ValueError("MEMORY_REPOSITORY_MISMATCH")
        if not self.shared_with:
            return self.actor, self.repository
        first, second = sorted((self.repository, self.shared_with))
        if not _exists(conn, "memory_pairs") or not conn.execute(
                "SELECT 1 FROM memory_pairs WHERE principal=? AND first=? AND second=?",
                (self.actor, first, second)).fetchone():
            raise ValueError("MEMORY_PAIR_NOT_LINKED")
        # A pipe is illegal in a repository name. No private history can alias a pair.
        return self.actor, first + "|" + second

    def peers(self, conn):
        if self.shared_with or not _exists(conn, "memory_pairs"):
            return []
        rows = conn.execute("""SELECT first, second FROM memory_pairs
                               WHERE principal=? AND (first=? OR second=?)""",
                            (self.actor, self.repository, self.repository))
        return sorted(second if first == self.repository else first for first, second in rows)

    def describe(self):
        result = {"repository": self.repository, "untrusted_content": True}
        if self.shared_with:
            result["shared_with"] = self.shared_with
        return result


def configure(conn, actor, operation, repository, target):
    """Called only by local administration after interactive confirmation."""
    repository = _name(repository)
    if operation not in ("link", "unlink"):
        raise ValueError("INVALID_MEMORY_OPERATION")
    scope = Scope(actor, repository, shared_with=target)
    first, second = sorted((repository, scope.shared_with))
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_pairs (
        principal TEXT NOT NULL, first TEXT NOT NULL, second TEXT NOT NULL,
        PRIMARY KEY(principal, first, second)) WITHOUT ROWID""")
    if operation == "link":
        conn.execute("INSERT OR IGNORE INTO memory_pairs VALUES (?,?,?)", (actor, first, second))
    else:
        deleted = conn.execute("DELETE FROM memory_pairs WHERE principal=? AND first=? AND second=?",
                               (actor, first, second))
        if not deleted.rowcount:
            raise ValueError("MEMORY_PAIR_NOT_LINKED")
    return {"operation": operation, "repository": repository, "target": target}


def _interactive_checkout():
    if "PROJECT_OS_JOB_EVIDENCE" in os.environ or not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("MEMORY_LOCAL_CONFIRMATION_REQUIRED")
    return checkout_repository(Path.cwd())


def _approve(operation, repository, target):
    print(f"{operation} · {repository} · {target}\nEscribe {repository} para confirmar o pulsa Intro para cancelar.",
          file=sys.stderr, flush=True)
    if sys.stdin.readline().strip() != repository:
        raise ValueError("MEMORY_CANCELLED")


def confirm(operation, target):
    """Collect consent before acquiring maintenance or database locks."""
    repository = _interactive_checkout()
    if operation == "link":
        target = checkout_repository(target)
        print("Ambos repositorios podrán leer y escribir en la memoria común, incluido su historial previo.",
              file=sys.stderr)
    else:
        target = _name(target)
    _approve(operation, repository, target)
    return repository, target


def confirm_project(operation):
    repository = _interactive_checkout()
    target = ("Generar o recuperar la referencia privada del proyecto" if operation == "bind"
              else "Revocar la referencia y el acceso de sus conversaciones y Jobs a la memoria")
    _approve(operation, repository, target)
    return repository

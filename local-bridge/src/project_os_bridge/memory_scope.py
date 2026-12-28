"""Resolve the operator's checkout or locally paired conversation, then one history."""
import os
import re
import subprocess
import sys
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


@dataclass(frozen=True)
class Scope:
    actor: str
    repository: str
    shared_with: str | None = None
    chat: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "repository", _name(self.repository))
        if self.shared_with is not None:
            object.__setattr__(self, "shared_with", _name(self.shared_with))
            if self.repository == self.shared_with:
                raise ValueError("MEMORY_DISTINCT_REPOSITORIES_REQUIRED")
        if self.chat is not None and not re.fullmatch("[A-F0-9]{24}", self.chat):
            raise ValueError("MEMORY_CHAT_REQUIRED")

    @classmethod
    def terminal(cls, actor, expected, shared_with):
        actual = checkout_repository(Path.cwd())
        if actual != _name(expected):
            raise ValueError("MEMORY_REPOSITORY_MISMATCH")
        # A terminal Job also belongs to the initiating conversation, even after cd.
        chat = os.environ.get("LUCHTAR_MEMORY_CHAT", "") if "PROJECT_OS_JOB_EVIDENCE" in os.environ else None
        return cls(actor, actual, shared_with, chat)

    def partition(self, conn):
        """Use the same transaction for authorization and data, including after ranking."""
        if self.chat is not None:
            row = _exists(conn, "memory_chats") and conn.execute(
                "SELECT repository FROM memory_chats WHERE principal=? AND chat=?",
                (self.actor, self.chat)).fetchone()
            if not row:
                raise ValueError("MEMORY_BIND_REQUIRED_" + self.chat)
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
    if operation in ("bind", "unbind"):
        scope = Scope(actor, repository, chat=target)
        conn.execute("""CREATE TABLE IF NOT EXISTS memory_chats (
            principal TEXT NOT NULL, chat TEXT NOT NULL, repository TEXT NOT NULL,
            PRIMARY KEY(principal, chat)) WITHOUT ROWID""")
        if operation == "bind":
            conn.execute("INSERT OR IGNORE INTO memory_chats VALUES (?,?,?)", (actor, target, repository))
        scope.partition(conn)  # Never silently move a conversation to a different repository.
        if operation == "unbind":
            conn.execute("DELETE FROM memory_chats WHERE principal=? AND chat=?", (actor, target))
    elif operation in ("link", "unlink"):
        scope = Scope(actor, repository, shared_with=target)
        first, second = sorted((repository, scope.shared_with))
        conn.execute("""CREATE TABLE IF NOT EXISTS memory_pairs (
            principal TEXT NOT NULL, first TEXT NOT NULL, second TEXT NOT NULL,
            PRIMARY KEY(principal, first, second)) WITHOUT ROWID""")
        if operation == "link":
            conn.execute("INSERT OR IGNORE INTO memory_pairs VALUES (?,?,?)", (actor, first, second))
        else:
            scope.partition(conn)
            conn.execute("DELETE FROM memory_pairs WHERE principal=? AND first=? AND second=?",
                         (actor, first, second))
    else:
        raise ValueError("INVALID_MEMORY_OPERATION")
    return {"operation": operation, "repository": repository, "target": target}


def confirm(operation, target):
    """Collect consent before acquiring maintenance or database locks."""
    if "PROJECT_OS_JOB_EVIDENCE" in os.environ or not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("MEMORY_LOCAL_CONFIRMATION_REQUIRED")
    repository = checkout_repository(Path.cwd())
    if operation == "link":
        target = checkout_repository(target)
    elif operation == "unlink":
        target = _name(target)
    else:
        target = target.upper()
        if not re.fullmatch("[A-F0-9]{24}", target):
            raise ValueError("MEMORY_INVALID_CHAT")
    if operation == "link":
        print("Ambos repositorios podrán leer y escribir en la memoria común, incluido su historial previo.",
              file=sys.stderr)
    print(f"{operation} · {repository} · {target}\nEscribe {repository} para confirmar o pulsa Intro para cancelar.",
          file=sys.stderr, flush=True)
    if sys.stdin.readline().strip() != repository:
        raise ValueError("MEMORY_CANCELLED")
    return repository, target

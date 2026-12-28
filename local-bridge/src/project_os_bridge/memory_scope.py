"""Authorize a local checkout or a dedicated Browser connection, then one history."""
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from .core import checkout_scope, digest
from .github_context import SENSITIVE, validate_repository
from .tunnels import CONTROLS, controls, save_bounded
from .workos_auth import BROWSER_ACCESS, private_file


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


def _binding(actor, resource, entry):
    """Only the reviewed resource and operator can use this generation of a grant."""
    grant = entry.get("memory")
    if not isinstance(grant, dict) or not entry["enabled"] or not entry.get("browser"):
        return ""
    repo, generation = grant.get("repository"), grant.get("generation")
    if (not isinstance(repo, str) or not isinstance(generation, str)
            or not re.fullmatch("[a-f0-9]{32}", generation)
            or grant.get("owner") != digest([actor, resource, repo])):
        return ""
    return digest([actor, resource, repo, generation])


def connection_binding(verifier):
    """Capture the authenticated resource at admission. Never trust an argument or Job cwd."""
    entry = controls(verifier.state_dir).get(verifier.resource)
    return _binding(verifier.subject, verifier.resource, entry) if entry and verifier.enabled() else ""


def _bound_repository(state, actor, binding):
    # Resolve again after ranking and for queued Jobs. A revoked generation cannot follow a rebind.
    if binding:
        try:
            if private_file(state / BROWSER_ACCESS).st_size == 0:
                for resource, entry in controls(state).items():
                    if binding == _binding(actor, resource, entry):
                        return _name(entry["memory"]["repository"])
        except FileNotFoundError:
            pass
    raise ValueError("MEMORY_CONNECTION_REQUIRED")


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

    def partition(self, conn, state):
        """Use the same transaction for authorization and data, including after ranking."""
        if self.binding is not None and _bound_repository(state, self.actor, self.binding) != self.repository:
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


def confirm_connection(verifier, operation):
    repository = _interactive_checkout()
    settings = controls(verifier.state_dir)
    resources = sorted(settings)
    if not resources:
        raise ValueError("MEMORY_CONNECTION_REQUIRED")
    for index, resource in enumerate(resources, 1):
        print(f"{index}. {settings[resource]['name']} · {resource}", file=sys.stderr)
    resource = resources[0]
    if len(resources) > 1:
        print("Número del túnel dedicado a este repositorio:", file=sys.stderr, flush=True)
        choice = sys.stdin.readline().strip()
        if choice not in {str(i) for i in range(1, len(resources) + 1)}:
            raise ValueError("MEMORY_CANCELLED")
        resource = resources[int(choice) - 1]
    if operation == "bind":
        print("Todas las conversaciones de esta conexión tendrán acceso a la memoria de este repositorio. "
              "Usa solo un túnel dedicado.", file=sys.stderr)
    _approve(operation, repository, resource)
    return repository, resource, settings[resource]


def configure_connection(verifier, operation, repository, resource, confirmed):
    """Called under the maintenance lock. No grant is ever moved to another repository."""
    settings = controls(verifier.state_dir)
    entry = settings.get(resource)
    if not entry or entry != confirmed or checkout_repository(Path.cwd()) != repository:
        raise ValueError("MEMORY_CONFIGURATION_CHANGED")
    owner = digest([verifier.subject, resource, repository])
    previous = entry.get("memory")
    if previous is not None and (not isinstance(previous, dict) or previous.get("owner") != owner
                                 or previous.get("repository") != repository):
        raise ValueError("MEMORY_REPOSITORY_MISMATCH")
    if operation == "bind":
        if not (verifier.enabled() and entry["enabled"] and entry.get("browser")):
            raise ValueError("MEMORY_CONNECTION_DISABLED")
        if previous is None:
            entry["memory"] = {"owner": owner, "repository": repository, "generation": uuid.uuid4().hex}
        elif not _binding(verifier.subject, resource, entry):
            raise ValueError("MEMORY_CONFIGURATION_CHANGED")
    elif operation == "unbind" and previous is not None:
        del entry["memory"]
    else:
        raise ValueError("MEMORY_CONNECTION_REQUIRED")
    save_bounded(verifier.state_dir / CONTROLS, settings)
    return {"operation": operation, "repository": repository}

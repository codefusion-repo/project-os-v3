"""Local operator grants. An OAuth alias never grants a second execution identity."""
import hashlib
import json
import os
from pathlib import Path
import re

from .maintenance import private_bytes, read_json, save

PREFIX = "op_"
PROFILE = "service/operators.json"
INTEGRATIONS = ("github", "supabase", "vercel", "render", "infisical", "aws",
                "cloudflare", "netlify", "firebase", "sentry", "oci", "gcloud",
                "codex", "claude", "agy")
RESTRICTED_TOOLS = frozenset({
    "health", "methodology_context", "submit_terminal_job", "list_jobs", "get_job_status",
    "get_job_evidence", "cancel_job", "reconcile_job", "register_artifact", "get_artifact",
})


def _key(issuer, subject):
    # The local launcher, recovery and memory CLI also import this module
    # before the optional Bridge wheel (and its OAuth dependencies) exists.
    from .workos_auth import validate_issuer, validate_subject
    pair = validate_issuer(issuer) + "\0" + validate_subject(subject)
    return PREFIX + hashlib.sha256(pair.encode("ascii")).hexdigest()


def operator_id(issuer, subject, primary_issuer, primary_subject):
    if (issuer, subject) == (primary_issuer, primary_subject):
        return subject  # Preserve existing owners, histories and idempotency keys.
    return _key(issuer, subject)


def _primary(root):
    cfg = read_json(root / "oauth.json")
    return _key(cfg["issuer"], cfg["subject"])


def _account(actor):
    return "lu_" + actor[len(PREFIX):][:20]


def _record(actor, restricted, bindings, selected, revoked):
    if (not re.fullmatch(r"op_[a-f0-9]{64}", actor) or type(restricted) is not bool
            or type(revoked) is not bool or not isinstance(bindings, dict)
            or not isinstance(selected, list) or any(i not in INTEGRATIONS for i in selected)
            or len(set(selected)) != len(selected) or not restricted and (bindings or selected)):
        raise ValueError("INVALID_OPERATOR")
    for path, stamp in bindings.items():
        if (not Path(path).is_absolute() or ".." in Path(path).parts or not path.isprintable()
                or not isinstance(stamp, list) or len(stamp) != 2 or any(type(i) is not int for i in stamp)):
            raise ValueError("INVALID_PROJECT_GRANT")
    return {"restricted": restricted, "bindings": bindings, "integrations": sorted(selected),
            "revoked": revoked, "projects": sorted(bindings),
            "linux_user": _account(actor) if restricted else ""}


def _registry(root):
    path = root / PROFILE
    if not os.path.lexists(path):
        return {}
    data = read_json(path)
    if (not isinstance(data, dict) or set(data) != {"primary", "operators"}
            or data["primary"] != _primary(root) or not isinstance(data["operators"], dict)
            or data["primary"] in data["operators"]):
        raise ValueError("OPERATOR_REGISTRY_MISMATCH")
    users = set()
    for actor, row in data["operators"].items():
        if not isinstance(row, dict) or row != _record(
                actor, row.get("restricted"), row.get("bindings"), row.get("integrations"), row.get("revoked")):
            raise ValueError("INVALID_OPERATOR")
        if row["restricted"]:
            if row["linux_user"] in users:
                raise ValueError("OPERATOR_ACCOUNT_CONFLICT")
            users.add(row["linux_user"])
    return data["operators"]


def lookup(root, issuer, subject):
    return _registry(root).get(_key(issuer, subject))


def integrations(root):
    # Preferences alone never enable a provider or copy a login.
    return INTEGRATIONS


def _binding(root, location):
    path = Path(location)
    home = Path.home()
    if (not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir()
            or not path.is_relative_to(home) or path == home
            or any(p.startswith(".") for p in path.relative_to(home).parts)
            or root.is_relative_to(path) or path.is_relative_to(root)
            or not (path / ".git").is_dir() or (path / ".git").is_symlink()
            or any(os.path.lexists(parent / ".git") for parent in path.parents)):
        raise ValueError("INVALID_PROJECT_GRANT")
    info = path.stat()
    return [info.st_dev, info.st_ino]


def projects(root):
    """Offer local checkouts, never a user's home, the kit or private settings."""
    home = Path.home()
    candidates = set(home.iterdir())
    catalog = home / ".config/project-os/projects.json"
    if os.path.lexists(catalog):
        entries = read_json(catalog, 65536)
        if not isinstance(entries, list):
            raise ValueError("INVALID_PROJECT_LIST")
        candidates.update(Path(entry["path"]) for entry in entries if isinstance(entry, dict)
                          and isinstance(entry.get("path"), str))
    choices = []
    for path in candidates:
        try:
            _binding(root, path)
        except (OSError, RuntimeError, ValueError):
            continue
        if str(path).isprintable():
            choices.append(str(path))
    return tuple(sorted(choices))


def configure(root, issuer, subject, *, restricted, projects=(), integrations=(), revoked=False):
    """Caller holds the stopped/idle maintenance fence. Keep tombstones across tunnel removal."""
    registry = _registry(root)
    actor = _key(issuer, subject)
    primary = _primary(root)
    if actor == primary:
        raise ValueError("PRIMARY_OPERATOR")
    previous = registry.get(actor)
    if previous and previous["restricted"] != restricted:
        raise ValueError("OPERATOR_MODE_CONFLICT")
    bindings = {path: _binding(root, path) for path in projects} if not revoked else (
        previous["bindings"] if previous else {})
    record = _record(actor, restricted, bindings, list(integrations), revoked)
    if restricted and any(key != actor and item["linux_user"] == record["linux_user"]
                          for key, item in registry.items()):
        raise ValueError("OPERATOR_ACCOUNT_CONFLICT")
    registry[actor] = record
    data = {"primary": primary, "operators": registry}
    if len(json.dumps(data)) > 16384:
        raise ValueError("OPERATOR_LIMIT")
    save(root / PROFILE, data)
    return record


def access(root, actor):
    """Only the legacy principal can run without an explicit record."""
    try:
        if not actor.startswith(PREFIX) and not os.path.lexists(root / PROFILE):
            return None
        registry = _registry(root)
        if not actor.startswith(PREFIX):
            return None
        record = registry.get(actor)
        if record and not record["revoked"]:
            return record
    except (OSError, KeyError, ValueError, TypeError, RuntimeError):
        pass
    raise PermissionError("DENIED")


def github_profile(root, record):
    """A local administrator prepares a separate native gh identity, outside every mount."""
    if "github" not in record["integrations"] or not record["projects"]:
        return None
    directory = root / "service" / (record["linux_user"] + "-gh")
    try:
        from .github_transport import native_config_dir
        from .private_paths import private_file
        if directory.resolve(strict=True) != directory or directory == native_config_dir().resolve():
            return None
        login = private_bytes(directory / "login", 64).decode("ascii").strip()
        hosts = private_file(directory / "hosts.yml")
        if re.fullmatch("[a-zA-Z0-9-]{1,39}", login) and hosts.st_size:
            return directory, login, hosts.st_ino, hosts.st_ctime_ns
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def permits(root, record, name):
    if record is None:
        return True
    if not record["restricted"]:
        return not name.startswith("maintenance_")
    return name in RESTRICTED_TOOLS or (name == "github_context" and bool(github_profile(root, record)))


def check_project(root, record, cwd):
    try:
        if cwd in record["bindings"] and record["bindings"][cwd] == _binding(root, cwd):
            return
    except (OSError, RuntimeError, ValueError):
        pass
    raise PermissionError("DENIED")


def github_reader(root, actor, record, repository):
    from .checkout_identity import checkout_origin
    from .github_transport import gh_request
    profile = github_profile(root, record)
    if not profile:
        raise PermissionError("DENIED")
    for project in record["projects"]:
        check_project(root, record, project)
        try:
            if checkout_origin(Path(project)) == repository.lower():
                break
        except ValueError:
            continue
    else:
        raise PermissionError("DENIED")

    def check():
        if access(root, actor) != record or github_profile(root, record) != profile:
            raise PermissionError("DENIED")
        check_project(root, record, project)

    check()
    result = gh_request(profile[0], "user", strict=True)
    if (not result.get("complete") or not isinstance(result.get("data"), dict)
            or result["data"].get("login") != profile[1]):
        raise PermissionError("DENIED")

    def read(_, endpoint):
        check()
        result = gh_request(profile[0], endpoint)
        check()
        return result

    return read


def job_access(root, actor, payload):
    record = access(root, actor)
    if not record or not record["restricted"]:
        return None
    if any(k in payload for k in ("create_cwd", "visual", "android_qa")):
        raise PermissionError("DENIED")
    check_project(root, record, payload["cwd"])
    from . import isolation
    if not isolation.available(record, payload["cwd"]):
        raise ValueError("ISOLATION_UNAVAILABLE")
    return record


def tunnel_active(state, payload):
    from .tunnels import controls
    from .workos_auth import BROWSER_ACCESS, private_file
    grant = payload.get("tunnel_grant")
    if not grant:
        return False
    row = controls(state).get(grant["resource"], {})
    return (private_file(state / BROWSER_ACCESS).st_size == 0 and row.get("enabled")
            and row.get("browser") and row.get("browser_revision", 0) == grant["revision"])

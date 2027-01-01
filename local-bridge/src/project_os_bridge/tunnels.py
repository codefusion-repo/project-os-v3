"""Local tunnel inventory, per-resource selection and supervisor observations."""
from contextlib import contextmanager
import http.client
import json
import os
import re
import ssl
import sys
import tempfile
from pathlib import Path
from subprocess import TimeoutExpired

from .lifecycle import UNIT, systemctl
from .local_recovery import quiescent
from .maintenance import TUNNEL_CONTROLS as CONTROLS, marker_stamp, private_bytes, read_json, save, sync_dir
from .maintenance_guard import require_no_local_recovery
from .readiness import read_metadata, verify_metadata
from .service_setup import prompt_runtime_key, valid_runtime_key, write_new
from .workos_auth import BROWSER_ACCESS, load_config, private_file, validate_issuer, validate_resource, validate_subject

OBSERVATION = "tunnel-status.json"
NAME = re.compile(r"[\w .-]{0,64}")


def _registry(root, primary):
    """Legacy string values inherit the principal. Never fall back on a malformed override."""
    path = root / "service/tunnels.json"
    if not os.path.lexists(path):
        return {}
    entries = read_json(path)
    if not isinstance(entries, dict) or primary in entries:
        raise ValueError("Invalid tunnel registry")
    for resource, key in entries.items():
        validate_resource(resource)
        if isinstance(key, dict):
            if set(key) != {"key", "issuer", "subject"}:
                raise ValueError("Invalid tunnel identity")
            validate_issuer(key["issuer"])
            validate_subject(key["subject"])
            key = key["key"]
        if not valid_runtime_key(key):
            raise ValueError("Invalid tunnel credential")
    return entries


def additional(root, primary):
    return {url: entry["key"] if isinstance(entry, dict) else entry
            for url, entry in _registry(root, primary).items()}


def _override(primary, resource):
    if resource != primary.resource:
        registry = _registry(primary.state_dir.parent, primary.resource)
        if resource not in registry:
            raise ValueError("Unknown tunnel")
        entry = registry[resource]
        if isinstance(entry, dict):
            return entry["issuer"], entry["subject"]
    return None


def identity(primary, resource):
    return _override(primary, resource) or (primary.issuer, primary.subject)


def _access(root, primary, resource):
    from . import operators

    override = _override(primary, resource)
    issuer, subject = override or (primary.issuer, primary.subject)
    policy = operators.lookup(root, issuer, subject)
    if policy is None and (issuer, subject) != (primary.issuer, primary.subject):
        raise PermissionError("Missing operator")
    return {"issuer": issuer, "subject": subject, "configured": override is not None, "operator": policy}


def resources(root, primary):
    # The original listener stays on 8765 for local readiness even after
    # removing its client. An empty private key file represents that state.
    urls = list(additional(root, primary))
    if private_file(root / "service/runtime-key").st_size:
        urls.insert(0, primary)
    return urls


def controls(state):
    try:
        data = read_json(state / CONTROLS)
    except FileNotFoundError:
        return {}  # Existing installations start all clients.
    if not isinstance(data, dict):
        raise ValueError("Invalid tunnel selection")
    for url, entry in data.items():
        validate_resource(url)
        if (not isinstance(entry, dict) or type(entry.get("enabled")) is not bool
                or type(entry.get("browser", False)) is not bool
                or type(entry.get("browser_revision", 0)) is not int
                or not isinstance(entry.get("name"), str)
                or not NAME.fullmatch(entry["name"])):
            raise ValueError("Invalid tunnel settings")
    return data


def selected(settings, url):
    return settings.get(url, {}).get("enabled", True)


def save_bounded(path, data):
    if len(json.dumps(data)) > 16384:
        raise ValueError("Tunnel registry too large")
    save(path, data)


def registered(root, primary):
    """Migrate only explicit, previously enabled clients behind the global opt-in."""
    state = root / "state"
    settings = controls(state)
    # During a fenced restart the marker is suspended, not withdrawn.
    opted_in = os.path.lexists(state / BROWSER_ACCESS)
    result = {}
    for url in resources(root, primary):
        entry = settings.get(url, {})
        result[url] = {"name": entry.get("name", ""), "enabled": selected(settings, url),
                       "browser": opted_in and entry.get("browser", entry.get("enabled", False))}
        if "browser_revision" in entry:
            result[url]["browser_revision"] = entry["browser_revision"]
    return result


def reconcile(state, settings):
    """Caller excludes the supervisor's status writer and other settings writers."""
    if settings != controls(state):
        save_bounded(state / CONTROLS, settings)
    path = state / OBSERVATION
    if os.path.lexists(path):
        record = read_json(path)
        clients = record["clients"]
        if not isinstance(clients, dict):
            raise ValueError("Invalid tunnel status")
        if clients.keys() - settings.keys():
            record["clients"] = {url: row for url, row in clients.items() if url in settings}
            save(path, record)


def check_group(state, settings, targets, *, browser, enable, cold):
    """Validate exactly the inventory confirmed locally, under the writer locks."""
    if len(targets) < 2 or len(targets) != len(settings) or set(targets) != settings.keys():
        raise ValueError("Tunnel inventory changed")
    if browser is not None:
        if any(entry["browser"] == browser for entry in settings.values()):
            raise ValueError("Tunnel permissions changed")
    elif not cold:
        clients = observed(state)
        expected = "stopped" if enable else "running"
        for url, entry in settings.items():
            if entry["enabled"] == enable or client_status(clients.get(url))[0] != expected:
                raise ValueError("Tunnel state changed")


def select(root, primary, target, *, enable=None, cold=False, name=None, browser=None):
    """Caller holds maintenance and lifecycle locks. Never infer a grant from an omitted target."""
    state = root / "state"
    access = state / BROWSER_ACCESS
    if os.path.lexists(access):
        marker_stamp(access, b"")
    settings = registered(root, primary)
    if isinstance(target, tuple):
        if name is not None or (browser is None and enable is None):
            raise ValueError("Invalid group operation")
        check_group(state, settings, target, browser=browser, enable=enable, cold=cold)
        targets = target
    elif target is None and enable is not None and browser is None and name is None and settings:
        targets = tuple(settings)  # Legacy start/stop only.
    elif target in settings:
        targets = (target,)
    else:
        raise ValueError("Unknown tunnel")
    if (browser or enable) and any(isinstance(row, dict) for row in _registry(root, primary).values()):
        owner = load_config(root / "oauth.json", state)
        for url in targets:
            policy = _access(root, owner, url)["operator"]
            if policy and policy["revoked"]:
                raise PermissionError("Operator revoked")
    if browser is not None:
        for url in targets:
            entry = settings[url]
            if entry["browser"] and not browser:
                # A revoke and regrant may both occur between two visual requests.
                entry["browser_revision"] = entry.get("browser_revision", 0) + 1
            entry["browser"] = browser
    elif name is not None:
        if not NAME.fullmatch(name):
            raise ValueError("Invalid tunnel name")
        settings[target]["name"] = name
    else:
        for url, entry in settings.items():
            if url in targets:
                entry["enabled"] = enable
            elif cold:
                entry["enabled"] = False
    save_bounded(state / CONTROLS, settings)


@contextmanager
def _editing(maintenance):
    """Credentials and grants only change while the entire instance is stopped and idle."""
    with quiescent(maintenance):
        root, state = maintenance.root, maintenance.state
        require_no_local_recovery(root)
        if os.path.lexists(state / BROWSER_ACCESS):
            marker_stamp(state / BROWSER_ACCESS, b"")
        maintenance.idle_jobs(check_schema=True)
        yield root


def _bind_operator(root, owner, account, access):
    from . import operators
    issuer, subject = account
    validate_issuer(issuer)
    validate_subject(subject)
    if account == (owner.issuer, owner.subject):
        if access is not None:
            raise PermissionError("Principal always shares the environment")
        return
    current = operators.lookup(root, *account)
    if current is None:
        if not access or set(access) != {"restricted", "projects", "integrations"}:
            raise PermissionError("Operator registration required")
        operators.configure(root, *account, **access)
    elif current != access:
        raise PermissionError("Operator permissions changed")


def change(maintenance, primary, resource, key=None, *, renew=False, name="", account=None, access=None,
           expected_owner=None):
    """Record optional operator rights before making a new client available."""
    validate_resource(resource)
    if key is not None and not valid_runtime_key(key):
        raise ValueError("Invalid credential")
    if not NAME.fullmatch(name) or (account is not None and (renew or key is None or resource == primary)):
        raise ValueError("Invalid tunnel settings")
    with _editing(maintenance) as root:
        state = root / "state"
        settings = registered(root, primary)
        if (resource in settings) != (renew or key is None):
            raise ValueError("Duplicate or unknown tunnel")
        if expected_owner or account is not None:
            owner = load_config(root / "oauth.json", state)
            if primary != owner.resource or (expected_owner and expected_owner != (owner.issuer, owner.subject)):
                raise ValueError("Principal changed")
            if account is not None:
                _bind_operator(root, owner, account, access)
        # Forget stale authority before publishing a replacement credential.
        if key is not None and not renew:
            reconcile(state, settings)
            settings[resource] = {"enabled": False, "browser": False, "name": name}
            save_bounded(state / CONTROLS, settings)
        service = root / "service"
        if resource == primary:
            path = service / "runtime-key"
            private_bytes(path, 4096)
            with tempfile.TemporaryDirectory(dir=service) as folder:
                staged = Path(folder) / "runtime-key"
                write_new(staged, (key or "").encode("ascii"))
                os.replace(staged, path)
                sync_dir(service)
        else:
            entries = _registry(root, primary)
            if key is None:
                del entries[resource]
            elif renew and isinstance(entries[resource], dict):
                entries[resource]["key"] = key
            elif account is not None:
                entries[resource] = {"key": key, "issuer": account[0], "subject": account[1]}
            else:
                entries[resource] = key
            save_bounded(service / "tunnels.json", entries)
        if key is None:
            del settings[resource]
        if key is None or renew:
            reconcile(state, settings)


def _local_terminal():
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise ValueError("Interactive local terminal required")


def _choose(question, options):
    print(question)
    for i, option in enumerate(options, 1):
        print(f"  {i}. {option}")
    while True:
        answer = input("Elige un número (Ctrl+C para cancelar): ").strip()
        if answer in {str(i) for i in range(1, len(options) + 1)}:
            return int(answer)


def _select_many(label, options):
    print(label)
    if not options:
        print("  Sin opciones disponibles.")
        return []
    for i, option in enumerate(options, 1):
        print(f"  {i}. {option!r}")
    while True:
        choices = input("Números separados por espacios (vacío para ninguno): ").split()
        if set(choices) <= {str(i) for i in range(1, len(options) + 1)}:
            return [item for i, item in enumerate(options, 1) if str(i) in choices]


def _permissions(root, restricted):
    from . import operators

    projects, integrations = [], []
    if restricted:
        projects = _select_many("Proyectos autorizados", operators.projects(root))
        integrations = _select_many("Integraciones con identidad propia", operators.integrations(root))
    return {"restricted": restricted, "projects": projects, "integrations": integrations}


def _summary(access):
    if access and access["restricted"]:
        print("Restringido · Linux", access.get("linux_user") or "por preparar")
        print("Proyectos", access["projects"])
        print("Integraciones solicitadas (inactivas sin conexión aislada)", access["integrations"])
        print("La ejecución requiere preparar la cuenta Linux y el aislamiento en systemd.")
    else:
        print("Compartido · Acceso completo a la cuenta Linux principal y sus credenciales.")
    if access and access.get("revoked"):
        print("Acceso revocado en todos sus túneles.")


def _confirm():
    if input("¿Guardar estos cambios? [s/N] ").strip().lower() != "s":
        raise KeyboardInterrupt


def add_interactive(maintenance, primary, resource=None):
    from . import operators

    _local_terminal()
    root = maintenance.root
    urls = resources(root, primary)
    if resource is not None:
        if resource not in urls:
            raise ValueError("Unknown tunnel")
        change(maintenance, primary, resource, prompt_runtime_key(), renew=True)
        return
    owner = load_config(root / "oauth.json", root / "state")
    principal = owner.issuer, owner.subject
    account = None
    if _choose("Identidad", ["Utilizar identidad principal", "Utilizar identidad WorkOS configurable"]) == 2:
        account = (validate_issuer(input("Dominio AuthKit (https://ejemplo.authkit.app): ").strip()),
                   validate_subject(input("WorkOS User ID: ").strip()))
    resource = validate_resource(input("URL MCP exacta del nuevo túnel: ").strip())
    if resource in urls or (resource == primary and account is not None):
        raise ValueError("Duplicate or unknown tunnel")
    key = prompt_runtime_key()
    name = input("Nombre local (vacío para usar el ID): ").strip()
    if not NAME.fullmatch(name) or any(key in field for field in (name, resource, *(account or principal))):
        raise ValueError("Invalid tunnel details")
    access = None
    if account and account != principal:
        access = operators.lookup(root, *account)
        if access is None:
            mode = _choose("Acceso", ["Entorno compartido", "Crear operador restringido"])
            access = _permissions(root, mode == 2)
        else:
            print("Asociar al operador existente y conservar sus permisos en todos los túneles.")
    print("Nuevo túnel detenido y sin permiso Browser ·", name, resource)
    print("WorkOS", *(account or principal))
    _summary(access)
    _confirm()
    change(maintenance, primary, resource, key, account=account, access=access, name=name,
           expected_owner=principal)


def operator_interactive(maintenance, resource):
    """Edit one identity across all its clients. Never resurrect a prior Browser grant."""
    from . import operators

    _local_terminal()
    root = maintenance.root
    owner = load_config(root / "oauth.json", root / "state")
    details = _access(root, owner, resource)
    policy = details["operator"]
    if not policy:
        raise ValueError("Use individual tunnel controls for the principal")
    account = details["issuer"], details["subject"]
    print("Todos los túneles del operador WorkOS", *account)
    _summary(policy)
    choices = ["Reactivar operador" if policy["revoked"] else "Revocar acceso"]
    if policy["restricted"] and not policy["revoked"]:
        choices.append("Sustituir proyectos e integraciones")
    toggle = _choose("Acción", choices) == 1
    if toggle:
        print("Se detendrán sus túneles y se retirarán todos sus permisos Browser.")
        access = {key: policy[key] for key in ("restricted", "projects", "integrations")}
        access["revoked"] = not policy["revoked"]
    else:
        access = _permissions(root, True)
        _summary(access)
    _confirm()
    with _editing(maintenance):
        owner = load_config(root / "oauth.json", root / "state")
        if _access(root, owner, resource) != details:
            raise RuntimeError("Operator changed")
        if toggle:
            settings = registered(root, owner.resource)
            for url, row in settings.items():
                if identity(owner, url) == account:
                    row.update(enabled=False, browser=False, browser_revision=row.get("browser_revision", 0) + 1)
            save_bounded(root / "state" / CONTROLS, settings)
        operators.configure(root, *account, **access)


def observed(state):
    """Ignore snapshots from a previous service invocation."""
    try:
        record = read_json(state / OBSERVATION, 65536)
        result = systemctl("show", "--property=InvocationID", "--value", UNIT, timeout=5)
        invocation = result.stdout.strip()
        if (not result.returncode and re.fullmatch(r"[a-f0-9]{32}", invocation)
                and record["invocation"] == invocation and isinstance(record["clients"], dict)):
            return record["clients"]
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, TimeoutExpired):
        pass
    return {}


def client_status(client):
    if (isinstance(client, list) and len(client) == 2 and client[0] in ("running", "retrying", "stopped")
            and type(client[1]) is int and 0 < client[1] < 65536):
        return client
    return "unknown", None


def inventory(root, verifier, active, *, verify=False, target=None, details=False):
    state = root / "state"
    settings = registered(root, verifier.resource)
    clients = observed(state) if active else {}
    rows = {}
    for url, entry in settings.items():
        if target is not None and target != url:
            continue
        enabled = active and entry["enabled"]
        browser = entry["browser"] and verifier.enabled()
        status, port = client_status(clients.get(url)) if active else ("stopped", None)
        if not enabled and status == "running":
            status = "stopping"
        elif verify and status == "running":
            try:
                ca = root / "service/ca.pem"
                private_file(ca)
                context = ssl.create_default_context(cafile=str(ca))
                verify_metadata(read_metadata(context, port), verifier, resource=url)
                status = "verified"
            except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                status = "failed"
        rows[url] = {"name": entry["name"], "browser": browser, "state": status, "enabled": enabled}
        if details:
            rows[url].update(_access(root, verifier, url))
            policy = rows[url]["operator"]
            if policy:
                from .isolation import available
                from .operators import github_profile
                if policy["revoked"]:
                    rows[url]["browser"] = False
                rows[url]["operator"] = {k: v for k, v in policy.items() if k != "bindings"}
                rows[url]["operator"]["prepared"] = [p for p in policy["projects"] if available(policy, p)]
                rows[url]["operator"]["github_ready"] = bool(github_profile(root, policy))
    return rows

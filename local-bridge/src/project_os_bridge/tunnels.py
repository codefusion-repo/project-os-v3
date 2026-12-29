"""Local tunnel inventory, per-resource selection and supervisor observations."""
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
from .workos_auth import BROWSER_ACCESS, private_file, validate_resource

OBSERVATION = "tunnel-status.json"


def additional(root, primary):
    path = root / "service/tunnels.json"
    if not os.path.lexists(path):
        return {}
    entries = read_json(path)
    if not isinstance(entries, dict) or primary in entries:
        raise ValueError("Invalid tunnel registry")
    for resource, key in entries.items():
        validate_resource(resource)
        if not valid_runtime_key(key):
            raise ValueError("Invalid tunnel credential")
    return entries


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
                or not re.fullmatch(r"[\w .-]{0,64}", entry["name"])):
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
    if browser is not None:
        for url in targets:
            entry = settings[url]
            if entry["browser"] and not browser:
                # A revoke and regrant may both occur between two visual requests.
                entry["browser_revision"] = entry.get("browser_revision", 0) + 1
            entry["browser"] = browser
    elif name is not None:
        if not re.fullmatch(r"[\w .-]{0,64}", name):
            raise ValueError("Invalid tunnel name")
        settings[target]["name"] = name
    else:
        for url, entry in settings.items():
            if url in targets:
                entry["enabled"] = enable
            elif cold:
                entry["enabled"] = False
    save_bounded(state / CONTROLS, settings)


def change(maintenance, primary, resource, key=None, *, renew=False):
    """Credential changes require an explicitly stopped, idle service."""
    validate_resource(resource)
    if key is not None and not valid_runtime_key(key):
        raise ValueError("Invalid credential")
    with quiescent(maintenance):
        root, state = maintenance.root, maintenance.state
        require_no_local_recovery(root)
        if os.path.lexists(state / BROWSER_ACCESS):
            marker_stamp(state / BROWSER_ACCESS, b"")
        maintenance.idle_jobs(check_schema=True)
        settings = registered(root, primary)
        if (resource in settings) != (renew or key is None):
            raise ValueError("Duplicate or unknown tunnel")
        # Forget stale authority before publishing a replacement credential.
        if key is not None and not renew:
            reconcile(state, settings)
            settings[resource] = {"enabled": False, "browser": False, "name": ""}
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
            entries = additional(root, primary)
            if key is None:
                del entries[resource]
            else:
                entries[resource] = key
            save_bounded(service / "tunnels.json", entries)
        if key is None:
            del settings[resource]
        if key is None or renew:
            reconcile(state, settings)


def add_interactive(maintenance, primary, resource=None):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("Interactive local terminal required")
    renew = resource is not None
    if not renew:
        resource = validate_resource(input("URL MCP exacta del nuevo túnel: ").strip())
    if (resource in resources(maintenance.root, primary)) != renew:
        raise ValueError("Duplicate or unknown tunnel")
    change(maintenance, primary, resource, prompt_runtime_key(), renew=renew)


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


def inventory(root, verifier, active, *, verify=False, target=None):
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
    return rows

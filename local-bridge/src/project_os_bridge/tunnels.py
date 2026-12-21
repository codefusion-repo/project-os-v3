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
from .maintenance import TUNNEL_CONTROLS as CONTROLS, private_bytes, read_json, save, sync_dir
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


def select(root, primary, target, *, enable, cold=False, name=None):
    """Caller holds the maintenance and lifecycle locks. None targets all."""
    urls = resources(root, primary)
    if not urls or (target is not None and target not in urls):
        raise ValueError("Unknown tunnel")
    state = root / "state"
    settings = controls(state)
    for url in urls:
        entry = settings.setdefault(url, {"enabled": True, "name": ""})
        if target is None or url == target:
            if name is None:
                entry["enabled"] = enable
            elif re.fullmatch(r"[\w .-]{0,64}", name):
                entry["name"] = name
            else:
                raise ValueError("Invalid tunnel name")
        elif cold:
            entry["enabled"] = False
    if primary not in urls:
        settings[primary] = {"enabled": False, "name": ""}
        urls.append(primary)
    save_bounded(state / CONTROLS, {url: settings[url] for url in urls})


def change(maintenance, primary, resource, key=None, *, renew=False):
    """Credential changes require an explicitly stopped, idle service."""
    validate_resource(resource)
    if key is not None and not valid_runtime_key(key):
        raise ValueError("Invalid credential")
    with quiescent(maintenance):
        root = maintenance.root
        require_no_local_recovery(root)
        if os.path.lexists(maintenance.state / BROWSER_ACCESS):
            raise PermissionError("Withdraw Browser access first")
        maintenance.idle_jobs(check_schema=True)
        service = root / "service"
        if resource == primary:
            path = service / "runtime-key"
            exists = bool(private_bytes(path, 4096))
            if exists != (renew or key is None):
                raise ValueError("Duplicate or unknown tunnel")
            if key is None:
                # Deny the retained local readiness listener before erasing the key.
                select(root, primary, primary, enable=False)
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
                if (resource in entries) != renew:
                    raise ValueError("Duplicate or unknown tunnel")
                entries[resource] = key
            save_bounded(service / "tunnels.json", entries)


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


def inventory(root, verifier, active, *, verify=False, target=None):
    state = root / "state"
    settings = controls(state)
    clients = observed(state) if active else {}
    rows = {}
    for url in resources(root, verifier.resource):
        if target is not None and target != url:
            continue
        enabled = active and selected(settings, url)
        status = "unknown" if active else "stopped"
        client = clients.get(url)
        if (isinstance(client, list) and len(client) == 2 and client[0] in ("running", "retrying", "stopped")
                and type(client[1]) is int and 0 < client[1] < 65536):
            status, port = client
            if not enabled and status == "running":
                status = "stopping"
            elif verify and status == "running":
                try:
                    ca = root / "service/ca.pem"
                    private_file(ca)
                    context = ssl.create_default_context(cafile=str(ca))
                    verify_metadata(read_metadata(context, port), verifier, resource=url)
                    status = "verified" if enabled and verifier.enabled() else "revoked"
                except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                    status = "failed"
        rows[url] = {"name": settings.get(url, {}).get("name", ""),
                     "state": status, "enabled": enabled}
    return rows

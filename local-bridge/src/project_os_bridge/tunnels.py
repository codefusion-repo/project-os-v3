"""Additional tunnel resources. The original service remains the primary."""
import json
import os
import sys

from .local_recovery import quiescent
from .maintenance import read_json, save
from .maintenance_guard import require_no_local_recovery
from .service_setup import prompt_runtime_key, valid_runtime_key
from .workos_auth import BROWSER_ACCESS, validate_resource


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


def change(maintenance, primary, resource, key=None):
    """A missing key means removal. Never stop the service or grant access."""
    validate_resource(resource)
    if resource == primary:
        raise ValueError("Primary tunnel is managed by service setup")
    with quiescent(maintenance):
        root = maintenance.root
        require_no_local_recovery(root)
        if os.path.lexists(maintenance.state / BROWSER_ACCESS):
            raise PermissionError("Withdraw Browser access first")
        maintenance.idle_jobs(check_schema=True)
        entries = additional(root, primary)
        if key is None:
            del entries[resource]
        else:
            if resource in entries or not valid_runtime_key(key):
                raise ValueError("Duplicate tunnel or invalid credential")
            entries[resource] = key
        # Match the bounded private JSON reader before atomic publication.
        if len(json.dumps(entries)) > 16384:
            raise ValueError("Tunnel registry too large")
        save(root / "service/tunnels.json", entries)


def add_interactive(maintenance, primary):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("Interactive local terminal required")
    resource = validate_resource(input("URL MCP exacta del nuevo túnel: ").strip())
    if resource == primary or resource in additional(maintenance.root, primary):
        raise ValueError("Duplicate tunnel")
    change(maintenance, primary, resource, prompt_runtime_key())

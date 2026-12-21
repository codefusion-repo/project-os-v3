"""Observe the actual authenticated Browser connection for this service invocation."""
import os
import re
from datetime import datetime, timezone

def utc_stamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("INVALID_JOB_TIME")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("INVALID_JOB_TIME")
    return stamp.astimezone(timezone.utc).isoformat()


def browser_authority(verifier):
    """Bind the observed HTTP connection to the current instance and authorization."""
    import hashlib
    import json
    from .workos_auth import BROWSER_ACCESS, private_file
    from .maintenance import TUNNEL_CONTROLS, read_json
    if not verifier.enabled():
        raise PermissionError("BROWSER_NOT_AUTHORIZED")
    marker = private_file(verifier.state_dir / BROWSER_ACCESS)
    controls = verifier.state_dir / TUNNEL_CONTROLS
    changed = private_file(controls).st_ctime_ns if os.path.lexists(controls) else None
    runtime = read_json(verifier.state_dir.parent / "service/runtime.json", 4096)
    instance = hashlib.sha256(json.dumps(
        [verifier.issuer, verifier.resource, verifier.subject, verifier.client_id,
         runtime["tunnel"], runtime["tunnel_id"], changed], sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    return [marker.st_dev, marker.st_ino, marker.st_ctime_ns, instance]


def record_browser_connection(verifier):
    from .maintenance import save
    invocation = os.environ.get("INVOCATION_ID", "")
    if not re.fullmatch(r"[0-9a-f]{32}", invocation):
        raise ValueError("BROWSER_INVOCATION_UNAVAILABLE")
    authority = browser_authority(verifier)
    save(verifier.state_dir / "browser-observation.json", {
        "invocation": invocation, "authority": authority,
        "at": datetime.now(timezone.utc).isoformat()})


def browser_connection(verifier):
    import json
    from .maintenance import private_bytes
    from .lifecycle import systemctl, UNIT
    try:
        data = json.loads(private_bytes(verifier.state_dir / "browser-observation.json", 1024))
        active = systemctl("show", "--property=ActiveState", "--value", UNIT, timeout=5)
        observed = systemctl("show", "--property=InvocationID", "--value", UNIT, timeout=5)
        if (active.returncode or active.stdout.strip() != "active"
                or observed.returncode or not re.fullmatch(r"[0-9a-f]{32}", observed.stdout.strip())
                or data["invocation"] != observed.stdout.strip()
                or data["authority"] != browser_authority(verifier)):
            return None
        stamp = utc_stamp(data["at"])
        if datetime.fromisoformat(stamp) > datetime.now(timezone.utc):
            return None
        return stamp
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None

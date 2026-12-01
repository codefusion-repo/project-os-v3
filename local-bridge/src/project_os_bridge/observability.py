"""Read-only authorized Job observation; no persistent wait state or replay."""
import asyncio
import re
import time
from datetime import datetime, timezone
from .github_context import PROJECT

TERMINAL = frozenset({"SUCCEEDED", "FAILED", "BLOCKED", "INTERRUPTED", "CANCELLED"})
# Browser #67: 90 s completed in 102.141 s; 120 s failed at 124.953 s.
# Use the highest observed successful wait, ratified by PM; no universal timeout claim.
WAIT_LIMIT_SECONDS = 90
MEASUREMENT_SECONDS = (1, 5, 15, 30, 45, 60, 90, 120, 180, 240, 300, 450, 600)


def utc_stamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("INVALID_JOB_TIME")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("INVALID_JOB_TIME")
    return stamp.astimezone(timezone.utc).isoformat()


def list_authorized(jobs, actor, access, check, *, project=None, resource=None,
                    state=None, since=None, cursor=None, limit=20,
                    maintenance=None, maintenance_check=None):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("INVALID_JOB_LIMIT")
    if project is not None and (not isinstance(project, str) or
                                not PROJECT.fullmatch(project)):
        raise ValueError("INVALID_JOB_PROJECT")
    if resource == "maintenance" and maintenance is None:
        raise ValueError("INVALID_JOB_FILTER")
    maintenance_states = {"ACCEPTED", "LOCAL_RECOVERY_REQUIRED"}
    if state in maintenance_states and maintenance is None:
        raise ValueError("INVALID_JOB_FILTER")
    if resource not in (None, "disposable", "workspace", "remote-wsl", "maintenance"):
        raise ValueError("INVALID_JOB_FILTER")
    if state not in {None, "QUEUED", "RUNNING", *TERMINAL, *maintenance_states}:
        raise ValueError("INVALID_JOB_FILTER")
    if cursor is not None:
        if not isinstance(cursor, str) or len(cursor) > (105 if maintenance is not None else 80):
            raise ValueError("INVALID_JOB_CURSOR")
        stamp, sep, ident = cursor.partition("|")
        if not sep or not re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{64}" if maintenance is not None
                                       else r"[0-9a-f]{32}", ident):
            raise ValueError("INVALID_JOB_CURSOR")
        before = (utc_stamp(stamp), ident)
    else:
        before = None
    check()
    since = utc_stamp(since) if since is not None else None
    rows = ([] if resource == "maintenance" or state in maintenance_states or project == "installation" else
            jobs.list_candidates(actor, resource=resource, state=state, since=since, before=before))
    if maintenance is not None and resource in (None, "maintenance") and project in (None, "installation"):
        from .maintenance import maintenance_records
        try:
            maintenance_check()
        except PermissionError:
            if resource == "maintenance" or project == "installation":
                raise
        else:
            for record in maintenance_records(maintenance.store):
                req = record["request"]
                stamp = utc_stamp(record["updated_at"])
                if ((state is not None and record["state"] != state)
                        or (since is not None and stamp < since)
                        or (before is not None and (stamp, req["id"]) >= before)):
                    continue
                rows.append({"id": req["id"], "resource": "maintenance",
                             "workflow": "maintenance_" + req["action"], "state": record["state"],
                             "created": None, "updated": stamp, "project": "installation",
                             "operation": "maintenance-" + req["action"], "elapsed_seconds": None})
            rows.sort(key=lambda row: (row["created"] or row["updated"], row["id"]), reverse=True)
    visible = []
    for row in rows:
        check()
        if row["resource"] == "maintenance":
            maintenance_check()
            visible.append(row)
            if len(visible) > limit:
                break
            continue
        # Internal capability/fetch records lack the workspace reader contract.
        if row["workflow"] not in {"probe_check", "fixture_package",
                                    "workspace_prepare", "workspace_execute", "remote_wsl_enrollment"}:
            continue
        try:
            jobs.policy.require(actor, "read", row["resource"])
            request = access(row["id"])
        except PermissionError:
            continue
        alias = request.get("project") if isinstance(request, dict) else None
        if project is not None and alias != project:
            continue
        operation = request.get("profile", row["workflow"]) if isinstance(request, dict) else row["workflow"]
        elapsed = (datetime.fromisoformat(row["updated"]) if row["state"] in TERMINAL
                   else datetime.now(timezone.utc)) - datetime.fromisoformat(row["created"])
        visible.append({**row, "project": alias, "operation": operation,
                        "elapsed_seconds": max(0, int(elapsed.total_seconds()))})
        if len(visible) > limit:
            break
    more = len(visible) > limit
    page = visible[:limit]
    # Revalidate all returned rows, not just the last row; on revocation
    # abort the page rather than expose stale authorization or a hidden cursor.
    for row in page:
        check()
        if row["resource"] == "maintenance":
            maintenance_check()
            record = maintenance.lookup(row["id"])
            if record is None or "maintenance-" + record["request"]["action"] != row["operation"]:
                raise PermissionError("DENIED")
            maintenance_check()
            continue
        jobs.policy.require(actor, "read", row["resource"])
        request = access(row["id"])
        alias = request.get("project") if isinstance(request, dict) else None
        operation = request.get("profile", row["workflow"]) if isinstance(request, dict) else row["workflow"]
        if alias != row["project"] or operation != row["operation"]:
            raise PermissionError("DENIED")
    check()
    return {"jobs": page, "next_cursor": ((page[-1]["created"] or page[-1]["updated"]) + "|" + page[-1]["id"]
                                         if more else None), "snapshot": "observed"}


async def measure_wait(seconds, check):
    if type(seconds) is not int or seconds not in MEASUREMENT_SECONDS:
        raise ValueError("INVALID_MEASUREMENT_DURATION")
    check()
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        await asyncio.sleep(min(0.25, max(0, seconds - (time.monotonic() - start))))
        check()
    return {"requested_seconds": seconds, "server_elapsed_seconds": round(time.monotonic()-start, 3),
            "status": "completed", "job_created": False}


async def wait_for_job(read_job, check, seconds, *, max_seconds):
    if type(seconds) is not int or not 0 <= seconds <= max_seconds:
        raise ValueError("WAIT_DURATION_UNAVAILABLE")
    start = time.monotonic()
    while True:
        check()
        result = await asyncio.to_thread(read_job)
        check()
        elapsed = time.monotonic() - start
        if result["state"] in TERMINAL or elapsed >= seconds:
            return {"job": result, "terminal": result["state"] in TERMINAL,
                    "wait_expired": result["state"] not in TERMINAL,
                    "elapsed_seconds": round(elapsed, 3)}
        await asyncio.sleep(min(0.5, max(0, seconds-elapsed)))


def job_access(jobs, actor, job_id, *, workspace, allow_execute):
    """The same live resource boundary for authenticated MCP and owner-local reads."""
    from .workspace_jobs import SupervisedWorkspacePolicy, require_workspace_job
    if type(jobs.policy) is SupervisedWorkspacePolicy:
        with jobs.transaction() as conn:
            row = conn.execute("SELECT resource, workflow FROM jobs WHERE id=? AND principal=?",
                               (job_id, actor)).fetchone()
        if row is None:
            raise PermissionError("DENIED")
        resource, workflow = row["resource"], row["workflow"]
        if (resource, workflow) == ("disposable", "probe_check"):
            return None
        admin = jobs.policy.admin
        if admin is not None:
            from .remote_wsl import RESOURCE, WORKFLOW
            if (resource, workflow) == (RESOURCE, WORKFLOW):
                return admin.access_job(jobs, actor, job_id)
            if (resource, workflow) == (RESOURCE, "codex_capabilities"):
                admin.require(actor)
                return None
    if workspace:
        try:
            return require_workspace_job(jobs, actor, job_id, allow_execute=allow_execute)
        except (PermissionError, OSError, ValueError, TypeError):
            raise PermissionError("DENIED") from None
    return None


def redact_delivery(result):
    payload = result.get("result")
    if isinstance(payload, dict):
        for key in ("qa_delivery_request", "qa_delivery"):
            if key in payload:
                payload[key] = {"state": payload[key].get("state")}
    return result


def browser_authority(verifier):
    """Observation only: tie a receipt to the current local authorization marker."""
    import hashlib
    import json
    from .workos_auth import private_file
    from .github_operational import read_runtime
    if not verifier.enabled():
        raise PermissionError("BROWSER_NOT_AUTHORIZED")
    marker = private_file(verifier.state_dir / "allow-authenticated-probe")
    runtime = read_runtime(verifier.state_dir.parent / "service/runtime.json")
    instance = hashlib.sha256(json.dumps(
        [verifier.issuer, verifier.resource, verifier.subject, verifier.client_id,
         runtime["tunnel"], runtime["tunnel_id"]], sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    return [marker.st_dev, marker.st_ino, marker.st_ctime_ns, instance]


def record_browser_connection(verifier):
    import os
    from .maintenance import save
    invocation = os.environ.get("INVOCATION_ID", "")
    if not re.fullmatch(r"[0-9a-f]{32}", invocation):
        return
    authority = browser_authority(verifier)
    if authority != browser_authority(verifier):
        return
    save(verifier.state_dir / "browser-observation.json", {
        "invocation": invocation, "authority": authority,
        "at": datetime.now(timezone.utc).isoformat()})


def browser_connection(verifier):
    import json
    from .maintenance import private_bytes
    from .lifecycle import systemctl, UNIT
    try:
        authority = browser_authority(verifier)
        data = json.loads(private_bytes(verifier.state_dir / "browser-observation.json", 1024))
        active = systemctl("show", "--property=ActiveState", "--value", UNIT, timeout=5)
        observed = systemctl("show", "--property=InvocationID", "--value", UNIT, timeout=5)
        if (active.returncode or active.stdout.strip() != "active"
                or observed.returncode or not re.fullmatch(r"[0-9a-f]{32}", observed.stdout.strip())
                or data["invocation"] != observed.stdout.strip() or data["authority"] != authority
                or authority != browser_authority(verifier)):
            return None
        stamp = utc_stamp(data["at"])
        if datetime.fromisoformat(stamp) > datetime.now(timezone.utc):
            return None
        return stamp
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None

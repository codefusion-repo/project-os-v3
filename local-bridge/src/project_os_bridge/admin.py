"""Administration of the reviewed local installation and its private evidence."""
import argparse
from contextlib import closing, ExitStack, nullcontext
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from .artifacts import Artifacts
from .core import ID, Jobs, SLOT_LIMIT, STATES, date
from .lifecycle import exclusive_lifecycle, operate, prepared_unit, snapshot, unit_path
from .maintenance import (DiagnosticFailure, DispatchSlotBusy, FLAG, FLAGS, Maintenance,
                          STATES as MAINTENANCE_STATES, DIGEST, TERMINAL, maintenance_records,
                          marker_stamp, request_id, revoke_browser, sync_dir, tui_update_key)
from .methodology import installed_receipt
from .observability import browser_connection
from .private_paths import private_directory, private_file
from .worker import exclusive_worker, recover

BROWSER_ACCESS = FLAGS[0]
RECONNECT_FENCE = b"local-reconnect\n"
ADMIN_ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError)


def marker(state, name, enabled):
    path = state / name
    try:
        if private_file(path).st_size:
            raise PermissionError("Access change already in progress")
    except FileNotFoundError:
        if enabled:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(fd)
    else:
        if not enabled:
            path.unlink()


def cancel_queued(state, actor=None):
    if os.path.lexists(state / "jobs.sqlite3"):
        Jobs(state, create=False).cancel_queued(actor)


def observe_stopped(state):
    if (state / "jobs.sqlite3").is_file():
        jobs = Jobs(state, create=False)
        with exclusive_worker(jobs):
            recover(jobs)


def maintenance_state(maintenance):
    try:
        record = maintenance.current()
        return record["state"] if record else "idle"
    except (OSError, ValueError, TypeError, KeyError):
        return "state_unreadable"


def local_status(root, maintenance):
    private_directory(root)
    state = root / "state"
    private_directory(state)
    result = {"browser_marker": os.path.lexists(state / BROWSER_ACCESS),
              "maintenance_state": maintenance_state(maintenance), "service": None}
    try:
        result["service"] = snapshot(unit_path(root), allow_reload=True)
    except ADMIN_ERRORS:
        pass
    return result


def withdraw(root, maintenance, *, stopping):
    revoke_browser(root)
    result = {"browser_revoked": True, "service": None, "jobs_observed": False}
    state = root / "state"
    try:
        if stopping:
            # Barrier for an already-admitted start or explicit local connect.
            # HTTP can need this lock during shutdown, so release it before stop.
            try:
                with maintenance.locked():
                    revoke_browser(root)
            except (OSError, ValueError):
                # An unavailable maintenance lock cannot admit another start.
                # Still reconcile any native start already queued for this unit.
                pass
            with exclusive_lifecycle(wait=True):
                revoke_browser(root)
                try:
                    result["service"] = operate(unit_path(root), "stop", stop_pending=True)
                finally:
                    cancel_queued(state)
                observe_stopped(state)
                if os.path.lexists(state / "jobs.sqlite3"):
                    jobs = Jobs(state, read_only=True)
                    if jobs.running() or jobs.recovery_count():
                        raise RuntimeError("LOCAL_JOB_QUIESCENCE_UNCONFIRMED")
        else:
            lock = maintenance.locked() if os.path.lexists(root / "service") else nullcontext()
            with lock:
                revoke_browser(root)
                cancel_queued(state)
    except ADMIN_ERRORS:
        result["browser_revoked"] = not os.path.lexists(state / BROWSER_ACCESS)
    else:
        result["jobs_observed"] = True
    return result


def has_reconnect_fence(path):
    try:
        marker_stamp(path, RECONNECT_FENCE)
        return True
    except (OSError, ValueError):
        return False


def reconnect(root, maintenance, expected, *, recover_fence=False):
    from .maintenance_guard import require_no_installation, require_no_local_recovery
    from .service_setup import write_new

    deferred = {"state": "deferred"}
    access = maintenance.state / BROWSER_ACCESS
    token = RECONNECT_FENCE
    with ExitStack() as lifecycle:
        with maintenance.locked():
            lifecycle.enter_context(exclusive_lifecycle())
            require_no_installation(Path(sys.executable))
            require_no_local_recovery(root)
            installed = installed_receipt()
            if installed["sha"] != expected:
                return {**deferred, "reason": "runtime_changed"}
            try:
                maintenance.bound_checkout(installed)
            except ADMIN_ERRORS:
                return {**deferred, "reason": "distribution_unverified"}
            record = maintenance.current()
            if record and record["state"] not in TERMINAL:
                return {**deferred, "reason": "maintenance_pending"}
            unit = prepared_unit(root)
            before = snapshot(unit)
            if before["pending_job"] or before["active"] in ("activating", "deactivating"):
                return {**deferred, "reason": "service_transition"}
            fenced = has_reconnect_fence(access)
            if fenced and not recover_fence:
                return {**deferred, "reason": "reconnect_fenced"}
            if recover_fence and not fenced:
                return {**deferred, "reason": "runtime_changed"}
            try:
                maintenance.idle_jobs(check_schema=True)
            except ADMIN_ERRORS:
                return {**deferred, "reason": "jobs_or_cleanup_unconfirmed"}
            private_directory(access.parent)
            if recover_fence:
                stamp = marker_stamp(access, token)
            elif os.path.lexists(access):
                stamp = marker_stamp(access, b"", replacement=token)
            else:
                # Publish a nonempty fence atomically, without replacing a grant.
                with tempfile.TemporaryDirectory(dir=access.parent, prefix=".reconnect-") as pending:
                    staged = Path(pending) / BROWSER_ACCESS
                    write_new(staged, token)
                    os.link(staged, access, follow_symlinks=False)
                sync_dir(access.parent)
                stamp = marker_stamp(access, token)
        # Admission rechecks the Browser marker under maintenance.locked().
        # Keep the lifecycle lock, but allow HTTP and the worker to drain.
        if before["active"] != "inactive" or recover_fence:
            stopped = operate(unit, "stop")
            if recover_fence and (stopped["active"] != "inactive" or stopped["pending_job"]):
                return {**deferred, "reason": "service_transition"}
        marker_stamp(access, token, stamp=stamp)
        if recover_fence:
            access.unlink()
            sync_dir(access.parent)
            return {"state": "fence_withdrawn"}
        operate(unit, "link")
        operate(unit, "start")
        # Explicit withdrawal removes the marker. Never recreate it here.
        marker_stamp(access, token, stamp=stamp, replacement=b"")
    return {"state": "reconnected"}


def status(root, verifier, maintenance):
    from .diagnostics import Diagnostics

    prepared = os.path.lexists(root / "service")
    result = {"revision": installed_receipt()["sha"], "prepared": prepared}
    if prepared:
        service = operate(prepared_unit(root, allow_fenced=True), "status")
        result.update(service=service, browser_enabled=verifier.enabled(),
                      browser_marker=os.path.lexists(verifier.state_dir / BROWSER_ACCESS),
                      reconnect_fenced=has_reconnect_fence(verifier.state_dir / BROWSER_ACCESS),
                      browser_connection=browser_connection(verifier) if service["active"] == "active" else None,
                      maintenance_enabled=maintenance.enabled(),
                      maintenance_state=maintenance_state(maintenance))
        try:
            jobs = Diagnostics(verifier, root).jobs()
            counts = jobs.get("counts", {})
            result.update(jobs_unverified=service["linked"] and jobs["database"] != "observed",
                          unconfirmed_process_trees=jobs.get("unconfirmed_process_trees", 0),
                          active_jobs=sum(counts.get(key, 0) for key in ("QUEUED", "RUNNING")))
        except ADMIN_ERRORS:
            result["jobs_unverified"] = True
    return result


def monitor_snapshot(state, actor, maintenance):
    jobs, running, unconfirmed = (Jobs(state, read_only=True).monitor(actor)
                                  if os.path.lexists(state / "jobs.sqlite3") else ([], 0, 0))
    for record in maintenance_records(maintenance.store):
        req = record["request"]
        jobs.append({"job_id": req["id"], "type": "maintenance", "state": record["state"],
                     "label": req["action"], "cwd": None, "created_at": date(record["updated_at"]),
                     "started_at": None, "ended_at": None})
    jobs.sort(key=lambda row: (row["created_at"], row["type"], row["job_id"]), reverse=True)
    return {"jobs": jobs, "running": running, "unconfirmed": unconfirmed, "slots": SLOT_LIMIT,
            "states": {"terminal": STATES, "maintenance": sorted(MAINTENANCE_STATES)}}


def monitor_page(state, actor, maintenance, request):
    if (not isinstance(request, dict)
            or set(request) != {"page", "state", "kind", "project", "projects", "activity", "focus"}
            or type(request["page"]) is not int or not 0 <= request["page"] < 2**31
            or request["state"] not in (None, *STATES, *MAINTENANCE_STATES)
            or request["kind"] not in (None, "terminal", "maintenance")
            or type(request["activity"]) is not bool
            or not isinstance(request["projects"], list)
            or not all(isinstance(path, str) and Path(path).is_absolute() and "\0" not in path
                       for path in request["projects"])
            or request["project"] is not None and not isinstance(request["project"], str)):
        raise ValueError("INVALID_MONITOR_PAGE")
    focus = request["focus"]
    if focus is not None and (not isinstance(focus, list) or len(focus) != 2
            or not isinstance(focus[1], str)
            or not ((focus[0] == "terminal" and ID.fullmatch(focus[1]))
                    or (focus[0] == "maintenance" and DIGEST.fullmatch(focus[1])))):
        raise ValueError("INVALID_MONITOR_FOCUS")
    # Activity never enumerates the archived maintenance files. History is
    # explicitly refreshed by the local UI; its exact totals require that scan.
    with maintenance.locked(read_only=True):
        if request["activity"]:
            active = maintenance.current()
            records = [active] if active and active["state"] in {"ACCEPTED", "RUNNING"} else []
        else:
            records = maintenance_records(maintenance.store)
        rows = [{"job_id": record["request"]["id"], "label": record["request"]["action"],
                 "state": record["state"], "created_at": date(record["updated_at"])}
                for record in records]
    if os.path.lexists(state / "jobs.sqlite3"):
        with Jobs(state, read_only=True).transaction(write=False) as conn:
            result = Jobs.monitor_page(conn, actor, rows, **request)
    else:
        # The same query works for maintenance-only installations without
        # creating a database or changing the on-disk contract.
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            result = Jobs.monitor_page(conn, None, rows, **request)
    return {**result, "slots": SLOT_LIMIT,
            "states": {"terminal": STATES, "maintenance": sorted(MAINTENANCE_STATES)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--local-only", action="store_true", help="Read native service status without the runtime")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    service = commands.add_parser("service")
    service.add_argument("operation", choices=("start", "stop", "restart"))
    for action in ("connect", "disconnect"):
        commands.add_parser(action)
    commands.add_parser("reconnect").add_argument("revision")
    commands.add_parser("recover-reconnect").add_argument("revision")
    commands.add_parser("tls-status", help="Observe local CA and server certificate expiry")
    commands.add_parser("renew-tls", help="Renew or finish TLS locally after confirmed stop and quiescence")
    commands.add_parser("audit-status", help="Observe the shared local audit budget")
    commands.add_parser("archive-audit", help="Archive or finish archiving audit locally after quiescence")
    maintain = commands.add_parser("maintenance-access")
    maintain.add_argument("setting", choices=("enable", "disable"))
    commands.add_parser("update-info")
    update_status = commands.add_parser("update-status")
    update_status.add_argument("--id")
    reconcile = commands.add_parser("update-reconcile", help="Resolve an exact local maintenance request")
    reconcile.add_argument("id")
    recover = commands.add_parser("update-recover", help="Recover an interrupted update or rollback with the unit stopped")
    recover.add_argument("id")
    update = commands.add_parser("update-apply")
    update.add_argument("expected_sha")
    update.add_argument("target_sha")
    update.add_argument("wheel")
    update.add_argument("run", type=int)
    update.add_argument("after")
    monitor = commands.add_parser("jobs")
    monitor.add_argument("--cursor", type=int)
    monitor.add_argument("--state", choices=STATES)
    monitor.add_argument("--job")
    monitor.add_argument("--maintenance")
    monitor.add_argument("--snapshot", action="store_true")
    monitor.add_argument("--monitor-page", action="store_true", help="Read one filtered local monitor page from JSON on stdin")
    monitor.add_argument("--stream", choices=("stdout", "stderr"))
    monitor.add_argument("--offset", type=int, default=0)
    logs = commands.add_parser("remove-logs")
    logs.add_argument("job_id")
    artifact = commands.add_parser("remove-artifact")
    artifact.add_argument("artifact_id")
    commands.add_parser("remove-orphan-artifacts")
    detail = commands.add_parser("diagnostics")
    detail.add_argument("section")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if os.getuid() == 0:
            raise PermissionError("An unprivileged operator is required")
        root = args.root
        action = args.action
        stopping = action == "service" and args.operation == "stop"
        prefix = Path(sys.prefix)
        if prefix.name == ".venv" and prefix.parent.name == "local-bridge":
            kit = prefix.parents[1]
        else:
            # The UI's isolated Python can withdraw using distribution source
            # even when the Bridge environment is absent or unusable.
            kit = Path(__file__).resolve().parents[3]
        maintenance = Maintenance(root, kit)
        if action == "disconnect" or stopping:
            result = withdraw(root, maintenance, stopping=stopping)
            print(json.dumps(result))
            if not (result["browser_revoked"] and result["jobs_observed"] and (not stopping or result["service"])):
                parser.exit(1, "LOCAL_WITHDRAWAL_UNCONFIRMED: inspect native status and private Job evidence.\n")
            return
        if args.local_only:
            if action != "status":
                parser.error("--local-only is only for status")
            print(json.dumps(local_status(root, maintenance)))
            return
        if action == "update-status":
            if args.id is not None and not DIGEST.fullmatch(args.id):
                raise ValueError("Invalid maintenance ID")
            with maintenance.locked(read_only=True):
                if args.id:
                    record = maintenance.lookup(args.id)
                    result = maintenance.public_status(record) if record else {"state": "NOT_FOUND"}
                else:
                    active = maintenance.current()
                    record = maintenance.tui_predecessor(active)
                    result = ({**maintenance.public_status(record), "archived": active is None}
                              if record else {"state": "NOT_FOUND"})
                    if active and maintenance.staged_outcome(active) is not None:
                        result["outcome_pending"] = True
                    if (active and active["state"] in TERMINAL
                            and os.path.lexists(maintenance.history_path(active["request"]["id"]))):
                        result["archive_pending"] = True
            print(json.dumps(result, ensure_ascii=True))
            return
        if action == "update-reconcile":
            try:
                result = maintenance.reconcile_local(args.id)
            except ADMIN_ERRORS:
                parser.exit(1, "MAINTENANCE_RECONCILIATION_UNCONFIRMED: check the request status and local evidence.\n")
            print(json.dumps(result, ensure_ascii=True))
            return
        if action == "update-recover":
            result = maintenance.recover_local(args.id)
            print(json.dumps(result, ensure_ascii=True))
            return
        if action in ("tls-status", "renew-tls", "audit-status", "archive-audit"):
            from .local_recovery import archive_audit, audit_status, quiescent
            from .service_setup import renew_tls, tls_status

            if action == "tls-status":
                private_directory(root)
                result = tls_status(root / "service")
            elif action == "audit-status":
                result = audit_status(maintenance)
            else:
                with quiescent(maintenance):
                    result = renew_tls(root / "service") if action == "renew-tls" else archive_audit(maintenance)
            print(json.dumps(result, ensure_ascii=True))
            return

        from .workos_auth import load_config

        verifier = load_config(root / "oauth.json", root / "state")
        if action == "status":
            result = status(root, verifier, maintenance)
        elif action in ("reconnect", "recover-reconnect"):
            result = reconnect(root, maintenance, args.revision, recover_fence=action == "recover-reconnect")
        elif action == "diagnostics":
            import ssl
            from .diagnostics import Diagnostics, SECTIONS

            if args.section not in SECTIONS:
                parser.error("Unknown diagnostic section")
            context = None
            if args.section == "network":
                ca = root / "service" / "ca.pem"
                if os.path.lexists(ca):
                    private_file(ca)
                    context = ssl.create_default_context(cafile=str(ca))
            result = Diagnostics(verifier, root, tls_context=context).collect(args.section)
        elif action == "update-info":
            try:
                result = maintenance.update_info()
            except DiagnosticFailure as exc:
                result = {"state": "unverified", "diagnostic": exc.diagnostic}
        elif action == "update-apply":
            if args.after != "none" and not DIGEST.fullmatch(args.after):
                raise ValueError("Invalid observed maintenance ID")
            key = tui_update_key(args.expected_sha, args.target_sha, args.wheel, args.run, args.after)
            try:
                result = maintenance.submit("update", args.expected_sha, args.target_sha,
                                            args.wheel, args.run, key, authorize=lambda: None,
                                            tui_after=args.after)
            except DispatchSlotBusy:
                result = {"state": "BUSY", "id": request_id(key)}
        elif action == "jobs":
            state = root / "state"
            if args.monitor_page:
                if (args.snapshot or args.job or args.maintenance or args.cursor is not None
                        or args.state or args.stream or args.offset):
                    raise ValueError("Conflicting monitor options")
                # Project paths are private preferences, not process arguments.
                payload = sys.stdin.read(1024 * 1024 + 1)
                if len(payload) > 1024 * 1024:
                    raise ValueError("INVALID_MONITOR_PAGE")
                result = monitor_page(state, verifier.subject, maintenance, json.loads(payload))
            elif args.snapshot:
                # Older installed UIs retain their explicit snapshot contract.
                result = monitor_snapshot(state, verifier.subject, maintenance)
            elif args.maintenance:
                if len(args.maintenance) != 64 or any(ch not in "0123456789abcdef" for ch in args.maintenance):
                    raise ValueError("Invalid maintenance ID")
                record = maintenance.lookup(args.maintenance)
                if record is None:
                    raise ValueError("Maintenance record unavailable")
                result = maintenance.public_status(record)
            elif os.path.lexists(state / "jobs.sqlite3"):
                jobs = Jobs(state, read_only=True)
                result = (jobs.evidence(verifier.subject, args.job, args.stream, args.offset, 8192) if args.job
                          else jobs.list(verifier.subject, {"state": args.state}, args.cursor, 20))
            elif args.job:
                raise ValueError("Database unavailable")
            else:
                result = {"jobs": [], "next_cursor": None}
        elif action in {"remove-logs", "remove-artifact", "remove-orphan-artifacts"}:
            if not sys.stdin.isatty() or input("Remove the selected private evidence [yes/N]? ") != "yes":
                parser.exit(2)
            with maintenance.locked():
                record = maintenance.current()
                if record and record["state"] not in TERMINAL:
                    raise RuntimeError("Maintenance already in progress")
                jobs = Jobs(verifier.state_dir, create=False)
                if action == "remove-logs":
                    jobs.remove_logs(verifier.subject, args.job_id)
                elif action == "remove-artifact":
                    Artifacts(jobs).remove(verifier.subject, args.artifact_id)
                else:
                    Artifacts(jobs).remove_orphans()
            result = {"observed": True}
        else:
            unit = prepared_unit(root)
            with maintenance.locked(), exclusive_lifecycle():
                record = maintenance.current()
                if record and record["state"] not in TERMINAL:
                    raise RuntimeError("Maintenance already in progress")
                if action in ("connect", "service"):
                    from .maintenance_guard import require_no_installation, require_no_local_recovery
                    require_no_installation(Path(sys.executable))
                    require_no_local_recovery(root)
                    Jobs(verifier.state_dir, read_only=True).verify_schema()
                if action == "connect":
                    operate(unit, "link")
                    operate(unit, "start")
                    if not os.path.lexists(verifier.state_dir / BROWSER_ACCESS):
                        cancel_queued(verifier.state_dir, verifier.subject)
                    marker(verifier.state_dir, BROWSER_ACCESS, True)
                elif action == "maintenance-access":
                    marker(verifier.state_dir, FLAG, args.setting == "enable")
                else:
                    if args.operation == "restart":
                        operate(unit, "stop")
                        observe_stopped(verifier.state_dir)
                        operate(unit, "reset-failed")
                    operate(unit, "link")
                    operate(unit, "start")
            result = {"observed": True}
        print(json.dumps(result, ensure_ascii=True))
    except ADMIN_ERRORS:
        parser.exit(1, "LOCAL_ADMIN_UNAVAILABLE: check the private installation and requested operation.\n")


if __name__ == "__main__":
    main()

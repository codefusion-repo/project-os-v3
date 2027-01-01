"""Administration of the reviewed local installation and its private evidence."""
import argparse
from collections import Counter
from heapq import merge
from contextlib import ExitStack, closing, nullcontext
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from .artifacts import Artifacts
from .core import Jobs, SLOT_LIMIT, STATES, check_jobs_files, checkout_scope, date, overlaps, verify_jobs_integrity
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


def verify_stopped_jobs(state):
    """Only after confirmed stop. Recheck integrity even if SQLite already rolled back."""
    jobs = Jobs(state, read_only=True)
    with exclusive_worker(jobs):
        journal = check_jobs_files(jobs.db, recovering=True)
        mode = "rw" if journal else "ro"
        with closing(sqlite3.connect(jobs.db.as_uri() + "?mode=" + mode, uri=True, timeout=3)) as conn:
            conn.execute("BEGIN EXCLUSIVE" if journal else "BEGIN")
            verify_jobs_integrity(conn)
            if journal and os.path.lexists(journal):
                # A small interrupted write can leave a cold journal. Switching
                # back to DELETE lets SQLite retire it without writing job data.
                if conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise RuntimeError("Unexpected SQLite journal mode")
                conn.execute("PRAGMA journal_mode=TRUNCATE")
                conn.execute("PRAGMA journal_mode=DELETE")
            check_jobs_files(jobs.db)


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
                    if result["service"] is not None:
                        verify_stopped_jobs(state)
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


def reconnect(root, maintenance, expected, *, recover_fence=False, operation=None, resource=None):
    from .maintenance_guard import require_no_installation, require_no_local_recovery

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
            if operation == "start-service" and before["active"] not in ("inactive", "failed"):
                return {**deferred, "reason": "service_transition"}
            if operation == "pause" and before["active"] != "active":
                return {**deferred, "reason": "service_transition"}
            fenced = has_reconnect_fence(access)
            if fenced and not recover_fence:
                return {**deferred, "reason": "reconnect_fenced"}
            if recover_fence and not fenced:
                return {**deferred, "reason": "runtime_changed"}
            if operation in ("start", "stop", "grant", "revoke"):
                from .tunnels import select
                verifier = instance_owner(root)
                if operation in ("grant", "revoke"):
                    if resource is None:
                        raise ValueError("Explicit tunnel selection required")
                    grant = operation == "grant"
                    first = grant and not os.path.lexists(access)
                    if first:
                        # Do not resume an old queue on a fresh authorization.
                        maintenance.idle_jobs(check_schema=True)
                    select(root, verifier.resource, resource, browser=grant)
                    if first:
                        marker(maintenance.state, BROWSER_ACCESS, True)
                        sync_dir(maintenance.state)
                    return {"state": "selected"}
                if before["active"] == "active":
                    select(root, verifier.resource, resource, enable=operation == "start")
                    return {"state": "selected"}
                if operation != "start" or before["active"] not in ("inactive", "failed"):
                    return {**deferred, "reason": "service_transition"}
            try:
                maintenance.idle_jobs(check_schema=True)
            except ADMIN_ERRORS:
                return {**deferred, "reason": "jobs_or_cleanup_unconfirmed"}
            private_directory(access.parent)
            if operation == "start":
                select(root, verifier.resource, resource, enable=True, cold=True)
            if recover_fence:
                stamp = marker_stamp(access, token)
            elif os.path.lexists(access):
                stamp = marker_stamp(access, b"", replacement=token)
            else:
                # Only explicit grants can create the marker under these locks.
                stamp = None
        # Admission rechecks the Browser marker under maintenance.locked().
        # Keep the lifecycle lock, but allow HTTP and the worker to drain.
        if before["active"] == "failed" and operation in ("start", "start-service"):
            # A failed unit needs a reset before start. Never turn a stale start into a stop.
            operate(unit, "reset-failed")
        elif before["active"] != "inactive" or recover_fence or operation == "pause":
            stopped = operate(unit, "stop")
            if stopped["active"] != "inactive" or stopped["pending_job"]:
                return {**deferred, "reason": "service_transition"}
        if stamp is not None:
            marker_stamp(access, token, stamp=stamp)
        if recover_fence:
            access.unlink()
            sync_dir(access.parent)
            return {"state": "fence_withdrawn"}
        if operation != "pause":
            operate(unit, "link")
            operate(unit, "start")
        # Explicit withdrawal removes the marker. Never recreate it here.
        if stamp is not None:
            marker_stamp(access, token, stamp=stamp, replacement=b"")
        if operation == "pause":
            return {"state": "paused"}
    return {"state": "started" if operation == "start-service" else "reconnected"}


def status(root, verifier, maintenance):
    from .diagnostics import Diagnostics

    prepared = os.path.lexists(root / "service")
    result = {"revision": installed_receipt()["sha"], "prepared": prepared}
    if prepared:
        service = operate(prepared_unit(root, allow_fenced=True), "status")
        from .tunnels import registered
        global_access = verifier.enabled()
        granted = global_access and any(row["browser"] for row in registered(root, verifier.resource).values())
        result.update(service=service, browser_enabled=granted, browser_global=global_access,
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


def _monitor_projects(queue, actor, filtered):
    from .memory_scope import project_list

    if queue is None:
        return {}, {}, []
    with queue.transaction(write=False) as conn:
        projects = {item["project"]: item["repositories"]
                    for item in project_list(conn, actor) if item["active"]}
        # Resolve Git identities outside the read transaction. Unfiltered pages
        # only need the visible rows, even with a long history of Jobs.
        paths = [row[0] for row in conn.execute(
            "SELECT DISTINCT cwd FROM jobs WHERE principal=?", (actor,))] if projects and filtered else []
    owners = {}
    for name, repositories in projects.items():
        for repository in repositories:
            owners[repository] = name if repository not in owners else ""
    return {name: len(repos) for name, repos in projects.items()}, owners, paths


def _job_projects(paths, owners):
    from .memory_scope import checkout_repository

    if not owners:
        return {}
    roots = {}
    result = {}
    for path in paths:
        if not path or path in result:
            continue
        root = checkout_scope(Path(path))
        if root not in roots:
            try:
                verified = (root / ".git").is_dir() and root.resolve(strict=True) == root
                roots[root] = owners.get(checkout_repository(root), "") if verified else ""
            except (OSError, RuntimeError, ValueError):
                roots[root] = ""
        result[path] = roots[root]
    return result


def monitor_snapshot(state, actor, maintenance, *, page=0, focus=None, kind=None, status=None,
                     activity=False, project=None, include_projects=True, agent=None, origin=None):
    size = 10
    queue = Jobs(state, read_only=True) if os.path.lexists(state / "jobs.sqlite3") else None
    projects, owners, paths = _monitor_projects(queue if include_projects else None, actor, project is not None)
    associations = _job_projects(paths, owners)
    history = []
    for record in (maintenance_records(maintenance.store) if maintenance else ()):
        req = record["request"]
        history.append({"job_id": req["id"], "type": "maintenance", "state": record["state"],
                        "label": req["action"], "cwd": None, "created_at": date(record["updated_at"]),
                        "started_at": None, "ended_at": None})

    def order(row):
        return row["created_at"], row["type"], row["job_id"]

    def matches(row):
        for key, expected in (("agent", agent), ("origin", origin)):
            if expected and (key not in row.keys() or row[key] != expected):
                return False
        if kind and kind != row["type"] or status and status != row["state"]:
            return False
        if activity and row["state"] not in {"QUEUED", "RUNNING", "ACCEPTED"}:
            return False
        return project is None or project == associations.get(row["cwd"], "")

    history.sort(key=order, reverse=True)
    counts = {"terminal": Counter(), "maintenance": Counter()}
    source = queue.monitor(actor) if queue else nullcontext(((), 0, 0, set()))
    # Keep the requested page and current page only. A newly admitted Job
    # may move the focused ID to a different page during a refresh.
    total, current, selected = 0, [], []
    with source as (rows, running, unconfirmed, scopes):
        for row in merge(rows, history, key=order, reverse=True):
            counts[row["type"]][row["state"]] += 1
            if not matches(row):
                continue
            index, offset = divmod(total, size)
            if not offset:
                current = []
            current.append(row)
            if row["job_id"] == focus:
                page = index
            if index == page:
                selected = current
            total += 1
    if not selected:
        selected, page = current, max(0, (total - 1) // size)
    jobs = [dict(row) for row in selected]
    if project is None:
        associations = _job_projects((job["cwd"] for job in jobs), owners)
    for job in jobs:
        job["project"] = associations.get(job["cwd"], "")
        if job["state"] == "QUEUED" and overlaps(checkout_scope(Path(job["cwd"])), scopes):
            job["cwd_overlap"] = True
    return {"jobs": jobs, "projects": projects, "page": page, "total": total, "counts": counts,
            "more": (page + 1) * size < total,
            "running": running, "unconfirmed": unconfirmed, "slots": SLOT_LIMIT,
            "states": {"terminal": STATES, "maintenance": sorted(MAINTENANCE_STATES)}}


def attach_projects(result, queue, actor):
    """Use the same current unambiguous checkout membership as the monitor."""
    rows = [r for r in result.get("jobs", [result]) if r.get("cwd")]
    if rows and "PROJECT_OS_JOB_EVIDENCE" not in os.environ:
        _, owners, _ = _monitor_projects(queue, actor, False)
        names = _job_projects((r["cwd"] for r in rows), owners)
        for row in rows:
            row["project"] = names.get(row["cwd"]) or None
    return result


def local_monitor(root, args):
    from .memory_local import LOCAL, local_state
    if root != Path.home() / ".project-os-bridge" or "PROJECT_OS_JOB_EVIDENCE" in os.environ:
        raise ValueError("INVALID_LOCAL_MONITOR")
    filters = json.loads(sys.stdin.read(1048576)) if args.page else {}
    with exclusive_lifecycle():
        if os.path.lexists(root):
            raise ValueError("INSTANCE_CHANGED")
        state = local_state()
        if args.snapshot:
            return monitor_snapshot(state, LOCAL, None, **filters)
        if not args.job or args.maintenance:
            raise ValueError("JOB_ID_REQUIRED")
        queue = Jobs(state, read_only=True)
        result = queue.evidence(LOCAL, args.job, args.stream, args.offset, 8192)
        return attach_projects(result, queue, LOCAL)


def _memory_project(args, jobs, actor, change):
    """Save the local selection directly. Only revocation prompts for the project name."""
    from . import memory, memory_scope

    if "PROJECT_OS_JOB_EVIDENCE" in os.environ:
        raise ValueError("MEMORY_LOCAL_CONFIRMATION_REQUIRED")
    with jobs.transaction(write=False) as conn:
        if args.operation == "projects":
            return {"projects": memory_scope.project_list(conn, actor)}
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise ValueError("MEMORY_LOCAL_CONFIRMATION_REQUIRED")
        saved = memory_scope.project(conn, actor, args.name)
        # The TUI may have been open before a concurrent edit or revocation.
        expected = getattr(args, "expect_revision", None)
        if expected is not None and expected != (saved["revision"] if saved else 0):
            raise ValueError("MEMORY_PROJECT_CHANGED")
        previous = memory_scope.members(conn, actor, saved["project_id"]) if saved else ()
    removing = args.operation == "unbind"
    if removing and not saved:
        raise ValueError("MEMORY_PROJECT_REQUIRED")
    paths = [] if removing else args.paths or ([] if saved else [Path.cwd()])

    def resolve_paths():
        return tuple(sorted(memory_scope.checkout_repository(path) for path in paths)) or previous

    selected = resolve_paths()
    if expected is not None and paths and selected != tuple(sorted(args.expect_origin)):
        raise ValueError("MEMORY_CHECKOUT_CHANGED")
    with jobs.transaction(write=False) as conn:
        sources = memory.legacy_sources(conn, actor, selected) if not saved else {}
    print(f"Proyecto · {args.name}", file=sys.stderr)
    if previous and selected != previous:
        print("Miembros anteriores · " + ", ".join(previous), file=sys.stderr)
    print("Repositorios · " + ", ".join(selected), file=sys.stderr)
    if removing:
        print("Se revocará el acceso de los agentes y Jobs. Se conserva el historial.", file=sys.stderr)
        print(f"Escribe {args.name} para desactivar o pulsa Intro para cancelar.", file=sys.stderr, flush=True)
        if sys.stdin.readline().strip() != args.name:
            raise ValueError("MEMORY_CANCELLED")

    def apply(jobs):
        if resolve_paths() != selected:
            raise ValueError("MEMORY_CHECKOUT_CHANGED")
        with jobs.transaction() as conn:
            current = memory_scope.project(conn, actor, args.name)
            if current != saved or (not saved and sources != memory.legacy_sources(conn, actor, selected)):
                raise ValueError("MEMORY_PROJECT_CHANGED")
            result = memory_scope.configure_project(conn, actor, args.name, None if removing else selected)
            if sources:
                identity = memory_scope.project(conn, actor, args.name)["project_id"]
                memory.import_legacy(conn, actor, identity, sources)
            return result

    result = change(apply)
    if sources:
        print("Historiales de la 2.8 incorporados. Se conservan los originales.", file=sys.stderr)
        for source, count in sources.items():
            print(f"  {source} · {count} versiones", file=sys.stderr)
    return result


def project_memory(args, actor, state, maintenance=None):
    from . import memory

    def change(operation):
        # An operator can pause between importing memory and preparing the service.
        preparing = maintenance and not os.path.lexists(maintenance.root / "service")
        lock = maintenance.locked() if maintenance else nullcontext()
        with exclusive_lifecycle() if preparing else lock:
            if preparing and (os.path.lexists(maintenance.root / "service") or "PROJECT_OS_JOB_EVIDENCE" in os.environ):
                raise ValueError("MEMORY_PROJECT_CHANGED")
            pending = maintenance and maintenance.current()
            if pending and pending["state"] not in TERMINAL:
                raise ValueError("MAINTENANCE_BUSY_OR_UNCONFIRMED")
            return operation(Jobs(state, create=False))

    jobs = Jobs(state, read_only=True)
    if args.operation in ("projects", "bind", "unbind"):
        return _memory_project(args, jobs, actor, change)

    access = memory.Scope.terminal(jobs, actor, args.repository)
    if args.operation == "scope":
        return {**access.describe(), "revision": access.revision}
    if args.operation == "read":
        options = {key: getattr(args, key) for key in ("query", "depth", "max_tokens", "expand")
                   if getattr(args, key) is not None}
        search = memory.Search(**options) if options else None
        return memory.context(jobs, access, after=args.after, search=search,
                              version=args.version, topic=args.topic, limit=args.limit)
    size = 65536 if args.operation == "suggest" else 8192
    data = sys.stdin.buffer.read(size + 1)
    if len(data) > size:
        raise ValueError("MEMORY_INPUT_LIMIT")
    if args.operation == "suggest":
        excerpts = memory.Excerpts.model_validate_json(data)
        return memory.suggest(jobs, access, excerpts)
    entry = memory.Entry.model_validate_json(data)
    return change(lambda jobs: memory.record(jobs, access, entry, surface="cli"))


def instance_owner(root):
    from .workos_auth import load_config

    return load_config(root / "oauth.json", root / "state")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--local-only", action="store_true", help="Use host-side status or local project memory")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    commands.add_parser("tunnels")
    commands.add_parser("add-tunnel")
    for verb in ("remove", "renew", "rename", "operator"):
        commands.add_parser(verb + "-tunnel").add_argument("resource")
    commands.add_parser("verify-tunnel").add_argument("resource", nargs="?")
    control = commands.add_parser("control-tunnel")
    control.add_argument("revision")
    control.add_argument("operation", choices=("start", "stop", "grant", "revoke"))
    target = control.add_mutually_exclusive_group()
    target.add_argument("resource", nargs="?")
    target.add_argument("--all", dest="targets", nargs="+", metavar="RESOURCE")
    commands.add_parser("pause").add_argument("revision")
    service = commands.add_parser("service")
    service.add_argument("operation", choices=("start", "stop", "restart"))
    for action in ("connect", "disconnect"):
        commands.add_parser(action)
    commands.add_parser("start-service").add_argument("revision")
    commands.add_parser("recover-reconnect").add_argument("revision")
    commands.add_parser("tls-status", help="Observe local CA and server certificate expiry")
    commands.add_parser("renew-tls", help="Renew or finish TLS locally after confirmed stop and quiescence")
    commands.add_parser("audit-status", help="Observe the current local audit size")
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
    recording = commands.add_parser("qa-record")
    recording.add_argument("device", choices=("usb", "emulator"))
    recording.add_argument("package")
    recording.add_argument("seconds", type=int)
    commands.add_parser("qa-helper").add_argument("device", choices=("usb", "emulator"))
    commands.add_parser("qa-recent")
    from . import job_cli
    job_cli.add_commands(commands)
    monitor = commands.add_parser("jobs")
    monitor.add_argument("--cursor", type=int)
    monitor.add_argument("--state", choices=STATES)
    monitor.add_argument("--job")
    monitor.add_argument("--maintenance")
    monitor.add_argument("--snapshot", action="store_true")
    monitor.add_argument("--page", action="store_true", help="Read monitor filters from stdin")
    monitor.add_argument("--stream", choices=("stdout", "stderr"))
    monitor.add_argument("--offset", type=int, default=0)
    logs = commands.add_parser("remove-logs")
    logs.add_argument("job_id")
    artifact = commands.add_parser("remove-artifact")
    artifact.add_argument("artifact_id")
    commands.add_parser("remove-orphan-artifacts")
    memory = commands.add_parser("memory").add_subparsers(dest="operation", required=True)
    read = memory.add_parser("read")
    suggest = memory.add_parser("suggest", help="Preview selected fragments from JSON stdin")
    write = memory.add_parser("write", help="Read one decision or handoff from JSON stdin")
    scope = memory.add_parser("scope", help="Check bound project membership without reading decisions")
    for operation in (read, suggest, write, scope):
        operation.add_argument("repository", nargs="?", help="Optional assertion against the checkout origin")
    memory.add_parser("projects", help="List local projects without their private references")
    bind = memory.add_parser("bind", help="Set verified checkouts or recover a project's Browser Chat reference")
    bind.add_argument("name")
    bind.add_argument("paths", nargs="*", type=Path, metavar="CHECKOUT")
    unbind = memory.add_parser("unbind", help="Disable project access without deleting notes")
    unbind.add_argument("name")
    for action in (bind, unbind):
        action.add_argument("--expect-revision", type=int, help=argparse.SUPPRESS)
    bind.add_argument("--expect-origin", action="append", default=[], help=argparse.SUPPRESS)
    page = read.add_mutually_exclusive_group()
    page.add_argument("--after", type=int)
    page.add_argument("--version", type=int)
    page.add_argument("--topic")
    page.add_argument("--query", help="Rank current notes locally")
    read.add_argument("--expand", action="store_true", default=None,
                      help="Use --query to look for additional corroborated matches")
    read.add_argument("--depth", type=int, help="Follow 0–3 levels with --query (default: adaptive)")
    read.add_argument("--max-tokens", type=int, help="Conservative entry budget with --query")
    read.add_argument("--limit", type=int, help="Default 3 for searches, 10 for other reads")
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
        if action == "terminal-jobs":
            try:
                result = job_cli.execute(args, root, maintenance, instance_owner, enrich=attach_projects)
            except ValueError as exc:
                category = str(exc)
                if not (category.isupper() and len(category) <= 80 and category.replace("_", "").isalnum()):
                    category = "INVALID_JOB_REQUEST"
                parser.exit(2, category + "\n")
            print(json.dumps(result, ensure_ascii=True))
            return
        if action == "memory":
            try:
                if args.local_only:
                    from .memory_local import run_local
                    result = run_local(root, args, project_memory)
                else:
                    owner = instance_owner(root)
                    result = project_memory(args, owner.subject, owner.state_dir, maintenance)
            except ValueError as exc:
                code = str(exc)
                if not (code.isupper() and len(code) <= 80 and code.replace("_", "").isalnum()):
                    code = "INVALID_MEMORY_REQUEST"
                parser.exit(2, code + "\n")
            print(json.dumps(result, ensure_ascii=True))
            return
        if args.local_only:
            if action == "jobs":
                print(json.dumps(local_monitor(root, args), ensure_ascii=True))
                return
            if action != "status":
                parser.error("--local-only requires status, jobs or memory")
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
        if action in ("tls-status", "renew-tls", "audit-status"):
            from .local_recovery import audit_status, quiescent
            from .service_setup import renew_tls, tls_status

            if action == "tls-status":
                private_directory(root)
                result = tls_status(root / "service")
            elif action == "audit-status":
                result = audit_status(maintenance)
            else:
                with quiescent(maintenance):
                    result = renew_tls(root / "service")
            print(json.dumps(result, ensure_ascii=True))
            return

        verifier = instance_owner(root)
        if action == "status":
            result = status(root, verifier, maintenance)
        elif action == "control-tunnel":
            target = tuple(args.targets) if args.targets else args.resource
            result = reconnect(root, maintenance, args.revision, operation=args.operation, resource=target)
        elif action in ("tunnels", "verify-tunnel"):
            from .tunnels import inventory
            service = snapshot(prepared_unit(root))
            active = service["active"] == "active" and not service["pending_job"]
            result = inventory(root, verifier, active, details="PROJECT_OS_JOB_EVIDENCE" not in os.environ,
                               verify=action == "verify-tunnel",
                               target=getattr(args, "resource", None))
        elif action in ("add-tunnel", "renew-tunnel", "rename-tunnel", "remove-tunnel", "operator-tunnel"):
            from .tunnels import add_interactive, change, operator_interactive, select
            try:
                if action == "operator-tunnel":
                    operator_interactive(maintenance, args.resource)
                elif action == "remove-tunnel":
                    change(maintenance, verifier.resource, args.resource)
                elif action == "rename-tunnel":
                    name = input("Nombre local (vacío para usar el ID): ").strip()
                    with maintenance.locked(), exclusive_lifecycle():
                        select(root, verifier.resource, args.resource, name=name)
                else:
                    add_interactive(maintenance, verifier.resource, getattr(args, "resource", None))
            except (EOFError, KeyboardInterrupt):
                parser.exit(1, "Operación cancelada. Consulta los túneles registrados.\n")
            return
        elif action in ("start-service", "recover-reconnect", "pause"):
            result = reconnect(root, maintenance, args.revision, recover_fence=action == "recover-reconnect",
                               operation=action)
        elif action == "service" and args.operation == "restart":
            result = reconnect(root, maintenance, installed_receipt()["sha"])
            if result["state"] != "reconnected":
                raise RuntimeError("Restart deferred")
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
            if args.section == "service" and result.get("status") == "observed":
                from .usage import service_usage
                result["data"]["resources"] = service_usage(root)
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
        elif action in ("qa-record", "qa-recent", "qa-helper"):
            from . import android_sessions
            if "PROJECT_OS_JOB_EVIDENCE" in os.environ:
                raise PermissionError("Local operator required")
            if action == "qa-recent":
                result = android_sessions.recent(Jobs(verifier.state_dir, read_only=True), verifier.subject)
            else:
                try:
                    if action == "qa-helper":
                        result = android_sessions.setup_helper(verifier, maintenance, args.device)
                    else:
                        result = android_sessions.start(verifier, maintenance, args.device, args.package, args.seconds)
                except ValueError as exc:
                    code = str(exc)
                    if not (code.startswith(("ANDROID_", "MAINTENANCE_", "QUEUE_"))
                            and code.isupper() and len(code) <= 80 and code.replace("_", "").isalnum()):
                        raise
                    result = {"error": code}
        elif action == "jobs":
            state = root / "state"
            if args.snapshot:
                filters = json.loads(sys.stdin.read(1048576)) if args.page else {}
                # A Job may inspect the queue, but cannot enumerate the operator's projects.
                filters["include_projects"] = "PROJECT_OS_JOB_EVIDENCE" not in os.environ
                result = monitor_snapshot(state, verifier.subject, maintenance, **filters)
                if args.page:
                    from .usage import service_usage
                    result["resources"] = service_usage(root)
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
                attach_projects(result, jobs, verifier.subject)
                if args.job and result["terminal"] and "PROJECT_OS_JOB_EVIDENCE" not in os.environ:
                    from .android_sessions import summary
                    info = summary(jobs, result, verify=True)
                    if info:
                        result["recording"] = info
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
                if action == "maintenance-access":
                    marker(verifier.state_dir, FLAG, args.setting == "enable")
                else:
                    from .maintenance_guard import require_no_installation, require_no_local_recovery
                    require_no_installation(Path(sys.executable))
                    require_no_local_recovery(root)
                    Jobs(verifier.state_dir, read_only=True).verify_schema()
                    operate(unit, "link")
                    operate(unit, "start")
            result = {"observed": True}
        print(json.dumps(result, ensure_ascii=True))
    except ADMIN_ERRORS:
        parser.exit(1, "LOCAL_ADMIN_UNAVAILABLE: check the private installation and requested operation.\n")


if __name__ == "__main__":
    main()

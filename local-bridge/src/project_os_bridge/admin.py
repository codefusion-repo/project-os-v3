"""Administration of the reviewed local installation and its private evidence."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from .artifacts import Artifacts
from .core import Jobs, STATES
from .diagnostics import Diagnostics, SECTIONS
from .lifecycle import exclusive_lifecycle, operate, prepared_unit
from .maintenance import DiagnosticFailure, FLAG, Maintenance, TERMINAL, maintenance_records, revoke_browser
from .methodology import installed_receipt
from .observability import browser_connection
from .worker import exclusive_worker, recover
from .workos_auth import BROWSER_ACCESS, load_config, private_file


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


def cancel_queued(verifier):
    if (verifier.state_dir / "jobs.sqlite3").is_file():
        Jobs(verifier.state_dir).cancel_queued(verifier.subject)


def observe_stopped(state):
    if (state / "jobs.sqlite3").is_file():
        jobs = Jobs(state)
        with exclusive_worker(jobs):
            recover(jobs)


def status(root, verifier, maintenance):
    prepared = os.path.lexists(root / "service")
    result = {"revision": installed_receipt()["sha"], "prepared": prepared}
    if prepared:
        service = operate(prepared_unit(root, allow_fenced=True), "status")
        jobs = Diagnostics(verifier, root).jobs()
        counts = jobs.get("counts", {})
        try:
            record = maintenance.current()
            state = record["state"] if record else "idle"
        except (OSError, ValueError, TypeError, KeyError):
            state = "state_unreadable"
        result.update(service=service, browser_enabled=verifier.enabled(),
                      browser_marker=os.path.lexists(verifier.state_dir / BROWSER_ACCESS),
                      browser_connection=browser_connection(verifier) if service["active"] == "active" else None,
                      maintenance_enabled=maintenance.enabled(),
                      maintenance_state=state, unconfirmed_process_trees=jobs.get("unconfirmed_process_trees", 0),
                      active_jobs=sum(counts.get(key, 0) for key in ("QUEUED", "RUNNING")))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    service = commands.add_parser("service")
    service.add_argument("operation", choices=("start", "stop", "restart"))
    for action in ("connect", "disconnect"):
        commands.add_parser(action)
    maintain = commands.add_parser("maintenance-access")
    maintain.add_argument("setting", choices=("enable", "disable"))
    commands.add_parser("update-info")
    update = commands.add_parser("update-apply")
    update.add_argument("expected_sha")
    update.add_argument("target_sha")
    update.add_argument("wheel")
    update.add_argument("run", type=int)
    monitor = commands.add_parser("jobs")
    monitor.add_argument("--cursor", type=int)
    monitor.add_argument("--state", choices=STATES)
    monitor.add_argument("--job")
    monitor.add_argument("--stream", choices=("stdout", "stderr"))
    monitor.add_argument("--offset", type=int, default=0)
    logs = commands.add_parser("remove-logs")
    logs.add_argument("job_id")
    artifact = commands.add_parser("remove-artifact")
    artifact.add_argument("artifact_id")
    commands.add_parser("remove-orphan-artifacts")
    detail = commands.add_parser("diagnostics")
    detail.add_argument("section", choices=SECTIONS)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if os.getuid() == 0:
            raise PermissionError("An unprivileged operator is required")
        root = args.root
        action = args.action
        stopping = action == "service" and args.operation == "stop"
        withdrawing = action == "disconnect" or stopping
        if withdrawing:
            revoke_browser(root)
        maintenance = Maintenance(root, Path(sys.prefix).parents[1])
        if stopping:
            # Wait for an already-admitted maintenance start to finish. New
            # starts fail their marker check. Release this lock before stopping
            # the HTTP service so its in-flight requests can exit.
            with maintenance.locked():
                pass
            with exclusive_lifecycle(wait=True):
                try:
                    operate(prepared_unit(root, allow_fenced=True), "stop", stop_pending=True)
                finally:
                    cancel_queued(load_config(root / "oauth.json", root / "state"))
                observe_stopped(root / "state")
            print(json.dumps({"observed": True}))
            return
        verifier = load_config(root / "oauth.json", root / "state")
        if action == "disconnect":
            cancel_queued(verifier)
            result = {"observed": True}
        elif action == "status":
            result = status(root, verifier, maintenance)
        elif action == "diagnostics":
            import ssl
            ca = root / "service" / "ca.pem"
            private_file(ca)
            context = ssl.create_default_context(cafile=str(ca))
            result = Diagnostics(verifier, root, tls_context=context).collect(args.section)
        elif action == "update-info":
            try:
                result = maintenance.update_info()
            except DiagnosticFailure as exc:
                result = {"state": "unverified", "diagnostic": exc.diagnostic}
        elif action == "update-apply":
            key = f"tui-{args.expected_sha}-{args.target_sha}-{args.run}"
            result = maintenance.submit("update", args.expected_sha, args.target_sha,
                                        args.wheel, args.run, key, authorize=lambda: None)
        elif action == "jobs":
            state = root / "state"
            if (state / "jobs.sqlite3").is_file():
                jobs = Jobs(state, read_only=True)
                result = (jobs.evidence(verifier.subject, args.job, args.stream, args.offset, 8192) if args.job
                          else jobs.list(verifier.subject, {"state": args.state}, args.cursor, 20))
            elif args.job:
                raise ValueError("Database unavailable")
            else:
                result = {"jobs": [], "next_cursor": None}
            if not args.job and not args.cursor:
                records = sorted(maintenance_records(maintenance.store), key=lambda record: record["updated_at"], reverse=True)
                result["maintenance"] = [maintenance.public_status(record) for record in records[:10]]
        elif action in {"remove-logs", "remove-artifact", "remove-orphan-artifacts"}:
            if not sys.stdin.isatty() or input("Remove the selected private evidence [yes/N]? ") != "yes":
                parser.exit(2)
            with maintenance.locked():
                record = maintenance.current()
                if record and record["state"] not in TERMINAL:
                    raise RuntimeError("Maintenance already in progress")
                jobs = Jobs(verifier.state_dir)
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
                if action == "connect":
                    operate(unit, "link")
                    operate(unit, "start")
                    if not os.path.lexists(verifier.state_dir / BROWSER_ACCESS):
                        cancel_queued(verifier)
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
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
        parser.exit(1, "LOCAL_ADMIN_UNAVAILABLE: check the private installation and requested operation.\n")


if __name__ == "__main__":
    main()

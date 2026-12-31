"""Operator CLI for the shared terminal queue. No browser or MCP client required."""
import argparse
import os
from pathlib import Path
import sys
import time

from .core import Jobs, STATES
from .lifecycle import exclusive_lifecycle, prepared_unit, snapshot
from .maintenance import TERMINAL
from .memory_local import LOCAL, first_registration, local_state
from .worker import reconcile, run_pending


def add_commands(commands):
    cli = commands.add_parser("terminal-jobs", prog="luchtar jobs", allow_abbrev=False)
    actions = cli.add_subparsers(dest="operation", required=True)
    submit = actions.add_parser("submit", allow_abbrev=False)
    submit.add_argument("--key", required=True)
    submit.add_argument("--label")
    submit.add_argument("--cwd", default=os.getcwd())
    submit.add_argument("--create-cwd", action="store_true", help="Create the final directory at dispatch")
    submit.add_argument("--stdin", action="store_true", help="Read up to 16 KiB of UTF-8 input")
    submit.add_argument("command", nargs=argparse.REMAINDER)
    actions.add_parser("run", help="Drain the standalone queue in the foreground")
    listing = actions.add_parser("list")
    listing.add_argument("--state", choices=STATES)
    listing.add_argument("--label")
    listing.add_argument("--cursor", type=int)
    listing.add_argument("--limit", type=int, default=20)
    for name in ("status", "evidence", "cancel", "reconcile"):
        action = actions.add_parser(name)
        action.add_argument("job_id")
        if name == "status":
            action.add_argument("--wait", type=int, choices=range(31), default=0)
        elif name == "evidence":
            action.add_argument("--stream", choices=("stdout", "stderr"))
            action.add_argument("--cursor", type=int, default=0)
            action.add_argument("--limit", type=int, default=8192)
    return actions


def operate(args, queue, actor):
    if args.operation == "list":
        return queue.list(actor, {"state": args.state, "label": args.label}, args.cursor, args.limit)
    if args.operation == "status":
        deadline = time.monotonic() + args.wait
        while True:
            result = queue.get(actor, args.job_id)
            remaining = deadline - time.monotonic()
            if result["terminal"] or remaining <= 0:
                return {**result, "wait_expired": args.wait > 0 and not result["terminal"]}
            time.sleep(min(0.25, remaining))
    if args.operation == "evidence":
        return queue.evidence(actor, args.job_id, args.stream, args.cursor, args.limit)
    if args.operation == "cancel":
        return queue.cancel(actor, args.job_id)
    if args.operation == "reconcile":
        return reconcile(queue, actor, args.job_id)
    raise ValueError("INVALID_JOB_OPERATION")


def submit(args, queue, actor, payload):
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    return queue.submit(actor, command, args.cwd, args.key, payload, args.label, create_cwd=args.create_cwd)


def execute(args, root, maintenance, owner):
    if "PROJECT_OS_JOB_EVIDENCE" in os.environ:
        raise ValueError("NESTED_JOB_CLI")
    if root != Path.home() / ".project-os-bridge":
        raise ValueError("INVALID_INSTANCE")
    payload = None
    if args.operation == "submit" and args.stdin:
        data = sys.stdin.buffer.read(16385)
        if len(data) > 16384:
            raise ValueError("STDIN_LIMIT")
        payload = data.decode("utf-8")
    read = args.operation in ("list", "status", "evidence")
    if args.local_only:
        # Serialize admission with first registration and adoption. A partial
        # instance must never route the operator to another database.
        with exclusive_lifecycle():
            if os.path.lexists(root):
                raise ValueError("INSTANCE_CHANGED")
            state = local_state()
            if not state.exists():
                if args.operation == "list":
                    return {"jobs": [], "next_cursor": None}
                if args.operation != "submit":
                    raise ValueError("LOCAL_QUEUE_EMPTY")
                def initial_submit(options, actor, directory):
                    return submit(options, Jobs(directory, create=False), actor, payload)

                return first_registration(state, args, initial_submit)
            queue = Jobs(state, read_only=read, create=False)
            if args.operation == "submit":
                return submit(args, queue, LOCAL, payload)
        if args.operation == "run":
            run_pending(queue, enabled=lambda: not os.path.lexists(root))
            return {"pending": bool(queue.list(LOCAL, {"state": "QUEUED"}, None, 1)["jobs"])}
        return operate(args, queue, LOCAL)

    if args.operation == "run":
        raise ValueError("INSTANCE_OWNS_WORKER")
    verifier = owner(root)
    queue = Jobs(verifier.state_dir, read_only=read, create=False)
    if args.operation != "submit":
        return operate(args, queue, verifier.subject)
    # A local request must not restart a stopped service or reopen browser access.
    with maintenance.locked():
        record = maintenance.current()
        if record and record["state"] not in TERMINAL:
            raise ValueError("MAINTENANCE_BUSY_OR_UNCONFIRMED")
        service = snapshot(prepared_unit(root))
        if service["active"] != "active" or service["pending_job"] or not verifier.enabled():
            raise ValueError("WORKER_UNAVAILABLE")
        return submit(args, queue, verifier.subject, payload)

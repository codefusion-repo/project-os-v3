"""Private project memory before the operator configures a Bridge instance."""
from contextlib import nullcontext
import os
from pathlib import Path
import tempfile

from .core import Jobs
from .lifecycle import exclusive_lifecycle
from .private_paths import private_directory

LOCAL = "local"


def local_state():
    state = Path.home() / ".luchtar-memory"
    if any(os.path.lexists(parent / ".git") for parent in (state, *state.parents)):
        raise ValueError("MEMORY_OUTSIDE_GIT_REQUIRED")
    if os.path.lexists(state):
        private_directory(state)
    return state


def first_registration(state, args, execute):
    # Publish the database only after a successful, interactive registration.
    with tempfile.TemporaryDirectory(dir=state.parent, prefix=".luchtar-init-") as folder:
        initial = Path(folder) / "state"
        initial.mkdir(mode=0o700)
        Jobs(initial)
        result = execute(args, LOCAL, initial)
        initial.rename(state)
        return result


def run_local(root, args, execute):
    if root != Path.home() / ".project-os-bridge" or "PROJECT_OS_JOB_EVIDENCE" in os.environ:
        raise ValueError("MEMORY_LOCAL_OPERATOR_REQUIRED")
    # Serialize writes with initial Bridge setup so a change cannot switch operators.
    with exclusive_lifecycle() if args.operation in ("bind", "unbind", "write") else nullcontext():
        if os.path.lexists(root):
            raise ValueError("MEMORY_PROJECT_CHANGED")
        state = local_state()
        if state.exists():
            result = execute(args, LOCAL, state)
        elif args.operation == "bind":
            result = first_registration(state, args, execute)
        elif args.operation == "projects":
            result = {"projects": []}
        else:
            raise ValueError("MEMORY_PROJECT_REQUIRED")
        if args.operation == "bind":
            return {"project": args.name, "active": True}
        if args.operation == "projects":
            result["local"] = True
        return result

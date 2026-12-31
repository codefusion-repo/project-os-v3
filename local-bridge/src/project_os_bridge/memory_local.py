"""Private project memory before the operator configures a Bridge instance."""
from contextlib import nullcontext
import os
import sys
from pathlib import Path
import tempfile

from .core import Jobs, check_idle_jobs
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
    # Publish the database only after the first registration or Job succeeds.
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


def adopt_projects(destination, subject):
    """Initialize only the unpublished instance while holding the lifecycle lock."""
    from . import memory, memory_scope

    state = local_state()
    if not state.exists():
        return
    # Never switch queues while a standalone Job still owns a reservation.
    check_idle_jobs(state)
    with Jobs(state, read_only=True).transaction(write=False) as source:
        projects = memory_scope.project_list(source, LOCAL)
        if not projects:
            return
        prompt = (f"Hay {len(projects)} proyectos locales. ¿Copiar su historial en este equipo para que "
                  "los agentes de terminal y ChatGPT lo compartan? Se conserva el original. "
                  "Pulsa Intro para cancelar el alta. [s/N] ")
        if ("PROJECT_OS_JOB_EVIDENCE" in os.environ or not sys.stdin.isatty()
                or input(prompt).strip().casefold() != "s"):
            raise ValueError("MEMORY_CANCELLED")
        with Jobs(destination).transaction() as target:
            for project in projects:
                name = project["project"]
                # A new registration issues a fresh reference without transferring chat or Job grants.
                memory_scope.configure_project(target, subject, name, project["repositories"])
                if not project["active"]:
                    memory_scope.configure_project(target, subject, name, None)
                old = memory_scope.project(source, LOCAL, name)
                new = memory_scope.project(target, subject, name)
                memory.copy_history(source, memory_scope.history_key(LOCAL, old["project_id"]),
                                    target, memory_scope.history_key(subject, new["project_id"]))

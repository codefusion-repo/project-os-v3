"""Exclusive local worker, one registered harmless handler."""
import fcntl
import os
from contextlib import contextmanager
from pathlib import Path

from .core import Jobs


class WorkerBusy(BlockingIOError):
    """Only an occupied worker lock is a recoverable contention event."""


@contextmanager
def exclusive_worker(jobs: Jobs):
    jobs.probe._check_directory()
    path = jobs.probe.root / "worker.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        jobs.probe._check_file(path)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorkerBusy("Worker lock occupied") from exc
        yield
    finally:
        os.close(fd)


def run_pending(jobs: Jobs, *, enabled=lambda: True, workspace_backend=None):
    """Drain registered jobs sequentially; preserve uncertain effects."""
    if workspace_backend is not None:
        from .execution import WorkspaceWSL
        if type(workspace_backend) is not WorkspaceWSL:
            raise ValueError("DIRECT_WSL_BACKEND_REQUIRED")
    with exclusive_worker(jobs):
        jobs.recover_interrupted()
        if jobs.pending_effects():
            return
        from .workspace_jobs import (SupervisedWorkspacePolicy, load_supervised_workspace_backend,
                                     run_workspace, authorize_request, require_execution_binding)
        from .workspace_preflight import binding_digest
        supervised = type(jobs.policy) is SupervisedWorkspacePolicy
        while enabled():
            backend = workspace_backend
            if supervised:
                try:
                    backend = load_supervised_workspace_backend(jobs.policy)
                except (OSError, ValueError, TypeError, KeyError):
                    backend = None
            if (supervised and "workspace_execute" in jobs.workflows) or (backend is not None and backend.qa_signers):
                from .android_qa import finalize_pending_locked
                finalize_pending_locked(jobs, backend, enabled=enabled)
                if not enabled() or jobs.pending_effects():
                    return
            workspace_contexts = backend.dispatch_contexts() if backend is not None else None
            row = jobs.claim(workspace_contexts=workspace_contexts)
            if row is None:
                return
            if not enabled():
                jobs.finish(row["id"], "BLOCKED", {"reason": "DISPATCH_DISABLED"}, fixture_absent=True,
                            fixture_context=row.get("effect_context"))
                return
            fixture_absent = False
            try:
                if row["workflow"] == "remote_wsl_enrollment":
                    if row["resource"] != "remote-wsl":
                        raise ValueError("Unknown administration resource")
                    state, result = jobs.policy.admin.run(jobs, row, enabled)
                    jobs.finish(row["id"], state, result)
                    continue
                if row["resource"] != "disposable":
                    from .workspace_jobs import workspace_resource
                    if (row["workflow"] not in {"workspace_prepare", "workspace_execute"}
                            or row["resource"] != workspace_resource(jobs.policy)):
                        raise ValueError("Unknown resource")
                if row["workflow"] == "probe_check":
                    result = jobs.probe.read()
                    state = "SUCCEEDED"
                elif row["workflow"] in {"workspace_prepare", "workspace_execute"}:
                    def execution_enabled():
                        try:
                            if not enabled():
                                return False
                            authorize_request(jobs.policy, row["principal"], row["workspace"], execute=True,
                                              request_key=row["request_key"], require_operation=True)
                            if supervised:
                                request = row["workspace"]
                                entry = jobs.policy.project_entry(request["project"], verify=True)
                                return binding_digest(entry, Path(entry["config"]).parent.parent) == request["binding"]
                            return True
                        except (OSError, ValueError, TypeError):
                            return False

                    executor = None
                    if backend is not None:
                        def executor(workspace, claimed, snapshot):
                            request = claimed["workspace"]
                            if supervised:
                                try:
                                    require_execution_binding(backend, request)
                                except PermissionError:
                                    return {"exit_code": 130, "started": False, "cleanup_verified": True,
                                            "execution_id": request["execution_id"],
                                            "reason": "EXECUTION_BINDING_CHANGED"}
                            return backend.execute(workspace, claimed, snapshot, enabled=execution_enabled)
                    state, result = run_workspace(jobs, row, executor=executor)
                    if row.get("effect_context") is not None:
                        evidence = result.get("execution", {})
                        fixture_absent = (evidence.get("cleanup_verified") is True
                                          and evidence.get("effects_reconciled", True) is True)
                        if (result.get("operation") == "codex" and state == "FAILED"
                                and evidence.get("local_execution_released") is True
                                and evidence.get("process_group_stopped") is True
                                and evidence.get("descendants_stopped") is True
                                and evidence.get("checkout_verified") is True
                                and evidence.get("execution_id") == row["workspace"]["execution_id"]
                                and evidence.get("cleanup_verified") is True):
                            # Release the local fence atomically with the FAILED
                            # result. Remote outcome review is still required by
                            # Browser before retrying or transferring that task.
                            fixture_absent = True
                elif row["workflow"] == "fixture_package":
                    from .workspace_fixture import run_package
                    state, result = run_package(jobs, row)
                else:
                    raise ValueError("Unknown handler")
            except Exception as exc:
                from .workspace_jobs import workspace_error_code
                jobs.finish(row["id"], "FAILED", {"error": "HANDLER_FAILED",
                    "error_code": workspace_error_code(exc, "HANDLER_FAILED")})
            else:
                jobs.finish(row["id"], state, result, fixture_absent=fixture_absent,
                            fixture_context=row.get("effect_context"))
            if jobs.pending_effects():
                return

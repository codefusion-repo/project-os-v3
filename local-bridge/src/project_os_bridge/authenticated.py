"""Authenticated MCP tools with explicit local resource gates."""
import argparse
import asyncio
import fcntl
import json
import logging
import stat
from contextlib import contextmanager
from typing import Literal
import os
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from pydantic import StrictBool, StrictInt, StrictStr

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.middleware.cors import CORSMiddleware
from mcp.server.auth.routes import build_resource_metadata_url

from .workos_auth import Verifier, SCOPE, load_config
from .core import Jobs, Policy
from .worker import run_pending, WorkerBusy
from .security import RequestGate, Audit
from .github_fixture import SyntheticGitHubReader
from .github_context import GitHubContext
from .github_operational import GitHubContextAudit, MultiProjectContext, load_operational_provider
from .methodology import installed_context, installed_receipt
from .workos_auth import private_file, private_directory
from .readiness import read_metadata, verify_metadata
from .diagnostics import Diagnostics, Section
from .maintenance import Maintenance
from .workspace_profiles import QA_PROFILES, CODEX_PROFILE
from .observability import (job_access, list_authorized, redact_delivery,
                            wait_for_job, measure_wait, WAIT_LIMIT_SECONDS)


def build_server(verifier, jobs, fixture_reader=None, *, diagnostics=None, github_provider=None, maintenance=None, workspace_candidate=False, workspace_backend=None):
    from .workspace_jobs import SupervisedWorkspacePolicy
    supervised_workspace = type(jobs.policy) is SupervisedWorkspacePolicy
    admin = jobs.policy.admin if supervised_workspace else None
    execution_registered = supervised_workspace or workspace_backend is not None
    if supervised_workspace:
        workflows = {"probe_check", "workspace_prepare", "workspace_execute"}
        if admin is not None:
            from .remote_wsl import WORKFLOW
            if diagnostics is None or type(github_provider) is not MultiProjectContext:
                raise ValueError("Remote administration requires the supervised multi-project service")
            workflows.add(WORKFLOW)
        if (not workspace_candidate or jobs.policy.verifier is not verifier
                or jobs.probe.root != verifier.state_dir
                or jobs.workflows != frozenset(workflows)
                or fixture_reader is not None or workspace_backend is not None):
            raise ValueError("Supervised workspace profile required")
    if execution_registered and not workspace_candidate:
        raise ValueError("Dedicated workspace candidate required")
    if workspace_candidate and not supervised_workspace:
        from .workspace_jobs import local_runtime
        from .execution import WorkspaceWSL
        workflows = {"workspace_prepare"}
        if workspace_backend is not None:
            if type(workspace_backend) is not WorkspaceWSL:
                raise ValueError("Registered backend required")
            workflows.add("workspace_execute")
            workspace_backend.identities()
        if (jobs.workflows != frozenset(workflows) or jobs.probe.root == verifier.state_dir
                or fixture_reader is not None or github_provider is not None
                or maintenance is not None or diagnostics is not None):
            raise ValueError("Dedicated workspace candidate required")
        local_runtime(jobs.probe.root)
    if github_provider is not None and (type(github_provider) not in (GitHubContext, MultiProjectContext) or fixture_reader is not None):
        raise ValueError("Invalid GitHub context configuration")
    methodology_registered = supervised_workspace or type(github_provider) is MultiProjectContext
    methodology_audit = (github_provider.audit if github_provider is not None and github_provider.audit is not None
                         else GitHubContextAudit(verifier.state_dir)) if methodology_registered else None
    delivery = None
    if supervised_workspace and type(github_provider) is MultiProjectContext:
        from .qa_drive_operational import SupervisedDriveDelivery
        delivery = SupervisedDriveDelivery(jobs, github_provider)
    mcp = MCPServer("Project OS authenticated disposable jobs",
                    token_verifier=verifier,
                    # Let AuthSettings preserve the exact path-less issuer string.
                    auth=AuthSettings.model_validate({
                        "issuer_url": verifier.issuer,
                        "resource_server_url": verifier.resource,
                        "required_scopes": [SCOPE],
                        "validate_token_resource": True,
                    }))
    read = ToolAnnotations(read_only_hint=True,open_world_hint=False)
    write = ToolAnnotations(read_only_hint=False,destructive_hint=False,idempotent_hint=True,open_world_hint=False)

    def principal():
        token = get_access_token()
        if not verifier.enabled() or token is None or token.subject != verifier.subject or token.client_id != verifier.client_id or SCOPE not in token.scopes:
            raise PermissionError("DENIED")
        return token.subject

    def workspace_alias(project):
        """Resolve the user-facing spelling without changing the authorized resource."""
        if not supervised_workspace:
            return project, lambda: None
        canonical = jobs.policy.canonical_project(project)
        entry = jobs.policy.project_entry(canonical, verify=True)

        def check_alias():
            if jobs.policy.project_entry(canonical, verify=True) != entry:
                raise PermissionError("DENIED")

        return canonical, check_alias

    @mcp.tool(annotations=read)
    async def health(project: StrictStr | None = None) -> dict:
        """Report authenticated local admission. With a project, report its grants and execution profiles."""
        def collect():
            actor = principal()
            result = {"status":"ready","caller_identity_verified":True,"repository_access":False,"mode":"authenticated-disposable"}
            with jobs.transaction() as conn:
                pending = conn.execute("SELECT 1 FROM fixture_effects e LEFT JOIN jobs j ON j.id=e.job_id "
                                       "WHERE e.resolved_at IS NULL AND (j.state IS NULL OR j.state != 'RUNNING') LIMIT 1").fetchone() is not None
            result["reconciliation_required"] = pending
            if pending:
                result["status"] = "degraded"
            result["installation"] = {"status": "unavailable"}
            if fixture_reader is None or diagnostics is not None:
                try:
                    result["installation"] = {"status": "receipt_observed", **installed_receipt()}
                except (OSError, ValueError, TypeError, RecursionError):
                    pass  # No private paths or exception details.
            if workspace_candidate:
                result["workspace_prepare_registered"] = True
                result["workspace_prepare_available"] = (jobs.policy.available("workspace_prepare") if supervised_workspace else True)
                result["workspace_execution_registered"] = execution_registered
                result["workspace_execution_available"] = False
                if execution_registered:
                    if supervised_workspace:
                        result["workspace_execution_available"] = not pending and jobs.policy.execution_available()
                    else:
                        from .workspace_jobs import local_runtime
                        try:
                            local_runtime(jobs.probe.root)
                            workspace_backend.identities()
                            result["workspace_execution_available"] = not pending
                        except (OSError, ValueError):
                            pass
                    result["workspace_execution_scope"] = ("supervised-local-binding" if supervised_workspace
                                                           else "dedicated-candidate")
            if project is not None:
                if not supervised_workspace:
                    raise PermissionError("DENIED")
                alias, check_alias = workspace_alias(project)
                from .infisical import CREATE, ENROLL, OPS as INFISICAL_OPS, USE
                from .workspace_jobs import WORKSPACE_OPS, load_supervised_workspace_backend
                ops = jobs.policy.current().get(alias, frozenset())
                if not ops:
                    raise PermissionError("DENIED")
                effective = []
                for operation in sorted(WORKSPACE_OPS & ops):
                    try:
                        jobs.policy.require(actor, operation, alias)
                        if operation in INFISICAL_OPS:
                            bindings = jobs.policy.infisical
                            if bindings is None:
                                continue
                            bindings.check_binding(alias)
                            if alias not in bindings.bindings and (operation not in {CREATE, ENROLL}
                                    or bindings.enrollment_policy(alias) is None):
                                continue
                    except (OSError, ValueError):
                        continue
                    effective.append(operation)
                try:
                    backend = load_supervised_workspace_backend(jobs.policy, project=alias)
                except (OSError, ValueError, TypeError, KeyError):
                    backend = None
                check_alias()
                if principal() != actor or jobs.policy.current().get(alias) != ops:
                    raise PermissionError("DENIED")
                routes = (backend.routes if backend is not None else ())
                contexts = backend.dispatch_contexts() if backend is not None else {}
                profiles = sorted(route.split(":", 1)[1] for route in routes
                                  if (not backend.profile_environments(route) and route in contexts)
                                  or (USE in effective and any(
                                      route + ":" + env in contexts for env in backend.profile_environments(route))))
                result["workspace_project"] = {"project": alias, "admitted_grants": effective,
                                               "execution_profiles": profiles}
            if delivery is not None:
                result["qa_delivery_registered"] = True
                result["qa_delivery_available"] = delivery.available(actor)
            if maintenance is not None:
                result["maintenance_registered"] = True
                result["maintenance_authorized"] = maintenance.enabled()
            if admin is not None:
                result["remote_wsl_registered"] = True
                try:
                    admin.require(actor)
                    result["remote_wsl_authorized"] = True
                except PermissionError:
                    result["remote_wsl_authorized"] = False
            if github_provider is not None:
                if type(github_provider) is MultiProjectContext:
                    available = github_provider.available(actor)
                    if principal() != actor:
                        raise PermissionError("DENIED")
                else:
                    available = False
                    for alias in github_provider.reader.repositories:
                        try:
                            github_provider.require(actor, alias)
                            available = True
                            break
                        except PermissionError:
                            continue
                result.update(repository_access=available, github_context_registered=True,
                              repository_access_basis="local_grant_not_upstream_check")
            if methodology_registered:
                result["methodology_context_registered"] = True
            return result

        return await asyncio.to_thread(collect)

    if diagnostics is not None:
        @mcp.tool(annotations=read)
        async def operational_diagnostics(section: Section) -> dict:
            """Read a fixed sanitized operational section; no paths, commands or URLs."""
            actor = principal()
            jobs.policy.require(actor, "diagnostics_read", "host")
            if not diagnostics.enabled():
                raise PermissionError("DENIED")
            # Network diagnostics call the same loopback listener; never block its event loop.
            evidence = await asyncio.to_thread(diagnostics.collect, section)
            if principal() != actor or not diagnostics.enabled():
                raise PermissionError("DENIED")
            jobs.policy.require(actor, "diagnostics_read", "host")
            return evidence

    if maintenance is not None:
        def maintenance_authorized():
            actor = principal()
            jobs.policy.require(actor, "maintenance", "installation")
            token = get_access_token()
            if token.expires_at is None or token.expires_at <= time.time() or not maintenance.enabled():
                raise PermissionError("DENIED")

        # A transient user service, not the MCP worker, performs the operation.
        # The request is durable before dispatch; status is never a replay.
        @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                              idempotent_hint=True, open_world_hint=True))
        async def maintenance_update(expected_sha: StrictStr, target_sha: StrictStr,
                                     wheel_sha256: StrictStr, ci_run_id: StrictInt,
                                     request_key: StrictStr) -> dict:
            """Request an update of the canonical installation to an exact approved main SHA and wheel."""
            maintenance_authorized()
            return await asyncio.to_thread(maintenance.submit, "update", expected_sha,
                                           target_sha, wheel_sha256, ci_run_id, request_key,
                                           authorize=maintenance_authorized)

        @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                              idempotent_hint=True, open_world_hint=False))
        async def maintenance_rollback(expected_sha: StrictStr, target_sha: StrictStr,
                                       wheel_sha256: StrictStr, request_key: StrictStr) -> dict:
            """Restore only the immediately retained, reviewed runtime matching the supplied SHA and digest."""
            maintenance_authorized()
            return await asyncio.to_thread(maintenance.submit, "rollback", expected_sha,
                                           target_sha, wheel_sha256, None, request_key,
                                           authorize=maintenance_authorized)

        @mcp.tool(annotations=read)
        async def maintenance_status(request_key: StrictStr) -> dict:
            """Read the durable result of the specified maintenance request; never dispatch or retry."""
            maintenance_authorized()
            result = await asyncio.to_thread(maintenance.status, request_key)
            maintenance_authorized()
            return result

    @mcp.tool(annotations=write)
    def submit_probe_job(request_key: str) -> dict:
        """Submit the fixed read-only probe_check job; no user commands or paths."""
        return {"job_id":jobs.submit(principal(),"disposable","probe_check",request_key)}

    if workspace_candidate:
        from .workspace_jobs import (submit_workspace, require_workspace_job,
                                      workspace_changes as read_workspace_changes,
                                      workspace_context as read_workspace_context)

        async def submit_workspace_request(project, expected_sha, profile, request_key, *, execute, changes=None, pr=None, preview=False, operation_sha256=None, environment=None):
            actor = principal()
            token = get_access_token()
            canonical = None
            check_alias = lambda: None

            def check():
                if (principal() != actor or token.expires_at is None
                        or token.expires_at <= time.time()):
                    raise PermissionError("DENIED")
                check_alias()

            def submit():
                nonlocal canonical, check_alias
                from .workspace_jobs import execution_snapshot
                try:
                    check()
                    canonical, check_alias = workspace_alias(project)
                    backend = workspace_backend
                    if execute and supervised_workspace:
                        backend = execution_snapshot(jobs.policy, canonical, profile)
                    target = None
                    if supervised_workspace and execute and profile in QA_PROFILES:
                        if delivery is None or pr is None or changes is not None:
                            raise ValueError("QA_DELIVERY_TARGET_REQUIRED")
                        target = delivery.build_target(actor, canonical, expected_sha, pr, check_session=check)
                    elif pr is not None:
                        raise ValueError("QA_DELIVERY_TARGET_INVALID")
                    job = submit_workspace(jobs, actor, canonical, expected_sha, profile,
                                           request_key, authorize=check,
                                           backend=backend if execute else None, changes=changes,
                                           delivery_target=target, preview=preview, operation_sha256=operation_sha256, environment=environment)
                    if preview:
                        check()
                        return job
                    require_workspace_job(jobs, actor, job, allow_execute=execution_registered)
                    check()
                    return {"job_id": job}
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except (OSError, ValueError, TypeError):
                    raise ValueError("WORKSPACE_UNAVAILABLE_OR_INVALID_REQUEST") from None
                except Exception:
                    raise RuntimeError("WORKSPACE_SUBMISSION_FAILED") from None

            return await asyncio.to_thread(submit)

        @mcp.tool(annotations=write)
        async def submit_workspace_job(project: StrictStr, expected_sha: StrictStr,
                                       profile: StrictStr, request_key: StrictStr,
                                       changes: list[dict[str, StrictStr | None]] | None = None) -> dict:
            """Prepare an exact committed revision; bounded text edits require a separate grant."""
            return await submit_workspace_request(project, expected_sha, profile, request_key,
                                                  execute=False, changes=changes)

        if execution_registered:
            @mcp.tool(annotations=write)
            async def submit_workspace_execute(project: StrictStr, expected_sha: StrictStr,
                                               profile: StrictStr, request_key: StrictStr,
                                               changes: list[dict[str, StrictStr | None]] | None = None,
                                               pr: StrictInt | None = None,
                                               operation_sha256: StrictStr | None = None,
                                               environment: Literal["dev", "staging", "prod"] | None = None) -> dict:
                """Queue a registered profile. Operational APK QA requires the producing private PR;
                successful build and signature automatically queue Drive delivery. No arbitrary commands."""
                return await submit_workspace_request(project, expected_sha, profile, request_key,
                                                      execute=True, changes=changes, pr=pr,
                                                      operation_sha256=operation_sha256, environment=environment)

        if supervised_workspace:
            from .infisical import CREATE, ENROLL, PUBLIC_PROFILES, READ, WRITE, InfisicalError

            cloud_read = ToolAnnotations(read_only_hint=True, open_world_hint=True)
            cloud_write = ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                          idempotent_hint=True, open_world_hint=True)

            async def infisical_request(project, operation, perform, *, profile=None):
                denied = {"status": "blocked", "reason": "INFISICAL_DENIED"}
                try:
                    actor = principal()
                except PermissionError:
                    return denied
                token = get_access_token()

                def check():
                    if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                        raise PermissionError("DENIED")
                    check_alias()
                    jobs.policy.require(actor, operation, canonical)
                    if operation in {CREATE, ENROLL} and jobs.policy.current().get(canonical) != grants:
                        raise PermissionError("DENIED")
                    if profile in PUBLIC_PROFILES:
                        jobs.policy.require(actor, profile, canonical)
                    if operation in {CREATE, ENROLL, WRITE}:
                        from .remote_wsl import PENDING_EFFECT
                        with jobs.transaction() as conn:
                            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                            "AND name='remote_wsl_inputs'").fetchone() and conn.execute(
                                    "SELECT 1 FROM remote_wsl_inputs i JOIN jobs j ON j.id=i.job_id "
                                    "WHERE i.project=? AND (j.state='RUNNING' OR (" + PENDING_EFFECT + ")) LIMIT 1",
                                    (canonical,)).fetchone():
                                raise PermissionError("DENIED")

                def invoke():
                    try:
                        nonlocal canonical, check_alias, grants
                        canonical, check_alias = workspace_alias(project)
                        grants = jobs.policy.current().get(canonical)
                        check()
                        bindings = jobs.policy.infisical
                        if bindings is None:
                            return denied
                        def scope(eligible, *, verify):
                            return jobs.policy.enrollment_scope(actor, canonical, eligible, verify=verify)

                        return perform(bindings, canonical, check, scope)
                    except PermissionError:
                        return denied
                    except InfisicalError as exc:
                        if exc.code == "INFISICAL_DENIED":
                            return {"status": "blocked", "reason": "INFISICAL_PROVIDER_DENIED"}
                        return {"status": "blocked", **exc.evidence()}
                    except (OSError, ValueError, TypeError, KeyError):
                        return denied

                canonical = None
                grants = None
                check_alias = lambda: None
                return await asyncio.to_thread(invoke)

            @mcp.tool(annotations=cloud_read)
            async def infisical_context(project: StrictStr, environment: Literal["dev", "staging", "prod"] | None = None) -> dict:
                """Verify the bound dev/QA project and environment and list variable names only."""
                return await infisical_request(project, READ,
                    lambda bindings, canonical, check, _: bindings.inspect(canonical, check, environment=environment))

            @mcp.tool(annotations=cloud_write)
            async def infisical_project(project: StrictStr, action: Literal["enroll", "create"],
                                        environment: Literal["dev", "staging", "prod"] | None = None) -> dict:
                """Prepare a reserved dev/QA project and folders, or verify reader access and enroll it."""
                operation = CREATE if action == "create" else ENROLL

                def perform(bindings, canonical, check, scope):
                    request = bindings.create if action == "create" else bindings.enroll
                    return request(canonical, check, scope=scope, environment=environment)

                return await infisical_request(project, operation, perform)

            @mcp.tool(annotations=cloud_write)
            async def infisical_set_public(project: StrictStr, name: StrictStr, value: StrictStr,
                                           profile: StrictStr | None = None,
                                           environment: Literal["dev", "staging", "prod"] | None = None) -> dict:
                """Set a legacy public variable, or create a new public name for an enrolled build profile."""
                return await infisical_request(
                    project, WRITE, lambda bindings, canonical, check, _: bindings.write_public(canonical, name, value, check, profile=profile, environment=environment),
                    profile=profile)

        if supervised_workspace:
            @mcp.tool(annotations=read)
            async def codex_capabilities(project: StrictStr | None = None, expected_sha: StrictStr | None = None) -> dict:
                """Read the authorized installation Codex catalog; a repository is optional."""
                from .workspace_jobs import local_runtime, project_checkout, binding_digest
                from .worker import exclusive_worker
                from .codex_provider import provider_catalog
                import shutil
                import uuid
                import hashlib
                import json
                from .core import now
                from .workspace_jobs import workspace_resource
                actor = principal()
                token = get_access_token()
                if project is None:
                    if admin is None or expected_sha is not None:
                        raise PermissionError("DENIED")
                    check_alias = lambda: None
                else:
                    if expected_sha is None:
                        raise PermissionError("DENIED")
                    project, check_alias = await asyncio.to_thread(workspace_alias, project)
                def check():
                    if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                        raise PermissionError("DENIED")
                    if project is None:
                        admin.require(actor)
                    else:
                        check_alias()
                        jobs.policy.require(actor, "workspace_execute", project)
                        jobs.policy.require(actor, CODEX_PROFILE, project)
                def collect():
                    with exclusive_worker(jobs):
                        check()
                        if project is None:
                            root = Path("/")
                            env = jobs.policy.installation_toolchain(CODEX_PROFILE)
                            if env is None:
                                return {"capacity": "unavailable", "models": None, "windows": None, "model_windows": None}
                            binding = hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()
                        else:
                            runtime = local_runtime(jobs.probe.root, jobs.policy)
                            entry, root = project_checkout(runtime, jobs.policy, actor, project, expected_sha)
                            binding = binding_digest(entry, root)
                            from .workspace_jobs import execution_snapshot
                            backend = execution_snapshot(jobs.policy, project, CODEX_PROFILE)
                            key = backend.route(CODEX_PROFILE, project)
                            env = dict(backend.toolchains[key])
                        with jobs.transaction() as conn:
                            if conn.execute("SELECT 1 FROM jobs WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone() or conn.execute("SELECT 1 FROM fixture_effects WHERE resolved_at IS NULL LIMIT 1").fetchone():
                                raise ValueError("WORKSPACE_BUSY")
                        executable = shutil.which("codex", path=env["PATH"])
                        if executable is None:
                            return {"capacity": "unavailable", "models": None, "windows": None, "model_windows": None}
                        def enabled():
                            try:
                                check()
                                if project is None:
                                    return jobs.policy.installation_toolchain(CODEX_PROFILE) == env
                                return (execution_snapshot(jobs.policy, project, CODEX_PROFILE).toolchains[key] == env
                                        and binding_digest(entry, root) == binding)
                            except (OSError, ValueError, TypeError, KeyError):
                                return False
                        effect_id, effect_token = uuid.uuid4().hex, uuid.uuid4().hex
                        with jobs.transaction() as conn:
                            if conn.execute("SELECT count(*) FROM jobs").fetchone()[0] >= 10000:
                                raise ValueError("JOB_STORAGE_LIMIT")
                            stamp = now()
                            conn.execute("INSERT INTO jobs(id,principal,resource,workflow,request_key,state,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                                         (effect_id, actor, "remote-wsl" if project is None else workspace_resource(jobs.policy), "codex_capabilities", effect_id, "RUNNING", stamp, stamp))
                            jobs.event(conn, effect_id, "RUNNING")
                            conn.execute("INSERT INTO fixture_effects(job_id,token,context_id) VALUES(?,?,?)", (effect_id, effect_token, binding))
                        result, clean = provider_catalog(executable, root, env, enabled)
                        if not clean:
                            raise ValueError("CODEX_PROBE_UNCERTAIN")
                        # The child has stopped. A revoked grant or changed binding
                        # prevents disclosure, not release of a verified clean effect.
                        try:
                            if project is None:
                                if jobs.policy.installation_toolchain(CODEX_PROFILE) != env:
                                    raise PermissionError("DENIED")
                            else:
                                current, current_root = project_checkout(runtime, jobs.policy, actor, project, expected_sha)
                                if binding_digest(current, current_root) != binding:
                                    raise PermissionError("DENIED")
                            if not enabled():
                                raise PermissionError("DENIED")
                        except (OSError, ValueError, TypeError):
                            jobs.finish(effect_id, "BLOCKED", {"reason": "AUTHORIZATION_OR_BINDING_CHANGED"},
                                        fixture_absent=True, fixture_context=binding)
                            raise PermissionError("DENIED") from None
                        with jobs.transaction() as conn:
                            conn.execute("UPDATE fixture_effects SET resolved_at=? WHERE job_id=? AND token=? AND resolved_at IS NULL", (now(), effect_id, effect_token))
                            jobs.transition(conn, effect_id, "RUNNING", "SUCCEEDED")
                        return result
                try:
                    return await asyncio.to_thread(collect)
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except (OSError, ValueError, TypeError):
                    raise ValueError("CODEX_CAPABILITIES_UNAVAILABLE") from None

        if supervised_workspace:
            @mcp.tool(annotations=read)
            async def preview_workspace_execute(project: StrictStr, expected_sha: StrictStr,
                                                profile: StrictStr, request_key: StrictStr,
                                                changes: list[dict[str, StrictStr | None]] | None = None,
                                                pr: StrictInt | None = None,
                                                environment: Literal["dev", "staging", "prod"] | None = None) -> dict:
                """Present exact registered command plan, impact and evidence; no Job or execution."""
                return await submit_workspace_request(project, expected_sha, profile, request_key,
                                                      execute=True, changes=changes, pr=pr, preview=True, environment=environment)

            @mcp.tool(annotations=write)
            async def submit_codex_job(project: StrictStr, expected_sha: StrictStr,
                                       branch: StrictStr, issue: StrictInt, prompt: StrictStr,
                                       request_key: StrictStr, mode: StrictStr = "auto",
                                       pr: StrictInt | None = None,
                                       target_branch: StrictStr | None = None,
                                       model: StrictStr | None = None,
                                       reasoning_effort: StrictStr | None = None,
                                       target_base_sha: StrictStr | None = None,
                                       operation: StrictStr = "implement") -> dict:
                """Route an authorized implementation or read-only review task to Codex on its existing checkout.
                Select operation implement or review; both reuse the existing Codex authorization.
                An explicit reasoning effort for Codex requires an explicit model.
                Browser mode does not queue anything. No caller executable, environment or shell."""
                from .codex_provider import validate_task, MODES
                actor = principal()
                token = get_access_token()
                project, check_alias = await asyncio.to_thread(workspace_alias, project)
                def check():
                    if (principal() != actor or token.expires_at is None
                            or token.expires_at <= time.time()):
                        raise PermissionError("DENIED")
                    check_alias()
                if mode not in MODES:
                    raise ValueError("INVALID_CODEX_ROUTE")
                await asyncio.to_thread(check)
                if mode != "browser" and reasoning_effort is not None and model is None:
                    return {"executor": "blocked", "reason": "CODEX_MODEL_REQUIRED_FOR_EFFORT",
                            "handoff_verified": False}
                task = validate_task({"mode": "codex" if mode == "browser" else mode,
                                      "issue": issue, "pr": pr, "branch": branch, "prompt": prompt,
                                      **({"operation": operation} if operation != "implement" else {}),
                                      **({"target_branch": target_branch} if target_branch is not None else {}),
                                      **({"target_base_sha": target_base_sha} if target_base_sha is not None else {}),
                                      **({"model": model} if model is not None else {}),
                                      **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})})
                from .workspace_jobs import browser_route, execution_snapshot
                def submit():
                    check()
                    if mode == "browser":
                        return browser_route(jobs, actor, project, expected_sha, task, request_key,
                                             authorize=check)
                    try:
                        jobs.policy.require(actor, "workspace_execute", project)
                        jobs.policy.require(actor, CODEX_PROFILE, project)
                        backend = execution_snapshot(jobs.policy, project, CODEX_PROFILE)
                    except PermissionError:
                        # A revoked previously enrolled profile is not absence.
                        repository_id = jobs.policy.project_entry(project)["repository_id"]
                        if mode == "auto" and (project, repository_id) not in jobs.policy.codex_enrolled:
                            return browser_route(jobs, actor, project, expected_sha, task, request_key,
                                                 authorize=check)
                        return {"executor": "blocked", "reason": "CODEX_GRANT_OR_BINDING_UNAVAILABLE",
                                "handoff_verified": False}
                    try:
                        job = submit_workspace(jobs, actor, project, expected_sha, CODEX_PROFILE,
                                               request_key, authorize=check, backend=backend,
                                               codex_task=task)
                        require_workspace_job(jobs, actor, job, allow_execute=True)
                        check()
                        return {"job_id": job, "executor": "pending"}
                    except (OSError, ValueError, TypeError):
                        raise ValueError("CODEX_SUBMISSION_FAILED") from None
                return await asyncio.to_thread(submit)

        if supervised_workspace:
            @mcp.tool(annotations=write)
            async def recover_codex_job(job_id: StrictStr, expected_head: StrictStr,
                                        expected_status_sha256: StrictStr,
                                        external_effects_reviewed: StrictBool) -> dict:
                """Reconcile a terminal Codex Job after reviewing authorized remote effects.
                Verify durable child cleanup and unchanged checkout; never replay or edit files."""
                from .workspace_jobs import recover_codex_job as recover
                actor = principal()
                token = get_access_token()
                def check():
                    if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                        raise PermissionError("DENIED")
                def run():
                    try:
                        return recover(jobs, actor, job_id, expected_head=expected_head,
                                       expected_status_sha256=expected_status_sha256,
                                       external_effects_reviewed=external_effects_reviewed,
                                       authorize=check)
                    except PermissionError:
                        raise PermissionError("DENIED") from None
                    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                        raise ValueError("CODEX_RECOVERY_UNAVAILABLE") from None
                return await asyncio.to_thread(run)

        @mcp.tool(annotations=read)
        async def workspace_git_status(project: StrictStr, expected_sha: StrictStr) -> dict:
            """Inspect checkout identity, dirty evidence, SHA presence and recent commit IDs."""
            from .workspace_jobs import workspace_git_status as inspect_git
            actor = principal()
            token = get_access_token()
            project, check_alias = await asyncio.to_thread(workspace_alias, project)
            def check():
                if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                    raise PermissionError("DENIED")
                check_alias()
            def collect():
                try:
                    return inspect_git(jobs, actor, project, expected_sha, authorize=check)
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except (OSError, ValueError, TypeError, KeyError):
                    raise ValueError("WORKSPACE_GIT_UNAVAILABLE") from None
            return await asyncio.to_thread(collect)

        @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                             idempotent_hint=False, open_world_hint=True))
        async def workspace_git_fetch(project: StrictStr, expected_sha: StrictStr) -> dict:
            """Fetch the validated origin and verify the requested commit under the worker fence."""
            from .workspace_jobs import workspace_git_fetch as fetch_git
            actor = principal()
            token = get_access_token()
            project, check_alias = await asyncio.to_thread(workspace_alias, project)
            def check():
                if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                    raise PermissionError("DENIED")
                check_alias()
            def fetch():
                try:
                    return fetch_git(jobs, actor, project, expected_sha, authorize=check)
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except (OSError, ValueError, TypeError, KeyError, TimeoutError, subprocess.SubprocessError):
                    raise ValueError("WORKSPACE_FETCH_UNAVAILABLE_RECONCILE_IF_PENDING") from None
            return await asyncio.to_thread(fetch)

        @mcp.tool(annotations=read)
        async def workspace_changes(job_id: StrictStr) -> dict:
            """Read a bounded historical diff of a caller's applied edits, not live files."""
            actor = principal()
            def collect():
                try:
                    result = read_workspace_changes(jobs, actor, job_id,
                                                    allow_execute=execution_registered)
                    if principal() != actor:
                        raise PermissionError("DENIED")
                    return result
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except (OSError, ValueError, TypeError, KeyError):
                    raise ValueError("WORKSPACE_CHANGES_UNAVAILABLE") from None
            return await asyncio.to_thread(collect)

        @mcp.tool(annotations=read)
        async def workspace_context(project: StrictStr, expected_sha: StrictStr,
                                    profile: StrictStr, paths: list[StrictStr],
                                    include_dirty: StrictBool = False) -> dict:
            """Read selected committed text, or with a separate grant, its tracked local diff."""
            actor = principal()
            token = get_access_token()
            project, check_alias = await asyncio.to_thread(workspace_alias, project)
            def collect():
                try:
                    result = read_workspace_context(jobs, actor, project, expected_sha, profile, paths,
                                                    include_dirty=include_dirty)
                    if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                        raise PermissionError("DENIED")
                    check_alias()
                    return result
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except (OSError, ValueError, TypeError, KeyError):
                    raise ValueError("WORKSPACE_CONTEXT_UNAVAILABLE") from None
            return await asyncio.to_thread(collect)

    if delivery is not None:
        @mcp.tool(annotations=write)
        async def deliver_qa_apk(job_id: StrictStr, project: StrictStr, expected_sha: StrictStr,
                                 pr: StrictInt, reconcile_only: StrictBool = False) -> dict:
            """Queue delivery of a finalized QA APK; poll qa_delivery_status.
            Explicit reconciliation uses the same job and reserved remote ID."""
            actor = principal()
            token = get_access_token()
            project, check_alias = await asyncio.to_thread(workspace_alias, project)

            def check():
                if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                    raise PermissionError("DENIED")
                check_alias()

            def execute():
                try:
                    check()
                    return delivery.submit(actor, job_id, project, expected_sha, pr,
                                            check_session=check, reconcile_only=reconcile_only)
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except WorkerBusy:
                    raise RuntimeError("QA_DELIVERY_WORKER_BUSY") from None
                except Exception:
                    # Never expose upstream bodies, upload session URLs or private paths.
                    raise RuntimeError("QA_DELIVERY_UNAVAILABLE; inspect existing job evidence before retry") from None
            return await asyncio.to_thread(execute)

        @mcp.tool(annotations=read)
        async def qa_delivery_status(job_id: StrictStr, project: StrictStr,
                                     expected_sha: StrictStr, pr: StrictInt) -> dict:
            """Return delivery status and verified link only for the authorized current PR."""
            actor = principal()
            token = get_access_token()
            project, check_alias = await asyncio.to_thread(workspace_alias, project)
            def check():
                if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                    raise PermissionError("DENIED")
                check_alias()
            def collect():
                try:
                    return delivery.status(actor, job_id, project, expected_sha, pr, check_session=check)
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except Exception:
                    raise RuntimeError("QA_DELIVERY_STATUS_UNAVAILABLE") from None
            return await asyncio.to_thread(collect)

        @mcp.tool(annotations=read)
        async def qa_delivery_preflight(project: StrictStr, expected_sha: StrictStr, pr: StrictInt) -> dict:
            """Check actual private PR read permission without touching Drive."""
            actor = principal()
            token = get_access_token()
            project, check_alias = await asyncio.to_thread(workspace_alias, project)
            def check():
                if principal() != actor or token.expires_at is None or token.expires_at <= time.time():
                    raise PermissionError("DENIED")
                check_alias()
            def collect():
                try:
                    return delivery.preflight(actor, project, expected_sha, pr, check_session=check)
                except PermissionError:
                    raise PermissionError("DENIED") from None
                except Exception:
                    raise RuntimeError("QA_PR_READ_UNAVAILABLE") from None
            return await asyncio.to_thread(collect)

    def workspace_access(actor, job_id):
        result = job_access(jobs, actor, job_id, workspace=workspace_candidate,
                            allow_execute=execution_registered)
        if principal() != actor:
            raise PermissionError("DENIED")
        return result

    # One long read per service; the remaining HTTP slots and worker remain free.
    wait_slot = asyncio.Lock()

    def live_reader(actor):
        token = get_access_token()
        def check():
            if (principal() != actor or token is None or token.expires_at is None
                    or token.expires_at <= time.time()):
                raise PermissionError("DENIED")
        return check

    if admin is not None:
        from .remote_wsl import DIGEST, RESOURCE, SCRIPT, WORKFLOW
        from .core import QueueLimitError

        async def admin_call(perform):
            try:
                actor = principal()
            except PermissionError:
                raise ToolError("DENIED") from None
            check = live_reader(actor)
            token = get_access_token()

            def invoke():
                try:
                    check()
                    result = perform(actor, check, token.expires_at)
                    check()
                    return result
                except PermissionError:
                    raise ToolError("DENIED") from None
                except QueueLimitError:
                    raise ToolError("REMOTE_WSL_QUEUE_OR_RECONCILIATION_REQUIRED") from None
                except Exception:
                    raise ToolError("REMOTE_WSL_REQUEST_BLOCKED_OR_UNAVAILABLE") from None

            return await asyncio.to_thread(invoke)

        @mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
        async def remote_wsl_status(project: StrictStr | None = None, job_id: StrictStr | None = None) -> dict:
            """Observe installation readiness, or an approved enrollment and its Job receipts."""
            return await admin_call(lambda actor, check, _: admin.status(jobs, actor, project, check, job_id))

        @mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
        async def infisical_resource_status(project_id: StrictStr | None = None,
                                             environment: Literal["dev", "staging", "prod"] | None = None,
                                             path: StrictStr | None = None,
                                             project_name: StrictStr | None = None) -> dict:
            """Verify a native project ID or discover one exact name/slug; optional authorized folder probe."""
            if ((project_id is None) == (project_name is None) or (environment is None) != (path is None)
                    or (project_name is not None and environment is not None)):
                raise ToolError("DENIED")
            target = {"project_name": project_name} if project_name is not None else {"project_id": project_id}
            if environment is not None:
                target.update(environment=environment, path=path)
            return await admin_call(lambda actor, check, _: admin.infisical_status(actor, target, check))

        if maintenance is not None:
            from .notifications import installation_receipts

            @mcp.tool(annotations=read)
            async def resend_installation_status(request_id: StrictStr) -> dict:
                """Read receipt states for an authorized terminal maintenance event in the existing installation scope."""
                def observe(actor, check, _):
                    if not DIGEST.fullmatch(request_id):
                        raise PermissionError("DENIED")

                    def current():
                        check()
                        admin.require(actor)

                    return installation_receipts(jobs, actor, maintenance, request_id, current)

                return await admin_call(observe)

        @mcp.tool(annotations=read)
        async def preview_remote_wsl(project: StrictStr, request_key: StrictStr,
                                     continue_from: StrictStr | None = None,
                                     enroll_infisical: StrictBool = False,
                                     environment: Literal["dev", "staging", "prod"] | None = None) -> dict:
            """Derive a preview from existing authority. No local plan or Job is created."""
            return await admin_call(lambda actor, _, __: admin.preview(
                actor, project, request_key, continue_from, enroll_infisical=enroll_infisical, environment=environment))

        @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                            idempotent_hint=True, open_world_hint=True))
        async def submit_remote_wsl(project: StrictStr, script: Literal["wsl-enrollment-v1"],
                                    script_sha256: StrictStr, operation_sha256: StrictStr,
                                    request_key: StrictStr, ctx: Context,
                                    continue_from: StrictStr | None = None,
                                    enroll_infisical: StrictBool = False,
                                     environment: Literal["dev", "staging", "prod"] | None = None) -> dict:
            """Queue one authorized operation within existing grants. Same key returns the original Job."""
            params = ctx.request_context.params or {}
            arguments = params.get("arguments", {})
            expected = {"project", "script", "script_sha256", "operation_sha256", "request_key"}
            if continue_from is not None:
                expected.add("continue_from")
            if "enroll_infisical" in arguments:
                expected.add("enroll_infisical")
            if environment is not None:
                expected.add("environment")
            if set(arguments) != expected:
                raise ToolError("INVALID_REMOTE_WSL_ARGUMENTS")

            def submit(actor, check, expires):
                canonical = admin.resolve(actor, project)
                with jobs.transaction() as conn:
                    existing = conn.execute(
                        "SELECT i.request FROM remote_wsl_inputs i JOIN jobs j ON j.id=i.job_id "
                        "WHERE j.principal=? AND j.resource=? AND j.request_key=?",
                        (actor, RESOURCE, request_key)).fetchone()
                request = (json.loads(existing["request"]) if existing is not None else
                           admin.request(actor, canonical, request_key, continue_from,
                                         enroll_infisical=enroll_infisical, environment=environment))
                if (script != SCRIPT or request["script_sha256"] != script_sha256
                        or request["operation_sha256"] != operation_sha256
                        or request["project"] != canonical or request["enroll_infisical"] != enroll_infisical
                        or request.get("continue_from") != continue_from or request.get("environment") != environment):
                    raise PermissionError("DENIED")
                check()
                ident = jobs.submit(actor, RESOURCE, WORKFLOW, request_key, admin=request, expires=expires)
                return {"job_id": ident, "project": canonical}
            return await admin_call(submit)

        @mcp.tool(annotations=write)
        async def reconcile_remote_wsl(job_id: StrictStr) -> dict:
            """Observe local targets and reconcile an interrupted enrollment without replay."""
            return await admin_call(lambda actor, check, _: admin.reconcile(jobs, actor, job_id, check))

    @mcp.tool(annotations=read)
    async def list_jobs(project: StrictStr | None = None, resource: StrictStr | None = None,
                        state: StrictStr | None = None, since: StrictStr | None = None,
                        cursor: StrictStr | None = None, limit: StrictInt = 20) -> dict:
        """List authorized Jobs with bounded metadata, filters and keyset pagination."""
        actor = principal()
        check_session = live_reader(actor)
        project, check_alias = (None, lambda: None)
        if project is not None:
            project, check_alias = await asyncio.to_thread(workspace_alias, project)

        def check():
            check_session()
            check_alias()

        def access(job_id):
            check()
            return workspace_access(actor, job_id)
        return await asyncio.to_thread(list_authorized, jobs, actor, access, check,
                                       project=project, resource=resource, state=state,
                                       since=since, cursor=cursor, limit=limit)

    @mcp.tool(annotations=read)
    async def measure_mcp_wait(seconds: StrictInt) -> dict:
        """Bounded transport timing experiment; no Job, execution or external effect."""
        check = live_reader(principal())
        if wait_slot.locked():
            raise ValueError("WAIT_SLOT_BUSY")
        async with wait_slot:
            return await measure_wait(seconds, check)

    @mcp.tool(annotations=read)
    async def wait_job(job_id: StrictStr, timeout_seconds: StrictInt = 0) -> dict:
        """Read existing Job with a bounded wait of 0–90 seconds; never cancel or replay."""
        actor = principal()
        check = live_reader(actor)
        def read_job():
            check()
            workspace_access(actor, job_id)
            result = jobs.get(actor, job_id)
            workspace_access(actor, job_id)
            check()
            return redact_delivery(result)
        if wait_slot.locked() and timeout_seconds:
            raise ValueError("WAIT_SLOT_BUSY")
        if timeout_seconds:
            async with wait_slot:
                return await wait_for_job(read_job, check, timeout_seconds,
                                          max_seconds=WAIT_LIMIT_SECONDS)
        return await wait_for_job(read_job, check, timeout_seconds,
                                  max_seconds=WAIT_LIMIT_SECONDS)

    @mcp.tool(annotations=read)
    def get_job_status(job_id: str) -> dict:
        """Read the caller's disposable job result."""
        actor = principal()
        workspace_access(actor, job_id)
        result = jobs.get(actor, job_id)
        workspace_access(actor, job_id)
        return redact_delivery(result)

    @mcp.tool(annotations=read)
    def get_job_evidence(job_id: str) -> dict:
        """Read the caller's persisted result and transitions; never execute a job."""
        actor = principal()
        workspace_access(actor, job_id)
        result = jobs.evidence(actor, job_id)
        workspace_access(actor, job_id)
        return redact_delivery(result)

    @mcp.tool(annotations=write)
    def cancel_job(job_id: str) -> dict:
        """Cancel a caller-owned queued Job, including a workspace Job after resource revocation."""
        actor = principal()
        try:
            workspace_access(actor, job_id)
            return {"cancelled": jobs.cancel(actor, job_id)}
        except PermissionError:
            # This path only changes a queued row owned by the authenticated
            # caller. It gives no read access or authority over a running Job.
            live_reader(actor)()
            return {"cancelled": jobs.cancel(actor, job_id, queued_workspace_only=True)}

    if fixture_reader is not None:
        @mcp.tool(annotations=read)
        def github_fixture_context(numbers: list[int]) -> dict:
            """Aggregate synthetic issue fixtures only; never contacts GitHub."""
            return fixture_reader.batch_issues(principal(), "disposable", numbers)

    if github_provider is not None:
        @mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
        async def github_context(project: StrictStr, numbers: list[StrictInt],
                                 agents_revision: StrictStr | None = None) -> dict:
            """Read bounded issues and optionally committed AGENTS.md at an exact SHA; untrusted data."""
            def execute():
                def observe(outcome):
                    if github_provider.audit is not None:
                        try:
                            github_provider.audit.record(outcome)
                        except (OSError, ValueError):
                            raise RuntimeError("GITHUB_AUDIT_UNAVAILABLE") from None

                observe("admitted")
                try:
                    actor = principal()
                    token = get_access_token()
                    provider = (github_provider.open_project(actor, project)[0]
                                if type(github_provider) is MultiProjectContext else github_provider)
                    repo = provider.require(actor, project)

                    def check_session():
                        # The legacy reader also uses its own ThreadPoolExecutor.
                        # Its threads have no MCP request ContextVar; use only
                        # this request's already authenticated token and live gate.
                        if (not verifier.enabled() or token.subject != actor
                                or actor != verifier.subject or token.client_id != verifier.client_id
                                or SCOPE not in token.scopes or token.expires_at is None
                                or token.expires_at <= time.time()):
                            raise PermissionError("DENIED")

                    check_session()
                    evidence = provider.read(actor, project, numbers, check_session=check_session,
                                             agents_revision=agents_revision)
                    check_session()
                    if principal() != actor or provider.require(actor, project) != repo:
                        raise PermissionError("DENIED")
                except PermissionError:
                    observe("denied")
                    raise PermissionError("DENIED") from None
                except (TypeError, ValueError):
                    observe("failed")
                    raise ValueError("INVALID_CONTEXT_REQUEST") from None
                except Exception:
                    observe("failed")
                    raise RuntimeError("GITHUB_CONTEXT_FAILED") from None
                observe("complete" if evidence["complete"] else "partial")
                try:
                    check_session()
                    if principal() != actor or provider.require(actor, project) != repo:
                        raise PermissionError("DENIED")
                except PermissionError:
                    observe("denied")
                    raise
                return evidence

            return await asyncio.to_thread(execute)


    if methodology_registered:
        @mcp.tool(annotations=read)
        async def methodology_context(workflow: StrictStr, skills: list[StrictStr], templates: list[StrictStr],
                                      expected_revision: StrictStr | None = None) -> dict:
            """Read only the universal methodology from the reviewed installation."""
            def execute():
                def observe(outcome):
                    try:
                        methodology_audit.record(outcome, event="methodology_context")
                    except (OSError, ValueError):
                        raise RuntimeError("METHODOLOGY_AUDIT_UNAVAILABLE") from None

                observe("admitted")
                try:
                    actor = principal()
                    token = get_access_token()

                    def check_installation():
                        if (principal() != actor or token.expires_at is None
                                or token.expires_at <= time.time()):
                            raise PermissionError("DENIED")

                    check_installation()
                    result = installed_context(workflow, skills, templates, expected_revision)
                    check_installation()
                    observe("complete")
                    check_installation()
                    return result
                except PermissionError:
                    observe("denied")
                    raise PermissionError("DENIED") from None
                except (OSError, ValueError, TypeError):
                    observe("failed")
                    raise ValueError("METHODOLOGY_UNAVAILABLE_OR_INVALID_SELECTION") from None
                except Exception:
                    observe("failed")
                    raise RuntimeError("METHODOLOGY_CONTEXT_FAILED") from None

            return await asyncio.to_thread(execute)

    return mcp


class LocalAuthorizationMiddleware:
    """Deny authenticated requests without issuing an OAuth challenge."""
    def __init__(self, app, verifier, *, observe_browser=False):
        self.app = app
        self.verifier = verifier
        self.observe_browser = observe_browser

    async def __call__(self, scope, receive, send):
        # AuthenticationMiddleware has already verified the bearer token.
        if (scope["type"] == "http" and scope["path"] == "/mcp"
                and isinstance(scope.get("user"), AuthenticatedUser)):
            if not self.verifier.enabled():
                response = JSONResponse({"error": "local_access_revoked"}, status_code=403)
                await response(scope, receive, send)
                return
            if self.observe_browser:
                from .observability import record_browser_connection
                try:
                    await asyncio.to_thread(record_browser_connection, self.verifier)
                except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                    logging.getLogger(__name__).warning("Browser connection observation unavailable")
        await self.app(scope, receive, send)


def build_http_app(verifier, jobs, fixture_reader=None, *, audit=None, limit=120, diagnostics=None, github_provider=None, maintenance=None, workspace_candidate=False, workspace_backend=None):
    """Use the same authenticated ASGI stack in production and HTTP tests."""
    server = build_server(verifier, jobs, fixture_reader, diagnostics=diagnostics, github_provider=github_provider, maintenance=maintenance, workspace_candidate=workspace_candidate, workspace_backend=workspace_backend)
    app = server.streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=65536,
        host="127.0.0.1",
    )
    # MCP authorization (SEP-2207): offline_access is negotiated with the
    # authorization server, not advertised as a protected-resource scope.
    # Preserve the SDK's canonical metadata handler (including CORS/cache)
    # and reuse its exact ASGI endpoint for the fixed tunnel aliases.
    prefix = "/.well-known/oauth-protected-resource"
    canonical = build_resource_metadata_url(server.settings.auth.resource_server_url).path
    routes = app.router.routes
    matches = [route for route in routes if getattr(route, "path", None) == canonical]
    if (len(matches) != 1 or not isinstance(matches[0], Route)
            or not isinstance(matches[0].endpoint, CORSMiddleware)
            or matches[0].methods != {"GET", "HEAD", "OPTIONS"}):
        raise RuntimeError("Unexpected SDK protected resource metadata route")
    metadata_route = matches[0]
    for path in (prefix, prefix + "/mcp"):
        if path == canonical:
            continue
        if any(getattr(route, "path", None) == path for route in routes):
            raise RuntimeError("Unexpected protected resource metadata alias")
        routes.append(Route(path, endpoint=metadata_route.endpoint,
                            methods=list(metadata_route.methods)))

    # SDK v2.3.0 authenticates before routing. Insert the local policy gate
    # immediately after that middleware; fail closed if the stack changes.
    positions = [i for i, m in enumerate(app.user_middleware)
                 if m.cls is AuthenticationMiddleware]
    if len(positions) != 1:
        raise RuntimeError("Expected exactly one authentication middleware")
    from .workspace_jobs import SupervisedWorkspacePolicy
    app.user_middleware.insert(positions[0] + 1,
                               Middleware(LocalAuthorizationMiddleware, verifier=verifier,
                                          observe_browser=type(jobs.policy) is SupervisedWorkspacePolicy
                                          and fixture_reader is None))
    # Outer gate limits all HTTP requests, including malformed tokens before JWKS.
    # No reliance on client-controlled IP headers.
    app.add_middleware(RequestGate, audit=audit or Audit(jobs.probe.root), limit=limit)
    return app


def tls_options(cert, key):
    """Validate the optional local TLS pair before starting any worker."""
    if cert is None and key is None:
        return {}
    if cert is None or key is None:
        raise ValueError("TLS certificate and key must be supplied together")
    for path in (cert, key):
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ValueError("Canonical TLS paths required")
        private_file(path)
    # Validate the pair before Uvicorn starts. Do not read key material into logs.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key), password=lambda: "")
    return {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}


@contextmanager
def exclusive_http_service(root):
    """One HTTP process per private state, across different port numbers."""
    private_directory(root)
    fd = os.open(root / "http-service.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077:
            raise PermissionError("Unsafe HTTP service lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def serve_with_worker(server, jobs, verifier, *, readiness=None, workspace_backend=None, github_provider=None,
                      maintenance=None):
    """Stop HTTP on infrastructure failure; preserve in-flight cleanup on shutdown."""
    from .workspace_jobs import SupervisedWorkspacePolicy
    supervised = type(jobs.policy) is SupervisedWorkspacePolicy
    if supervised:
        if (workspace_backend is not None or readiness is None
                or jobs.probe.root != verifier.state_dir or jobs.policy.verifier is not verifier):
            raise ValueError("Supervised workspace backend required")
    elif workspace_backend is not None:
        from .execution import WorkspaceWSL
        from .workspace_jobs import local_runtime
        if (type(workspace_backend) is not WorkspaceWSL or readiness is None
                or jobs.workflows != {"workspace_prepare", "workspace_execute"}
                or jobs.probe.root == verifier.state_dir):
            raise ValueError("Dedicated workspace backend required")
        local_runtime(jobs.probe.root)
        workspace_backend.identities()
    delivery_worker = None
    if supervised and type(github_provider) is MultiProjectContext:
        from .qa_drive_operational import SupervisedDriveDelivery
        from .qa_drive_queue import recover, process_one
        delivery_worker = SupervisedDriveDelivery(jobs, github_provider)
    # The existing service cycle observes durable terminal events; optional
    # notification failures must never stop HTTP or alter a Job.
    notifications = None
    stop = threading.Event()
    failed = threading.Event()
    notification_ready = threading.Event()

    def stopping():
        return stop.is_set() or server.should_exit

    if maintenance is not None or type(jobs.policy) is SupervisedWorkspacePolicy:
        from .notifications import NotificationSender
        notifications = NotificationSender(jobs, verifier.subject,
                                           lambda: verifier.enabled() and not stopping(),
                                           delivery_link=delivery_worker.notification_link if delivery_worker is not None else None)

    def worker():
        try:
            # Never execute queued work before Uvicorn has bound its listener.
            while not server.started:
                if stopping() or stop.wait(0.05):
                    return
            if readiness is not None:
                deadline = time.monotonic() + 30
                while not stopping():
                    if time.monotonic() >= deadline:
                        raise RuntimeError("TLS_READINESS_TIMEOUT")
                    try:
                        readiness()
                        break
                    except OSError:
                        stop.wait(0.25)
            if delivery_worker is not None:
                recover(jobs)
            notification_ready.set()
            while not stopping():
                try:
                    if verifier.enabled():
                        run_pending(jobs, enabled=lambda: verifier.enabled() and not stopping(),
                                    workspace_backend=workspace_backend)
                        if delivery_worker is not None and not jobs.pending_effects():
                            process_one(jobs, delivery_worker,
                                        enabled=lambda: verifier.enabled() and not stopping())
                    # Existing worker and admission fences still block uncertain effects.
                    # Do not take authenticated read access offline.
                except WorkerBusy:
                    # Another exclusive worker owns the disposable queue.
                    pass
                stop.wait(0.5)
        except Exception:
            # Never log exceptions containing local paths or credentials.
            failed.set()
            stop.set()
            server.should_exit = True

    thread = threading.Thread(target=worker, daemon=False)
    # A single bounded I/O task in this service, independent of job dispatch.
    mail_thread = (threading.Thread(target=notifications.run,
                   args=(notification_ready, stop, stopping), daemon=False)
                   if notifications is not None else None)
    thread.start()
    if mail_thread is not None:
        mail_thread.start()
    try:
        server.run()
    finally:
        stop.set()
        # Let a registered fixture finish cleanup before exiting.
        thread.join()
        if mail_thread is not None:
            mail_thread.join()
    if failed.is_set():
        raise RuntimeError("DISPOSABLE_WORKER_FAILED")
    if not server.started:
        raise RuntimeError("HTTP_STARTUP_FAILED")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config",required=True,type=Path)
    parser.add_argument("--state-dir",required=True,type=Path)
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--tls-cert", type=Path, help="Private local PEM certificate")
    parser.add_argument("--tls-key", type=Path, help="Private local PEM key")
    parser.add_argument("--supervised-ca", type=Path, help="Require verified loopback TLS metadata before worker dispatch")
    parser.add_argument("--project-config", type=Path, help="Legacy local project configuration for GitHub context")
    parser.add_argument("--github-projects", action="store_true", help="Use locally authorized projects in the existing private service configuration")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        tls = tls_options(args.tls_cert, args.tls_key)
    except (OSError, ValueError):
        parser.error("Invalid private TLS certificate/key configuration")
    verifier = load_config(args.config, args.state_dir)
    readiness = None
    diagnostics = None
    if args.supervised_ca is not None:
        if not tls or not args.supervised_ca.is_absolute() or args.supervised_ca.resolve(strict=True) != args.supervised_ca:
            parser.error("Supervised readiness requires canonical private TLS configuration")
        private_file(args.supervised_ca)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=str(args.supervised_ca))
        readiness = lambda: verify_metadata(read_metadata(context, args.port), verifier)
        root = args.config.parent
        if (args.port == 8765
                and args.config == root / "oauth.json" and args.state_dir == root / "state"
                and args.supervised_ca == root / "service" / "ca.pem"
                and args.tls_cert == root / "service" / "server.pem"
                and args.tls_key == root / "service" / "server-key.pem"):
            diagnostics = Diagnostics(verifier, root, tls_context=context)
    if os.getuid()==0 or os.path.lexists(args.state_dir/"local-fixture-mode"):
        parser.error("Unprivileged dedicated HTTP state required")
    with exclusive_http_service(args.state_dir):
        operations = ("submit","read","cancel")
        workflows = ("probe_check",)
        grants = [(verifier.subject, op, "disposable") for op in operations]
        maintenance = None
        if diagnostics is not None:
            grants.append((verifier.subject, "diagnostics_read", "host"))
            # Registration is limited to the reviewed non-fixture supervised profile.
            # The separate owner-private flag is checked on every call and dispatch.
            venv = Path(sys.prefix)
            if venv.name == ".venv" and venv.parent.name == "local-bridge":
                maintenance = Maintenance(root, venv.parents[1])
                grants.append((verifier.subject, "maintenance", "installation"))
        from .workspace_jobs import load_supervised_workspace_policy
        try:
            workspace_policy = load_supervised_workspace_policy(
                verifier, grants, supervised=diagnostics is not None,
                multi=args.github_projects)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            parser.error("Invalid private supervised workspace binding")
        if workspace_policy is not None:
            workflows = (*workflows, "workspace_prepare", "workspace_execute")
        if workspace_policy is not None and workspace_policy.admin is not None:
            from .remote_wsl import WORKFLOW
            workflows = (*workflows, WORKFLOW)
        jobs = Jobs(args.state_dir, workspace_policy or Policy(grants), workflows=workflows)
        try:
            github_provider = load_operational_provider(verifier, supervised=diagnostics is not None,
                                                        project_config=args.project_config, multi=args.github_projects)
        except (OSError, ValueError, TypeError):
            parser.error("Invalid or active private GitHub context configuration")
        fixture = (None if github_provider is not None else
                   SyntheticGitHubReader(Policy([(verifier.subject,"github_read","disposable")]),args.state_dir))
        app = build_http_app(verifier,jobs,fixture,diagnostics=diagnostics,
                             github_provider=github_provider,maintenance=maintenance,
                             workspace_candidate=workspace_policy is not None)
        import uvicorn
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port,
                                              access_log=False, **tls))
        serve_with_worker(server, jobs, verifier, readiness=readiness,
                          github_provider=github_provider, maintenance=maintenance)


if __name__ == "__main__":
    main()

"""Durable preparation jobs for the dedicated disposable workspace profile.

Registered workspace preparation and direct WSL execution use the same durable queue.
"""
import os
import hashlib
import re
import json
import subprocess
import threading
import uuid
from pathlib import Path

from .github_context import PROJECT
from .github_operational import _private_bytes, _unique_object, read_project_binding, registry_entries
from .core import Policy
from .infisical import (
    BINDINGS as INFISICAL_BINDINGS, OPS as INFISICAL_OPS, USE as INFISICAL_USE, InfisicalBindings,
)
from .methodology import SHA
from .workspace_preflight import (_binding, binding_digest, materialize_workspace,
                                  prepare_workspace, normalize_changes, describe_changes, read_workspace_context, project_checkout)
from .workspace_profiles import PROFILES, profile_for, execution_route, QA_PROFILES, artifact_identity, CODEX_PROFILE, qa_plan
from .workos_auth import private_directory, private_file

MARKER = "local-workspace-mode"
RUNTIME = "workspace-runtime.json"


SUPERVISED_GRANTS = "workspace-grants.json"
SUPERVISED_EXECUTION = "workspace-execution.json"
# Reviewed rollback capability marker: both QA and Infisical identity schemas
# and their resource-scoped admission checks are supported by this runtime.
RESOURCE_IDENTITY_SCHEMA = 1
PROJECT_PROFILES = frozenset({*PROFILES, CODEX_PROFILE})
PREPARATION_OPS = frozenset({"workspace_prepare", "workspace_materialize",
                             "workspace_change", "workspace_context", "workspace_dirty_context", "workspace_git_read", "workspace_git_fetch", *PROFILES, CODEX_PROFILE})
WORKSPACE_OPS = PREPARATION_OPS | {"workspace_execute", "workspace_delivery"} | INFISICAL_OPS


class SupervisedWorkspacePolicy(Policy):
    """Admit explicit owner-private grants and freeze bindings per operation."""
    def __init__(self, verifier, base_grants, *, admin_manifest=None):
        super().__init__(base_grants)
        self.verifier = verifier
        self.root = verifier.state_dir
        self.runtime = self.root.parent / "service" / "runtime.json"
        registry_entries(self.runtime)
        self.codex_enrolled = set()
        self.infisical_write_lock = threading.Lock()
        self.current()
        self.admin = None
        if admin_manifest is not None:
            from .remote_wsl import RemoteWSL
            self.admin = RemoteWSL(self, admin_manifest)

    @property
    def infisical(self):
        if os.path.lexists(self.root / INFISICAL_BINDINGS):
            return InfisicalBindings(self.root, self.current(), entries=registry_entries(self.runtime),
                                     live_entry=self.project_entry, write_lock=self.infisical_write_lock)
        return None

    def live_execution(self):
        path = self.root / SUPERVISED_EXECUTION
        try:
            raw = _private_bytes(path, 65536)
        except FileNotFoundError:
            if not os.path.lexists(path):
                return {}
            raise
        return json.loads(raw, object_pairs_hook=_unique_object)

    def installation_toolchain(self, profile):
        """A configured provider environment, separate from project authority."""
        from .execution import _environment
        try:
            config = default_toolchain(self.live_execution(), profile)
            return _environment(config) if config is not None else None
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return None

    def execution_available(self, project=None, profile=None):
        if not self.verifier.enabled():
            return False
        try:
            return load_supervised_workspace_backend(self, project=project, profile=profile) is not None
        except (OSError, ValueError, TypeError, KeyError):
            return False

    def project_entry(self, project, *, entries=None, verify=False):
        try:
            entries = registry_entries(self.runtime) if entries is None else entries
            entry = entries[project]
            if (sum(alias.casefold() == project.casefold() for alias in entries) != 1
                    or sum(other["repository_id"] == entry["repository_id"] for other in entries.values()) != 1):
                raise PermissionError("DENIED")
            if verify and read_project_binding(Path(entry["config"])) != (
                    project, entry["repository"], entry["repository_id"]):
                raise PermissionError("DENIED")
            return entry
        except (OSError, ValueError, KeyError, TypeError):
            raise PermissionError("DENIED") from None

    def current(self):
        path = self.root / SUPERVISED_GRANTS
        try:
            entries = registry_entries(self.runtime)
            try:
                raw = _private_bytes(path, 65536)
            except FileNotFoundError:
                if not os.path.lexists(path):
                    return {}
                raise
            data = json.loads(raw, object_pairs_hook=_unique_object)
            if registry_entries(self.runtime) != entries:
                raise PermissionError("WORKSPACE_BINDING_CHANGED")
            if (not isinstance(data, dict)
                    or any(not PROJECT.fullmatch(key) for key in data)):
                raise ValueError("Invalid workspace grants")
            for ops in data.values():
                if (not isinstance(ops, list) or not ops
                        or not all(isinstance(op, str) for op in ops)
                        or len(set(ops)) != len(ops) or not set(ops) <= WORKSPACE_OPS):
                    raise ValueError("Invalid workspace grants")
            current = {key: frozenset(ops) for key, ops in data.items() if key in entries}
            self.codex_enrolled.update((project, entries[project]["repository_id"])
                                       for project, ops in current.items() if CODEX_PROFILE in ops)
            return current
        except (OSError, ValueError, TypeError):
            raise PermissionError("WORKSPACE_GRANTS_UNAVAILABLE") from None

    def available(self, operation=None):
        try:
            if not self.verifier.enabled():
                return False
            for project, ops in self.current().items():
                if operation is not None and operation not in ops:
                    continue
                try:
                    self.project_entry(project, verify=True)
                    return True
                except PermissionError:
                    continue
            return False
        except PermissionError:
            return False

    def canonical_project(self, project):
        """Resolve only a unique entry in the owner-private registry."""
        if not isinstance(project, str) or not PROJECT.fullmatch(project):
            raise PermissionError("DENIED")
        try:
            entries = registry_entries(self.runtime)
            alias = next(name for name in entries if name.casefold() == project.casefold())
            self.project_entry(alias, entries=entries)
            return alias
        except (OSError, ValueError, TypeError, StopIteration):
            raise PermissionError("DENIED") from None

    def enrollment_scope(self, principal, project, eligible, *, verify):
        """Use the operator-verified repository identity and existing execution routes."""
        required = {"workspace_prepare", "workspace_materialize", "workspace_execute", INFISICAL_USE}
        entry = self.project_entry(project, verify=verify)
        self.require(principal, "workspace_execute", project)
        ops = self.current().get(project, frozenset())
        if not required <= ops:
            raise PermissionError("DENIED")
        profiles = {profile for profile in eligible & ops if self.execution_available(project, profile)}
        if self.project_entry(project) != entry:
            raise PermissionError("DENIED")
        return entry["repository_id"], profiles

    def require(self, principal, operation, resource):
        if resource == "remote-wsl":
            if self.admin is not None and operation in {"submit", "read", "cancel"}:
                self.admin.require(principal)
                return
            raise PermissionError("DENIED")
        if resource == "workspace" or operation in WORKSPACE_OPS:
            if principal != self.verifier.subject or not self.verifier.enabled():
                raise PermissionError("DENIED")
            entry = self.project_entry(resource) if resource != "workspace" else None
            current = self.current()
            if resource == "workspace" and operation in {"submit", "read", "cancel"}:
                if current:
                    return
            elif (operation in WORKSPACE_OPS and operation in current.get(resource, ())
                  and (operation not in {"workspace_execute", "workspace_delivery"} or self.execution_available(resource))):
                if self.project_entry(resource) == entry:
                    return
            raise PermissionError("DENIED")
        super().require(principal, operation, resource)


def load_supervised_workspace_policy(verifier, base_grants, *, supervised, multi):
    from .remote_wsl import MANIFEST, read_manifest

    manifest = verifier.state_dir / MANIFEST
    admin_opt_in = os.path.lexists(manifest)
    if not (supervised and multi) and not admin_opt_in and not os.path.lexists(verifier.state_dir / SUPERVISED_GRANTS):
        return None
    if (not supervised or not multi or verifier.state_dir.name != "state"
            or any(os.path.lexists(verifier.state_dir / name) for name in
                   (MARKER, "local-fixture-mode", "local-package-mode", "fixture-image", "fixture-context"))):
        raise PermissionError("Supervised preparation profile required")
    admin_manifest = None
    if admin_opt_in:
        from .diagnostics import bounded_text
        kernel = bounded_text(Path("/proc/sys/kernel/osrelease"), 4096).casefold()
        if os.getuid() == 0 or "microsoft" not in kernel or "wsl2" not in kernel:
            raise PermissionError("Dedicated WSL2 profile required")
        admin_manifest = read_manifest(manifest)
    return SupervisedWorkspacePolicy(verifier, base_grants, admin_manifest=admin_manifest)


def default_toolchain(data, profile):
    shared = data.get("$toolchains", {})
    if profile in shared:
        return shared[profile]
    candidates = [entry[profile]["toolchain"] for name, entry in data.items()
                  if name != "$toolchains" and "toolchain" in entry.get(profile, {})]
    if candidates and all(choice == candidates[0] for choice in candidates):
        return candidates[0]
    return None


def load_supervised_workspace_backend(policy, *, project=None, profile=None):
    """Build a validated, immutable route snapshot for admission or dispatch."""
    from .execution import WorkspaceWSL, _environment
    from .android_qa import QASignerBinding

    if type(policy) is not SupervisedWorkspacePolicy:
        return None
    data = policy.live_execution()
    if not isinstance(data, dict):
        raise ValueError("Invalid workspace execution bindings")
    profiles_allowed = PROJECT_PROFILES
    shared = data.get("$toolchains", {})
    if not isinstance(shared, dict) or not set(shared) <= profiles_allowed:
        raise ValueError("Invalid installation toolchains")
    for config in shared.values():
        _environment(config)
    for alias, profiles in data.items():
        if alias == "$toolchains":
            continue
        if not PROJECT.fullmatch(alias) or not isinstance(profiles, dict) or not profiles or not set(profiles) <= profiles_allowed:
            raise ValueError("Invalid workspace execution profiles")
        for name, entry in profiles.items():
            qa = {"qa", "qa_signing"} if name in QA_PROFILES else set()
            if not isinstance(entry, dict) or not qa <= set(entry) <= qa | {"toolchain", "repository_id"}:
                raise ValueError("Invalid workspace execution binding")
            if "repository_id" in entry and (not qa or type(entry["repository_id"]) is not int
                                             or not 0 < entry["repository_id"] <= 2**63 - 1):
                raise ValueError("Invalid workspace execution identity")
            if "toolchain" in entry:
                _environment(entry["toolchain"])
    entries = registry_entries(policy.runtime)
    grants = policy.current()
    bindings = policy.infisical
    toolchains, plans, signers = {}, {}, {}
    required = {"workspace_prepare", "workspace_materialize", "workspace_execute"}
    selected_profiles = {profile} & profiles_allowed if profile else profiles_allowed
    for alias, ops in grants.items():
        if (project is not None and project != alias) or not required <= ops:
            continue
        try:
            resource = policy.project_entry(alias, entries=entries)
        except PermissionError:
            continue
        for name in selected_profiles & ops:
            entry = data.get(alias, {}).get(name, {})
            if name in QA_PROFILES and entry.get("repository_id") != resource["repository_id"]:
                continue
            if bindings is not None and bindings.has_profile(alias, name):
                try:
                    bindings.check_binding(alias)
                except (ValueError, PermissionError):
                    continue
            config = entry.get("toolchain", default_toolchain(data, name))
            if config is None:
                continue
            route = execution_route(name, alias)
            if name in QA_PROFILES:
                try:
                    signer = QASignerBinding(entry["qa_signing"])
                    qa_plan(name, entry["qa"])
                except (OSError, ValueError, TypeError, KeyError):
                    continue
                plans[route] = entry["qa"]
                signers[route] = signer
            toolchains[route] = config
    if policy.live_execution() != data or registry_entries(policy.runtime) != entries or policy.current() != grants:
        raise PermissionError("WORKSPACE_BINDING_CHANGED")
    return (WorkspaceWSL(toolchains, qa_plans=plans, qa_signers=signers, infisical=bindings)
            if toolchains else None)


def execution_snapshot(policy, project, profile):
    try:
        backend = load_supervised_workspace_backend(policy, project=project, profile=profile)
        if backend is not None:
            return backend
    except (OSError, ValueError, TypeError, KeyError):
        pass
    raise PermissionError("WORKSPACE_EXECUTION_ROUTE_CHANGED") from None


def require_execution_binding(backend, request):
    route = backend.route(request["profile"], request["project"])
    identity, enrolled = backend.configuration(route, request.get("environment"))
    plan = backend.qa_plans.get(route)
    signer = backend.qa_signers.get(route)
    if (request.get("execution_id") != identity or request.get("context_id") != identity
            or request.get("qa_plan_sha256") != (plan.digest() if plan else None)
            or request.get("qa_signer_sha256") != (signer.digest if signer else None)):
        raise PermissionError("EXECUTION_BINDING_CHANGED")
    return plan, enrolled


def workspace_resource(policy):
    return "workspace" if type(policy) is SupervisedWorkspacePolicy else "disposable"


def local_runtime(root, policy=None):
    private_directory(root)
    if type(policy) is SupervisedWorkspacePolicy:
        if root != policy.root or not policy.available():
            raise PermissionError("Workspace opt-in unavailable")
        return policy.runtime
    try:
        marker = private_file(root / MARKER)
    except FileNotFoundError:
        raise PermissionError("Workspace opt-in unavailable") from None
    if (marker.st_size != 0 or any(os.path.lexists(root / name) for name in
            ("allow-authenticated-probe", "local-fixture-mode", "local-package-mode",
             "fixture-image", "fixture-context"))):
        raise PermissionError("Dedicated workspace state required")
    runtime = root / RUNTIME
    private_file(runtime)
    return runtime


def direct_operation(policy, principal, request, request_key):
    from .execution import command_steps
    if not isinstance(request_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_key):
        raise ValueError("INVALID_REQUEST_KEY")
    profile, project = request["profile"], request["project"]
    backend = execution_snapshot(policy, project, profile)
    plan, enrolled = require_execution_binding(backend, request)
    private_test = enrolled and profile == "expo-test"
    if enrolled:
        policy.require(principal, INFISICAL_USE, project)
        backend.infisical.check_binding(project)
        if private_test and "changes" in request:
            raise PermissionError("INFISICAL_PRIVATE_REQUIRES_COMMITTED_INPUT")
    steps = command_steps(profile, plan, private_test=private_test)
    frozen = {k: v for k, v in request.items() if k != "operation_sha256"}
    digest = hashlib.sha256(json.dumps(
        ["supervised-direct-v1", principal, request_key, frozen, steps],
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    commands = [{"argv": ["--dart-define=[configured value]"
                            if arg.startswith("--dart-define=") else arg for arg in argv],
                 "cwd": relative} for argv, relative in steps]
    return {"operation_sha256": digest, "project": project, "expected_sha": request["expected_sha"],
            "profile": profile, "request_key": request_key, "commands": commands,
            **({"environment": request["environment"]} if "environment" in request else {}),
            "configuration_bound": plan is not None or enrolled,
            **({"infisical_at_execution": True} if enrolled else {}),
            "saved_changes": "changes" in request,
            "changes_sha256": hashlib.sha256(json.dumps(request["changes"], sort_keys=True,
                separators=(",", ":")).encode()).hexdigest() if "changes" in request else None,
            "delivery_pr": request.get("delivery_target", {}).get("pr"),
            "impact": "Registered tools run against a committed Job snapshot; may write generated files and caches."
                      + (" Includes signing and configured delivery." if request.get("delivery_target") else ""),
            "evidence": "Durable Job state, exit code, cleanup, revision and artifact identity when applicable."}


def authorize_request(policy, principal, request, *, execute=False, request_key=None, require_operation=False):
    fields = {"project", "profile", "expected_sha", "binding"}
    if execute:
        fields.update(("execution_id", "context_id"))
        if isinstance(request, dict) and request.get("profile") in QA_PROFILES:
            fields.add("qa_plan_sha256")
            if "qa_signer_sha256" in request or type(policy) is SupervisedWorkspacePolicy:
                fields.add("qa_signer_sha256")
    if isinstance(request, dict) and "environment" in request:
        if not execute or request["environment"] not in ("dev", "staging", "prod"):
            raise ValueError("INVALID_INFISICAL_ENVIRONMENT")
        fields.add("environment")
    if isinstance(request, dict) and "operation_sha256" in request:
        fields.add("operation_sha256")
    if isinstance(request, dict) and "codex_task" in request:
        fields.add("codex_task")
    if isinstance(request, dict) and "changes" in request:
        fields.add("changes")
    if isinstance(request, dict) and "delivery_target" in request:
        fields.add("delivery_target")
    if (not isinstance(request, dict)
            or set(request) != fields
            or any(not isinstance(value, str) for key, value in request.items()
                   if key not in {"changes", "delivery_target", "codex_task"})
            or not PROJECT.fullmatch(request["project"])
            or not SHA.fullmatch(request["expected_sha"])
            or not re.fullmatch(r"[0-9a-f]{64}", request["binding"])):
        raise ValueError("INVALID_WORKSPACE_REQUEST")
    profile_for(request["profile"])
    project = request["project"]
    if request["profile"] == CODEX_PROFILE:
        from .codex_provider import validate_task
        if (not execute or type(policy) is not SupervisedWorkspacePolicy
                or "codex_task" not in request or "changes" in request or "delivery_target" in request):
            raise ValueError("INVALID_CODEX_TASK")
        validate_task(request["codex_task"])
    elif "codex_task" in request:
        raise ValueError("INVALID_CODEX_TASK")
    if "delivery_target" in request:
        target = request["delivery_target"]
        if (not execute or type(policy) is not SupervisedWorkspacePolicy
                or request["profile"] not in QA_PROFILES or "changes" in request
                or not isinstance(target, dict)
                or set(target) != {"project", "head", "pr", "repository_id", "binding_sha256"}
                or target["project"] != project or target["head"] != request["expected_sha"]
                or type(target["pr"]) is not int or not 0 < target["pr"] <= 2147483647
                or type(target["repository_id"]) is not int
                or target["repository_id"] != policy.project_entry(project)["repository_id"]
                or not isinstance(target["binding_sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", target["binding_sha256"])):
            raise ValueError("QA_DELIVERY_TARGET_INVALID")
        if require_operation:
            policy.require(principal, "workspace_delivery", project)
    if "changes" in request:
        policy.require(principal, "workspace_change", project)
        if normalize_changes(request["changes"]) != request["changes"]:
            raise ValueError("INVALID_WORKSPACE_CHANGES")
    if execute:
        if (not re.fullmatch(r"[0-9a-f]{64}", request["execution_id"])
                or request["context_id"] != request["execution_id"]):
            raise ValueError("INVALID_EXECUTION_BINDING")
        if "context_id" in request and not re.fullmatch(r"[0-9a-f]{64}", request["context_id"]):
            raise ValueError("INVALID_EXECUTION_CONTEXT")
        if request["profile"] in QA_PROFILES and (not re.fullmatch(r"[0-9a-f]{64}", request["qa_plan_sha256"])
                or "context_id" not in request):
            raise ValueError("INVALID_QA_PLAN")
        if "qa_signer_sha256" in request and not re.fullmatch(r"[0-9a-f]{64}", request["qa_signer_sha256"]):
            raise ValueError("INVALID_QA_SIGNER")
        policy.require(principal, "workspace_execute", project)
        if type(policy) is SupervisedWorkspacePolicy:
            _, enrolled = require_execution_binding(execution_snapshot(policy, project, request["profile"]), request)
            if "environment" in request and not enrolled:
                raise PermissionError("INFISICAL_PROFILE_UNAVAILABLE")
            if enrolled and require_operation:
                policy.require(principal, INFISICAL_USE, project)
    for op in ("workspace_prepare", "workspace_materialize", request["profile"]):
        policy.require(principal, op, project)
    direct = execute and type(policy) is SupervisedWorkspacePolicy and request["profile"] != CODEX_PROFILE
    if "operation_sha256" in request:
        if not direct or not re.fullmatch(r"[0-9a-f]{64}", request["operation_sha256"]):
            raise PermissionError("INVALID_OPERATION_BINDING")
        if request_key is not None and direct_operation(policy, principal, request, request_key)["operation_sha256"] != request["operation_sha256"]:
            raise PermissionError("OPERATION_CHANGED")
    elif direct and require_operation:
        raise PermissionError("OPERATION_APPROVAL_REQUIRED")


def browser_route(jobs, principal, project, expected_sha, task, request_key, *, authorize):
    """Advisory route, not a lease across Browser/GitHub operations."""
    from .worker import exclusive_worker, WorkerBusy
    from .codex_provider import require_checkout, validate_task
    validate_task(task)
    if not isinstance(request_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_key):
        raise ValueError("INVALID_REQUEST_KEY")
    blocked = {"executor": "blocked", "handoff_verified": False}
    try:
        with exclusive_worker(jobs):
            authorize()
            runtime = local_runtime(jobs.probe.root, jobs.policy)
            jobs.policy.require(principal, "submit", workspace_resource(jobs.policy))
            entry, root = project_checkout(runtime, jobs.policy, principal, project, expected_sha)
            binding = binding_digest(entry, root)
            with jobs.transaction() as conn:
                if conn.execute("SELECT 1 FROM jobs WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone():
                    return {**blocked, "reason": "ACTIVE_JOB"}
                if conn.execute("SELECT 1 FROM fixture_effects WHERE resolved_at IS NULL LIMIT 1").fetchone():
                    return {**blocked, "reason": "RECONCILIATION_REQUIRED"}
                if conn.execute("SELECT 1 FROM jobs WHERE principal=? AND resource=? AND request_key=?",
                                (principal, workspace_resource(jobs.policy), request_key)).fetchone():
                    return {**blocked, "reason": "EXISTING_REQUEST_RECONCILE"}
                observed = require_checkout(root, expected_sha, task["branch"])
                current_entry, current_root = project_checkout(runtime, jobs.policy, principal, project, expected_sha)
                if binding_digest(current_entry, current_root) != binding:
                    return {**blocked, "reason": "WORKSPACE_BINDING_CHANGED"}
                authorize()
            return {"executor": "browser", "reason": "DIRECT_ROUTE_OBSERVED",
                    "checkout": observed, "handoff_verified": True, "lease_held": False}
    except WorkerBusy:
        return {**blocked, "reason": "ACTIVE_WORKER"}
    except (OSError, ValueError, TypeError):
        return {**blocked, "reason": "HANDOFF_UNVERIFIED"}


def workspace_git_status(jobs, principal, project, expected_sha, *, authorize=lambda: None):
    """Observe the checkout and a bounded history while holding the worker fence."""
    from .worker import exclusive_worker
    from .codex_provider import checkout_state
    from .methodology import git
    with exclusive_worker(jobs):
        authorize()
        runtime = local_runtime(jobs.probe.root, jobs.policy)
        jobs.policy.require(principal, "workspace_git_read", project)
        entry, root = project_checkout(runtime, jobs.policy, principal, project, expected_sha)
        binding = binding_digest(entry, root)
        with jobs.transaction() as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone():
                raise ValueError("ACTIVE_JOB")
            if conn.execute("SELECT 1 FROM fixture_effects WHERE resolved_at IS NULL LIMIT 1").fetchone():
                raise ValueError("RECONCILIATION_REQUIRED")
            before = checkout_state(root)
            # Batch mode reports a missing object on stdout with exit status zero;
            # process failures must remain errors, not be mistaken for absence.
            object_info = git(root, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                              input_data=(expected_sha + "\n").encode("ascii")).decode("ascii").strip()
            if object_info == expected_sha + " missing":
                present = False
            elif object_info == expected_sha + " commit":
                present = True
            elif re.fullmatch(re.escape(expected_sha) + r" (?:tree|blob|tag)", object_info):
                present = False
            else:
                raise ValueError("WORKSPACE_GIT_OBJECT_INVALID")
            history = git(root, "log", "--format=%H", "-n", "20", before["head"]).decode("ascii").splitlines()
            if any(not SHA.fullmatch(item) for item in history):
                raise ValueError("WORKSPACE_GIT_HISTORY_INVALID")
            if checkout_state(root) != before:
                raise ValueError("WORKSPACE_CHECKOUT_CHANGED")
            current_entry, current_root = project_checkout(runtime, jobs.policy, principal, project, expected_sha)
            if binding_digest(current_entry, current_root) != binding:
                raise PermissionError("WORKSPACE_BINDING_CHANGED")
            jobs.policy.require(principal, "workspace_git_read", project)
            authorize()
            return {**before, "requested_sha": expected_sha, "sha_present": present,
                    "history": history, "repository_id": entry["repository_id"]}


def _run_git_network(*args, **kwargs):
    return subprocess.run(*args, **kwargs)


def workspace_git_fetch(jobs, principal, project, expected_sha, *, authorize=lambda: None):
    """Fetch origin once under the worker fence; retain uncertain effects for reconciliation."""
    from .worker import exclusive_worker
    from .codex_provider import checkout_state
    from .methodology import git
    from .core import now
    with exclusive_worker(jobs):
        authorize()
        runtime = local_runtime(jobs.probe.root, jobs.policy)
        jobs.policy.require(principal, "workspace_git_fetch", project)
        entry, root = project_checkout(runtime, jobs.policy, principal, project, expected_sha)
        binding = binding_digest(entry, root)
        before = checkout_state(root)
        def present():
            value = git(root, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                        input_data=(expected_sha + "\n").encode("ascii")).decode("ascii").strip()
            if value == expected_sha + " commit":
                return True
            if value == expected_sha + " missing" or re.fullmatch(re.escape(expected_sha) + r" (?:tree|blob|tag)", value):
                return False
            raise ValueError("WORKSPACE_GIT_OBJECT_INVALID")
        # Resolve Git URL rewrites before allowing the named remote to be contacted.
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")
        resolved_result = _run_git_network(["git", "-C", str(root), "remote", "get-url", "--all", "origin"],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, env=env, timeout=5, check=True)
        resolved = resolved_result.stdout.decode("utf-8").splitlines()
        repository = entry["repository"]
        allowed = {("https://github.com/" + repository).casefold(),
                   ("https://github.com/" + repository + ".git").casefold(),
                   ("git@github.com:" + repository).casefold(),
                   ("git@github.com:" + repository + ".git").casefold()}
        if len(resolved) != 1 or resolved[0].casefold() not in allowed:
            raise ValueError("WORKSPACE_ORIGIN_INVALID")
        already_present = present()
        effect_id, token = uuid.uuid4().hex, uuid.uuid4().hex
        with jobs.transaction() as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone():
                raise ValueError("ACTIVE_JOB")
            if conn.execute("SELECT 1 FROM fixture_effects WHERE resolved_at IS NULL LIMIT 1").fetchone():
                raise ValueError("RECONCILIATION_REQUIRED")
            authorize()
            jobs.policy.require(principal, "workspace_git_fetch", project)
            if binding_digest(*project_checkout(runtime, jobs.policy, principal, project, expected_sha)) != binding:
                raise PermissionError("WORKSPACE_BINDING_CHANGED")
            if conn.execute("SELECT count(*) FROM jobs").fetchone()[0] >= 10000:
                raise ValueError("JOB_STORAGE_LIMIT")
            stamp = now()
            conn.execute("INSERT INTO jobs(id,principal,resource,workflow,request_key,state,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                         (effect_id, principal, workspace_resource(jobs.policy), "workspace_git_fetch", effect_id, "RUNNING", stamp, stamp))
            jobs.event(conn, effect_id, "RUNNING")
            conn.execute("INSERT INTO fixture_effects(job_id,token,context_id) VALUES(?,?,?)", (effect_id, token, binding))
        # Never replay after an interruption or error: the durable effect remains pending.
        result = _run_git_network(["git", "-C", str(root), "-c", "core.fsmonitor=false", "-c", "remote.origin.uploadpack=git-upload-pack",
                                 "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                                 "--no-auto-maintenance", "--no-write-commit-graph", "origin",
                                 "+refs/heads/*:refs/remotes/origin/*"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=env, timeout=120, check=False)
        if result.returncode:
            raise ValueError("WORKSPACE_FETCH_UNCERTAIN")
        after_present = present()
        if checkout_state(root) != before:
            raise ValueError("WORKSPACE_CHECKOUT_CHANGED")
        if binding_digest(*project_checkout(runtime, jobs.policy, principal, project, expected_sha)) != binding:
            raise PermissionError("WORKSPACE_BINDING_CHANGED")
        jobs.policy.require(principal, "workspace_git_fetch", project)
        authorize()
        with jobs.transaction() as conn:
            conn.execute("UPDATE fixture_effects SET resolved_at=? WHERE job_id=? AND token=? AND resolved_at IS NULL", (now(), effect_id, token))
            jobs.transition(conn, effect_id, "RUNNING", "SUCCEEDED")
        return {**before, "requested_sha": expected_sha, "sha_present_before": already_present,
                "sha_present": after_present, "repository_id": entry["repository_id"]}


def submit_workspace(jobs, principal, project, expected_sha, profile, request_key, *, authorize=lambda: None, backend=None, changes=None, delivery_target=None, codex_task=None, preview=False, operation_sha256=None, environment=None):
    if type(jobs.policy) is SupervisedWorkspacePolicy:
        project = jobs.policy.canonical_project(project)
    if (profile == CODEX_PROFILE) != (codex_task is not None):
        raise ValueError("INVALID_CODEX_TASK")
    runtime = local_runtime(jobs.probe.root, jobs.policy)
    jobs.policy.require(principal, "submit", workspace_resource(jobs.policy))
    jobs.policy.require(principal, "workspace_materialize", project)
    execution_id = None
    if backend is not None:
        jobs.policy.require(principal, "workspace_execute", project)
        jobs.policy.require(principal, profile, project)
        from .execution import WorkspaceWSL
        if type(backend) is not WorkspaceWSL:
            raise ValueError("DIRECT_WSL_BACKEND_REQUIRED")
        execution_id, context_id = backend.binding(profile, project, environment)
    else:
        context_id = None
    args = (runtime, jobs.policy, principal, project, expected_sha, profile)
    _, entry, root = _binding(*args)
    request = {"project": project, "profile": profile, "expected_sha": expected_sha,
               "binding": binding_digest(entry, root)}
    if codex_task is not None:
        request["codex_task"] = codex_task
    if changes is not None:
        jobs.policy.require(principal, "workspace_change", project)
        request["changes"] = normalize_changes(changes)
    execute = execution_id is not None
    if environment is not None:
        if not execute or backend.infisical is None:
            raise ValueError("INFISICAL_PROFILE_UNAVAILABLE")
        request["environment"] = environment
    if execute:
        request["execution_id"] = execution_id
        request["context_id"] = context_id
        if profile in QA_PROFILES:
            if backend is None:
                raise ValueError("QA_BACKEND_REQUIRED")
            request["qa_plan_sha256"] = backend.plan_digest(profile, project)
            signer = backend.qa_signers.get(backend.route(profile, project))
            if signer is not None:
                request["qa_signer_sha256"] = signer.digest
    if delivery_target is not None:
        jobs.policy.require(principal, "workspace_delivery", project)
        request["delivery_target"] = delivery_target
    authorize_request(jobs.policy, principal, request, execute=execute)
    # Admission checks the mapping and immutable commit before queueing.
    prepare_workspace(*args)
    local_runtime(jobs.probe.root, jobs.policy)
    _, current_entry, current_root = _binding(*args)
    if binding_digest(current_entry, current_root) != request["binding"]:
        raise PermissionError("WORKSPACE_BINDING_CHANGED")
    authorize()
    direct = execute and type(jobs.policy) is SupervisedWorkspacePolicy and profile != CODEX_PROFILE
    if direct:
        operation = direct_operation(jobs.policy, principal, request, request_key)
        if preview:
            return operation
        if operation_sha256 != operation["operation_sha256"]:
            raise PermissionError("OPERATION_APPROVAL_REQUIRED")
        request["operation_sha256"] = operation_sha256
    elif preview or operation_sha256 is not None:
        raise ValueError("OPERATION_PREVIEW_UNAVAILABLE")
    return jobs.submit(principal, workspace_resource(jobs.policy), "workspace_execute" if execute else "workspace_prepare",
                       request_key, workspace=request)


def require_workspace_job(jobs, principal, job_id, *, allow_execute=False):
    """Revalidate ownership and the frozen mapping before HTTP disclosure."""
    if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise PermissionError("DENIED")
    runtime = local_runtime(jobs.probe.root, jobs.policy)
    with jobs.transaction() as conn:
        row = conn.execute(
            "SELECT jobs.principal, jobs.resource, jobs.workflow, workspace_inputs.request "
            "FROM jobs JOIN workspace_inputs ON jobs.id=workspace_inputs.job_id "
            "WHERE jobs.id=?", (job_id,)).fetchone()
        allowed = {"workspace_prepare", "workspace_execute"} if allow_execute else {"workspace_prepare"}
        if (not row or row["principal"] != principal or row["workflow"] not in allowed
                or row["resource"] != workspace_resource(jobs.policy)):
            raise PermissionError("DENIED")
        request = json.loads(row["request"])
    jobs.policy.require(principal, "read", row["resource"])
    execute = row["workflow"] == "workspace_execute"
    if execute and "context_id" not in request:
        raise PermissionError("DENIED")
    authorize_request(jobs.policy, principal, request, execute=execute)
    _, entry, root = _binding(runtime, jobs.policy, principal, request["project"],
                              request["expected_sha"], request["profile"])
    if binding_digest(entry, root) != request["binding"]:
        raise PermissionError("DENIED")
    return request


def recover_codex_job(jobs, principal, job_id, *, expected_head, expected_status_sha256,
                      external_effects_reviewed, authorize):
    """Release only a stopped, verified Codex effect after Browser reviews external actions.

    No caller assertion of process quiescence: require the original durable child-owner
    receipt and a fresh checkout matching the recorded terminal state. Browser must
    reconcile any authorized remote actions before requesting release.
    """
    from .worker import exclusive_worker
    from .codex_provider import checkout_state, unchanged_clean_entry
    from .methodology import git
    from .core import now
    if (type(jobs.policy) is not SupervisedWorkspacePolicy
            or external_effects_reviewed is not True
            or not isinstance(expected_head, str) or not SHA.fullmatch(expected_head)
            or not isinstance(expected_status_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", expected_status_sha256)):
        raise PermissionError("CODEX_RECOVERY_REVIEW_REQUIRED")
    with exclusive_worker(jobs):
        authorize()
        request = require_workspace_job(jobs, principal, job_id, allow_execute=True)
        evidence = jobs.evidence(principal, job_id)
        result = evidence.get("result") or {}
        execution = result.get("execution") or {}
        after = execution.get("after") or {}
        task = request.get("codex_task") or {}
        unchanged_entry = (execution.get("reason") in {"CODEX_CHECKOUT_UNCERTAIN", "CODEX_TARGET_NOT_REACHED"}
                           and unchanged_clean_entry(execution.get("before"), after, task,
                                                     request["expected_sha"]))
        if (request["profile"] != CODEX_PROFILE or evidence["workflow"] != "workspace_execute"
                or evidence["state"] not in {"BLOCKED", "FAILED"}
                or result.get("operation") != "codex" or execution.get("executor") != "codex"
                or execution.get("execution_id") != request["execution_id"]
                or execution.get("started") is not True
                or execution.get("cleanup_verified") is not True
                or execution.get("process_group_stopped") is not True
                or execution.get("descendants_stopped") is not True
                or (execution.get("checkout_verified") is not True and not unchanged_entry)
                or execution.get("effects_reconciled") is not False
                or after.get("head") != expected_head
                or after.get("status_sha256") != expected_status_sha256
                or (after.get("branch") != task.get("target_branch", task.get("branch"))
                    and not unchanged_entry)):
            raise ValueError("CODEX_RECOVERY_EVIDENCE_UNAVAILABLE")
        runtime = local_runtime(jobs.probe.root, jobs.policy)
        entry, root = project_checkout(runtime, jobs.policy, principal, request["project"], expected_head)
        if binding_digest(entry, root) != request["binding"]:
            raise PermissionError("DENIED")
        recovery = result.get("codex_recovery")
        with jobs.transaction() as conn:
            effect = conn.execute("SELECT token,context_id,resolved_at FROM fixture_effects WHERE job_id=?",
                                  (job_id,)).fetchone()
            if not effect or not effect["token"] or effect["context_id"] != request["context_id"]:
                raise ValueError("CODEX_RECOVERY_EFFECT_UNAVAILABLE")
            if effect["resolved_at"] is not None:
                if not isinstance(recovery, dict):
                    raise ValueError("CODEX_RECOVERY_EFFECT_ALREADY_RESOLVED")
                authorize()
                return recovery
            if recovery is not None or conn.execute("SELECT 1 FROM jobs WHERE state='RUNNING' LIMIT 1").fetchone():
                raise ValueError("CODEX_RECOVERY_BUSY")
            if checkout_state(root) != after:
                raise ValueError("CODEX_RECOVERY_CHECKOUT_CHANGED")
            if not unchanged_entry:
                git(root, "merge-base", "--is-ancestor",
                    task.get("target_base_sha", request["expected_sha"]), expected_head)
            current_entry, current_root = project_checkout(runtime, jobs.policy, principal,
                                                          request["project"], expected_head)
            if binding_digest(current_entry, current_root) != request["binding"]:
                raise PermissionError("DENIED")
            authorize_request(jobs.policy, principal, request, execute=True)
            if checkout_state(root) != after:
                raise ValueError("CODEX_RECOVERY_CHECKOUT_CHANGED")
            authorize()
            recovery = {"state": "RECONCILED", "head": expected_head,
                        "branch": after["branch"], "status_sha256": expected_status_sha256,
                        "external_effects_reviewed_by_caller": True, "at": now(),
                        "job_replayed": False}
            result["codex_recovery"] = recovery
            changed = conn.execute("UPDATE fixture_effects SET resolved_at=? WHERE job_id=? "
                                   "AND token=? AND context_id=? AND resolved_at IS NULL",
                                   (recovery["at"], job_id, effect["token"], effect["context_id"]))
            if changed.rowcount != 1:
                raise RuntimeError("CODEX_RECOVERY_CONFLICT")
            conn.execute("UPDATE jobs SET result=? WHERE id=?",
                         (json.dumps(result, sort_keys=True), job_id))
        return recovery


def workspace_changes(jobs, principal, job_id, *, allow_execute=False):
    request = require_workspace_job(jobs, principal, job_id, allow_execute=allow_execute)
    evidence = jobs.evidence(principal, job_id)
    if ("changes" not in request or evidence["state"] not in {"SUCCEEDED", "FAILED"}
            or not isinstance(evidence["result"], dict)):
        raise ValueError("WORKSPACE_CHANGES_UNAVAILABLE")
    result = describe_changes(local_runtime(jobs.probe.root, jobs.policy), jobs.policy, principal,
                              request, evidence["result"])
    if require_workspace_job(jobs, principal, job_id, allow_execute=allow_execute) != request:
        raise PermissionError("DENIED")
    return result


def verified_qa_build_input(jobs, principal, job_id, *, expected_project, expected_sha):
    """Local finalizer input only: unfinalized bytes of an authorized successful build."""
    from .workspace_profiles import apk_path, read_apk_bytes
    request = require_workspace_job(jobs, principal, job_id, allow_execute=True)
    if (request["project"] != expected_project or request["expected_sha"] != expected_sha
            or request["profile"] not in QA_PROFILES or "qa_plan_sha256" not in request):
        raise PermissionError("DENIED")
    evidence = jobs.evidence(principal, job_id)
    result = evidence.get("result") or {}
    execution = result.get("execution") or {}
    if (evidence["state"] != "SUCCEEDED" or result.get("operation") != "execute"
            or result.get("head") != expected_sha or result.get("workspace_materialized") is not True
            or execution.get("cleanup_verified") is not True or execution.get("exit_code") != 0
            or execution.get("execution_id") != request.get("execution_id")
            or execution.get("workspace_sha256") != result.get("workspace_sha256")
            or execution.get("qa_plan_sha256") != request["qa_plan_sha256"]
            or execution.get("artifact_stage") != "unfinalized"
            or execution.get("qa_delivery_ready") is not False
            or any(effect["job_id"] == job_id for effect in jobs.pending_effects())):
        raise ValueError("QA_BUILD_EVIDENCE_UNAVAILABLE")
    path = apk_path(jobs.probe.root, job_id)
    info = private_file(path)
    raw = read_apk_bytes(path, (info.st_dev, info.st_ino))
    identity = artifact_identity("apk", "app-qa-unfinalized.apk", raw)
    if identity != execution.get("artifact"):
        raise ValueError("APK_ARTIFACT_IDENTITY_MISMATCH")
    if (require_workspace_job(jobs, principal, job_id, allow_execute=True) != request
            or jobs.evidence(principal, job_id) != evidence
            or any(effect["job_id"] == job_id for effect in jobs.pending_effects())):
        raise PermissionError("DENIED")
    return raw, identity


def workspace_context(jobs, principal, project, expected_sha, profile, paths, *, include_dirty=False):
    runtime = local_runtime(jobs.probe.root, jobs.policy)
    return read_workspace_context(runtime, jobs.policy, principal, project,
                                  expected_sha, profile, paths, include_dirty=include_dirty)




_WORKSPACE_ERROR_CODE = frozenset(["DENIED","EXECUTION_BINDING_CHANGED","EXECUTION_EVIDENCE_INVALID","INVALID_WORKSPACE_CHANGE","INVALID_WORKSPACE_CHANGES","INVALID_WORKSPACE_CONTEXT","INVALID_WORKSPACE_PROFILE","INVALID_WORKSPACE_REQUEST","LOCKFILE_UNAVAILABLE","PRIVATE_WORKSPACE_PATH","PROFILE_UNAVAILABLE","UNSUPPORTED_PROJECT_LAYOUT","UNSUPPORTED_WORKSPACE_PATH","WORKSPACE_BINDING_CHANGED","WORKSPACE_CHANGES_UNAVAILABLE","WORKSPACE_CHANGE_CONFLICT","WORKSPACE_CHANGE_LIMIT","WORKSPACE_CHANGE_NOOP","WORKSPACE_CHANGE_NOT_TEXT","WORKSPACE_CONTEXT_CHANGED","WORKSPACE_CONTEXT_HEAD_CHANGED","WORKSPACE_CONTEXT_LIMIT","WORKSPACE_CONTEXT_NOT_REGULAR","WORKSPACE_CONTEXT_NOT_TEXT","WORKSPACE_CONTEXT_UNAVAILABLE","WORKSPACE_DIFF_LIMIT","WORKSPACE_DIFF_LIMIT_OR_IDENTITY","WORKSPACE_GRANTS_UNAVAILABLE","WORKSPACE_INTEGRITY","WORKSPACE_LIMIT","WORKSPACE_MUST_BE_SEPARATE","WORKSPACE_PATH_COLLISION","WORKSPACE_TREE_UNAVAILABLE"])
_WORKSPACE_ERROR_CODE |= {"INFISICAL_BINDING_CHANGED", "INFISICAL_BINDING_UNAVAILABLE",
                          "INFISICAL_PRIVATE_REQUIRES_COMMITTED_INPUT"}


def workspace_error_code(exc, fallback):
    # Only known fixed literals, never arbitrary exception text.
    value = exc.args[0] if len(exc.args) == 1 else None
    return value if type(value) is str and value in _WORKSPACE_ERROR_CODE else fallback


def run_workspace(jobs, row, *, executor=None):
    request = row["workspace"]
    result = {"operation": "prepare", "profile": request["profile"],
              "head": request["expected_sha"], "execution_available": False}
    if "operation_sha256" in request:
        result["operation_sha256"] = request["operation_sha256"]
    dispatched = False
    try:
        runtime = local_runtime(jobs.probe.root, jobs.policy)
        execute = row["workflow"] == "workspace_execute"
        authorize_request(jobs.policy, row["principal"], request, execute=execute,
                          request_key=row.get("request_key"), require_operation=True)
        if execute and executor is None:
            return "BLOCKED", {**result, "reason": "EXECUTION_BACKEND_UNAVAILABLE"}
        if request["profile"] == CODEX_PROFILE:
            from .codex_provider import require_checkout
            args = (runtime, jobs.policy, row["principal"], request["project"],
                    request["expected_sha"], request["profile"])
            snapshot = prepare_workspace(*args)
            _, entry, root = _binding(*args)
            if binding_digest(entry, root) != request["binding"]:
                raise PermissionError("WORKSPACE_BINDING_CHANGED")
            require_checkout(root, request["expected_sha"], request["codex_task"]["branch"])
            authorize_request(jobs.policy, row["principal"], request, execute=True)
            dispatched = True
            execution = executor(root, row, snapshot)
            verified = (execution.get("cleanup_verified") is True
                        and execution.get("effects_reconciled", True) is True
                        and execution.get("checkout_verified", True) is True
                        and execution.get("execution_id") == request["execution_id"])
            # A stopped failed turn is a functional failure, not an active
            # local effect. Keep the separate remote-review requirement.
            local_released = (execution.get("local_execution_released") is True
                              and execution.get("cleanup_verified") is True
                              and execution.get("process_group_stopped") is True
                              and execution.get("descendants_stopped") is True
                              and execution.get("checkout_verified") is True
                              and execution.get("execution_id") == request["execution_id"])
            state = ("SUCCEEDED" if verified and execution.get("exit_code") == 0
                     and execution.get("executor") == "codex" else
                     "FAILED" if local_released and execution.get("executor") == "codex"
                     else "BLOCKED")
            return state, {**result, **snapshot, "operation": "codex",
                           "execution_available": execution.get("started") is True,
                           "issue": request["codex_task"]["issue"], "pr": request["codex_task"]["pr"],
                           "reason": execution.get("reason"), "execution": execution}
        snapshot = materialize_workspace(runtime, jobs.policy, row["principal"], request["project"],
                                         request["expected_sha"], request["profile"],
                                         jobs.probe.root, row["id"], expected_binding=request["binding"], changes=request.get("changes"))
        local_runtime(jobs.probe.root, jobs.policy)
        if not execute:
            return "SUCCEEDED", {**result, **snapshot}
        authorize_request(jobs.policy, row["principal"], request, execute=True,
                          request_key=row.get("request_key"), require_operation=True)
        _, entry, root = _binding(runtime, jobs.policy, row["principal"], request["project"],
                                  request["expected_sha"], request["profile"])
        if binding_digest(entry, root) != request["binding"]:
            raise PermissionError("WORKSPACE_BINDING_CHANGED")
        # Only the registered direct backend.
        dispatched = True
        execution = executor(jobs.probe.root / ("workspace-" + row["id"]), row, snapshot)
        if "context_id" in request and (execution.get("cleanup_verified") is not True
                or execution.get("execution_id") != request.get("execution_id")):
            return "BLOCKED", {**result, **snapshot, "operation": "execute",
                               "reason": "CLEANUP_OR_EXECUTION_UNVERIFIED", "execution": execution}
        if type(execution.get("exit_code")) is not int:
            raise ValueError("EXECUTION_EVIDENCE_INVALID")
        if execution.get("started") is False:
            return "BLOCKED", {**result, **snapshot, "operation": "execute",
                               "reason": execution.get("reason"), "execution": execution}
        return ("SUCCEEDED" if execution["exit_code"] == 0 else "FAILED",
                {**result, **snapshot, "operation": "execute", "execution_available": True,
                 "reason": None, "execution": execution})
    except (PermissionError, ValueError, FileExistsError, FileNotFoundError) as exc:
        if not dispatched and row.get("effect_context") is not None:
            result["execution"] = {"cleanup_verified": True, "execution_id": request["execution_id"],
                                   "started": False}
        return "BLOCKED", {**result, "reason": "WORKSPACE_PREFLIGHT_BLOCKED",
                           "error_code": workspace_error_code(exc, "WORKSPACE_PREFLIGHT_BLOCKED")}
    except (OSError, RuntimeError) as exc:
        if not dispatched and row.get("effect_context") is not None:
            result["execution"] = {"cleanup_verified": True, "execution_id": request["execution_id"],
                                   "started": False}
        return "FAILED", {**result, "reason": "WORKSPACE_PREPARATION_FAILED",
                          "error_code": workspace_error_code(exc, "WORKSPACE_PREPARATION_FAILED")}

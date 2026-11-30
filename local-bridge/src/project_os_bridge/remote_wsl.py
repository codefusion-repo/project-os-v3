"""Operator-authorized administration on the existing supervised Job queue."""
import hashlib
import json
from pathlib import Path
import re
import time

from .github_context import PROJECT
from .github_operational import validate_entries
from .infisical import (ENROLLMENT, FOLDER, UUID, READ, SCOPE_FIELDS, InfisicalClient, InfisicalError, matches,
                        reader_available, reader_credential, reader_scopes, resource_reader,
                        validate_enrollment)
from .maintenance import private_bytes, unique
from .notifications import EMAIL, canonical, config as resend_config

MANIFEST = "remote-wsl-operations.json"
WORKFLOW = "remote_wsl_enrollment"
RESOURCE = "remote-wsl"
SCRIPT = "wsl-enrollment-v1"
DIGEST = re.compile(r"[0-9a-f]{64}")
JOB_ID = re.compile(r"[0-9a-f]{32}")
REQUEST_KEY = re.compile(r"[A-Za-z0-9_-]{1,80}")
MAX_CONFIG = 65536
# The same terminal predicate is used by the standalone upgrade coordinator.
PENDING_EFFECT = """j.workflow='remote_wsl_enrollment'
    AND j.state IN ('BLOCKED','FAILED','INTERRUPTED')
    AND json_extract(j.result,'$.reconciliation') IS NULL
    AND (json_extract(j.result,'$.effects') = 'uncertain'
         OR (json_extract(j.result,'$.effects') IS NULL
             AND (j.state IN ('FAILED','INTERRUPTED')
                  OR json_extract(j.result,'$.steps.profiles') IS NOT NULL)))"""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(data):
    return sha256(canonical(data).encode())


def read_journal(conn, job_id):
    row = conn.execute("SELECT journal FROM remote_wsl_effects WHERE job_id=?", (job_id,)).fetchone()
    return json.loads(row[0]) if row is not None else None


def effect_state(conn, job_id):
    journal = read_journal(conn, job_id)
    if journal is None or any(item["state"] == "pending" for item in journal.values()):
        return "uncertain"
    return "partial" if any(item["state"] == "verified" for item in journal.values()) else "none"


def protected_targets(live, target):
    return {name: {"digest": fingerprint([target, value]), "state": "protected"}
            for name, value in live.items()
            if value and (name != "resend_scope" or value["effective_since"])}


def read_manifest(path):
    from .workspace_jobs import WORKSPACE_OPS

    data = json.loads(private_bytes(path, MAX_CONFIG), object_pairs_hook=unique)
    required = {"script_sha256", "projects"}
    if not isinstance(data, dict) or not required <= set(data) <= required | {"infisical_read"}:
        raise ValueError("INVALID_REMOTE_WSL_POLICY")
    projects = data["projects"]
    if (not isinstance(data["script_sha256"], str) or not DIGEST.fullmatch(data["script_sha256"])
            or not isinstance(projects, dict) or len(projects) > 32
            or len({name.casefold() for name in projects}) != len(projects)):
        raise ValueError("INVALID_REMOTE_WSL_POLICY")
    if "infisical_read" in data:
        target = data["infisical_read"]
        if (not isinstance(target, dict) or set(target) != {"project_id", "environment", "path"}
                or not matches(UUID, target["project_id"]) or target["environment"] not in ("dev", "staging")
                or not matches(FOLDER, target["path"]) or target["path"] == "/" or len(target["path"]) > 256):
            raise ValueError("INVALID_REMOTE_WSL_INFISICAL_RESOURCE")
    entries = {}
    for project, plan in projects.items():
        required = {"approval", "entry", "register", "grants_before", "grants_after"}
        if (not isinstance(plan, dict) or not required <= set(plan) <= required | {"resend_recipient", "infisical"}
                or not isinstance(plan["approval"], str) or not JOB_ID.fullmatch(plan["approval"])
                or type(plan["register"]) is not bool):
            raise ValueError("INVALID_REMOTE_WSL_POLICY")
        entries[project] = plan["entry"]
        before, after = plan["grants_before"], plan["grants_after"]
        for ops in (before, after):
            if (not isinstance(ops, list) or len(ops) > len(WORKSPACE_OPS)
                    or not all(isinstance(op, str) and op in WORKSPACE_OPS for op in ops)
                    or len(set(ops)) != len(ops)):
                raise ValueError("INVALID_REMOTE_WSL_GRANTS")
        if not set(before) <= set(after) or not after:
            raise ValueError("INVALID_REMOTE_WSL_GRANTS")
        if "infisical" in plan:
            if plan["infisical"] is not None:
                validate_enrollment(plan["infisical"])
        if "resend_recipient" in plan:
            recipient = plan["resend_recipient"]
            if (project.casefold() == "installation" or not isinstance(recipient, str)
                    or len(recipient) > 254 or not EMAIL.fullmatch(recipient)):
                raise ValueError("INVALID_REMOTE_WSL_RECIPIENT")
    validate_entries(entries)
    if len({entry["repository_id"] for entry in entries.values()}) != len(entries):
        raise ValueError("INVALID_REMOTE_WSL_POLICY")
    return data


def augment_entries(entries, manifest):
    result = dict(entries)
    for project, plan in manifest["projects"].items():
        entry = plan["entry"]
        existing = entries.get(project)
        if existing is None and not plan["register"]:
            continue
        if existing not in (None, entry):
            continue
        if any(key != project and (key.casefold() == project.casefold()
               or other["repository_id"] == entry["repository_id"]) for key, other in result.items()):
            continue
        result[project] = entry
    return validate_entries(result)


class RemoteWSL:
    def __init__(self, policy, manifest):
        from . import wsl_enrollment_v1

        self.policy = policy
        self.manifest = manifest
        self.path = policy.root / MANIFEST
        self.script_path = Path(wsl_enrollment_v1.__file__)
        self.script_sha256 = wsl_enrollment_v1.SOURCE_SHA256
        target = manifest.get("infisical_read")
        self.infisical_reader = self.read_infisical_reader(target) if target is not None else None
        self.registered = set(policy.registered_at_startup)
        self.observed_grants = dict(policy.initial)
        self.observed_mail = {project for project, plan in manifest["projects"].items()
                             if "resend_recipient" in plan and wsl_enrollment_v1.resend_scope(
                                 policy.root, plan["resend_recipient"], project)[1]["scope"] == "configured"}

    def read_infisical_reader(self, target):
        try:
            return resource_reader(self.policy.root, target)
        except (OSError, ValueError, RecursionError):
            return None

    def instance_status(self, actor):
        from .wsl_enrollment_v1 import git_status

        manifest = self.require(actor)
        try:
            scopes = reader_scopes(self.policy.root)
        except (OSError, ValueError, RecursionError):
            scopes = []
        try:
            resend_config(self.policy.root)
            resend_available = True
        except (OSError, ValueError, RecursionError):
            resend_available = False
        try:
            self.require(actor, script=True)
            script_verified = True
        except PermissionError:
            script_verified = False
        result = {"scope": "installation", "authorized": True, "script_verified": script_verified,
                  "staged_enrollment_count": len(manifest["projects"]),
                  "loaded_enrollment_count": len(self.manifest["projects"]),
                  "git": git_status(),
                  "infisical": {"configured": bool(scopes),
                                "available": any(reader_available(self.policy.root, scope) for scope in scopes)},
                  "resend": {"configured": resend_available, "available": resend_available}}
        for provider in ("infisical", "resend"):
            result[provider].update(authenticated="not_checked", authorized="resource_required")
        if self.require(actor) != manifest:
            raise PermissionError("DENIED")
        return result

    def infisical_project_reader(self, actor, project_id):
        """Select an existing reader for project metadata only, not secret access."""
        bindings = self.policy.infisical
        if bindings is None:
            raise PermissionError("DENIED")
        try:
            live = bindings.read()
            # Do not bypass a revoked or changed exact binding via the shared reader.
            aliases = set()
            if project_id is not None:
                aliases = {alias for alias, scope in bindings.bindings.items()
                           if scope.get("project_id") == project_id}
                aliases |= {alias for alias, scope in live.items()
                            if isinstance(scope, dict) and scope.get("project_id") == project_id
                            and alias != ENROLLMENT}
            scopes = []
            if aliases:
                for alias in aliases:
                    self.policy.require(actor, READ, alias)
                    bindings.check_binding(alias)
                    scope = bindings.bindings.get(alias)
                    if scope is None or scope.get("project_id") != project_id:
                        raise PermissionError("DENIED")
                    scopes.append(scope)
            else:
                scope = bindings.enrollment
                if scope is None or live.get(ENROLLMENT) != scope:
                    raise PermissionError("DENIED")
                scopes.append(scope)
            # Environment is not part of the metadata reader identity.
            fields = SCOPE_FIELDS - {"environment"}
            readers = [{key: scope[key] for key in fields} for scope in scopes]
            if not readers or any(reader != readers[0] for reader in readers):
                raise PermissionError("DENIED")
            return ({**readers[0], "project_id": project_id} if project_id is not None
                    else readers[0])
        except (OSError, ValueError, KeyError, TypeError):
            raise PermissionError("DENIED") from None

    def infisical_status(self, actor, target, check):
        root = self.policy.root
        discovery = set(target) == {"project_name"}
        metadata_only = set(target) == {"project_id"}
        if discovery:
            name = target["project_name"]
            if not isinstance(name, str) or not 1 <= len(name) <= 128 or not name.isprintable() or name != name.strip():
                raise PermissionError("DENIED")
        elif (not matches(UUID, target.get("project_id")) or (not metadata_only and (
                set(target) != {"project_id", "environment", "path"}
                or target["environment"] not in ("dev", "staging")
                or not matches(FOLDER, target["path"]) or target["path"] == "/" or len(target["path"]) > 256))):
            raise PermissionError("DENIED")
        resolved = None

        def approved_reader():
            check()
            manifest = self.require(actor)
            if discovery:
                reader = self.infisical_project_reader(actor, None)
                if resolved is not None:
                    # Discovery must not bypass an existing binding or its revocation.
                    exact = self.infisical_project_reader(actor, resolved)
                    if exact != {**reader, "project_id": resolved}:
                        raise PermissionError("DENIED")
                return reader
            if metadata_only:
                return self.infisical_project_reader(actor, target["project_id"])
            if self.manifest.get("infisical_read") == target and manifest.get("infisical_read") == target:
                observed = self.read_infisical_reader(target)
                if observed != self.infisical_reader:
                    raise PermissionError("DENIED")
                return observed
            # Reuse exact existing reader grants, never the organization-wide
            # enrollment identity or a build-only grant as new read authority.
            scopes = []
            bindings = self.policy.infisical
            if bindings is not None:
                for alias, scope in bindings.bindings.items():
                    if scope.get("project_id") != target["project_id"]:
                        continue
                    try:
                        self.policy.require(actor, READ, alias)
                        bindings.check_binding(alias)
                    except (PermissionError, InfisicalError):
                        continue
                    scopes.append(scope)
            observed = resource_reader(root, target, approved_scopes=scopes)
            if observed is None:
                raise PermissionError("DENIED")
            return observed

        reader = approved_reader()

        def current():
            if approved_reader() != reader:
                raise PermissionError("DENIED")

        current()
        result = {"configured": reader is not None, "available": False,
                  "authenticated": "not_checked", "authorized": "not_checked"}
        if reader is None or not reader_available(root, reader):
            return result
        result["available"] = True
        with InfisicalClient(reader, reader_credential(root, reader), current) as client:
            try:
                client.login()
                result["authenticated"] = "verified"
                result["authorized"] = "unverified"
                if discovery:
                    resolved = client.discover_project(name)
                    current()
                    entry = client.project_metadata(project_id=resolved)
                    if name not in (entry.get("name"), entry.get("slug")):
                        raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
                    result["project_id"] = resolved
                elif metadata_only:
                    client.project_metadata()
                else:
                    details = client.project_details()
                    client.verify_folders(details)
                    client.secrets(details[0], target["path"])
                result["authorized"] = "verified"
            except InfisicalError as exc:
                result["reason"] = exc.code
                if result["authenticated"] == "not_checked":
                    result["authenticated"] = "unverified"
                elif exc.code in {"INFISICAL_DENIED", "INFISICAL_AUTH_REQUIRED"}:
                    result["authorized"] = "denied"
        current()
        return result

    def require(self, actor, project=None, *, script=False, check_registry=True):
        if actor != self.policy.verifier.subject or not self.policy.verifier.enabled():
            raise PermissionError("DENIED")
        try:
            current = read_manifest(self.path)
            if current["script_sha256"] != self.manifest["script_sha256"]:
                raise PermissionError("DENIED")
            if script and (self.script_sha256 != current["script_sha256"]
                           or sha256(self.script_path.read_bytes()) != self.script_sha256):
                raise PermissionError("DENIED")
            if project is None:
                return current
            startup = self.manifest["projects"][project]
            plan = current["projects"][project]
            if ({**plan, "approval": startup["approval"]} != startup
                    or self.policy.initial_entries.get(project) != plan["entry"]):
                raise PermissionError("DENIED")
            if not check_registry:
                return plan
            from .github_operational import registry_entries
            entries = registry_entries(self.policy.runtime)
            entry = entries.get(project)
            if (entry != plan["entry"] and (entry is not None or not plan["register"] or project in self.registered)
                    or any(name != project and (name.casefold() == project.casefold()
                           or other["repository_id"] == plan["entry"]["repository_id"])
                           for name, other in entries.items())):
                raise PermissionError("DENIED")
            return plan
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            raise PermissionError("DENIED") from None

    def resolve(self, actor, project):
        if not isinstance(project, str) or not PROJECT.fullmatch(project):
            raise PermissionError("DENIED")
        matches = [name for name in self.manifest["projects"] if name.casefold() == project.casefold()]
        if len(matches) != 1:
            raise PermissionError("DENIED")
        self.require(actor, matches[0])
        return matches[0]

    def request(self, actor, project, request_key, continue_from=None):
        if not isinstance(request_key, str) or not REQUEST_KEY.fullmatch(request_key):
            raise ValueError("INVALID_REMOTE_WSL_REQUEST")
        plan = self.require(actor, project, script=True)
        # Bind private targets without returning a digest of unsalted private data.
        request = {"project": project, "script": SCRIPT, "script_sha256": self.script_sha256,
                   "target_sha256": fingerprint(plan)}
        if continue_from is not None:
            if not isinstance(continue_from, str) or not JOB_ID.fullmatch(continue_from):
                raise ValueError("INVALID_REMOTE_WSL_REQUEST")
            request["continue_from"] = continue_from
        request["operation_sha256"] = fingerprint([actor, request_key, request])
        return request

    def authorize(self, actor, request, key):
        try:
            if request != self.request(actor, request["project"], key, request.get("continue_from")):
                raise PermissionError("DENIED")
        except (ValueError, KeyError, TypeError):
            raise PermissionError("DENIED") from None

    def preview(self, actor, project, request_key, continue_from=None):
        project = self.resolve(actor, project)
        request = self.request(actor, project, request_key, continue_from)
        plan = self.require(actor, project)
        effects = ["verify-git", "verify-repository", "verify-profiles"]
        if plan["register"]:
            effects.append("register-selected-repository")
        if set(plan["grants_before"]) != set(plan["grants_after"]):
            effects.append("apply-operator-approved-project-grants")
        if "infisical" in plan:
            effects.append("verify-and-enroll-existing-infisical-project")
        if "resend_recipient" in plan:
            effects.append("configure-forward-only-internal-notification-scope")
        return {key: value for key, value in request.items() if key != "target_sha256"} | {"effects": effects}

    def admit(self, conn, actor, request, plan):
        from .core import QueueLimitError
        from .wsl_enrollment_v1 import local_targets

        project = request["project"]
        approval = plan["approval"]
        parent = request.get("continue_from")
        target = request["target_sha256"]
        if fingerprint(plan) != target:
            raise PermissionError("DENIED")
        history = conn.execute(
            "SELECT j.id,j.principal,j.state,j.result,i.request,i.approval,e.authority,"
            f"({PENDING_EFFECT}) AS pending FROM remote_wsl_inputs i JOIN jobs j ON j.id=i.job_id "
            "LEFT JOIN remote_wsl_effects e ON e.job_id=j.id WHERE i.project=?",
            (project,)).fetchall()
        if any(row["pending"] for row in history):
            raise QueueLimitError("REMOTE_WSL_RECONCILIATION_REQUIRED")
        same_scope = [row for row in history if
                      json.loads(row["request"])["target_sha256"] ==
                      fingerprint({**plan, "approval": row["authority"] or row["approval"]})]
        if parent is None and (same_scope or any(row["approval"] == approval for row in history)):
            raise ValueError("REMOTE_WSL_APPROVAL_ALREADY_USED")
        if any(row["state"] in {"QUEUED", "RUNNING"} for row in history):
            raise QueueLimitError("REMOTE_WSL_RECONCILIATION_REQUIRED")
        if parent is None:
            return approval, protected_targets(local_targets(self, project, plan), target)
        previous = next((row for row in same_scope if row["id"] == parent and row["principal"] == actor), None)
        if (previous is None or (previous["authority"] or previous["approval"]) != approval
                or json.loads(previous["request"])["script_sha256"] != request["script_sha256"]):
            raise PermissionError("DENIED")
        result = json.loads(previous["result"] or "{}")
        journal = read_journal(conn, parent)
        if (previous["state"] not in {"BLOCKED", "FAILED", "INTERRUPTED", "CANCELLED"}
                or result.get("continuation_available") is not True or journal is None):
            raise ValueError("REMOTE_WSL_CONTINUATION_UNAVAILABLE")
        slot = fingerprint([approval, parent])
        if any(row["approval"] == slot for row in history):
            raise ValueError("REMOTE_WSL_CONTINUATION_ALREADY_USED")
        live = local_targets(self, project, plan)
        if any(item["digest"] != fingerprint([target, live[name]]) for name, item in journal.items()):
            raise PermissionError("DENIED")
        return slot, protected_targets(live, target) | {
            name: {**item, "state": "protected"} for name, item in journal.items()}

    def access_job(self, jobs, actor, job_id, *, check_registry=True):
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise PermissionError("DENIED")
        with jobs.transaction() as conn:
            row = conn.execute(
                "SELECT i.request,i.approval,e.authority FROM jobs j JOIN remote_wsl_inputs i ON j.id=i.job_id "
                "LEFT JOIN remote_wsl_effects e ON e.job_id=j.id "
                "WHERE j.id=? AND j.principal=? AND j.resource=? AND j.workflow=?",
                (job_id, actor, RESOURCE, WORKFLOW)).fetchone()
        if row is None:
            raise PermissionError("DENIED")
        request = json.loads(row["request"])
        plan = self.require(actor, request["project"], check_registry=check_registry)
        if request["target_sha256"] != fingerprint({**plan, "approval": row["authority"] or row["approval"]}):
            raise PermissionError("DENIED")
        return request

    def run(self, jobs, row, enabled):
        from .wsl_enrollment_v1 import apply_enrollment

        request = row["admin"]
        actor, project = row["principal"], request["project"]

        def check():
            if not enabled() or time.time() >= row["admin_expires"]:
                raise PermissionError("DENIED")
            self.authorize(actor, request, row["request_key"])

        result = {key: request[key] for key in ("project", "script", "script_sha256", "operation_sha256")}
        steps = result["steps"] = {}
        if "continue_from" in request:
            result["continue_from"] = request["continue_from"]

        def record(name, value, state):
            with jobs.transaction() as conn:
                journal = read_journal(conn, row["id"])
                if journal is None:
                    raise PermissionError("DENIED")
                journal[name] = {"digest": fingerprint([request["target_sha256"], value]), "state": state}
                conn.execute("UPDATE remote_wsl_effects SET journal=? WHERE job_id=?",
                             (json.dumps(journal), row["id"]))

        try:
            check()
            with jobs.transaction() as conn:
                journal = read_journal(conn, row["id"])
            if journal is None:
                raise PermissionError("DENIED")
            apply_enrollment(self, actor, project, check, steps, record, journal, request["target_sha256"])
            check()
        except PermissionError:
            state, reason = "BLOCKED", "AUTHORIZATION_OR_TARGET_CHANGED"
        except Exception as exc:
            from .wsl_enrollment_v1 import EnrollmentBlocked
            reason = exc.code if isinstance(exc, EnrollmentBlocked) else "ENROLLMENT_UNCONFIRMED"
            state = "BLOCKED" if isinstance(exc, EnrollmentBlocked) else "FAILED"
        else:
            return "SUCCEEDED", result
        return state, result | {"reason": reason}

    def status(self, jobs, actor, project, check, job_id=None):
        from .wsl_enrollment_v1 import observe

        if project is None:
            if job_id is not None:
                raise PermissionError("DENIED")
            return self.instance_status(actor)
        project = self.resolve(actor, project)
        plan = self.require(actor, project)

        def current():
            check()
            self.require(actor, project)

        result = observe(self, jobs, actor, project, plan, current, job_id=job_id)
        current()
        return result

    def reconcile(self, jobs, actor, job_id, check):
        """Read exact local targets while the original Job remains terminal."""
        from .lifecycle import exclusive_lifecycle
        from .worker import exclusive_worker
        from .wsl_enrollment_v1 import local_targets

        request = self.access_job(jobs, actor, job_id, check_registry=False)
        project = request["project"]
        with exclusive_worker(jobs), exclusive_lifecycle():
            check()
            plan = self.require(actor, project, check_registry=False)
            with jobs.transaction() as conn:
                row = conn.execute(
                    "SELECT j.state,j.result,i.approval,e.authority "
                    "FROM jobs j JOIN remote_wsl_inputs i ON j.id=i.job_id "
                    "LEFT JOIN remote_wsl_effects e ON j.id=e.job_id WHERE j.id=?", (job_id,)).fetchone()
                if row is None or row["state"] not in {"BLOCKED", "FAILED", "INTERRUPTED", "CANCELLED"}:
                    raise ValueError("REMOTE_WSL_RECONCILIATION_UNAVAILABLE")
                result = json.loads(row["result"] or "{}")
                journal = read_journal(conn, job_id)
            authority = row["authority"] or row["approval"]
            target = request["target_sha256"]
            if target != fingerprint({**plan, "approval": authority}):
                raise PermissionError("DENIED")
            if "reconciliation" not in result:
                # Older jobs did not commit the expected binding, so a live
                # binding of unknown identity cannot resolve their uncertainty.
                if journal is None and "infisical" in plan:
                    raise ValueError("REMOTE_WSL_OPERATOR_RECONCILIATION_REQUIRED")
                required = (None if journal is None else
                            {name for name, item in journal.items() if item["state"] == "pending"})
                live = local_targets(self, project, plan, required=required)
                matches = {name: name in live and item["digest"] == fingerprint([target, live[name]])
                           for name, item in (journal or {}).items()}
                snapshot = {"registry": live["registry"] == plan["entry"] if "registry" in live else "unavailable",
                            "grants": live["grants"] == sorted(plan["grants_after"]) if "grants" in live else "unavailable",
                            "recorded_targets_match": matches}
                if "resend_recipient" in plan:
                    scope = live.get("resend_scope")
                    snapshot["resend_scope"] = ("unavailable" if scope is None else
                        "configured" if scope["effective_since"] else
                        "absent" if scope["recipient_configured"] else "recipient_not_preconfigured")
                if "infisical" in plan:
                    for name in ("infisical_binding", "infisical_policy"):
                        snapshot[name] = ("unavailable" if name not in live else
                            "matches" if matches.get(name) else "absent" if live[name] is None else
                            "changed" if name in matches else "unconfirmed")
                result["reconciliation"] = snapshot
                result["continuation_available"] = journal is not None and all(matches.values())
                check()
                if self.require(actor, project, check_registry=False) != plan:
                    raise PermissionError("DENIED")
                with jobs.transaction() as conn:
                    conn.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(result), job_id))
            check()
            current = self.require(actor, project, check_registry=False)
            return {"job_id": job_id, "state": row["state"], "targets": result["reconciliation"],
                    "continuation_available": (result.get("continuation_available", False)
                                               and current["approval"] == authority
                                               and request["script_sha256"] == self.script_sha256)}

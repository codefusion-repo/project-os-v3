"""Operator-authorized administration on the existing supervised Job queue."""
import hashlib
import json
from pathlib import Path
import re
import sys
import time

from .github_context import PROJECT
from .github_operational import FLAG, registry_entries
from .infisical import (ENROLLMENT, PROJECT_ENROLLMENT, connection_only, FOLDER, UUID, READ, ENROLL, SCOPE_FIELDS, InfisicalClient, InfisicalError, matches,
                        reader_available, reader_credential, reader_scopes, resource_reader)
from .maintenance import private_bytes, unique
from .notifications import canonical, config as resend_config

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
            if value or name == "infisical_binding"}


def journal_matches(journal, live, target):
    return {name: name in live and item["digest"] == fingerprint([target, live[name]])
            for name, item in journal.items()}


def read_manifest(path):
    """Read installation consent only. Legacy target plans confer no authority."""
    data = json.loads(private_bytes(path, MAX_CONFIG), object_pairs_hook=unique)
    if isinstance(data, dict) and set(data) == {"enabled"} and data["enabled"] is True:
        return {"enabled": True}
    # Preserve the existing opt-in on upgrade; never activate a legacy plan.
    if (isinstance(data, dict) and {"script_sha256", "projects"} <= set(data) <=
            {"script_sha256", "projects", "infisical_read"}
            and isinstance(data["script_sha256"], str) and DIGEST.fullmatch(data["script_sha256"])
            and isinstance(data["projects"], dict)):
        return {"enabled": True}
    raise ValueError("INVALID_REMOTE_WSL_CONSENT")


class RemoteWSL:
    def __init__(self, policy, manifest):
        from . import wsl_enrollment_v1

        self.policy = policy
        self.manifest = manifest
        self.path = policy.root / MANIFEST
        self.script_path = Path(wsl_enrollment_v1.__file__)
        self.script_sha256 = wsl_enrollment_v1.SOURCE_SHA256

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
                  "destination_approval_required": False,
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
                or target["environment"] not in ("dev", "staging", "prod")
                or not matches(FOLDER, target["path"]) or target["path"] == "/" or len(target["path"]) > 256))):
            raise PermissionError("DENIED")
        resolved = None

        def approved_reader():
            check()
            self.require(actor)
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
        credential = reader_credential(root, reader)
        original = private_bytes(credential, 8192)

        def credential_current():
            current()
            if private_bytes(credential, 8192) != original:
                raise PermissionError("DENIED")

        with InfisicalClient(reader, credential, credential_current) as client:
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
        credential_current()
        return result

    def require(self, actor, project=None, *, script=False, enroll_infisical=False, diagnostic=False, environment=None):
        if (actor != self.policy.verifier.subject or not self.policy.verifier.enabled()
                or (diagnostic and (script or enroll_infisical))
                or (environment is not None and (not enroll_infisical or environment not in ("dev", "staging", "prod")))):
            raise PermissionError("DENIED")
        try:
            current = read_manifest(self.path)
            if current != self.manifest:
                raise PermissionError("DENIED")
            if script and sha256(self.script_path.read_bytes()) != self.script_sha256:
                raise PermissionError("DENIED")
            if project is None:
                return current
            if private_bytes(self.policy.root / FLAG, 0) != b"":
                raise PermissionError("DENIED")
            entries = registry_entries(self.policy.runtime)
            if diagnostic:
                if (not PROJECT.fullmatch(project) or
                        sum(alias.casefold() == project.casefold() for alias in entries) != 1):
                    raise PermissionError("DENIED")
            elif project != self.policy.canonical_project(project):
                raise PermissionError("DENIED")
            entry = entries[project] if diagnostic else self.policy.project_entry(project, entries=entries, verify=True)
            if sum(other["repository_id"] == entry["repository_id"] for other in entries.values()) != 1:
                raise PermissionError("DENIED")
            ops = self.policy.current().get(project, frozenset())
            if not diagnostic and not ops:
                raise PermissionError("DENIED")
            plan = {"entry": entry, "grants": sorted(ops)}
            if enroll_infisical:
                self.policy.require(actor, ENROLL, project)
                bindings = self.policy.infisical
                if bindings is None:
                    raise PermissionError("DENIED")
                live = bindings.read()
                binding = bindings.bindings.get(project)
                bindings.check_binding(project)
                scope = bindings.enrollment_policy(project)
                default = live.get(ENROLLMENT)
                if live.get(PROJECT_ENROLLMENT, {}).get(project, None if connection_only(default) else default) != scope:
                    raise PermissionError("DENIED")
                from .infisical import select_environment
                if scope is not None:
                    if scope.get("environment") is None and environment is None:
                        raise PermissionError("INFISICAL_ENVIRONMENT_REQUIRED")
                    if environment is not None and scope.get("environment", environment) != environment:
                        raise PermissionError("DENIED")
                    plan["infisical"] = {"policy_sha256": fingerprint(scope)}
                elif binding is not None:
                    select_environment(binding, environment)
                    plan["infisical"] = {"binding_sha256": fingerprint(binding)}
                else:
                    raise PermissionError("DENIED")
                if environment is not None:
                    plan["infisical"]["environment"] = environment
                    identity = scope if scope is not None else select_environment(binding, environment)
                    plan["infisical"]["credential_revision"] = fingerprint(bindings.credential_revision(identity))
            return plan
        except (OSError, ValueError, KeyError, TypeError, RecursionError, InfisicalError):
            raise PermissionError("DENIED") from None

    def resolve(self, actor, project):
        self.require(actor)
        canonical_project = self.policy.canonical_project(project)
        self.require(actor, canonical_project)
        return canonical_project

    def request(self, actor, project, request_key, continue_from=None, *, enroll_infisical=False, environment=None):
        if (not isinstance(request_key, str) or not REQUEST_KEY.fullmatch(request_key)
                or type(enroll_infisical) is not bool):
            raise ValueError("INVALID_REMOTE_WSL_REQUEST")
        plan = self.require(actor, project, script=True, enroll_infisical=enroll_infisical, environment=environment)
        request = {"project": project, "script": SCRIPT, "script_sha256": self.script_sha256,
                   "target_sha256": fingerprint(plan), "enroll_infisical": enroll_infisical}
        if environment is not None:
            request["environment"] = environment
        if enroll_infisical and "policy_sha256" in plan.get("infisical", {}):
            from .wsl_enrollment_v1 import local_targets
            live = local_targets(self, project, plan)
            request["binding_precondition_sha256"] = fingerprint(live["infisical_binding"])
        if continue_from is not None:
            if not isinstance(continue_from, str) or not JOB_ID.fullmatch(continue_from):
                raise ValueError("INVALID_REMOTE_WSL_REQUEST")
            request["continue_from"] = continue_from
        request["operation_sha256"] = fingerprint([actor, request_key, request])
        return request

    def authorize(self, actor, request, key):
        try:
            expected = self.request(actor, request["project"], key, request.get("continue_from"),
                                    enroll_infisical=request["enroll_infisical"], environment=request.get("environment"))
            # A binding change made by this Job must not invalidate its stable
            # authority. Admission and the durable journal guard the effect.
            expected.pop("operation_sha256")
            if "binding_precondition_sha256" in request:
                if ("binding_precondition_sha256" not in expected
                        or not DIGEST.fullmatch(request["binding_precondition_sha256"])):
                    raise PermissionError("DENIED")
                expected["binding_precondition_sha256"] = request["binding_precondition_sha256"]
            else:
                expected.pop("binding_precondition_sha256", None)  # Historical request.
            expected["operation_sha256"] = fingerprint([actor, key, expected])
            if request != expected:
                raise PermissionError("DENIED")
        except (ValueError, KeyError, TypeError):
            raise PermissionError("DENIED") from None

    def preview(self, actor, project, request_key, continue_from=None, *, enroll_infisical=False, environment=None):
        project = self.resolve(actor, project)
        request = self.request(actor, project, request_key, continue_from, enroll_infisical=enroll_infisical, environment=environment)
        effects = ["verify-git", "verify-repository", "verify-profiles", "verify-existing-grants"]
        if enroll_infisical:
            effects.append("verify-and-enroll-existing-infisical-project")
        return {key: value for key, value in request.items() if key not in {"target_sha256", "binding_precondition_sha256"}} | {"effects": effects}

    def admit(self, conn, actor, request):
        from .core import QueueLimitError
        from .wsl_enrollment_v1 import local_targets

        project = request["project"]
        parent = request.get("continue_from")
        target = request["target_sha256"]
        plan = self.require(actor, project, script=True, enroll_infisical=request["enroll_infisical"],
                            environment=request.get("environment"))
        if fingerprint(plan) != target:
            raise PermissionError("DENIED")
        history = conn.execute(
            "SELECT j.id,j.principal,j.state,j.result,i.request,i.approval,e.authority,"
            f"({PENDING_EFFECT}) AS pending FROM remote_wsl_inputs i JOIN jobs j ON j.id=i.job_id "
            "LEFT JOIN remote_wsl_effects e ON e.job_id=j.id WHERE i.project=? ORDER BY j.created,j.id",
            (project,)).fetchall()
        if any(row["pending"] or row["state"] in {"QUEUED", "RUNNING"} for row in history):
            raise QueueLimitError("REMOTE_WSL_RECONCILIATION_REQUIRED")
        same_scope = [row for row in history if row["principal"] == actor
                      and json.loads(row["request"]).get("target_sha256") == target
                      and row["authority"] == target]
        live = local_targets(self, project, plan)
        if ("binding_precondition_sha256" in request
                and request["binding_precondition_sha256"] != fingerprint(live.get("infisical_binding"))):
            raise PermissionError("DENIED")
        if parent is None:
            if request["enroll_infisical"]:
                # A removed binding is not a request to restore it. An incomplete
                # mutation must be continued under its original journal.
                prior = [row for row in history if json.loads(row["request"]).get("enroll_infisical")]
                if prior and (prior[-1]["state"] != "SUCCEEDED" or not live.get("infisical_binding")):
                    raise ValueError("REMOTE_WSL_CONTINUATION_REQUIRED")
            return fingerprint([actor, request["operation_sha256"]]), protected_targets(live, target)
        previous = next((row for row in same_scope if row["id"] == parent), None)
        if previous is None:
            raise PermissionError("DENIED")
        original = json.loads(previous["request"])
        if any(original.get(field) != request.get(field)
               for field in ("script", "script_sha256", "enroll_infisical", "environment")):
            raise PermissionError("DENIED")
        result = json.loads(previous["result"] or "{}")
        journal = read_journal(conn, parent)
        if (previous["state"] not in {"BLOCKED", "FAILED", "INTERRUPTED", "CANCELLED"}
                or "reconciliation" not in result or not journal):
            raise ValueError("REMOTE_WSL_CONTINUATION_UNAVAILABLE")
        slot = fingerprint([actor, parent])
        if any(row["approval"] == slot for row in history):
            raise ValueError("REMOTE_WSL_CONTINUATION_ALREADY_USED")
        if not all(journal_matches(journal, live, target).values()):
            raise PermissionError("DENIED")
        return slot, protected_targets(live, target) | {
            name: {**item, "state": "protected" if item["state"] == "protected" else "reconciled"}
            for name, item in journal.items()}

    def _job_request(self, jobs, actor, job_id, *, allow_missing_journal=False):
        self.require(actor)
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise PermissionError("DENIED")
        with jobs.transaction() as conn:
            row = conn.execute(
                "SELECT i.request,e.authority FROM jobs j JOIN remote_wsl_inputs i ON j.id=i.job_id "
                "LEFT JOIN remote_wsl_effects e ON e.job_id=i.job_id "
                "WHERE j.id=? AND j.principal=? AND j.resource=? AND j.workflow=?",
                (job_id, actor, RESOURCE, WORKFLOW)).fetchone()
        if row is None:
            raise PermissionError("DENIED")
        request = json.loads(row["request"])
        if (type(request.get("enroll_infisical")) is not bool
                or ("environment" in request and (not request["enroll_infisical"] or request["environment"] not in ("dev", "staging", "prod")))
                or not PROJECT.fullmatch(request.get("project", ""))
                or not DIGEST.fullmatch(request.get("target_sha256", ""))
                or (row["authority"] != request["target_sha256"]
                    and not (allow_missing_journal and row["authority"] is None))):
            raise PermissionError("DENIED")
        return request

    def access_job(self, jobs, actor, job_id):
        request = self._job_request(jobs, actor, job_id)
        plan = self.require(actor, request["project"], enroll_infisical=request["enroll_infisical"], environment=request.get("environment"))
        if request["target_sha256"] != fingerprint(plan):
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
        if "environment" in request:
            result["environment"] = request["environment"]
        if "continue_from" in request:
            result["continue_from"] = request["continue_from"]

        def record(name, value, state):
            with jobs.transaction() as conn:
                journal = read_journal(conn, row["id"])
                if journal is None:
                    raise PermissionError("DENIED")
                # The parent's write was observed at reconciliation. A later
                # continuation can verify it but cannot write over that effect.
                if state == "pending" and journal.get(name, {}).get("state") == "reconciled":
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
            plan = self.require(actor, project, script=True, enroll_infisical=request["enroll_infisical"], environment=request.get("environment"))
            apply_enrollment(self, actor, project, plan, check, steps, record, journal, request["target_sha256"])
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
        self.require(actor)
        try:
            if not isinstance(project, str) or not PROJECT.fullmatch(project):
                raise PermissionError("DENIED")
            aliases = [alias for alias in registry_entries(self.policy.runtime)
                       if alias.casefold() == project.casefold()]
            if len(aliases) != 1:
                raise PermissionError("DENIED")
            project = aliases[0]
        except (OSError, ValueError, TypeError):
            raise PermissionError("DENIED") from None
        plan = self.require(actor, project, diagnostic=True)

        def current():
            check()
            if self.require(actor, project, diagnostic=True) != plan:
                raise PermissionError("DENIED")

        result = observe(self, jobs, actor, project, plan, current, job_id=job_id)
        current()
        return result

    def reconcile(self, jobs, actor, job_id, check, *, owner_local=False):
        """Read exact local targets while the original Job remains terminal."""
        from .lifecycle import exclusive_lifecycle
        from .maintenance_guard import require_no_installation
        from .worker import exclusive_worker
        from .wsl_enrollment_v1 import local_targets

        # The installation grant and original Job owner authorize only local,
        # sanitized reconciliation of already-recorded effects, even if a
        # project grant was revoked. They do not authorize continuation.
        request = self._job_request(jobs, actor, job_id, allow_missing_journal=True)
        project = request["project"]
        target = request["target_sha256"]
        plan = {"infisical": None} if request["enroll_infisical"] else {}

        def current_authority():
            try:
                current = self.require(actor, project, script=True, enroll_infisical=request["enroll_infisical"],
                                       environment=request.get("environment"))
                return request["script_sha256"] == self.script_sha256 and fingerprint(current) == target
            except PermissionError:
                return False

        with exclusive_worker(jobs), exclusive_lifecycle():
            if owner_local:
                require_no_installation(Path(sys.executable))
            check()
            self.require(actor)
            with jobs.transaction() as conn:
                row = conn.execute(
                    "SELECT j.state,j.result,j.request_key,i.approval,e.authority "
                    "FROM jobs j JOIN remote_wsl_inputs i ON j.id=i.job_id "
                    "LEFT JOIN remote_wsl_effects e ON j.id=e.job_id WHERE j.id=?", (job_id,)).fetchone()
                if row is None or row["state"] not in {"BLOCKED", "FAILED", "INTERRUPTED", "CANCELLED"}:
                    raise ValueError("REMOTE_WSL_RECONCILIATION_UNAVAILABLE")
                result = json.loads(row["result"] or "{}")
                journal = read_journal(conn, job_id)
                recovered = journal is None
                first = "reconciliation" not in result
                if recovered:
                    # For this reviewed script, enrollment can only change the
                    # local binding. Its frozen precondition can prove that the
                    # observed binding is still the original one.
                    original_binding = request.get("binding_precondition_sha256")
                    parent = request.get("continue_from")
                    approval = fingerprint([actor, parent or request.get("operation_sha256")])
                    if (not owner_local or not request.get("environment") or original_binding is None
                            or row["approval"] != approval or not current_authority()):
                        raise ValueError("REMOTE_WSL_OPERATOR_RECONCILIATION_REQUIRED")
                    self.authorize(actor, request, row["request_key"])
                    live = local_targets(self, project, plan)
                    if fingerprint(live["infisical_binding"]) != original_binding:
                        raise ValueError("REMOTE_WSL_OPERATOR_RECONCILIATION_REQUIRED")
                    journal = protected_targets(live, target)
                    conn.execute("INSERT INTO remote_wsl_effects(job_id,authority,journal) VALUES(?,?,?)",
                                 (job_id, target, json.dumps(journal)))
                else:
                    if row["authority"] != target or not journal:
                        raise PermissionError("DENIED")
                    required = {name for name, item in journal.items() if first and item["state"] == "pending"}
                    live = local_targets(self, project, plan, required=required)
                matches = journal_matches(journal, live, target)
                if first or recovered:
                    snapshot = {"registry": matches.get("registry", "unavailable"),
                                "grants": matches.get("grants", "unavailable"),
                                "recorded_targets_match": matches}
                    if "infisical" in plan:
                        for name in ("infisical_binding", "infisical_policy"):
                            snapshot[name] = ("unavailable" if name not in live else
                                "matches" if matches.get(name) else "absent" if live[name] is None else
                                "changed" if name in matches else "unconfirmed")
                    if recovered:
                        snapshot["binding_precondition_verified"] = True
                    result["reconciliation"] = snapshot
                    conn.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(result), job_id))
                used = conn.execute("SELECT 1 FROM remote_wsl_inputs WHERE project=? AND approval=?",
                                    (project, fingerprint([actor, job_id]))).fetchone() is not None
                available = not used and all(matches.values()) and current_authority()
                if recovered and not available:
                    raise ValueError("REMOTE_WSL_OPERATOR_RECONCILIATION_REQUIRED")
                check()
                self.require(actor)
            return {"job_id": job_id, "state": row["state"], "targets": result["reconciliation"],
                    "continuation_available": available}

"""Operator-authorized administration on the existing supervised Job queue."""
import hashlib
import json
import os
from pathlib import Path
import re
import time

from .github_context import PROJECT
from .github_operational import validate_entries
from .infisical import validate_enrollment
from .maintenance import private_bytes, unique
from .notifications import EMAIL, canonical
from .workspace_profiles import CODEX_PROFILE, PROFILES

MANIFEST = "remote-wsl-operations.json"
WORKFLOW = "remote_wsl_enrollment"
RESOURCE = "remote-wsl"
SCRIPT = "wsl-enrollment-v1"
DIGEST = re.compile(r"[0-9a-f]{64}")
JOB_ID = re.compile(r"[0-9a-f]{32}")
REQUEST_KEY = re.compile(r"[A-Za-z0-9_-]{1,80}")
MAX_CONFIG = 65536


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(data):
    return sha256(canonical(data).encode())


def read_manifest(path):
    from .workspace_jobs import WORKSPACE_OPS

    data = json.loads(private_bytes(path, MAX_CONFIG), object_pairs_hook=unique)
    if not isinstance(data, dict) or set(data) != {"script_sha256", "projects"}:
        raise ValueError("INVALID_REMOTE_WSL_POLICY")
    projects = data["projects"]
    if (not isinstance(data["script_sha256"], str) or not DIGEST.fullmatch(data["script_sha256"])
            or not isinstance(projects, dict) or not 1 <= len(projects) <= 32
            or len({name.casefold() for name in projects}) != len(projects)):
        raise ValueError("INVALID_REMOTE_WSL_POLICY")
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
        self.registered = set(policy.registered_at_startup)
        self.observed_grants = dict(policy.initial)
        self.observed_mail = {project for project, plan in manifest["projects"].items()
                             if "resend_recipient" in plan and wsl_enrollment_v1.resend_scope(
                                 policy.root, plan["resend_recipient"], project)[1]["scope"] == "configured"}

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

    def request(self, actor, project, request_key):
        if not isinstance(request_key, str) or not REQUEST_KEY.fullmatch(request_key):
            raise ValueError("INVALID_REMOTE_WSL_REQUEST")
        plan = self.require(actor, project, script=True)
        # Bind private targets without returning a digest of unsalted private data.
        request = {"project": project, "script": SCRIPT, "script_sha256": self.script_sha256,
                   "target_sha256": fingerprint(plan)}
        request["operation_sha256"] = fingerprint([actor, request_key, request])
        return request

    def authorize(self, actor, request, key):
        try:
            if request != self.request(actor, request["project"], key):
                raise PermissionError("DENIED")
        except (ValueError, KeyError, TypeError):
            raise PermissionError("DENIED") from None

    def preview(self, actor, project, request_key):
        project = self.resolve(actor, project)
        request = self.request(actor, project, request_key)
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

    def access_job(self, jobs, actor, job_id, *, check_registry=True):
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise PermissionError("DENIED")
        with jobs.transaction() as conn:
            row = conn.execute(
                "SELECT j.state, i.request FROM jobs j JOIN remote_wsl_inputs i ON j.id=i.job_id "
                "WHERE j.id=? AND j.principal=? AND j.resource=? AND j.workflow=?",
                (job_id, actor, RESOURCE, WORKFLOW)).fetchone()
        if row is None:
            raise PermissionError("DENIED")
        request = json.loads(row["request"])
        self.require(actor, request["project"], check_registry=check_registry)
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
        try:
            check()
            apply_enrollment(self, jobs, actor, project, check, steps)
            check()
        except PermissionError:
            return "BLOCKED", result | {"reason": "AUTHORIZATION_OR_TARGET_CHANGED"}
        except Exception as exc:
            from .wsl_enrollment_v1 import EnrollmentBlocked
            reason = exc.code if isinstance(exc, EnrollmentBlocked) else "ENROLLMENT_UNCONFIRMED"
            return ("BLOCKED" if isinstance(exc, EnrollmentBlocked) else "FAILED",
                    result | {"reason": reason})
        return "SUCCEEDED", result

    def status(self, jobs, actor, project, check, job_id=None):
        from .wsl_enrollment_v1 import observe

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
        from .wsl_enrollment_v1 import local_state

        request = self.access_job(jobs, actor, job_id, check_registry=False)
        project = request["project"]
        with exclusive_worker(jobs), exclusive_lifecycle():
            check()
            plan = self.require(actor, project, check_registry=False)
            snapshot = local_state(self, project, plan)
            check()
            self.require(actor, project, check_registry=False)
            with jobs.transaction() as conn:
                row = conn.execute(
                    "SELECT state,result FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row is None or row["state"] not in {"INTERRUPTED", "FAILED"}:
                    raise ValueError("REMOTE_WSL_RECONCILIATION_UNAVAILABLE")
                result = json.loads(row["result"] or "{}")
                if "reconciliation" not in result:
                    if request["target_sha256"] != fingerprint(plan):
                        raise PermissionError("DENIED")
                    result["reconciliation"] = snapshot
                    conn.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(result), job_id))
                return {"job_id": job_id, "state": row["state"], "targets": result["reconciliation"]}

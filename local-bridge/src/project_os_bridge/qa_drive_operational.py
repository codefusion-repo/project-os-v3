"""Supervised private Drive binding, with the existing GitHub read provider."""
import json
import hashlib
import re

from .drive_delivery import DrivePublisher, DriveDeliveryError, drive_id
from .github_operational import MultiProjectContext, _private_bytes, _unique_object
from .qa_drive_job import deliver_qa
from .workspace_jobs import SupervisedWorkspacePolicy, require_workspace_job

SHA = re.compile(r"[0-9a-f]{40}")


def require_live_pr(context, actor, project, repository_id, pr, head, *, check_access):
    if (type(pr) is not int or not 0 < pr <= 2147483647
            or type(repository_id) is not int or repository_id <= 0
            or not isinstance(head, str) or not SHA.fullmatch(head)):
        raise ValueError("QA_PR_INVALID")
    repo = context.require(actor, project)

    def check():
        check_access()
        if context.require(actor, project) != repo:
            raise PermissionError("QA_PR_GRANT_CHANGED")

    def get(path):
        result = context.reader._authorized_request(actor, project, path, check)
        if result.get("complete") is not True or not isinstance(result.get("data"), dict):
            raise DriveDeliveryError("QA_PR_READ_UNAVAILABLE")
        return result["data"]

    metadata = get(f"repos/{repo}")
    if (metadata.get("id") != repository_id or metadata.get("private") is not True
            or not isinstance(metadata.get("full_name"), str)
            or metadata["full_name"].casefold() != repo.casefold()):
        raise PermissionError("QA_REPOSITORY_IDENTITY_CHANGED")
    pull = get(f"repos/{repo}/pulls/{pr}")
    if (pull.get("number") != pr or pull.get("state") != "open"
            or pull.get("head", {}).get("sha") != head
            or (pull.get("head", {}).get("repo") or {}).get("id") != repository_id
            or (pull.get("base", {}).get("repo") or {}).get("id") != repository_id):
        raise PermissionError("QA_PR_HEAD_CHANGED")
    check()


class SupervisedDriveDelivery:
    def __init__(self, jobs, github_provider):
        if (type(jobs.policy) is not SupervisedWorkspacePolicy
                or type(github_provider) is not MultiProjectContext
                or jobs.policy.backend is None or jobs.policy.verifier is not github_provider.verifier
                or jobs.probe.root != github_provider.state):
            raise ValueError("QA_SUPERVISED_DELIVERY_REQUIRED")
        self.jobs = jobs
        self.github = github_provider
        self.root = jobs.probe.root / "drive-delivery"

    def _binding(self):
        raw = _private_bytes(self.root / "binding.json", 16384)
        data = json.loads(raw, object_pairs_hook=_unique_object)
        if (not isinstance(data, dict) or set(data) != {"folder_id", "owner_permission_id", "state"}
                or data["state"] != "READY"):
            raise ValueError("QA_DRIVE_ENROLLMENT_REQUIRED")
        return raw, drive_id(data["folder_id"]), drive_id(data["owner_permission_id"])

    def available(self, actor):
        try:
            self._binding()
            # Check presence and privacy only, never disclose content or contact Google here.
            from .workos_auth import private_file
            private_file(self.root / "credentials.json")
            for project in self.jobs.policy.initial:
                try:
                    self.jobs.policy.require(actor, "workspace_delivery", project)
                    self.github.open_project(actor, project)
                    return True
                except PermissionError:
                    continue
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return False

    def preflight(self, actor, project, head, pr, *, check_session):
        check_session()
        self.jobs.policy.require(actor, "workspace_delivery", project)
        entry = self.jobs.policy.initial_entries.get(project)
        if entry is None:
            raise PermissionError("QA_REPOSITORY_UNAVAILABLE")
        context, _ = self.github.open_project(actor, project)
        require_live_pr(context, actor, project, entry["repository_id"], pr, head,
                        check_access=check_session)
        return {"repository_id": entry["repository_id"], "head": head, "pr": pr,
                "private_pr_verified": True}

    def build_target(self, actor, project, head, pr, *, check_session):
        raw, _, _ = self._binding()
        verified = self.preflight(actor, project, head, pr, check_session=check_session)
        if self._binding()[0] != raw:
            raise PermissionError("QA_DRIVE_BINDING_CHANGED")
        return {"project": project, "head": head, "pr": pr,
                "repository_id": verified["repository_id"],
                "binding_sha256": hashlib.sha256(raw).hexdigest()}

    def _target(self, actor, job_id, project, head, pr, *, check_session):
        check_session()
        self.jobs.policy.require(actor, "workspace_delivery", project)
        request = require_workspace_job(self.jobs, actor, job_id, allow_execute=True)
        if (request["project"] != project or request["expected_sha"] != head
                or "changes" in request or "qa_signer_sha256" not in request
                or type(pr) is not int or not 0 < pr <= 2147483647):
            raise PermissionError("QA_JOB_TARGET_CHANGED")
        entry = self.jobs.policy.initial_entries.get(project)
        if entry is None:
            raise PermissionError("QA_REPOSITORY_UNAVAILABLE")
        raw, _, _ = self._binding()
        target = {"project": project, "head": head, "pr": pr,
                  "repository_id": entry["repository_id"],
                  "binding_sha256": hashlib.sha256(raw).hexdigest()}
        if "delivery_target" in request and request["delivery_target"] != target:
            raise PermissionError("QA_DELIVERY_TARGET_CHANGED")
        return target

    def submit(self, actor, job_id, project, head, pr, *, check_session, reconcile_only=False):
        from .qa_drive_queue import submit
        target = self._target(actor, job_id, project, head, pr, check_session=check_session)
        check_session()
        state = submit(self.jobs, actor, job_id, target, reconcile_only=reconcile_only)
        return {"state": state, "job_id": job_id}

    def status(self, actor, job_id, project, head, pr, *, check_session):
        target = self._target(actor, job_id, project, head, pr, check_session=check_session)
        result = self.jobs.evidence(actor, job_id)["result"]
        request = result.get("qa_delivery_request")
        if not request or request["target"] != target:
            raise PermissionError("QA_DELIVERY_REQUEST_UNAVAILABLE")
        reply = {"job_id": job_id, "state": request["state"]}
        if request["state"] == "FAILED" and "error_code" in request:
            reply["error_code"] = request["error_code"]
        if request["state"] == "SUCCEEDED":
            # Remote bytes were verified by the worker. Before disclosure,
            # recheck the current live PR and local grants, not a large download.
            self.preflight(actor, project, head, pr, check_session=check_session)
            outcome = result.get("qa_delivery") or {}
            if outcome.get("state") != "SUCCEEDED":
                raise ValueError("QA_DELIVERY_RESULT_UNAVAILABLE")
            if self._target(actor, job_id, project, head, pr, check_session=check_session) != target:
                raise PermissionError("QA_DELIVERY_TARGET_CHANGED")
            reply.update(head=head, pr=pr, repository_id=target["repository_id"],
                         artifact=outcome["artifact"], remote=outcome["remote"])
        check_session()
        return reply

    def notification_link(self, actor, item, recipient, *, check_session):
        """Resolve only the current successful delivery from its durable signed receipt.
        No upload, permission change, folder creation or APK download.
        """
        check_session()
        job_id, project = item["id"], item["project"]
        evidence = self.jobs.evidence(actor, job_id)
        result = evidence["result"]
        request = result["qa_delivery_request"]
        target = request["target"]
        outcome = result["qa_delivery"]
        finalization = result["qa_finalization"]
        receipt = finalization["receipt"]
        artifact = receipt["artifact"]
        latest = result["qa_delivery_events"][-1]
        head, pr, repository_id = (target[k] for k in ("head", "pr", "repository_id"))
        if (item["operation"] != "qa-delivery" or item["state"] != "SUCCEEDED"
                or latest["state"] != "SUCCEEDED" or item["identity"] != f"delivery/{job_id}/{latest['sequence']}"
                or evidence["state"] != "SUCCEEDED" or request["state"] != "SUCCEEDED"
                or outcome["state"] != "SUCCEEDED" or target["project"] != project
                or finalization["state"] != "SUCCEEDED" or receipt["signature_verified"] is not True
                or receipt["job_id"] != job_id or receipt["head"] != head
                or receipt["repository_id"] != repository_id
                or receipt["workspace_sha256"] != result["workspace_sha256"]
                or result["head"] != head or result["repository_id"] != repository_id
                or artifact["kind"] != "apk" or artifact["artifact"] != "app-qa.apk"
                or type(artifact["size"]) is not int or not 0 < artifact["size"] <= 256 * 1024 * 1024
                or not re.fullmatch(r"[0-9a-f]{64}", artifact["sha256"])
                or outcome["artifact"] != artifact):
            raise PermissionError("QA_NOTIFICATION_EVIDENCE_UNAVAILABLE")
        properties = {"job_id": job_id, "repo_id": str(repository_id), "head": head,
                      "snapshot": receipt["workspace_sha256"], "sha256": artifact["sha256"], "pr": str(pr)}
        file_id = drive_id(outcome["file_id"])
        expected_url = "https://drive.google.com/file/d/" + file_id + "/view"
        if (outcome["properties"] != properties or outcome["remote"] != {
                "file_id": file_id, "sha256": artifact["sha256"], "size": artifact["size"], "url": expected_url}):
            raise PermissionError("QA_NOTIFICATION_EVIDENCE_UNAVAILABLE")
        raw, folder, owner = self._binding()

        def check():
            check_session()
            if (self._binding() != (raw, folder, owner)
                    or self._target(actor, job_id, project, head, pr, check_session=check_session) != target):
                raise PermissionError("QA_DELIVERY_TARGET_CHANGED")

        check()
        # Existing status contract verifies the live private PR, target and delivery.
        verified = self.status(actor, job_id, project, head, pr, check_session=check_session)
        if (verified["state"] != "SUCCEEDED" or verified["artifact"] != artifact
                or verified["remote"] != outcome["remote"]):
            raise PermissionError("QA_NOTIFICATION_EVIDENCE_UNAVAILABLE")
        job_input = require_workspace_job(self.jobs, actor, job_id, allow_execute=True)
        publisher = DrivePublisher(self.root / "credentials.json", folder, owner,
                                   check_access=check, timeout=3)
        try:
            if "delivery_target" in job_input:
                publisher.select_project_folder(project, repository_id, read_only=True)
            if publisher.binding != outcome["binding"]:
                raise PermissionError("QA_DELIVERY_BINDING_CHANGED")
            link = publisher.notification_link(file_id, artifact, properties, recipient)
            check()
            if link != expected_url or self.jobs.evidence(actor, job_id) != evidence:
                raise PermissionError("QA_NOTIFICATION_EVIDENCE_UNAVAILABLE")
            return link
        finally:
            publisher.close()

    def run_queued(self, actor, job_id, target, *, check_session, reconcile_only=False):
        project, head, pr = (target[key] for key in ("project", "head", "pr"))
        def check():
            check_session()
            if self._target(actor, job_id, project, head, pr, check_session=check_session) != target:
                raise PermissionError("QA_DELIVERY_TARGET_CHANGED")
        check()
        return self.deliver(actor, job_id, project, head, pr,
                            check_session=check, reconcile_only=reconcile_only)

    def deliver(self, actor, job_id, project, head, pr, *, check_session, reconcile_only=False):
        check_session()
        self.jobs.policy.require(actor, "workspace_delivery", project)
        request = require_workspace_job(self.jobs, actor, job_id, allow_execute=True)
        if request["project"] != project or request["expected_sha"] != head:
            raise PermissionError("QA_JOB_TARGET_CHANGED")
        entry = self.jobs.policy.initial_entries.get(project)
        if entry is None:
            raise PermissionError("QA_REPOSITORY_UNAVAILABLE")
        repository_id = entry["repository_id"]
        raw, folder, owner = self._binding()
        context, _ = self.github.open_project(actor, project)

        def check():
            check_session()
            self.jobs.policy.require(actor, "workspace_delivery", project)
            if self._binding() != (raw, folder, owner):
                raise PermissionError("QA_DRIVE_BINDING_CHANGED")
            if context.require(actor, project) != entry["repository"]:
                raise PermissionError("QA_REPOSITORY_BINDING_CHANGED")
            if require_workspace_job(self.jobs, actor, job_id, allow_execute=True) != request:
                raise PermissionError("QA_JOB_TARGET_CHANGED")

        def target(expected_project, expected_repo, expected_pr, expected_head):
            if (expected_project, expected_repo, expected_pr, expected_head) != (project, repository_id, pr, head):
                raise PermissionError("QA_PR_TARGET_CHANGED")
            require_live_pr(context, actor, project, repository_id, pr, head, check_access=check)

        check()
        publisher = DrivePublisher(self.root / "credentials.json", folder, owner, check_access=check)
        try:
            result = deliver_qa(self.jobs, actor, job_id, project=project, head=head,
                repository_id=repository_id, pr=pr, publisher=publisher,
                check_target=target, reconcile_only=reconcile_only,
                project_folder="delivery_target" in request)
            check()
            return {"state": result["state"], "job_id": job_id, "head": head, "pr": pr,
                    "repository_id": repository_id, "artifact": result["artifact"],
                    "remote": result["remote"]}
        finally:
            publisher.close()

import unittest
from unittest.mock import Mock, patch

from project_os_bridge.qa_drive_operational import require_live_pr, SupervisedDriveDelivery
from project_os_bridge.drive_delivery import DriveDeliveryError


class DrivePRGuardTests(unittest.TestCase):
    def setUp(self):
        self.ctx = Mock()
        self.ctx.require.return_value = "example/private"
        self.metadata = {"id": 123, "private": True, "full_name": "example/private"}
        self.pr = {"number": 4, "state": "open", "head": {"sha": "a" * 40, "repo": {"id": 123}},
                   "base": {"repo": {"id": 123}}}
        self.check = Mock()
        self.ctx.reader._authorized_request.side_effect = self.get

    def get(self, actor, project, path, check):
        check()
        return {"complete": True, "data": self.pr if "/pulls/" in path else self.metadata}

    def guard(self):
        return require_live_pr(self.ctx, "operator", "demo", 123, 4, "a" * 40, check_access=self.check)

    def test_exact_live_private_pr(self):
        self.guard()
        self.assertEqual(self.ctx.reader._authorized_request.call_count, 2)
        self.assertTrue(self.check.called)

    def test_public_or_retargeted_repository_denied(self):
        for patch in ({"private": False}, {"id": 124}):
            saved = dict(self.metadata)
            self.metadata.update(patch)
            with self.assertRaises(PermissionError):
                self.guard()
            self.metadata = saved

    def test_stale_or_fork_pr_denied(self):
        self.pr["head"]["sha"] = "b" * 40
        with self.assertRaises(PermissionError):
            self.guard()
        self.pr["head"] = {"sha": "a" * 40, "repo": {"id": 124}}
        with self.assertRaises(PermissionError):
            self.guard()

    def test_unavailable_read_fails_closed(self):
        self.ctx.reader._authorized_request.side_effect = None
        self.ctx.reader._authorized_request.return_value = {"complete": False}
        with self.assertRaises(DriveDeliveryError):
            self.guard()


class AutomaticDeliveryTargetTests(unittest.TestCase):
    def setUp(self):
        self.service = object.__new__(SupervisedDriveDelivery)
        self.service.jobs = Mock()
        self.service.jobs.policy.project_entry.return_value = {"repository_id": 123}
        self.service._binding = Mock(return_value=(b"binding", "folder", "owner"))
        self.service.preflight = Mock(return_value={"repository_id": 123})
        self.check = Mock()
        self.head = "a" * 40

    def test_admission_freezes_live_target(self):
        target = self.service.build_target("operator", "demo", self.head, 4,
                                           check_session=self.check)
        self.service.preflight.assert_called_once_with("operator", "demo", self.head, 4,
                                                       check_session=self.check)
        self.assertEqual(target["repository_id"], 123)
        self.assertEqual(target["pr"], 4)
        self.service._binding.side_effect = [(b"binding", "folder", "owner"),
                                              (b"changed", "folder", "owner")]
        with self.assertRaises(PermissionError):
            self.service.build_target("operator", "demo", self.head, 4, check_session=self.check)

    def test_existing_auto_target_cannot_be_retargeted(self):
        target = self.service.build_target("operator", "demo", self.head, 4,
                                           check_session=self.check)
        request = {"project": "demo", "expected_sha": self.head,
                   "qa_signer_sha256": "c" * 64, "delivery_target": target}
        with patch("project_os_bridge.qa_drive_operational.require_workspace_job",
                   return_value=request):
            self.assertEqual(self.service._target("operator", "job", "demo", self.head, 4,
                                                 check_session=self.check), target)
            with self.assertRaises(PermissionError):
                self.service._target("operator", "job", "demo", self.head, 5,
                                     check_session=self.check)
            self.service._binding.return_value = (b"changed", "folder", "owner")
            with self.assertRaises(PermissionError):
                self.service._target("operator", "job", "demo", self.head, 4,
                                     check_session=self.check)


class NotificationLinkTests(unittest.TestCase):
    def test_only_exact_current_signed_delivery_reaches_read_only_publisher(self):
        from pathlib import Path
        service = object.__new__(SupervisedDriveDelivery)
        service.root = Path("/fixture")
        service.jobs = Mock()
        service._binding = Mock(return_value=(b"binding", "folder", "owner"))
        ident, head, sha, snapshot = "a" * 32, "b" * 40, "c" * 64, "d" * 64
        artifact = {"kind": "apk", "artifact": "app-qa.apk", "size": 123, "sha256": sha}
        target = {"project": "demo", "head": head, "pr": 4, "repository_id": 123}
        url = "https://drive.google.com/file/d/remote/view"
        remote = {"file_id": "remote", "size": 123, "sha256": sha, "url": url}
        outcome = {"state": "SUCCEEDED", "binding": "fixture-binding", "file_id": "remote", "artifact": artifact,
                   "remote": remote, "properties": {"job_id": ident, "repo_id": "123", "head": head,
                                                    "snapshot": snapshot, "sha256": sha, "pr": "4"}}
        receipt = {"artifact": artifact, "signature_verified": True, "job_id": ident, "head": head,
                   "repository_id": 123, "workspace_sha256": snapshot}
        result = {"head": head, "repository_id": 123, "workspace_sha256": snapshot,
                  "qa_delivery_request": {"state": "SUCCEEDED", "target": target},
                  "qa_delivery": outcome, "qa_finalization": {"state": "SUCCEEDED", "receipt": receipt},
                  "qa_delivery_events": [{"state": "SUCCEEDED", "sequence": 1}]}
        service.jobs.evidence.return_value = {"state": "SUCCEEDED", "result": result}
        service._target = Mock(return_value=target)
        service.status = Mock(return_value={"state": "SUCCEEDED", "artifact": artifact, "remote": remote})
        item = {"id": ident, "project": "demo", "operation": "qa-delivery", "state": "SUCCEEDED",
                "identity": "delivery/" + ident + "/1"}
        with patch("project_os_bridge.qa_drive_operational.require_workspace_job",
                   return_value={"delivery_target": target}), \
             patch("project_os_bridge.qa_drive_operational.DrivePublisher") as publisher:
            p = publisher.return_value
            p.binding = outcome["binding"]
            p.notification_link.return_value = url
            check = Mock()
            self.assertEqual(service.notification_link("operator", item, "operator@example.test",
                                                       check_session=check), url)
            p.select_project_folder.assert_called_once_with("demo", 123, read_only=True)
            p.notification_link.assert_called_once_with("remote", artifact, outcome["properties"],
                                                        "operator@example.test")
            p.close.assert_called_once()
            p.upload.assert_not_called()
            p.reserve.assert_not_called()
            for field, value in (("identity", "delivery/" + ident + "/0"), ("project", "other")):
                with self.assertRaises(PermissionError):
                    service.notification_link("operator", {**item, field: value}, "operator@example.test",
                                              check_session=check)
            receipt["signature_verified"] = False
            with self.assertRaises(PermissionError):
                service.notification_link("operator", item, "operator@example.test", check_session=check)
            p.notification_link.assert_called_once()


class DirectDeliveryAuthorizationTests(unittest.TestCase):
    def test_recheck_delivery_grant_in_exact_operation(self):
        from project_os_bridge.workspace_jobs import SupervisedWorkspacePolicy, authorize_request
        policy = object.__new__(SupervisedWorkspacePolicy)
        policy.project_entry = Mock(return_value={"repository_id": 123})
        request = {"project": "demo", "profile": "expo-apk-qa", "expected_sha": "a" * 40,
                   "binding": "b" * 64, "execution_id": "c" * 64, "context_id": "c" * 64,
                   "qa_plan_sha256": "d" * 64, "qa_signer_sha256": "e" * 64,
                   "operation_sha256": "f" * 64, "delivery_target": {
                       "project": "demo", "head": "a" * 40, "pr": 4,
                       "repository_id": 123, "binding_sha256": "1" * 64}}
        def require(actor, operation, project):
            if operation == "workspace_delivery":
                raise PermissionError("DENIED")
        with (patch("project_os_bridge.workspace_jobs.execution_snapshot") as route,
              patch("project_os_bridge.workspace_jobs.require_execution_binding", return_value=(None, False)),
              patch.object(policy, "require", side_effect=require) as grant):
            with self.assertRaises(PermissionError):
                authorize_request(policy, "operator", request, execute=True,
                                  request_key="approved", require_operation=True)
            grant.assert_called_with("operator", "workspace_delivery", "demo")
            # Historical evidence may still be read under its existing grants.
            authorize_request(policy, "operator", request, execute=True)
            route.assert_called_once_with(policy, "demo", "expo-apk-qa")

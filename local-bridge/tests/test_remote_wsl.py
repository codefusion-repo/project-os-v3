import json
from contextlib import nullcontext
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.core import Jobs, now
from project_os_bridge.github_operational import CONFIG_DIR, FLAG, registry_entries
from project_os_bridge.notifications import NotificationSender, config, receipt_key
from project_os_bridge.remote_wsl import MANIFEST, RESOURCE, SCRIPT, WORKFLOW, read_manifest
from project_os_bridge.worker import WorkerBusy, exclusive_worker, run_pending
from project_os_bridge.workspace_jobs import SUPERVISED_GRANTS, SupervisedWorkspacePolicy
from project_os_bridge.wsl_enrollment_v1 import SOURCE_SHA256, git_status

ACTOR = "operator-fixture"
PROJECT = "Demo"
RECIPIENT = "internal@example.test"


def write_private(path, data):
    path.touch(mode=0o600, exist_ok=True)
    path.write_text(json.dumps(data))


def setup_policy(root, actor=ACTOR, verifier=None):
    state = root / "state"
    service = root / "service"
    git_config = root / CONFIG_DIR
    for directory in (state, service, git_config):
        directory.mkdir(mode=0o700, exist_ok=True)
    checkout = root / "checkout"
    checkout.mkdir()
    subprocess.run(["/usr/bin/git", "init", "-q", str(checkout)], check=True)
    subprocess.run(["/usr/bin/git", "-C", str(checkout), "config", "remote.origin.url",
                    "https://github.com/example/demo.git"], check=True)
    (checkout / ".gitignore").write_text(".project-os/\n")
    project_config = checkout / ".project-os"
    project_config.mkdir(mode=0o700)
    path = project_config / "config.json"
    write_private(path, {"version": 2, "repositories": ["example/demo"],
                         "github_context": {"project": PROJECT, "repository": "example/demo",
                                            "repository_id": 9}})
    entry = {"config": str(path), "repository": "example/demo", "repository_id": 9}
    runtime = service / "runtime.json"
    unrelated = {"config": "/tmp/synthetic/.project-os/config.json",
                 "repository": "example/other", "repository_id": 8}
    write_private(runtime, {"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
                            "github_projects": {"other": unrelated}})
    write_private(state / SUPERVISED_GRANTS, {"other": ["workspace_prepare"]})
    write_private(state / "resend.json", {"api_key": "re_synthetic_fixture", "from": "fixture@example.test",
                   "recipients": {RECIPIENT: ["other"], "other@example.test": ["other"]},
                   "enabled_since": "2000-01-01T00:00:00+00:00"})
    (state / FLAG).touch(mode=0o600)
    (state / "allow-authenticated-probe").touch(mode=0o600)
    manifest = {"script_sha256": SOURCE_SHA256, "projects": {PROJECT: {
        "approval": "a" * 32, "entry": entry, "register": True,
        "grants_before": [], "grants_after": ["workspace_prepare"],
        "resend_recipient": RECIPIENT}}}
    write_private(state / MANIFEST, manifest)
    verifier = verifier or SimpleNamespace(state_dir=state, subject=actor, enabled=lambda: True)
    policy = SupervisedWorkspacePolicy(verifier, [], admin_manifest=read_manifest(state / MANIFEST))
    jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", WORKFLOW))
    return state, runtime, manifest, jobs


class RemoteWSLTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.runtime, self.manifest, self.jobs = setup_policy(Path(tmp.name))
        self.admin = self.jobs.policy.admin
        git = Path("/usr/bin/git")
        # Some managed filesystems remap server-side UID 0. Run the real Git
        # command with the ownership observation expected on dedicated WSL.
        observed = git.lstat()
        if observed.st_uid != 0:
            binary = Mock()
            binary.__str__ = lambda _: str(git)
            binary.lstat.return_value = SimpleNamespace(st_uid=0, st_mode=observed.st_mode)
            override = patch("project_os_bridge.wsl_enrollment_v1.OFFICIAL_GIT", binary)
            override.start()
            self.addCleanup(override.stop)

    def submit(self, key="case-1"):
        request = self.admin.request(ACTOR, PROJECT, key)
        return self.jobs.submit(ACTOR, RESOURCE, WORKFLOW, key, admin=request, expires=time.time() + 300)

    def run_worker(self, *, verified_id=9):
        with patch("project_os_bridge.wsl_enrollment_v1.exclusive_lifecycle", nullcontext), \
             patch("project_os_bridge.wsl_enrollment_v1.require_no_installation"), \
             patch("project_os_bridge.github.GitHubReader._request", return_value={
                 "complete": True, "data": {"id": verified_id, "full_name": "example/demo"}}):
            run_pending(self.jobs)

    def test_unfinished_installation_blocks_without_touching_targets(self):
        job_id = self.submit()
        with patch("project_os_bridge.wsl_enrollment_v1.exclusive_lifecycle", nullcontext), \
             patch("project_os_bridge.wsl_enrollment_v1.require_no_installation",
                   side_effect=RuntimeError("synthetic-private-setup-detail")):
            run_pending(self.jobs)
        result = self.jobs.get(ACTOR, job_id)
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(result["result"]["reason"], "INSTALLATION_RECONCILIATION_REQUIRED")
        self.assertEqual(result["result"]["steps"], {})
        self.assertNotIn("synthetic-private-setup-detail", json.dumps(result))
        self.assertNotIn(PROJECT, registry_entries(self.runtime))

    def test_register_and_repair_exact_scope_once_with_real_git(self):
        self.assertTrue(git_status()["verified"])
        preview = self.admin.preview(ACTOR, "dEmO", "case-1")
        self.assertEqual(preview["project"], PROJECT)
        self.assertEqual(preview["script"], SCRIPT)
        self.assertIn("verify-repository", preview["effects"])
        self.assertNotIn(RECIPIENT, json.dumps(preview))
        self.assertNotIn(str(self.state.parent), json.dumps(preview))
        self.assertNotIn(PROJECT, registry_entries(self.runtime))
        with self.assertRaises(PermissionError):
            self.jobs.policy.require(ACTOR, "workspace_prepare", PROJECT)
        job_id = self.submit()
        self.assertEqual(self.submit(), job_id)
        with self.assertRaisesRegex(ValueError, "APPROVAL_ALREADY_USED"):
            self.submit("new-key")
        self.run_worker()

        result = self.jobs.get(ACTOR, job_id)
        self.assertEqual(result["state"], "SUCCEEDED", result)
        self.assertEqual(result["result"]["steps"],
                         {"git": "verified", "repository": "verified", "profiles": "verified",
                          "registry": "applied", "grants": "applied", "resend": "applied"})
        self.jobs.policy.require(ACTOR, "workspace_prepare", PROJECT)
        self.assertEqual(set(registry_entries(self.runtime)), {"other", PROJECT})
        self.assertEqual(json.loads((self.state / SUPERVISED_GRANTS).read_text())["other"], ["workspace_prepare"])
        cfg = config(self.state)
        self.assertEqual(cfg["recipients"][RECIPIENT], ["other", PROJECT])
        self.assertEqual(cfg["recipients"]["other@example.test"], ["other"])
        self.assertEqual(cfg["api_key"], "re_synthetic_fixture")
        self.assertEqual(self.submit(), job_id)
        self.assertEqual(self.jobs.pending_effects(), [])
        self.assertNotIn("internal@example", json.dumps(result))

        sent = []
        sender = NotificationSender(self.jobs, ACTOR, lambda: True,
                                    transport=lambda *args: (sent.append(args) or ("ACCEPTED", "b" * 36, 0)))
        sender.tick()
        self.assertEqual(len(sent), 1)
        with patch("project_os_bridge.github.GitHubReader._request", return_value={
                   "complete": True, "data": {"id": 9, "full_name": "example/demo"}}):
            status = self.admin.status(self.jobs, ACTOR, PROJECT, lambda: None, job_id)
        self.assertEqual(status["resend"]["job"]["events"][0]["receipt"], "accepted")
        self.assertEqual(status["resend"]["job"]["inbox_receipt"], "not_observed")
        self.assertNotIn("b" * 36, json.dumps(status))
        self.assertNotIn(RECIPIENT, json.dumps(status))

    def test_digest_target_and_operator_scope(self):
        for target in ("other", "/tmp/x", "Demo;id"):
            with self.assertRaises(PermissionError):
                self.admin.preview(ACTOR, target, "case-1")
        with self.assertRaises(PermissionError):
            self.admin.preview("other-subject", PROJECT, "case-1")
        request = self.admin.request(ACTOR, PROJECT, "case-1")
        request["script_sha256"] = "0" * 64
        with self.assertRaises(PermissionError):
            self.jobs.submit(ACTOR, RESOURCE, WORKFLOW, "case-1", admin=request, expires=time.time() + 300)
        for key in ("../different", "a;b"):
            with self.assertRaises(ValueError):
                self.admin.preview(ACTOR, PROJECT, key)
        self.manifest["projects"][PROJECT]["grants_after"].append("maintenance")
        write_private(self.state / MANIFEST, self.manifest)
        with self.assertRaises(PermissionError):
            self.submit()
        self.assertNotIn(PROJECT, registry_entries(self.runtime))

    def test_worker_refuses_revocation_expiry_or_wrong_provider_identity(self):
        job_id = self.submit()
        self.run_worker(verified_id=10)
        self.assertEqual(self.jobs.get(ACTOR, job_id)["result"]["reason"], "REPOSITORY_OR_PROVIDER_UNVERIFIED")
        self.assertNotIn(PROJECT, registry_entries(self.runtime))
        self.assertNotIn(PROJECT, config(self.state)["recipients"][RECIPIENT])

        self.manifest["projects"][PROJECT]["approval"] = "b" * 32
        write_private(self.state / MANIFEST, self.manifest)
        self.jobs.policy.admin = self.admin = type(self.admin)(self.jobs.policy, read_manifest(self.state / MANIFEST))
        token_job = self.submit("short-lived")
        with patch("time.time", return_value=time.time() + 600):
            self.run_worker()
        self.assertEqual(self.jobs.get(ACTOR, token_job)["state"], "BLOCKED")

        self.manifest["projects"][PROJECT]["approval"] = "c" * 32
        write_private(self.state / MANIFEST, self.manifest)
        self.jobs.policy.admin = self.admin = type(self.admin)(self.jobs.policy, read_manifest(self.state / MANIFEST))
        revoked = self.submit("revoked")
        (self.state / MANIFEST).unlink()
        self.run_worker()
        with self.assertRaises(PermissionError):
            self.admin.access_job(self.jobs, ACTOR, revoked)
        with self.jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT state FROM jobs WHERE id=?", (revoked,)).fetchone()[0], "BLOCKED")
        self.assertNotIn(PROJECT, registry_entries(self.runtime))

    def test_interruption_reconciles_under_existing_worker_lock_without_replay(self):
        job_id = self.submit()
        with exclusive_worker(self.jobs):
            self.assertEqual(self.jobs.claim()["id"], job_id)
            with self.assertRaises(WorkerBusy):
                self.admin.reconcile(self.jobs, ACTOR, job_id, lambda: None)
        self.run_worker()
        self.assertEqual(self.jobs.get(ACTOR, job_id)["state"], "INTERRUPTED")
        self.assertEqual(self.submit(), job_id)
        with patch("project_os_bridge.lifecycle.exclusive_lifecycle", nullcontext):
            first = self.admin.reconcile(self.jobs, ACTOR, job_id, lambda: None)
            self.assertEqual(first, self.admin.reconcile(self.jobs, ACTOR, job_id, lambda: None))
        self.assertEqual(first["targets"], {"registry": False, "grants": False, "resend_scope": "absent"})
        self.assertNotIn(PROJECT, registry_entries(self.runtime))

    def test_live_revocation_is_not_healed_by_a_pending_approval(self):
        plan = self.manifest["projects"][PROJECT]
        data = json.loads(self.runtime.read_text())
        data["github_projects"][PROJECT] = plan["entry"]
        write_private(self.runtime, data)
        grants = self.state / SUPERVISED_GRANTS
        write_private(grants, {"other": ["workspace_prepare"], PROJECT: ["workspace_prepare"]})
        policy = SupervisedWorkspacePolicy(self.jobs.policy.verifier, [],
                                            admin_manifest=read_manifest(self.state / MANIFEST))
        self.jobs = Jobs(self.state, policy, workflows=("probe_check", "workspace_prepare", WORKFLOW))
        self.admin = policy.admin
        job_id = self.submit()
        write_private(grants, {"other": ["workspace_prepare"]})
        self.run_worker()
        result = self.jobs.get(ACTOR, job_id)
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(result["result"]["reason"], "GRANTS_CHANGED")
        self.assertNotIn(PROJECT, json.loads(grants.read_text()))
        self.assertNotIn(PROJECT, config(self.state)["recipients"][RECIPIENT])

    def test_resume_partial_enrollment_with_a_fresh_approval_and_no_restart(self):
        path = self.state / "resend.json"
        original = config(self.state)
        partial = {**original, "recipients": {"other@example.test": ["other"]}}
        write_private(path, partial)
        first = self.submit()
        self.run_worker()
        result = self.jobs.get(ACTOR, first)
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(result["result"]["reason"], "RESEND_RECIPIENT_OPERATOR_REQUIRED")
        self.assertEqual(result["result"]["steps"]["registry"], "applied")
        self.assertEqual(result["result"]["steps"]["grants"], "applied")
        write_private(path, original)
        self.manifest["projects"][PROJECT]["approval"] = "b" * 32
        write_private(self.state / MANIFEST, self.manifest)
        with self.assertRaisesRegex(ValueError, "Idempotency conflict"):
            self.submit()
        second = self.submit("repair")
        self.run_worker()
        result = self.jobs.get(ACTOR, second)
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertEqual(result["result"]["steps"]["registry"], "present")
        self.assertEqual(result["result"]["steps"]["grants"], "present")
        self.assertEqual(result["result"]["steps"]["resend"], "applied")

    def test_scope_never_backfills_prior_events_or_replays_receipts(self):
        job_id = self.submit()
        self.run_worker()
        with self.jobs.transaction() as conn:
            conn.execute("UPDATE events SET at='2020-01-01T00:00:00+00:00' WHERE job_id=?", (job_id,))
        sender = NotificationSender(self.jobs, ACTOR, lambda: True,
                                    transport=lambda *args: self.fail("No historical send expected"))
        sender.tick()
        with self.jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM notification_receipts").fetchone()[0], 0)
        with patch("project_os_bridge.github.GitHubReader._request", return_value={
                   "complete": True, "data": {"id": 9, "full_name": "example/demo"}}):
            result = self.admin.status(self.jobs, ACTOR, PROJECT, lambda: None, job_id)
        self.assertEqual(result["resend"]["job"]["events"][0]["receipt"], "absent")

    def test_missing_infisical_policy_is_scoped_and_verifies_existing_provider_resource(self):
        from project_os_bridge.infisical import BINDINGS, ENROLL, PROJECT_ENROLLMENT, READ, USE, reservation
        from project_os_bridge.workspace_jobs import SUPERVISED_EXECUTION, load_supervised_workspace_backend
        from test_infisical import BOOTSTRAP, ORG, EnrollmentCloud, enrollment_policy

        plan = self.manifest["projects"][PROJECT]
        plan["grants_after"].extend(["workspace_materialize", "workspace_execute", "flutter-test", READ, ENROLL, USE])
        plan["infisical"] = template = enrollment_policy()
        write_private(self.state / MANIFEST, self.manifest)
        write_private(self.state / SUPERVISED_EXECUTION, {PROJECT: {
            "flutter-test": {"toolchain": {"PATH": "/usr/bin:/bin"}}}})
        identities = self.state / "infisical-identities"
        identities.mkdir(mode=0o700)
        write_private(identities / "reader.json", {"clientId": "reader", "clientSecret": BOOTSTRAP})
        policy = SupervisedWorkspacePolicy(self.jobs.policy.verifier, [],
                                            admin_manifest=read_manifest(self.state / MANIFEST))
        load_supervised_workspace_backend(policy)
        cloud = EnrollmentCloud()
        source = cloud.reserved_project({**reservation(ORG, 9), "name": "demo QA"})
        parent = source["root"]
        for index, path in enumerate(("/build", "/build/public"), start=1):
            identity = "50000000-0000-4000-8000-" + str(index).zfill(12)
            cloud.folders[source["id"], path] = {"id": identity, "name": path.rsplit("/", 1)[1],
                "envId": source["environments"][0]["id"], "parentId": parent, "isReserved": False}
            parent = identity
        policy.infisical.transport = cloud.transport
        self.jobs = Jobs(self.state, policy, workflows=("probe_check", "workspace_prepare", WORKFLOW))
        self.admin = policy.admin
        job_id = self.submit()
        self.run_worker()
        result = self.jobs.get(ACTOR, job_id)
        self.assertEqual(result["state"], "SUCCEEDED", result)
        self.assertEqual(result["result"]["steps"]["infisical"], "verified")
        persistent = json.loads((self.state / BINDINGS).read_text())
        self.assertEqual(persistent[PROJECT_ENROLLMENT], {PROJECT: template})
        self.assertEqual(persistent[PROJECT]["project_id"], source["id"])
        self.assertEqual(set(persistent), {PROJECT_ENROLLMENT, PROJECT})
        self.assertFalse(any(call[0] == "POST" for call in cloud.folder_requests))
        self.assertFalse(any(call[:2] == ("POST", "/api/v1/projects") for call in cloud.calls))
        self.assertNotIn(BOOTSTRAP, json.dumps(result))

    def test_compilation_signing_delivery_receipts_are_distinct_and_read_only(self):
        job_id = "d" * 32
        stamp = now()
        result = {"qa_finalization_at": stamp, "qa_finalization": {"state": "SUCCEEDED"},
                  "qa_delivery_events": [{"sequence": 1, "at": stamp, "state": "FAILED"},
                                         {"sequence": 2, "at": stamp, "state": "SUCCEEDED"}]}
        sender = NotificationSender(self.jobs, ACTOR, lambda: True)
        sender.schema()
        with self.jobs.transaction() as conn:
            conn.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
                         (job_id, ACTOR, "workspace", "workspace_execute", "build", "SUCCEEDED",
                          json.dumps(result), stamp, stamp))
            transition = conn.execute("INSERT INTO events(job_id,state,at) VALUES(?,?,?)",
                                      (job_id, "SUCCEEDED", stamp)).lastrowid
            for identity, disposition in ((f"job/{job_id}/{transition}", "ACCEPTED"),
                                          (f"sign/{job_id}", "FAILED"),
                                          (f"delivery/{job_id}/1", "UNCERTAIN")):
                conn.execute("INSERT INTO notification_receipts VALUES(?,?,?,?,?,?,?,?,?)",
                             (receipt_key(identity, RECIPIENT), "payload-fixture", disposition,
                              0, 1, 0, "provider-fixture", "credential-fixture", 0))
        from project_os_bridge.wsl_enrollment_v1 import receipt_status
        cfg = config(self.state)
        cfg["recipients"][RECIPIENT].append(PROJECT)
        with patch("project_os_bridge.workspace_jobs.require_workspace_job",
                   return_value={"project": PROJECT, "profile": "expo-apk-qa"}), \
             patch.object(self.jobs.policy, "require"):
            observed = receipt_status(self.jobs, ACTOR, PROJECT, job_id, cfg, RECIPIENT, lambda: None)
        self.assertEqual([(item["kind"], item["receipt"]) for item in observed["events"]],
                         [("expo-apk-qa", "accepted"), ("signing", "failed"),
                          ("delivery", "uncertain"), ("delivery", "pending")])
        self.assertNotIn("fixture", json.dumps(observed))


if __name__ == "__main__":
    unittest.main()

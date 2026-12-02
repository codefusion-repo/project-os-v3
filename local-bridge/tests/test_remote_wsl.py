import json
from contextlib import nullcontext
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.core import Jobs, QueueLimitError, now
from project_os_bridge.diagnostics import Diagnostics
from project_os_bridge.github_operational import FLAG, registry_entries
from project_os_bridge.maintenance import Maintenance
from project_os_bridge.notifications import NotificationSender, config, receipt_key
from project_os_bridge.observability import list_authorized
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
    for directory in (state, service):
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
    other = root / "other"
    subprocess.run(["/usr/bin/git", "init", "-q", str(other)], check=True)
    (other / ".gitignore").write_text(".project-os/\n")
    other_config = other / ".project-os/config.json"
    other_config.parent.mkdir(mode=0o700)
    write_private(other_config, {"version": 2, "repositories": ["example/other"],
        "github_context": {"project": "other", "repository": "example/other", "repository_id": 8}})
    unrelated = {"config": str(other_config), "repository": "example/other", "repository_id": 8}
    write_private(runtime, {"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
                            "github_projects": {"other": unrelated, PROJECT: entry}})
    write_private(state / SUPERVISED_GRANTS, {"other": ["workspace_prepare"], PROJECT: ["workspace_prepare"]})
    write_private(state / "resend.json", {"api_key": "re_synthetic_fixture", "from": "fixture@example.test",
                   "recipients": {RECIPIENT: ["other", PROJECT], "other@example.test": ["other"]},
                   "scope_since": {RECIPIENT: {PROJECT: "2021-01-01T00:00:00+00:00"}},
                   "enabled_since": "2000-01-01T00:00:00+00:00"})
    (state / FLAG).touch(mode=0o600)
    (state / "allow-authenticated-probe").touch(mode=0o600)
    manifest = {"enabled": True}
    write_private(state / MANIFEST, manifest)
    verifier = verifier or SimpleNamespace(state_dir=state, subject=actor, enabled=lambda: True)
    grants = [(actor, op, "disposable") for op in ("submit", "read")]
    policy = SupervisedWorkspacePolicy(verifier, grants, admin_manifest=read_manifest(state / MANIFEST))
    jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute", WORKFLOW))
    return state, runtime, manifest, jobs


class RemoteWSLTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.runtime, self.manifest, self.jobs = setup_policy(Path(tmp.name))
        self.admin = self.jobs.policy.admin
        self.enterContext(patch("project_os_bridge.github.native_session_stamp", return_value=("fixture",)))
        self.enterContext(patch("project_os_bridge.github.native_account", return_value=(123, "fixture")))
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

    def submit(self, key="case-1", *, continue_from=None, enroll_infisical=False, environment=None):
        request = self.admin.request(ACTOR, PROJECT, key, continue_from, enroll_infisical=enroll_infisical,
                                     environment=environment)
        return self.jobs.submit(ACTOR, RESOURCE, WORKFLOW, key, admin=request, expires=time.time() + 300)

    def reconcile(self, job_id):
        with patch("project_os_bridge.lifecycle.exclusive_lifecycle", nullcontext):
            return self.admin.reconcile(self.jobs, ACTOR, job_id, lambda: None)

    def restart_policy(self):
        policy = SupervisedWorkspacePolicy(self.jobs.policy.verifier, self.jobs.policy.grants,
                                            admin_manifest=read_manifest(self.state / MANIFEST))
        self.jobs = Jobs(self.state, policy, workflows=self.jobs.workflows)
        self.admin = policy.admin

    def run_worker(self, *, verified_id=9):
        with patch("project_os_bridge.wsl_enrollment_v1.exclusive_lifecycle", nullcontext), \
             patch("project_os_bridge.wsl_enrollment_v1.require_no_installation"), \
             patch("project_os_bridge.github.GitHubReader._request", return_value={
                 "complete": True, "data": {"id": verified_id, "full_name": "example/demo"}}):
            run_pending(self.jobs)

    def test_unfinished_installation_blocks_without_touching_targets(self):
        before = self.runtime.read_bytes()
        job_id = self.submit()
        with patch("project_os_bridge.wsl_enrollment_v1.exclusive_lifecycle", nullcontext), \
             patch("project_os_bridge.wsl_enrollment_v1.require_no_installation",
                   side_effect=RuntimeError("synthetic-private-setup-detail")):
            run_pending(self.jobs)
        result = self.jobs.get(ACTOR, job_id)
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(result["result"]["reason"], "INSTALLATION_RECONCILIATION_REQUIRED")
        self.assertEqual(result["result"]["effects"], "none")
        self.assertEqual(result["result"]["steps"], {})
        self.assertNotIn("synthetic-private-setup-detail", json.dumps(result))
        self.assertEqual(before, self.runtime.read_bytes())

    def test_existing_scope_without_destination_plan_and_real_git(self):
        self.assertTrue(git_status()["verified"])
        before = {path: path.read_bytes() for path in (self.runtime, self.state / SUPERVISED_GRANTS,
                    self.state / MANIFEST, self.state / "resend.json")}
        preview = self.admin.preview(ACTOR, "dEmO", "case-1")
        self.assertEqual(preview["project"], PROJECT)
        self.assertEqual(preview["script"], SCRIPT)
        self.assertEqual(preview["effects"], ["verify-git", "verify-repository", "verify-profiles",
                                              "verify-existing-grants"])
        self.assertNotIn(RECIPIENT, json.dumps(preview))
        self.assertNotIn(str(self.state.parent), json.dumps(preview))
        self.assertFalse(self.admin.instance_status(ACTOR)["destination_approval_required"])
        # Selecting a second existing authorized resource requires no restart.
        self.assertEqual(self.admin.preview(ACTOR, "other", "other-key")["project"], "other")
        job_id = self.submit()
        self.assertEqual(self.submit(), job_id)
        self.run_worker()
        result = self.jobs.get(ACTOR, job_id)
        self.assertEqual(result["state"], "SUCCEEDED", result)
        self.assertEqual(result["result"]["steps"],
                         {"git": "verified", "repository": "verified", "profiles": "verified",
                          "registry": "present", "grants": "present"})
        self.assertEqual(self.submit(), job_id)
        self.assertEqual(self.jobs.pending_effects(), [])
        self.assertNotIn(RECIPIENT, json.dumps(result))
        self.assertEqual(before, {path: path.read_bytes() for path in before})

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
        repeat = self.submit("new-verification")
        self.assertNotEqual(repeat, job_id)
        self.run_worker()
        self.assertEqual(self.jobs.get(ACTOR, repeat)["state"], "SUCCEEDED")

    def test_list_administrative_job_without_execution_profile(self):
        job_id = self.submit()
        self.run_worker()
        before = self.jobs.evidence(ACTOR, job_id)
        self.assertEqual(before["state"], "SUCCEEDED")

        def access(ident):
            return self.admin.access_job(self.jobs, ACTOR, ident)

        for filters in ({}, {"resource": RESOURCE}, {"project": PROJECT},
                        {"resource": RESOURCE, "project": PROJECT, "state": "SUCCEEDED"}):
            page = list_authorized(self.jobs, ACTOR, access, lambda: None, **filters)
            self.assertEqual(len(page["jobs"]), 1)
            row = page["jobs"][0]
            self.assertEqual((row["id"], row["project"], row["operation"], row["state"]),
                             (job_id, PROJECT, WORKFLOW, "SUCCEEDED"))
            self.assertIsNone(page["next_cursor"])
        self.assertEqual(before, self.jobs.evidence(ACTOR, job_id))

        # A grant revoked between selection and final revalidation must
        # still abort the page; never replace the check with cached access.
        original = access(job_id)
        with self.assertRaises(PermissionError):
            list_authorized(self.jobs, ACTOR,
                            Mock(side_effect=[original, PermissionError("DENIED")]),
                            lambda: None, resource=RESOURCE)
        write_private(self.state / SUPERVISED_GRANTS, {"other": ["workspace_prepare"]})
        self.assertEqual(list_authorized(self.jobs, ACTOR, access, lambda: None,
                                         resource=RESOURCE)["jobs"], [])

    def test_digest_target_and_no_privilege_escalation(self):
        for target in ("unknown", "/tmp/x", "Demo;id"):
            with self.assertRaises(PermissionError):
                self.admin.preview(ACTOR, target, "case-1")
        with self.assertRaises(PermissionError):
            self.admin.preview("other-subject", PROJECT, "case-1")
        with self.assertRaises(PermissionError):
            self.admin.preview(ACTOR, PROJECT, "case-1", enroll_infisical=True)
        request = self.admin.request(ACTOR, PROJECT, "case-1")
        request["script_sha256"] = "0" * 64
        with self.assertRaises(PermissionError):
            self.jobs.submit(ACTOR, RESOURCE, WORKFLOW, "case-1", admin=request, expires=time.time() + 300)
        for key in ("../different", "a;b"):
            with self.assertRaises(ValueError):
                self.admin.preview(ACTOR, PROJECT, key)
        grants = self.state / SUPERVISED_GRANTS
        write_private(grants, {"other": ["workspace_prepare"], PROJECT: ["workspace_prepare", "infisical_enroll"]})
        # Ordinary grants added after startup are not newly authorized by a request.
        with self.assertRaises(PermissionError):
            self.admin.preview(ACTOR, PROJECT, "case-1", enroll_infisical=True)
        write_private(grants, {"other": ["workspace_prepare"]})
        with self.assertRaises(PermissionError):
            self.submit()
        self.assertIn(PROJECT, registry_entries(self.runtime))

    def test_legacy_plan_is_not_authority(self):
        registry = registry_entries(self.runtime)
        write_private(self.state / MANIFEST, {"script_sha256": SOURCE_SHA256, "projects": {
            "missing": {"approval": "a" * 32, "entry": registry[PROJECT], "register": True,
                        "grants_before": [], "grants_after": ["workspace_prepare"]}}})
        self.restart_policy()
        self.assertTrue(self.admin.instance_status(ACTOR)["authorized"])
        with self.assertRaises(PermissionError):
            self.admin.preview(ACTOR, "missing", "case-1")
        self.assertEqual(registry_entries(self.runtime), registry)

    def test_worker_refuses_revocation_expiry_or_wrong_provider_identity(self):
        before = self.runtime.read_bytes()
        job_id = self.submit()
        self.run_worker(verified_id=10)
        self.assertEqual(self.jobs.get(ACTOR, job_id)["result"]["reason"], "REPOSITORY_OR_PROVIDER_UNVERIFIED")
        self.assertTrue(self.reconcile(job_id)["continuation_available"])
        token_job = self.submit("short-lived", continue_from=job_id)
        with patch("time.time", return_value=time.time() + 600):
            self.run_worker()
        self.assertEqual(self.jobs.get(ACTOR, token_job)["state"], "BLOCKED")
        self.assertTrue(self.reconcile(token_job)["continuation_available"])
        revoked = self.submit("revoked", continue_from=token_job)
        (self.state / MANIFEST).unlink()
        self.run_worker()
        with self.assertRaises(PermissionError):
            self.admin.access_job(self.jobs, ACTOR, revoked)
        with self.jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT state FROM jobs WHERE id=?", (revoked,)).fetchone()[0], "BLOCKED")
        self.assertEqual(before, self.runtime.read_bytes())

    def test_interruption_reconciles_under_existing_worker_lock_without_replay(self):
        before = self.runtime.read_bytes()
        job_id = self.submit()
        with exclusive_worker(self.jobs):
            self.assertEqual(self.jobs.claim()["id"], job_id)
            with self.assertRaises(WorkerBusy):
                self.admin.reconcile(self.jobs, ACTOR, job_id, lambda: None)
        self.run_worker()
        self.assertEqual(self.jobs.get(ACTOR, job_id)["state"], "INTERRUPTED")
        self.assertEqual(self.submit(), job_id)
        first = self.reconcile(job_id)
        self.assertEqual(first, self.reconcile(job_id))
        self.assertEqual(first["targets"], {"registry": True, "grants": True,
                                           "recorded_targets_match": {"registry": True, "grants": True}})
        self.assertEqual(self.jobs.get(ACTOR, job_id)["result"]["effects"], "none")
        self.assertTrue(first["continuation_available"])
        second = self.submit("continue", continue_from=job_id)
        self.assertEqual(second, self.submit("continue", continue_from=job_id))
        self.run_worker()
        self.assertEqual(self.jobs.get(ACTOR, second)["state"], "SUCCEEDED")
        with self.assertRaisesRegex(ValueError, "CONTINUATION_ALREADY_USED"):
            self.submit("duplicate", continue_from=job_id)
        self.assertEqual(before, self.runtime.read_bytes())

    def test_live_revocation_and_retargeting_are_not_healed(self):
        job_id = self.submit()
        grants = self.state / SUPERVISED_GRANTS
        write_private(grants, {"other": ["workspace_prepare"]})
        self.run_worker()
        result = self.jobs.get(ACTOR, job_id)
        self.assertEqual(result["state"], "BLOCKED")
        self.assertNotIn(PROJECT, json.loads(grants.read_text()))
        with self.assertRaises(PermissionError):
            self.admin.access_job(self.jobs, ACTOR, job_id)
        write_private(grants, {"other": ["workspace_prepare"], PROJECT: ["workspace_prepare"]})
        data = json.loads(self.runtime.read_text())
        data["github_projects"][PROJECT]["repository_id"] = 99
        write_private(self.runtime, data)
        with self.assertRaises(PermissionError):
            self.admin.preview(ACTOR, PROJECT, "new-target")

    def test_revoked_grant_reconciles_only_original_journal(self):
        first = self.submit()
        self.run_worker(verified_id=10)
        grants = self.state / SUPERVISED_GRANTS
        write_private(grants, {"other": ["workspace_prepare"]})
        with self.assertRaises(PermissionError):
            self.admin.access_job(self.jobs, ACTOR, first)
        with self.assertRaises(PermissionError):
            self.admin.reconcile(self.jobs, "other-subject", first, lambda: None)
        observed = self.reconcile(first)
        self.assertEqual(observed["targets"]["recorded_targets_match"], {"registry": True, "grants": False})
        self.assertFalse(observed["continuation_available"])
        self.assertNotIn(str(self.state.parent), json.dumps(observed))
        with self.assertRaises(PermissionError):
            self.submit("revoked", continue_from=first)
        self.assertNotIn(PROJECT, json.loads(grants.read_text()))

    def test_diagnostic_uses_existing_repository_read_authority_without_workspace_grant(self):
        grants = self.state / SUPERVISED_GRANTS
        write_private(grants, {"other": ["workspace_prepare"]})
        before = grants.read_bytes()
        with patch("project_os_bridge.github.GitHubReader._request", return_value={
                   "complete": True, "data": {"id": 9, "full_name": "example/demo"}}):
            observed = self.admin.status(self.jobs, ACTOR, "demo", lambda: None)
        self.assertTrue(observed["repository"]["github"]["verified"])
        self.assertEqual(observed["workspace"]["effective_grants"], [])
        self.assertNotIn("infisical", observed)
        with self.assertRaises(PermissionError):
            self.admin.preview(ACTOR, PROJECT, "no-write")
        self.assertEqual(before, grants.read_bytes())
        (self.state / FLAG).unlink()
        with self.assertRaises(PermissionError):
            self.admin.status(self.jobs, ACTOR, PROJECT, lambda: None)

    def test_duplicate_repository_identity_is_denied(self):
        data = json.loads(self.runtime.read_text())
        data["github_projects"]["duplicate"] = dict(data["github_projects"][PROJECT])
        write_private(self.runtime, data)
        with self.assertRaises(PermissionError):
            self.admin.preview(ACTOR, PROJECT, "duplicate")
        with self.assertRaises(PermissionError):
            self.admin.status(self.jobs, ACTOR, PROJECT, lambda: None)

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

    def test_private_apk_cta_composes_with_enrollment_cutoff_and_receipts(self):
        from project_os_bridge.drive_delivery import MIME, DrivePublisher
        from project_os_bridge.notifications import scope_start
        from project_os_bridge.wsl_enrollment_v1 import receipt_status

        self.submit()
        self.run_worker()
        cfg = config(self.state)
        cutoff = scope_start(cfg, RECIPIENT, PROJECT)
        self.assertEqual(cfg["scope_since"][RECIPIENT][PROJECT], cutoff)
        nonowner = "other@example.test"
        cfg["recipients"][nonowner].append(PROJECT)
        cfg["scope_since"][nonowner] = {PROJECT: cutoff}
        write_private(self.state / "resend.json", cfg)
        job_id = "e" * 32
        history = [{"sequence": 1, "at": "2020-01-01T00:00:00+00:00", "state": "SUCCEEDED"},
                   {"sequence": 2, "at": cutoff, "state": "SUCCEEDED"}]
        with self.jobs.transaction() as conn:
            conn.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)", (
                job_id, ACTOR, "workspace", "workspace_execute", "qa-build", "SUCCEEDED",
                json.dumps({"qa_delivery_events": history}), history[0]["at"], cutoff))

        link = "https://drive.google.com/file/d/fixture_apk/view"
        publisher = object.__new__(DrivePublisher)
        publisher.folder, publisher.owner = "fixture_folder", "fixture_owner"
        publisher.require_folder = Mock()
        publisher._check = Mock()
        artifact, properties = {"size": 123, "sha256": "b" * 64}, {"job_id": job_id}
        publisher._file = Mock(return_value={
            "id": "fixture_apk", "parents": [publisher.folder], "name": f"qa-{job_id}.apk",
            "mimeType": MIME, "trashed": False, "ownedByMe": True, "appProperties": properties,
            "size": "123", "sha256Checksum": artifact["sha256"], "capabilities": {"canDownload": True},
        })
        publisher._json = Mock(return_value={"permissions": [{
            "id": publisher.owner, "type": "user", "role": "owner", "emailAddress": RECIPIENT,
        }]})

        def download(actor, item, recipient, *, check_session):
            check_session()
            return publisher.notification_link("fixture_apk", artifact, properties, recipient)

        resolve = Mock(side_effect=download)
        send = Mock(return_value=("ACCEPTED", "a" * 36, 0))
        sender = NotificationSender(self.jobs, ACTOR, lambda: True, transport=send, delivery_link=resolve)
        sender.schema()
        require = self.jobs.policy.require

        def authorize(actor, operation, resource):
            if (actor, operation, resource) != (ACTOR, "workspace_delivery", PROJECT):
                require(actor, operation, resource)

        with (
            patch("project_os_bridge.workspace_jobs.require_workspace_job",
                  return_value={"project": PROJECT, "profile": "expo-apk-qa"}),
            patch.object(self.jobs.policy, "require", side_effect=authorize),
        ):
            old, new = sender.events(cfg["enabled_since"], job_id=job_id)
            self.assertFalse(sender.deliver(cfg, old, RECIPIENT))
            resolve.assert_not_called()
            self.assertTrue(sender.deliver(cfg, new, RECIPIENT))
            self.assertFalse(sender.deliver(cfg, new, RECIPIENT))
            send.assert_called_once()
            resolve.assert_called_once()
            self.assertEqual(resolve.call_args.args[:3], (ACTOR, new, RECIPIENT))
            self.assertEqual(send.call_args.args[1], receipt_key(new["identity"], RECIPIENT))
            self.assertIn("Descargar APK", send.call_args.args[2]["html"])
            self.assertIn(link, send.call_args.args[2]["text"])
            evidence = receipt_status(self.jobs, ACTOR, PROJECT, job_id, cfg, RECIPIENT, lambda: None)
            self.assertEqual([event["receipt"] for event in evidence["events"]], ["absent", "accepted"])
            self.assertNotIn(link, json.dumps(evidence))
            self.assertNotIn(RECIPIENT, json.dumps(evidence))
            self.assertTrue(sender.deliver(cfg, new, nonowner))
            self.assertNotIn("Descargar APK", send.call_args.args[2]["html"])

            cfg["recipients"][RECIPIENT].remove(PROJECT)
            cfg["scope_since"].pop(RECIPIENT)
            write_private(self.state / "resend.json", cfg)
            self.assertFalse(sender.deliver(cfg, new, RECIPIENT))
            self.assertEqual(send.call_count, 2)
            with self.jobs.transaction() as conn:
                self.assertEqual([row[0] for row in conn.execute(
                    "SELECT state FROM notification_receipts")], ["ACCEPTED", "ACCEPTED"])

    def test_existing_infisical_policy_and_uncertain_binding_reconciliation(self):
        from project_os_bridge.infisical import BINDINGS, ENROLL, PROJECT_ENROLLMENT, READ, USE, InfisicalError, reservation
        from project_os_bridge.workspace_jobs import SUPERVISED_EXECUTION, load_supervised_workspace_backend
        from test_infisical import BOOTSTRAP, ORG, EnrollmentCloud, enrollment_policy

        template = {**enrollment_policy(), "repository_id": 9}
        write_private(self.state / BINDINGS, {PROJECT_ENROLLMENT: {PROJECT: template}})
        write_private(self.state / SUPERVISED_GRANTS, {"other": ["workspace_prepare"], PROJECT: [
            "workspace_prepare", "workspace_materialize", "workspace_execute", "flutter-test", READ, ENROLL, USE]})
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
        from project_os_bridge.infisical import InfisicalBindings, InfisicalClient
        transport = patch("project_os_bridge.infisical.InfisicalClient", side_effect=lambda *args, **kw:
                          InfisicalClient(*args, **{**kw, "transport": cloud.transport}))
        transport.start()
        self.addCleanup(transport.stop)
        self.jobs = Jobs(self.state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute", WORKFLOW))
        self.admin = policy.admin
        job_id = self.submit(enroll_infisical=True)
        activate = InfisicalBindings.activate

        def lose_confirmation(bindings, project, binding, current, *, mark):
            def journal(value, state):
                if state == "verified":
                    raise InfisicalError("INFISICAL_ENROLLMENT_UNCONFIRMED")
                mark(value, state)
            activate(bindings, project, binding, current, mark=journal)

        with patch.object(InfisicalBindings, "activate", autospec=True, side_effect=lose_confirmation):
            self.run_worker()
        blocked = self.jobs.get(ACTOR, job_id)
        self.assertEqual((blocked["state"], blocked["result"]["effects"]), ("BLOCKED", "uncertain"))
        before = json.loads((self.state / BINDINGS).read_text())
        diagnostics = Diagnostics(policy.verifier, self.state.parent)
        self.assertEqual(diagnostics.jobs()["unresolved_administration_effects"], 1)
        with self.assertRaises(QueueLimitError):
            self.submit("new-key", enroll_infisical=True)
        with self.assertRaisesRegex(RuntimeError, "Unresolved remote administration effects"):
            Maintenance.idle_jobs(SimpleNamespace(state=self.state))
        reconciled = self.reconcile(job_id)
        self.assertEqual(diagnostics.jobs()["unresolved_administration_effects"], 0)
        Maintenance.idle_jobs(SimpleNamespace(state=self.state))
        self.assertEqual(reconciled["targets"]["infisical_binding"], "matches")
        self.assertEqual(reconciled["targets"]["infisical_policy"], "matches")
        alternate = {**before, PROJECT: {**before[PROJECT], "project_id": "1" * 36}}
        write_private(self.state / BINDINGS, alternate)
        with self.assertRaises(PermissionError):
            self.submit("finish", continue_from=job_id, enroll_infisical=True)
        self.assertEqual(json.loads((self.state / BINDINGS).read_text()), alternate)

        write_private(self.state / BINDINGS, before)
        second = self.submit("finish", continue_from=job_id, enroll_infisical=True)
        def try_replacing_reconciled_binding(_bindings, _project, _check, *, scope, mark, environment):
            mark({**before[PROJECT], "public_path": "/out-of-scope"}, "pending")
            self.fail("the original write must remain protected before any replacement")

        with patch.object(InfisicalBindings, "enroll", autospec=True, side_effect=try_replacing_reconciled_binding):
            self.run_worker()
        denied = self.jobs.get(ACTOR, second)
        self.assertEqual((denied["state"], denied["result"]["reason"]),
                         ("BLOCKED", "AUTHORIZATION_OR_TARGET_CHANGED"))
        self.assertEqual(json.loads((self.state / BINDINGS).read_text()), before)
        self.assertTrue(self.reconcile(second)["continuation_available"])
        second = self.submit("verify", continue_from=second, enroll_infisical=True)
        self.run_worker()
        result = self.jobs.get(ACTOR, second)
        self.assertEqual(result["state"], "SUCCEEDED", result)
        self.assertEqual(result["result"]["steps"]["infisical"], "verified")
        persistent = json.loads((self.state / BINDINGS).read_text())
        self.assertEqual(persistent, before)
        self.assertEqual(persistent[PROJECT_ENROLLMENT], {PROJECT: template})
        self.assertEqual(persistent[PROJECT]["project_id"], source["id"])
        self.assertEqual(set(persistent), {PROJECT_ENROLLMENT, PROJECT})
        self.assertFalse(any(call[0] == "POST" for call in cloud.folder_requests))
        self.assertFalse(any(call[:2] == ("POST", "/api/v1/projects") for call in cloud.calls))
        self.assertNotIn(BOOTSTRAP, json.dumps(result))
        modern = {key: value for key, value in template.items() if key != "environment"}
        prepared = {**persistent, PROJECT_ENROLLMENT: {PROJECT: modern}}
        write_private(self.state / BINDINGS, prepared)
        staging = next(item for item in source["environments"] if item["slug"] == "staging")
        parent = source["root"]
        for index, path in enumerate(("/build", "/build/public"), start=3):
            identity = "50000000-0000-4000-8000-" + str(index).zfill(12)
            cloud.folders[source["id"], "staging", path] = {
                "id": identity, "name": path.rsplit("/", 1)[1],
                "envId": staging["id"], "parentId": parent, "isReserved": False}
            parent = identity
        stale = self.admin.request(ACTOR, PROJECT, "stale-binding", enroll_infisical=True,
                                   environment="staging")
        write_private(self.state / BINDINGS, {**prepared, PROJECT: {**prepared[PROJECT],
                                                                "public_path": "/changed"}})
        with self.assertRaises(PermissionError):
            self.jobs.submit(ACTOR, RESOURCE, WORKFLOW, "stale-binding", admin=stale,
                             expires=time.time() + 300)
        write_private(self.state / BINDINGS, prepared)
        staged = self.submit("staging", enroll_infisical=True, environment="staging")
        with patch.object(InfisicalBindings, "activate", autospec=True, side_effect=lose_confirmation):
            self.run_worker()
        blocked = self.jobs.get(ACTOR, staged)
        self.assertEqual((blocked["state"], blocked["result"]["effects"]), ("BLOCKED", "uncertain"))
        extended = json.loads((self.state / BINDINGS).read_text())
        self.assertEqual(set(extended[PROJECT]["environments"]), {"dev", "staging"})
        self.assertEqual(extended[PROJECT]["project_id"], source["id"])
        displaced = identities.with_name("fixture-identities-displaced")
        identities.rename(displaced)
        unavailable = self.reconcile(staged)
        self.assertEqual(unavailable["targets"]["infisical_binding"], "matches")
        self.assertFalse(unavailable["continuation_available"])
        # Older runs persisted the observed lack of authority in the result.
        with self.jobs.transaction() as conn:
            conn.execute("UPDATE jobs SET result=json_set(result,'$.continuation_available',json('false')) "
                         "WHERE id=?", (staged,))
        with self.assertRaises(PermissionError):
            self.submit("missing-credential", continue_from=staged, enroll_infisical=True, environment="staging")
        identities.mkdir(mode=0o700)
        rotated = identities / "reader.json"
        write_private(rotated, {"clientId": "rotated-reader", "clientSecret": BOOTSTRAP})
        self.assertFalse(self.reconcile(staged)["continuation_available"])
        with self.assertRaises(PermissionError):
            self.submit("rotated-credential", continue_from=staged, enroll_infisical=True, environment="staging")
        rotated.unlink()
        identities.rmdir()
        displaced.rename(identities)
        self.assertTrue(self.reconcile(staged)["continuation_available"])
        with patch.object(self.admin, "script_sha256", "f" * 64):
            self.assertFalse(self.reconcile(staged)["continuation_available"])
            with self.assertRaises(PermissionError):
                self.submit("changed-script", continue_from=staged, enroll_infisical=True, environment="staging")
        with self.assertRaises(PermissionError):
            self.submit("different-environment", continue_from=staged, enroll_infisical=True, environment="dev")
        with self.assertRaises(PermissionError):
            self.submit("different-operation", continue_from=staged)
        resumed = self.submit("finish-staging", continue_from=staged, enroll_infisical=True,
                              environment="staging")
        self.assertEqual(resumed, self.submit("finish-staging", continue_from=staged, enroll_infisical=True,
                                             environment="staging"))
        with patch.object(InfisicalBindings, "activate", autospec=True) as rewrite:
            self.run_worker()
            rewrite.assert_not_called()
        self.assertEqual(self.jobs.get(ACTOR, resumed)["state"], "SUCCEEDED")
        with self.assertRaisesRegex(ValueError, "CONTINUATION_ALREADY_USED"):
            self.submit("second-slot", continue_from=staged, enroll_infisical=True, environment="staging")
        self.assertEqual(json.loads((self.state / BINDINGS).read_text()), extended)
        self.assertFalse(any(call[0] == "POST" for call in cloud.folder_requests))
        # A missing journal may only be reconstructed offline from retained
        # matching evidence. An observed binding alone is insufficient.
        historical = self.submit("historical", enroll_infisical=True, environment="staging")
        self.assertEqual(self.jobs.claim()["id"], historical)
        with self.jobs.transaction() as conn:
            conn.execute("DELETE FROM remote_wsl_effects WHERE job_id=?", (historical,))
        with exclusive_worker(self.jobs):
            self.assertEqual(self.jobs.recover_interrupted(), 1)
        with self.assertRaisesRegex(ValueError, "OPERATOR_RECONCILIATION_REQUIRED"):
            self.reconcile(historical)
        with self.assertRaises(QueueLimitError):
            self.submit("unreconciled", continue_from=historical, enroll_infisical=True, environment="staging")

        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from project_os_bridge import reconcile as offline
        from project_os_bridge.authenticated import exclusive_http_service
        output = StringIO()
        args = ["reconcile", "--state-dir", str(self.state), "--reconcile-remote-wsl", historical,
                "--confirm-quiescent"]
        with (patch("sys.argv", args),
              patch.object(offline, "load_config", return_value=policy.verifier),
              patch("project_os_bridge.workspace_jobs.load_supervised_workspace_policy", return_value=policy),
              patch("project_os_bridge.lifecycle.exclusive_lifecycle", nullcontext),
              patch("project_os_bridge.maintenance_guard.require_no_installation"),
              redirect_stdout(output), redirect_stderr(StringIO())):
            with exclusive_http_service(self.state), self.assertRaises(SystemExit) as live:
                offline.main()
            self.assertEqual(live.exception.code, 1)
            changed = {**extended, PROJECT: {**extended[PROJECT],
                       "environments": {key: value for key, value in extended[PROJECT]["environments"].items()
                                        if key != "staging"}}}
            write_private(self.state / BINDINGS, changed)
            self.restart_policy()
            with patch("project_os_bridge.workspace_jobs.load_supervised_workspace_policy",
                       return_value=self.jobs.policy), self.assertRaises(SystemExit) as unproven:
                offline.main()
            self.assertEqual(unproven.exception.code, 1)
            with self.jobs.transaction() as conn:
                self.assertIsNone(conn.execute("SELECT 1 FROM remote_wsl_effects WHERE job_id=?",
                                               (historical,)).fetchone())
            self.assertEqual(Diagnostics(policy.verifier, self.state.parent).jobs()[
                "unresolved_administration_effects"], 1)
            write_private(self.state / BINDINGS, extended)
            offline.main()
        recovered = json.loads(output.getvalue())
        self.assertTrue(recovered["targets"]["binding_precondition_verified"])
        self.assertTrue(recovered["continuation_available"])
        self.assertEqual(recovered["state"], "INTERRUPTED")
        recovered_child = self.submit("verify-historical", continue_from=historical,
                                      enroll_infisical=True, environment="staging")
        with patch.object(InfisicalBindings, "activate", autospec=True) as rewrite:
            self.run_worker()
            rewrite.assert_not_called()
        self.assertEqual(self.jobs.get(ACTOR, recovered_child)["state"], "SUCCEEDED")
        self.assertEqual(self.jobs.get(ACTOR, historical)["state"], "INTERRUPTED")
        self.assertEqual(json.loads((self.state / BINDINGS).read_text()), extended)
        # Revocation is not repaired by a new request after a process restart.
        write_private(self.state / BINDINGS, {PROJECT_ENROLLMENT: {PROJECT: modern}})
        self.restart_policy()
        with self.assertRaisesRegex(ValueError, "CONTINUATION_REQUIRED"):
            self.submit("revoked-binding", enroll_infisical=True, environment="staging")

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

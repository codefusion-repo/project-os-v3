"""Real queue and processes; explicit doubles for account and provider boundaries."""
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from project_os_bridge import artifacts, isolation, operators, worker
from project_os_bridge.core import Jobs
from project_os_bridge.maintenance import save, TUNNEL_CONTROLS
from project_os_bridge.workos_auth import BROWSER_ACCESS


class OperatorJobs(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.project = self.home / "sample"
        (self.project / ".git").mkdir(parents=True)
        self.root = self.home / ".instance"
        self.root.mkdir(mode=0o700)
        (self.root / "service").mkdir(mode=0o700)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.jobs = Jobs(self.state)
        self.url = "https://api.openai.com/v1/mcp/test"
        self.issuer = "https://demo.authkit.app"
        self.primary = "user_primary"
        save(self.root / "oauth.json", dict(resource=self.url, issuer=self.issuer, subject=self.primary))
        (self.state / BROWSER_ACCESS).touch(mode=0o600)
        self.controls = {self.url: dict(enabled=True, browser=True, name="test")}
        save(self.state / TUNNEL_CONTROLS, self.controls)
        self.grant = dict(resource=self.url, revision=0)
        self.profile = operators.configure(self.root, self.issuer, "user_beta", restricted=True,
                                           projects=[str(self.project)], integrations=["github"])
        self.beta = self.actor("user_beta")
        operators.configure(self.root, self.issuer, "user_gamma", restricted=False)
        self.gamma = self.actor("user_gamma")

    def actor(self, user):
        return operators.operator_id(self.issuer, user, self.issuer, self.primary)

    def submit(self, actor, command, key="sample", **kwargs):
        return self.jobs.submit(actor, command, str(self.project), key, tunnel_grant=self.grant, **kwargs)["job_id"]

    def test_shared_actor_can_run_shell_and_register_evidence_but_keeps_history_separate(self):
        ident = self.submit(self.gamma, 'id -u; cat >output', stdin="fixture")
        with patch.object(isolation, "owner_command") as isolated:
            worker.dispatch(self.jobs, self.jobs.claim(), lambda: True)
        isolated.assert_not_called()
        result = self.jobs.evidence(self.gamma, ident, "stdout", 0, 100)
        self.assertEqual((result["state"], result["log"]["text"].strip()), ("SUCCEEDED", str(os.getuid())))
        item = artifacts.Artifacts(self.jobs).register(self.gamma, ident, "output", None)
        self.assertEqual(item["size"], 7)
        for other in (self.primary, self.beta):
            with self.assertRaisesRegex(ValueError, "ARTIFACT_NOT_FOUND"):
                artifacts.Artifacts(self.jobs).get(other, item["artifact_id"])

    def test_live_revoke_interrupts_process_and_never_replays(self):
        ident = self.submit(self.gamma, 'echo ready >signal; sleep 60')
        thread = threading.Thread(target=worker.dispatch, args=(self.jobs, self.jobs.claim(), lambda: True))
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while not (self.project / "signal").exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue((self.project / "signal").exists())
            self.controls[self.url]["browser_revision"] = 1
            save(self.state / TUNNEL_CONTROLS, self.controls)
            thread.join(timeout=9)
            self.assertFalse(thread.is_alive())
            row = self.jobs.get(self.gamma, ident)
            self.assertEqual((row["state"], row["cleanup"]), ("INTERRUPTED", "confirmed"))
            worker.recover(self.jobs)
            self.assertIsNone(self.jobs.claim())
        finally:
            if thread.is_alive():
                self.jobs.cancel(self.gamma, ident)
                thread.join(timeout=8)

    def test_unavailable_identity_denies_admission_and_dispatch_without_running(self):
        with patch.object(isolation, "available", return_value=False):
            with self.assertRaisesRegex(ValueError, "ISOLATION_UNAVAILABLE"):
                self.submit(self.beta, "false")
        with patch.object(isolation, "available", return_value=True):
            ident = self.submit(self.beta, "false")
        with patch.object(isolation, "available", return_value=False), patch("subprocess.Popen") as spawn:
            worker.dispatch(self.jobs, self.jobs.claim(), lambda: True)
            spawn.assert_not_called()
        self.assertEqual(self.jobs.get(self.beta, ident)["cleanup"], "not_started")

    def test_grant_rechecked_for_aliases_inodes_and_capabilities(self):
        other = self.home / "other"
        other.mkdir()
        (self.project / "alias").symlink_to(other)
        with patch.object(isolation, "available", return_value=True):
            for path in (other, self.root, self.home, self.project / "alias", self.project / "..", "/mnt/c"):
                with self.assertRaises(PermissionError):
                    self.jobs.submit(self.beta, ["true"], str(path), "attempt")
            for options in (dict(android_qa={}), dict(visual={}), dict(create_cwd=True)):
                with self.assertRaises(PermissionError):
                    self.submit(self.beta, ["true"], **options)
            self.submit(self.beta, ["true"])
            self.project.rename(self.home / "previous")
            (self.project / ".git").mkdir(parents=True)
            with self.assertRaises(PermissionError):
                self.submit(self.beta, ["true"], key="next")
            with patch("subprocess.Popen") as spawn:
                worker.dispatch(self.jobs, self.jobs.claim(), lambda: True)
                spawn.assert_not_called()

    def test_registry_absence_and_primary_change_cannot_promote_an_operator(self):
        with self.assertRaises(ValueError):
            operators.configure(self.root, self.issuer, "user_beta", restricted=False)
        save(self.root / "oauth.json", dict(resource=self.url, issuer=self.issuer, subject="user_beta"))
        for actor in (self.primary, self.beta, self.gamma):
            with self.assertRaises(PermissionError):
                operators.access(self.root, actor)
        (self.root / operators.PROFILE).unlink()
        with self.assertRaises(PermissionError):
            self.submit(self.beta, ["true"])

    def test_restricted_artifacts_never_read_service_files(self):
        with patch.object(isolation, "available", return_value=True):
            ident = self.submit(self.beta, "true")
        (self.project / "alias").symlink_to(self.root)
        (self.project / "owned-by-service").write_text("sample")
        with patch("pwd.getpwnam") as lookup:
            lookup.return_value.pw_uid = os.getuid() + 1
            for path in ("alias/oauth.json", "../.instance/oauth.json", str(self.root / "oauth.json"),
                         "owned-by-service", ".git/config"):
                with self.assertRaises((ValueError, OSError)):
                    artifacts.Artifacts(self.jobs).register(self.beta, ident, path, None)
        self.assertFalse(self.jobs.list_artifacts(self.beta, ident)["artifacts"])

    def test_github_requires_explicit_profile_repository_and_native_user(self):
        allowed = lambda: operators.permits(self.root, self.profile, "github_context")
        self.assertFalse(allowed())
        directory = self.root / "service" / (self.profile["linux_user"] + "-gh")
        directory.mkdir(mode=0o700)
        for name in ("login", "hosts.yml"):
            (directory / name).write_text("fixture")
            (directory / name).chmod(0o600)
        self.assertTrue(allowed())
        with (patch("project_os_bridge.checkout_identity.checkout_origin", return_value="team/sample"),
              patch("project_os_bridge.github_transport.gh_request") as request):
            read = lambda repo: operators.github_reader(self.root, self.beta, self.profile, repo)
            with self.assertRaises(PermissionError):
                read("team/other")
            request.assert_not_called()
            request.return_value = {"complete": True, "data": {"login": "other"}}
            with self.assertRaises(PermissionError):
                read("team/sample")
            request.return_value["data"]["login"] = "fixture"
            fetch = read("team/sample")
            fetch(None, "repos/team/sample/issues/1")
            request.assert_called_with(directory, "repos/team/sample/issues/1")
            operators.configure(self.root, self.issuer, "user_beta", restricted=True, revoked=True)
            with self.assertRaises(PermissionError):
                fetch(None, "repos/team/sample/issues/1")

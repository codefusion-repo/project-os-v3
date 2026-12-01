import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from project_os_bridge.github import _http_result
from project_os_bridge.github_operational import (
    AUDIT_NAME, FLAG, GitHubContextAudit, load_operational_provider,
)


class OperationalGitHubTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        # Fixture account and local session observations; no live gh calls.
        self.enterContext(patch("project_os_bridge.github.native_session_stamp", return_value=("fixture",)))
        self.enterContext(patch("project_os_bridge.github.native_account", return_value=(123, "fixture")))
        self.verifier = SimpleNamespace(state_dir=self.state, subject="user_fixture", enabled=lambda: True)
        self.config = {"version": 2, "name": "demo", "repositories": ["example/demo"],
                       "github_context": {"project": "demo", "repository": "example/demo", "repository_id": 123}}
        project = self.root / "project"
        project.mkdir()
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        (project / ".gitignore").write_text(".project-os/\n")
        (project / ".project-os").mkdir(mode=0o700)
        self.binding = project / ".project-os" / "config.json"
        self.flag = self.state / FLAG

    def configure(self):
        self.binding.touch(mode=0o600)
        self.binding.write_text(json.dumps(self.config))

    def provider(self):
        self.configure()
        provider = load_operational_provider(self.verifier, supervised=True, project_config=self.binding)
        self.flag.touch(mode=0o600)
        return provider

    def response(self, endpoint):
        base = "https://api.github.com/repos/example/demo"
        if endpoint == "repos/example/demo":
            return {"complete": True, "data": {"id": 123, "full_name": "example/demo"}}
        if "/comments?" in endpoint:
            return {"complete": True, "data": []}
        return {"complete": True, "data": {"number": 1, "title": "fixture", "body": None,
                                           "state": "open", "comments": 0,
                                           "repository_url": base, "url": base + "/issues/1"}}

    def test_default_disabled_profile_and_startup_opt_in(self):
        self.assertIsNone(load_operational_provider(self.verifier, supervised=False))
        self.configure()
        with self.assertRaises(PermissionError):
            load_operational_provider(self.verifier, supervised=False, project_config=self.binding)
        provider = load_operational_provider(self.verifier, supervised=True, project_config=self.binding)
        with patch.object(provider.reader, "_request") as request:
            with self.assertRaises(PermissionError):
                provider.read("user_fixture", "demo", [1])
            request.assert_not_called()
        self.flag.touch(mode=0o600)
        restarted = load_operational_provider(self.verifier, supervised=True, project_config=self.binding)
        self.assertEqual(restarted.require("user_fixture", "demo"), "example/demo")
        with self.assertRaises(PermissionError):
            load_operational_provider(self.verifier, supervised=False, project_config=self.binding)
        with self.assertRaises(PermissionError):
            load_operational_provider(self.verifier, supervised=True)
        self.verifier.enabled = lambda: False
        with self.assertRaises(PermissionError):
            restarted.require("user_fixture", "demo")
        self.verifier.enabled = lambda: True
        self.flag.unlink()
        with self.assertRaises(PermissionError):
            restarted.require("user_fixture", "demo")
        self.binding.write_text('{"principal":"user_fixture","principal":"other"}')
        with self.assertRaises(ValueError):
            load_operational_provider(self.verifier, supervised=True, project_config=self.binding)

    def test_maintenance_suspended_marker_allows_startup_but_denies_access(self):
        self.configure()
        service = self.root / "service"
        service.mkdir(mode=0o700)
        runtime = service / "runtime.json"
        runtime.touch(mode=0o600)
        runtime.write_text(json.dumps({"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
            "github_projects": {"demo": {"config": str(self.binding),
                "repository": "example/demo", "repository_id": 123}}}))
        self.flag.touch(mode=0o600)
        marker = "maintenance:" + "a" * 64 + "\n"
        self.flag.write_text(marker)
        for options in ({"project_config": self.binding}, {"multi": True}):
            with self.subTest(options=options):
                self.verifier.enabled = lambda: False
                provider = load_operational_provider(self.verifier, supervised=True, **options)
                self.assertEqual(self.flag.read_text(), marker)

                def require():
                    if options.get("multi"):
                        context, _ = provider.open_project("user_fixture", "demo")
                        return context.require("user_fixture", "demo")
                    return provider.require("user_fixture", "demo")

                with self.assertRaises(PermissionError):
                    require()
                # Global admission alone must not grant GitHub access.
                self.verifier.enabled = lambda: True
                with self.assertRaises(PermissionError):
                    require()
                self.flag.write_text("")
                self.assertEqual(require(), "example/demo")
                self.flag.write_text(marker)
        with self.assertRaises(PermissionError):
            load_operational_provider(self.verifier, supervised=False, multi=True)

    def test_restart_rejects_malformed_persistent_opt_in(self):
        self.configure()
        self.flag.touch(mode=0o600)
        self.flag.write_text("not empty")
        with self.assertRaises((PermissionError, ValueError)):
            load_operational_provider(self.verifier, supervised=True, project_config=self.binding)
        self.flag.write_text("")
        self.flag.chmod(0o644)
        with self.assertRaises(PermissionError):
            load_operational_provider(self.verifier, supervised=True, project_config=self.binding)
        self.flag.unlink()
        self.flag.symlink_to(self.binding)
        with self.assertRaises(OSError):
            load_operational_provider(self.verifier, supervised=True, project_config=self.binding)

    def test_positive_and_revocation_before_next_request(self):
        provider = self.provider()
        with patch.object(provider.reader, "_request", side_effect=self.response) as request:
            result = provider.read("user_fixture", "demo", [1])
            self.assertTrue(result["complete"])
            self.assertEqual(request.call_count, 3)
        def revoke(endpoint):
            result = self.response(endpoint)
            self.flag.unlink()
            return result
        with patch.object(provider.reader, "_request", side_effect=revoke) as request:
            with self.assertRaises(PermissionError):
                provider.read("user_fixture", "demo", [1])
            request.assert_called_once()

    def test_unrelated_project_preferences_do_not_revoke_binding(self):
        provider = self.provider()
        self.binding.write_text(json.dumps({**self.config, "name": "Updated demo",
                                            "prompt_dir": ".project-os/other-prompts"}, indent=2))
        with patch.object(provider.reader, "_request", side_effect=self.response) as request:
            result = provider.read("user_fixture", "demo", [1])
            self.assertTrue(result["complete"])
            self.assertEqual(request.call_count, 3)
            self.binding.write_text(json.dumps({**self.config, "repositories": ["example/other"]}))
            with self.assertRaises(PermissionError):
                provider.read("user_fixture", "demo", [1])
            self.assertEqual(request.call_count, 3)

    def test_binding_change_and_other_project_denied(self):
        provider = self.provider()
        with patch.object(provider.reader, "_request") as request:
            with self.assertRaises(PermissionError):
                provider.read("user_fixture", "other", [1])
            self.binding.write_text(json.dumps({**self.config, "github_context": {**self.config["github_context"], "repository_id": 456}}))
            with self.assertRaises(PermissionError):
                provider.read("user_fixture", "demo", [1])
            request.assert_not_called()

    def test_identity_once_per_batch_and_mismatch_before_payload(self):
        provider = self.provider()
        def response(endpoint):
            result = self.response(endpoint)
            if "/issues/" in endpoint and "/comments?" not in endpoint:
                number = int(endpoint.rsplit("/", 1)[1])
                result["data"]["number"] = number
                result["data"]["url"] = "https://api.github.com/repos/example/demo/issues/" + str(number)
            return result
        with patch.object(provider.reader, "_request", side_effect=response) as request:
            result = provider.read("user_fixture", "demo", [1, 2, 2])
            self.assertTrue(result["complete"])
            self.assertEqual(request.call_count, 5)
            self.assertEqual(sum(call.args == ("repos/example/demo",) for call in request.call_args_list), 1)
        with patch.object(provider.reader, "_request", return_value={
                "complete": True, "data": {"id": 999, "full_name": "example/demo"}}) as request:
            result = provider.read("user_fixture", "demo", [1, 2])
            self.assertFalse(result["complete"])
            self.assertEqual(result["error"], "RESOURCE_MISMATCH")
            self.assertEqual(result["issues"], {})
            self.assertEqual(result["omitted_issues"], [1, 2])
            request.assert_called_once_with("repos/example/demo")

    def test_tracked_project_config_denied(self):
        self.configure()
        subprocess.run(["git", "-C", str(self.binding.parent.parent), "add", "-f",
                        ".project-os/config.json"], check=True)
        with self.assertRaises(PermissionError):
            load_operational_provider(self.verifier, supervised=True, project_config=self.binding)

    def test_rate_limit_discards_batch(self):
        provider = self.provider()
        with patch.object(provider.reader, "_request",
                          return_value={"complete": False, "error": "GH_RATE_LIMIT"}) as request:
            result = provider.read("user_fixture", "demo", [1, 2])
        self.assertEqual(result["error"], "GH_RATE_LIMIT")
        self.assertEqual(result["issues"], {})
        request.assert_called_once()

    def test_dynamic_projects_and_mid_batch_revocation(self):
        self.configure()
        service = self.root / "service"
        service.mkdir(mode=0o700)
        runtime = service / "runtime.json"
        runtime.touch(mode=0o600)
        entry = {"config": str(self.binding), "repository": "example/demo", "repository_id": 123}
        data = {"tunnel": "fixture", "tunnel_id": "fixture", "image": None, "github_projects": {}}
        runtime.write_text(json.dumps(data))
        provider = load_operational_provider(self.verifier, supervised=True, multi=True)
        self.flag.touch(mode=0o600)
        self.assertFalse(provider.available("user_fixture"))
        with self.assertRaises(PermissionError):
            provider.open_project("user_fixture", "demo")
        data["github_projects"]["demo"] = entry
        runtime.write_text(json.dumps(data))
        self.assertTrue(provider.available("user_fixture"))
        context, _ = provider.open_project("user_fixture", "demo")
        with patch.object(context.reader, "_request", side_effect=self.response) as request:
            self.assertTrue(context.read("user_fixture", "demo", [1])["complete"])
            self.assertEqual(request.call_count, 3)
        other = self.root / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        (other / ".gitignore").write_text(".project-os/\n")
        (other / ".project-os").mkdir(mode=0o700)
        config = other / ".project-os" / "config.json"
        config.touch(mode=0o600)
        config.write_text(json.dumps({"version": 2, "repositories": ["example/other"],
                                      "github_context": {"project": "other", "repository": "example/other",
                                                         "repository_id": 456}}))
        data["github_projects"]["other"] = {"config": str(config), "repository": "example/other",
                                             "repository_id": 456}
        runtime.write_text(json.dumps(data))
        other_context, _ = provider.open_project("user_fixture", "other")
        self.assertEqual(other_context.require("user_fixture", "other"), "example/other")
        with self.assertRaises(PermissionError):
            other_context.require("user_fixture", "demo")
        def revoke(endpoint):
            data["github_projects"].pop("demo")
            runtime.write_text(json.dumps(data))
            return self.response(endpoint)
        with patch.object(context.reader, "_request", side_effect=revoke) as request:
            with self.assertRaises(PermissionError):
                context.read("user_fixture", "demo", [1])
            request.assert_called_once()
        self.assertEqual(other_context.require("user_fixture", "other"), "example/other")
        with self.assertRaises(PermissionError):
            provider.open_project("user_fixture", "demo")

    def test_audit_closed_schema_and_capacity(self):
        audit = GitHubContextAudit(self.state)
        audit.record("admitted")
        audit.record("complete")
        records = [json.loads(line) for line in (self.state / AUDIT_NAME).read_text().splitlines()]
        self.assertEqual([r["outcome"] for r in records], ["admitted", "complete"])
        self.assertTrue(all(set(r) == {"at", "event", "outcome"} for r in records))
        with self.assertRaises(ValueError):
            audit.record("arbitrary text")
        with patch("project_os_bridge.github_operational.MAX_AUDIT", 1):
            with self.assertRaises(OSError):
                audit.record("partial")
        self.assertEqual(len((self.state / AUDIT_NAME).read_text().splitlines()), 2)

    def test_audit_offline_rotation_preserves_history_and_resumes(self):
        audit = GitHubContextAudit(self.state)
        audit.record("admitted")
        audit.record("complete", event="methodology_context")
        active = self.state / AUDIT_NAME
        before = active.read_bytes()
        with patch("project_os_bridge.github_operational.MAX_AUDIT", len(before)):
            with self.assertRaises(OSError):
                audit.record("admitted")
            self.assertEqual(active.read_bytes(), before)
            # No concurrent readers/writers in this disposable offline test.
            archive_dir = self.root / "audit-archive"
            archive_dir.mkdir(mode=0o700)
            archive = archive_dir / AUDIT_NAME
            self.assertFalse(archive.exists())
            active.rename(archive)
            self.assertEqual(archive.read_bytes(), before)
            self.assertFalse(active.exists())
            # Recreate the writer as on restart; capacity applies only to
            # the active sidecar, not retained archive bytes.
            resumed = GitHubContextAudit(self.state)
            resumed.record("admitted")
            self.assertEqual(len(active.read_text().splitlines()), 1)
        resumed.record("complete")
        self.assertEqual([json.loads(line)["outcome"] for line in
                          active.read_text().splitlines()], ["admitted", "complete"])
        self.assertEqual(active.stat().st_mode & 0o777, 0o600)
        self.assertEqual(active.stat().st_nlink, 1)
        self.assertEqual(archive.read_bytes(), before)

    def test_http_rate_limit_and_generic_error(self):
        for raw in (
                b"HTTP/2.0 429 Too Many Requests\r\nRetry-After: 10\r\n\r\n{}",
                b"HTTP/2.0 403 Forbidden\r\nX-Ratelimit-Remaining: 0\r\n\r\n{}",
                b"HTTP/1.1 403 Forbidden\nRetry-After: 10\n\n{}",
                b'HTTP/2.0 403 Forbidden\r\nContent-Type: application/json\r\n\r\n{"message":"secondary rate limit exceeded"}'):
            self.assertEqual(_http_result(raw, 1), {"complete": False, "error": "GH_RATE_LIMIT"})
        self.assertEqual(_http_result(b"HTTP/2.0 403 Forbidden\r\n\r\nprivate", 1),
                         {"complete": False, "error": "GH_HTTP_ERROR"})
        self.assertEqual(_http_result(b'HTTP/2.0 200 OK\r\nX-Test: private\r\n\r\n{"id": 1}', 0),
                         {"complete": True, "data": {"id": 1}})


    def test_native_account_change_discards_read(self):
        provider = self.provider()
        with patch.object(provider.reader, "account", side_effect=[(1, "first"), (2, "second")]), \
                patch.object(provider.reader, "_request", side_effect=self.response):
            with self.assertRaisesRegex(PermissionError, "GH_SESSION_CHANGED"):
                provider.read("user_fixture", "demo", [1])

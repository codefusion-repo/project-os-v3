import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from project_os_bridge import local_enrollment as enrollment
from project_os_bridge.core import Jobs, Policy
from project_os_bridge.notifications import validate_config


class EnrollmentTests(unittest.TestCase):
    def test_legacy_history_requires_exact_checkout_and_recipe(self):
        from project_os_bridge.workspace_preflight import binding_digest
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            entry = {"config": str(root / ".project-os/config.json"),
                     "repository": "org/app", "repository_id": 42}
            request = {"project": "app", "profile": "expo-apk-qa",
                       "binding": binding_digest(entry, root),
                       "qa_signer_sha256": "signer", "qa_plan_sha256": "plan"}
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.row_factory = sqlite3.Row
            db.executescript("CREATE TABLE jobs (id TEXT, workflow TEXT, state TEXT, result TEXT);"
                             "CREATE TABLE workspace_inputs (job_id TEXT, request TEXT);")
            class History:
                @contextmanager
                def transaction(self):
                    yield db
            db.execute("INSERT INTO jobs VALUES ('1','workspace_execute','SUCCEEDED',?)",
                       (json.dumps({"repository_id": 42}),))
            db.execute("INSERT INTO workspace_inputs VALUES ('1',?)", (json.dumps(request),))
            args = (History(), "app", entry, "expo-apk-qa")
            self.assertEqual(enrollment.legacy_history(*args, signer="signer", plan="plan"),
                             [{"repository_id": 42}])
            self.assertEqual(enrollment.legacy_history(*args, signer="different", plan="plan"), [])
            changed = {**entry, "repository_id": 43}
            with self.assertRaisesRegex(PermissionError, "LEGACY_HISTORY_AMBIGUOUS"):
                enrollment.legacy_history(History(), "app", changed, "expo-apk-qa",
                                          signer="signer", plan="plan")

    def test_reconcile_legacy_qa_only_adds_id_and_is_idempotent(self):
        from project_os_bridge.workspace_preflight import binding_digest
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            alias = "app"
            entry = {"config": str(root / ".project-os/config.json"),
                     "repository": "org/app", "repository_id": 42}
            path = root / enrollment.SUPERVISED_EXECUTION
            old = {alias: {"expo-apk-qa": {"qa": {"native": "native"},
                     "qa_signing": {"package": "org.app", "java_home": "/java", "build_tools": "/sdk"}}},
                   "neighbor": {"expo-apk-qa": {"repository_id": 44}}}
            enrollment.write_private(path, None, old)
            @contextmanager
            def state(_):
                yield root
            @contextmanager
            def lock(_):
                yield
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.executescript("CREATE TABLE jobs (id TEXT, state TEXT);"
                             "CREATE TABLE workspace_inputs (job_id TEXT, request TEXT);")
            class History:
                @contextmanager
                def transaction(self):
                    yield db
            with (patch.object(enrollment, "local_change", state),
                  patch.object(enrollment, "registry_entries", return_value={alias: entry}),
                  patch.object(enrollment, "read_project_binding", return_value=(alias, "org/app", 42)),
                  patch.object(enrollment, "verify_project", return_value={"identity": True}),
                  patch.object(enrollment, "Jobs", return_value=History()),
                  patch("project_os_bridge.worker.exclusive_worker", lock),
                  patch("project_os_bridge.infisical.binding_write_lock", lock),
                  patch.object(enrollment, "verify_legacy_qa") as verify):
                verify.side_effect = PermissionError("LEGACY_HISTORY_AMBIGUOUS")
                with self.assertRaises(PermissionError):
                    enrollment.reconcile_legacy(root, alias, "expo-apk-qa")
                self.assertEqual(enrollment.raw_config(path, 65536)[1], old)
                verify.side_effect = None
                self.assertTrue(enrollment.reconcile_legacy(root, alias, "expo-apk-qa"))
                self.assertFalse(enrollment.reconcile_legacy(root, alias, "expo-apk-qa"))
            expected = json.loads(json.dumps(old))
            expected[alias]["expo-apk-qa"]["repository_id"] = 42
            self.assertEqual(enrollment.raw_config(path, 65536)[1], expected)


    def test_pending_legacy_only_reports_existing_unbound_resources(self):
        legacy = {"qa": {}, "qa_signing": {"package": "org.app"}}
        execution = {"app": {"expo-apk-qa": legacy,
                             "flutter-apk-qa": {**legacy, "repository_id": 42}}}
        self.assertEqual(enrollment.pending_legacy(execution, {"app": {"project_id": "fixture"}}, "app"),
                         ["expo-apk-qa", "infisical"])
        self.assertEqual(enrollment.pending_legacy(execution, {}, "other"), [])
        execution["app"]["expo-apk-qa"] = {**legacy, "repository_id": 42}
        self.assertEqual(enrollment.pending_legacy(execution, {"app": {"repository_id": 42}}, "app"), [])

    def test_verify_legacy_qa_reads_existing_identity_and_never_rotates_it(self):
        from project_os_bridge import android_qa
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / "qa-signing" / "42" / "identity"
            for part in (directory.parent.parent, directory.parent, directory):
                part.mkdir(mode=0o700)
            for name, content in (("qa.p12", b"synthetic-key"),
                                  ("password", b"a" * 64),
                                  ("identity.json", json.dumps({"package": "org.app",
                                      "certificate_sha256": "b" * 64}).encode())):
                path = directory / name
                path.touch(mode=0o600)
                path.write_bytes(content)
            original = {path.name: path.read_bytes() for path in directory.iterdir()}
            tools = Mock()
            tools.certificate.return_value = "b" * 64
            receipt = {"repository_id": 42, "certificate_sha256": "b" * 64,
                       "metadata": {"package": "org.app"}}
            result = {"qa_finalization": {"state": "SUCCEEDED", "receipt": receipt}}
            binding = {"qa": {}, "qa_signing": {"package": "org.app", "java_home": "/java",
                                                "build_tools": "/sdk"}}
            with (patch.object(android_qa, "AndroidQATools", return_value=tools),
                  patch.object(enrollment, "legacy_history", return_value=[result])):
                enrollment.verify_legacy_qa(root, None, "app", {"repository_id": 42},
                                            "expo-apk-qa", binding)
                tools.certificate.return_value = "c" * 64
                with self.assertRaisesRegex(PermissionError, "LEGACY_QA_IDENTITY_MISMATCH"):
                    enrollment.verify_legacy_qa(root, None, "app", {"repository_id": 42},
                                                "expo-apk-qa", binding)
                tools.generate.assert_not_called()
            self.assertEqual({path.name: path.read_bytes() for path in directory.iterdir()}, original)

    def test_group_selection_is_idempotent_and_revocation_is_scoped(self):
        current = {"infisical_read"}
        selected = ["git-read", "codex-implement"]
        result = enrollment.change_grants(current, selected, True)
        self.assertEqual(result, current | {"workspace_git_read", "workspace_prepare",
                         "workspace_materialize", "workspace_execute", "codex-implement"})
        self.assertEqual(enrollment.change_grants(result, selected, True), result)
        after = enrollment.change_grants(result, ["codex-implement"], False)
        self.assertIn("workspace_git_read", after)
        self.assertNotIn("workspace_execute", after)
        self.assertNotIn("codex-implement", after)
        self.assertEqual(enrollment.change_grants(after, ["prepare"], False), current)

    def test_codex_toolchain_is_configured_without_project_registry(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            @contextmanager
            def state(_):
                yield root
            environment = {"PATH": "/usr/bin:/bin"}
            with (patch.object(enrollment, "local_change", state),
                  patch.object(enrollment, "registry_entries", side_effect=AssertionError("No registry")),
                  patch.object(enrollment, "discover_toolchain", return_value=environment),
                  patch.object(enrollment.shutil, "which", return_value="/usr/bin/codex")):
                self.assertTrue(enrollment.configure_codex_toolchain(root))
                self.assertFalse(enrollment.configure_codex_toolchain(root))
            _, config = enrollment.raw_config(root / enrollment.SUPERVISED_EXECUTION, 65536)
            self.assertEqual(config, {"$toolchains": {"codex-implement": environment}})

    def test_optional_provider_failure_keeps_independent_profile_and_bindings(self):
        root = Path("/fixture")
        calls = []
        def apply(path, alias, names, enabled):
            self.assertEqual((path, alias, enabled), (root, "a", True))
            calls.extend(names)
            if names == ["drive-delivery"]:
                raise ValueError("DRIVE_ENROLLMENT_PENDING")
            return True
        with patch.object(enrollment, "project_change", side_effect=apply), patch.object(
                enrollment, "apply_infisical", side_effect=ValueError("INFISICAL_NOT_FOUND")) as infisical:
            results = enrollment.enable_selected(root, "a", ["drive-delivery", "infisical-enroll", "expo-test"])
        self.assertEqual(calls, ["expo-test", "drive-delivery", "infisical-enroll"])
        self.assertEqual(results["expo-test"], "guardado")
        self.assertIn("DRIVE_ENROLLMENT_PENDING", results["drive-delivery"])
        self.assertIn("grant guardado", results["infisical-enroll"])
        infisical.assert_called_once_with(root, "a", create=False)

    def test_read_only_handle_uses_real_rows_and_never_initializes_a_database(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            actor = "user_TestSubject"
            policy = Policy([(actor, "submit", "disposable"), (actor, "read", "disposable")])
            with self.assertRaises(FileNotFoundError):
                Jobs(root, policy, read_only=True)
            self.assertEqual(list(root.iterdir()), [])
            jobs = Jobs(root, policy)
            job_id = jobs.submit(actor, "disposable", "probe_check", "fixture")
            original = hashlib.sha256(jobs.db.read_bytes()).hexdigest()
            class Verifier:
                state_dir = root
                subject = actor
                enabled = lambda self: True
            with patch.object(enrollment, "local_policy", return_value=(Verifier(), policy)):
                result = enrollment.observe_jobs(root, filters={"state": "QUEUED"})
                self.assertEqual(result["jobs"][0]["id"], job_id)
                self.assertEqual(enrollment.observe_jobs(root, job=job_id)["events"][0]["state"], "QUEUED")
                Verifier.enabled = lambda self: False
                with self.assertRaises(PermissionError):
                    enrollment.observe_jobs(root, job=job_id)
            reader = Jobs(root, policy, read_only=True)
            with self.assertRaises(sqlite3.OperationalError):
                reader.submit(actor, "disposable", "probe_check", "refuse-write")
            self.assertEqual(original, hashlib.sha256(jobs.db.read_bytes()).hexdigest())

    def test_resend_scopes_keep_cutoffs_and_revoke_last_recipient_without_losing_key(self):
        start = "2026-11-08T00:30:00+00:00"
        later = "2026-11-08T00:31:00+00:00"
        data = validate_config({"api_key": "re_fixture_only", "from": "qa@example.invalid",
                                "recipients": {}, "enabled_since": start})
        address = "owner@example.invalid"
        enrollment.resend_scope(data, "a", address, True, start)
        enrollment.resend_scope(data, "A-other", address, True, later)
        enrollment.resend_scope(data, "a", address.upper(), True, later)
        self.assertEqual(data["scope_since"][address], {"a": start, "A-other": later})
        enrollment.resend_scope(data, "a", address, False, later)
        self.assertEqual(data["recipients"], {address: ["A-other"]})
        enrollment.resend_scope(data, "A-other", address, False, later)
        self.assertEqual(validate_config(data)["recipients"], {})
        self.assertEqual(data["api_key"], "re_fixture_only")

    def test_project_mismatch_blocks_expansion_but_does_not_block_revocation(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            grants = root / enrollment.SUPERVISED_GRANTS
            enrollment.write_private(grants, None, {"a": ["workspace_git_read"], "b": ["infisical_read"]})
            @contextmanager
            def state(_):
                yield root
            entry = {"a": {"config": str(root / "config.json"), "repository": "test/a", "repository_id": 12}}
            with patch.object(enrollment, "local_change", state), patch.object(enrollment, "registry_entries", return_value=entry), patch.object(enrollment, "read_project_binding", return_value=("a", "test/other", 13)):
                with self.assertRaises(PermissionError):
                    enrollment.project_change(root, "a", ["git-fetch"], True)
                self.assertTrue(enrollment.project_change(root, "a", ["git-read"], False))
                self.assertFalse(enrollment.project_change(root, "a", ["git-read"], False))
            self.assertEqual(enrollment.raw_config(grants, 65536)[1], {"b": ["infisical_read"]})

    def test_dormant_authority_cannot_be_restored_by_registering_one_alias(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            grants = root / enrollment.SUPERVISED_GRANTS
            enrollment.write_private(grants, None, {"a": ["infisical_read"], "b": ["infisical_read"]})
            enrollment.remove_dormant_authority(root, "a")
            self.assertEqual(enrollment.raw_config(grants, 65536)[1], {"b": ["infisical_read"]})
            self.assertEqual(grants.stat().st_mode & 0o777, 0o600)
            enrollment.remove_dormant_authority(root, "a")

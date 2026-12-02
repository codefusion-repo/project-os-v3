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
    def test_grouped_installation_preserves_explicit_omissions_and_independent_success(self):
        from unittest.mock import Mock
        selected = set(enrollment.INSTALLATION_FLAGS)
        actual = set()
        def apply(root, name, enabled, *, expected):
            self.assertEqual(set(expected), actual)
            if name == "admin":
                raise PermissionError("WSL_UNAVAILABLE")
            if enabled:
                actual.add(name)
            else:
                actual.remove(name)
        with patch.object(enrollment, "installation_selection", side_effect=lambda root: set(actual)), \
             patch.object(enrollment, "installation", side_effect=apply) as write, \
             patch.object(enrollment, "require_https"), \
             patch.object(enrollment, "service_operation") as service:
            outcomes = enrollment.apply_installation(Path("/fixture"), selected, set(), start=True)
            service.assert_called_once_with(Path("/fixture"), "start")
            self.assertEqual(actual, selected - {"admin"})
            self.assertIn("pendiente", outcomes["admin"])
            write.reset_mock()
            enrollment.apply_installation(Path("/fixture"), actual, actual)
            write.assert_not_called()
            enrollment.apply_installation(Path("/fixture"), actual - {"github"}, actual)
            self.assertNotIn("github", actual)
            with self.assertRaisesRegex(PermissionError, "INSTALLATION_PERMISSIONS_CHANGED"):
                enrollment.apply_installation(Path("/fixture"), selected, selected)

    def test_static_project_profiles_do_not_execute_manifest_code(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "package.json").write_text(json.dumps({"dependencies": {"expo": "fixture"},
                                                         "scripts": {"test": "fixture"}}))
            (root / "package-lock.json").touch()
            enrollment.profile_requirements(root, "expo-test")
            with self.assertRaisesRegex(ValueError, "EXPO_SCRIPT_REQUIRED"):
                enrollment.profile_requirements(root, "expo-typecheck")
            with self.assertRaisesRegex(ValueError, "PROFILE_INPUT_MISSING"):
                enrollment.profile_requirements(root, "flutter-test")
            (root / "pubspec.yaml").write_text("dependencies:\n  flutter:\n    sdk: flutter\n")
            (root / "pubspec.lock").touch()
            enrollment.profile_requirements(root, "flutter-test")
            (root / "app.json").write_text(json.dumps({"expo": {"android": {"package": "org.example.qa"}}}))
            self.assertEqual(enrollment.qa_metadata(root, "expo-apk-qa"), ("org.example.qa", "managed-expo"))

    def test_explicit_infisical_extension_keeps_previous_binding_and_paths(self):
        from project_os_bridge.infisical import BINDINGS, ENROLLMENT, PROJECT_ENROLLMENT, CONNECTION_FIELDS
        from test_infisical import config, write_private
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            prior = {**config(), "repository_id": 17, "writer": "reader"}
            connection = {key: prior[key] for key in CONNECTION_FIELDS}
            write_private(state / BINDINGS, {ENROLLMENT: connection, "alpha": prior})
            enrollment.select_infisical_scope(state, "alpha", 17, {"expo-test"})
            data = json.loads((state / BINDINGS).read_text())
            policy = data[PROJECT_ENROLLMENT]["alpha"]
            self.assertEqual(policy["environment"], "dev")
            self.assertEqual(policy["private_path"], "/test")
            self.assertEqual(data["alpha"], prior)
            enrollment.select_infisical_scope(state, "alpha", 17, {"expo-test", "flutter-test"},
                                               environment="staging", allow_write=True)
            data = json.loads((state / BINDINGS).read_text())
            self.assertNotIn("environment", data[PROJECT_ENROLLMENT]["alpha"])
            self.assertEqual(data[PROJECT_ENROLLMENT]["alpha"]["public_path"], "/public")
            self.assertEqual(data["alpha"], prior)
            with self.assertRaises(PermissionError):
                enrollment.select_infisical_scope(state, "alpha", 19, {"expo-test"}, environment="prod")

    def test_bridge_edit_refuses_active_service_before_prompt(self):
        from project_os_bridge import maintenance
        from unittest.mock import Mock
        @contextmanager
        def lock(*_):
            yield
        controller = Mock()
        controller.locked.side_effect = lock
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (patch.object(enrollment, "prepared_unit", return_value=root / "unit"),
                  patch.object(enrollment, "exclusive_lifecycle", lock),
                  patch.object(enrollment, "require_no_installation"),
                  patch.object(maintenance, "Maintenance", return_value=controller),
                  patch.object(enrollment, "snapshot", return_value={"active": "active", "pending_job": False}),
                  patch.object(enrollment, "infisical_field") as prompt):
                with self.assertRaisesRegex(PermissionError, "STOP_BRIDGE_FIRST"):
                    enrollment.edit_bridge(root)
                prompt.assert_not_called()

    def test_bridge_edit_preserves_config_on_failure_and_cancel(self):
        from contextlib import nullcontext
        from unittest.mock import Mock
        from project_os_bridge import maintenance, supervised
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, service = root / "state", root / "service"
            state.mkdir(mode=0o700)
            service.mkdir(mode=0o700)
            oauth = {"issuer": "https://fixture.authkit.app",
                     "resource": "https://api.openai.com/v1/mcp/fixture", "subject": "user_fixture"}
            runtime = {"tunnel": "/usr/bin/fixture", "tunnel_id": "fixture", "image": None}
            enrollment.write_private(root / "oauth.json", None, oauth)
            enrollment.write_private(service / "runtime.json", None, runtime)
            key = service / "runtime-key"
            key.touch(mode=0o600)
            key.write_text("old-fixture-key-123")
            original = key.read_bytes()
            controller = Mock()
            controller.locked.return_value = nullcontext()
            controller.current.return_value = None
            with (patch.object(enrollment, "prepared_unit", return_value=root / "unit"),
                  patch.object(enrollment, "exclusive_lifecycle", return_value=nullcontext()),
                  patch.object(enrollment, "require_no_installation"),
                  patch.object(maintenance, "Maintenance", return_value=controller),
                  patch.object(enrollment, "snapshot", return_value={"active": "inactive", "pending_job": False}),
                  patch.object(supervised, "commands") as commands):
                values = [oauth["issuer"], oauth["resource"], oauth["subject"], "new-fixture-key-123"]
                with patch.object(enrollment, "infisical_field", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        enrollment.edit_bridge(root)
                self.assertEqual(key.read_bytes(), original)
                commands.side_effect = ValueError("INVALID_RUNTIME")
                with patch.object(enrollment, "infisical_field", side_effect=values), patch("builtins.input", return_value="n"):
                    with self.assertRaisesRegex(ValueError, "INVALID_RUNTIME"):
                        enrollment.edit_bridge(root)
                self.assertEqual(key.read_bytes(), original)
                commands.side_effect = None
                with patch.object(enrollment, "infisical_field", side_effect=values), patch("builtins.input", return_value="n"):
                    self.assertTrue(enrollment.edit_bridge(root))
                self.assertEqual(key.read_text(), "new-fixture-key-123")
                self.assertEqual(enrollment.raw_config(root / "oauth.json", 16384)[1], oauth)
                self.assertEqual(enrollment.raw_config(service / "runtime.json", 65536)[1], runtime)

    def test_rebind_infisical_checks_same_resource_and_preserves_binding_on_denial(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from project_os_bridge import infisical
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            identities = state / "infisical-identities"
            identities.mkdir(mode=0o700)
            old = {"region": "us", "organization_slug": "fixture",
                   "organization_id": "10000000-0000-4000-8000-000000000000", "reader": "old"}
            new = {**old, "reader": "new"}
            binding = {**old, "environment": "prod",
                       "project_id": "20000000-0000-4000-8000-000000000000", "repository_id": 42,
                       "private_path": "/test", "profiles": {"expo-test": []}}
            data = {infisical.ENROLLMENT: new, "demo": binding}
            path = state / infisical.BINDINGS
            enrollment.write_private(path, None, data)
            enrollment.write_private(infisical.reader_credential(state, new), None,
                                     {"clientId": "fixture", "clientSecret": "fixture-secret"})
            bindings = SimpleNamespace(enrollment=new, bindings={"demo": binding})
            scope = lambda *a, **k: (42, {"expo-test"})
            client = MagicMock()
            client.__enter__.return_value = client
            client.project_details.return_value = (binding["project_id"], "environment-fixture")
            with patch.object(enrollment, "InfisicalClient", return_value=client):
                client.secrets.side_effect = infisical.InfisicalError("INFISICAL_DENIED")
                with self.assertRaisesRegex(infisical.InfisicalError, "INFISICAL_DENIED"):
                    enrollment.rebind_infisical(state, "demo", bindings, lambda: None, scope)
                self.assertEqual(infisical.read_bindings(path), data)
                client.secrets.side_effect = None
                self.assertTrue(enrollment.rebind_infisical(state, "demo", bindings, lambda: None, scope))
            self.assertEqual(infisical.read_bindings(path), {**data, "demo": {**binding, **new}})

    def test_disconnect_resend_and_infisical_preserves_configuration(self):
        from contextlib import nullcontext
        from unittest.mock import Mock
        from project_os_bridge import maintenance, infisical, notifications
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "state"
            state.mkdir(mode=0o700)
            identities = state / "infisical-identities"
            identities.mkdir(mode=0o700)
            policy = {"region": "us", "organization_slug": "fixture",
                      "organization_id": "10000000-0000-4000-8000-000000000000",
                      "reader": "machine-fixture"}
            binding = {infisical.ENROLLMENT: policy}
            credential = infisical.reader_credential(state, policy)
            enrollment.write_private(credential, None, {"clientId": "fixture-id", "clientSecret": "fixture-secret"})
            enrollment.write_private(state / infisical.BINDINGS, None, binding)
            mail = {"from": "old@example.invalid", "api_key": "re_oldfixture123",
                    "enabled_since": "2026-11-01T00:00:00+00:00",
                    "recipients": {"recipient@example.invalid": ["installation"]}}
            enrollment.write_private(state / "resend.json", None, mail)
            controller = Mock()
            controller.locked.return_value = nullcontext()
            controller.current.return_value = None
            with (patch.object(enrollment, "prepared_unit", return_value=root / "unit"),
                  patch.object(enrollment, "exclusive_lifecycle", return_value=nullcontext()),
                  patch.object(enrollment, "require_no_installation"),
                  patch.object(maintenance, "Maintenance", return_value=controller),
                  patch.object(enrollment, "snapshot", return_value={"active": "inactive", "pending_job": False})):
                self.assertTrue(enrollment.disconnect_provider(root, "infisical"))
                self.assertFalse(enrollment.disconnect_provider(root, "infisical"))
                self.assertFalse(credential.exists())
                self.assertEqual(infisical.read_bindings(state / infisical.BINDINGS), binding)
                with self.assertRaises(infisical.InfisicalError):
                    enrollment.verify_infisical(root)
                self.assertTrue(enrollment.disconnect_provider(root, "resend"))
                self.assertFalse(enrollment.disconnect_provider(root, "resend"))
                _, saved = enrollment.raw_config(state / "resend.json", 16384)
                self.assertEqual(saved, {**mail, "api_key": ""})
                with self.assertRaisesRegex(ValueError, "INVALID_RESEND_CONFIG"):
                    notifications.config(state)
                with (patch.object(enrollment, "local_change", return_value=nullcontext(state)),
                      patch("builtins.input", return_value=""),
                      patch.object(enrollment, "hidden", return_value="re_newfixture123")):
                    self.assertTrue(enrollment.configure_resend(root, "installation", False, configure_only=True))
                self.assertEqual(notifications.config(state), {**mail, "api_key": "re_newfixture123"})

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

    def test_lifecycle_refuses_busy_jobs_before_stopping(self):
        from project_os_bridge import lifecycle, maintenance, worker
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "state"
            state.mkdir(mode=0o700)
            Jobs(state, Policy([]))
            @contextmanager
            def lock(*_):
                yield
            controller = Mock()
            controller.current.return_value = None
            controller.locked.side_effect = lock
            controller.idle_jobs.side_effect = RuntimeError("Pending jobs")
            service = {"linked": True, "active": "active", "pending_job": False}
            with (patch.object(enrollment, "prepared_unit", return_value=root / "unit"),
                  patch.object(enrollment, "exclusive_lifecycle", lock),
                  patch.object(enrollment, "snapshot", return_value=service),
                  patch.object(enrollment, "require_no_installation"),
                  patch.object(maintenance, "Maintenance", return_value=controller),
                  patch.object(worker, "exclusive_worker", lock),
                  patch.object(lifecycle, "operate") as operate):
                for action in ("stop", "restart"):
                    with self.assertRaisesRegex(RuntimeError, "Pending jobs"):
                        enrollment.service_operation(root, action)
                operate.assert_not_called()

    def test_terminal_effect_allows_stop_then_offline_reconcile_and_start(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from project_os_bridge import lifecycle, maintenance
        from project_os_bridge.authenticated import exclusive_http_service
        from project_os_bridge.reconcile import reconcile
        from project_os_bridge.worker import WorkerBusy, exclusive_worker, run_pending

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "state"
            state.mkdir(mode=0o700)
            (root / "service").mkdir(mode=0o700)
            jobs = Jobs(state, Policy([]), workflows=("workspace_execute",))
            ident, token, context = "a" * 32, "b" * 32, "c" * 64
            with jobs.transaction() as conn:
                conn.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
                             (ident, "owner", "workspace", "workspace_execute", "prior",
                              "FAILED", '{"reason":"cleanup_unconfirmed"}', "created", "updated"))
                jobs.event(conn, ident, "FAILED")
                conn.execute("INSERT INTO fixture_effects(job_id,token,context_id) VALUES(?,?,?)",
                             (ident, token, context))
            before = jobs.pending_effects()
            calls = []
            service = {"linked": True, "active": "active", "pending_job": False}

            def operate(_, action):
                calls.append(action)
                service["active"] = "active" if action == "start" else "inactive"
                if action == "stop":
                    with self.assertRaises(sqlite3.OperationalError):
                        with sqlite3.connect(jobs.db, timeout=0) as competing:
                            competing.execute("BEGIN IMMEDIATE")
                return service.copy()

            with (patch.object(enrollment, "prepared_unit", return_value=root / "unit"),
                  patch.object(enrollment, "exclusive_lifecycle", nullcontext),
                  patch.object(enrollment, "snapshot", side_effect=lambda _: service.copy()),
                  patch.object(enrollment, "require_no_installation"),
                  patch.object(lifecycle, "operate", side_effect=operate)):
                with exclusive_worker(jobs), self.assertRaises(WorkerBusy):
                    enrollment.service_operation(root, "stop")
                record = {"state": "RUNNING"}
                with patch.object(maintenance.Maintenance, "current", return_value=record):
                    with self.assertRaisesRegex(RuntimeError, "MAINTENANCE_BUSY"):
                        enrollment.service_operation(root, "stop")
                for job_state, result, reason in (
                        ("RUNNING", None, "Pending jobs"),
                        ("SUCCEEDED", {"qa_delivery_request": {"state": "QUEUED"}}, "Pending QA delivery"),
                        ("SUCCEEDED", {}, "Pending QA finalization")):
                    with jobs.transaction() as conn:
                        conn.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
                                     ("qa", "owner", "workspace", "workspace_execute", "qa", job_state,
                                      json.dumps(result), "created", "updated"))
                        conn.execute("INSERT INTO workspace_inputs VALUES(?,?)",
                                     ("qa", json.dumps({"qa_signer_sha256": "d" * 64})))
                    with self.assertRaisesRegex(RuntimeError, reason):
                        enrollment.service_operation(root, "stop")
                    with jobs.transaction() as conn:
                        conn.execute("DELETE FROM workspace_inputs WHERE job_id='qa'")
                        conn.execute("DELETE FROM jobs WHERE id='qa'")
                with self.assertRaisesRegex(RuntimeError, "Unresolved effects"):
                    enrollment.service_operation(root, "restart")
                with exclusive_http_service(state):
                    self.assertEqual(enrollment.service_operation(root, "stop")["active"], "inactive")
                    self.assertEqual(jobs.pending_effects(), before)
                    with self.assertRaises(BlockingIOError):
                        with exclusive_http_service(state):
                            reconcile(jobs, ident, quiescent=True)
                with self.assertRaisesRegex(RuntimeError, "Unresolved effects"):
                    maintenance.Maintenance.idle_jobs(SimpleNamespace(state=state))
                with self.assertRaisesRegex(RuntimeError, "Unresolved effects"):
                    enrollment.service_operation(root, "restart")
                with exclusive_http_service(state):
                    reconcile(jobs, ident, quiescent=True)
                self.assertEqual(enrollment.service_operation(root, "start")["active"], "active")
                run_pending(jobs)
            self.assertEqual(calls, ["stop", "start"])
            self.assertEqual(jobs.pending_effects(), [])
            with jobs.transaction() as conn:
                row = conn.execute("SELECT state,result FROM jobs WHERE id=?", (ident,)).fetchone()
                self.assertEqual(tuple(row), ("FAILED", '{"reason":"cleanup_unconfirmed"}'))
                self.assertEqual([row[0] for row in conn.execute("SELECT state FROM events")], ["FAILED"])

    def test_revoke_all_notifications_preserves_other_scopes_and_secret(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = validate_config({"api_key": "re_fixture_only", "from": "qa@example.invalid",
                                    "recipients": {"a@example.invalid": ["demo", "other"],
                                                   "b@example.invalid": ["demo", "installation"]},
                                    "enabled_since": "2026-11-08T00:30:00+00:00"})
            path = root / "resend.json"
            enrollment.write_private(path, None, data, 16384)
            before = path.read_bytes()
            @contextmanager
            def state(_):
                yield root
            with (patch.object(enrollment, "local_change", state),
                  patch.object(enrollment, "registry_entries", return_value={"demo": {}})):
                with self.assertRaisesRegex(PermissionError, "NOTIFICATION_PERMISSIONS_CHANGED"):
                    enrollment.configure_resend(root, "demo", False, revoke_all=True, expected_count=1)
                self.assertEqual(path.read_bytes(), before)
                self.assertTrue(enrollment.configure_resend(root, "demo", False, revoke_all=True, expected_count=2))
            result = enrollment.raw_config(path, 16384)[1]
            self.assertEqual(result["recipients"], {"a@example.invalid": ["other"], "b@example.invalid": ["installation"]})
            self.assertEqual(result["api_key"], data["api_key"])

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
                  patch.object(enrollment.shutil, "which", return_value="/usr/bin/codex"),
                  patch.dict(os.environ, {"CODEX_HOME": ""})):
                self.assertTrue(enrollment.configure_codex_toolchain(root))
                self.assertFalse(enrollment.configure_codex_toolchain(root))
            _, config = enrollment.raw_config(root / enrollment.SUPERVISED_EXECUTION, 65536)
            self.assertEqual(config, {"$toolchains": {"codex-implement": environment}})
            custom = str(root / "custom-codex")
            with (patch.object(enrollment, "local_change", state),
                  patch.object(enrollment.shutil, "which", return_value="/usr/bin/codex")):
                with patch.dict(os.environ, {"CODEX_HOME": custom}):
                    self.assertTrue(enrollment.configure_codex_toolchain(root))
                with patch.dict(os.environ, {"CODEX_HOME": ""}):
                    self.assertFalse(enrollment.configure_codex_toolchain(root))
            _, config = enrollment.raw_config(root / enrollment.SUPERVISED_EXECUTION, 65536)
            self.assertEqual(config["$toolchains"]["codex-implement"], {**environment, "CODEX_HOME": custom})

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
                enrollment, "prepare_infisical_scope", side_effect=ValueError("INFISICAL_NOT_FOUND")) as infisical:
            results = enrollment.enable_selected(root, "a", ["drive-delivery", "infisical-enroll", "expo-test"])
        self.assertEqual(calls, ["expo-test", "drive-delivery", "infisical-enroll"])
        self.assertEqual(results["expo-test"], "guardado")
        self.assertIn("DRIVE_ENROLLMENT_PENDING", results["drive-delivery"])
        self.assertIn("grant guardado", results["infisical-enroll"])
        infisical.assert_called_once_with(root, "a")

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

    def test_owner_monitor_is_independent_of_browser_and_rechecks_local_grants(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            state.mkdir(mode=0o700)
            service = root / "service"
            service.mkdir(mode=0o700)

            def private_json(path, value):
                path.write_text(json.dumps(value))
                path.chmod(0o600)

            actor = "user_TestSubject"
            config = {"issuer": "https://fixture.authkit.app",
                      "resource": "https://api.openai.com/v1/mcp/fixture",
                      "subject": actor}
            private_json(root / "oauth.json", config)
            private_json(service / "runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture",
                         "image": None, "github_projects": {"demo": {
                         "config": str(root / "demo/.project-os/config.json"),
                         "repository": "owner/demo", "repository_id": 1}}})
            grants = state / "workspace-grants.json"
            private_json(grants, {"demo": ["workspace_prepare"]})
            writer = Jobs(state, Policy([(actor, "submit", "disposable"), (actor, "read", "disposable")]))
            ident = writer.submit(actor, "disposable", "probe_check", "owner-local")
            original = hashlib.sha256(writer.db.read_bytes()).hexdigest()
            # Unit preparation is the external boundary in this synthetic
            # installation. The real private-file, subject and DB checks run.
            with patch.object(enrollment, "prepared_unit"):
                remote, _ = enrollment.local_policy(root)
                self.assertFalse(remote.enabled())
                authority, policy = enrollment.local_policy(root, owner_observation=True)
                self.assertTrue(authority.enabled())
                self.assertFalse(hasattr(authority, "verify_token"))
                self.assertEqual(enrollment.observe_jobs(root)["jobs"][0]["id"], ident)
                self.assertEqual(enrollment.observe_jobs(root, job=ident)["id"], ident)
                policy.require(actor, "read", "workspace")
                grants.unlink()
                with self.assertRaises(PermissionError):
                    policy.require(actor, "read", "workspace")
                with self.assertRaises(PermissionError):
                    enrollment.observe_jobs(root, filters={"project": "demo"})
                private_json(root / "oauth.json", {**config, "subject": "user_OtherSubject"})
                self.assertFalse(authority.enabled())
                with self.assertRaises(PermissionError):
                    enrollment.observe_jobs(root, job=ident)
            self.assertFalse((state / enrollment.BROWSER).exists())
            self.assertEqual(original, hashlib.sha256(writer.db.read_bytes()).hexdigest())

    def test_owner_monitor_includes_maintenance_and_preserves_receipt_privacy(self):
        from project_os_bridge.maintenance import request, save
        from project_os_bridge.notifications import maintenance_event, receipt_key, NotificationSender
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            state.mkdir(mode=0o700)
            service = root / "service"
            service.mkdir(mode=0o700)
            history = service / "maintenance"
            history.mkdir(mode=0o700)
            actor = "user_TestSubject"
            save(root / "oauth.json", {"issuer": "https://fixture.authkit.app",
                 "resource": "https://api.openai.com/v1/mcp/fixture", "subject": actor})
            save(service / "runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture",
                                            "image": None, "github_projects": {}})
            writer = Jobs(state, Policy([(actor, "submit", "disposable"), (actor, "read", "disposable")]))
            ident = writer.submit(actor, "disposable", "probe_check", "ordinary")
            marker = state / enrollment.MAINTENANCE
            marker.touch(mode=0o600)
            def record(key, status, stamp):
                return {"request": request("update", "a"*40, "b"*40, "c"*64, 123, key),
                        "state": status, "stage": "complete", "flags": [],
                        "previous": {"sha": "a"*40, "wheel_sha256": "d"*64},
                        "updated_at": stamp}
            recent = record("1"*64, "SUCCEEDED", "2099-01-01T00:00:00+00:00")
            older = record("2"*64, "BLOCKED", "2020-01-01T00:00:00+00:00")
            save(history / "active.json", recent)
            save(history / ("2"*64 + ".json"), older)
            cfg = {"from": "sender@example.test", "api_key": "re_fixture_key",
                   "enabled_since": "2021-01-01T00:00:00+00:00",
                   "recipients": {"recipient@example.test": ["installation", "demo"]}}
            save(state / "resend.json", cfg)
            sender = NotificationSender(writer, actor, lambda: True)
            sender.schema()
            with writer.transaction() as conn:
                conn.execute("INSERT INTO notification_receipts VALUES(?,?, 'ACCEPTED',?,1,?,NULL,?,0)",
                             (receipt_key(maintenance_event(recent)["identity"], "recipient@example.test"),
                              "fixture", 1, 1, "fixture"))
            with patch.object(enrollment, "prepared_unit"):
                page = enrollment.observe_jobs(root, filters={"limit": 1})
                self.assertEqual(page["jobs"][0]["id"], "1"*64)
                self.assertIsNone(page["jobs"][0]["elapsed_seconds"])
                next_page = enrollment.observe_jobs(root, filters={"cursor": page["next_cursor"], "limit": 2})
                self.assertEqual([row["id"] for row in next_page["jobs"]], [ident, "2"*64])
                self.assertIsNone(next_page["next_cursor"])
                self.assertEqual(len(enrollment.observe_jobs(root, filters={"resource": "maintenance"})["jobs"]), 2)
                self.assertEqual(len(enrollment.observe_jobs(root, filters={"project": "installation",
                                  "state": "BLOCKED"})["jobs"]), 1)
                self.assertEqual(enrollment.observe_jobs(root, job="1"*64)["resend_receipts"], ["accepted"])
                self.assertEqual(enrollment.observe_jobs(root, job="2"*64)["resend_receipts"], ["absent"])
                self.assertNotIn("recipient@example.test", str(enrollment.observe_jobs(root, job="1"*64)))
                recipients = enrollment.resend_recipients(root)
                self.assertEqual(recipients, {"configured": True, "recipients": [
                    {"email": "recipient@example.test", "scopes": ["demo", "installation"]}]})
                self.assertNotIn(cfg["api_key"], str(recipients))
                # Refresh sees real state transitions and archive, not a cached list.
                recent["state"] = "RUNNING"
                save(history / "active.json", recent)
                self.assertEqual(enrollment.observe_jobs(root, filters={"state": "RUNNING"})["jobs"][0]["id"], "1"*64)
                marker.unlink()
                self.assertEqual([row["id"] for row in enrollment.observe_jobs(root)["jobs"]], [ident])
                with self.assertRaises(PermissionError):
                    enrollment.observe_jobs(root, job="1"*64)
                with self.assertRaises(PermissionError):
                    enrollment.observe_jobs(root, filters={"resource": "maintenance"})
                cfg["api_key"] = ""
                save(state / "resend.json", cfg)
                self.assertFalse(enrollment.resend_recipients(root)["configured"])
                self.assertEqual(enrollment.resend_recipients(root)["recipients"], recipients["recipients"])
                save(state / "resend.json", {})
                with self.assertRaises(ValueError):
                    enrollment.resend_recipients(root)

    def test_resend_configuration_edit_preserves_recipients_and_cutoff(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "resend.json"
            original = {"from": "old@example.invalid", "api_key": "re_oldfixture123",
                        "enabled_since": "2026-11-01T00:00:00+00:00",
                        "recipients": {"recipient@example.invalid": ["installation"]}}
            enrollment.write_private(path, None, original, 16384)
            with patch.object(enrollment, "local_change", return_value=nullcontext(root)), patch(
                    "builtins.input", side_effect=["invalid", "new@example.invalid"]), patch.object(
                    enrollment, "hidden", side_effect=["invalid", "re_newfixture123"]):
                self.assertTrue(enrollment.configure_resend(root, "installation", False, configure_only=True))
            _, actual = enrollment.raw_config(path, 16384)
            self.assertEqual(actual["from"], "new@example.invalid")
            self.assertEqual(actual["api_key"], "re_newfixture123")
            self.assertEqual(actual["recipients"], original["recipients"])
            self.assertEqual(actual["enabled_since"], original["enabled_since"])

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

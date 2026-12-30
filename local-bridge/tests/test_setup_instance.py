from contextlib import nullcontext
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from project_os_bridge.setup_instance import initialize

ISSUER = "https://fixture.authkit.app"
RESOURCE = "https://api.openai.com/v1/mcp/tunnel_fixture"
SUBJECT = "user_fixture"


def outside_git_tempdir(bases=None):
    """Choose a real temporary directory outside host Git ancestors."""
    if bases is None:
        bases = ("/tmp", "/var/tmp", "/dev/shm", Path.home())
    for entry in bases:
        base = Path(entry).resolve()
        if base.is_dir() and os.access(base, os.W_OK | os.X_OK) and not any(
            os.path.lexists(parent / ".git") for parent in (base, *base.parents)
        ):
            return tempfile.TemporaryDirectory(dir=base)
    raise RuntimeError("Setup tests require a writable temporary base outside Git")


class SetupTests(unittest.TestCase):
    def test_guided_fields_retry_only_invalid_value(self):
        from project_os_bridge.setup_instance import guided_value, validate_subject
        with patch("builtins.input", side_effect=["", "not-a-user", SUBJECT]) as ask:
            self.assertEqual(guided_value("ID de usuario", validate_subject, "Usa user_..."), SUBJECT)
        self.assertEqual(ask.call_count, 3)

    def test_guided_subject_does_not_echo_invalid_key(self):
        from project_os_bridge.setup_instance import guided_value, validate_subject
        from contextlib import redirect_stderr
        import io
        output = io.StringIO()
        with patch("getpass.getpass", side_effect=["synthetic-not-a-subject", SUBJECT]) as hidden, \
                patch("builtins.input", side_effect=AssertionError("No echoed entry")), redirect_stderr(output):
            self.assertEqual(guided_value("ID", validate_subject, "Usa user_...", hidden=True), SUBJECT)
        self.assertEqual(hidden.call_count, 2)
        self.assertNotIn("synthetic-not-a-subject", output.getvalue())

    @unittest.skipIf(os.getuid() == 0, "Requires unprivileged user")
    def test_initialization_preserves_existing_and_retries_failure(self):
        import contextlib
        with outside_git_tempdir() as folder, patch("project_os_bridge.lifecycle.exclusive_lifecycle", side_effect=contextlib.nullcontext):
            root = Path(folder).resolve() / "instance"
            with patch("project_os_bridge.setup_instance.json.dump", side_effect=OSError("synthetic failure")):
                with self.assertRaises(OSError):
                    initialize(root, ISSUER, RESOURCE, SUBJECT)
            self.assertFalse(root.exists())
            self.assertEqual(list(Path(folder).iterdir()), [])
            initialize(root, ISSUER, RESOURCE, SUBJECT)
            original = (root / "oauth.json").read_bytes()
            with self.assertRaises(FileExistsError):
                initialize(root, ISSUER, RESOURCE, SUBJECT)
            self.assertEqual((root / "oauth.json").read_bytes(), original)

    def test_guided_subject_cancellation(self):
        from project_os_bridge.setup_instance import guided_value, validate_subject
        with patch("builtins.input", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            guided_value("ID", validate_subject, "Usa user_...")


    @unittest.skipIf(os.getuid() == 0, "Positive setup requires an unprivileged user")
    def test_new_private_disabled_instance(self):
        with outside_git_tempdir() as folder, patch("project_os_bridge.lifecycle.exclusive_lifecycle", side_effect=nullcontext):
            root = Path(folder).resolve() / "instance"
            state = initialize(root, ISSUER, RESOURCE, SUBJECT)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(state.stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / "oauth.json").stat().st_mode & 0o777, 0o600)
            self.assertFalse((state / "allow-browser").exists())
            with self.assertRaises(FileExistsError):
                initialize(root, ISSUER, RESOURCE, SUBJECT)

    @unittest.skipIf(os.getuid() == 0, "Positive setup requires an unprivileged user")
    def test_temporary_base_with_git_ancestor_is_skipped(self):
        with outside_git_tempdir() as folder, patch("project_os_bridge.lifecycle.exclusive_lifecycle", side_effect=nullcontext):
            parent = Path(folder)
            contaminated = parent / "contaminated"
            nested = contaminated / "tmp"
            nested.mkdir(parents=True)
            marker = contaminated / ".git"
            marker.mkdir()
            with outside_git_tempdir((nested, parent)) as fallback:
                self.assertEqual(Path(fallback).parent, parent)
                self.assertTrue(initialize(Path(fallback) / "instance", ISSUER, RESOURCE, SUBJECT).is_dir())
            self.assertTrue(marker.is_dir())
            self.assertEqual(list(nested.iterdir()), [])

    def test_git_ancestor_denied(self):
        for marker_is_file in (False, True):
            with self.subTest(marker_is_file=marker_is_file):
                with tempfile.TemporaryDirectory() as folder, patch(
                    "project_os_bridge.setup_instance.os.getuid", return_value=1000
                ):
                    root = Path(folder).resolve()
                    marker = root / ".git"
                    if marker_is_file:
                        marker.write_text("gitdir: synthetic\n", encoding="utf-8")
                    else:
                        marker.mkdir()
                    nested = root / "nested"
                    nested.mkdir()
                    with self.assertRaisesRegex(PermissionError, "outside Git"):
                        initialize(nested / "instance", ISSUER, RESOURCE, SUBJECT)
                    self.assertFalse((nested / "instance").exists())

    def test_root_denied(self):
        with tempfile.TemporaryDirectory() as folder, patch(
            "project_os_bridge.setup_instance.os.getuid", return_value=0
        ):
            root = Path(folder).resolve() / "instance"
            with self.assertRaisesRegex(PermissionError, "unprivileged"):
                initialize(root, ISSUER, RESOURCE, SUBJECT)
            self.assertFalse(root.exists())

    @unittest.skipIf(os.getuid() == 0, "Requires unprivileged user")
    def test_cli_both_paths(self):
        import json
        import sys
        from project_os_bridge.setup_instance import main
        with outside_git_tempdir() as folder, patch("project_os_bridge.lifecycle.exclusive_lifecycle",
                                                  side_effect=nullcontext):
            root = Path(folder).resolve() / "instance"
            original_umask = os.umask(0o077)
            try:
                with patch.object(sys, "argv", ["project-os-bridge-init", "--root", str(root)]), patch(
                    "builtins.input", side_effect=[ISSUER, RESOURCE, SUBJECT]
                ):
                    main()
                config = (root / "oauth.json").read_bytes()
                guided = root.with_name("guided")
                with patch.object(sys, "argv", ["project-os-bridge-init", "--root", str(guided), "--guided"]), patch(
                    "builtins.input", side_effect=[ISSUER, RESOURCE]
                ), patch("getpass.getpass", return_value=SUBJECT), patch(
                    "sys.stdin.isatty", return_value=True
                ), patch("sys.stderr.isatty", return_value=True):
                    main()
                self.assertEqual((guided / "oauth.json").read_bytes(), config)
                self.assertFalse((guided / "state" / "allow-browser").exists())
                self.assertEqual(json.loads(config)["subject"], SUBJECT)
                self.assertFalse((root / "state" / "allow-browser").exists())
                tunnel = Path(folder).resolve() / "tunnel-client"
                tunnel.write_text("#!/bin/sh\nexit 0\n")
                tunnel.chmod(0o700)
                with patch.object(sys, "argv", ["project-os-bridge-init", "--root", str(root), "--prepare-service"]), patch(
                    "builtins.input", side_effect=[str(tunnel), ""]
                ), patch("sys.stdin.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True), patch(
                    "getpass.getpass", return_value="synthetic-only-runtime-key"
                ):
                    main()
                self.assertEqual((root / "oauth.json").read_bytes(), config)
                self.assertTrue((root / "service" / "project-os-bridge.service").is_file())
                self.assertFalse((root / "state" / "allow-browser").exists())
            finally:
                os.umask(original_umask)

    def test_cli_help_exposes_service_option(self):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, "-I", "-m", "project_os_bridge.setup_instance", "--help"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--prepare-service", result.stdout)
        self.assertNotIn("--remote-wsl-enable", result.stdout)
        self.assertNotIn("--no-fixture", result.stdout)


class FirstBridgeMemory(unittest.TestCase):
    def setUp(self):
        from project_os_bridge.core import Jobs
        from project_os_bridge import memory, memory_scope
        home = Path(self.enterContext(outside_git_tempdir())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch("project_os_bridge.lifecycle.exclusive_lifecycle", nullcontext))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("PROJECT_OS_JOB_EVIDENCE", None)
        self.root = home / ".project-os-bridge"
        local = home / ".luchtar-memory"
        local.mkdir(mode=0o700)
        self.original = Jobs(local)
        self.repos = ["team/api", "team/web"]
        with self.original.transaction() as conn:
            self.old = memory_scope.configure_project(conn, "local", "Shop", self.repos)["project_ref"]
            access = memory.Scope.resolve(conn, "local", repository=self.repos[0])
            memory_scope.configure_project(conn, "local", "Paused", ["team/paused"])
            memory_scope.configure_project(conn, "local", "Paused", None)
        self.note = memory.Entry(request_key="client", kind="decision", topic="date",
                                 summary="Fechas UTC", expected_version=0)
        memory.record(self.original, access, self.note, surface="cli")
        memory.record(self.original, access, self.note.model_copy(update={
            "request_key": "server", "summary": "Segundos UTC", "expected_version": 1, "related": [1]}), surface="cli")
        self.before = self.original.db.read_bytes()

    def setup_bridge(self, reply):
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value=reply):
            return initialize(self.root, ISSUER, RESOURCE, SUBJECT)

    def test_noninteractive_setup_never_shares_history(self):
        with patch("sys.stdin.isatty", return_value=False), patch("builtins.input") as prompt:
            with self.assertRaisesRegex(ValueError, "MEMORY_CANCELLED"):
                initialize(self.root, ISSUER, RESOURCE, SUBJECT)
            prompt.assert_not_called()
        self.assertFalse(self.root.exists())
        self.assertEqual(self.before, self.original.db.read_bytes())

    def test_refusal_and_failed_import_preserve_source_and_allow_retry(self):
        from project_os_bridge import memory_scope
        with self.assertRaisesRegex(ValueError, "MEMORY_CANCELLED"):
            self.setup_bridge("")
        self.assertFalse(self.root.exists())
        with patch.object(memory_scope, "configure_project", side_effect=ValueError("interrupted")):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                self.setup_bridge("s")
        self.assertFalse(self.root.exists())
        self.assertEqual(self.before, self.original.db.read_bytes())
        self.setup_bridge("s")
        with self.assertRaises(FileExistsError):
            self.setup_bridge("s")

    def test_terminal_can_continue_if_the_operator_pauses_before_service_preparation(self):
        from types import SimpleNamespace
        from project_os_bridge import admin, memory_scope
        from project_os_bridge.maintenance import Maintenance
        state = self.setup_bridge("s")
        entry = self.note.model_copy(update={"expected_version": 2, "request_key": "offline"})
        with (patch.object(memory_scope, "checkout_repository", return_value="team/api"),
              patch.object(admin, "exclusive_lifecycle", nullcontext), patch("sys.stdin") as terminal):
            terminal.buffer.read.return_value = entry.model_dump_json().encode()
            result = admin.project_memory(SimpleNamespace(operation="write", repository=None),
                                          SUBJECT, state, Maintenance(self.root, self.root.parent))
        self.assertEqual(result["version"], 3)
        self.assertFalse((self.root / "service").exists())

    def test_new_operator_continues_local_notes_with_a_fresh_browser_reference(self):
        from project_os_bridge import memory, memory_scope
        from project_os_bridge.core import Jobs
        from project_os_bridge.service_setup import prepare_initial_jobs
        state = self.setup_bridge("s")
        prepare_initial_jobs(state)
        jobs = Jobs(state, create=False)
        with jobs.transaction(write=False) as conn:
            terminal = memory.Scope.resolve(conn, SUBJECT, repository="team/web")
            ref = memory_scope.project(conn, SUBJECT, "Shop")["reference"]
            self.assertNotEqual(ref, self.old)
            self.assertIsNone(memory_scope.project(conn, SUBJECT, "Paused")["reference"])
            self.assertFalse(memory_scope.project_list(conn, "local"))
            self.assertFalse(memory_scope.project_list(conn, "another"))
            self.assertFalse(conn.execute("SELECT 1 FROM memory_sessions").fetchone())
        chat = memory_scope.Conversation(SUBJECT, "chat", "login")
        with self.assertRaisesRegex(ValueError, "MEMORY_PROJECT_REQUIRED"):
            chat.resolve(jobs, self.old, lambda: None)
        browser = chat.resolve(jobs, ref, lambda: None)
        self.assertEqual(memory.context(jobs, browser)["version"], 2)
        self.assertEqual(memory.context(jobs, browser, version=2)["entries"][0]["related"], [1])
        self.assertTrue(memory.record(jobs, terminal, self.note, surface="cli")["reused"])
        followup = self.note.model_copy(update={"expected_version": 2, "request_key": "third"})
        memory.record(jobs, browser, followup, surface="mcp")
        self.assertEqual(memory.context(jobs, terminal)["version"], 3)
        self.assertEqual(self.before, self.original.db.read_bytes())
        self.assertFalse((state / "allow-browser").exists())

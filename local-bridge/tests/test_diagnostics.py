import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from project_os_bridge.diagnostics import (
    Diagnostics, bounded_text, listener_counts, mount_counts, process_observations,
    codex_process_observations, supervisor_observations,
)
from project_os_bridge.core import Jobs


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.verifier = SimpleNamespace(state_dir=self.state, subject="user_fixture")
        self.diagnostics = Diagnostics(self.verifier, self.root)

    def test_private_read_limits_and_no_follow(self):
        path = self.state / "data"
        path.touch(mode=0o600)
        path.write_text("12345")
        self.assertEqual(bounded_text(path, 5, private=True), "12345")
        with self.assertRaises(ValueError):
            bounded_text(path, 4, private=True)
        alias = self.state / "alias"
        alias.symlink_to(path)
        with self.assertRaises(OSError):
            bounded_text(alias, private=True)

    def test_mount_aggregation_never_returns_paths_or_sources(self):
        raw = "\n".join((
            "1 0 0:1 / / rw - ext4 synthetic-root rw",
            "2 1 0:2 / /usr/lib/wsl/drivers ro - 9p private-source ro",
            "3 1 0:2 /private /secret-path rw shared:7 - 9p private-source rw",
        ))
        result = mount_counts(raw)
        self.assertEqual(result["host_backed_count"], 2)
        self.assertEqual(result["host_device_mount_count"], 2)
        self.assertEqual(result["host_subroot_count"], 1)
        self.assertEqual(result["host_shared_count"], 1)
        self.assertTrue(result["wsl_driver_path_seen"])
        self.assertNotIn("private-source", json.dumps(result))
        self.assertNotIn("secret-path", json.dumps(result))
        with self.assertRaises(ValueError):
            mount_counts("malformed")

    def test_process_capabilities_are_observations(self):
        raw = "CapPrm: 0\nCapEff: 1\nCapAmb: 0\nNoNewPrivs: 0\nSeccomp: 2"
        result = process_observations(raw)
        self.assertFalse(result["capabilities_absent"])
        self.assertFalse(result["no_new_privileges"])
        self.assertEqual(result["seccomp_mode"], 2)
        with self.assertRaises(ValueError):
            process_observations(raw + "\nCapEff: 0")

    def test_codex_observations_do_not_attribute_or_expose_processes(self):
        proc = self.root / "proc"
        proc.mkdir()
        for pid, name, uid, parent, state in (
                (100, "codex", 123, 1, "S"),
                (101, "codex", 123, 99, "Z"),
                (102, "codex", 124, 1, "S"),
                (103, "unrelated", 123, 1, "S")):
            directory = proc / str(pid)
            directory.mkdir()
            (directory / "status").write_text(
                f"Name:\t{name}\nUid:\t{uid} {uid} {uid} {uid}\nPPid:\t{parent}\nState:\t{state}\n")
            (directory / "cmdline").write_text("private-command")
        result = codex_process_observations(proc, uid=123)
        self.assertEqual(result, {"name_candidates": 2, "parent_one_candidates": 1,
                                  "zombie_candidates": 1, "inventory_complete": True,
                                  "job_attribution": "not_established"})
        self.assertNotIn("private-command", json.dumps(result))

    def test_local_codex_identity_separate_from_remote_aggregate(self):
        proc = self.root / "proc"
        directory = proc / "123"
        directory.mkdir(parents=True)
        (directory / "status").write_text("Name:\tcodex\nUid:\t123 123 123 123\nPPid:\t1\nState:\tS\n")
        (directory / "stat").write_text("123 (codex (fixture)) S " + "0 " * 18 + "98765")
        remote = codex_process_observations(proc, uid=123)
        local = codex_process_observations(proc, uid=123, local_identities=True)
        self.assertNotIn("local_identities", remote)
        self.assertEqual(local["local_identities"], [{"pid": 123, "ppid": 1,
            "start_ticks": 98765, "zombie": False}])
        self.assertEqual(local["job_attribution"], "not_established")

    def test_supervisor_journal_filters_and_omits_untrusted_text(self):
        with patch("project_os_bridge.diagnostics.subprocess.run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout=(
                b"TUNNEL_EXIT code=1; bridge retained\nprivate unexpected text\n"
                b"BRIDGE_STARTUP_FAILURE stage=tls\n"
                b"BRIDGE_EXIT phase=startup code=2\n"
                b"BRIDGE_RECOVERY attempt=1\n"))
            result = supervisor_observations()
            self.assertEqual(result["counts"], {"tunnel_exit": 1, "bridge_startup_stage": 1,
                                                "bridge_exit": 1, "bridge_recovery": 1})
            self.assertEqual(result["last_event"], "bridge_recovery")
            self.assertEqual(result["last_startup_stage"], "tls")
            self.assertEqual(result["last_bridge_exit"], {"phase": "startup", "code": 2})
            self.assertEqual(result["last_tunnel_exit_code"], 1)
            self.assertNotIn("private", json.dumps(result))
            argv = run.call_args.args[0]
            self.assertIn("--unit=project-os-bridge.service", argv)
            self.assertIn("--lines=30", argv)
            self.assertEqual(run.call_args.kwargs["timeout"], 3)

    def test_listener_scope_and_no_addresses(self):
        raw = ("sl local_address rem_address st\n"
               "0: 0100007F:223D 00000000:0000 0A\n"
               "1: 00000000:223D 00000000:0000 0A\n"
               "2: 00000000:0050 00000000:0000 0A\n"
               "3: 0100007F:223D 00000000:0000 01\n")
        self.assertEqual(listener_counts(raw), (1, 1))
        ipv6 = "sl local_address rem_address st\n0: " + "0" * 32 + ":223D " + "0" * 32 + ":0000 0A"
        self.assertEqual(listener_counts(ipv6, ipv6=True), (0, 1))

    def test_jobs_read_only_and_caller_scoped(self):
        jobs = Jobs(self.root / "state")
        jobs.submit(self.verifier.subject, ["true"], str(self.root), "one")
        jobs.submit("user_another", ["false"], str(self.root), "one")
        before = jobs.db.read_bytes()
        result = self.diagnostics.jobs()
        self.assertEqual(result["counts"]["QUEUED"], 1)
        self.assertEqual(jobs.db.read_bytes(), before)

    def test_audit_aggregates_without_raw_records(self):
        path = self.state / "security-audit.jsonl"
        self.assertEqual(self.diagnostics.audit(), {"audit": "not_created"})
        path.touch(mode=0o600)
        path.write_text(json.dumps({"at": "private-time", "event": "mcp_http", "status": 403}) + "\n")
        self.assertEqual(self.diagnostics.audit()["http_status_counts"], {"403": 1})
        # The exact legacy collector schema remains usable even after the
        # new runtime writes an OAuth observation to its separate file.
        from project_os_bridge.security import Audit
        from project_os_bridge.workos_auth import AuthOutcome
        audit = Audit(self.state)
        audit.record(401, outcome=AuthOutcome.TOKEN_EXPIRED)
        self.assertEqual(self.diagnostics.audit(), {"audit": "observed",
                                                   "http_status_counts": {"403": 1, "401": 1}})
        self.assertEqual(set(json.loads(path.read_text().splitlines()[-1])),
                         {"at", "event", "status"})
        self.assertNotIn("TOKEN_EXPIRED", json.dumps(self.diagnostics.audit()))
        path.write_text(json.dumps({"at": "private-time", "event": "mcp_http", "status": 403, "secret": "private"}) + "\n")
        self.assertEqual(self.diagnostics.collect("audit")["status"], "unavailable")

    def test_runtime_lists_optional_cloud_tools_without_requiring_them(self):
        with patch("project_os_bridge.diagnostics.shutil.which",
                   side_effect=lambda name: "/fixture/bin/aws" if name == "aws" else None):
            result = self.diagnostics.collect("runtime")
        self.assertEqual(result["status"], "observed")
        tools = result["data"]["native_tools_available"]
        self.assertTrue(tools["aws"])
        for name in ("wrangler", "netlify", "firebase", "oci", "gcloud"):
            self.assertIs(tools[name], False)

    def test_failure_and_invalid_section_do_not_leak(self):
        with patch.object(self.diagnostics, "service", side_effect=PermissionError("/private/path")):
            result = self.diagnostics.collect("service")
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("private", json.dumps(result))
        with self.assertRaises(ValueError):
            self.diagnostics.collect("../../etc/shadow")

    def test_service_uses_exact_unit_read_only(self):
        from unittest.mock import Mock
        result = {"linked": True, "active": "active", "enabled": False, "pending_job": False}
        with patch("project_os_bridge.diagnostics.prepared_unit", return_value=Path("/fixed")) as prepare, \
                patch("project_os_bridge.diagnostics.snapshot", return_value=result) as snap, \
             patch("project_os_bridge.diagnostics.supervisor_observations", return_value={"status": "observed"}):
            self.assertEqual(self.diagnostics.service(), {**result, "supervisor": {"status": "observed"}})
            prepare.assert_called_once_with(self.root)
            with patch("project_os_bridge.diagnostics.systemctl", return_value=Mock()) as call:
                snap.call_args.args[1]("show", "fixed")
                call.assert_called_once_with("show", "fixed", timeout=3)

    def test_network_only_fixed_loopback_with_verified_metadata(self):
        from unittest.mock import Mock
        self.diagnostics.context = Mock()
        with patch("project_os_bridge.diagnostics.bounded_text", return_value="inventory"), \
                patch("project_os_bridge.diagnostics.listener_counts", side_effect=[(1, 0), (0, 0)]), \
                patch("project_os_bridge.diagnostics.read_metadata", return_value={"resource": "fixture"}) as read, \
                patch("project_os_bridge.diagnostics.verify_metadata") as verify, \
                patch("project_os_bridge.diagnostics.http.client.HTTPSConnection") as https:
            https.return_value.getresponse.return_value.status = 401
            result = self.diagnostics.network()
            self.assertTrue(result["metadata_verified"])
            self.assertTrue(result["unauthenticated_401"])
            read.assert_called_once_with(self.diagnostics.context)
            verify.assert_called_once_with({"resource": "fixture"}, self.verifier)
            https.assert_called_once_with("127.0.0.1", 8765, timeout=2, context=self.diagnostics.context)
            https.return_value.close.assert_called_once()
        with patch("project_os_bridge.diagnostics.bounded_text", return_value="inventory"), \
                patch("project_os_bridge.diagnostics.listener_counts", side_effect=[(1, 1), (0, 0)]), \
                patch("project_os_bridge.diagnostics.read_metadata") as read:
            self.assertFalse(self.diagnostics.network()["metadata_verified"])
            read.assert_not_called()

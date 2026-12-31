import hashlib
import json
import shutil
import subprocess
import sys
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

    def test_local_usage_separates_tunnels_and_job_descendants(self):
        from project_os_bridge import usage
        queue = Jobs(self.state)
        ident = queue.submit("fixture", ["true"], str(self.root), "usage")["job_id"]
        queue.claim()
        owner = {"pid": 13, "start": 30, "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}
        queue.attach(ident, owner, str(self.root))
        members = self.root / "members"
        members.write_text("10 11 12 13 14 15")
        # Supervisor, HTTP and tunnel, then owner, command and grandchild.
        parents = {10: 1, 11: 10, 12: 10, 13: 11, 14: 13, 15: 14}
        pages = 1048576 // os.sysconf("SC_PAGE_SIZE")
        ticks = 0

        def process(pid):
            return usage.Process(parents[pid], 30, ticks, (1 if pid < 13 else 2) * pages)

        def advance(_):
            nonlocal ticks
            # A writer can commit between the two samples.
            with queue.transaction():
                ticks = os.sysconf("SC_CLK_TCK")

        with patch.object(usage, "_service", return_value=(10, members)), \
                patch.object(usage, "_process", side_effect=process), \
                patch.object(usage.time, "sleep", side_effect=advance), \
                patch.object(usage.time, "monotonic", side_effect=[1, 3]):
            result = usage.service_usage(self.root)
        self.assertEqual(result, {"bridge": {"cpu_percent": 150.0, "rss_mib": 3.0},
                                  "jobs": {"cpu_percent": 150.0, "rss_mib": 6.0}})
        self.assertEqual(queue.get("fixture", ident)["state"], "RUNNING")

    def test_local_usage_never_attributes_a_reused_pid_or_an_orphan(self):
        from project_os_bridge import usage
        first = usage.Process(1, 3, 1, 10)
        second = usage.Process(10, 4, 10, 10)
        with self.assertRaises(ValueError):
            usage._groups({10: first, 11: second}, 10, {11: 3})
        with self.assertRaises(KeyError):
            usage._groups({10: first, 11: usage.Process(17, 5, 6, 7)}, 10, {})
        self.assertIsNone(usage._usage({(11, 3): first}, {(11, 4): second}, 1)["cpu_percent"])
        self.assertEqual(usage._usage({}, {}, 1), {"cpu_percent": 0.0, "rss_mib": 0.0})
        with patch.object(usage, "_service", side_effect=PermissionError("private path")):
            self.assertIsNone(usage.service_usage(self.root))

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
                b"BRIDGE_RECOVERY attempt=1\n"
                b"BRIDGE_EXIT phase=running code=1\n"
                b"BRIDGE_WORKER_FAILURE phase=dispatch kind=sqlite_busy\n"
                b"BRIDGE_WORKER_FAILURE phase=dispatch kind=private\n"
                b"TUNNEL_EXIT code=1; bridge retained\nprivate unexpected text\n"
                b"BRIDGE_EXIT phase=startup code=2\n"
                b"BRIDGE_STARTUP_FAILURE stage=tls\n"
                b"BRIDGE_WORKER_FAILURE phase=readiness kind=io\n"))
            result = supervisor_observations()
            self.assertEqual(result["counts"], {"tunnel_exit": 1, "bridge_startup_stage": 1,
                                                "worker_failure": 2, "bridge_exit": 2, "bridge_recovery": 1})
            self.assertEqual(result["last_worker_failure"], {"phase": "dispatch", "kind": "sqlite_busy"})
            self.assertEqual(result["last_event"], "bridge_recovery")
            self.assertEqual(result["last_startup_stage"], "tls")
            self.assertEqual(result["last_bridge_exit"], {"phase": "running", "code": 1})
            self.assertEqual(result["last_tunnel_exit_code"], 1)
            self.assertNotIn("private", json.dumps(result))
            argv = run.call_args.args[0]
            self.assertIn("--reverse", argv)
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
        from project_os_bridge.security import Audit
        from project_os_bridge.workos_auth import AuthOutcome
        audit = Audit(self.state)
        audit.record(401, outcome=AuthOutcome.TOKEN_EXPIRED)
        self.assertEqual(self.diagnostics.audit(), {"audit": "observed",
                                                   "http_status_counts": {"403": 1, "401": 1}})
        self.assertEqual(set(json.loads(path.read_text().splitlines()[-1])),
                         {"at", "event", "status", "auth_outcome"})
        self.assertNotIn("TOKEN_EXPIRED", json.dumps(self.diagnostics.audit()))
        for extra in ({"secret": "private"}, {"auth_outcome": "private"}, {"auth_outcome": []}):
            path.write_text(json.dumps({"at": "private-time", "event": "mcp_http", "status": 403, **extra}) + "\n")
            self.assertEqual(self.diagnostics.collect("audit")["status"], "unavailable")

    def test_runtime_lists_optional_cloud_tools_without_requiring_them(self):
        with patch("project_os_bridge.diagnostics.shutil.which",
                   side_effect=lambda name: "/fixture/bin/aws" if name == "aws" else None):
            result = self.diagnostics.collect("runtime")
        self.assertEqual(result["status"], "observed")
        tools = result["data"]["native_tools_available"]
        self.assertTrue(tools["aws"])
        for name in ("wrangler", "netlify", "firebase", "sentry", "oci", "gcloud"):
            self.assertIs(tools[name], False)

    def test_failure_and_invalid_section_do_not_leak(self):
        with patch.object(self.diagnostics, "service", side_effect=PermissionError("/private/path")):
            result = self.diagnostics.collect("service")
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("private", json.dumps(result))
        with self.assertRaises(ValueError):
            self.diagnostics.collect("../../etc/shadow")

    def test_shared_inventory_checks_distribution_and_restored_receipt_before_import(self):
        from project_os_bridge.maintenance import Maintenance, ORIGIN, receipt

        repo = Path(__file__).resolve().parents[2]
        home = self.root / "home"
        home.mkdir(mode=0o700)
        kit = home / ".local/share/luchtar"
        kit.mkdir(mode=0o700, parents=True)
        shutil.copytree(repo / "tools", kit / "tools", ignore=shutil.ignore_patterns("__pycache__"))
        (kit / "previous-file").write_text("previous tracked bytes")
        source = kit / "local-bridge/src/project_os_bridge"
        source.mkdir(parents=True)
        policy = source / "distribution.py"
        shutil.copy2(repo / "local-bridge/src/project_os_bridge/distribution.py", policy)
        (source / "core.py").write_text("PRODUCTION_STATE_SCHEMA = 1\n")
        coordinator = kit / "local-bridge/scripts/upgrade.py"
        coordinator.parent.mkdir()
        shutil.copy2(repo / "local-bridge/scripts/upgrade.py", coordinator)
        (kit / ".gitignore").write_text(".venv/\n.venv-install.*/\n")
        def git(*args):
            return subprocess.check_output(["/usr/bin/git", "-C", str(kit), *args], text=True).strip()

        def commit(message):
            git("add", ".")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
            return git("rev-parse", "HEAD")

        git("init", "-qb", "main")
        (kit / ".git").chmod(0o700)
        git("remote", "add", "origin", ORIGIN)
        older = commit("previous")
        (kit / "readiness.txt").write_text("integrated")
        (kit / "previous-file").unlink()
        with (kit / ".gitignore").open("a") as stream:
            stream.write("previous-file\n")
        # Shipped installer code can change without changing the entry point.
        with policy.open("a") as stream:
            stream.write("\n# revised installer\n")
        git("add", "-u")
        head = commit("integrated")
        git("update-ref", "refs/project-os/installed-v1", head)
        git("update-ref", "refs/project-os/integrated-main-v1", head)
        ui = kit / ".venv"
        ui.mkdir(mode=0o700)
        marker = ui / ".project-os-v3"
        marker.touch(mode=0o600)
        marker.write_text("project-os-v3 isolated environment\n")
        runtime = kit / "local-bridge/.venv"
        runtime.mkdir(mode=0o700)
        config = runtime / "pyvenv.cfg"
        config.write_bytes(b"synthetic venv configuration")
        config.chmod(0o600)
        (runtime / "bin").mkdir(mode=0o700)
        interpreter = runtime / "bin/python"
        interpreter.symlink_to("/usr/bin/python3")
        source_receipt = {"sha": older, "wheel_sha256": "c" * 64}
        receipt_file = runtime / ".project-os-bridge-install.json"
        receipt_file.touch(mode=0o600)
        receipt_file.write_text(json.dumps(source_receipt))
        tx_dir = runtime.parent / (".venv-install.archive-" + head)
        tx = tx_dir / "transaction.json"
        with patch.object(Path, "home", return_value=home), patch.object(sys, "prefix", str(runtime)):
            maintenance = Maintenance(self.root, kit)
            with self.assertRaises(PermissionError):
                maintenance.bound_checkout(receipt(runtime))
            tx_dir.mkdir(mode=0o700)
            tx.touch(mode=0o600)
            from runpy import run_path
            identity = run_path(str(coordinator))["identity"](runtime)
            tx.write_text(json.dumps({"format": 1, "phase": "restored", "root": str(self.root),
                "path": str(runtime), "sha": head, "prior": {"reviewed": source_receipt, "identity": identity}}))
            for name in ("aws-database", "aws-deployment", "deploy-to-vercel"):
                guide = home / ".agents/skills" / name / "SKILL.md"
                guide.parent.mkdir(parents=True)
                guide.write_text(f"---\nname: {name}\ndescription: Example\n---\nPrivate instructions for {name}\n")
            with patch.object(sys, "dont_write_bytecode", False):
                data = self.diagnostics.collect("integrations")
            self.assertFalse(list((kit / "tools").rglob("*.pyc")))
            self.assertEqual(data["status"], "observed")
            self.assertIn("Infisical", data["data"]["integrations"])
            self.assertIn("android", data["data"]["toolchains"])
            self.assertEqual(data["data"]["skills"],
                             {"status": "available", "names": ["aws-database", "aws-deployment", "deploy-to-vercel"]})
            self.assertNotIn("Private instructions", json.dumps(data))
            for name in ("aws-deployment", "aws-database"):
                self.assertEqual(self.diagnostics.skill_context(name)["content"],
                                 (home / ".agents/skills" / name / "SKILL.md").read_text())
            self.assertEqual(self.diagnostics.skill_context("deploy-to-vercel"),
                             {"name": "deploy-to-vercel", "untrusted_content": True, "content": guide.read_text()})
            with self.assertRaises(ValueError):
                self.diagnostics.skill_context("../aws-deployment")
            recipe = "recipe-email-drive-link"
            for name in (recipe, "gws-drive", "gws-gmail", "gws-shared"):
                path = home / ".agents/skills" / name / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text(f"---\nname: {name}\ndescription: Example\n---\nOnly {name}\n")
            bundle = self.diagnostics.skill_context(recipe)
            self.assertEqual([item["name"] for item in bundle["dependencies"]],
                             ["gws-shared", "gws-drive", "gws-gmail"])
            self.assertNotIn("aws-deployment", json.dumps(bundle))
            path.unlink()
            with self.assertRaisesRegex(ValueError, "SKILL_DEPENDENCY_UNAVAILABLE"):
                self.diagnostics.skill_context(recipe)
            policy = guide.parent / "agents/openai.yaml"
            policy.parent.mkdir()
            policy.write_text("policy:\n  allow_implicit_invocation: false\n")
            with self.assertRaises(ValueError):
                self.diagnostics.skill_context("deploy-to-vercel")
            self.assertEqual(self.diagnostics.skill_context("deploy-to-vercel", explicit=True)["name"],
                             "deploy-to-vercel")
            self.assertNotIn(str(home), json.dumps(data))
            interpreter.unlink()
            interpreter.symlink_to("/usr/bin/true")
            self.assertEqual(self.diagnostics.collect("integrations")["status"], "unavailable")
            interpreter.unlink()
            interpreter.symlink_to("/usr/bin/python3")
            # Simulate the exact early-build failure: the wheel is restored,
            # but the previous refs were never advanced by the coordinator.
            git("update-ref", "refs/project-os/installed-v1", older)
            git("update-ref", "refs/project-os/integrated-main-v1", older)
            record = {"request": {"target_sha": head}, "previous": source_receipt}
            launcher = home / ".local/bin/luchtar"
            launcher.parent.mkdir(parents=True)
            launcher.parent.chmod(0o755)
            launcher.touch(mode=0o700)
            launcher.write_bytes((kit / "tools/launcher.py").read_bytes())
            original = (launcher.stat().st_ino, launcher.stat().st_mtime_ns, launcher.read_bytes())
            collision = kit / "previous-file"
            collision.write_text("ignored local bytes")
            with self.assertRaises(RuntimeError):
                maintenance.reconcile_restored_distribution(record, head, "main", older)
            self.assertEqual(collision.read_text(), "ignored local bytes")
            self.assertEqual(git("rev-parse", "HEAD"), head)
            collision.unlink()
            self.assertEqual(maintenance.reconcile_restored_distribution(record, head, "main", older), older)
            self.assertEqual(maintenance.reconcile_restored_distribution(record, older, "main", older), older)
            self.assertEqual((launcher.stat().st_ino, launcher.stat().st_mtime_ns, launcher.read_bytes()),
                             original)
            maintenance.verify_launcher(older)
            launcher.parent.chmod(0o775)
            with self.assertRaises(PermissionError):
                maintenance.verify_launcher(older)
            launcher.parent.chmod(0o755)
            launcher.write_text("#!/bin/sh\nexit 0\n")
            with self.assertRaises(RuntimeError):
                maintenance.verify_launcher(older)
            self.assertEqual(maintenance.bound_checkout(source_receipt), (older, "main"))
            git("merge", "--ff-only", head)
            git("update-ref", "refs/project-os/installed-v1", head)
            git("update-ref", "refs/project-os/integrated-main-v1", head)
            config.write_bytes(b"changed runtime")
            self.assertEqual(self.diagnostics.collect("integrations")["status"], "unavailable")
            # A descendant can carry the same state schema and still be unbound.
            sentinel = self.root / "source-loaded"
            (kit / "tools/provider_setup.py").write_text(
                f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n")
            commit("unapproved local code")
            data = self.diagnostics.collect("integrations")
            self.assertEqual(data["status"], "unavailable")
            with self.assertRaises((PermissionError, ValueError)):
                self.diagnostics.skill_context("aws-deployment")
            self.assertFalse(sentinel.exists())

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

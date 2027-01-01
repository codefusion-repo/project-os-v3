"""Disposable maintenance contract tests. No real systemd or network calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
import errno
import fcntl
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, current_thread, main_thread
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from mcp.server.mcpserver.exceptions import ToolError
from project_os_bridge import admin, authenticated, lifecycle, worker
from project_os_bridge.core import JOBS_SCHEMA, Jobs
from project_os_bridge.lifecycle import UNIT
from project_os_bridge import maintenance as m
from project_os_bridge.service_setup import render_unit

OLD = "1" * 40
NEW = "2" * 40
WHEEL = "3" * 64
PREVIOUS = {"sha": OLD, "wheel_sha256": "4" * 64}
TARGET = {"sha": NEW, "wheel_sha256": WHEEL}


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fixture = self.home = Path(tmp.name).resolve()
        self.root = fixture / "instance"
        self.kit = fixture / "kit"
        # Keep real Git markers inside the fixture visible and exclude host ancestry.
        host_markers = {parent / ".git" for parent in fixture.parents}
        lexists = os.path.lexists
        self.enterContext(patch.object(os.path, "lexists", side_effect=lambda path:
            path not in host_markers and lexists(path)))
        self.service = m.Maintenance(self.root, self.kit)
        self.bound = self.enterContext(patch.object(m.Maintenance, "bound_checkout",
                                                    lambda service, _installed: service.checkout()))
        self.launcher_check = self.enterContext(patch.object(m.Maintenance, "verify_launcher"))
        self.ui_prepare = self.enterContext(patch.object(m.Maintenance, "prepare_ui"))
        for path in (self.root, self.service.state, self.root / "service", self.kit,
                     self.kit / "local-bridge", self.service.venv):
            path.mkdir(mode=0o700)
        m.save(self.service.venv / m.RECEIPT, PREVIOUS)
        for name in (m.FLAG, m.FLAGS[0]):
            (self.service.state / name).touch(mode=0o600)
        self.enterContext(patch("runpy.run_path", return_value={"require_production_revision": Mock(), "BACKUP": ".venv-install.rollback"}))
        self.enterContext(patch.object(m, "native_session_stamp", return_value=("fixture",)))
        self.enterContext(patch.object(m, "native_account", return_value=(123, "fixture")))
        self.authorize = Mock()
        self.launch = self.enterContext(patch.object(self.service, "launch"))
        self.unit_state = {"Id": m.UNIT, "LoadState": "not-found", "FragmentPath": "",
                           "DropInPaths": "", "NeedDaemonReload": "no", "ActiveState": "inactive",
                           "UnitFileState": "", "Job": ""}
        self.systemctl = self.enterContext(patch.object(lifecycle, "systemctl", side_effect=self.show_unit))

    def show_unit(self, *args, timeout):
        self.assertEqual(args, ("show", "--all", *("--property=" + key for key in lifecycle.PROPERTIES), m.UNIT))
        self.assertEqual(timeout, 5)
        with (self.service.store / "lock").open() as lock, self.assertRaises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return SimpleNamespace(returncode=int(self.unit_state["LoadState"] == "not-found"),
                               stdout="\n".join(f"{key}={value}" for key, value in self.unit_state.items()))

    def submit(self, key="request-1", **kw):
        args = dict(action="update", expected=OLD, target=NEW, wheel=WHEEL,
                    run_id=123, key=key, authorize=self.authorize)
        return self.service.submit(**{**args, **kw})

    def admin_command(self, *args, service=None, fails=False):
        output = io.StringIO()
        with (patch.object(sys, "argv", ["admin", "--root", str(self.root), *args]),
              patch.object(admin, "Maintenance", return_value=service or self.service),
              redirect_stdout(output)):
            if fails:
                with self.assertRaises(SystemExit) as error, patch.object(sys, "stderr", io.StringIO()) as stderr:
                    admin.main()
                self.assertEqual(error.exception.code, 1)
                self.assertEqual(output.getvalue(), "")
                if args[0] == "update-reconcile":
                    self.assertIn("MAINTENANCE_RECONCILIATION_UNCONFIRMED", stderr.getvalue())
                return None
            admin.main()
        return json.loads(output.getvalue())

    def test_admin_recovers_exact_stopped_install_and_replays_confirmation(self):
        managed = self.home / ".local/share/luchtar"
        managed.parent.mkdir(parents=True)
        self.kit = self.kit.rename(managed)
        service = self.service = m.Maintenance(self.root, self.kit)
        (self.kit / ".git").mkdir(mode=0o700)
        with patch.object(service, "launch"):
            ident = self.submit()["id"]
        with service.locked():
            record = service.current()
            service.transition(record, "RUNNING", "installing", flags=[m.FLAGS[0]])
        checkout = Mock(side_effect=[(NEW, "main"), (OLD, "main"), (OLD, "main")])
        backend = Mock()
        ref = "refs/project-os/installed-v1"

        def git(_kit, op, *args):
            if op == "show-ref":
                self.assertEqual(args[-1], ref)
                return OLD
            if op == "merge-base":
                self.assertEqual(args, ("--is-ancestor", OLD, NEW))
                return ""
            self.assertEqual(op, "rev-list")
            return NEW + "\n" + OLD if args[-1] == NEW else OLD

        with (patch.object(Path, "home", return_value=self.home),
              patch.object(service, "checkout", checkout),
              patch.object(service, "coordinator", backend),
              patch.object(service, "reconcile_restored_distribution", return_value=OLD),
              patch.object(service, "lifecycle") as lifecycle_status,
              patch.object(m, "git", side_effect=git)):
            self.admin_command("update-recover", ident, fails=True)  # Access still present.
            m.revoke_browser(self.root)
            self.admin_command("update-recover", "c" * 64, fails=True)
            backend.assert_not_called()
            result = self.admin_command("update-recover", ident)
            self.assertEqual(self.admin_command("update-recover", ident), result)
        backend.assert_called_once_with(NEW, "recover", "--maintenance-request", ident)
        lifecycle_status.assert_called_once_with("status", active_states=("inactive",))
        self.assertEqual((result["id"], result["state"], result["archived"]),
                         (ident, "LOCAL_RECOVERY_REQUIRED", True))
        self.assertEqual(result["recovery"], {"state": "LOCAL_READY", "diagnostic": None})
        self.assertFalse(service.active.exists())
        self.assertFalse((service.state / m.FLAGS[0]).exists())

    def authorized_verifier(self, service):
        resource = "https://api.openai.com/v1/mcp/tunnel_fixture"
        m.save(service.state / m.TUNNEL_CONTROLS, {resource: {"enabled": True, "browser": True, "name": ""}})
        return SimpleNamespace(operator="fixture", subject="fixture", client_id="fixture-client", state_dir=service.state,
                               enabled=service.enabled, issuer="https://issuer.example", resource=resource)

    def assert_mcp_admission(self, service, *, ready, state, request_state=None):
        verifier = self.authorized_verifier(service)
        server = authenticated.build_server(verifier, Jobs(service.state), maintenance=service)
        token = SimpleNamespace(subject=verifier.subject, client_id=verifier.client_id,
                                resource=verifier.resource, claims={"iss": verifier.issuer},
                                scopes=[authenticated.SCOPE], expires_at=time.time() + 60)

        def tool(name, **args):
            result = asyncio.run(server.call_tool(name, args))
            return json.loads(result.content[0].text)

        with (patch.object(authenticated, "get_access_token", return_value=token),
              patch.object(authenticated, "installed_receipt", return_value=PREVIOUS)):
            health = tool("health")
            self.assertEqual(health["execution_ready"], ready)
            self.assertEqual(health["maintenance_state"], state)
            if request_state is not None:
                self.assertEqual(tool("maintenance_status", request_key="request-1")["state"], request_state)
            args = {"command": ["true"], "cwd": str(self.kit), "request_key": "test-admission"}
            if ready:
                self.assertEqual(tool("submit_terminal_job", **args)["state"], "QUEUED")
            else:
                with self.assertRaisesRegex(ToolError, "MAINTENANCE_BUSY_OR_UNCONFIRMED"):
                    tool("submit_terminal_job", **args)

    @contextmanager
    def fail_save(self, target, point, *, match=lambda data: True):
        save, sync_dir = m.save, m.sync_dir
        error = OSError(errno.EIO, "fixture save failure")
        failed = []

        def fail_sync(path):
            if point == "after_dir_sync":
                sync_dir(path)
            raise error

        def write(path, data):
            if path != target or failed or not match(data):
                return save(path, data)
            failed.append(data)
            if point == "file_sync":
                fault = patch.object(os, "fsync", side_effect=error)
            elif point == "replace":
                fault = patch.object(os, "replace", side_effect=error)
            else:
                fault = patch.object(m, "sync_dir", side_effect=fail_sync)
            with fault:
                save(path, data)

        with patch.object(m, "save", side_effect=write):
            yield failed
        self.assertEqual(len(failed), 1)

    @contextmanager
    def fail_diagnostic_read(self, target, *, after):
        read_json = m.read_json
        reads = []

        def read(path, *args, **kwargs):
            if path == target:
                reads.append(path)
                if len(reads) > after:
                    raise OSError(errno.EIO, "fixture diagnostic read failure")
            return read_json(path, *args, **kwargs)

        with patch.object(m, "read_json", side_effect=read):
            yield reads

    def test_admission_replay_conflict_and_revocation(self):
        self.assertEqual(self.service.status("unknown"), {"state": "NOT_FOUND"})
        self.assertEqual(self.admin_command("update-status"), {"state": "NOT_FOUND"})
        self.assertFalse(self.service.store.exists())
        first = self.submit()
        self.assertEqual(first["state"], "ACCEPTED")
        self.assertEqual(first, self.submit())
        self.assertEqual(first, self.service.status("request-1"))
        self.launch.assert_called_once_with(self.service.current())
        for kw in ({"key": "other"}, {"target": "5" * 40},
                   {"wheel": "../secret"}, {"run_id": True}, {"key": "../private"}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.submit(**kw)
        self.assertEqual(self.service.status("unknown"), {"state": "NOT_FOUND"})
        self.assertNotIn("request-1", json.dumps(first))
        self.assertNotIn(str(self.root), json.dumps(first))
        (self.service.state / m.FLAG).unlink()
        with self.assertRaises(PermissionError):
            self.submit()
        self.launch.assert_called_once()

    def test_update_preview_never_submits_or_accepts_wrong_ci(self):
        evidence = approval_evidence()
        responses = [{"object": {"sha": NEW}}, *evidence]
        with patch.object(m, "api", side_effect=responses) as transport:
            info = self.service.update_info()
            self.assertEqual(info, {"state": "available", "expected_sha": OLD,
                                    "target_sha": NEW, "wheel_sha256": WHEEL, "ci_run_id": 123,
                                    "after": "none", "request_id":
                                        m.request_id(m.tui_update_key(OLD, NEW, WHEEL, 123, "none"))})
            self.assertEqual(transport.call_count, 4)
        self.launch.assert_not_called()
        evidence[0]["workflow_runs"][0]["conclusion"] = "failure"
        with patch.object(m, "api", side_effect=responses[:2]), self.assertRaises(m.DiagnosticFailure) as error:
            self.service.update_info()
        self.assertEqual(error.exception.diagnostic["step"], "github_run")
        self.launch.assert_not_called()

    def test_tui_reconciles_consent_and_allows_explicit_retry_after_block_and_rollback(self):
        def attempt(after):
            key = m.tui_update_key(OLD, NEW, WHEEL, 123, after)
            return self.submit(key, tui_after=after)

        first = attempt("none")
        self.assertEqual(attempt("none"), first)
        self.assertEqual(first["state"], "ACCEPTED")
        self.assertEqual(self.launch.call_count, 1)
        with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
            attempt(first["id"])
        self.service.transition(self.service.current(), "BLOCKED", "preflight")
        self.assertEqual(attempt("none")["state"], "BLOCKED")
        # A crash after archiving can leave only the predecessor in history.
        self.service.archive_active(self.service.current())
        self.assertIsNone(self.service.current())
        self.assertEqual(self.service.tui_predecessor(None)["request"]["id"], first["id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(attempt, first["id"]) for _ in range(2)]
            second, duplicate = (future.result(timeout=5) for future in attempts)
        self.assertEqual(duplicate, second)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(self.launch.call_count, 2)
        self.service.transition(self.service.current(), "SUCCEEDED", "complete")
        m.save(self.service.venv / m.RECEIPT, TARGET)
        rollback = self.submit("fixture-rollback", action="rollback", expected=NEW, target=OLD,
                               wheel=PREVIOUS["wheel_sha256"], run_id=None)
        self.service.transition(self.service.current(), "SUCCEEDED", "complete")
        m.save(self.service.venv / m.RECEIPT, PREVIOUS)
        self.assertEqual(attempt(first["id"])["id"], second["id"])
        with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
            attempt(second["id"])
        reapplied = attempt(rollback["id"])
        self.assertEqual(reapplied["state"], "ACCEPTED")
        self.assertEqual(attempt(rollback["id"]), reapplied)
        self.assertEqual(self.launch.call_count, 4)
        self.assertEqual(self.service.lookup(first["id"])["state"], "BLOCKED")

    def test_revocation_at_dispatch_and_ambiguous_launch(self):
        self.authorize.side_effect = [None, PermissionError("DENIED")]
        with self.assertRaises(PermissionError):
            self.submit()
        self.assertEqual(self.service.status("request-1")["state"], "BLOCKED")
        self.launch.assert_not_called()
        self.authorize.side_effect = None
        self.launch.side_effect = subprocess.TimeoutExpired("systemd", 10)
        self.assertEqual(self.submit("next")["state"], "ACCEPTED")
        self.assertEqual(self.submit("next")["state"], "ACCEPTED")
        self.launch.assert_called_once()
        self.assertEqual(self.service.status("request-1")["state"], "BLOCKED")

    def test_terminal_request_retains_slot_until_unit_exits_after_notification(self):
        first = self.submit()
        ident = first["id"]
        available = self.unit_state.copy()
        self.unit_state.update(LoadState="loaded", ActiveState="active", UnitFileState="transient",
                               FragmentPath="/run/user/1000/systemd/transient/" + m.UNIT)

        def complete(_):
            with self.service.locked():
                self.service.transition(self.service.current(), "SUCCEEDED", "complete")

        def notify(_state, record):
            self.assertEqual(record["state"], "SUCCEEDED")
            original = self.service.active.read_bytes()
            for active in ("active", "inactive"):
                self.unit_state["ActiveState"] = active  # inactive but still registered
                with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
                    self.submit("next", tui_after=ident)
                next_key = m.tui_update_key(OLD, NEW, WHEEL, 123, ident)
                with patch("project_os_bridge.workos_auth.load_config"):
                    self.assertEqual(self.admin_command("update-apply", OLD, NEW, WHEEL, "123", ident),
                                     {"state": "BUSY", "id": m.request_id(next_key)})
                self.assertEqual(self.service.active.read_bytes(), original)
                self.assertFalse((self.service.store / (ident + ".json")).exists())
                self.assertEqual(self.service.status("next"), {"state": "NOT_FOUND"})
                self.assertEqual(self.submit()["state"], "SUCCEEDED")
            self.launch.assert_called_once()
            return record

        # The production path swallows notification exceptions. Run the
        # assertions from a mock whose invocation and result can be observed.
        observed = []
        self.service.notification_sender = lambda *args: observed.append(notify(*args))
        with patch.object(self.service, "run_request", side_effect=complete):
            self.service.run(ident)
        self.assertEqual(len(observed), 1)
        self.unit_state = available
        second = self.submit("next", tui_after=ident)
        self.assertEqual(second["state"], "ACCEPTED")
        self.assertEqual(self.service.lookup(ident), observed[0])
        self.assertEqual(self.submit("next"), second)
        self.assertEqual(self.launch.call_count, 2)

    def test_unconfirmed_unit_status_does_not_admit_a_request(self):
        self.systemctl.side_effect = subprocess.TimeoutExpired("systemctl", 5)
        with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
            self.submit()
        with patch("project_os_bridge.workos_auth.load_config"):
            self.admin_command("update-apply", OLD, NEW, WHEEL, "123", "none", fails=True)
        self.assertIsNone(self.service.current())
        self.launch.assert_not_called()

    def test_dispatch_reply_distinguishes_confirmed_rejection_from_uncertainty(self):
        self.launch.side_effect = lambda record: m.Maintenance.launch(self.service, record)
        rejection = self.dispatch_client(1, (
            f"Failed to start transient service unit: Unit {m.UNIT} "
            "was already loaded or has a fragment file.\n").encode())
        lost_reply = self.dispatch_client(1, b"Failed to request invocation ID for unit\n")
        with patch.object(m.subprocess, "Popen", side_effect=[rejection, lost_reply]) as command:
            rejected = self.submit()
            self.assertEqual(rejected["state"], "BLOCKED")
            self.assertEqual(rejected["diagnostic"], {"step": "accepted", "code": "COMMAND_FAILED", "exit_code": 1})
            self.assertEqual(self.submit(), rejected)
            next_request = self.submit("next", tui_after=rejected["id"])
            self.assertEqual(next_request["state"], "ACCEPTED")
            self.assertEqual(next_request["diagnostic"], rejected["diagnostic"])
            self.assertEqual(self.submit("next"), next_request)
            self.assertEqual(self.service.status("request-1"), rejected)
            self.assertTrue((self.service.store / (rejected["id"] + ".json")).is_file())
            with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
                self.submit("third")
            self.assertEqual(command.call_count, 2)

    @staticmethod
    def dispatch_client(returncode=0, stderr=b""):
        client = Mock(returncode=returncode)
        client.__enter__ = Mock(return_value=client)
        client.__exit__ = Mock(return_value=False)
        client.communicate.return_value = (None, stderr)
        return client

    def test_dispatch_exec_errors_are_durable_but_post_exec_io_is_uncertain(self):
        self.launch.side_effect = lambda record: m.Maintenance.launch(self.service, record)
        popen = subprocess.Popen
        executable = self.kit / "synthetic-systemd-run"
        executable.write_text("not an executable format")
        for key, mode, error, code in (("eacces", 0o600, errno.EACCES, "PERMISSION_DENIED"),
                                       ("enoexec", 0o700, errno.ENOEXEC, "COMMAND_UNAVAILABLE"),
                                       ("etxtbsy", 0o700, errno.ETXTBSY, "COMMAND_UNAVAILABLE")):
            with self.subTest(key=key):
                if error == errno.ETXTBSY:
                    executable.write_bytes(Path("/usr/bin/true").read_bytes())
                executable.chmod(mode)

                def native_popen(args, **kwargs):
                    with self.assertRaises(OSError) as raised:
                        popen((str(executable), *args[1:]), **kwargs)
                    self.assertEqual(raised.exception.errno, error)
                    raise raised.exception

                with (executable.open("r+b") if error == errno.ETXTBSY else nullcontext(),
                      patch.object(m.subprocess, "Popen", side_effect=native_popen) as dispatch):
                    result = self.submit(key)
                    self.assertEqual(result["state"], "BLOCKED")
                    self.assertEqual(result["diagnostic"], {"step": "accepted", "code": code, "exit_code": None})
                    self.assertEqual(m.Maintenance(self.root, self.kit).status(key), result)
                    self.assertEqual(self.submit(key), result)
                    dispatch.assert_called_once()
        client = self.dispatch_client()
        client.communicate.side_effect = PermissionError(errno.EACCES, "fixture communication failure")
        with patch.object(m.subprocess, "Popen", return_value=client) as dispatch:
            uncertain = self.submit("post-exec")
            self.assertEqual(uncertain["state"], "ACCEPTED")
            self.assertEqual(self.submit("post-exec"), uncertain)
            dispatch.assert_called_once()

    def test_client_timeout_can_be_followed_by_the_same_runner(self):
        self.launch.side_effect = lambda record: m.Maintenance.launch(self.service, record)
        client = self.dispatch_client()
        client.communicate.side_effect = subprocess.TimeoutExpired("fixture systemd-run", 10)
        with patch.object(m.subprocess, "Popen", return_value=client) as dispatch:
            accepted = self.submit()
            self.assertEqual(accepted["state"], "ACCEPTED")
            self.assertEqual(accepted["diagnostic"]["code"], "COMMAND_TIMEOUT")
            self.assertEqual(self.submit(), accepted)
            dispatch.assert_called_once()
            client.kill.assert_called_once()

        def preflight(record):
            self.assertEqual(self.service.current(), record)
            self.assertEqual(record["state"], "RUNNING")
            raise PermissionError("Synthetic denied preflight")

        with patch.object(self.service, "preflight", side_effect=preflight):
            self.assertFalse(self.service.run(accepted["id"]))
        self.assertEqual(self.submit()["state"], "BLOCKED")
        self.launch.assert_called_once()

    def test_interruption_after_persisting_and_before_launch_is_never_replayed(self):
        save = m.save

        def interrupt_after_save(path, data):
            save(path, data)
            if path == self.service.active and data["state"] == "ACCEPTED":
                raise KeyboardInterrupt

        with patch.object(m, "save", side_effect=interrupt_after_save), self.assertRaises(KeyboardInterrupt):
            self.submit()
        accepted = self.service.status("request-1")
        self.assertEqual(accepted["state"], "ACCEPTED")
        fresh = m.Maintenance(self.root, self.kit)
        with (patch.object(m, "command", side_effect=m.CommandFailure("COMMAND_UNAVAILABLE")),
              patch.object(fresh, "launch") as launch):
            self.admin_command("update-reconcile", accepted["id"], service=fresh, fails=True)
            self.assertEqual(fresh.submit("update", OLD, NEW, WHEEL, 123, "request-1",
                                          authorize=self.authorize), accepted)
            launch.assert_not_called()
        self.launch.assert_not_called()

    def test_acceptance_sync_failure_never_launches(self):
        sync_dir = m.sync_dir

        def fail_after_acceptance_replace(path):
            if path == self.service.store and self.service.active.exists():
                raise OSError(errno.EIO, "fixture acceptance sync failure")
            sync_dir(path)

        with patch.object(m, "sync_dir", side_effect=fail_after_acceptance_replace):
            with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
                self.submit()
        self.assertEqual(self.submit()["state"], "ACCEPTED")
        self.assert_mcp_admission(self.service, ready=False, state="ACCEPTED", request_state="ACCEPTED")
        self.launch.assert_not_called()

    def test_failure_before_outcome_replace_keeps_acceptance_without_new_evidence(self):
        self.launch.side_effect = m.DispatchRejected("COMMAND_UNAVAILABLE")
        fsync, replace = os.fsync, os.replace

        def fail_file_sync(fd):
            if self.launch.called:
                raise OSError(errno.EIO, "fixture outcome file sync failure")
            fsync(fd)

        def fail_outcome_replace(src, dst):
            if dst == self.service.outcome:
                raise OSError(errno.EIO, "fixture outcome replace failure")
            replace(src, dst)

        with (patch.object(os, "fsync", side_effect=fail_file_sync),
              self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED")):
            self.submit()
        accepted = self.service.current()
        self.assertFalse(self.service.outcome.exists())
        ident = accepted["request"]["id"]
        with (patch.object(self.service, "dispatch_failed", return_value=True),
              patch.object(os, "replace", side_effect=fail_outcome_replace)):
            self.admin_command("update-reconcile", ident, fails=True)
        self.assertFalse(self.service.outcome.exists())
        self.assertEqual(self.service.current(), accepted)
        self.assertNotIn("diagnostic", self.submit())
        self.assert_mcp_admission(self.service, ready=False, state="ACCEPTED", request_state="ACCEPTED")
        with patch.object(m, "command", return_value=b""):
            self.admin_command("update-reconcile", ident, fails=True)
        self.launch.assert_called_once()

    def test_outcome_sync_and_retry_fail_closed_during_concurrent_admission(self):
        self.launch.side_effect = m.DispatchRejected("COMMAND_UNAVAILABLE")
        fresh = m.Maintenance(self.root, self.kit)
        sync_dir, locked = m.sync_dir, fresh.locked
        attempting_admission = Event()
        ident = m.request_id("request-1")
        future = None

        def observe_lock(**kwargs):
            attempting_admission.set()
            return locked(**kwargs)

        def fail_after_staging(path):
            nonlocal future
            if path == fresh.store and fresh.outcome.exists():
                self.assertEqual(fresh.current()["state"], "ACCEPTED")
                self.assertEqual([row["state"] for row in m.maintenance_records(fresh.store)], ["ACCEPTED"])
                if future is None:
                    future = readers.submit(self.assert_mcp_admission, fresh, ready=False, state="ACCEPTED")
                    self.assertTrue(attempting_admission.wait(5))
                    self.assertFalse(future.done())
                raise OSError(errno.EIO, "fixture staged outcome directory sync failure")
            sync_dir(path)

        with ThreadPoolExecutor(max_workers=1) as readers, patch.object(fresh, "locked", side_effect=observe_lock):
            with patch.object(m, "sync_dir", side_effect=fail_after_staging):
                with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
                    self.submit()
                future.result(timeout=5)
                self.admin_command("update-reconcile", ident, service=fresh, fails=True)
            self.assert_mcp_admission(fresh, ready=False, state="ACCEPTED", request_state="ACCEPTED")
        self.assertEqual(self.submit()["state"], "ACCEPTED")
        with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
            self.submit("next")
        with patch.object(m, "command") as native:
            result = self.admin_command("update-reconcile", ident, service=fresh)
            native.assert_not_called()
        self.assertEqual(result["diagnostic"], {"step": "accepted", "code": "COMMAND_UNAVAILABLE", "exit_code": None})
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(self.submit(), fresh.status("request-1"))
        self.assertFalse(fresh.outcome.exists())
        self.assert_mcp_admission(fresh, ready=True, state="BLOCKED", request_state="BLOCKED")
        self.launch.assert_called_once()

    def test_outcome_diagnostic_sync_failure_keeps_prior_state_and_exact_evidence(self):
        self.launch.side_effect = m.DispatchRejected("COMMAND_UNAVAILABLE")
        sync_dir = m.sync_dir
        ident = m.request_id("request-1")
        diagnostic = self.service.store / (ident + ".diagnostic.json")

        def fail_diagnostic_sync(path):
            if path == self.service.store and diagnostic.exists():
                raise OSError(errno.EIO, "fixture diagnostic sync failure")
            sync_dir(path)

        with patch.object(m, "sync_dir", side_effect=fail_diagnostic_sync):
            with self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED"):
                self.submit()
            self.admin_command("update-reconcile", ident, fails=True)
        fresh = m.Maintenance(self.root, self.kit)
        staged = m.read_json(fresh.outcome)
        self.assertEqual(fresh.current(), staged["before"])
        self.assertEqual(m.read_json(diagnostic)["updated_at"], staged["record"]["updated_at"])
        self.assertNotIn("diagnostic", fresh.status("request-1"))
        self.assert_mcp_admission(fresh, ready=False, state="ACCEPTED", request_state="ACCEPTED")
        with patch.object(m, "command") as native:
            result = fresh.reconcile_local(ident)
            native.assert_not_called()
        self.assertEqual(result["updated_at"], staged["record"]["updated_at"])
        self.assertEqual(result["diagnostic"], staged["diagnostic"])
        self.launch.assert_called_once()

    def test_projection_sync_failure_has_already_confirmed_outcome(self):
        self.launch.side_effect = m.DispatchRejected("COMMAND_UNAVAILABLE")
        sync_dir = m.sync_dir
        confirmed = []

        def fail_projection_sync(path):
            if path == self.service.store and self.service.outcome.exists():
                if self.service.current()["state"] == "BLOCKED":
                    raise OSError(errno.EIO, "fixture active projection sync failure")
                sync_dir(path)
                confirmed.append(m.read_json(self.service.outcome))
            else:
                sync_dir(path)

        with (patch.object(m, "sync_dir", side_effect=fail_projection_sync),
              self.assertRaisesRegex(ValueError, "MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED")):
            self.submit()
        fresh = m.Maintenance(self.root, self.kit)
        staged = m.read_json(fresh.outcome)
        self.assertIn(staged, confirmed)
        self.assertEqual(fresh.current(), staged["record"])
        self.assertEqual(fresh.status("request-1")["diagnostic"], staged["diagnostic"])
        self.assert_mcp_admission(fresh, ready=True, state="BLOCKED", request_state="BLOCKED")
        # Simulate loss of the unsynced projection while retaining the synced outcome.
        m.save(fresh.active, staged["before"])
        ident = staged["record"]["request"]["id"]
        replace = os.replace

        def fail_projection_replace(src, dst):
            if dst == fresh.active:
                raise OSError(errno.EIO, "fixture active projection replace failure")
            replace(src, dst)

        with patch.object(os, "replace", side_effect=fail_projection_replace):
            self.admin_command("update-reconcile", ident, service=fresh, fails=True)
        self.assertEqual(m.read_json(fresh.outcome), staged)
        self.assert_mcp_admission(fresh, ready=False, state="ACCEPTED", request_state="ACCEPTED")
        self.assertEqual(fresh.reconcile_local(ident)["state"], "BLOCKED")
        # The retired preparation may reappear after a restart. Confirm a
        # matching active terminal, and ignore it once a different ID is active.
        m.save(fresh.outcome, staged)
        self.unit_state["LoadState"] = "loaded"
        self.admin_command("update-reconcile", ident, service=fresh, fails=True)
        self.unit_state["LoadState"] = "not-found"
        with patch.object(m, "save", side_effect=AssertionError("Projection was already visible")):
            self.assertEqual(fresh.reconcile_local(ident)["state"], "BLOCKED")
        self.assertFalse(fresh.outcome.exists())
        self.launch.assert_called_once()
        self.launch.side_effect = None
        next_id = self.submit("next")["id"]
        m.save(fresh.outcome, staged)
        self.assertTrue(fresh.reconcile_local(ident)["archived"])
        self.assertNotIn("outcome_pending", self.admin_command("update-status", service=fresh))
        with patch.object(fresh, "preflight", side_effect=RuntimeError("fixture preflight")) as preflight:
            self.assertFalse(fresh.run(next_id))
        preflight.assert_called_once()
        self.assertEqual(fresh.current()["request"]["id"], next_id)
        self.assertEqual(fresh.current()["state"], "BLOCKED")
        self.assertFalse(fresh.outcome.exists())
        self.assertEqual(self.launch.call_count, 2)

    def test_reconciliation_requires_exact_native_failure_and_never_replays(self):
        self.launch.side_effect = lambda record: m.Maintenance.launch(self.service, record)
        with patch.object(m.subprocess, "Popen", return_value=self.dispatch_client()) as client:
            accepted = self.submit()
        ident, record = accepted["id"], self.service.current()
        description = self.service.dispatch_description(record)
        self.assertIn("--description=" + description, client.call_args.args[0])
        uid = os.getuid()
        entry = {"_UID": str(uid), "_EXE": "/usr/lib/systemd/systemd",
                 "_SYSTEMD_UNIT": f"user@{uid}.service", "_SYSTEMD_USER_UNIT": "init.scope",
                 "USER_UNIT": m.UNIT, "_BOOT_ID": "1" * 32, "USER_INVOCATION_ID": "2" * 32}
        failed = {**entry, "MESSAGE_ID": m.UNIT_FAILURE_RESULT, "UNIT_RESULT": "exit-code"}
        stale = self.service.dispatch_description({**record, "updated_at": "previous-generation"})
        during_start = {**entry, "MESSAGE_ID": m.UNIT_START_FAILED, "MESSAGE": f"Failed to start {description}.",
                        "JOB_TYPE": "start", "JOB_RESULT": "failed"}
        after_exec = {**entry, "MESSAGE_ID": m.UNIT_STARTED, "MESSAGE": f"Started {description}.",
                      "JOB_TYPE": "start", "JOB_RESULT": "done"}
        missing_invocation = {name: value for name, value in during_start.items() if name != "USER_INVOCATION_ID"}
        system_invocation = {**missing_invocation, "INVOCATION_ID": entry["USER_INVOCATION_ID"]}
        ambiguous_invocation = {**during_start, "USER_INVOCATION_ID": ["2" * 32, "3" * 32]}
        original = self.service.active.read_bytes()
        self.assert_mcp_admission(self.service, ready=False, state="ACCEPTED")
        with patch.object(m, "command") as journal:
            for events in ([], [failed], [during_start], [after_exec],
                           [failed, {**during_start, "MESSAGE": f"Failed to start {stale}."}],
                           [failed, system_invocation], [failed, missing_invocation],
                           [failed, ambiguous_invocation], [failed, during_start, ambiguous_invocation],
                           [{**failed, "USER_INVOCATION_ID": None}, during_start],
                           [failed, {**during_start, "USER_INVOCATION_ID": "3" * 32}],
                           [failed, {**during_start, "_BOOT_ID": "3" * 32}],
                           [failed, {**during_start, "_EXE": "/fixture/fake"}],
                           [failed, during_start, {**after_exec, "USER_INVOCATION_ID": "3" * 32}]):
                with self.subTest(events=len(events)):
                    journal.return_value = b"\n".join(json.dumps(event).encode() for event in events)
                    self.admin_command("update-reconcile", ident, fails=True)
                    self.assertEqual(self.service.active.read_bytes(), original)
                    self.assertEqual(self.submit(), accepted)
                    with self.assertRaises(ValueError):
                        self.submit("new", tui_after=ident)
            self.unit_state.update(LoadState="loaded", ActiveState="inactive")
            journal.reset_mock()
            self.admin_command("update-reconcile", ident, fails=True)
            journal.assert_not_called()
            self.unit_state["LoadState"] = "not-found"
            journal.return_value = b"\n".join(json.dumps(event).encode() for event in (during_start, failed))
            self.assertTrue(self.service.dispatch_failed(record))
            journal.return_value = b"\n".join(json.dumps(event).encode() for event in (after_exec, failed))
            resolved = self.admin_command("update-reconcile", ident)
            self.assertEqual(journal.call_args.args[0], "/usr/bin/journalctl")
            self.assertIn("USER_UNIT=" + m.UNIT, journal.call_args.args)
            fields = next(arg for arg in journal.call_args.args if arg.startswith("--output-fields="))
            self.assertIn("USER_INVOCATION_ID", fields.split("=", 1)[1].split(","))
            self.assertNotIn("INVOCATION_ID", fields.split("=", 1)[1].split(","))
            self.assertEqual(journal.call_args.kwargs["timeout"], 5)
            journal.reset_mock()
            self.assertEqual(self.admin_command("update-reconcile", ident), resolved)
            journal.assert_not_called()
        self.assertEqual(resolved["state"], "BLOCKED")
        self.assertEqual(resolved["diagnostic"], {"step": "accepted", "code": "COMMAND_FAILED", "exit_code": None})
        self.assertEqual(self.submit(), self.service.status("request-1"))
        self.launch.assert_called_once()
        self.assert_mcp_admission(self.service, ready=True, state="BLOCKED")
        with patch.object(m.subprocess, "Popen", return_value=self.dispatch_client()):
            new = self.submit("new", tui_after=ident)
        self.assertNotEqual(new["id"], ident)
        self.assertEqual(self.service.lookup(ident)["state"], "BLOCKED")

    @contextmanager
    def reconnect_fixture(self, *, active="active", linked=True):
        service = self.service
        life = self.root / "service/lifecycle.lock"
        with (patch.object(admin, "installed_receipt", return_value=PREVIOUS),
              patch.object(service, "checkout", return_value=(OLD, "main")),
              patch.object(admin, "prepared_unit", return_value=life),
              patch.object(admin, "snapshot", return_value={"active": active, "linked": linked, "pending_job": False}),
              patch.object(admin, "exclusive_lifecycle", side_effect=lambda: lifecycle.exclusive_lock(life)),
              patch.object(admin, "operate") as operate):
            yield operate, life

    def test_reconnect_defers_queued_running_and_unconfirmed_cleanup(self):
        jobs = Jobs(self.service.state)
        clone = self.kit.parent / "ordinary-clone"
        clone.mkdir()
        subprocess.run(["git", "init", "-q", str(clone)], check=True)
        with self.service.locked():
            first = jobs.submit("fixture", ["/usr/bin/git", "rev-parse", "--show-toplevel"],
                                str(clone), "run-ordinary-clone", None, None)
        worker.run_pending(jobs, enabled=self.service.enabled)
        evidence = jobs.evidence("fixture", first["job_id"], "stdout", 0, 8192)
        self.assertEqual(evidence["exit_code"], 0)
        self.assertEqual(evidence["log"]["text"].strip(), str(clone))
        with self.service.locked():
            queued = jobs.submit("fixture", ["pwd"], str(clone), "ordinary-clone", None, None)
        marker = self.service.state / m.FLAGS[0]
        with self.reconnect_fixture() as (operate, _):
            for state, cleanup in (("QUEUED", "not_started"), ("RUNNING", "not_started"),
                                   ("INTERRUPTED", "unconfirmed")):
                with sqlite3.connect(self.service.state / "jobs.sqlite3") as conn:
                    conn.execute("UPDATE jobs SET state=?, cleanup=? WHERE id=?", (state, cleanup, queued["job_id"]))
                with self.subTest(state=state):
                    stamp = marker.stat().st_ctime_ns
                    self.assertEqual(admin.reconnect(self.root, self.service, OLD),
                                     {"state": "deferred", "reason": "jobs_or_cleanup_unconfirmed"})
                    self.assertEqual(marker.stat().st_ctime_ns, stamp)
                    self.assertTrue(self.service.enabled())
            operate.assert_not_called()

    def test_reconnect_closes_actual_mcp_admission_before_releasing_maintenance_lock(self):
        service = self.service
        jobs = Jobs(service.state)
        verifier = self.authorized_verifier(service)
        server = authenticated.build_server(verifier, jobs, maintenance=service)
        token = SimpleNamespace(subject=verifier.subject, client_id=verifier.client_id,
                                resource=verifier.resource, claims={"iss": verifier.issuer},
                                scopes=[authenticated.SCOPE], expires_at=time.time() + 60)
        args = {"command": ["pwd"], "cwd": str(self.kit), "request_key": "late-admission"}
        native = []
        locked = service.locked
        pending, release = Event(), Event()

        @contextmanager
        def lock(*, read_only=False):
            if current_thread() is not main_thread():
                pending.set()
                if not release.wait(5):
                    raise TimeoutError("Fixture did not release admission")
            with locked(read_only=read_only):
                yield

        with (self.reconnect_fixture() as (operate, life), ThreadPoolExecutor(max_workers=1) as pool,
              patch.object(service, "locked", side_effect=lock),
              patch.object(authenticated, "get_access_token", return_value=token)):
            admission = pool.submit(lambda: asyncio.run(server.call_tool("submit_terminal_job", args)))
            self.assertTrue(pending.wait(5))

            def check(unit, action):
                native.append(action)
                self.assertEqual(unit, life)
                self.assertFalse(service.enabled())
                with self.assertRaises(BlockingIOError), lifecycle.exclusive_lock(life):
                    self.fail("Lifecycle lock released during reconnect")
                if action == "stop":
                    with service.locked():
                        service.idle_jobs()
                    release.set()
                    with self.assertRaises(ToolError):
                        admission.result(timeout=5)
                    return {"active": "inactive", "pending_job": False}

            operate.side_effect = check
            try:
                self.assertEqual(admin.reconnect(self.root, service, OLD), {"state": "reconnected"})
            finally:
                release.set()
        self.assertEqual(native, ["stop", "link", "start"])
        self.assertTrue(service.enabled())
        service.idle_jobs()

    def test_reconnect_stop_failure_and_explicit_withdrawal_prevent_start(self):
        Jobs(self.service.state)
        marker = self.service.state / m.FLAGS[0]
        for withdraw in (False, True):
            with self.subTest(withdraw=withdraw), self.reconnect_fixture() as (operate, _):
                marker.write_bytes(b"")

                def stop(_unit, action):
                    self.assertEqual(action, "stop")
                    if withdraw:
                        m.revoke_browser(self.root)
                        return {"active": "inactive", "pending_job": False}
                    raise RuntimeError("unconfirmed stop")

                operate.side_effect = stop
                with self.assertRaises((OSError, RuntimeError)):
                    admin.reconnect(self.root, self.service, OLD)
                self.assertEqual([entry.args[1] for entry in operate.call_args_list], ["stop"])
                self.assertFalse(self.service.enabled())

    def test_reconnect_does_not_create_a_missing_job_database(self):
        m.revoke_browser(self.root)
        with self.reconnect_fixture(active="inactive", linked=False) as (operate, _):
            self.assertEqual(admin.reconnect(self.root, self.service, OLD),
                             {"state": "deferred", "reason": "jobs_or_cleanup_unconfirmed"})
            operate.assert_not_called()
        self.assertFalse(self.service.enabled())
        self.assertFalse((self.service.state / "jobs.sqlite3").exists())

    def test_orphan_cleanup_requires_the_existing_queue(self):
        from project_os_bridge import workos_auth

        state = self.service.state
        verifier = SimpleNamespace(state_dir=state, subject="fixture")
        artifacts = state / "artifacts"
        artifacts.mkdir(mode=0o700)
        blob = artifacts / ("a" * 64)
        blob.touch(mode=0o600)
        blob.write_bytes(b"preserved fixture artifact")
        with (patch.object(workos_auth, "load_config", return_value=verifier),
              patch.object(sys.stdin, "isatty", return_value=True),
              patch("builtins.input", return_value="yes")):
            self.admin_command("remove-orphan-artifacts", fails=True)
            self.assertEqual(blob.read_bytes(), b"preserved fixture artifact")
            self.assertFalse((state / "jobs.sqlite3").exists())
            self.assertFalse((state / "logs").exists())
            Jobs(state)
            self.assertEqual(self.admin_command("remove-orphan-artifacts"), {"observed": True})
        self.assertFalse(blob.exists())
        Jobs(state, read_only=True).verify_schema()

    def test_reconnect_fence_requires_confirmed_explicit_withdrawal(self):
        Jobs(self.service.state)
        marker = self.service.state / m.FLAGS[0]
        marker.write_bytes(admin.RECONNECT_FENCE)
        with self.reconnect_fixture(active="inactive") as (operate, _):
            self.assertEqual(admin.reconnect(self.root, self.service, OLD),
                             {"state": "deferred", "reason": "reconnect_fenced"})
            operate.assert_not_called()
            operate.return_value = {"active": "deactivating", "pending_job": True}
            self.assertEqual(admin.reconnect(self.root, self.service, OLD, recover_fence=True),
                             {"state": "deferred", "reason": "service_transition"})
            self.assertEqual(marker.read_bytes(), admin.RECONNECT_FENCE)
            operate.return_value = {"active": "inactive", "pending_job": False}
            self.assertEqual(admin.reconnect(self.root, self.service, OLD, recover_fence=True),
                             {"state": "fence_withdrawn"})
            self.assertEqual([call.args[1] for call in operate.call_args_list], ["stop", "stop"])
        self.assertFalse(marker.exists())

    def test_linked_missing_database_stays_blocked(self):
        with self.reconnect_fixture(active="inactive") as (operate, _):
            self.assertEqual(admin.reconnect(self.root, self.service, OLD),
                             {"state": "deferred", "reason": "jobs_or_cleanup_unconfirmed"})
            self.assertFalse((self.service.state / "jobs.sqlite3").exists())
            operate.assert_not_called()

    def test_linked_nocase_queue_is_rejected_before_start_or_admission(self):
        service = self.service
        (service.state / "logs").mkdir(mode=0o700)
        db = service.state / "jobs.sqlite3"
        db.touch(mode=0o600)
        with sqlite3.connect(db) as conn:
            conn.executescript(JOBS_SCHEMA.replace("request_key TEXT", "request_key TEXT COLLATE NOCASE"))
            conn.execute("""INSERT INTO jobs (id, principal, request_key, input_digest, cwd, mode,
                            stdin_bytes, state, created_at) VALUES
                            ('fixture','operator','historical','digest',?,'argv',0,'SUCCEEDED','fixture')""",
                         (str(self.kit),))
        before = db.read_bytes()
        marker = service.state / m.FLAGS[0]
        grant = marker.stat().st_ino, marker.read_bytes()
        with self.reconnect_fixture(active="inactive") as (operate, _):
            self.assertEqual(admin.reconnect(self.root, service, OLD),
                             {"state": "deferred", "reason": "jobs_or_cleanup_unconfirmed"})
            operate.assert_not_called()
            ident = self.submit()["id"]
            with (patch.object(service, "lifecycle"), patch.object(m, "approved_main") as approved,
                  self.assertRaises(m.DiagnosticFailure) as error):
                service.preflight(service.lookup(ident))
            self.assertEqual(error.exception.diagnostic["step"], "idle_jobs")
            approved.assert_not_called()
        for key, create in (("Case", True), ("case", False)):
            with self.assertRaisesRegex(ValueError, "Incompatible jobs indexes"):
                Jobs(service.state, create=create).submit("operator", ["false"], str(self.kit), key)
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual((marker.stat().st_ino, marker.read_bytes()), grant)

    def test_linked_queue_rejects_extra_unique_index_but_allows_nonunique_auxiliary(self):
        service = self.service
        jobs = Jobs(service.state)
        with jobs.transaction() as conn:
            conn.execute("CREATE INDEX jobs_auxiliary ON jobs(principal, request_key COLLATE NOCASE)")
        Jobs(service.state).submit("operator", ["true"], str(self.kit), "Historical")
        with jobs.transaction() as conn:
            conn.execute("CREATE UNIQUE INDEX jobs_incompatible ON jobs(principal, request_key COLLATE NOCASE)")
        before = jobs.db.read_bytes()
        marker = service.state / m.FLAGS[0]
        grant = marker.stat().st_ino, marker.read_bytes()
        with self.reconnect_fixture(active="inactive") as (operate, _):
            self.assertEqual(admin.reconnect(self.root, service, OLD),
                             {"state": "deferred", "reason": "jobs_or_cleanup_unconfirmed"})
            operate.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Incompatible jobs indexes"):
            Jobs(service.state).submit("operator", ["true"], str(self.kit), "historical")
        self.assertEqual(jobs.db.read_bytes(), before)
        self.assertEqual((marker.stat().st_ino, marker.read_bytes()), grant)

    def test_first_service_prepares_jobs_before_publishing_unit(self):
        from project_os_bridge import service_setup

        root = self.kit.parent / "new-instance"
        root.mkdir(mode=0o700)
        state = root / "state"
        state.mkdir(mode=0o700)
        service = root / "service"
        lock = root / "lifecycle.lock"

        def tls_stub(_target):
            self.assertFalse(service.exists())
            Jobs(state, read_only=True)
            with self.assertRaises(BlockingIOError), lifecycle.exclusive_lock(lock):
                self.fail("Jobs schema initialized outside lifecycle lock")

        with (patch.object(lifecycle, "exclusive_lifecycle", side_effect=lambda: lifecycle.exclusive_lock(lock)),
              patch.object(service_setup, "load_config", return_value=SimpleNamespace(resource="https://fixture/tunnel")),
              patch.object(service_setup, "generate_tls", side_effect=tls_stub),
              patch.object(sys, "prefix", str(root / "fixture-venv"))):
            self.assertEqual(service_setup.prepare_service(root, Path("/usr/bin/true"), "synthetic-runtime-key"), service)
        self.assertTrue((service / UNIT).is_file())
        Jobs(state, read_only=True)

    def test_local_revoke_and_stop_precede_accepted_or_recovery_state(self):
        self.launch.side_effect = subprocess.TimeoutExpired("systemd", 10)
        self.assertEqual(self.submit()["state"], "ACCEPTED")
        jobs = Jobs(self.service.state)
        marker = self.service.state / m.FLAGS[0]
        unit = self.root / "service" / UNIT
        unit.write_text(render_unit(self.root, self.service.python))
        unit.chmod(0o600)
        self.assertFalse(self.service.python.exists())
        (self.service.venv / m.RECEIPT).unlink()
        native_actions = []
        active, pending = "activating", "42"

        def systemctl(argv, **_kwargs):
            nonlocal active, pending
            self.assertEqual(argv[:3], ["/usr/bin/systemctl", "--user", "--no-pager"])
            self.assertEqual(argv[-1], UNIT)
            if argv[3] == "show":
                fields = dict(Id=UNIT, LoadState="loaded", FragmentPath=str(unit), DropInPaths="",
                              NeedDaemonReload="yes", ActiveState=active, UnitFileState="linked", Job=pending)
                return SimpleNamespace(returncode=0, stdout="\n".join(f"{k}={v}" for k, v in fields.items()))
            native_actions.append(argv[3:])
            self.assertEqual(argv[3:], ["stop", "--job-mode=replace", UNIT])
            self.assertFalse(marker.exists())
            with (self.service.store / "lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if active == "active":
                return SimpleNamespace(returncode=1, stdout="")
            active, pending = "inactive", ""
            return SimpleNamespace(returncode=0, stdout="")

        @contextmanager
        def lifecycle_lock(*, wait):
            self.assertTrue(wait)
            self.assertFalse(marker.exists())
            # Model a local connect admitted just before withdrawal acquired
            # the lifecycle lock. Its marker must not outlive the stop.
            marker.touch(mode=0o600)
            yield

        def local(*args, fails=False):
            output = io.StringIO()
            with (patch.object(sys, "argv", ["admin", "--root", str(self.root), *args]),
                  redirect_stdout(output), patch.object(admin, "exclusive_lifecycle", lifecycle_lock),
                  patch("project_os_bridge.lifecycle.subprocess.run", side_effect=systemctl),
                  patch("project_os_bridge.workos_auth.load_config", side_effect=AssertionError("OAuth must be optional"))):
                if fails:
                    with self.assertRaises(SystemExit) as failed, patch.object(sys, "stderr", io.StringIO()):
                        admin.main()
                    self.assertEqual(failed.exception.code, 1)
                else:
                    admin.main()
            return json.loads(output.getvalue())

        accepted = self.service.active.read_bytes()
        queued = jobs.submit("fixture", ["false"], str(self.kit), "accepted")
        self.assertTrue(local("disconnect")["browser_revoked"])
        self.assertFalse(marker.exists())
        self.assertEqual(self.service.active.read_bytes(), accepted)
        self.assertEqual(jobs.get("fixture", queued["job_id"])["state"], "CANCELLED")
        self.assertEqual(native_actions, [])

        self.service.transition(self.service.current(), "LOCAL_RECOVERY_REQUIRED", "restoring")
        record = self.service.active.read_bytes()
        m.save(self.service.venv / m.RECEIPT, {"invalid": True})
        marker.touch(mode=0o600)
        marker.write_text("maintenance:" + m.request_id("request-1") + "\n")
        queued = jobs.submit("fixture", ["false"], str(self.kit), "recovery")
        before = local("--local-only", "status")
        self.assertEqual(before["maintenance_state"], "LOCAL_RECOVERY_REQUIRED")
        self.assertTrue(before["service"]["pending_job"])
        result = local("service", "stop")
        self.assertTrue(result["browser_revoked"])
        self.assertEqual(result["service"]["active"], "inactive")
        self.assertEqual(local("--local-only", "status")["service"], result["service"])
        self.assertFalse(marker.exists())
        self.assertEqual(self.service.active.read_bytes(), record)
        self.assertEqual(jobs.get("fixture", queued["job_id"])["state"], "CANCELLED")
        self.assertEqual(len(native_actions), 1)

        active = "active"
        result = local("service", "stop", fails=True)
        self.assertTrue(result["browser_revoked"])
        self.assertIsNone(result["service"])
        self.assertFalse(marker.exists())
        self.assertEqual(local("--local-only", "status")["service"]["active"], "active")
        self.assertEqual(self.service.active.read_bytes(), record)
        self.assertEqual(len(native_actions), 2)

    def test_wrong_approved_digest_blocks_before_quiescence(self):
        # Real preflight and run state machine; only external dependencies are
        # doubled. A syntactically valid but different digest must not cause
        # service, checkout, fence, rollback, or opt-in changes.
        result = self.submit(wheel="5" * 64)
        m.save(self.root / "service/runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture"})
        markers = {name: (self.service.state / name).read_bytes()
                   for name in (m.FLAG, m.FLAGS[0])}
        evidence = approval_evidence()
        with patch.object(self.service, "lifecycle") as lifecycle, \
                patch.object(self.service, "idle_jobs"), \
                patch.object(self.service, "checkout", return_value=(OLD, "main")), \
                patch.object(self.service, "coordinator") as coordinator, \
                patch.object(m, "git") as git, \
                patch.object(m, "api", side_effect=evidence):
            self.assertFalse(self.service.run(result["id"]))
        lifecycle.assert_called_once_with("status")
        coordinator.assert_not_called()
        git.assert_not_called()
        self.assertEqual(self.service.status("request-1")["state"], "BLOCKED")
        self.assertEqual(self.service.status("request-1")["stage"], "preflight")
        self.assertEqual(self.service.status("request-1")["diagnostic"]["step"], "wheel_evidence")
        self.assertEqual(m.receipt(self.service.venv), PREVIOUS)
        for name, before in markers.items():
            self.assertEqual((self.service.state / name).read_bytes(), before)
        self.assertFalse((self.service.venv.parent / ".venv-install.rollback").exists())
        self.assertFalse((self.service.venv.parent / ".venv-install.guard").exists())

    def test_rate_limit_blocks_before_quiescence_with_durable_diagnostic(self):
        result = self.submit()
        m.save(self.root / "service/runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture"})
        with patch.object(self.service, "lifecycle") as lifecycle, \
                patch.object(self.service, "idle_jobs"), \
                patch.object(self.service, "checkout", return_value=(OLD, "main")), \
                patch.object(self.service, "coordinator") as coordinator, \
                patch.object(m, "gh_request", return_value={
                    "complete": False, "error": "GH_RATE_LIMIT", "http_status": 403}) as request:
            self.assertFalse(self.service.run(result["id"]))
        lifecycle.assert_called_once_with("status")
        request.assert_called_once()
        coordinator.assert_not_called()
        self.assertEqual(self.service.status("request-1")["diagnostic"],
                         {"step": "github_run", "code": "GITHUB_RATE_LIMIT", "exit_code": 403})
        self.assertEqual(m.receipt(self.service.venv), PREVIOUS)

    def test_update_validates_retained_slot_before_stopping(self):
        result = self.submit()
        m.save(self.root / "service/runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture"})
        backup = self.service.venv.parent / ".venv-install.rollback"
        backup.mkdir(mode=0o700)
        validate = Mock(side_effect=ValueError("changed interpreter"))
        with (patch.object(self.service, "lifecycle") as lifecycle,
              patch.object(self.service, "idle_jobs"),
              patch.object(self.service, "checkout", return_value=(OLD, "main")),
              patch.object(m, "approved_main"), patch.object(m, "git", return_value=NEW),
              patch("runpy.run_path", return_value={"require_production_revision": Mock(),
                    "BACKUP": backup.name, "validate_backup": validate})):
            self.assertFalse(self.service.run(result["id"]))
        validate.assert_called_once_with(self.service.venv, backup, self.service.python, self.root)
        lifecycle.assert_called_once_with("status")
        self.assertEqual(self.service.status("request-1")["diagnostic"]["step"], "rollback_identity")
        self.assertTrue(self.service.enabled())

    def test_rollback_checks_tunnel_compatibility_before_stopping(self):
        service = self.root / "service"
        m.save(service / "runtime.json", {"tunnel": "fixture", "tunnel_id": "tunnel_one"})
        primary = service / "runtime-key"
        primary.touch(mode=0o600)
        secondary = "https://api.openai.com/v1/mcp/tunnel_two"
        original = "https://api.openai.com/v1/mcp/tunnel_one"
        m.save(self.root / "oauth.json", {"resource": original})
        m.save(service / "tunnels.json", {secondary: "fixture"})
        m.save(self.service.venv / m.RECEIPT, TARGET)
        self.submit(action="rollback", expected=NEW, target=OLD, wheel=PREVIOUS["wheel_sha256"], run_id=None)
        tx = {"phase": "installed", "wheel": WHEEL, "prior": {"reviewed": PREVIOUS}}
        coordinator = {"BACKUP": ".venv-install.rollback", "validate_completed": Mock(return_value=tx),
                       "require_production_revision": Mock()}
        with (patch.object(self.service, "lifecycle") as lifecycle, patch.object(self.service, "idle_jobs"),
              patch.object(self.service, "checkout", return_value=(NEW, "main")),
              patch("runpy.run_path", return_value=coordinator), patch.object(m, "git", return_value="") as git):
            record = self.service.current()
            primary.write_bytes(b"fixture")
            selection = self.service.state / m.TUNNEL_CONTROLS
            rows = {url: {"enabled": True, "name": ""} for url in (original, secondary)}
            m.save(selection, rows)
            self.service.preflight(record)  # Legacy target with all clients enabled.
            rows[secondary].update(enabled=False, browser=True)
            m.save(selection, rows)
            with self.assertRaisesRegex(m.DiagnosticFailure, "PERMISSION_DENIED"):
                self.service.preflight(record)
            git.return_value = f'TUNNEL_CONTROLS = "{m.TUNNEL_CONTROLS}"'
            self.service.preflight(record)  # Target understands individual selection.
            rows[secondary].update(enabled=True, browser=False)
            m.save(selection, rows)
            with self.assertRaisesRegex(m.DiagnosticFailure, "PERMISSION_DENIED"):
                self.service.preflight(record)
            git.return_value = Path(m.__file__).read_text()
            self.service.preflight(record)  # Only this target enforces Browser grants.
            git.return_value = ""
            rows[secondary]["browser"] = True
            rows[secondary + "_removed"] = {"enabled": False, "name": ""}
            m.save(selection, rows)
            self.service.preflight(record)
            primary.write_bytes(b"")
            self.assertFalse(self.service.run(record["request"]["id"]))
            status = self.service.status("request-1")
            self.assertEqual(status["state"], "BLOCKED")
            self.assertTrue(self.service.enabled())
            self.assertEqual(status["diagnostic"]["step"], "runtime_profile")
            self.assertTrue(all(op == call("status") for op in lifecycle.call_args_list))

    def test_update_preflight_reuses_identical_ancestry_check(self):
        self.submit()
        m.save(self.root / "service/runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture"})
        for head in (OLD, "6" * 40):
            with self.subTest(head=head), patch.object(self.service, "lifecycle"), \
                    patch.object(self.service, "idle_jobs"), \
                    patch.object(self.service, "checkout", return_value=(head, "main")), \
                    patch.object(m, "approved_main"), patch.object(m, "git", return_value=NEW) as git:
                self.assertEqual(self.service.preflight(self.service.current()), (head, "main", [m.FLAGS[0]]))
                ancestors = [args[3] for args, _ in git.call_args_list if args[1] == "merge-base"]
                self.assertEqual(ancestors, [OLD] if head == OLD else [head, OLD])

    def test_unsearchable_install_guard_blocks_runner_before_fetch_or_stop(self):
        result = self.submit()
        m.save(self.root / "service/runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture"})
        guard = self.service.venv.parent / ".venv-install.guard"
        guard.mkdir(mode=0o700)
        journal = guard / "active.json"
        m.save(journal, {"fixture": "preserve"})
        before = journal.read_bytes()
        guard.chmod(0o600)
        try:
            with (patch.object(self.service, "lifecycle") as lifecycle,
                  patch.object(self.service, "idle_jobs"),
                  patch.object(self.service, "checkout", return_value=(OLD, "main")),
                  patch.object(self.service, "coordinator") as coordinator,
                  patch.object(m, "approved_main"),
                  patch.object(m, "git", side_effect=RuntimeError("unexpected Git call")) as git):
                self.assertFalse(self.service.run(result["id"]))
            git.assert_not_called()
            lifecycle.assert_not_called()
            coordinator.assert_not_called()
            status = self.service.status("request-1")
            self.assertEqual(status["state"], "BLOCKED")
            self.assertEqual(status["diagnostic"]["step"], "install_guard")
            self.assertTrue(self.service.enabled())
        finally:
            guard.chmod(0o700)
        self.assertEqual(journal.read_bytes(), before)
        self.assertEqual(m.receipt(self.service.venv), PREVIOUS)

    def test_default_deny_and_unsafe_marker(self):
        marker = self.service.state / m.FLAG
        marker.unlink()
        def unsafe_mode():
            marker.touch(mode=0o600)
            # Installer tests run under umask 077; force the negative mode.
            marker.chmod(0o644)
        for make in (lambda: marker.symlink_to(self.service.state / m.FLAGS[0]), unsafe_mode):
            make()
            self.assertFalse(self.service.enabled())
            with self.assertRaises(PermissionError):
                self.submit()
            marker.unlink()
        marker.touch(mode=0o600)
        self.assertTrue(self.service.enabled())
        self.launch.assert_not_called()

    def test_jobs_preflight_no_mutation(self):
        db = self.service.state / "jobs.sqlite3"
        db.touch(mode=0o600)
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE jobs (state TEXT, cleanup TEXT)")
            conn.execute("INSERT INTO jobs VALUES ('QUEUED', 'not_started')")
        before = db.read_bytes()
        with self.assertRaises(RuntimeError):
            self.service.idle_jobs()
        self.assertEqual(db.read_bytes(), before)
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE jobs SET state='INTERRUPTED', cleanup='unconfirmed'")
        with self.assertRaises(RuntimeError):
            self.service.idle_jobs()
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE jobs SET cleanup='confirmed'")
        self.service.idle_jobs()

    def run_fixture(self, *, rollback=False, fail=None, revoke=False, recovery=None, revoke_during=None,
                    exercise=None):
        if rollback:
            m.save(self.service.venv / m.RECEIPT, TARGET)
            result = self.submit(action="rollback", expected=NEW, target=OLD,
                                 wheel=PREVIOUS["wheel_sha256"], run_id=None)
            head = NEW
        else:
            result = self.submit()
            head = OLD
        events = []
        service = self.service
        bindings = {}
        for name in ("workspace-grants.json", "workspace-execution.json"):
            path = service.state / name
            m.save(path, {"demo": {"fixture": True}})
            bindings[path] = (path.read_bytes(), path.stat().st_ino, path.stat().st_mode)
        flags = [m.FLAGS[0]]
        stamps = {name: (service.state / name).stat().st_ino for name in flags}
        head_now = [head]
        token = ("maintenance:" + result["id"] + "\n").encode("ascii")

        def assert_suspended():
            global_flag = service.state / m.FLAGS[0]
            if global_flag.exists():
                self.assertEqual(global_flag.read_bytes(), token)
            self.assertFalse(service.enabled())

        def preflight(record):
            self.assertEqual(record, service.current())
            if revoke:
                (service.state / m.FLAG).unlink()
            return head, "main", flags

        def lifecycle(action):
            events.append(action)
            assert_suspended()
            if action in (fail, recovery):
                raise RuntimeError("fixture failure")

        def git(kit, *args):
            self.assertEqual(kit, self.kit)
            if args == ("ls-remote", "--exit-code", m.ORIGIN, "refs/heads/main"):
                return f"{NEW}\trefs/heads/main"
            self.assertEqual(args[:3], ("merge", "--ff-only", "--no-overwrite-ignore"))
            head_now[0] = NEW
            events.append("fast-forward")
            return ""

        def coordinator(revision, action, *args):
            self.assertEqual(revision, NEW)
            assert_suspended()
            events.append(action)
            self.assertEqual(args[:2], ("--maintenance-request", result["id"]))
            if revoke_during and action == revoke_during[0]:
                if revoke_during[1] == m.FLAGS[0]:
                    m.revoke_browser(self.root)
                else:
                    (service.state / revoke_during[1]).unlink()
            if action == "recover-release":
                self.assertEqual(service.current()["state"], "LOCAL_RECOVERY_REQUIRED")
                if recovery == "partial":
                    raise RuntimeError("Incomplete restore")
                if recovery == "receipt":
                    m.save(service.venv / m.RECEIPT, TARGET)
            if action == fail:
                if recovery:
                    raise m.DiagnosticFailure({"step": "installer_regressions", "code": "COMMAND_FAILED",
                                               "exit_code": 49},
                                              "restore_unconfirmed" if recovery == "unconfirmed" else "restored")
                raise RuntimeError("fixture failure")
            if action in ("upgrade", "restore"):
                m.save(service.venv / m.RECEIPT, PREVIOUS if rollback else TARGET)

        def ready():
            events.append("readiness")
            assert_suspended()
            if revoke_during and revoke_during[0] == "readiness":
                m.revoke_browser(self.root)
            if "readiness" in (fail, recovery):
                raise RuntimeError("fixture failure")

        primary = service.state / "security-audit.jsonl"
        primary.touch(mode=0o600)
        audit = b'{"at":"2026-01-01T00:00:00+00:00","event":"mcp_http","status":200,"auth_outcome":"TOKEN_ACCEPTED"}\n'
        primary.write_bytes(audit)
        with patch.object(service, "preflight", side_effect=preflight), \
                patch.object(service, "idle_jobs"), \
                patch.object(service, "checkout", side_effect=lambda: (head_now[0], "main")), \
                patch.object(service, "lifecycle", side_effect=lifecycle), \
                patch.object(service, "coordinator", side_effect=coordinator), \
                patch.object(service, "reconcile_restored_distribution", side_effect=lambda record, head, branch, prior: head), \
                patch.object(service, "readiness", side_effect=ready), \
                patch.object(m, "git", side_effect=git):
            if exercise is not None:
                return exercise(result["id"], events)
            ok = service.run(result["id"])
        # Reconstruct a fresh object to simulate the service's new process.
        fresh = m.Maintenance(self.root, self.kit)
        status = fresh.status("request-1")
        for path, expected in bindings.items():
            self.assertEqual((path.read_bytes(), path.stat().st_ino, path.stat().st_mode), expected)
        if revoke:
            self.assertFalse(ok)
            self.assertEqual(status["state"], "BLOCKED")
            self.assertEqual(events, [])
            self.assertTrue((service.state / m.FLAGS[0]).exists())
        elif fail:
            self.assertFalse(ok)
            self.assertEqual(status["state"], "LOCAL_RECOVERY_REQUIRED")
            if recovery:
                self.assertEqual(status["diagnostic"], {"step": "installer_regressions",
                                                        "code": "COMMAND_FAILED", "exit_code": 49})
                expected = ["stop", "fast-forward", "fence", "upgrade"]
                if recovery != "unconfirmed" and not (revoke_during and revoke_during[0] == "upgrade"):
                    expected += ["recover-release"]
                if recovery not in ("partial", "receipt", "unconfirmed") and (not revoke_during or
                        revoke_during[0] == "readiness"):
                    expected += ["start"]
                    if recovery != "start":
                        expected += ["readiness"]
                    if recovery in ("start", "readiness") or revoke_during:
                        expected += ["stop"]
                self.assertEqual(events, expected)
                if recovery == "ready" and not revoke_during:
                    self.assertEqual(m.receipt(service.venv), PREVIOUS)
                    self.assertTrue(service.enabled())
                    for name in flags:
                        self.assertEqual(m.private_bytes(service.state / name, 0), b"")
                        self.assertEqual((service.state / name).stat().st_ino, stamps[name])
                else:
                    self.assertFalse(service.enabled())
                    self.assertEqual(fresh.current()["state"], "LOCAL_RECOVERY_REQUIRED")
                    with self.assertRaises(PermissionError):
                        self.submit("next")
                    self.launch.assert_called_once()
                    self.assertEqual(status["recovery"]["state"], "UNCONFIRMED")
                    self.assertEqual(status["recovery"]["diagnostic"]["step"],
                                     "recovery_opt_ins" if revoke_during else {
                                         "start": "recovery_start", "readiness": "recovery_readiness",
                                         "partial": "recovery_release", "receipt": "recovery_release",
                                         "unconfirmed": "coordinator_restore"}[recovery])
                    if revoke_during:
                        self.assertFalse((service.state / revoke_during[1]).exists())
            else:
                self.assertFalse(service.enabled())
                if revoke_during:
                    self.assertFalse((service.state / m.FLAGS[0]).exists())
                    self.assertEqual(events, ["stop", "fence", "restore", "release"])
                else:
                    self.assertEqual(events[-1], fail)
            with self.assertRaises(ValueError):
                service.run(result["id"])
        else:
            self.assertTrue(ok)
            self.assertEqual(status["state"], "SUCCEEDED")
            self.assertEqual(status["readiness_basis"], "local_tls_and_anonymous_401")
            self.assertEqual(events, ["stop", "fence", "restore", "release", "start", "readiness"]
                             if rollback else ["stop", "fast-forward", "fence", "upgrade",
                                               "release", "start", "readiness"])
            self.assertEqual(m.receipt(service.venv), PREVIOUS if rollback else TARGET)
            for name in flags:
                self.assertEqual(m.private_bytes(service.state / name, 0), b"")
            self.assertEqual(primary.read_bytes(), audit)

    def test_update_order_and_persistence(self):
        self.run_fixture()

    def test_running_write_failures_stop_at_every_update_and_rollback_transition(self):
        for rollback in (False, True):
            checkout = [] if rollback else ["fast-forward"]
            fenced = ["stop", *checkout, "fence"]
            applied = ["restore"] if rollback else ["upgrade"]
            installation = "restoring" if rollback else "installing"
            stages = (
                ("accepted", "preflight", []),
                ("preflight", "quiescing", []),
                ("quiescing", "stopped", ["stop"]),
                ("stopped", "fenced", fenced),
                ("fenced", installation, fenced),
                (installation, "starting", [*fenced, *applied, "release"]),
            )
            for prior, stage, effects in stages:
                for point in ("file_sync", "replace", "dir_sync", "after_dir_sync"):
                    with self.subTest(rollback=rollback, stage=stage, point=point), ExitStack() as stack:
                        fixture = MaintenanceTests()
                        stack.callback(fixture.doCleanups)
                        fixture.setUp()
                        fixture.run_fixture(rollback=rollback, exercise=lambda ident, events:
                            fixture.check_running_write_failure(ident, events, prior, stage, effects, point))

    def check_running_write_failure(self, ident, events, prior, stage, effects, point):
        service = self.service
        guard = service.venv.parent / ".venv-install.guard/active.json"
        coordinator = service.coordinator.side_effect

        def guard_effect(revision, action, *args):
            coordinator(revision, action, *args)
            if action == "fence":
                guard.parent.mkdir(mode=0o700)
                m.save(guard, {"request": ident})
            elif action == "release":
                guard.unlink()

        installed = m.receipt(service.venv)
        with (self.fail_save(service.active, point, match=lambda data:
                             data["state"] == "RUNNING" and data["stage"] == stage) as attempted,
              patch.object(service, "coordinator", side_effect=guard_effect)):
            self.assertFalse(service.run(ident))
        self.assertEqual(events, effects)
        if stage == "preflight":
            service.preflight.assert_not_called()
        self.assertEqual(guard.exists(), "fence" in effects and "release" not in effects)
        browser = service.state / m.FLAGS[0]
        self.assertEqual(browser.read_bytes(), ("maintenance:" + ident + "\n").encode() if effects else b"")
        expected_receipt = (TARGET if installed == PREVIOUS else PREVIOUS) if "release" in effects else installed
        self.assertEqual(m.receipt(service.venv), expected_receipt)
        fresh = m.Maintenance(self.root, self.kit)
        status = fresh.status("request-1")
        record = fresh.current()
        projected = point in ("dir_sync", "after_dir_sync")
        state = "LOCAL_RECOVERY_REQUIRED" if effects else "BLOCKED"
        self.assertEqual((status["id"], status["state"], status["stage"]),
                         (ident, state, stage if projected else prior))
        self.assertEqual(record["flags"], [m.FLAGS[0]] if effects or stage == "quiescing" and projected else [])
        self.assertEqual(status["diagnostic"], {"step": stage, "code": "IO_ERROR", "exit_code": None})
        self.assertEqual(record["request"], attempted[0]["request"])
        self.assertNotIn("recovery", status)
        self.assertFalse(fresh.outcome.exists())
        self.assertEqual(fresh.enabled(), not effects)
        with patch.object(fresh, "enabled", return_value=True):  # Also probe the independent record fence.
            self.assert_mcp_admission(fresh, ready=not effects, state=state, request_state=state)
        if not effects:
            req = record["request"]
            self.assertEqual(self.submit(action=req["action"], expected=req["expected_sha"],
                                         target=req["target_sha"], wheel=req["wheel_sha256"],
                                         run_id=req["ci_run_id"]), status)
        self.launch.assert_called_once()

    def test_second_running_write_failure_keeps_fence_and_requires_exact_durable_outcome(self):
        def exercise(ident, events):
            service = self.service
            with (self.fail_save(service.active, "dir_sync", match=lambda data: data["stage"] == "quiescing"),
                  self.fail_save(service.outcome, "dir_sync"), self.assertRaises(OSError)):
                service.run(ident)
            self.assertEqual(events, [])
            prior = service.current()
            self.assertEqual((prior["state"], prior["stage"]), ("RUNNING", "quiescing"))
            staged = m.read_json(service.outcome)
            self.assertEqual(staged["before"], prior)
            self.assertEqual(staged["record"]["request"]["id"], ident)
            fresh = m.Maintenance(self.root, self.kit)
            self.assert_mcp_admission(fresh, ready=False, state="RUNNING", request_state="RUNNING")
            with patch.object(m, "sync_dir", side_effect=OSError(errno.EIO, "fixture repeated sync")):
                self.admin_command("update-reconcile", ident, service=fresh, fails=True)
            stale = {**prior, "flags": []}
            m.save(service.active, stale)
            self.admin_command("update-reconcile", ident, service=fresh, fails=True)
            self.assertEqual(fresh.current(), stale)
            self.assertEqual(m.read_json(service.outcome), staged)
            m.save(service.active, prior)
            diagnostic = fresh.store / (ident + ".diagnostic.json")
            with self.fail_diagnostic_read(diagnostic, after=1) as reads:
                result = self.admin_command("update-reconcile", ident, service=fresh)
            self.assertEqual(reads, [diagnostic])
            self.assertEqual((result["id"], result["state"]), (ident, "BLOCKED"))
            self.assertEqual(result["diagnostic"], {"step": "quiescing", "code": "IO_ERROR", "exit_code": None})
            self.assertEqual(self.admin_command("update-reconcile", ident, service=fresh), result)
            self.assertEqual(events, [])
            self.assert_mcp_admission(fresh, ready=True, state="BLOCKED", request_state="BLOCKED")
            self.launch.assert_called_once()

        self.run_fixture(exercise=exercise)

    def check_outcome_confirmation(self, point, *, coordinator=False):
        def exercise(ident, events):
            service = self.service
            sender = Mock()
            service.notification_sender = sender
            earlier_failure = (nullcontext() if coordinator else
                               self.fail_save(service.active, "dir_sync", match=lambda data:
                                              data["state"] == "RUNNING" and data["stage"] == "stopped"))
            with (earlier_failure,
                  self.fail_save(service.active, point, match=lambda data:
                                 data["state"] == "LOCAL_RECOVERY_REQUIRED"), self.assertRaises(OSError)):
                service.run(ident)
            fresh = m.Maintenance(self.root, self.kit)
            cmd = lambda *args, **kw: self.admin_command(*args, service=fresh, **kw)
            staged = m.read_json(fresh.outcome)
            visible = staged["record"] if point == "dir_sync" else staged["before"]
            self.assertEqual(fresh.current(), visible)
            expected_events = ["stop", "fast-forward", "fence", "upgrade"] if coordinator else ["stop"]
            self.assertEqual(events, expected_events)
            sender.assert_called_once_with(fresh.state, visible)
            saved = fresh.outcome.read_bytes()
            diagnostic = fresh.store / (ident + ".diagnostic.json")
            original = m.read_json(diagnostic)
            with patch.object(m, "sync_dir") as sync:
                self.assertTrue(cmd("update-status")["outcome_pending"])
                self.assertNotIn("outcome_confirmed", cmd("update-status", "--id", ident))
                sync.assert_not_called()
            self.assertEqual(fresh.outcome.read_bytes(), saved)
            self.assertEqual(fresh.current(), visible)

            self.unit_state["LoadState"] = "loaded"
            cmd("update-reconcile", ident, fails=True)
            self.unit_state["LoadState"] = "not-found"
            cmd("update-reconcile", "f" * 64, fails=True)
            m.save(fresh.outcome, {**staged, "before": {**staged["before"],
                   "request": {**visible["request"], "id": "f" * 64}}})
            cmd("update-reconcile", ident, fails=True)
            m.save(fresh.outcome, staged)
            m.save(fresh.active, {**visible, "flags": []})
            cmd("update-reconcile", ident, fails=True)
            m.save(fresh.active, visible)

            m.save(diagnostic, {**original, "diagnostic": {**original["diagnostic"], "code": "CHECK_FAILED"}})
            cmd("update-reconcile", ident, fails=True)
            self.assertEqual(m.read_json(diagnostic)["diagnostic"]["code"], "CHECK_FAILED")
            diagnostic.unlink()
            if point == "dir_sync":
                cmd("update-reconcile", ident, fails=True)
                self.assertFalse(diagnostic.exists())
                m.save(diagnostic, original)
            self.assertEqual(fresh.current(), visible)
            self.assertEqual(fresh.outcome.read_bytes(), saved)
            with self.fail_diagnostic_read(diagnostic, after=0) as reads:
                cmd("update-reconcile", ident, fails=True)
            self.assertEqual(reads, [diagnostic])
            self.assertEqual(fresh.current(), visible)
            self.assertEqual(fresh.outcome.read_bytes(), saved)
            with (patch.object(fresh, "enabled", return_value=True),
                  patch.object(fresh, "launch") as launch,
                  patch.object(fresh, "verify_local_recovery") as verify):
                self.assert_mcp_admission(fresh, ready=False, state=visible["state"], request_state=visible["state"])
                error = OSError(errno.EIO, "fixture confirmation sync failure")
                with patch.object(m, "sync_dir", side_effect=error):
                    cmd("update-reconcile", ident, fails=True)
                    cmd("update-reconcile", ident, fails=True)
                self.assertEqual(fresh.current(), visible)
                self.assertEqual(fresh.outcome.read_bytes(), saved)
                unlink = Path.unlink

                def fail_after_cleanup(path, *args, **kwargs):
                    unlink(path, *args, **kwargs)
                    if path == fresh.outcome:
                        raise error

                if point == "dir_sync" and not coordinator:
                    with (patch.object(Path, "unlink", fail_after_cleanup),
                          patch.object(m, "save", side_effect=AssertionError("Projection was already visible"))):
                        cmd("update-reconcile", ident, fails=True)
                    self.assertFalse(fresh.outcome.exists())
                with self.fail_diagnostic_read(diagnostic, after=1) as reads:
                    result = cmd("update-reconcile", ident)
                self.assertEqual(reads, [diagnostic])
                self.assertEqual((result["id"], result["state"], result["archived"]),
                                 (ident, "LOCAL_RECOVERY_REQUIRED", False))
                expected_diagnostic = ({"step": "installer_regressions", "code": "COMMAND_FAILED", "exit_code": 49}
                                       if coordinator else {"step": "stopped", "code": "IO_ERROR", "exit_code": None})
                self.assertEqual(result["diagnostic"], expected_diagnostic)
                self.assertIs(result["outcome_confirmed"], True)
                self.assertNotIn("recovery", result)
                with self.fail_diagnostic_read(diagnostic, after=0) as reads:
                    cmd("update-reconcile", ident, fails=True)
                self.assertEqual(reads, [diagnostic])
                with self.fail_diagnostic_read(diagnostic, after=1) as reads:
                    self.assertEqual(cmd("update-reconcile", ident), result)
                self.assertEqual(reads, [diagnostic])
                self.assertNotIn("outcome_pending", cmd("update-status"))
                if coordinator:
                    self.unit_state["LoadState"] = "loaded"
                    cmd("update-reconcile", ident, fails=True)
                    self.unit_state["LoadState"] = "not-found"
                    diagnostic.unlink()
                    cmd("update-reconcile", ident, fails=True)
                    m.save(diagnostic, {**original, "updated_at": staged["before"]["updated_at"]})
                    cmd("update-reconcile", ident, fails=True)
                    m.save(diagnostic, original)
                    # A restart may restore the preparation name if its unlink
                    # was lost. A failed retirement must leave the same result.
                    m.save(fresh.outcome, staged)

                    def fail_before_cleanup(path, *args, **kwargs):
                        if path == fresh.outcome:
                            raise error
                        unlink(path, *args, **kwargs)

                    with patch.object(Path, "unlink", fail_before_cleanup):
                        cmd("update-reconcile", ident, fails=True)
                        cmd("update-reconcile", ident, fails=True)
                    self.assertEqual(fresh.outcome.read_bytes(), saved)
                    with patch.object(Path, "unlink", fail_after_cleanup):
                        cmd("update-reconcile", ident, fails=True)
                    self.assertFalse(fresh.outcome.exists())
                    restarted = m.Maintenance(self.root, self.kit)
                    with patch.object(m, "sync_dir", side_effect=error):
                        self.admin_command("update-reconcile", ident, service=restarted, fails=True)
                    self.assertEqual(self.admin_command("update-reconcile", ident, service=restarted), result)
                self.assert_mcp_admission(fresh, ready=False, state=result["state"], request_state=result["state"])
                launch.assert_not_called()
                verify.assert_not_called()
            self.assertEqual(fresh.current(), staged["record"])
            self.assertEqual(m.read_json(diagnostic), original)
            self.assertFalse(fresh.outcome.exists())
            self.assertFalse(fresh.history_path(ident).exists())
            rows = admin.monitor_snapshot(fresh.state, "fixture", fresh)["jobs"]
            self.assertEqual([(row["job_id"], row["state"]) for row in rows], [(ident, result["state"])])
            self.assertEqual(m.receipt(fresh.venv), PREVIOUS)
            self.assertEqual((fresh.state / m.FLAGS[0]).read_bytes(), ("maintenance:" + ident + "\n").encode())
            self.assertEqual(events, expected_events)
            sender.assert_called_once()
            self.launch.assert_called_once()

        self.run_fixture(fail="upgrade" if coordinator else None,
                         recovery="ready" if coordinator else None, exercise=exercise)

    def test_double_eio_confirms_exact_stopped_outcome_already_visible(self):
        self.check_outcome_confirmation("dir_sync")

    def test_double_eio_confirms_stopped_outcome_from_exact_predecessor(self):
        self.check_outcome_confirmation("replace")

    def test_coordinator_outcome_confirmation_retries_visible_projection(self):
        self.check_outcome_confirmation("dir_sync", coordinator=True)

    def test_coordinator_outcome_confirmation_retries_exact_predecessor(self):
        self.check_outcome_confirmation("replace", coordinator=True)

    def test_initial_runner_failure_without_staged_outcome_keeps_acceptance_uncertain(self):
        def exercise(ident, events):
            service = self.service
            accepted = service.current()
            with (self.fail_save(service.active, "file_sync"),
                  self.fail_save(service.outcome, "replace"), self.assertRaises(OSError)):
                service.run(ident)
            self.assertEqual(service.current(), accepted)
            self.assertFalse(service.outcome.exists())
            service.preflight.assert_not_called()
            with patch.object(m, "command", return_value=b""):
                self.admin_command("update-reconcile", ident, fails=True)
            self.assertNotIn("diagnostic", self.submit())
            self.assert_mcp_admission(service, ready=False, state="ACCEPTED", request_state="ACCEPTED")
            self.assertEqual(events, [])
            self.launch.assert_called_once()

        self.run_fixture(exercise=exercise)

    def test_rollback_start_write_and_diagnostic_failure_leave_verified_restore_stopped(self):
        def exercise(ident, events):
            service = self.service
            evidence = service.store / (ident + ".diagnostic.json")
            with (self.fail_save(service.active, "after_dir_sync", match=lambda data: data["stage"] == "starting"),
                  self.fail_save(evidence, "dir_sync"), self.assertRaises(OSError)):
                service.run(ident)
            self.assertEqual(events, ["stop", "fence", "restore", "release"])
            self.assertEqual(m.receipt(service.venv), PREVIOUS)
            self.assertFalse(service.enabled())
            fresh = m.Maintenance(self.root, self.kit)
            self.assertEqual((fresh.current()["state"], fresh.current()["stage"]), ("RUNNING", "starting"))
            self.assertNotIn("diagnostic", fresh.status("request-1"))
            with patch.object(fresh, "enabled", return_value=True):
                self.assert_mcp_admission(fresh, ready=False, state="RUNNING", request_state="RUNNING")
            with patch.object(m, "command") as native:
                result = self.admin_command("update-reconcile", ident, service=fresh)
                native.assert_not_called()
            self.assertEqual((result["id"], result["state"], result["stage"]),
                             (ident, "LOCAL_RECOVERY_REQUIRED", "starting"))
            self.assertEqual(result["diagnostic"], {"step": "starting", "code": "IO_ERROR", "exit_code": None})
            self.assertNotIn("recovery", result)
            self.assertFalse(fresh.enabled())
            service.lifecycle.assert_called_once_with("stop")
            self.launch.assert_called_once()
            managed = self.home / ".local/share/luchtar"
            managed.parent.mkdir(parents=True)
            self.kit = self.kit.rename(managed)
            (self.kit / ".git").mkdir(mode=0o700)
            fresh = m.Maintenance(self.root, self.kit)
            primary = fresh.state / "security-audit.jsonl"
            audit = primary.read_bytes()
            with (patch.object(Path, "home", return_value=self.home),
                  patch.object(m, "git", return_value=NEW),
                  patch.object(fresh, "checkout", return_value=(NEW, "main")),
                  patch.object(fresh, "coordinator") as coordinator,
                  patch.object(fresh, "lifecycle") as verify_unit):
                self.admin_command("update-recover", ident, service=fresh, fails=True)
                m.revoke_browser(self.root)
                with patch.object(fresh, "archive_active", side_effect=OSError("fixture interruption")):
                    self.admin_command("update-recover", ident, service=fresh, fails=True)
                recovered = self.admin_command("update-reconcile", ident, service=fresh)
                self.assertEqual(self.admin_command("update-recover", ident, service=fresh), recovered)
            coordinator.assert_called_once_with(NEW, "recover", "--maintenance-request", ident)
            self.assertEqual(verify_unit.call_args_list, [call("status", active_states=("inactive",))] * 2)
            self.assertEqual(recovered["recovery"]["state"], "LOCAL_READY")
            self.assertEqual(recovered["diagnostic"], result["diagnostic"])
            self.assertTrue(recovered["archived"])
            self.assertFalse(fresh.enabled())
            self.assertEqual(primary.read_bytes(), audit)

        self.run_fixture(rollback=True, exercise=exercise)

    def test_runner_refuses_unexpected_visible_record_after_replace(self):
        def exercise(ident, events):
            service = self.service
            replace = os.replace
            unexpected = []

            def replace_different_record(src, dst):
                if dst == service.active:
                    record = m.read_json(Path(src))
                    if record["stage"] == "quiescing":
                        record["request"]["id"] = "f" * 64
                        Path(src).write_text(json.dumps(record))
                        replace(src, dst)
                        unexpected.append(record)
                        raise OSError(errno.EIO, "fixture unexpected record")
                replace(src, dst)

            with (patch.object(os, "replace", side_effect=replace_different_record),
                  self.assertRaises(m.TransitionUnconfirmed)):
                service.run(ident)
            self.assertEqual(service.current(), unexpected[0])
            self.assertFalse(service.outcome.exists())
            self.assertFalse((service.store / (ident + ".diagnostic.json")).exists())
            self.admin_command("update-reconcile", ident, fails=True)
            self.assert_mcp_admission(service, ready=False, state="RUNNING")
            self.assertEqual(events, [])
            self.launch.assert_called_once()

        self.run_fixture(exercise=exercise)

    def test_interrupted_success_publication_recovers_without_installation_or_failure_rewrite(self):
        sync_dir = m.sync_dir

        def interrupt_success_sync(path):
            if (path == self.service.store and self.service.outcome.exists()
                    and m.read_json(self.service.outcome)["record"]["state"] == "SUCCEEDED"):
                raise OSError(errno.EIO, "fixture runner outcome sync failure")
            sync_dir(path)

        sender = Mock()
        self.service.notification_sender = sender
        with patch.object(m, "sync_dir", side_effect=interrupt_success_sync), self.assertRaises(OSError):
            self.run_fixture()
        fresh = m.Maintenance(self.root, self.kit)
        record = fresh.current()
        self.assertEqual((record["state"], record["stage"]), ("RUNNING", "starting"))
        self.assertEqual(m.receipt(fresh.venv), TARGET)
        self.assert_mcp_admission(fresh, ready=False, state="RUNNING", request_state="RUNNING")
        self.assertEqual([row["state"] for row in m.maintenance_records(fresh.store)], ["RUNNING"])
        sender.assert_called_once_with(fresh.state, record)
        with patch.object(m, "command") as native:
            result = fresh.reconcile_local(record["request"]["id"])
            native.assert_not_called()
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assert_mcp_admission(fresh, ready=True, state="SUCCEEDED", request_state="SUCCEEDED")
        self.launch.assert_called_once()

    def test_rollback_order_and_audit_preservation(self):
        self.run_fixture(rollback=True)

    def test_rollback_does_not_start_after_local_revoke_at_release(self):
        self.run_fixture(rollback=True, fail="starting", revoke_during=("release", m.FLAGS[0]))

    def test_failure_after_fence_requires_local_recovery(self):
        self.run_fixture(fail="upgrade")

    def test_verified_recovery_archives_failure_and_admits_next_request(self):
        self.run_fixture(fail="upgrade", recovery="ready")
        self.assertIsNone(self.service.current())
        original = self.service.status("request-1")
        self.assertEqual(original["recovery"], {"state": "LOCAL_READY", "diagnostic": None})
        history = self.service.store / (original["id"] + ".json")
        archived = m.validate_record(m.read_json(history))
        self.assertEqual(archived["state"], "LOCAL_RECOVERY_REQUIRED")
        self.assertEqual(self.service.tui_predecessor(None), archived)
        self.assertEqual(self.submit(), original)
        with self.assertRaises(ValueError):
            self.submit(target="5" * 40, run_id=124)
        self.launch.assert_called_once()

        next_key = m.tui_update_key(OLD, NEW, WHEEL, 123, original["id"])
        next_request = self.submit(next_key, tui_after=original["id"])
        self.assertEqual(next_request["state"], "ACCEPTED")
        self.launch.assert_called_with(self.service.current())
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.submit(), original)
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(m.read_json(history), archived)

    def interrupted_recovery(self):
        with (patch.object(self.service, "archive_active", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            self.run_fixture(fail="upgrade", recovery="ready")
        return m.Maintenance(self.root, self.kit)

    def test_admin_reconciles_recovery_interrupted_before_archive(self):
        fresh = self.interrupted_recovery()
        active = fresh.current()
        ident = active["request"]["id"]
        history = fresh.store / (ident + ".json")
        recovery = fresh.store / (ident + ".recovery.json")
        diagnostic = fresh.store / (ident + ".diagnostic.json")
        durable, original = m.read_json(recovery), m.read_json(diagnostic)
        self.assertFalse(history.exists())
        self.assertEqual(durable["recovery"], {"state": "LOCAL_READY", "diagnostic": None})
        self.assert_mcp_admission(fresh, ready=False, state="LOCAL_RECOVERY_REQUIRED")

        def command(*args, fails=False):
            return self.admin_command(*args, service=fresh, fails=fails)

        with (patch.object(fresh, "checkout", return_value=(NEW, "main")) as checkout,
              patch.object(fresh, "readiness") as readiness, patch.object(fresh, "launch") as launch,
              patch.object(fresh, "recover_failed_update") as recover,
              patch.object(m, "api", return_value={"object": {"sha": NEW}})):
            for value in (None, {**durable, "updated_at": "2026-01-01T00:00:00+00:00"},
                          {**durable, "recovery": {"state": "UNCONFIRMED", "diagnostic": {
                              "step": "recovery_readiness", "code": "CHECK_FAILED", "exit_code": None}}}):
                with self.subTest(recovery=value):
                    if value is None:
                        recovery.unlink()
                        m.save(fresh.store / ("f" * 64 + ".recovery.json"), durable)
                    else:
                        m.save(recovery, value)
                    status = command("update-status")
                    self.assertFalse(status["archived"])
                    self.assertNotEqual(status.get("recovery", {}).get("state"), "LOCAL_READY")
                    # The failure is durable, but this evidence cannot resolve
                    # the interrupted recovery or retire its admission fence.
                    pending = command("update-reconcile", ident)
                    self.assertIs(pending["outcome_confirmed"], True)
                    self.assertEqual((pending["id"], pending["state"], pending["archived"]),
                                     (ident, "LOCAL_RECOVERY_REQUIRED", False))
                    self.assertEqual(pending["diagnostic"], original["diagnostic"])
                    self.assertNotEqual(pending.get("recovery", {}).get("state"), "LOCAL_READY")
                    self.assertEqual(fresh.current(), active)
                    self.assertFalse(history.exists())
                    self.assert_mcp_admission(fresh, ready=False, state="LOCAL_RECOVERY_REQUIRED",
                                              request_state="LOCAL_RECOVERY_REQUIRED")
            checkout.assert_not_called()
            readiness.assert_not_called()
            m.save(recovery, durable)
            diagnostic.unlink()
            command("update-reconcile", ident, fails=True)
            m.save(diagnostic, {**original, "diagnostic": {
                "step": "lifecycle", "code": "CHECK_FAILED", "exit_code": None}})
            command("update-reconcile", ident, fails=True)
            m.save(diagnostic, original)
            self.assertEqual(command("update-status")["recovery"], durable["recovery"])
            command("update-reconcile", "f" * 64, fails=True)
            with patch("project_os_bridge.workos_auth.load_config"):
                self.assertEqual(command("update-info")["state"], "busy")
                command("update-apply", OLD, NEW, WHEEL, "123", ident, fails=True)

            m.save(fresh.venv / m.RECEIPT, {**PREVIOUS, "wheel_sha256": "e" * 64})
            command("update-reconcile", ident, fails=True)
            m.save(fresh.venv / m.RECEIPT, PREVIOUS)
            checkout.return_value = (OLD, "main")
            command("update-reconcile", ident, fails=True)
            checkout.return_value = (NEW, "main")
            for pending in (fresh.venv.parent / ".venv-install.guard/active.json",
                            self.root / "service/.tls-renewal"):
                with self.subTest(guard=pending.name):
                    pending.parent.mkdir(mode=0o700, exist_ok=True)
                    pending.touch(mode=0o600)
                    command("update-reconcile", ident, fails=True)
                    pending.unlink()
            self.assertEqual(fresh.current(), active)
            readiness.assert_not_called()

            readiness.side_effect = RuntimeError("unavailable runtime")
            command("update-reconcile", ident, fails=True)
            readiness.side_effect = None
            sync_dir = m.sync_dir

            def fail_archive_sync(path):
                if path == fresh.store and history.exists():
                    raise OSError("fixture archive sync failure")
                sync_dir(path)

            with patch.object(m, "sync_dir", side_effect=fail_archive_sync):
                command("update-reconcile", ident, fails=True)
                command("update-reconcile", ident, fails=True)
            self.assertEqual(fresh.current(), active)
            self.assertEqual(m.read_json(history), active)
            self.assert_mcp_admission(fresh, ready=False, state="LOCAL_RECOVERY_REQUIRED",
                                      request_state="LOCAL_RECOVERY_REQUIRED")

            with self.fail_diagnostic_read(diagnostic, after=0) as reads:
                command("update-reconcile", ident, fails=True)
            self.assertEqual(reads, [diagnostic])
            self.assertEqual(fresh.current(), active)
            with self.fail_diagnostic_read(diagnostic, after=1) as reads:
                resolved = command("update-reconcile", ident)
            self.assertEqual(reads, [diagnostic])
            self.assertTrue(resolved["archived"])
            self.assertEqual(resolved["recovery"], durable["recovery"])
            self.assertEqual(resolved["diagnostic"], original["diagnostic"])
            self.assertEqual(m.read_json(history), active)
            self.assertIsNone(fresh.current())
            readiness.reset_mock()
            with self.fail_diagnostic_read(diagnostic, after=0) as reads:
                command("update-reconcile", ident, fails=True)
            self.assertEqual(reads, [diagnostic])
            with self.fail_diagnostic_read(diagnostic, after=1) as reads:
                self.assertEqual(command("update-reconcile", ident), resolved)
            self.assertEqual(reads, [diagnostic])
            self.assertEqual(command("update-status", "--id", ident),
                             {key: value for key, value in resolved.items() if key != "archived"})
            m.save(diagnostic, {**original, "diagnostic": {
                "step": "lifecycle", "code": "CHECK_FAILED", "exit_code": None}})
            self.assertNotIn("recovery", command("update-status", "--id", ident))
            command("update-reconcile", ident, fails=True)
            self.assertEqual(m.read_json(history), active)
            m.save(diagnostic, original)
            readiness.assert_not_called()
            launch.assert_not_called()
            recover.assert_not_called()
        self.assert_mcp_admission(fresh, ready=True, state="idle")

    def test_reconcile_terminal_only_finishes_identical_interrupted_archive(self):
        ident = self.submit(run_id=1)["id"]
        self.service.transition(self.service.current(), "BLOCKED", "preflight",
                                {"step": "preflight", "code": "IO_ERROR", "exit_code": None})
        active = self.service.current()
        fresh = m.Maintenance(self.root, self.kit)
        history = fresh.history_path(ident)
        command = lambda *args, **kw: self.admin_command(*args, service=fresh, **kw)
        opt_in = fresh.state / m.FLAGS[0]
        before = (opt_in.stat().st_ino, opt_in.read_bytes())

        self.systemctl.reset_mock()
        self.assertFalse(command("update-reconcile", ident)["archived"])
        self.assertFalse(history.exists())
        self.systemctl.assert_not_called()
        with (self.fail_save(history, "replace"), self.assertRaises(ValueError)):
            self.submit("new")
        self.assertEqual(fresh.current(), active)
        self.assertFalse(history.exists())
        with (self.fail_save(history, "dir_sync"), self.assertRaises(ValueError)):
            self.submit("new")
        self.assertEqual(m.read_json(history), active)
        self.assertTrue(command("update-status")["archive_pending"])

        self.unit_state["LoadState"] = "loaded"
        command("update-reconcile", ident, fails=True)
        self.unit_state["LoadState"] = "not-found"
        for conflict in ({**active, "flags": [m.FLAGS[0]]},
                         {**active, "request": {**active["request"], "ci_run_id": True}}):
            m.save(history, conflict)
            command("update-reconcile", ident, fails=True)
            self.assertEqual(fresh.current(), active)
            self.assertEqual(m.read_json(history), conflict)
        m.save(history, active)

        with patch.object(m, "sync_dir", side_effect=OSError(errno.EIO, "fixture history sync")):
            command("update-reconcile", ident, fails=True)
        self.assertEqual(fresh.current(), active)
        self.assertEqual(m.read_json(history), active)

        unlink = Path.unlink

        def fail_unlink(path, *args, **kw):
            if path == fresh.active:
                raise OSError(errno.EIO, "fixture active unlink")
            unlink(path, *args, **kw)

        with patch.object(Path, "unlink", fail_unlink):
            command("update-reconcile", ident, fails=True)
        self.assertEqual(fresh.current(), active)
        self.assertEqual(m.read_json(history), active)
        rows = admin.monitor_snapshot(fresh.state, "fixture", fresh)["jobs"]
        self.assertEqual([(row["job_id"], row["state"]) for row in rows], [(ident, "BLOCKED")])
        sync_dir = m.sync_dir

        def fail_unlink_sync(path):
            if path == fresh.store and not fresh.active.exists():
                raise OSError(errno.EIO, "fixture unlink sync")
            sync_dir(path)

        with patch.object(m, "sync_dir", side_effect=fail_unlink_sync):
            command("update-reconcile", ident, fails=True)
            command("update-reconcile", ident, fails=True)
        self.assertIsNone(fresh.current())
        self.assertEqual(m.read_json(history), active)
        # Simulate the lost, unsynced unlink reappearing after restart.
        m.save(fresh.active, active)
        result = command("update-reconcile", ident)
        self.assertTrue(result["archived"])
        self.assertEqual(result["diagnostic"], {"step": "preflight", "code": "IO_ERROR", "exit_code": None})
        self.assertIsNone(fresh.current())
        self.assertEqual(fresh.lookup(ident), active)
        self.systemctl.reset_mock()
        self.assertEqual(command("update-reconcile", ident), result)
        self.systemctl.assert_not_called()
        self.assertEqual((opt_in.stat().st_ino, opt_in.read_bytes()), before)
        self.assertEqual(command("update-status"), result)
        self.assert_mcp_admission(fresh, ready=True, state="idle", request_state="BLOCKED")
        self.launch.assert_called_once()

    def test_recovered_history_survives_lost_reply_and_browser_revocation(self):
        fresh = self.interrupted_recovery()
        active = fresh.current()
        ident = active["request"]["id"]
        history = fresh.store / (ident + ".json")
        browser = fresh.state / m.FLAGS[0]
        token = ("maintenance:" + ident + "\n").encode()
        with (patch.object(fresh, "checkout", return_value=(NEW, "main")),
              patch.object(m, "command") as native):
            browser.write_bytes(token)
            self.admin_command("update-reconcile", ident, service=fresh, fails=True)
            self.assertEqual(browser.read_bytes(), token)
            native.assert_not_called()
            m.revoke_browser(self.root)
            native.return_value = b"linked=True active=inactive enabled=False pending_job=False"
            sync_dir = m.sync_dir

            def interrupt_after_unlink(path):
                if path == fresh.store and not fresh.active.exists():
                    raise KeyboardInterrupt
                sync_dir(path)

            with (patch.object(m, "sync_dir", side_effect=interrupt_after_unlink),
                  self.assertRaises(KeyboardInterrupt)):
                fresh.reconcile_local(ident)
            self.assertIsNone(fresh.current())
            restarted = m.Maintenance(self.root, self.kit)
            self.assertTrue(restarted.reconcile_local(ident)["archived"])
            self.assertEqual(m.read_json(history), active)
            self.assertFalse(browser.exists())
            self.assertFalse(restarted.enabled())
            native.assert_called_once_with(str(fresh.python), "-I", "-m", "project_os_bridge.lifecycle",
                                           "--root", str(self.root), "status", timeout=160)

    def test_recovery_history_conflict_preserves_active_and_history(self):
        ident = m.request_id("request-1")
        history = self.service.store / (ident + ".json")
        save = m.save

        def conflict(path, data):
            if path.name == ident + ".recovery.json":
                save(history, {"fixture": "occupied"})
            save(path, data)

        with patch.object(m, "save", side_effect=conflict):
            self.run_fixture(fail="upgrade", recovery="ready")
        self.assertEqual(m.read_json(history), {"fixture": "occupied"})
        self.assertEqual(self.service.current()["state"], "LOCAL_RECOVERY_REQUIRED")
        with self.assertRaises(ValueError):
            self.submit("next")
        self.launch.assert_called_once()

    def test_recovery_evidence_failure_leaves_active_request(self):
        save = m.save

        def fail_recovery_write(path, data):
            if path.name.endswith(".recovery.json"):
                raise OSError("fixture write failure")
            save(path, data)

        with patch.object(m, "save", side_effect=fail_recovery_write):
            self.run_fixture(fail="upgrade", recovery="ready")
        self.assertNotIn("recovery", self.service.status("request-1"))
        self.assertEqual(self.service.current()["state"], "LOCAL_RECOVERY_REQUIRED")
        with self.assertRaises(ValueError):
            self.submit("next")
        self.launch.assert_called_once()

    def test_recovery_history_sync_failure_leaves_active_request(self):
        history = self.service.store / (m.request_id("request-1") + ".json")
        sync_dir = m.sync_dir

        def fail_archive_sync(path):
            if path == self.service.store and history.exists():
                raise OSError("fixture sync failure")
            sync_dir(path)

        with patch.object(m, "sync_dir", side_effect=fail_archive_sync):
            self.run_fixture(fail="upgrade", recovery="ready")
            with self.assertRaises(ValueError):
                self.submit("next")
        self.assertEqual(m.read_json(history), self.service.current())
        self.assertEqual(self.service.current()["state"], "LOCAL_RECOVERY_REQUIRED")
        self.launch.assert_called_once()

    def test_recovery_evidence_sync_failure_requires_verification_before_archive(self):
        ident = m.request_id("request-1")
        recovery = self.service.store / (ident + ".recovery.json")
        history = self.service.store / (ident + ".json")
        sync_dir = m.sync_dir

        def fail_recovery_sync(path):
            if path == self.service.store and recovery.exists():
                raise OSError(errno.EIO, "fixture recovery evidence sync failure")
            sync_dir(path)

        fresh = m.Maintenance(self.root, self.kit)
        with (patch.object(m, "sync_dir", side_effect=fail_recovery_sync),
              patch.object(fresh, "verify_local_recovery") as verify):
            self.run_fixture(fail="upgrade", recovery="ready")
            self.assert_mcp_admission(fresh, ready=False, state="LOCAL_RECOVERY_REQUIRED",
                                      request_state="LOCAL_RECOVERY_REQUIRED")
            self.admin_command("update-reconcile", ident, service=fresh, fails=True)
            verify.assert_called_once_with(fresh.current())
        self.assertFalse(history.exists())
        with patch.object(fresh, "checkout", return_value=(NEW, "main")), patch.object(fresh, "readiness"):
            recovered = fresh.reconcile_local(ident)
        self.assertTrue(recovered["archived"])
        self.assertEqual(m.read_json(history)["updated_at"], recovered["updated_at"])
        self.assert_mcp_admission(fresh, ready=True, state="idle", request_state="LOCAL_RECOVERY_REQUIRED")
        self.launch.assert_called_once()

    def test_unconfirmed_restore_does_not_request_release(self):
        self.run_fixture(fail="upgrade", recovery="unconfirmed")

    def test_failed_update_with_partial_restore_does_not_start(self):
        self.run_fixture(fail="upgrade", recovery="partial")

    def test_receipt_changes_after_recovery_release(self):
        self.run_fixture(fail="upgrade", recovery="receipt")

    def test_recovery_start_failure_keeps_admission_suspended(self):
        self.run_fixture(fail="upgrade", recovery="start")

    def test_recovery_readiness_failure_stops_without_restart(self):
        self.run_fixture(fail="upgrade", recovery="readiness")

    def test_recovery_respects_revoked_maintenance_marker(self):
        self.run_fixture(fail="upgrade", recovery="ready", revoke_during=("upgrade", m.FLAG))

    def test_recovery_rechecks_revoked_opt_in_after_release(self):
        self.run_fixture(fail="upgrade", recovery="ready", revoke_during=("recover-release", m.FLAGS[0]))

    def test_recovery_never_recreates_opt_in_revoked_during_readiness(self):
        self.run_fixture(fail="upgrade", recovery="ready", revoke_during=("readiness", m.FLAGS[0]))

    def test_readiness_failure_does_not_restore_opt_ins(self):
        self.run_fixture(fail="readiness")

    def test_revoked_before_quiescence(self):
        self.run_fixture(revoke=True)

    def test_fixed_transient_service_command(self):
        # Inspect the real launch argv without calling the host's service manager.
        self.submit()
        record = self.service.current()
        with patch.object(m.subprocess, "Popen", return_value=self.dispatch_client()) as cmd, patch.dict(os.environ, {
                "PATH": "/fixture/bin", "GH_CONFIG_DIR": "/fixture/native $gh",
                "XDG_CONFIG_HOME": "/fixture/config", "GH_TOKEN": "fixture-only"}, clear=True):
            m.Maintenance.launch(self.service, record)
        args = cmd.call_args.args[0]
        self.assertEqual(args[:5], ("/usr/bin/systemd-run", "--user", "--collect",
                                    "--no-block", "--unit=" + m.UNIT))
        self.assertIn("--property=Type=exec", args)
        self.assertIn("--property=Restart=no", args)
        self.assertIn("/usr/bin/python3", args)
        self.assertIn("PATH=/usr/bin:/bin", args)
        self.assertIn("GH_CONFIG_DIR=/fixture/native $$gh", args)
        self.assertIn("XDG_CONFIG_HOME=/fixture/config", args)
        self.assertNotIn("PATH=/fixture/bin", args)
        self.assertNotIn("GH_TOKEN=fixture-only", args)
        self.assertNotIn("--scope", args)
        self.assertNotIn("request-1", args)

    def test_preflight_failure_persists_safe_code_and_exit_status(self):
        result = self.submit()
        with patch.object(self.service, "checkout", return_value=(OLD, "main")), \
                patch.object(self.service, "lifecycle", side_effect=m.CommandFailure("COMMAND_FAILED", 17)), \
                self.assertLogs(m.LOG, "WARNING") as logs:
            self.assertFalse(self.service.run(result["id"]))
        status = self.service.status("request-1")
        self.assertEqual(status["diagnostic"], {"step": "lifecycle", "code": "COMMAND_FAILED", "exit_code": 17})
        self.assertIn("step=lifecycle", " ".join(logs.output))
        self.assertEqual(m.Maintenance(self.root, self.kit).status("request-1"), status)
        self.assertEqual(m.receipt(self.service.venv), PREVIOUS)

    def test_failure_does_not_disclose_exception_or_raw_command(self):
        result = self.submit()
        with patch.object(self.service, "checkout", return_value=(OLD, "main")), \
                patch.object(self.service, "lifecycle", side_effect=RuntimeError("secret-fixture-payload")), \
                self.assertLogs(m.LOG, "WARNING") as logs:
            self.assertFalse(self.service.run(result["id"]))
        self.assertNotIn("secret-fixture-payload", json.dumps(self.service.status("request-1")))
        self.assertNotIn("secret-fixture-payload", self.service.active.read_text())
        self.assertNotIn("secret-fixture-payload", (self.service.store / (result["id"] + ".diagnostic.json")).read_text())
        self.assertNotIn("secret-fixture-payload", " ".join(logs.output))
        with patch.object(m.subprocess, "run", return_value=subprocess.CompletedProcess([], 23, b"secret")):
            with self.assertRaises(m.CommandFailure) as caught:
                m.command("/private/path", "secret-fixture-payload")
        self.assertEqual(caught.exception.exit_code, 23)
        self.assertNotIn("secret", str(caught.exception))

    def test_diagnostics_preserve_legacy_record_schema_and_history(self):
        result = self.submit()
        with patch.object(self.service, "lifecycle", side_effect=m.CommandFailure("COMMAND_FAILED", 17)):
            self.assertFalse(self.service.run(result["id"]))
        record = m.read_json(self.service.active)
        # Exact schema used by the previous runtime, including rollback readers.
        self.assertEqual(set(record), {"request", "state", "stage", "flags", "previous", "updated_at"})
        diagnostic = self.service.status("request-1")["diagnostic"]
        self.submit("next")
        self.assertEqual(self.service.status("request-1")["diagnostic"], diagnostic)
        self.assertNotIn("diagnostic", self.service.status("next"))
        path = self.service.store / (result["id"] + ".diagnostic.json")
        evidence = m.read_json(path)
        evidence["updated_at"] = "stale"
        m.save(path, evidence)
        self.assertNotIn("diagnostic", self.service.status("request-1"))
        self.assertEqual(self.service.status("request-1")["state"], "BLOCKED")

    def test_empty_git_ancestor_reports_specific_cause_without_mutation(self):
        result = self.submit()
        git_marker = self.root.parent / ".git"
        git_marker.mkdir()
        with patch.object(self.service, "lifecycle") as lifecycle:
            self.assertFalse(self.service.run(result["id"]))
        lifecycle.assert_not_called()
        self.assertEqual(self.service.status("request-1")["diagnostic"],
                         {"step": "lifecycle", "code": "INSTANCE_INSIDE_GIT", "exit_code": None})
        self.assertTrue(git_marker.is_dir())
        self.assertEqual(m.receipt(self.service.venv), PREVIOUS)

    def test_corrupt_status_is_sanitized(self):
        self.submit()
        self.service.active.write_text("private-payload")
        with self.assertRaisesRegex(ValueError, "^MAINTENANCE_STATUS_UNAVAILABLE$"):
            self.service.status("request-1")


def approval_evidence():
    policy = m.distribution
    run = {"id": 123, "workflow_id": policy.WORKFLOW_ID, "path": policy.WORKFLOW_PATH,
           "repository": {"id": policy.REPO_ID}, "head_repository": {"id": policy.REPO_ID},
           "event": "push", "head_branch": "main", "head_sha": NEW,
           "status": "completed", "conclusion": "success", "check_suite_id": 456,
           "run_attempt": 2}
    artifact = {"name": "maintenance-wheel-2-" + WHEEL, "expired": False,
                "workflow_run": {"id": 123, "repository_id": policy.REPO_ID,
                                 "head_repository_id": policy.REPO_ID,
                                 "head_branch": "main", "head_sha": NEW}}
    return [{"total_count": 1, "workflow_runs": [run]},
            {"total_count": 1, "artifacts": [artifact]}, {"object": {"sha": NEW}}]


class TransportTests(unittest.TestCase):
    def test_standalone_host_python_loads_shared_transport(self):
        import sys
        script = Path(m.__file__).resolve()
        result = subprocess.run([sys.executable, "-I", "-B", str(script), "--help"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=15, check=False)
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"--run", result.stdout)

    def test_coordinator_diagnostic_is_allowlisted_and_bounded(self):
        valid = b"BRIDGE_DIAGNOSTIC installer_wheel_verify COMMAND_FAILED 47 restored\n"
        status = m.coordinator_failure(valid, 1)
        self.assertEqual(status.rollback, "restored")
        self.assertEqual(status.diagnostic, {"step": "installer_wheel_verify", "code": "COMMAND_FAILED",
                                             "exit_code": 47})
        for stage, code in (("installer_regressions", 49), ("installer_smoke", 51)):
            line = f"BRIDGE_DIAGNOSTIC {stage} COMMAND_FAILED {code} restored\n".encode("ascii")
            self.assertEqual(m.coordinator_failure(line, 1).diagnostic,
                             {"step": stage, "code": "COMMAND_FAILED", "exit_code": code})
        for invalid in (valid + valid, valid + b"x" * 1024,
                        valid.replace(b"COMMAND_FAILED", b"PRIVATE_FIXTURE_OUTPUT"),
                        valid.replace(b"47", b"1234")):
            self.assertIsNone(m.coordinator_failure(invalid, 1))

    def test_canonical_authenticated_get_and_no_anonymous_fallback(self):
        config = Path("/fixture/gh")
        with patch.object(m, "gh_request", return_value={"complete": True, "data": {"ok": True}}) as call:
            self.assertEqual(m.api("/actions/runs/123", config), {"ok": True})
            call.assert_called_once_with(config, "repos/" + m.REPO + "/actions/runs/123", strict=True)
            for path in ("https://other.example", "/issues/1", "/actions/runs/123?other=1", "/../private"):
                with self.assertRaises(ValueError):
                    m.api(path, config)
            call.assert_called_once()
        for error, status, expected in (
                ("GH_RATE_LIMIT", 403, "GITHUB_RATE_LIMIT"),
                ("GH_RATE_LIMIT", 429, "GITHUB_RATE_LIMIT"),
                ("GH_AUTH_REQUIRED", 401, "GITHUB_AUTH_REQUIRED"),
                ("GH_HTTP_ERROR", 403, "GITHUB_HTTP_ERROR"),
                ("GH_CONFIG_UNAVAILABLE", None, "GITHUB_CONFIG_UNAVAILABLE"),
                ("GH_INCOMPLETE_RESPONSE", 200, "GITHUB_EVIDENCE_INVALID")):
            with patch.object(m, "gh_request", return_value={
                    "complete": False, "error": error, "http_status": status,
                    "private": "secret-fixture-payload"}) as call:
                with self.assertRaises(m.CommandFailure) as caught:
                    m.api("/actions/runs/123", config)
                self.assertEqual(caught.exception.code, expected)
                self.assertEqual(caught.exception.exit_code, status)
                self.assertNotIn("secret-fixture-payload", str(caught.exception))
                call.assert_called_once()

    def test_shared_transport_strict_headers_and_json(self):
        from project_os_bridge.github_transport import _http_result
        for raw, error in (
                (b"HTTP/2.0 403 Forbidden\r\nX-RateLimit-Remaining: 0\r\n\r\nprivate", "GH_RATE_LIMIT"),
                (b"HTTP/2.0 429 Too Many Requests\r\n\r\nprivate", "GH_RATE_LIMIT"),
                (b"HTTP/2.0 401 Unauthorized\r\n\r\nprivate", "GH_AUTH_REQUIRED"),
                (b'HTTP/2.0 200 OK\r\nLink: private\r\n\r\n{"id":1}', "GH_INCOMPLETE_RESPONSE"),
                (b'HTTP/2.0 200 OK\r\n\r\n{"id":1,"id":2}', "GH_UNAVAILABLE_OR_INVALID_JSON")):
            result = _http_result(raw, 0, strict=True)
            self.assertFalse(result["complete"])
            self.assertEqual(result["error"], error)
            self.assertNotIn("private", str(result))

    def test_shared_transport_uses_only_private_cli_profile(self):
        from project_os_bridge import github_transport as transport
        import io
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder).resolve()
            proc = Mock()
            proc.stdout = io.BytesIO(b'HTTP/2.0 200 OK\r\n\r\n{"id":1}')
            proc.wait.return_value = 0
            context = Mock()
            context.__enter__ = Mock(return_value=proc)
            context.__exit__ = Mock(return_value=False)
            with patch.dict(os.environ, {"GH_TOKEN": "secret", "GH_DEBUG": "api", "PATH": "/fixture/bin"}), \
                    patch.object(transport.subprocess, "Popen", return_value=context) as launch:
                self.assertEqual(transport.gh_request(config, "repos/" + m.REPO + "/actions/runs/123",
                                                     strict=True), {"complete": True, "data": {"id": 1}})
            self.assertEqual(launch.call_args.kwargs["env"]["GH_CONFIG_DIR"], str(config))
            self.assertEqual(launch.call_args.kwargs["env"]["HOME"], str(config))
            self.assertEqual(launch.call_args.kwargs["env"]["PATH"], "/usr/bin:/bin")
            self.assertNotIn("GH_TOKEN", launch.call_args.kwargs["env"])
            self.assertNotIn("GH_DEBUG", launch.call_args.kwargs["env"])
            self.assertIn("GET", launch.call_args.args[0])
            self.assertNotIn("secret", str(launch.call_args))
            config.chmod(0o755)
            with patch.object(transport.subprocess, "Popen") as launch:
                self.assertEqual(transport.gh_request(config, "repos/" + m.REPO + "/actions/runs/123",
                                                     strict=True)["error"], "GH_CONFIG_UNAVAILABLE")
                launch.assert_not_called()


class ApprovalTests(unittest.TestCase):
    def evidence(self):
        return approval_evidence()

    def check(self, evidence):
        req = m.request("update", OLD, NEW, WHEEL, 123, m.request_id("test"))
        with patch.object(m, "api", side_effect=evidence):
            m.approved_main(req, Path('/fixture/gh'))

    def test_approved_and_wrong_run_or_main(self):
        self.check(self.evidence())
        for index, field, value in ((0, "event", "pull_request"), (0, "head_sha", OLD),
                                    (0, "conclusion", "failure"), (0, "workflow_id", 1),
                                    (0, "path", ".github/workflows/other.yml"), (2, "object", {"sha": OLD})):
            evidence = self.evidence()
            row = evidence[0]["workflow_runs"][0] if index == 0 else evidence[index]
            row[field] = value
            with self.assertRaises(m.DiagnosticFailure):
                self.check(evidence)

    def test_only_newer_full_ci_on_same_main_can_renew_missing_or_expired_receipt(self):
        def responses():
            push, old, main = self.evidence()
            old["artifacts"][0]["expired"] = True
            runs, fresh, _ = self.evidence()
            runs["workflow_runs"][0].update(event="workflow_dispatch", id=124)
            fresh["artifacts"][0]["workflow_run"]["id"] = 124
            return [push, old, runs, fresh, main]

        api = Mock(side_effect=responses())
        self.assertEqual(m.distribution.evidence(NEW, api=api), (124, WHEEL))
        self.assertIn("event=workflow_dispatch", api.call_args_list[2].args[0])
        data = responses()
        data[1] = {"total_count": 0, "artifacts": []}
        with patch.object(m, "api", side_effect=data):
            m.approved_main(m.request("update", OLD, NEW, WHEEL, 124, m.request_id("test")), Path("/fixture/gh"))
        for index, changes in ((0, {"conclusion": "failure"}), (2, {"id": 122}),
                               (2, {"event": "pull_request"}), (2, {"head_sha": OLD}),
                               (2, {"conclusion": "failure"}), (2, {"head_branch": "other"})):
            data = responses()
            data[index]["workflow_runs"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(m.distribution.ProjectError):
                m.distribution.evidence(NEW, api=Mock(side_effect=data))
        for expected in ((123, WHEEL), (124, "5"*64), (125, WHEEL)):
            with self.assertRaises(m.distribution.ProjectError):
                m.distribution.evidence(NEW, api=Mock(side_effect=responses()), expected=expected)

    def test_wheel_evidence_must_be_unique_current_and_exact(self):
        for field, value in (("name", "maintenance-wheel-1-" + WHEEL),
                             ("name", "maintenance-wheel-2-" + "5" * 64),
                             ("expired", True)):
            evidence = self.evidence()
            evidence[1]["artifacts"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(m.DiagnosticFailure):
                self.check(evidence)
        for field, value in (("id", 124), ("repository_id", 1),
                             ("head_repository_id", 1), ("head_branch", "other"),
                             ("head_sha", OLD)):
            evidence = self.evidence()
            evidence[1]["artifacts"][0]["workflow_run"][field] = value
            with self.subTest(field=field), self.assertRaises(m.DiagnosticFailure):
                self.check(evidence)
        for count in (0, 2):
            evidence = self.evidence()
            evidence[1]["artifacts"] *= count
            evidence[1]["total_count"] = count
            with self.subTest(count=count), self.assertRaises(m.DiagnosticFailure):
                self.check(evidence)
        evidence = self.evidence()
        evidence[1]["total_count"] = 2
        with self.assertRaises(m.DiagnosticFailure):
            self.check(evidence)

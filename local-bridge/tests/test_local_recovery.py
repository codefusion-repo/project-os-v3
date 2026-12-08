from contextlib import nullcontext, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import signal
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from project_os_bridge import admin, local_recovery as recovery, service_setup as tls
from project_os_bridge.authenticated import build_http_app
from project_os_bridge.core import Jobs
from project_os_bridge.maintenance import Maintenance
from project_os_bridge.maintenance_guard import require_no_local_recovery
from project_os_bridge.security import Audit, MAX_AUDIT_BYTES
from project_os_bridge.workos_auth import AuthOutcome, Verifier


class LocalRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = self.root / "service"
        self.state = self.root / "state"
        self.service.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        self.maintenance = Maintenance(self.root, self.root / "fixture-kit")
        self.maintenance.store.mkdir(mode=0o700)
        self.jobs = Jobs(self.state)
        self.enterContext(patch.object(recovery, "prepared_unit"))
        self.enterContext(patch.object(recovery, "require_no_installation"))
        self.enterContext(patch.object(recovery, "exclusive_lifecycle", side_effect=nullcontext))
        self.snapshot = self.enterContext(patch.object(recovery, "snapshot",
            return_value={"active": "inactive", "pending_job": False}))

    def killed_during(self, method, touched, action, *args):
        original = getattr(Path, method)

        def interrupt(path, target):
            result = original(path, target)
            if touched(path, target):
                os.kill(os.getpid(), signal.SIGKILL)
            return result

        def child():
            with patch.object(Path, method, interrupt), recovery.quiescent(self.maintenance):
                action(*args)

        proc = multiprocessing.get_context("fork").Process(target=child)
        proc.start()
        try:
            proc.join(10)
            self.assertEqual(proc.exitcode, -signal.SIGKILL)
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join()
            proc.close()

    def test_expired_tls_renews_after_process_death_without_enabling_access(self):
        class Expired(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) - timedelta(days=100)

        with patch.object(tls, "datetime", Expired):
            tls.generate_tls(self.service)
        old_ca = (self.service / "ca.pem").read_bytes()
        self.assertFalse(tls.tls_status(self.service)["ca"]["valid_now"])
        with self.assertRaises(ssl.SSLCertVerificationError):
            tls.validate_tls(self.service)
        kept = {self.root / "oauth.json": b"fixture OAuth", self.service / "runtime-key": b"fixture tunnel",
                self.service / "runtime.json": b"fixture instance", self.state / "fixture-artifact": b"fixture bytes"}
        for path, data in kept.items():
            tls.write_new(path, data)
        kept[self.jobs.db] = self.jobs.db.read_bytes()
        self.killed_during("replace", lambda _src, dst: dst == self.service / "ca.pem",
                           tls.renew_tls, self.service)
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)
        self.assertTrue(tls.tls_status(self.service)["renewal_pending"])
        with recovery.quiescent(self.maintenance):
            result = tls.renew_tls(self.service)
        self.assertTrue(result["server"]["valid_now"])
        self.assertFalse(result["renewal_pending"])
        tls.validate_tls(self.service)
        require_no_local_recovery(self.root)
        self.assertNotEqual((self.service / "ca.pem").read_bytes(), old_ca)
        self.assertEqual({p.name for p in self.service.glob("*.pem")}, set(tls.TLS_FILES))
        self.assertEqual({p: p.read_bytes() for p in kept}, kept)
        self.assertFalse((self.state / "allow-browser").exists())

    def test_invalid_tls_candidate_does_not_replace_installed_files(self):
        tls.generate_tls(self.service)
        kept = {name: (self.service / name).read_bytes() for name in tls.TLS_FILES}
        generate = tls.generate_tls

        def bad_key(stage):
            generate(stage)
            (stage / "server-key.pem").write_bytes(b"invalid synthetic key")

        with patch.object(tls, "generate_tls", bad_key), self.assertRaises(ssl.SSLError):
            tls.renew_tls(self.service)
        self.assertEqual({name: (self.service / name).read_bytes() for name in kept}, kept)
        require_no_local_recovery(self.root)

    def test_full_audit_reopens_readiness_and_admission_after_process_death(self):
        audit = Audit(self.state)
        audit.record(401, outcome=AuthOutcome.TOKEN_MISSING)
        with audit.path.open("ab") as stream:
            stream.truncate(MAX_AUDIT_BYTES - audit.auth_path.stat().st_size)
        history = self.maintenance.store / ("audit-" + "a" * 32)
        history.mkdir(mode=0o700)
        tls.write_new(history / audit.path.name, b"earlier private fixture")
        files = {p.name: p.read_bytes() for p in (audit.path, audit.auth_path)}
        verifier = Verifier("https://fixture.authkit.app", "https://api.openai.com/v1/mcp/tunnel_fixture",
                            "user_fixture", self.state)
        metadata = "/.well-known/oauth-protected-resource/mcp"
        with TestClient(build_http_app(verifier, self.jobs), base_url="http://127.0.0.1:8765") as client:
            self.assertEqual(client.get(metadata).status_code, 503)
        self.assertEqual(recovery.audit_status(self.maintenance)["remaining_bytes"], 0)

        # Reject an unsafe source before any move. Keep permissions for retry.
        audit.path.chmod(0o644)
        with recovery.quiescent(self.maintenance), self.assertRaises(PermissionError):
            recovery.archive_audit(self.maintenance)
        audit.path.chmod(0o600)
        self.assertEqual(audit.auth_path.read_bytes(), files[audit.auth_path.name])
        self.killed_during("rename", lambda _src, dst: dst.name == audit.path.name,
                           recovery.archive_audit, self.maintenance)
        self.assertTrue(recovery.audit_status(self.maintenance)["archive_pending"])
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)
        with recovery.quiescent(self.maintenance):
            result = recovery.archive_audit(self.maintenance)
        self.assertEqual(result["remaining_bytes"], MAX_AUDIT_BYTES)
        saved = self.maintenance.store / result["archive"]
        for name, raw in files.items():
            self.assertEqual((saved / name).read_bytes(), raw)
            self.assertEqual(result["sha256"][name], hashlib.sha256(raw).hexdigest())
            self.assertEqual((saved / name).stat().st_mode & 0o777, 0o600)
        self.assertEqual((history / audit.path.name).read_bytes(), b"earlier private fixture")
        require_no_local_recovery(self.root)
        with TestClient(build_http_app(verifier, self.jobs), base_url="http://127.0.0.1:8765") as client:
            self.assertEqual(client.get(metadata).status_code, 200)
            self.assertEqual(client.post("/mcp").status_code, 401)

    def test_stop_alone_is_not_quiescence(self):
        self.snapshot.return_value["pending_job"] = True
        with self.assertRaises(RuntimeError), recovery.quiescent(self.maintenance):
            self.fail("Pending lifecycle transition")
        self.snapshot.return_value["pending_job"] = False
        with recovery.exclusive_lock(self.state / "http-service.lock"):
            with self.assertRaises(BlockingIOError), recovery.quiescent(self.maintenance):
                self.fail("HTTP lock held")
        self.jobs.submit("user_fixture", ["false"], str(self.root), "fixture")
        with self.assertRaises(RuntimeError), recovery.quiescent(self.maintenance):
            self.fail("Queued Job still present")

    def test_local_admin_actions_work_without_an_oauth_configuration(self):
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        tls.generate_tls(self.service)
        audit = Audit(self.state)
        audit.record(401, outcome=AuthOutcome.TOKEN_MISSING)

        def command(action):
            output = io.StringIO()
            with (patch.object(sys, "argv", ["admin", "--root", str(self.root), action]),
                  patch("project_os_bridge.workos_auth.load_config") as oauth, redirect_stdout(output)):
                admin.main()
            oauth.assert_not_called()
            return json.loads(output.getvalue())

        self.assertTrue(command("tls-status")["server"]["valid_now"])
        self.assertGreater(command("audit-status")["used_bytes"], 0)
        self.assertFalse(command("renew-tls")["renewal_pending"])
        self.assertEqual(command("archive-audit")["remaining_bytes"], MAX_AUDIT_BYTES)

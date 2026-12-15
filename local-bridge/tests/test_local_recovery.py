from concurrent.futures import Future
from contextlib import contextmanager, nullcontext, redirect_stdout
from datetime import datetime, timedelta, timezone
import errno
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

from project_os_bridge import admin, authenticated, local_recovery as recovery, resend, service_setup as tls
from project_os_bridge.authenticated import build_http_app
from project_os_bridge.core import Jobs
from project_os_bridge.maintenance import Maintenance
from project_os_bridge.maintenance_guard import AUDIT_ARCHIVE, require_no_local_recovery
from project_os_bridge.security import AUDIT_NAMES, Audit, MAX_AUDIT_BYTES
from project_os_bridge.workos_auth import AuthOutcome, Verifier
from test_upgrade import upgrade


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

    def killed_during(self, method, touched, action, *args, owner=Path):
        original = getattr(owner, method)

        def interrupt(path, target):
            result = original(path, target)
            if touched(path, target):
                os.kill(os.getpid(), signal.SIGKILL)
            return result

        def child():
            with patch.object(owner, method, interrupt), recovery.quiescent(self.maintenance):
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

    def assert_runtime_maintenance_blocked(self):
        bound = self.maintenance.python
        unit = self.service / upgrade.UNIT
        tls.write_new(unit, upgrade.unit_text(self.root, bound).encode())
        original = unit.read_bytes()
        lock = upgrade.lock

        def fixture_lock(path):
            return lock(self.service / "lifecycle.lock" if path.name ==
                        "project-os-bridge-lifecycle.lock" else path)

        with (patch.object(upgrade, "lock", side_effect=fixture_lock),
              patch.object(upgrade, "check_unit") as check_unit):
            for action in ("fence", "restore", "upgrade", "release", "recover-release", "recover"):
                with (self.subTest(action=action),
                      self.assertRaisesRegex(RuntimeError, "Unfinished local TLS or audit recovery"),
                      upgrade.maintenance(self.root, bound, action=action)):
                    self.fail("Coordinator admitted a runtime effect during local recovery")
            check_unit.assert_not_called()
        self.assertEqual(unit.read_bytes(), original)

    def generate_expired_tls(self, directory):
        class Expired(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) - timedelta(days=100)

        with patch.object(tls, "datetime", Expired):
            tls.generate_tls(directory)

    def test_expired_tls_renews_after_process_death_without_enabling_access(self):
        self.generate_expired_tls(self.service)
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
        self.assert_runtime_maintenance_blocked()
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

    def test_expired_pending_candidate_recovers_after_exchange_and_partial_publication(self):
        tls.generate_tls(self.service)
        pending = self.service / tls.TLS_RENEWAL
        pending.mkdir(mode=0o700)
        self.generate_expired_tls(pending)
        ca, cert, key = (self.service / name for name in tls.TLS_FILES)
        old_key = key.read_bytes()
        expired_ca = (pending / ca.name).read_bytes()
        ca.write_bytes(expired_ca)  # earlier renewal replaced the CA only
        with self.assertRaises(ssl.SSLCertVerificationError) as failure:
            tls.validate_tls(pending)
        self.assertEqual(failure.exception.verify_code, 10)
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)

        with (patch.object(tls, "exchange_tls_candidate", side_effect=OSError("fixture before exchange")),
              recovery.quiescent(self.maintenance), self.assertRaises(OSError)):
            tls.renew_tls(self.service)
        self.assertEqual((pending / ca.name).read_bytes(), expired_ca)
        self.assertEqual(ca.read_bytes(), expired_ca)

        sync_dir = tls.sync_dir

        def fail_parent_sync(path):
            if path == self.service:
                raise OSError(errno.EIO, "fixture exchange parent sync")
            sync_dir(path)

        active = {name: (self.service / name).read_bytes() for name in tls.TLS_FILES}
        expired_inode = pending.stat().st_ino
        with (recovery.quiescent(self.maintenance), patch.object(tls, "sync_dir", fail_parent_sync),
              self.assertRaises(OSError)):
            tls.renew_tls(self.service)
        # An unsynced exchange can return the original guard after restart.
        retired, = (path for path in self.service.glob(".tls-stage-*") if path.stat().st_ino == expired_inode)
        self.assertEqual((retired / ca.name).read_bytes(), expired_ca)
        self.assertEqual({name: (self.service / name).read_bytes() for name in tls.TLS_FILES}, active)
        tls.exchange_tls_candidate(retired, pending)
        self.killed_during("exchange_tls_candidate", lambda _src, dst: dst == pending,
                           tls.renew_tls, self.service, owner=tls)
        tls.validate_tls(pending)
        self.assertNotEqual((pending / ca.name).read_bytes(), expired_ca)
        self.assertEqual(ca.read_bytes(), expired_ca)
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)

        self.killed_during("replace", lambda _src, dst: dst == cert, tls.renew_tls, self.service)
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)
        self.assert_runtime_maintenance_blocked()
        self.assertEqual(ca.read_bytes(), (pending / ca.name).read_bytes())
        self.assertEqual(cert.read_bytes(), (pending / cert.name).read_bytes())
        self.assertEqual(key.read_bytes(), old_key)
        with (recovery.quiescent(self.maintenance),
              patch.object(tls, "generate_tls", side_effect=AssertionError("Must reuse the valid candidate"))):
            status = tls.renew_tls(self.service)
        self.assertFalse(status["renewal_pending"])
        require_no_local_recovery(self.root)
        tls.validate_tls(self.service)

    def test_tls_retries_same_candidate_until_guard_and_active_set_are_durable(self):
        tls.generate_tls(self.service)
        pending = self.service / tls.TLS_RENEWAL

        def pem_set(directory):
            return {name: (directory / name).read_bytes() for name in tls.TLS_FILES}

        old = pem_set(self.service)
        sync_dir = tls.sync_dir
        error = OSError(errno.EIO, "fixture TLS parent sync")

        def fail_parent_sync(path):
            if path == self.service:
                raise error
            sync_dir(path)

        with (recovery.quiescent(self.maintenance), patch.object(os, "fsync", side_effect=error),
              self.assertRaises(OSError)):
            tls.renew_tls(self.service)
        self.assertFalse(pending.exists())
        self.assertEqual(pem_set(self.service), old)

        with (recovery.quiescent(self.maintenance), patch.object(Path, "rename", side_effect=error),
              self.assertRaises(OSError)):
            tls.renew_tls(self.service)
        self.assertFalse(pending.exists())
        self.assertEqual(pem_set(self.service), old)
        with (recovery.quiescent(self.maintenance), patch.object(tls, "sync_dir", fail_parent_sync),
              patch.object(tls, "generate_tls", wraps=tls.generate_tls) as generate):
            with self.assertRaises(OSError):
                tls.renew_tls(self.service)
            candidate = pem_set(pending)
            candidate_inode = pending.stat().st_ino
            for _ in range(2):
                self.assertEqual(pem_set(self.service), old)
                with self.assertRaises(OSError):
                    tls.renew_tls(self.service)
                self.assertEqual(pem_set(pending), candidate)
                self.assertEqual(pending.stat().st_ino, candidate_inode)
            generate.assert_called_once()
        self.assertEqual(pem_set(self.service), old)

        def fail_active_sync(path):
            if path == self.service and pem_set(self.service) == candidate:
                raise error
            sync_dir(path)

        with (recovery.quiescent(self.maintenance), patch.object(tls, "sync_dir", fail_active_sync),
              self.assertRaises(OSError)):
            tls.renew_tls(self.service)
        self.assertEqual(pem_set(self.service), candidate)
        self.assertEqual(pem_set(pending), candidate)
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)

        def fail_retirement_sync(path):
            if path == self.service and not pending.exists():
                raise error
            sync_dir(path)

        with (recovery.quiescent(self.maintenance), patch.object(tls, "sync_dir", fail_retirement_sync),
              self.assertRaises(OSError)):
            tls.renew_tls(self.service)
        self.assertFalse(pending.exists())
        retired, = (path for path in self.service.glob(".tls-stage-*") if path.stat().st_ino == candidate_inode)
        self.assertEqual(pem_set(retired), candidate)
        self.assertEqual(pem_set(self.service), candidate)
        tls.validate_tls(self.service)
        retired.rename(pending)  # Model restart restoring the unsynced guard name.
        with (recovery.quiescent(self.maintenance),
              patch.object(tls, "generate_tls", side_effect=AssertionError("Must reuse the valid candidate"))):
            status = tls.renew_tls(self.service)
        self.assertFalse(status["renewal_pending"])
        self.assertEqual(pem_set(self.service), candidate)
        require_no_local_recovery(self.root)

    def test_expired_pending_candidate_with_wrong_key_preserves_fence_and_bytes(self):
        tls.generate_tls(self.service)
        pending = self.service / tls.TLS_RENEWAL
        pending.mkdir(mode=0o700)
        self.generate_expired_tls(pending)
        (pending / "server-key.pem").write_bytes((self.service / "server-key.pem").read_bytes())
        paths = [directory / name for directory in (self.service, pending) for name in tls.TLS_FILES]
        original = {path: path.read_bytes() for path in paths}
        with (recovery.quiescent(self.maintenance),
              patch.object(tls, "generate_tls", side_effect=AssertionError("Malformed candidate")),
              self.assertRaisesRegex(ssl.SSLError, "KEY_VALUES_MISMATCH")):
            tls.renew_tls(self.service)
        self.assertEqual({path: path.read_bytes() for path in paths}, original)
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)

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

    def test_direct_http_start_uses_renewed_pair_and_ca_for_readiness(self):
        tls.generate_tls(self.service)
        ca, cert, key = (self.service / name for name in tls.TLS_FILES)
        old_ca = ca.read_bytes()
        http_lock = authenticated.exclusive_http_service
        verifier = Verifier("https://fixture.authkit.app", "https://api.openai.com/v1/mcp/tunnel_fixture",
                            "user_fixture", self.state)

        @contextmanager
        def renewal_before_http_lock(state):
            with recovery.quiescent(self.maintenance):
                tls.renew_tls(self.service)
            with http_lock(state):
                yield

        def serve(server, jobs, configured_verifier, readiness):
            server.config.load()

            def metadata(context):
                with self.assertRaises(BlockingIOError), recovery.quiescent(self.maintenance):
                    self.fail("Renewal could overlap HTTP readiness")
                client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
                peers = (
                    (context.wrap_bio(client_in, client_out, server_hostname="127.0.0.1"), client_out, server_in),
                    (server.config.ssl.wrap_bio(server_in, server_out, server_side=True), server_out, client_in),
                )
                for _ in range(8):
                    complete = True
                    for peer, outbound, inbound in peers:
                        try:
                            peer.do_handshake()
                        except ssl.SSLWantReadError:
                            complete = False
                        inbound.write(outbound.read())
                    if complete:
                        return {"resource": verifier.resource, "authorization_servers": [verifier.issuer]}
                self.fail("TLS readiness handshake was not confirmed")

            with patch.object(authenticated, "read_metadata", side_effect=metadata):
                readiness()

            # Exercise the actual notification callback installed by HTTP startup.
            executor = pool.return_value.__enter__.return_value
            recovery_notice, direct_notice, next_notice = Future(), Future(), Future()
            executor.submit.side_effect = [recovery_notice, direct_notice, next_notice]
            with patch.object(authenticated.time, "monotonic", return_value=0) as clock:
                jobs.notify()
                jobs.notify("a" * 32)
                executor.submit.assert_called_once_with(resend.poll_notifications, jobs, None)
                recovery_notice.set_result(None)
                jobs.notify()
                executor.submit.assert_called_once()
                jobs.notify("b" * 32)
                self.assertEqual(executor.submit.call_args.args, (resend.poll_notifications, jobs, "b" * 32))
                clock.return_value = 10
                jobs.notify("c" * 32)
                self.assertEqual(executor.submit.call_count, 2)
                direct_notice.set_result(None)
                jobs.notify("d" * 32)
                self.assertEqual(executor.submit.call_args.args, (resend.poll_notifications, jobs, None))
                self.assertEqual(executor.submit.call_count, 3)

        argv = ["project-os-bridge-http", "--config", str(self.root / "oauth.json"),
                "--state-dir", str(self.state), "--tls-cert", str(cert),
                "--tls-key", str(key), "--supervised-ca", str(ca)]
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        with (patch.object(sys, "argv", argv), patch.object(authenticated, "installed_receipt"),
              patch.object(authenticated, "load_config", return_value=verifier),
              patch.object(authenticated, "exclusive_http_service", side_effect=renewal_before_http_lock),
              patch("concurrent.futures.ThreadPoolExecutor") as pool,
              patch.object(authenticated, "serve_with_worker", side_effect=serve) as worker):
            authenticated.main()
            worker.assert_called_once()
        self.assertNotEqual(ca.read_bytes(), old_ca)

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
        self.killed_during("rename", lambda _src, dst: dst.name == audit.auth_path.name,
                           recovery.archive_audit, self.maintenance)
        self.assertFalse(audit.auth_path.exists())
        self.assertTrue(audit.path.exists())
        self.assertTrue(recovery.audit_status(self.maintenance)["archive_pending"])
        with self.assertRaises(RuntimeError):
            require_no_local_recovery(self.root)
        self.assert_runtime_maintenance_blocked()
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

    def test_audit_retries_same_archive_across_successive_publication_and_retirement_errors(self):
        store = self.maintenance.store
        store.rmdir()  # The lock will create it without syncing its parent.
        pending = store / AUDIT_ARCHIVE
        logs = dict(zip(AUDIT_NAMES, (b"fixture primary\n", b"fixture OAuth\n")))
        for name, raw in logs.items():
            tls.write_new(self.state / name, raw)
        inodes = {name: (self.state / name).stat().st_ino for name in logs}
        error = OSError(errno.EIO, "fixture audit persistence failure")

        def run_archive():
            fresh = Maintenance(self.root, self.maintenance.kit)
            with recovery.quiescent(fresh):
                return recovery.archive_audit(fresh)

        def failed_pending():
            with self.assertRaisesRegex(OSError, "fixture audit persistence failure"):
                run_archive()
            status = recovery.audit_status(self.maintenance)
            self.assertTrue(status["archive_pending"])
            self.assertEqual(status["remaining_bytes"], 0)
            with self.assertRaises(RuntimeError):
                require_no_local_recovery(self.root)

        sync_dir, sync_file, rename = recovery.sync_dir, recovery.sync_file, Path.rename

        def parent_sync(path):
            if path == self.service:
                raise error
            sync_dir(path)

        with patch.object(recovery, "sync_dir", side_effect=parent_sync):
            failed_pending()
            failed_pending()
        self.assertTrue(all((self.state / name).exists() for name in logs))
        raw_manifest = (pending / "manifest.json").read_bytes()
        manifest = json.loads(raw_manifest)
        archive = store / ("audit-" + manifest["id"])
        self.assertFalse(archive.exists())

        def source_sync(path):
            if path.parent == self.state:
                raise error
            sync_file(path)

        with patch.object(recovery, "sync_file", side_effect=source_sync):
            failed_pending()
        self.assertTrue(all((self.state / name).exists() for name in logs))

        for after in (False, True):
            def publication(src, dst):
                if dst == archive:
                    if after:
                        rename(src, dst)
                    raise error
                return rename(src, dst)

            with patch.object(Path, "rename", publication):
                failed_pending()
            self.assertEqual(archive.exists(), after)
            self.assertTrue(all((self.state / name).exists() for name in logs))
        self.assertEqual((archive / "manifest.json").read_bytes(), raw_manifest)

        for failed_dir in (archive, self.state, pending, store):
            def destination_sync(path):
                if path == failed_dir and all((archive / name).exists() for name in logs):
                    raise error
                sync_dir(path)

            with self.subTest(failed_dir=failed_dir.name), patch.object(recovery, "sync_dir", side_effect=destination_sync):
                failed_pending()
                failed_pending()
        self.assertFalse(any((self.state / name).exists() for name in logs))
        self.assertEqual(list(store.glob("audit-*")), [archive])

        def retirement(src, dst):
            if src == pending:
                raise error
            return rename(src, dst)

        with patch.object(Path, "rename", retirement):
            failed_pending()
        self.assertEqual((pending / "manifest.json").read_bytes(), raw_manifest)

        # A process killed immediately after retirement has a durable archive.
        # Reappearance of the retired guard on restart must allow the same ID.
        self.killed_during("rename", lambda src, _dst: src == pending,
                           recovery.archive_audit, self.maintenance)
        require_no_local_recovery(self.root)
        retired = next(path.parent for path in store.glob(".audit-stage-*/manifest.json"))
        retired.rename(pending)

        confirmed = []

        def retirement_sync(path):
            if path == store and not pending.exists():
                self.assertIn(archive, confirmed)
                self.assertEqual(confirmed[-1], store)
                raise error
            sync_dir(path)
            confirmed.append(path)

        with (patch.object(recovery, "sync_dir", side_effect=retirement_sync),
              self.assertRaisesRegex(OSError, "fixture audit persistence failure")):
            run_archive()
        require_no_local_recovery(self.root)
        self.assertFalse(pending.exists())
        self.assertEqual(run_archive()["remaining_bytes"], MAX_AUDIT_BYTES)
        self.assertEqual(list(store.glob("audit-*")), [archive])
        for name, raw in logs.items():
            self.assertEqual((archive / name).read_bytes(), raw)
            self.assertEqual((archive / name).stat().st_ino, inodes[name])
            self.assertEqual(manifest["sha256"][name], hashlib.sha256(raw).hexdigest())

    def test_audit_manifest_replace_failure_keeps_original_before_guard_publication(self):
        live = self.state / AUDIT_NAMES[0]
        seed = b"fixture log\n"
        tls.write_new(live, seed)
        replace = os.replace
        for after in (False, True):
            def manifest_replace(src, dst):
                self.assertEqual(dst.name, "manifest.json")
                if after:
                    replace(src, dst)
                raise OSError(errno.EIO, "fixture manifest replace failure")

            with (patch.object(os, "replace", manifest_replace), recovery.quiescent(self.maintenance),
                  self.assertRaisesRegex(OSError, "fixture manifest replace failure")):
                recovery.archive_audit(self.maintenance)
            self.assertEqual(live.read_bytes(), seed)
            self.assertFalse(recovery.audit_status(self.maintenance)["archive_pending"])
            self.assertEqual(list(self.maintenance.store.glob("audit-*")), [])
        with recovery.quiescent(self.maintenance):
            result = recovery.archive_audit(self.maintenance)
        self.assertEqual((self.maintenance.store / result["archive"] / live.name).read_bytes(), seed)

    def test_audit_recovers_legacy_guard_and_rejects_missing_or_conflicting_evidence(self):
        store = self.maintenance.store
        pending = store / AUDIT_ARCHIVE
        pending.mkdir(mode=0o700)
        ident = "c" * 32
        primary, supplemental = AUDIT_NAMES
        logs = {primary: b"primary fixture\n", supplemental: b"supplemental fixture\n"}
        raw_manifest = json.dumps({"id": ident, "sha256": {
            name: hashlib.sha256(raw).hexdigest() for name, raw in logs.items()}}, indent=2).encode()
        tls.write_new(pending / "manifest.json", raw_manifest)
        tls.write_new(pending / supplemental, logs[supplemental])
        archive = store / ("audit-" + ident)

        def reject():
            with recovery.quiescent(self.maintenance), self.assertRaises(OSError):
                recovery.archive_audit(self.maintenance)
            self.assertEqual((pending / supplemental).read_bytes(), logs[supplemental])
            self.assertTrue(recovery.audit_status(self.maintenance)["archive_pending"])

        reject()  # Missing primary.
        tls.write_new(self.state / primary, logs[primary])
        archive.mkdir(mode=0o700)
        reject()  # Same ID without a destination manifest.
        target = archive / "manifest.json"
        tls.write_new(target, raw_manifest.replace(b"c" * 32, b"d" * 32))
        reject()
        target.write_bytes(raw_manifest)
        target.chmod(0o644)
        reject()
        target.chmod(0o600)
        tls.write_new(archive / supplemental, logs[supplemental])
        reject()  # Duplicate bytes still conflict.
        (archive / supplemental).unlink()
        (self.state / primary).write_bytes(b"different fixture\n")
        reject()
        (self.state / primary).write_bytes(logs[primary])
        self.assertEqual((self.state / primary).read_bytes(), logs[primary])
        with recovery.quiescent(self.maintenance):
            result = recovery.archive_audit(self.maintenance)
        self.assertEqual(result["archive"], archive.name)
        self.assertEqual(result["remaining_bytes"], MAX_AUDIT_BYTES)
        self.assertEqual((archive / "manifest.json").read_bytes(), raw_manifest)
        self.assertEqual({name: (archive / name).read_bytes() for name in logs}, logs)
        require_no_local_recovery(self.root)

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

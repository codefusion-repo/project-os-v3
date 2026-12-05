import base64
import ctypes
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from project_os_bridge.artifacts import Artifacts
from project_os_bridge.core import Jobs, LOG_LIMIT
from project_os_bridge.maintenance import Maintenance
from project_os_bridge.process_owner import identity
from project_os_bridge import worker as dispatcher
from project_os_bridge.worker import reconcile, run_pending


class TerminalJobs(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp).resolve()
        self.jobs = Jobs(self.root)
        self.actor = "user_fixture"
        self.cwd = self.root / "workspace"
        self.cwd.mkdir()

    def submit(self, argv, key):
        return self.jobs.submit(self.actor, argv, str(self.cwd), key)["job_id"]

    def status(self, ident):
        return self.jobs.get(self.actor, ident)

    def await_condition(self, check):
        deadline = time.monotonic() + 8
        while not check():
            self.assertLess(time.monotonic(), deadline, "Job did not reach the expected condition")
            time.sleep(0.02)

    def test_exit_signal_pagination_and_git_independent_command(self):
        ident = self.submit([sys.executable, "-c", "import sys; sys.stdout.write('x'*300000); sys.exit(7)"], "one")
        signalled = self.submit("kill -TERM $$", "two")
        first = self.jobs.list(self.actor, None, None, 1)
        self.assertEqual(first["jobs"][0]["job_id"], signalled)
        self.assertEqual(self.jobs.list(self.actor, None, first["next_cursor"], 1)["jobs"][0]["job_id"], ident)
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["exit_code"], 7)
        self.assertEqual(self.status(signalled)["signal"], signal.SIGTERM)
        tail = self.jobs.evidence(self.actor, ident, "stdout", LOG_LIMIT - 2, 10)["log"]
        self.assertEqual((tail["text"], tail["truncated"], tail["has_more"]), ("xx", True, False))
        with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
            self.jobs.get("user_other", ident)

    def test_active_cancel_reaps_detached_descendant_and_preserves_exclusivity(self):
        code = ("import os, pathlib, signal, time; "
                "os.setsid(); signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "pathlib.Path('child').write_text(str(os.getpid())); time.sleep(60)")
        ident = self.submit([sys.executable, "-c", "import subprocess, sys, time; "
                             "subprocess.Popen([sys.executable, '-c', sys.argv[1]]); time.sleep(60)", code], "one")
        next_id = self.submit(["true"], "two")
        enabled = threading.Event()
        enabled.set()
        thread = threading.Thread(target=run_pending, args=(self.jobs,), kwargs={"enabled": enabled.is_set})
        thread.start()
        try:
            self.await_condition(lambda: (self.cwd / "child").is_file())
            pid = int((self.cwd / "child").read_text())
            self.assertEqual(self.status(next_id)["state"], "QUEUED")
            self.assertTrue(self.jobs.cancel(self.actor, ident)["cancellation_requested"])
            self.await_condition(lambda: self.status(ident)["terminal"])
            self.assertEqual(self.status(ident)["state"], "CANCELLED")
            self.assertEqual(self.status(ident)["cleanup"], "confirmed")
            self.assertFalse(Path(f"/proc/{pid}").exists())
        finally:
            enabled.clear()
            thread.join(10)
        self.assertFalse(thread.is_alive())

    def test_worker_loss_reconciles_without_replaying_effect(self):
        ident = self.submit("echo launched >> count; sleep 60", "one")
        code = ("from pathlib import Path; import sys; from project_os_bridge.core import Jobs; "
                "from project_os_bridge.worker import run_pending; "
                "run_pending(Jobs(Path(sys.argv[1])), enabled=lambda: True)")
        worker = subprocess.Popen([sys.executable, "-c", code, str(self.root)], stdin=subprocess.DEVNULL)
        try:
            self.await_condition(lambda: (self.cwd / "count").is_file())
            worker.kill()
            worker.wait(timeout=5)
            run_pending(self.jobs, enabled=lambda: True)
            self.assertEqual(self.status(ident)["state"], "INTERRUPTED")
            self.await_condition(lambda: reconcile(self.jobs, self.actor, ident)["cleanup"] == "confirmed")
            self.assertEqual(reconcile(self.jobs, self.actor, ident)["effects"], "verification_required")
            run_pending(self.jobs, enabled=lambda: True)
            self.assertEqual((self.cwd / "count").read_text(), "launched\n")
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)

    def test_artifact_tamper_or_delivery_failure_preserves_job_result(self):
        ident = self.submit("printf hello > artifact", "one")
        run_pending(self.jobs, enabled=lambda: True)
        source = self.cwd / "artifact"
        blobs = Artifacts(self.jobs)
        result = blobs.register(self.actor, ident, "artifact", None)
        self.assertEqual(result["artifact_id"], blobs.register(self.actor, ident, "artifact", None)["artifact_id"])
        alias = blobs.register(self.actor, ident, "artifact", "other label")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_NOT_FOUND"):
            blobs.get("user_other", result["artifact_id"])
        source.write_bytes(b"other")
        self.assertEqual(blobs.get(self.actor, result["artifact_id"])["inline_base64"], "aGVsbG8=")
        blobs.remove(self.actor, result["artifact_id"])
        stored = Path(alias["location"])
        self.assertTrue(stored.exists())
        stored.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_INTEGRITY_ERROR"):
            blobs.get(self.actor, alias["artifact_id"])
        self.assertEqual(self.status(ident)["state"], "SUCCEEDED")
        blobs.remove(self.actor, alias["artifact_id"])
        self.assertFalse(stored.exists())

    def test_artifact_dedup_needs_no_second_copy_and_allows_more_than_32_refs(self):
        ident = self.submit(["true"], "refs")
        (self.cwd / "one").write_bytes(b"1234")
        (self.cwd / "two").write_bytes(b"1234")
        blobs = Artifacts(self.jobs)
        first = blobs.register(self.actor, ident, "one", None)
        with patch("project_os_bridge.artifacts.tempfile.mkstemp", side_effect=OSError(errno.ENOSPC, "fixture")) as stage:
            retry = blobs.register(self.actor, ident, "one", None)
            aliases = [blobs.register(self.actor, ident, "two", f"copy {index}") for index in range(35)]
        stage.assert_not_called()
        self.assertEqual(first["artifact_id"], retry["artifact_id"])
        self.assertEqual(len({first["artifact_id"], *(item["artifact_id"] for item in aliases)}), 36)
        self.assertEqual({item["location"] for item in aliases}, {first["location"]})
        self.assertEqual(base64.b64decode(blobs.get(self.actor, aliases[-1]["artifact_id"])["inline_base64"]), b"1234")
        self.assertEqual(first["sha256"], hashlib.sha256(b"1234").hexdigest())
        self.assertEqual(blobs.get(self.actor, first["artifact_id"], cursor=1, limit=2)["page"]["bytes_base64"], "MjM=")
        with blobs.locked(), self.assertRaisesRegex(ValueError, "ARTIFACT_STORE_BUSY"):
            blobs.register(self.actor, ident, "two", "concurrent")
        self.assertEqual(sorted(p.name for p in blobs.root.iterdir()), [".lock", first["sha256"]])
        Path(first["location"]).write_bytes(b"123x")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_INTEGRITY_ERROR"):
            blobs.register(self.actor, ident, "two", "bad copy")
        refs = self.jobs.evidence(self.actor, ident, None, 0, 1)["artifacts"]
        self.assertEqual(len(refs), 36)

    def test_artifact_io_and_commit_failures_leave_only_complete_references(self):
        ident = self.submit(["true"], "failures")
        source = self.cwd / "source"
        source.write_bytes(b"previous bytes")
        blobs = Artifacts(self.jobs)
        first = blobs.register(self.actor, ident, source.name, None)
        source.write_bytes(b"new bytes")
        target = blobs.root / hashlib.sha256(b"new bytes").hexdigest()
        with patch("project_os_bridge.artifacts.os.fsync", side_effect=OSError(errno.ENOSPC, "fixture")):
            with self.assertRaises(OSError) as failure:
                blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        self.assertFalse(target.exists())
        self.assertFalse(list(blobs.root.glob(".staged-*")))

        fsync = os.fsync

        def fail_directory_sync(fd):
            if target.exists():
                raise OSError(errno.EIO, "fixture")
            return fsync(fd)

        with patch("project_os_bridge.artifacts.os.fsync", side_effect=fail_directory_sync):
            with self.assertRaises(OSError) as failure:
                blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(failure.exception.errno, errno.EIO)
        self.assertEqual(target.read_bytes(), b"new bytes")

        transaction = self.jobs.transaction

        @contextmanager
        def reject_commit(*, write=True):
            with transaction(write=write) as conn:
                yield conn
                if write:
                    conn.set_authorizer(lambda op, arg, *_: sqlite3.SQLITE_DENY
                                        if op == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT" else sqlite3.SQLITE_OK)

        with patch.object(self.jobs, "transaction", reject_commit), self.assertRaises(sqlite3.DatabaseError):
            blobs.register(self.actor, ident, source.name, None)
        refs = self.jobs.evidence(self.actor, ident, None, 0, 1)["artifacts"]
        self.assertEqual([item["artifact_id"] for item in refs], [first["artifact_id"]])
        self.assertEqual(Path(first["location"]).read_bytes(), b"previous bytes")

        # Failure during explicit cleanup leaves the orphan available for a
        # later cleanup or a registration of the same verified bytes.
        with patch.object(Path, "unlink", side_effect=OSError(errno.EIO, "fixture")):
            with self.assertRaises(OSError):
                blobs.remove_orphans()
        self.assertEqual(target.read_bytes(), b"new bytes")
        blobs.remove_orphans()
        self.assertFalse(target.exists())
        self.assertEqual(Path(first["location"]).read_bytes(), b"previous bytes")
        copied = blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(base64.b64decode(copied["inline_base64"]), b"new bytes")

    def test_artifact_source_change_never_publishes_a_reference(self):
        ident = self.submit(["true"], "source-change")
        source = self.cwd / "source"
        source.write_bytes(b"before")
        blobs = Artifacts(self.jobs)
        read_source = blobs.read_source

        def change_source(data, before, authorize, copy=None):
            if copy is not None:
                source.write_bytes(b"edited")
            return read_source(data, before, authorize, copy)

        with patch.object(blobs, "read_source", change_source):
            with self.assertRaisesRegex(ValueError, "ARTIFACT_SOURCE_CHANGED"):
                blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(self.jobs.evidence(self.actor, ident, None, 0, 1)["artifacts"], [])
        self.assertEqual([p.name for p in blobs.root.iterdir()], [".lock"])

    def test_long_unicode_report_survives_truncation_and_failed_delivery(self):
        name = "informe técnico 東京.md"
        line = "Evidencia: ./directorio válido/ámbito 🚀\n"
        expected = (line * 8000).encode()
        task = ("import pathlib, sys; name, line = sys.argv[1:]; raw = (line * 8000).encode(); "
                "pathlib.Path(name).write_bytes(raw); sys.stdout.buffer.write(raw)")
        ident = self.submit([sys.executable, "-c", task, name, line], "report")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["state"], "SUCCEEDED")
        blobs = Artifacts(self.jobs)
        report = blobs.register(self.actor, ident, str(self.cwd / name), "evidencia")
        attempt = self.submit(["false"], "delivery-denied-fixture")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(attempt)["exit_code"], 1)
        self.assertEqual(report["sha256"], hashlib.sha256(expected).hexdigest())
        self.assertGreater(len(expected), LOG_LIMIT)
        cursor, log_data, file_data = 0, bytearray(), bytearray()
        while True:
            log = self.jobs.evidence(self.actor, ident, "stdout", cursor, 4093)["log"]
            log_data.extend(base64.b64decode(log["bytes_base64"]))
            self.assertTrue(log["truncated"])
            self.assertFalse(log["capture_complete"])
            if not log["has_more"]:
                break
            cursor = log["next_cursor"]
        self.assertEqual(log_data, expected[:LOG_LIMIT])
        cursor = 0
        while True:
            read = blobs.get(self.actor, report["artifact_id"], cursor=cursor, limit=4093)
            self.assertEqual(read["sha256"], report["sha256"])
            self.assertFalse(read["verified"])
            page = read["page"]
            file_data.extend(base64.b64decode(page["bytes_base64"]))
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual(file_data, expected)
        self.assertTrue(blobs.get(self.actor, report["artifact_id"])["verified"])
        self.assertEqual(self.jobs.submit(self.actor, [sys.executable, "-c", task, name, line],
                                         str(self.cwd), "report")["job_id"], ident)

    def test_same_boot_needs_empty_cgroup_even_if_owner_pid_is_reused(self):
        # Real Linux processes and durable SQLite, with a disposable fixture
        # for the user-systemd cgroup filesystem that CI cannot administer.
        service = Maintenance(self.root, self.root)
        service.state = self.root
        ident = self.submit(
            "echo launched >> count; exec " + shlex.quote(sys.executable) + " -c "
            + shlex.quote("import os, pathlib, time; os.setsid(); pathlib.Path('descendant').write_text(str(os.getpid())); time.sleep(60)"),
            "lost")
        code = ("from pathlib import Path; import sys; from project_os_bridge.core import Jobs; "
                "from project_os_bridge.worker import run_pending; "
                "run_pending(Jobs(Path(sys.argv[1])), enabled=lambda: True)")
        # Adopt the synthetic orphan so the test can reap it even in CI.
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        previous = ctypes.c_int()
        self.assertEqual(prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(prctl, 36, previous.value, 0, 0, 0)
        worker = subprocess.Popen([sys.executable, "-c", code, str(self.root)], stdin=subprocess.DEVNULL)
        self.addCleanup(worker.wait, 5)
        self.addCleanup(lambda: worker.kill() if worker.poll() is None else None)
        self.await_condition(lambda: (self.cwd / "descendant").exists())
        descendant = int((self.cwd / "descendant").read_text())
        descendant_identity = identity(descendant)
        self.assertIsNotNone(descendant_identity)
        saved = json.loads(self.jobs.running()[0]["process"])
        os.kill(saved["pid"], signal.SIGSTOP)
        worker.kill()
        worker.wait(timeout=5)
        os.kill(saved["pid"], signal.SIGKILL)
        os.waitpid(saved["pid"], 0)

        def reap_descendant():
            if identity(descendant) == descendant_identity:
                os.kill(descendant, signal.SIGKILL)
                os.waitpid(descendant, 0)

        self.addCleanup(reap_descendant)
        group = self.root / dispatcher.UNIT
        group.mkdir()
        (self.root / "cgroup.controllers").touch()
        events = group / "cgroup.events"
        events.write_text("populated 1\nfrozen 0\n")
        log_dir = self.jobs.logs / ident
        boundary = log_dir / "boundary.json"
        boundary.write_text(json.dumps({"group": "/" + group.name,
            "device": group.stat().st_dev, "inode": group.stat().st_ino, "root_inode": self.root.stat().st_ino}))
        boundary.chmod(0o600)
        later = self.submit("echo fresh >> count", "after-loss")
        reused = {**saved, "start": saved["start"] + 1}
        with (patch.object(dispatcher, "CGROUP_ROOT", self.root),
              patch.object(dispatcher, "identity", side_effect=lambda pid: reused if pid == saved["pid"] else identity(pid))):
            run_pending(self.jobs, enabled=lambda: True)
            self.assertEqual(self.status(ident)["state"], "INTERRUPTED")
            self.assertFalse(reconcile(self.jobs, self.actor, ident)["owner_observed"])
            self.assertEqual(self.status(later)["state"], "QUEUED")
            with self.assertRaisesRegex(RuntimeError, "unconfirmed cleanup"):
                service.idle_jobs()
            self.assertIsNotNone(identity(descendant))
            reap_descendant()
            events.write_text("populated 0\nfrozen 0\n")
            run_pending(self.jobs, enabled=lambda: True)
            service.idle_jobs()
            status = self.status(ident)
            self.assertEqual((status["state"], status["cleanup"], status["exit_code"], status["effects"]),
                             ("INTERRUPTED", "confirmed", None, "verification_required"))
            self.assertEqual(self.status(later)["state"], "SUCCEEDED")
            self.assertEqual((self.cwd / "count").read_text(), "launched\nfresh\n")

    def test_new_boot_reconciles_previous_generation_without_a_boundary(self):
        ident = self.submit(["false"], "old-boot")
        self.jobs.claim()
        saved = {**identity(os.getpid()), "boot": "old-boot-fixture"}
        self.jobs.attach(ident, saved, str(self.cwd))
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual((self.status(ident)["state"], self.status(ident)["cleanup"]),
                         ("INTERRUPTED", "boot_changed"))

    def test_revocation_during_boundary_capture_keeps_command_unstarted(self):
        ident = self.submit("printf launched > count", "revoked-before-start")
        enabled = threading.Event()
        enabled.set()
        with patch.object(dispatcher, "record_boundary", side_effect=lambda *_: enabled.clear()):
            run_pending(self.jobs, enabled=enabled.is_set)
        self.assertFalse((self.cwd / "count").exists())
        self.assertEqual((self.status(ident)["state"], self.status(ident)["cleanup"]),
                         ("INTERRUPTED", "not_started"))

    def test_checkout_existing_git_worktree_uses_same_runner(self):
        ident = self.submit("git init -q && git status --porcelain && printf dirty > untracked", "one")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["state"], "SUCCEEDED")
        later = self.submit(["git", "status", "--porcelain"], "two")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.jobs.evidence(self.actor, later, "stdout", 0, 100)["log"]["text"], "?? untracked\n")

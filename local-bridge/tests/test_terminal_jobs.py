import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from project_os_bridge.artifacts import Artifacts
from project_os_bridge.core import Jobs, LOG_LIMIT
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

    def test_checkout_existing_git_worktree_uses_same_runner(self):
        ident = self.submit("git init -q && git status --porcelain && printf dirty > untracked", "one")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["state"], "SUCCEEDED")
        later = self.submit(["git", "status", "--porcelain"], "two")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.jobs.evidence(self.actor, later, "stdout", 0, 100)["log"]["text"], "?? untracked\n")

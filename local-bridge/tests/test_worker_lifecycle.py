"""Lifecycle tests for the actual HTTP worker orchestration."""
import sqlite3
import threading
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from project_os_bridge.authenticated import WorkerFailure, exclusive_http_service, serve_with_worker
from project_os_bridge.core import Jobs
from project_os_bridge.worker import poll_stop


class FakeServer:
    def __init__(self):
        self.should_exit = False
        self.started = False
        self.entered = threading.Event()

    def run(self):
        self.started = True
        self.entered.set()
        # Bounded wait for the worker to request shutdown.
        import time
        deadline = time.monotonic() + 3
        while not self.should_exit and time.monotonic() < deadline:
            time.sleep(0.005)
        if not self.should_exit:
            raise AssertionError("HTTP server did not receive shutdown request")


class WorkerLifecycleTests(unittest.TestCase):
    def test_infrastructure_failure_stops_http_and_fails(self):
        server = FakeServer()
        verifier = Mock()
        verifier.enabled.return_value = True
        with patch("project_os_bridge.authenticated.run_pending", side_effect=OSError("private fixture path")):
            with self.assertRaisesRegex(WorkerFailure, "^BRIDGE_OR_WORKER_UNAVAILABLE$") as failure:
                serve_with_worker(server, Mock(), verifier, readiness=lambda: None)
        self.assertEqual((failure.exception.phase, failure.exception.kind), ("dispatch", "io"))
        self.assertTrue(server.should_exit)

    def test_busy_poll_is_bounded_and_never_masks_other_database_errors(self):
        jobs = Mock()
        error = sqlite3.OperationalError("private path")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        jobs.cancellation_requested.side_effect = error
        with patch("project_os_bridge.worker.time.monotonic", side_effect=[1, 10]):
            self.assertEqual(poll_stop(jobs, "test", lambda: True, None), (None, 1))
            with self.assertRaises(sqlite3.OperationalError):
                poll_stop(jobs, "test", lambda: True, 1)
        error.sqlite_errorcode = sqlite3.SQLITE_READONLY
        with self.assertRaises(sqlite3.OperationalError):
            poll_stop(jobs, "test", lambda: True, None)

    def test_busy_worker_reconciles_next_pass_without_http_exit_or_log_flood(self):
        import io

        server = FakeServer()
        error = sqlite3.OperationalError("private path")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        attempts = iter([error, error, None])

        def drain(*args, **kwargs):
            self.assertFalse(server.should_exit)
            if exc := next(attempts):
                raise exc
            server.should_exit = True

        with patch("project_os_bridge.authenticated.run_pending", side_effect=drain) as dispatch, \
                patch("sys.stderr", new_callable=io.StringIO) as log:
            serve_with_worker(server, Mock(), Mock(), readiness=lambda: None)
        self.assertEqual(dispatch.call_count, 3)
        self.assertEqual(log.getvalue(), "BRIDGE_WORKER_FAILURE phase=dispatch kind=sqlite_busy\n")

    def test_failure_category_never_carries_exception_text(self):
        for cause, kind in ((sqlite3.DatabaseError("private path"), "database"),
                            (RuntimeError("private path"), "internal")):
            server = FakeServer()
            with patch("project_os_bridge.authenticated.run_pending", side_effect=cause):
                with self.assertRaises(WorkerFailure) as failure:
                    serve_with_worker(server, Mock(), Mock(), readiness=lambda: None)
            self.assertTrue(server.should_exit)
            self.assertEqual(vars(failure.exception), {"phase": "dispatch", "kind": kind})
            self.assertNotIn("private", str(failure.exception))

    def test_normal_shutdown_waits_for_inflight_cleanup(self):
        entered, release, cleaned = (threading.Event() for _ in range(3))
        verifier = Mock()
        verifier.enabled.return_value = True
        server = Mock(started=False, should_exit=False)
        def drain(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError("cleanup not released")
            cleaned.set()
        def serve():
            server.started = True
            if not entered.wait(3):
                raise AssertionError("worker not started")
            release.set()
        server.run.side_effect = serve
        with patch("project_os_bridge.authenticated.run_pending", side_effect=drain):
            serve_with_worker(server, Mock(), verifier, readiness=lambda: None)
        self.assertTrue(cleaned.is_set())


    def test_startup_failure_never_dispatches(self):
        server = Mock(started=False, should_exit=False)
        verifier = Mock()
        verifier.enabled.return_value = True
        with patch("project_os_bridge.authenticated.run_pending") as drain:
            with self.assertRaisesRegex(RuntimeError, "BRIDGE_OR_WORKER_UNAVAILABLE"):
                serve_with_worker(server, Mock(), verifier, readiness=lambda: None)
            drain.assert_not_called()


    def test_exclusive_http_lock_released_on_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with exclusive_http_service(root):
                with self.assertRaises(BlockingIOError):
                    with exclusive_http_service(root):
                        self.fail("Second HTTP process admitted")
            with exclusive_http_service(root):
                self.assertTrue((root / "http-service.lock").is_file())

    def test_unsafe_http_lock_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "sentinel"
            target.write_text("unchanged")
            (root / "http-service.lock").symlink_to(target)
            with self.assertRaises(OSError):
                with exclusive_http_service(root):
                    self.fail("Symlink accepted")
            self.assertEqual(target.read_text(), "unchanged")

    def test_real_uvicorn_port_conflict_preserves_queue(self):
        import socket
        import uvicorn
        from starlette.applications import Starlette
        with tempfile.TemporaryDirectory() as folder, socket.socket() as listener:
            root = Path(folder).resolve()
            jobs = Jobs(root)
            job = jobs.submit("test", ["true"], str(root), "port-conflict")["job_id"]
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            server = uvicorn.Server(uvicorn.Config(Starlette(), host="127.0.0.1",
                                    port=listener.getsockname()[1], lifespan="off", log_config=None))
            verifier = Mock()
            verifier.enabled.return_value = True
            with patch("project_os_bridge.authenticated.run_pending") as drain:
                with self.assertRaises((SystemExit, RuntimeError)):
                    serve_with_worker(server, jobs, verifier, readiness=lambda: None)
                drain.assert_not_called()
            self.assertFalse(server.started)
            self.assertEqual(jobs.get("test", job)["state"], "QUEUED")

    def test_real_uvicorn_worker_failure_requests_shutdown(self):
        import uvicorn
        from starlette.applications import Starlette
        server = uvicorn.Server(uvicorn.Config(Starlette(), host="127.0.0.1",
                                port=0, lifespan="off", log_config=None))
        verifier = Mock()
        verifier.enabled.return_value = True
        # Bound this loopback-only regression test even if shutdown propagation breaks.
        watchdog = threading.Timer(5, lambda: setattr(server, "should_exit", True))
        watchdog.start()
        try:
            with patch("project_os_bridge.authenticated.run_pending",
                       side_effect=OSError("synthetic failure")) as drain:
                with self.assertRaisesRegex(RuntimeError, "BRIDGE_OR_WORKER_UNAVAILABLE"):
                    serve_with_worker(server, Mock(), verifier, readiness=lambda: None)
                drain.assert_called_once()
            self.assertTrue(server.started)
            self.assertTrue(server.should_exit)
        finally:
            watchdog.cancel()
            watchdog.join()

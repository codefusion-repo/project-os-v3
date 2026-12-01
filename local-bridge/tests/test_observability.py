import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from project_os_bridge.core import Jobs, Policy
from project_os_bridge.observability import list_authorized, wait_for_job, measure_wait, WAIT_LIMIT_SECONDS, MEASUREMENT_SECONDS


class BrowserObservationTests(unittest.TestCase):
    def test_receipt_requires_current_instance_and_authority(self):
        import json
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        from project_os_bridge.observability import record_browser_connection, browser_connection
        from project_os_bridge.maintenance import save
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "state"
            service = root / "service"
            state.mkdir(mode=0o700)
            service.mkdir(mode=0o700)
            marker = state / "allow-authenticated-probe"
            marker.touch(mode=0o600)
            runtime = {"tunnel": "fixture", "tunnel_id": "fixture", "image": None, "github_projects": {}}
            save(service / "runtime.json", runtime)
            verifier = SimpleNamespace(state_dir=state, issuer="fixture", resource="fixture",
                                       subject="fixture", client_id="fixture", enabled=marker.exists)
            invocation = "a" * 32
            def systemctl(*args, **kwargs):
                return SimpleNamespace(returncode=0, stdout="active" if "--property=ActiveState" in args else invocation)
            with patch.dict(os.environ, {"INVOCATION_ID": invocation}), \
                 patch("project_os_bridge.lifecycle.systemctl", side_effect=systemctl):
                record_browser_connection(verifier)
                self.assertIsNotNone(browser_connection(verifier))
                invocation = "b" * 32
                self.assertIsNone(browser_connection(verifier))
                invocation = "a" * 32
                verifier.subject = "other"
                self.assertIsNone(browser_connection(verifier))
                verifier.subject = "fixture"
                save(service / "runtime.json", {**runtime, "tunnel_id": "different"})
                self.assertIsNone(browser_connection(verifier))
                save(service / "runtime.json", runtime)
                marker.unlink()
                self.assertIsNone(browser_connection(verifier))
                marker.touch(mode=0o600)
                self.assertIsNone(browser_connection(verifier))


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.jobs = Jobs(self.root, Policy([(a, op, "disposable")
            for a in ("alice", "bob") for op in ("submit", "read", "cancel")]))
        self.access = Mock(return_value=None)
        self.check = Mock()

    def test_filters_and_pagination_without_other_principal(self):
        ids = [self.jobs.submit("alice", "disposable", "probe_check", str(i)) for i in range(3)]
        other = self.jobs.submit("bob", "disposable", "probe_check", "other")
        self.jobs.cancel("alice", ids[0])
        first = list_authorized(self.jobs, "alice", self.access, self.check, limit=1)
        second = list_authorized(self.jobs, "alice", self.access, self.check,
                                 cursor=first["next_cursor"], limit=2)
        self.assertEqual({row["id"] for row in first["jobs"] + second["jobs"]}, set(ids))
        self.assertNotIn(other, str(first) + str(second))
        self.assertIsNone(second["next_cursor"])
        cancelled = list_authorized(self.jobs, "alice", self.access, self.check, state="CANCELLED")
        self.assertEqual([row["id"] for row in cancelled["jobs"]], [ids[0]])
        self.assertEqual(list_authorized(self.jobs, "alice", self.access, self.check,
                                        project="unrelated")["jobs"], [])
        self.assertEqual(list_authorized(self.jobs, "alice", self.access, self.check,
                                        since="2099-01-01T00:00:00+00:00")["jobs"], [])

    def test_revocation_on_return(self):
        self.jobs.submit("alice", "disposable", "probe_check", "one")
        self.access.side_effect = [None, PermissionError("DENIED")]
        with self.assertRaises(PermissionError):
            list_authorized(self.jobs, "alice", self.access, self.check)

    def test_wait_no_mutation_and_terminal(self):
        ident = self.jobs.submit("alice", "disposable", "probe_check", "wait")
        read = lambda: self.jobs.get("alice", ident)
        result = asyncio.run(wait_for_job(read, self.check, 0, max_seconds=WAIT_LIMIT_SECONDS))
        self.assertTrue(result["wait_expired"])
        self.assertEqual(WAIT_LIMIT_SECONDS, 90)
        with self.assertRaisesRegex(ValueError, "WAIT_DURATION_UNAVAILABLE"):
            asyncio.run(wait_for_job(read, self.check, 91, max_seconds=WAIT_LIMIT_SECONDS))
        expired = asyncio.run(wait_for_job(read, self.check, 1, max_seconds=WAIT_LIMIT_SECONDS))
        self.assertTrue(expired["wait_expired"])
        self.assertEqual(expired["job"]["state"], "QUEUED")
        self.assertEqual(read()["state"], "QUEUED")
        self.jobs.cancel("alice", ident)
        result = asyncio.run(wait_for_job(read, self.check, 90, max_seconds=WAIT_LIMIT_SECONDS))
        self.assertTrue(result["terminal"])
        self.assertFalse(result["wait_expired"])

    def test_extended_measurement_admission_without_sleep(self):
        self.assertEqual(MEASUREMENT_SECONDS,
                         (1, 5, 15, 30, 45, 60, 90, 120, 180, 240, 300, 450, 600))
        for seconds in (90, 120, 180, 240, 300, 450, 600):
            check = Mock(side_effect=PermissionError("DENIED"))
            with self.assertRaises(PermissionError):
                asyncio.run(measure_wait(seconds, check))
            check.assert_called_once()
        for seconds in (0, 61, 601, True):
            check = Mock()
            with self.assertRaisesRegex(ValueError, "INVALID_MEASUREMENT_DURATION"):
                asyncio.run(measure_wait(seconds, check))
            check.assert_not_called()

    def test_measurement_and_worker_progress(self):
        async def scenario():
            job = self.jobs.submit("alice", "disposable", "probe_check", "async")
            async def finish():
                await asyncio.sleep(0.05)
                await asyncio.to_thread(self.jobs.cancel, "alice", job)
            task = asyncio.create_task(finish())
            result = await wait_for_job(lambda: self.jobs.get("alice", job), self.check,
                                        2, max_seconds=WAIT_LIMIT_SECONDS)
            await task
            self.assertTrue(result["terminal"])
            observed = await measure_wait(1, self.check)
            self.assertGreaterEqual(observed["server_elapsed_seconds"], 1)
            self.assertFalse(observed["job_created"])
        asyncio.run(scenario())

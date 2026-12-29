"""Local QA uses the existing Job admission and only reports verified files."""
from contextlib import nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import android_sessions as sessions
from project_os_bridge.core import Jobs


class AndroidSessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "state"
        self.root.mkdir(mode=0o700)
        self.queue = Jobs(self.root)
        self.actor = "owner"
        self.verifier = Mock(subject=self.actor, state_dir=self.root)
        self.verifier.access_stamp.return_value = 1
        self.maintenance = Mock(root=self.root, kit=self.root)
        self.maintenance.locked.return_value = nullcontext()
        self.maintenance.current.return_value = None
        for stub in (patch.dict(os.environ, {}, clear=True),
                     patch.object(sessions, "pin_target", side_effect=lambda t: t),
                     patch.object(sessions, "prepared_unit"),
                     patch.object(sessions, "snapshot", return_value=dict(active="active", pending_job=False))):
            stub.start()
            self.addCleanup(stub.stop)

    def start(self, device="usb", package="org.example.app", seconds=30):
        return sessions.start(self.verifier, self.maintenance, device, package, seconds)

    def test_tui_uses_fixed_recording_and_only_the_selected_target(self):
        for device, key in (("usb", "usb_id"), ("emulator", "emulator")):
            job = self.start(device)
            self.assertEqual(job["state"], "QUEUED")
            self.assertEqual(sessions.recent(self.queue, self.actor)["active"], [
                dict(job_id=job["job_id"], package="org.example.app", state="QUEUED")])
            self.assertFalse(sessions.recent(self.queue, "other")["active"])
            claimed = self.queue.claim()
            data = json.loads(claimed["input"])
            self.assertEqual(data["android_qa"], {
                key: "auto", "package": "org.example.app",
                "actions": {"installed": {"action": "record", "seconds": 30}}})
            self.assertEqual(data["argv"][1:], ["-IB", str(self.root / "tools/qa_android.py"), "--record"])
            self.assertNotIn("visual", data)
            self.queue.finish(job["job_id"], "SUCCEEDED", cleanup="confirmed", exit_code=0)

    @unittest.skipIf(os.getuid() == 0, "Local administration requires a regular user")
    def test_admin_routes_local_session_and_requests_integrity_check(self):
        from project_os_bridge import admin
        self.addCleanup(os.umask, os.umask(0o077))

        def invoke(*args):
            output = io.StringIO()
            with patch.object(sys, "argv", ["admin", "--root", str(self.root.parent), *args]), \
                    patch.object(admin, "Maintenance", return_value=self.maintenance), \
                    patch("project_os_bridge.workos_auth.load_config", return_value=self.verifier), \
                    redirect_stdout(output):
                admin.main()
            return json.loads(output.getvalue())

        job = invoke("qa-record", "usb", "org.example.app", "30")
        self.assertEqual(invoke("qa-recent")["active"][0]["job_id"], job["job_id"])
        self.assertEqual(invoke("qa-record", "usb", "org.bad app", "30")["error"], "ANDROID_INVALID_SESSION")
        self.queue.claim()
        self.queue.finish(job["job_id"], "SUCCEEDED", cleanup="confirmed", exit_code=0)
        with patch.object(sessions, "summary", return_value={"unverified": True}) as summary:
            result = invoke("jobs", "--job", job["job_id"], "--stream", "stdout")
            self.assertTrue(result["recording"]["unverified"])
            self.assertTrue(summary.call_args.kwargs["verify"])

    def test_helper_job_uses_the_same_queue_without_a_recording_or_arbitrary_package(self):
        job = sessions.setup_helper(self.verifier, self.maintenance, "emulator")
        self.assertEqual(job["label"], "QA Android · dev.luchtar.window")
        payload = json.loads(self.queue.claim()["input"])
        self.assertEqual(payload["android_qa"], dict(package="dev.luchtar.window", emulator="auto",
                                                     actions={"installed": {"action": "setup_helper"}}))
        self.assertEqual(payload["argv"][-1], "--helper-result")
        with patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE="fixture"):
            with self.assertRaises(ValueError):
                sessions.setup_helper(self.verifier, self.maintenance, "usb")

    def test_inactive_or_invalid_session_cannot_be_queued(self):
        for kwargs in ({"device": "other"}, {"seconds": 121}, {"seconds": 4},
                       {"package": "org.bad\nname"}, {"package": "dev.luchtar.window"}):
            with self.assertRaises(ValueError):
                self.start(**kwargs)
        with patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE="fixture"):
            with self.assertRaises(ValueError):
                self.start()
        self.maintenance.current.return_value = {"state": "RUNNING"}
        with self.assertRaisesRegex(ValueError, "MAINTENANCE"):
            self.start()
        self.maintenance.current.return_value = None
        self.verifier.access_stamp.side_effect = [1, 1, 1, None]
        with self.assertRaisesRegex(ValueError, "ANDROID_INACTIVE"):
            self.start()
        self.assertFalse(self.queue.list(self.actor, {}, None, 10)["jobs"])

    def test_private_summary_rechecks_hashes_and_handles_legacy_without_guessing_coverage(self):
        ident = self.start()["job_id"]
        self.queue.claim()
        self.queue.finish(ident, "SUCCEEDED", cleanup="confirmed", exit_code=0)
        job = self.queue.get(self.actor, ident)
        folder = self.queue.logs / ident / "android-qa"
        folder.mkdir(parents=True, mode=0o700)
        hashes = {}
        for name in ("video.mp4", "video.srt", "logcat.jsonl"):
            path = folder / name
            path.touch(mode=0o600)
            path.write_bytes(b"private sample")
            hashes[name] = sessions.digest(path)
        path = folder / "session.json"
        path.touch(mode=0o600)
        manifest = dict(app=dict(package="org.example.app"), elapsed_ms=30020, duration_ms=7000,
                        events=3, sha256=hashes)
        path.write_text(json.dumps(manifest))
        self.assertNotIn("requested_ms", sessions.summary(self.queue, job, verify=True))
        manifest.update(requested_ms=30000, events_after_video=2)
        path.write_text(json.dumps(manifest))
        self.assertFalse(sessions.recent(self.queue, "other")["sessions"])
        recent = sessions.recent(self.queue, self.actor)["sessions"][0]
        self.assertNotIn("folder", recent)
        self.assertEqual(recent["events_after_video"], 2)
        self.assertEqual(sessions.summary(self.queue, job, verify=True)["folder"], str(folder))
        path.write_text(json.dumps(dict(manifest, events_after_video=4)))
        self.assertEqual(sessions.summary(self.queue, job, verify=True), {"unverified": True})
        path.write_text(json.dumps(manifest))
        (folder / "video.mp4").write_bytes(b"changed")
        self.assertEqual(sessions.summary(self.queue, job, verify=True), {"unverified": True})
        path.unlink()
        path.symlink_to(folder / "video.srt")
        self.assertEqual(sessions.summary(self.queue, job, verify=True), {"unverified": True})
        self.assertFalse(sessions.recent(self.queue, self.actor)["sessions"])

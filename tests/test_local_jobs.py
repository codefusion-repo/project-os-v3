"""Exercise terminal Jobs with the UI runtime, no service or browser credentials."""
from contextlib import chdir, nullcontext, redirect_stderr, redirect_stdout
import base64
import hashlib
import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_select import selector


class LocalJobs(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.home / ".project-os-bridge"
        source = Path(__file__).resolve().parents[1] / "local-bridge/src"
        self.enterContext(patch.object(sys, "path", [str(source), *sys.path]))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}, clear=True))
        self.enterContext(chdir(self.home))
        self.enterContext(patch("project_os_bridge.job_cli.exclusive_lifecycle", nullcontext))
        self.addCleanup(os.umask, os.umask(0o077))

    def call(self, *args, data=b"", error=None, local=True):
        from project_os_bridge import admin

        argv = ["admin", "--root", str(self.root)]
        if local:
            argv.append("--local-only")
        argv.extend(["terminal-jobs", *args])
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", argv), patch("sys.stdin") as stdin, \
                redirect_stdout(out), redirect_stderr(err):
            stdin.buffer.read.return_value = data
            if error:
                with self.assertRaises(SystemExit):
                    admin.main()
                self.assertIn(error, err.getvalue())
                self.assertEqual(out.getvalue(), "")
                return
            admin.main()
        return json.loads(out.getvalue())

    def test_standalone_queue_reuses_input_and_preserves_evidence(self):
        self.assertEqual(self.call("list")["jobs"], [])
        args = ["submit", "--key", "unique", "--label", "smoke", "--stdin", "--", "/bin/cat"]
        job = self.call(*args, data=b"sample")
        ident = job["job_id"]
        self.assertEqual(job["state"], "QUEUED")
        self.assertEqual(self.call(*args, data=b"sample")["job_id"], ident)
        self.call(*args, data=b"other", error="REQUEST_KEY_CONFLICT")
        self.assertFalse(self.call("status", ident)["terminal"])
        self.assertFalse(self.call("run")["pending"])
        done = self.call("status", ident, "--wait", "1")
        self.assertEqual((done["state"], done["cleanup"], done["wait_expired"]), ("SUCCEEDED", "confirmed", False))
        self.assertEqual(self.call("list", "--label", "smoke")["jobs"][0]["job_id"], ident)
        page = self.call("evidence", ident, "--stream", "stdout", "--limit", "3")["log"]
        self.assertEqual(page["text"], "sam")
        self.assertTrue(page["has_more"])
        self.assertEqual(self.call("evidence", ident, "--stream", "stdout", "--cursor", "3")["log"]["text"], "ple")
        self.assertTrue(self.call(*args, data=b"sample")["reused"])
        source = self.home / "sample.txt"
        source.write_bytes(b"sample")
        ref = self.call("register-artifact", ident, "sample.txt")["artifact_id"]
        source.unlink()
        self.assertEqual(self.call("evidence", ident)["artifacts"][0]["artifact_id"], ref)
        self.assertTrue(self.call("get-artifact", ref)["verified"])
        page = self.call("get-artifact", ref, "--cursor", "0", "--limit", "3")
        self.assertEqual(page["page"]["bytes_base64"], "c2Ft")
        self.assertFalse(page["verified"])
        self.assertFalse(self.root.exists())

    def test_standalone_child_reuses_the_pinned_loader(self):
        provider = selector.load_tool("provider_setup")
        package = self.home / "local-bridge/src/project_os_bridge"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "parent.py").write_text(
            "import json\nprint(json.dumps(__loader__.module_command('project_os_bridge.child')))\n")
        child = package / "child.py"
        child.write_text("print('reviewed')\n")

        def git(*args):
            return subprocess.check_output(["git", *args], text=True).strip()

        git("init", "-q")
        git("add", "local-bridge")
        git("-c", "user.name=Demo", "-c", "user.email=demo@example.invalid", "commit", "-qm", "fixture")
        revision = git("rev-parse", "HEAD")
        git("update-ref", "refs/project-os/installed-v1", revision)
        parent = provider.local_source_command(self.home, revision, "project_os_bridge.parent", sys.executable)
        command = json.loads(subprocess.check_output(parent))
        child.write_text("print('unreviewed')\n")
        self.assertEqual(subprocess.check_output(command), b"reviewed\n")
        git("update-ref", "-d", "refs/project-os/installed-v1")
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)

    def test_visual_plan_round_trip_in_the_local_queue(self):
        from project_os_bridge import visual_plan

        source = Path(__file__).resolve().parents[1] / "local-bridge/src"
        target = source.parent / "tests/visual_target.py"
        # This test checkout has neither an installed wheel nor the managed Git ref.
        def launch(module):
            return [sys.executable, "-IB", "-c", f"import sys,runpy; sys.path.insert(0,{str(source)!r}); "
                    f"runpy.run_module({module!r}, run_name='__main__')"]

        producer = [sys.executable, "-IB", "-c", f"import sys,runpy; sys.path.insert(0,{str(source)!r}); "
                    f"runpy.run_path({str(target)!r}, run_name='__main__')", "--game"]
        args = ("submit", "--key", "vision", "--visual-plan", "frames", "--", *producer)
        plan = b'[{"playback":{"action":"step","ticks":3}},{"gesture":{"start":{"x":10,"y":20}}}]'
        with patch.object(visual_plan.__spec__.loader, "module_command", launch, create=True):
            ident = self.call(*args, data=plan)["job_id"]
            self.call("run")
            self.assertTrue(self.call(*args, data=plan)["reused"])
            self.call(*args, data=b"[]", error="REQUEST_KEY_CONFLICT")
        result = self.call("evidence", ident, "--stream", "stdout")
        self.assertEqual((result["state"], result["cleanup"]), ("SUCCEEDED", "confirmed"))
        rows = [json.loads(line) for line in result["log"]["text"].splitlines()]
        self.assertEqual([row["clock"]["tick"] for row in rows], [0, 3, 3])
        for row in rows:
            path = self.home / "frames" / row["name"]
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row["sha256"])
            self.assertNotIn("png_base64", row)
        art = self.call("register-artifact", ident, "frames/02.png")
        self.assertEqual(art["sha256"], rows[-1]["sha256"])
        self.assertTrue(self.call("get-artifact", art["artifact_id"])["verified"])

    def test_visual_plan_rejects_invalid_actions_before_starting(self):
        args = ("submit", "--key", "vision", "--visual-plan")
        for data in (b"{}", b"[{}," + b"{}," * 31 + b"{}]", b'[{"playback":{"action":"step","ticks":0}}]',
                     b'[{"gesture":{"frame_id":"fake","start":{"x":0,"y":0}}}]',
                     b'[{"gesture":{"start":{"x":1001,"y":10}}}]', b'[{"gesture":{"start":{"x":true,"y":1}}}]'):
            self.call(*args, "frames", "--", "false", data=data, error="INVALID_VISUAL_PLAN")
        self.call(*args, "../frames", "--", "false", data=b"[]", error="INVALID_VISUAL_DIRECTORY")
        self.call(*args, "frames", "--", "false", data=b'[{"playback":{"action":"resume","ticks":2}}]',
                  error="VISUAL_INVALID_PLAYBACK")
        self.assertEqual(self.call("list")["jobs"], [])

    def test_lost_visual_feedback_keeps_the_first_frame_without_replaying_the_gesture(self):
        from project_os_bridge import visual_plan

        source = Path(__file__).resolve().parents[1] / "local-bridge"
        producer = f"""
import sys
from pathlib import Path
sys.path[:0] = [{str(source / 'src')!r}, {str(source / 'tests')!r}]
from visual_target import Target, serve_visual
effect = Path("effect")
def apply(gesture):
    with effect.open("a") as output:
        output.write("tap")
serve_visual(Target().capture, apply, lambda: not effect.exists())
"""
        steps = visual_plan.parse_plan("frames", b'[{"gesture":{"start":{"x":10,"y":20}}}]')
        with self.assertRaisesRegex(ValueError, "VISUAL_UNCONFIRMED"), redirect_stdout(io.StringIO()):
            visual_plan.run("frames", [sys.executable, "-IB", "-c", producer], steps)
        self.assertEqual((self.home / "effect").read_text(), "tap")
        self.assertEqual([p.name for p in (self.home / "frames").iterdir()], ["00.png"])

    def test_visual_failure_preserves_existing_output_and_never_retries(self):
        from project_os_bridge import visual_plan

        dest = self.home / "frames"
        dest.symlink_to(self.home)
        producer = [sys.executable, "-c", "open('started', 'a').write('1')"]
        with self.assertRaises(FileExistsError):
            visual_plan.run("frames", producer, [])
        self.assertFalse((self.home / "started").exists())
        with self.assertRaisesRegex(ValueError, "VISUAL_UNCONFIRMED"):
            visual_plan.run("another", producer, [])
        self.assertEqual((self.home / "started").read_text(), "1")

    def test_resume_artifact_from_private_listing_after_restart(self):
        ident = self.call("submit", "--key", "bundle", "--", "/bin/true")["job_id"]
        other = self.call("submit", "--key", "other", "--", "/bin/true")["job_id"]
        self.call("run")
        data = bytes(range(256)) * 211
        source = self.home / "demo.aab"
        source.write_bytes(data)
        register = ("register-artifact", ident, source.name, "--label", "build")
        ref = self.call(*register)["artifact_id"]
        self.assertEqual(self.call(*register)["artifact_id"], ref)
        source.unlink()
        digest = hashlib.sha256(data).hexdigest()
        refs = [{"artifact_id": ref, "name": source.name, "label": "build", "size": len(data), "sha256": digest}]
        self.assertEqual(self.call("list-artifacts", ident), {"job_id": ident, "artifacts": refs})
        self.assertEqual(self.call("evidence", ident)["artifacts"], refs)
        self.assertEqual(self.call("list-artifacts", other)["artifacts"], [])
        # Each call reopens the queue. Resume using only the ID and last confirmed offset.
        recovered = bytearray()
        while True:
            part = self.call("get-artifact", ref, "--cursor", str(len(recovered)))
            self.assertFalse(part["verified"])
            page = part["page"]
            self.assertEqual(page["cursor"], len(recovered))
            recovered.extend(base64.b64decode(page["bytes_base64"], validate=True))
            self.assertEqual(page["next_cursor"], len(recovered))
            if not page["has_more"]:
                break
            self.assertGreater(len(page["bytes_base64"]), 0)
        self.assertEqual(len(recovered), refs[0]["size"])
        self.assertEqual(hashlib.sha256(recovered).hexdigest(), digest)
        self.assertTrue(self.call("get-artifact", ref)["verified"])

    def test_standalone_monitor_shares_cli_status_without_a_browser_or_service(self):
        from project_os_bridge import admin
        with patch.dict(os.environ, LUCHTAR_TERMINAL_AGENT="codex"):
            job = self.call("submit", "--key", "demo", "--", "/bin/true")
        self.assertEqual((job["agent"], job["agent_source"]), ("codex", "declared"))
        retry = self.call("submit", "--key", "demo", "--agent", "agy", "--", "/bin/true")
        self.assertEqual((retry["agent"], retry["reused"]), ("codex", True))
        self.assertEqual(job["origin"], "local")
        self.assertEqual(self.call("list", "--origin", "local")["jobs"][0]["job_id"], job["job_id"])
        self.assertEqual(self.call("list", "--agent", "agy")["jobs"], [])
        prefix = ["admin", "--root", str(self.root), "--local-only", "jobs"]
        for flags in (["--snapshot", "--page"], ["--job", job["job_id"]]):
            out = io.StringIO()
            with patch.object(sys, "argv", prefix + flags), patch("sys.stdin", io.StringIO('{"origin":"local"}')), \
                    patch.object(admin, "exclusive_lifecycle", nullcontext), redirect_stdout(out):
                admin.main()
            self.assertIn(job["job_id"], out.getvalue())
        self.assertFalse(self.root.exists())

    def test_invalid_initial_job_and_timeout_then_failure(self):
        self.call("submit", "--key", "bad key", "--", "/bin/true", error="INVALID_REQUEST_KEY")
        self.assertFalse((self.home / ".luchtar-memory").exists())
        args = ("submit", "--key", "failure", "--", "/bin/false")
        ident = self.call(*args)["job_id"]
        waiting = self.call("status", ident, "--wait", "1")
        self.assertTrue(waiting["wait_expired"])
        self.assertFalse(waiting["terminal"])
        self.assertEqual(self.call(*args)["job_id"], ident)
        self.call("run")
        failed = self.call("status", ident)
        self.assertEqual((failed["state"], failed["exit_code"], failed["cleanup"]), ("FAILED", 1, "confirmed"))
        self.assertEqual(len(self.call("list")["jobs"]), 1)

    def test_restart_consumes_only_pending_work_and_never_replays_a_claim(self):
        from project_os_bridge.core import Jobs
        from project_os_bridge.memory_local import LOCAL, local_state

        args = ("submit", "--key", "interrupted", "--", "/bin/touch", "should-not-exist")
        first = self.call(*args)["job_id"]
        self.assertEqual(Jobs(local_state()).claim()["id"], first)
        folder = self.home / "new"
        next_id = self.call("submit", "--key", "pending", "--cwd", str(folder), "--create-cwd",
                            "--", "/bin/echo", "recovered")["job_id"]
        self.assertFalse(folder.exists())
        self.call("run")
        observed = self.call("reconcile", first)
        self.assertEqual((observed["state"], observed["cleanup"]), ("INTERRUPTED", "not_started"))
        self.assertEqual(self.call(*args)["job_id"], first)
        self.assertFalse((self.home / "should-not-exist").exists())
        self.assertEqual(Jobs(local_state()).get(LOCAL, next_id)["state"], "SUCCEEDED")
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.call("evidence", next_id, "--stream", "stdout")["log"]["text"], "recovered\n")

    def test_cancel_conflict_paging_and_adoption(self):
        from project_os_bridge.memory_local import adopt_projects

        first, last = [self.call("submit", "--key", key, "--", "/bin/true")["job_id"] for key in ("one", "two")]
        with self.assertRaises(RuntimeError):
            adopt_projects(self.home / "destination", "owner")
        page = self.call("list", "--limit", "1")
        self.assertEqual(page["jobs"][0]["job_id"], last)
        self.assertEqual(self.call("list", "--cursor", str(page["next_cursor"]))["jobs"][0]["job_id"], first)
        self.assertEqual(self.call("cancel", first)["state"], "CANCELLED")
        self.assertEqual(self.call("reconcile", first)["state"], "CANCELLED")
        self.call("run")
        self.assertEqual(self.call("status", first)["cleanup"], "not_started")
        self.assertEqual(self.call("status", last)["exit_code"], 0)

    def test_nested_commands_partial_instance_and_oversized_input_fail_closed(self):
        args = ("submit", "--key", "sample", "--stdin", "--", "/bin/true")
        with patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE="fixture"):
            self.call(*args, error="NESTED_JOB_CLI")
        self.call(*args, data=b"x" * 16385, error="STDIN_LIMIT")
        self.root.mkdir(mode=0o700)
        self.call(*args, error="INSTANCE_CHANGED")
        self.call("run", local=False, error="INSTANCE_OWNS_WORKER")
        self.assertFalse((self.home / ".luchtar-memory").exists())

    def test_configured_operator_shares_the_queue_without_creating_a_worker(self):
        from project_os_bridge import core, job_cli

        self.root.mkdir(mode=0o700)
        state = self.root / "state"
        state.mkdir(mode=0o700)
        jobs = core.Jobs(state)
        owner = Mock(subject="test", state_dir=state)
        maintenance = Mock()
        maintenance.locked.return_value = nullcontext()
        maintenance.current.return_value = None
        with patch("project_os_bridge.admin.instance_owner", return_value=owner), \
                patch("project_os_bridge.admin.Maintenance", return_value=maintenance), \
                patch.object(job_cli, "prepared_unit"), \
                patch.object(job_cli, "snapshot", return_value={"active": "active", "pending_job": False}):
            args = ("submit", "--key", "local", "--", "/bin/true")
            owner.enabled.return_value = False
            self.call(*args, local=False, error="WORKER_UNAVAILABLE")
            owner.enabled.return_value = True
            maintenance.current.return_value = {"state": "RUNNING"}
            self.call(*args, local=False, error="MAINTENANCE_BUSY_OR_UNCONFIRMED")
            maintenance.current.return_value = None
            ident = self.call(*args, local=False)["job_id"]
            self.assertEqual(jobs.get("test", ident)["state"], "QUEUED")
            self.assertEqual(jobs.list("another", {}, None, 10)["jobs"], [])
            self.call("cancel", ident, local=False)
            self.assertEqual(jobs.get("test", ident)["state"], "CANCELLED")

    def test_launcher_uses_verified_admin_and_drops_ambient_secrets(self):
        with patch.object(selector.project_local, "managed_revision", return_value="a" * 40), \
                patch.dict(os.environ, OPENAI_API_KEY="dummy"), patch.object(selector.subprocess, "call", return_value=0) as run:
            self.assertEqual(selector.main(["jobs", "list"]), 0)
        self.assertEqual(run.call_args.args[0][-5:], ["--local-only", "--root", str(self.root), "terminal-jobs", "list"])
        self.assertNotIn("OPENAI_API_KEY", run.call_args.kwargs["env"])

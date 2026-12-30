"""Terminal memory must run with just the UI dependencies."""
from contextlib import chdir, nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "local-bridge/src"


class LocalMemory(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.home / ".project-os-bridge"
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        os.environ.pop("PROJECT_OS_JOB_EVIDENCE", None)
        self.enterContext(patch.object(sys, "path", [str(SOURCE), *sys.path]))
        self.enterContext(patch("project_os_bridge.memory_local.exclusive_lifecycle", nullcontext))
        self.enterContext(chdir(self.home))
        subprocess.run(["git", "init", "-q", "app"], check=True)
        self.enterContext(chdir("app"))
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/team/app"], check=True)
        self.addCleanup(os.umask, os.umask(0o077))

    def cli(self, *args, data=None, error=None):
        from project_os_bridge import admin

        argv = ["admin", "--local-only", "--root", str(self.instance), "memory", *args]
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", argv), patch("sys.stdin") as terminal, \
                redirect_stdout(output), redirect_stderr(errors), patch.object(errors, "isatty", return_value=True):
            terminal.isatty.return_value = True
            if args[0] == "unbind":
                terminal.readline.return_value = args[1] + "\n"
            if data:
                terminal.buffer.read.return_value = json.dumps(data).encode()
            if error:
                with self.assertRaises(SystemExit):
                    admin.main()
                self.assertIn(error, errors.getvalue())
                self.assertEqual(output.getvalue(), "")
                return
            admin.main()
        return json.loads(output.getvalue())

    def test_delivery_clients_require_only_the_ui_dependencies(self):
        for module in ("drive_setup", "drive_delivery", "resend"):
            with self.subTest(module=module):
                result = subprocess.run([sys.executable, "-IB", "-c",
                    "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
                    "runpy.run_module(sys.argv.pop(1),run_name='__main__')",
                    str(SOURCE), "project_os_bridge." + module, "--help"], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.instance.exists())

    def test_history_and_search_without_a_bridge_or_project_file(self):
        self.assertEqual(self.cli("projects"), {"projects": [], "local": True})
        self.cli("read", error="MEMORY_PROJECT_REQUIRED")
        self.assertFalse((self.home / ".luchtar-memory").exists())
        self.assertEqual(self.cli("bind", "App"), {"project": "App", "active": True})
        note = {"request_key": "policy", "topic": "time", "kind": "decision",
                "summary": "Guardar fechas en UTC", "expected_version": 0}
        self.assertEqual(self.cli("write", data=note)["version"], 1)
        self.assertTrue(self.cli("write", data=note)["reused"])
        result = self.cli("read", "--query", "fechas")
        self.assertEqual(result["project"], "App")
        self.assertEqual(result["repositories"], ["team/app"])
        self.assertEqual(result["entries"][0]["summary"], note["summary"])
        suggestions = self.cli("suggest", data={"fragments": ["Decisión: Guardar formatos ISO."]})
        self.assertEqual(suggestions["version"], 1)
        self.assertEqual(self.cli("read")["version"], 1)
        self.cli("unbind", "App")
        self.cli("read", error="MEMORY_PROJECT_REQUIRED")
        self.cli("bind", "App")
        self.assertEqual(self.cli("read")["entries"][0]["summary"], note["summary"])
        self.assertFalse(self.instance.exists())
        self.assertEqual(list(Path.cwd().iterdir()), [Path.cwd() / ".git"])

    def test_wrong_repository_and_failed_registration_leave_no_new_history(self):
        self.cli("bind", "App", "--expect-revision", "1", error="MEMORY_PROJECT_CHANGED")
        self.assertFalse((self.home / ".luchtar-memory").exists())
        self.cli("bind", "App")
        subprocess.run(["git", "remote", "set-url", "origin", "https://github.com/team/other"], check=True)
        self.cli("read", error="MEMORY_PROJECT_REQUIRED")
        self.assertEqual(self.cli("projects")["projects"][0]["repositories"], ["team/app"])

    def test_neither_jobs_nor_partial_bridge_installations_can_select_local_memory(self):
        with patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE="fixture"):
            self.cli("projects", error="MEMORY_LOCAL_OPERATOR_REQUIRED")
        self.instance.mkdir()
        self.cli("read", error="MEMORY_PROJECT_CHANGED")
        self.assertFalse((self.home / ".luchtar-memory").exists())

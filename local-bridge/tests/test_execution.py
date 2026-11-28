import tempfile
import unittest
from pathlib import Path
from project_os_bridge.core import Policy
from project_os_bridge.repository import FixtureRepository
from project_os_bridge.execution import validate_fixture


class ValidationTests(unittest.TestCase):
    def test_fixed_validation(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root).resolve()
            path=root/"fixture.txt"
            path.touch(mode=0o600)
            path.write_text("safe data")
            repo=FixtureRepository(root,Policy(("local",op,"disposable") for op in ("fixture_read","fixture_write","fixture_validate")))
            revision=repo.read("local")["revision"]
            self.assertTrue(validate_fixture(repo,"local",revision)["passed"])
            self.assertEqual(validate_fixture(repo,"local","0"*64)["status"],"BLOCKED")
            with self.assertRaises(PermissionError):
                validate_fixture(repo,"other",revision)
            new=repo.replace("local",revision," ")
            self.assertEqual(validate_fixture(repo,"local",new["revision"])["status"],"FAILED")


    def test_direct_command_stops_on_revocation(self):
        import sys
        import time
        from project_os_bridge.execution import _command
        with tempfile.TemporaryDirectory() as folder:
            calls = []
            def enabled():
                calls.append(True)
                return len(calls) <= 2
            code, clean = _command((sys.executable, "-c", "import time; time.sleep(60)"),
                                   Path(folder), {"PATH": "/usr/bin:/bin"},
                                   enabled=enabled)
            self.assertEqual(code, 130)
            self.assertTrue(clean)
            self.assertGreaterEqual(len(calls), 3)

    def test_direct_command_has_no_wall_clock_deadline(self):
        import sys
        from unittest.mock import patch
        from project_os_bridge.execution import _command
        with tempfile.TemporaryDirectory() as folder:
            # Simulated elapsed time exceeds the old budget; real short child completes.
            with patch("project_os_bridge.execution.time.monotonic", side_effect=[0, 901, 1800]):
                code, clean = _command((sys.executable, "-c", "import time; time.sleep(0.05)"),
                                       Path(folder), {"PATH": "/usr/bin:/bin"})
            self.assertEqual((code, clean), (0, True))

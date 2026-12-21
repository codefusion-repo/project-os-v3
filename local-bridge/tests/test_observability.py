import tempfile
import unittest
from pathlib import Path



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
            marker = state / "allow-browser"
            marker.touch(mode=0o600)
            runtime = {"tunnel": "fixture", "tunnel_id": "fixture"}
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
                save(state / "tunnel-controls.json", {})
                self.assertIsNone(browser_connection(verifier))
                record_browser_connection(verifier)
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

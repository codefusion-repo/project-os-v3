"""Native Codex configuration and sandbox smoke test, run explicitly by CI."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("provider_setup", ROOT / "tools/provider_setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class NativePermissions(unittest.TestCase):
    def test_initial_config_and_repair_support_native_auth_commands(self):
        for initial in (None, 'model = "gpt-6.1-terra"\n',
                        'sandbox_mode = "workspace-write"\n',
                        '[permissions.project-os-implement]\nextends = ":workspace"\n'):
            with self.subTest(initial=initial), tempfile.TemporaryDirectory(
                    prefix="project-os-native-", dir=Path.home()) as folder:
                root = Path(folder)
                home = root / "codex-home"
                home.mkdir(mode=0o700)
                config = home / "config.toml"
                if initial is not None:
                    config.write_text(initial, encoding="utf-8")
                env = {**os.environ, "CODEX_HOME": str(home), "HOME": str(root)}
                for key in ("OPENAI_API_KEY", "CODEX_API_KEY"):
                    env.pop(key, None)
                with patch.dict(os.environ, env, clear=True):
                    before = config.read_bytes() if config.exists() else None
                    self.assertFalse(setup.codex_permissions_ready(root))
                    with self.assertRaisesRegex(PermissionError, "CODEX_PROFILE_CONFIGURATION_CANCELLED"):
                        setup.configure_codex_permissions(root, confirm=lambda: False)
                    self.assertEqual(config.read_bytes() if config.exists() else None, before)
                    self.assertTrue(setup.configure_codex_permissions(root))
                    saved = config.read_bytes()
                    current = tomllib.loads(saved.decode())
                    self.assertEqual(current["permissions"], setup.CODEX_PERMISSIONS)
                    if initial and "sandbox_mode" in initial:
                        self.assertEqual(current["sandbox_mode"], "workspace-write")
                        self.assertNotIn("default_permissions", current)
                    else:
                        self.assertEqual(current["default_permissions"], ":workspace")
                    if initial and "model =" in initial:
                        self.assertEqual(current["model"], "gpt-6.1-terra")
                    # These native commands load full runtime config; no account
                    # credentials or interactive login are needed in CI.
                    for selector in ([], ["--config", 'default_permissions="project-os-implement"'],
                                     ["--config", 'default_permissions="project-os-review"']):
                        result = subprocess.run(["codex", *selector, "login", "status"], cwd=root,
                            capture_output=True, text=True, timeout=30)
                        self.assertEqual(result.returncode, 1, result.stderr)
                        self.assertIn("Not logged in", result.stderr)
                        self.assertNotIn("Error loading configuration", result.stderr)
                    result = subprocess.run(["codex", "logout"], cwd=root, capture_output=True,
                                            text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(setup.codex_permissions_ready(root))
                    self.assertFalse(setup.configure_codex_permissions(root))
                    self.assertEqual(config.read_bytes(), saved)

    def test_native_reconciliation_and_sandbox(self):
        # Do not place the checkout under a writable temporary root.
        with tempfile.TemporaryDirectory(prefix="project-os-native-", dir=Path.home()) as folder:
            root = Path(folder)
            home, repo, tmp = (root / name for name in ("codex-home", "workspace", "temp"))
            for path in (home, repo, tmp):
                path.mkdir(mode=0o700)
            config = home / "config.toml"
            original = ('# preserved personal configuration\n'
                        'model = "gpt-6.1-terra"\n'
                        'default_permissions = "personal"\n'
                        '[permissions.personal]\n'
                        'extends = ":workspace"\n'
                        '[projects.' + json.dumps(str(repo)) + ']\n'
                        'trust_level = "trusted"\n')
            config.write_text(original, encoding="utf-8")
            before = tomllib.loads(original)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            with patch.dict(os.environ, {"CODEX_HOME": str(home), "TMPDIR": str(tmp)}):
                self.assertFalse(setup.codex_permissions_ready(repo))
                self.assertEqual(config.read_text(encoding="utf-8"), original)
                self.assertTrue(setup.configure_codex_permissions(repo))
                saved = config.read_bytes()
                self.assertTrue(setup.codex_permissions_ready(repo))
                self.assertFalse(setup.configure_codex_permissions(repo))
                self.assertEqual(config.read_bytes(), saved)
                self.assertIn(b"# preserved personal configuration", saved)
                after = tomllib.loads(saved.decode())
                for name, expected in setup.CODEX_PERMISSIONS.items():
                    self.assertEqual(after["permissions"].pop(name), expected)
                self.assertEqual(after, before)
                # Confirm actual native filesystem and network behavior without
                # invoking a model, authenticating or contacting remote resources.
                probe = """
import os, pathlib, socket, sys, tempfile
root = pathlib.Path.cwd()
implement = sys.argv[1] == "implement"
for path in (root / "probe", root / ".git" / "index.lock"):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        assert not implement, f"write denied: {path.name}"
    else:
        os.close(fd)
        path.unlink()
        assert implement, f"unexpected write: {path.name}"
with tempfile.TemporaryFile() as f:
    f.write(b"probe")
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
"""
                for operation in ("implement", "review"):
                    subprocess.run(["codex", "sandbox", "-C", str(repo), "-P",
                                    "project-os-" + operation, "--", sys.executable,
                                    "-c", probe, operation], check=True, timeout=60)


if __name__ == "__main__":
    unittest.main(verbosity=2)

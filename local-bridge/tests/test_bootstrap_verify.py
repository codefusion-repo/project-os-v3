import hashlib
import importlib.util
import json
from unittest.mock import patch
import tempfile
import unittest
import zipfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("bootstrap_verify", Path(__file__).resolve().parents[1] / "scripts" / "bootstrap_verify.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.wheel = self.root / "pip-26.3-py3-none-any.whl"
        self.lock = self.root / "requirements-bootstrap.lock"

    def fixture(self, extra=None):
        with zipfile.ZipFile(self.wheel, "w") as z:
            z.writestr("pip/_vendor/pkg_resources/__init__.py", "synthetic")
            z.writestr("pip/_vendor/pkg_resources/LICENSE", "synthetic")
            z.writestr("pip/_vendor/vendor.txt", "setuptools==70.3.0")
            if extra:
                z.writestr(extra, "synthetic")
        self.lock.write_text("pip==26.3 --hash=sha256:" + hashlib.sha256(self.wheel.read_bytes()).hexdigest() + "\n")

    def test_verified_layout(self):
        self.fixture()
        self.assertEqual(module.verify(self.wheel, self.lock), ["pip/_vendor/pkg_resources/LICENSE", "pip/_vendor/pkg_resources/__init__.py"])

    def test_changed_bytes_rejected_before_zip_parsing(self):
        self.fixture()
        self.wheel.write_bytes(b"not a wheel")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            module.verify(self.wheel, self.lock)

    def test_affected_code_rejected_even_with_matching_hash(self):
        for path in ("pip/_vendor/setuptools/package_index.py", "pip/_vendor/setuptools/command/sdist.py",
                     "pip/_vendor/setuptools/wheel.py", "pip/_vendor/pkg_resources/package_index.py"):
            with self.subTest(path=path):
                self.fixture(path)
                with self.assertRaisesRegex(ValueError, "Unexpected setuptools implementation"):
                    module.verify(self.wheel, self.lock)

    def test_generated_lock_and_future_release_without_legacy_exception(self):
        wheel = self.root / "pip-99.0-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as z:
            z.writestr("pip/_vendor/vendor.txt", "example==1")
        data = wheel.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        self.lock.write_text("pip==99.0 " + chr(92) + "\n    --hash=sha256:" + digest + " " + chr(92)
                             + "\n    --hash=sha256:" + "f" * 64 + "\n")
        self.assertEqual(module.verify(wheel, self.lock), [])
        wheel.unlink()
        url = "https://files.pythonhosted.org/packages/fixture/" + wheel.name
        release = {"urls": [{"filename": wheel.name, "url": url, "digests": {"sha256": digest}}]}
        with patch.object(module, "fetch", side_effect=[json.dumps(release).encode(), data]) as fetch:
            self.assertEqual(module.download(self.root, self.lock), wheel)
            self.assertEqual(wheel.read_bytes(), data)
            self.assertIn("/99.0/json", fetch.call_args_list[0].args[0])
        wheel.unlink()
        with patch.object(module, "fetch", side_effect=[json.dumps(release).encode(), b"changed"]):
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                module.download(self.root, self.lock)
        self.assertFalse(wheel.exists())
        release["urls"][0]["url"] = "https://example.invalid/" + wheel.name
        with patch.object(module, "fetch", return_value=json.dumps(release).encode()) as fetch:
            with self.assertRaisesRegex(ValueError, "official origin"):
                module.download(self.root, self.lock)
            fetch.assert_called_once()
        self.assertFalse(wheel.exists())

    def test_extra_retained_code_rejected(self):
        self.fixture("pip/_vendor/pkg_resources/other.py")
        with self.assertRaisesRegex(ValueError, "Unexpected retained setuptools files"):
            module.verify(self.wheel, self.lock)

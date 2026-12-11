import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv as virtualenv
from pathlib import Path
from unittest.mock import patch

from project_os_bridge import methodology
from project_os_bridge.methodology import CANONICAL, build_context, installed_receipt


class MethodologyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.kit = self.root / ".local/share/luchtar"
        self.project = self.root / "project"
        self.init(self.kit, CANONICAL)
        self.init(self.project, "example/demo")
        documents = {"AGENTS.md": "kit agents\n", "PROJECT_OS.md": "base methodology\n",
                     "workflows/continue.md": "continuation\n",
                     "workflows/implement.md": "implementation\n",
                     "skills/repo-context/SKILL.md": "context\n",
                     "skills/github-traceability/SKILL.md": "traceability\n",
                     "skills/testing/SKILL.md": "tests\n",
                     "templates/comment.md": "comment\n",
                     "adapters/browser-chat.md": "browser\n",
                     "docs/PRODUCT.md": "product\n", "local-bridge/MVP.md": "contract\n"}
        for path, content in documents.items():
            target = self.kit / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        self.base = self.commit(self.kit)
        (self.kit / "PROJECT_OS.md").write_text("new methodology\n")
        self.installed = self.commit(self.kit)
        (self.project / "AGENTS.md").write_text(
            "Canonical codefusion-repo/project-os-v3\nProject-OS-Version: " + self.base + "\n")
        self.commit(self.project)

    def git(self, root, *args):
        return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()

    def init(self, path, repo):
        path.mkdir(parents=True)
        self.git(path, "init", "-q")
        self.git(path, "config", "user.name", "Fixture")
        self.git(path, "config", "user.email", "fixture@example.invalid")
        self.git(path, "remote", "add", "origin", "https://github.com/" + repo + ".git")

    def commit(self, root):
        self.git(root, "add", ".")
        self.git(root, "commit", "-qm", "fixture")
        return self.git(root, "rev-parse", "HEAD")

    def test_installed_receipt_is_bounded_and_sanitized(self):
        venv = self.kit / "local-bridge" / ".venv"
        venv.mkdir(mode=0o700, parents=True)
        path = venv / ".project-os-bridge-install.json"
        receipt = {"sha": self.installed, "wheel_sha256": "a" * 64}
        with patch("project_os_bridge.methodology.sys.prefix", str(venv)):
            with self.assertRaises(OSError):
                installed_receipt()
            path.touch(mode=0o600)
            path.write_text(json.dumps(receipt))
            self.assertEqual(installed_receipt(), receipt)
            for value in ({**receipt, "sha": "HEAD"},
                          {**receipt, "wheel_sha256": "invalid"},
                          {**receipt, "private": "private-fixture"}):
                path.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    installed_receipt()
            path.write_text('{"sha":"' + self.installed + '","sha":"' + self.installed +
                            '","wheel_sha256":"' + "a" * 64 + '"}')
            with self.assertRaises(ValueError):
                installed_receipt()
            path.write_text(json.dumps(receipt))
            path.chmod(0o644)
            with self.assertRaises(PermissionError):
                installed_receipt()
            path.unlink()
            target = venv / "other"
            target.touch(mode=0o600)
            target.write_text(json.dumps(receipt))
            path.symlink_to(target)
            with self.assertRaises(OSError):
                installed_receipt()

    def test_central_selection_ignores_dirty_and_deduplicates(self):
        (self.kit / "PROJECT_OS.md").write_text("uncommitted content\n")
        result = build_context(self.kit, self.installed,
                               "implement", ["testing", "repo-context", "testing"], ["comment", "comment"])
        self.assertEqual(result["methodology_revision"], self.installed)
        docs = {doc["path"]: doc for doc in result["documents"]}
        self.assertEqual(len(docs), len(result["documents"]))
        self.assertEqual(docs["PROJECT_OS.md"]["content"], "new methodology\n")
        self.assertEqual(docs["PROJECT_OS.md"]["blob_sha"],
                         self.git(self.kit, "rev-parse", self.installed + ":PROJECT_OS.md"))
        self.assertIn("skills/github-traceability/SKILL.md", docs)
        self.assertIn("skills/testing/SKILL.md", docs)
        self.assertIn("templates/comment.md", docs)
        self.assertIn("adapters/browser-chat.md", docs)
        self.assertNotIn("AGENTS.md", docs)
        self.assertNotIn("docs/PRODUCT.md", docs)
        self.assertNotIn("local-bridge/MVP.md", docs)
        self.assertTrue(all(doc["repository"] == CANONICAL and doc["revision"] == self.installed
                            for doc in docs.values()))

    def test_only_installed_revision_and_safe_selection(self):
        result = build_context(self.kit, self.installed, "implement", [], [], expected_revision=self.installed)
        self.assertEqual(result["methodology_revision"], self.installed)
        (self.kit / "PROJECT_OS.md").write_text("new candidate\n")
        newer = self.commit(self.kit)
        for revision in (self.base, newer, "0" * 40, "HEAD"):
            with self.assertRaises(ValueError):
                build_context(self.kit, self.installed, "implement", [], [], expected_revision=revision)
        for workflow, skills in [("../AGENTS", []), ("implement", ["../secret"]), ("missing", [])]:
            with self.assertRaises(ValueError):
                build_context(self.kit, self.installed, workflow, skills, [])
        # A project locator is no longer part of the methodology contract.
        with self.assertRaises(TypeError):
            build_context(self.kit, self.installed, "implement", [], [], project=self.project)

    def test_selector_uses_restored_receipt_after_checkout_moves(self):
        tools = self.kit / "tools"
        tools.mkdir()
        source = Path(__file__).resolve().parents[2] / "tools"
        for name in ("select.py", "project_local.py"):
            shutil.copyfile(source / name, tools / name)
        relative = Path("local-bridge/src/project_os_bridge/distribution.py")
        (self.kit / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source.parent / relative, self.kit / relative)
        (self.kit / "workflows/implement.md").write_text("changed workflow\n")
        (self.kit / "skills/testing/SKILL.md").write_text("changed skill\n")
        (self.kit / "templates/comment.md").write_text("changed template\n")
        newer = self.commit(self.kit)
        self.git(self.kit, "update-ref", "refs/project-os/integrated-main-v1", newer)
        self.git(self.kit, "update-ref", "refs/project-os/installed-v1", newer)
        self.kit.chmod(0o700)
        (self.kit / ".git").chmod(0o700)
        ui = self.kit / ".venv"
        ui.mkdir(mode=0o700)
        marker = ui / ".project-os-v3"
        marker.write_text("project-os-v3 isolated environment\n")
        marker.chmod(0o600)
        script = tools / "select.py"
        common = ["--repo", CANONICAL, "--workflow", "implement", "--skill", "testing"]

        def invoke(*args):
            # Disable the optional network check in adoption previews.
            offline = ("import runpy,sys,urllib.request; "
                       "urllib.request.build_opener = lambda *a: (_ for _ in ()).throw(OSError('offline fixture')); "
                       "sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')")
            return subprocess.run([sys.executable, "-B", "-c", offline, str(script), *args], cwd=self.kit,
                                  env={**os.environ, "HOME": str(self.root)}, timeout=15,
                                  capture_output=True, text=True)

        self.assertIn("Versión de Project OS:** " + newer, invoke(*common).stdout)
        installed = self.kit / "local-bridge/.venv"
        virtualenv.EnvBuilder(with_pip=False, symlinks=True).create(installed)
        installed.chmod(0o700)
        dest = installed / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
        package = dest / "project_os_bridge"
        package.mkdir()
        for name in ("methodology.py", "maintenance.py", "maintenance_guard.py", "github_transport.py",
                     "distribution.py", "distribution_ui.py"):
            shutil.copyfile(Path(methodology.__file__).with_name(name), package / name)
        receipt = installed / ".project-os-bridge-install.json"
        self.assertNotEqual(invoke(*common).returncode, 0)
        receipt.touch(mode=0o600)

        for revision in (newer, self.base):
            with self.subTest(receipt=revision):
                receipt.write_text(json.dumps({"sha": revision, "wheel_sha256": "a" * 64}))
                with patch.object(sys, "prefix", str(installed)):
                    bridge = methodology.installed_context("implement", ["testing"], ["comment"])
                result = invoke(*common)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Versión de Project OS:** " + bridge["methodology_revision"], result.stdout)
                listed = invoke("--list")
                self.assertEqual(listed.returncode, 0, listed.stderr)
                self.assertEqual("implement — changed workflow" in listed.stdout, revision == newer)
                self.assertEqual("testing — changed skill" in listed.stdout, revision == newer)
                adopt = invoke("--adopt", "--repo", "example/demo", "--target-version", revision)
                self.assertEqual(adopt.returncode, 0, adopt.stderr)
                self.assertNotEqual(invoke("--adopt", "--target-version", "0" * 40).returncode, 0)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), newer)
        self.assertIn("Versión de Project OS:** " + newer, invoke(*common, "--kit-base", newer).stdout)
        receipt.write_text('{"invalid":true}')
        for args in (common, ["--list"], ["--adopt"]):
            result = invoke(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("verificar la metodología", result.stderr)
        self.assertEqual(invoke(*common, "--kit-base", newer).returncode, 0)

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_os_bridge.methodology import CANONICAL, build_context, installed_receipt


class MethodologyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.kit = self.root / "kit"
        self.project = self.root / "project"
        self.init(self.kit, CANONICAL)
        self.init(self.project, "example/demo")
        documents = {"AGENTS.md": "kit agents\n", "PROJECT_OS.md": "base methodology\n",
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
        path.mkdir()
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

    def test_central_selection_ignores_legacy_pin_and_deduplicates(self):
        (self.kit / "PROJECT_OS.md").write_text("uncommitted content\n")
        result = build_context(self.kit, self.installed, self.project, "example/demo",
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
        self.assertEqual(docs["AGENTS.md"]["repository"], "example/demo")

    def test_kit_uses_installed_base_and_rejects_unknown_or_unsafe_selection(self):
        result = build_context(self.kit, self.installed, self.project, CANONICAL, "implement", [], [])
        self.assertEqual(result["methodology_revision"], self.installed)
        self.assertIn("docs/PRODUCT.md", {doc["path"] for doc in result["documents"]})
        with self.assertRaises(ValueError):
            build_context(self.kit, self.installed, self.project, CANONICAL, "implement", [], [],
                          expected_revision=self.base)
        for workflow, skills in [("../AGENTS", []), ("implement", ["../secret"]), ("missing", [])]:
            with self.assertRaises(ValueError):
                build_context(self.kit, self.installed, self.project, CANONICAL, workflow, skills, [])

    def test_project_without_pin_uses_central_and_rejects_explicit_mismatch(self):
        for marker in ("", "Project-OS-Version: " + "f" * 40, "Project-OS-Version: main"):
            (self.project / "AGENTS.md").write_text("Canonical codefusion-repo/project-os-v3\n" + marker + "\n")
            self.commit(self.project)
            result = build_context(self.kit, self.installed, self.project, "example/demo", "implement", [], [])
            self.assertEqual(result["methodology_revision"], self.installed)
        with self.assertRaises(ValueError):
            build_context(self.kit, self.installed, self.project, "example/demo", "implement", [], [],
                          expected_revision=self.base)
        result = build_context(self.kit, self.installed, None, CANONICAL, "implement", [], [])
        self.assertEqual(result["methodology_revision"], self.installed)

    def test_newer_integrated_pin_without_runtime_update(self):
        (self.kit / "PROJECT_OS.md").write_text("integrated methodology\n")
        integrated = self.commit(self.kit)
        (self.project / "AGENTS.md").write_text(
            "Canonical codefusion-repo/project-os-v3\nProject-OS-Version: " + integrated + "\n")
        self.commit(self.project)
        for repo in (CANONICAL,):
            result = build_context(self.kit, self.installed, self.project, repo,
                                   "implement", [], [], expected_revision=integrated,
                                   integrated_head=lambda: integrated)
            self.assertEqual(result["methodology_revision"], integrated)
            self.assertEqual(result["installed_revision"], self.installed)
            self.assertEqual(result["provenance"], "canonical_main_verified_git_objects")
            self.assertEqual(next(d["content"] for d in result["documents"]
                                  if d["path"] == "PROJECT_OS.md"), "integrated methodology\n")
        (self.kit / "PROJECT_OS.md").write_text("unreviewed candidate\n")
        candidate = self.commit(self.kit)
        with self.assertRaises(ValueError):
            build_context(self.kit, self.installed, self.project, CANONICAL,
                          "implement", [], [], expected_revision=candidate,
                          integrated_head=lambda: integrated)
        with self.assertRaises(ValueError):
            build_context(self.kit, self.installed, self.project, CANONICAL,
                          "implement", [], [], expected_revision="0" * 40,
                          integrated_head=lambda: integrated)
        with self.assertRaises(PermissionError):
            def denied():
                raise PermissionError("DENIED")
            build_context(self.kit, self.installed, self.project, CANONICAL,
                          "implement", [], [], expected_revision=integrated,
                          integrated_head=denied)

    def test_newer_pin_from_separate_authorized_canonical_checkout(self):
        # Two existing fixture roots model installation and development.
        # Only development has fetched the newly integrated objects.
        development = self.root / "development"
        self.init(development, CANONICAL)
        self.git(development, "fetch", str(self.kit), self.installed)
        self.git(development, "checkout", "--detach", self.installed)
        (development / "PROJECT_OS.md").write_text("integrated from development\n")
        integrated = self.commit(development)
        (development / "PROJECT_OS.md").write_text("dirty not authoritative\n")
        (self.project / "AGENTS.md").write_text(
            "Canonical codefusion-repo/project-os-v3\nProject-OS-Version: " + integrated + "\n")
        self.commit(self.project)
        for repository, root in ((CANONICAL, development),):
            result = build_context(self.kit, self.installed, root, repository, "implement", [], [],
                                   expected_revision=integrated, integrated_head=lambda: integrated,
                                   canonical_checkout=lambda: development)
            self.assertEqual(result["installed_revision"], self.installed)
            self.assertEqual(result["methodology_revision"], integrated)
            self.assertEqual(result["provenance"], "canonical_main_verified_git_objects")
            self.assertEqual(next(d["content"] for d in result["documents"]
                                  if d["path"] == "PROJECT_OS.md"), "integrated from development\n")
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.installed)
        self.assertEqual((development / "PROJECT_OS.md").read_text(), "dirty not authoritative\n")
        for alternate, main in ((lambda: self.project, integrated), (lambda: development, self.installed)):
            with self.assertRaises(ValueError):
                build_context(self.kit, self.installed, development, CANONICAL, "implement", [], [],
                              expected_revision=integrated, integrated_head=lambda: main,
                              canonical_checkout=alternate)

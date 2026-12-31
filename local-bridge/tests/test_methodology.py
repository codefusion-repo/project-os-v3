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
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root)}))
        self.kit = self.root / ".local/share/luchtar"
        self.project = self.root / "project"
        self.init(self.kit, CANONICAL)
        self.init(self.project, "example/demo")
        documents = {"AGENTS.md": "kit agents\n", "PROJECT_OS.md": "base methodology\n",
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

    def test_only_canonical_document_even_when_local_files_change(self):
        (self.kit / "PROJECT_OS.md").write_text("uncommitted content\n")
        result = build_context(self.kit, self.installed)
        self.assertTrue(result["complete"])
        self.assertEqual(result["provenance"], "local_reviewed_installation_git_objects")
        self.assertEqual(result["methodology_revision"], self.installed)
        self.assertEqual(result["installed_revision"], self.installed)
        self.assertEqual(result["documents"], [{
            "path": "PROJECT_OS.md", "content": "new methodology\n",
            "blob_sha": self.git(self.kit, "rev-parse", self.installed + ":PROJECT_OS.md"),
            "repository": CANONICAL, "revision": self.installed,
        }])

    def test_missing_empty_or_linked_methodology_cannot_report_complete(self):
        path = self.kit / "PROJECT_OS.md"
        path.unlink()
        missing = self.commit(self.kit)
        path.write_text("  \n")
        blank = self.commit(self.kit)
        path.unlink()
        path.symlink_to("AGENTS.md")
        linked = self.commit(self.kit)
        for revision in (missing, blank, linked):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                build_context(self.kit, revision)

    def test_only_installed_revision(self):
        result = build_context(self.kit, self.installed, expected_revision=self.installed)
        self.assertEqual(result["methodology_revision"], self.installed)
        (self.kit / "PROJECT_OS.md").write_text("new candidate\n")
        newer = self.commit(self.kit)
        for revision in (self.base, newer, "0" * 40, "HEAD"):
            with self.assertRaises(ValueError):
                build_context(self.kit, self.installed, expected_revision=revision)
        with self.assertRaises(TypeError):
            build_context(self.kit, self.installed, project=self.project)

    def test_two_installations_share_readers_but_not_local_edits(self):
        import importlib.util
        from unittest.mock import Mock
        from project_os_bridge import methodology_store

        source = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("editor", source / "tools/methodology_editor.py")
        editor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(editor)
        initial = "# Demo\n\n## Rules\n\n- First\n- Second\n"
        ids = [[f"{1:032x}", [f"{2:032x}"]], [f"{3:032x}", [f"{4:032x}", f"{5:032x}"]]]

        def publish(kit, text):
            (kit / "PROJECT_OS.md").write_text(text)
            catalog = {"sha256": methodology_store.digest(text.encode()), "sections": ids}
            (kit / "tools/methodology_ids.json").write_text(json.dumps(catalog))
            sha = self.commit(kit)
            for ref in ("installed-v1", "integrated-main-v1"):
                self.git(kit, "update-ref", "refs/project-os/" + ref, sha)
            return sha

        def install(name):
            home = self.root / name
            kit = home / ".local/share/luchtar"
            self.init(kit, CANONICAL)
            for relative in (".gitignore", "tools/select.py", "tools/project_local.py",
                             "local-bridge/src/project_os_bridge/methodology_store.py",
                             "local-bridge/src/project_os_bridge/distribution.py"):
                (kit / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / relative, kit / relative)
            for folder in (kit, kit / ".git", kit / ".venv"):
                folder.mkdir(exist_ok=True)
                folder.chmod(0o700)
            marker = kit / ".venv/.project-os-v3"
            marker.write_text("project-os-v3 isolated environment\n")
            marker.chmod(0o600)
            return home, kit, publish(kit, initial)

        def compare(home, kit, sha, expected):
            with patch.dict(os.environ, HOME=str(home)):
                result = subprocess.run([sys.executable, "-IB", kit / "tools/select.py", "--methodology"],
                                        capture_output=True, cwd=kit, text=True, timeout=20)
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "")
                    with self.assertRaisesRegex(ValueError, "BASE_CHANGED"):
                        build_context(kit, sha)
                else:
                    doc, = build_context(kit, sha)["documents"]
                    self.assertEqual(doc["content"], expected)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    header, _, body = result.stdout.partition("\n")
                    self.assertIn(sha, header)
                    self.assertEqual(body, doc["content"])
                    for uid, children in ids:
                        for key in (uid, *children):
                            self.assertNotIn(key, body)
                            self.assertNotIn(key, header)
                    if "local_version" in doc:
                        self.assertIn(doc["local_version"], header)
                        self.assertIn(doc["effective_sha256"], header)
                self.assertEqual(self.git(kit, "status", "--porcelain"), "")

        def run_editor(steps, values):
            ui = Mock()
            ui.menu.side_effect = steps
            ui.markdown.side_effect = values
            ui.confirm.return_value = True
            with patch.dict(os.environ, HOME=str(home)):
                def verified():
                    doc = methodology.document(kit, CANONICAL, sha, "PROJECT_OS.md")
                    return sha, doc["content"]
                spec = importlib.util.spec_from_file_location("managed", kit / "tools/select.py")
                managed = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(managed)
                editor.edit(ui, methodology_store, verified, managed.methodology_catalog)

        home, kit, sha = install("one")
        other = install("two")
        compare(home, kit, sha, initial)
        compare(*other, initial)
        run_editor([1, 0, "edit", "back", "save"], ["- Local"])
        compare(home, kit, sha, initial.replace("First", "Local"))
        compare(*other, initial)
        (kit / "README.md").write_text("new kit, same methodology")
        sha = publish(kit, initial)
        compare(home, kit, sha, initial.replace("First", "Local"))
        compare(*other, initial)
        updated = initial.replace("Second", "Updated")
        sha = publish(kit, updated)
        compare(home, kit, sha, None)
        merged = updated.replace("First", "Local")
        run_editor(["diff", "merge", "save"], [merged])
        compare(home, kit, sha, merged)
        with patch.dict(os.environ, HOME=str(home)):
            record = methodology_store.edition(methodology_store.current())
            self.assertEqual(record["ids"], ids)
        run_editor([1, 0, "down", "back", "save"], [])
        compare(home, kit, sha, merged.replace("- Local\n- Updated", "- Updated\n- Local"))
        run_editor(["previous", "save"], [])
        compare(home, kit, sha, merged)
        compare(*other, initial)
        run_editor(["reset", "save"], [])
        compare(home, kit, sha, updated)
        compare(*other, initial)
        self.assertEqual((kit / "PROJECT_OS.md").read_text(), updated)

        run_editor([1, 0, "edit", "back", "save"], ["- Private"])
        with patch.dict(os.environ, HOME=str(home)):
            token = methodology_store.current()
        unsupported = updated + "\n## Example\n\n~~~sh\n"
        sha = publish(kit, unsupported)
        compare(home, kit, sha, None)
        run_editor(["reset", "save"], [])
        compare(home, kit, sha, unsupported)
        with patch.dict(os.environ, HOME=str(home)):
            self.assertEqual(methodology_store.effective(updated, token=token)[0],
                             updated.replace("First", "Private"))
        compare(*other, initial)
        self.assertFalse((other[0] / ".luchtar-methodology").exists())

    def test_selector_uses_restored_receipt_after_checkout_moves(self):
        tools = self.kit / "tools"
        tools.mkdir()
        source = Path(__file__).resolve().parents[2] / "tools"
        for name in ("select.py", "project_local.py"):
            shutil.copyfile(source / name, tools / name)
        relative = Path("local-bridge/src/project_os_bridge/distribution.py")
        (self.kit / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source.parent / relative, self.kit / relative)
        store = relative.with_name("methodology_store.py")
        shutil.copyfile(source.parent / store, self.kit / store)
        shutil.copyfile(source.parent / ".gitignore", self.kit / ".gitignore")
        (self.kit / "PROJECT_OS.md").write_text("changed methodology\n")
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
        common = ["--repo", CANONICAL, "--workflow", "implement"]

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
        for name in ("methodology.py", "methodology_store.py", "maintenance.py", "maintenance_guard.py", "github_transport.py",
                     "distribution.py", "distribution_ui.py"):
            shutil.copyfile(Path(methodology.__file__).with_name(name), package / name)
        receipt = installed / ".project-os-bridge-install.json"
        self.assertNotEqual(invoke(*common).returncode, 0)
        receipt.touch(mode=0o600)

        for revision in (newer, self.base):
            with self.subTest(receipt=revision):
                receipt.write_text(json.dumps({"sha": revision, "wheel_sha256": "a" * 64}))
                with patch.object(sys, "prefix", str(installed)):
                    bridge = methodology.installed_context()
                result = invoke(*common)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Versión de Project OS:** " + bridge["methodology_revision"], result.stdout)
                document, = bridge["documents"]
                self.assertEqual(document["blob_sha"], self.git(self.kit, "rev-parse", revision + ":PROJECT_OS.md"))
                for agent in ("codex", "claude", "agy"):
                    with self.subTest(agent=agent), patch.dict(os.environ, LUCHTAR_TERMINAL_AGENT=agent):
                        terminal = invoke("--methodology")
                        self.assertEqual(terminal.returncode, 0, terminal.stderr)
                        self.assertEqual(terminal.stdout, f"PROJECT_OS.md @ {revision}\n" + document["content"])
                from project_os_bridge import methodology_store
                original = document["content"]
                draft = [[["", ""], [[original, "Local\n"]]]]
                verify = lambda: (revision, original)
                token = methodology_store.save(draft, methodology_store.current(), revision, original, verify)
                with patch.object(sys, "prefix", str(installed)):
                    custom = methodology.installed_context(expected_revision=revision)
                self.assertEqual(custom["provenance"], "local_customization_over_verified_git_blob")
                effective, = custom["documents"]
                self.assertNotIn("blob_sha", effective)
                self.assertEqual(effective["official_blob_sha"], document["blob_sha"])
                self.assertEqual(effective["local_version"], token)
                for agent in ("codex", "claude", "agy"):
                    with patch.dict(os.environ, LUCHTAR_TERMINAL_AGENT=agent):
                        terminal = invoke("--methodology")
                        self.assertEqual(terminal.returncode, 0, terminal.stderr)
                        header, _, text = terminal.stdout.partition("\n")
                        self.assertIn(effective["effective_sha256"], header)
                        self.assertIn(token, header)
                        self.assertEqual(text, effective["content"])
                if revision == self.base:
                    # A restored pre-editor wheel exposes only the official reader.
                    reader = package / "methodology.py"
                    current_reader = reader.read_bytes()
                    reader.write_text("from .current_reader import (CANONICAL, checkout, commit, document, "
                                      "installed_receipt)\n")
                    (package / "current_reader.py").write_bytes(current_reader)
                    blocked = invoke("--methodology")
                    self.assertNotEqual(blocked.returncode, 0)
                    self.assertEqual(blocked.stdout, "")
                    self.assertIn("Bridge", blocked.stderr)
                    self.assertEqual(methodology_store.current(), token)
                    reader.write_bytes(current_reader)
                    self.assertEqual(invoke("--methodology").stdout, terminal.stdout)
                draft[0][1][0][1] = original
                methodology_store.save(draft, token, revision, original, verify)
                self.assertEqual(invoke("--methodology").stdout, f"PROJECT_OS.md @ {revision}\n" + original)
                with patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE="fixture", LUCHTAR_METHODOLOGY_VERSION=token):
                    pinned = invoke("--methodology")
                    self.assertEqual(pinned.returncode, 0, pinned.stderr)
                    self.assertEqual(pinned.stdout, terminal.stdout)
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

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_select import selector

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("provider_setup")
tui = load("enrollment_tui")
local = selector.project_local


class RecordingUI:
    def __init__(self, consent=True):
        self.consented = consent
        self.shown = []

    def show(self, title, lines):
        self.shown.append((title, lines))

    def confirm(self, *_):
        return self.consented


class Providers(unittest.TestCase):
    def test_existing_sessions_are_reused_in_common_flow(self):
        for name in ("GitHub CLI", "Codex", "Supabase", "Vercel"):
            provider = setup.NATIVE[name]
            ui = RecordingUI()
            with self.subTest(name=name):
                setup.native_setup(name, provider, ui, root=ROOT, which=lambda _: "/usr/bin/tool",
                    run=lambda _: (0, "sensitive vendor output"),
                    launch=lambda _: self.fail("A working session must not be replaced."))
                self.assertIn("Autenticación verificada", str(ui.shown))
                self.assertNotIn("sensitive vendor output", str(ui.shown))

    def test_native_auth_failure_is_reported_and_does_not_fabricate_verification(self):
        ui = RecordingUI()
        calls = []
        def run(args):
            return (0, "") if args[-1] == "--version" else (1, "private output")
        def launch(args):
            calls.append(args)
            return 1
        setup.native_setup("Codex", setup.NATIVE["Codex"], ui, root=ROOT, run=run,
                           which=lambda _: "/usr/bin/codex", launch=launch)
        self.assertEqual(calls, [["codex", "login"]])
        self.assertNotIn("verificada", str(ui.shown))

    def test_native_install_can_be_skipped_and_incompatible_is_distinct(self):
        ui = RecordingUI(consent=False)
        with patch.object(setup, "ubuntu", return_value=True):
            setup.native_setup("GitHub CLI", setup.NATIVE["GitHub CLI"], ui, root=ROOT,
                               which=lambda _: None, launch=lambda _: self.fail("Cancelled install."))
        self.assertEqual(setup.native_detect(setup.NATIVE["Git"], which=lambda _: "/bin/git",
                                             run=lambda _: (1, "")), "Incompatible")


class LocalProjects(unittest.TestCase):
    def git_repo(self, root, name, remote=None):
        folder = root / name
        folder.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        subprocess.run(["git", "-C", str(folder), "remote", "add", "origin",
                        "https://github.com/" + (remote or "test/" + folder.name) + ".git"], check=True)
        return folder

    def test_bounded_discovery_ignores_dependencies_links_and_deduplicates_subfolders(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = self.git_repo(root, "first")
            second = self.git_repo(root, "work/second")
            self.git_repo(root, "node_modules/unrelated")
            (root / "linked").symlink_to(first, target_is_directory=True)
            nested = first / "src"
            nested.mkdir()
            self.assertEqual(local.discover_checkouts(root), ([first, second], False))
            self.assertEqual(local.discover_checkouts(nested), ([first], False))
            self.assertTrue(local.discover_checkouts(root, max_directories=1)[1])
            with self.assertRaises(local.ProjectError):
                local.discover_checkouts(root / "missing")

    def test_multirepo_preserves_associations_and_rejects_substitution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = self.git_repo(root, "first")
            second = self.git_repo(root, "second")
            local.save_workspace(root, [(first, "test/first"), (second, "test/second")], "fixture")
            before = local.read_config(root)
            self.assertEqual(before["repositories"], ["test/first", "test/second"])
            replacement = self.git_repo(root, "other", remote="test/first")
            with self.assertRaises(local.ProjectError):
                local.save_workspace(root, [(replacement, "test/first")])
            self.assertEqual(before, local.read_config(root))

    def test_adoption_preserves_technical_rules_and_reuses_same_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = self.git_repo(root, "first")
            instructions = repo / "AGENTS.md"
            instructions.write_text("# Technical rules\nUse the existing test command.\n")
            with patch.object(local, "verify_canonical"), patch.object(local, "git_document"):
                self.assertEqual(local.adopt_checkout(repo, ROOT, "f" * 40), ["AGENTS.md", ".gitignore"])
                self.assertEqual(local.adopt_checkout(repo, ROOT, "f" * 40), [])
            self.assertIn("Use the existing test command.", instructions.read_text())
            self.assertIn("adapters/terminal-agent.md", instructions.read_text())
            self.assertEqual(local.git(repo, "check-ignore", ".project-os/config.json").returncode, 0)

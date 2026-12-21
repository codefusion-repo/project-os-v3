"""Real local Git checkouts, simulated gh sessions and offline HTTPS."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_administration import selector, setup, tui


class GithubSetup(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home), "PATH": os.environ["PATH"], "GH_TOKEN": "inherited",
            "GITHUB_TOKEN": "inherited", "GH_DEBUG": "api", "GIT_TRACE": "1",
            "GIT_DIR": "/missing", "GH_HOST": "untrusted.invalid"}, clear=True))
        self.ui = Mock()
        self.ui.confirm.return_value = True
        self.default = self.session(setup.native_gh_directory(), "operator")
        self.git = shutil.which("git")
        self.enterContext(patch.object(setup, "credential_cli", side_effect=lambda name:
                                       (self.git if name == "git" else "/fixture/gh", "/usr/bin:/bin")))
        self.repo = self.checkout("one")
        self.barrier = None
        self.calls = []
        self.failure = ""
        self.probe = setup.probe
        self.enterContext(patch.object(setup, "probe", self.offline))

    def session(self, path, name):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        (path / "config.yml").touch(mode=0o600)
        hosts = path / "hosts.yml"
        hosts.touch(mode=0o600)
        hosts.write_text(name)
        return hosts

    def checkout(self, owner):
        repo = self.home / owner
        repo.mkdir()
        self.local(repo, "init", "-q")
        self.local(repo, "config", "user.name", "Author " + owner)
        self.local(repo, "config", "user.email", owner + "@example.invalid")
        self.local(repo, "remote", "add", "origin", f"https://github.com/{owner}/same.git")
        return repo

    def local(self, repo, *args):
        subprocess.run([self.git, *args], check=True, cwd=repo,
                       env={"HOME": str(self.home), "PATH": os.environ["PATH"]})

    def offline(self, args, *, cwd, env):
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "GH_DEBUG", "GIT_TRACE", "GIT_DIR"} & env.keys())
        if args[0] == self.git and "ls-remote" not in args:
            return self.probe(args, cwd=cwd, env=env)
        if args[-1] == "--help":
            return 0, "--insecure-storage" if self.failure != "unsupported" else ""
        login = (Path(env["GH_CONFIG_DIR"]) / "hosts.yml").read_text()
        self.assertEqual(env["GH_HOST"], "github.com")
        self.assertNotEqual(cwd, self.repo)
        self.calls.append((login, args))
        if args[0] == self.git:
            self.assertIn("credential.helper=!/fixture/gh auth git-credential", args)
            self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
            return int(self.failure == "git"), "sensitive"
        if "user" in args:
            if self.barrier:
                self.barrier.wait(timeout=5)
            return 0, login
        return int(self.failure == "gh"), args[-3].removeprefix("repos/")

    def test_simultaneous_accounts_and_independent_authors(self):
        root = setup.github_root(create=True)
        self.session(root / "alice", "alice")
        self.session(root / "bob", "bob")
        other = self.checkout("two")
        self.assertFalse(setup.github_verify(self.repo, None)[0])
        self.barrier = threading.Barrier(2)
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(setup.github_verify, self.repo, "alice", "one/same")
            b = pool.submit(setup.github_verify, other, "bob", "two/same")
            for job, owner, account in ((a, "one", "alice"), (b, "two", "bob")):
                ok, lines = job.result()
                self.assertTrue(ok, lines)
                self.assertIn("Cuenta gh · " + account, lines)
                self.assertIn("Author " + owner, str(lines))
                self.assertEqual([args[-2] for login, args in self.calls if login == account and "ls-remote" in args],
                                 [f"https://github.com/{owner}/same.git"])
        self.assertEqual(os.environ["GH_TOKEN"], "inherited")

    def test_contradictions_rejected_before_auth(self):
        self.assertFalse(setup.github_verify(self.repo, None, "different/same")[0])
        for key, value in (("remote.origin.pushurl", "https://github.com/other/same.git"),
                           ("remote.origin.url", "https://user:sensitive@github.com/one/same.git"),
                           ('url.https://other.invalid/.insteadOf', "https://github.com/")):
            self.local(self.repo, "config", "--add", key, value)
            ok, lines = setup.github_verify(self.repo, None)
            self.assertFalse(ok)
            self.assertNotIn("sensitive", str(lines))
            self.local(self.repo, "config", "--unset", key, value)
        self.assertFalse(self.calls)

    def test_split_access_and_single_account_job(self):
        for self.failure, layer in (("git", "Git HTTPS"), ("gh", "API gh"), ("", "")):
            with patch.object(Path, "cwd", return_value=self.repo), redirect_stdout(io.StringIO()) as output:
                result = setup.github_command(["--repo", "one/same", "--verify"])
            self.assertEqual(result, int(bool(layer)))
            self.assertIn("Cuenta gh · operator", output.getvalue())
            self.assertNotIn("sensitive", output.getvalue())
            if layer:
                self.assertIn(layer + " · sin confirmar", output.getvalue())

    def test_ui_protects_maintenance_and_uses_account_menu(self):
        self.session(setup.github_root(create=True) / "alice", "alice")
        self.ui.menu.side_effect = ["account:@default", "back", "account:alice", "verify", "back"]
        self.ui.entry.return_value = str(self.repo)
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=self.ui).native("Git y GitHub")
        options = [dict(call.args[1]) for call in self.ui.menu.call_args_list]
        self.assertTrue({"account:alice", "account:@default", "author", "add"} <= options[0].keys())
        self.assertEqual(list(options[1]), ["verify", "back"])
        self.assertEqual(list(options[3]), ["verify", "repair", "disconnect", "back"])
        self.assertIn("Cuenta gh · alice", str(self.ui.show.call_args))
        self.ui.confirm.assert_not_called()

    def test_cancel_unsupported_mismatch_repair_busy_disconnect(self):
        self.ui.entry.return_value = "alice"
        self.ui.confirm.return_value = False
        setup.github_action(self.ui, "add", None)
        self.assertFalse(setup.github_root().exists())
        self.ui.confirm.return_value = True

        def login(args, *, cwd, env):
            self.assertIn("--insecure-storage", args)
            self.assertEqual(env["HOME"], str(cwd))
            self.session(Path(env["GH_CONFIG_DIR"]), "bob" if self.failure == "mismatch" else "alice")
            return 0

        with patch.object(setup, "execute", side_effect=login) as auth:
            self.failure = "unsupported"
            setup.github_action(self.ui, "add", None)
            auth.assert_not_called()
            self.failure = ""
            setup.github_action(self.ui, "add", None)
            directory = setup.github_accounts()["alice"]
            original = setup.github_stamp(directory)
            self.failure = "mismatch"
            setup.github_action(self.ui, "repair", "alice")
            self.assertEqual(setup.github_stamp(directory), original)
            self.failure = ""
            other = self.session(setup.github_root() / "bob", "bob")
            with setup.session_change(other.parent, shared=True):
                setup.github_action(self.ui, "repair", "alice")
                self.assertNotEqual(setup.github_stamp(directory), original)
                with setup.session_change(directory, shared=True), self.assertRaises(BlockingIOError):
                    setup.github_action(self.ui, "disconnect", "alice")
                setup.github_action(self.ui, "disconnect", "alice")
        self.assertFalse(directory.exists())
        self.assertEqual(other.read_text(), "bob")
        self.assertEqual(self.default.read_text(), "operator")
        self.assertEqual(list(setup.github_root().iterdir()), [other.parent])

    def test_gh_migration_never_writes_back_on_success_or_failed_login(self):
        config = self.default.with_name("config.yml")
        original = {config: b"git_protocol: https\n", self.default: b"operator"}

        def migrating_gh(args, *, cwd, env):
            result = self.offline(args, cwd=cwd, env=env)
            if "GH_CONFIG_DIR" in env:
                directory = Path(env["GH_CONFIG_DIR"])
                used.append(directory)
                if "user" in args:
                    for path, content in original.items():
                        copy = directory / path.name
                        self.assertEqual(copy.read_bytes(), content)
                        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
                        copy.write_bytes(content + b"\n")
                    if fail:
                        return 1, ""
            return result

        for fail in (False, True):
            used = []
            for path, content in original.items():
                path.write_bytes(content)
            with self.subTest(fail=fail), patch.object(setup, "probe", migrating_gh):
                ok, lines = setup.github_verify(self.repo, "@default")
                self.assertEqual({path: path.read_bytes() for path in original}, original)
                self.assertEqual(ok, not fail, lines)
                self.assertEqual(len(used), 1 if fail else 3)
                self.assertEqual(len(set(used)), 1)
                self.assertFalse(used[0].exists())

    def test_author_overrides_are_resolved_by_git(self):
        cases = (("Project Author", None), (None, "repo@example.invalid"),
                 ("Project Author", "repo@example.invalid"))
        for index, (name, email) in enumerate(cases):
            with self.subTest(name=name, email=email):
                owner = f"case{index}"
                repo = self.checkout(owner)
                if name:
                    self.local(repo, "config", "author.name", name)
                if email:
                    self.local(repo, "config", "author.email", email)
                ok, lines = setup.github_verify(repo, "@default")
                self.assertTrue(ok, lines)
                expected = (name or "Author " + owner) + " <" + (email or owner + "@example.invalid") + ">"
                self.assertIn("Autor Git · " + expected, lines)

    def test_sensitive_author_is_not_displayed(self):
        self.local(self.repo, "config", "author.name", "https://sensitive@example.invalid")
        ok, lines = setup.github_verify(self.repo, "@default")
        self.assertTrue(ok, lines)
        self.assertIn("Autor Git · sin confirmar", lines)
        self.assertNotIn("sensitive", str(lines))

    def test_custom_native_directory_and_missing_author(self):
        custom = self.home / "private-gh"
        self.session(custom, "other")
        self.local(self.repo, "config", "--unset", "user.email")
        with patch.dict(os.environ, {"GH_CONFIG_DIR": str(custom)}):
            ok, lines = setup.github_verify(self.repo, "@default")
        self.assertTrue(ok, lines)
        self.assertIn("Cuenta gh · other", lines)
        self.assertIn("Autor Git · sin confirmar", lines)
        self.assertEqual(self.default.read_text(), "operator")

    def test_missing_native_config_blocks_before_gh_can_migrate_credentials(self):
        hosts = self.session(setup.github_root(create=True) / "alice", "alice")
        (hosts.parent / "config.yml").unlink()
        self.assertFalse(setup.github_verify(self.repo, "alice")[0])
        self.assertFalse(self.calls)
        self.assertEqual(hosts.read_text(), "alice")

    def test_unsafe_or_wrong_session_never_falls_back(self):
        root = setup.github_root(create=True)
        hosts = self.session(root / "alice", "bob")
        self.assertFalse(setup.github_verify(self.repo, "alice")[0])
        self.assertEqual(len(self.calls), 1)
        with patch.dict(os.environ, {"GH_CONFIG_DIR": str(hosts.parent)}), self.assertRaises(PermissionError):
            setup.github_action(self.ui, "disconnect", "alice")
        hosts.unlink()
        hosts.symlink_to(self.default)
        with self.assertRaises(PermissionError):
            setup.github_action(self.ui, "disconnect", "alice")
        self.assertFalse(setup.github_verify(self.repo, "alice")[0])
        self.assertEqual(self.default.read_text(), "operator")

"""Supabase CLI 3.7.0 contracts with synthetic sessions and checkouts only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_administration import RecordingUI, selector, setup, tui


class Supabase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "SUPABASE_ACCESS_TOKEN": "private", "SUPABASE_PROJECT_ID": "other",
            "SUPABASE_HOME": "other", "SUPABASE_WORKDIR": "other", "SUPABASE_PROFILE": "other", "SUPABASE_API_URL": "other"}))
        self.cwd = self.enterContext(patch.object(Path, "cwd", return_value=self.root))
        self.run = self.enterContext(patch.object(subprocess, "run", side_effect=self.cli))
        self.enterContext(patch.object(setup, "binary_version", return_value="3.7.0"))
        self.launch = self.enterContext(patch.object(setup, "execute"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.user = {"email": "user@example.invalid", "id": "private-id"}
        self.primary = self.root / ".supabase"
        self.other = "second@example.invalid"
        self.secondary = self.primary / "accounts" / self.other
        for home in (self.primary, self.secondary.parent, self.secondary):
            home.mkdir(mode=0o700)
        self.write_session(self.primary)
        self.write_session(self.secondary)
        self.orgs = [{"id": "org-a", "slug": "alpha"}, {"id": "org-b", "slug": "beta"}]
        self.projects = [dict(name="same", ref=letter * 20, organization_id=org["id"],
                              organization_slug=org["slug"], status="ACTIVE_HEALTHY",
                              database={"host": "private"}) for letter, org in zip("ab", self.orgs)]
        self.args = ["--account", self.user["email"], "--org", "alpha", "--project-ref", "a" * 20, "--verify"]
        self.temp = self.root / "supabase/.temp"
        self.temp.mkdir(parents=True)
        self.link = self.temp / "project-ref"
        self.stack = self.temp.parent / ".link.json"

    def tearDown(self):
        for value in ("private", "@example.invalid", "a" * 20, "b" * 20):
            self.assertNotIn(value, self.out.getvalue() + self.err.getvalue())
        self.launch.assert_not_called()

    @staticmethod
    def write_session(home):
        with open(home / "access-token", "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
            f.write("private-fixture")

    def cli(self, args, **kwargs):
        self.assertEqual(kwargs["cwd"], "/")
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        env = kwargs["env"]
        self.assertEqual({key for key in env if key.startswith("SUPABASE_")},
                         {"SUPABASE_HOME", "SUPABASE_NO_KEYRING"})
        self.assertEqual(env["SUPABASE_NO_KEYRING"], "1")
        home = Path(env["SUPABASE_HOME"])
        if args[1] == "logout":
            self.assertEqual(args, ["supabase", "logout", "--profile", "supabase", "--yes"])
            (home / "access-token").unlink()
            return subprocess.CompletedProcess(args, 0, "", "private")
        self.assertEqual(args[0], "supabase")
        self.assertEqual(args[-4:], ["--profile", "supabase", "--output-format", "json"])
        if home == self.primary:
            user = self.user
        elif home == self.secondary:
            user = dict(email=self.other, id="private-second")
        else:
            user = dict(email=self.login_email, id=self.login_id)
        data = {("whoami",): user, ("orgs", "list"): {"message": "", "organizations": self.orgs},
                ("projects", "list"): {"message": "", "projects": self.projects}}[tuple(args[1:-4])]
        return subprocess.CompletedProcess(args, 0, json.dumps(data), "private")

    def test_concurrent_jobs_same_name_different_orgs_and_links(self):
        local = threading.local()
        self.cwd.side_effect = lambda: local.cwd
        barrier = threading.Barrier(2, timeout=5)

        def concurrent(args, **kwargs):
            if args[1] == "projects":
                barrier.wait()
            return self.cli(args, **kwargs)

        def job(project):
            local.cwd = self.root / project["organization_slug"]
            link = local.cwd / "supabase/.temp/project-ref"
            link.parent.mkdir(parents=True)
            link.write_text(project["ref"])
            args = [*self.args[:3], project["organization_slug"], "--project-ref", project["ref"], "--verify"]
            result = selector.main(["supabase", *args])
            self.assertEqual(link.read_text(), project["ref"])
            return result

        self.run.side_effect = concurrent
        with (patch.object(selector.project_local, "managed_revision", return_value="a" * 40),
              patch.object(selector, "load_tool", return_value=setup), patch.object(setup, "activate_native_paths"),
              ThreadPoolExecutor(max_workers=2) as pool):
            self.assertEqual(list(pool.map(job, self.projects)), [0, 0])
        self.assertEqual(self.out.getvalue().split(), ["SUPABASE_PROJECT_VERIFIED"] * 2)
        self.assertEqual(self.run.call_count, 8)

    def test_unlinked_checkout_never_links_or_uses_default(self):
        self.assertEqual(setup.supabase_command(self.args), 0)
        self.assertFalse(self.link.exists() or self.stack.exists())
        self.assertEqual([call.args[0][1] for call in self.run.call_args_list],
                         ["whoami", "orgs", "projects", "whoami"])
        self.assertEqual(os.environ["SUPABASE_ACCESS_TOKEN"], "private")

    def test_invalid_arguments_never_probe(self):
        for args in ([], self.args[:-1], self.args[:-3] + ["--verify"], [*self.args, "--link"],
                     [*self.args[:3], "../bad", *self.args[4:]], ["--account", "bad", *self.args[2:]],
                     *([*self.args[:5], ref, "--verify"] for ref in ("", "same", "1" * 20, "A" * 20))):
            self.assertEqual(setup.supabase_command(args), 2)
        self.run.assert_not_called()

    def test_missing_or_ambiguous_organization(self):
        alpha, beta = self.orgs
        for self.orgs in ([beta], [alpha, alpha], [{}], [dict(alpha, id="")]):
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertNotIn("projects", [call.args[0][1] for call in self.run.call_args_list])

    def test_inaccessible_inactive_ambiguous_or_wrong_organization(self):
        first, second = self.projects
        for self.projects in ([second], [first, first], [dict(first, organization_id="org-b")],
                              [dict(first, organization_slug="beta")], [dict(first, status="INACTIVE")],
                              [dict(first, status=None)], [None], {"error": "private"}):
            self.assertEqual(setup.supabase_command(self.args), 1)

    def test_project_response_requires_native_envelope(self):
        self.run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(value))
                                for value in (self.user, {"organizations": self.orgs}, self.projects)]
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

    def test_wrong_identity_expired_session_timeout_or_invalid_json(self):
        for result in (subprocess.CompletedProcess([], 1, "private", "private"),
                       subprocess.TimeoutExpired("private", 1),
                       *(subprocess.CompletedProcess([], 0, body) for body in
                         ("private", "null", '{"id":1,"id":2}', '{"email":"user@example.invalid"}',
                          '{"id":"private","email":"other@example.invalid"}'))):
            self.run.side_effect = [result]
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

    def test_identity_or_link_changed_during_read(self):
        def change(args, **kwargs):
            if args[1] == "projects":
                if change_identity:
                    self.user["id"] = "another"
                else:
                    self.link.write_text("b" * 20)
            return self.cli(args, **kwargs)

        self.run.side_effect = change
        for change_identity in (True, False):
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

    def test_nested_legacy_conflict_and_unsafe_files(self):
        self.cwd.return_value = self.root / "nested"
        self.cwd.return_value.mkdir()
        for value in ("b" * 20, "", "private", "a" * (1024 * 1024 + 1)):
            self.link.write_text(value)
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.link.unlink()
        self.link.symlink_to("missing")
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.link.unlink()
        os.mkfifo(self.link)
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.temp.rename(self.root / "other")
        self.temp.symlink_to(self.root / "other", target_is_directory=True)
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.run.assert_not_called()

    def test_parent_cache_and_active_branch_must_agree(self):
        cached = self.temp / "linked-project.json"
        self.link.write_text("a" * 20 + "\n")
        for parent in (self.projects[1], dict(self.projects[0], organization_slug="beta")):
            cached.write_text(json.dumps(parent))
            self.assertEqual(setup.supabase_command(self.args), 1)
        cached.write_text(json.dumps(self.projects[0]))
        for parent, branch in ((0, 1), (1, 0)):
            self.stack.write_text(json.dumps(dict(project=self.projects[parent], fetchedAt="now",
                                                  active_branch=self.projects[branch])))
            self.assertEqual(setup.supabase_command(self.args), 1)
        for value in ("{}", '{"project":null,"project":{}}', "private", "[]"):
            self.stack.write_text(value)
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.run.assert_not_called()
        self.stack.write_text(json.dumps(dict(project=self.projects[0], fetchedAt="now",
                                              active_branch=self.projects[0])))
        self.assertEqual(setup.supabase_command(self.args), 0)
        cached.write_text(json.dumps(dict(self.projects[0], organization_id="wrong")))
        self.assertEqual(setup.supabase_command(self.args), 1)

    def test_two_identities_concurrent_without_global_switch(self):
        barrier = threading.Barrier(2, timeout=5)
        seen = {self.primary: [], self.secondary: []}

        def concurrent(args, **kwargs):
            home = Path(kwargs["env"]["SUPABASE_HOME"])
            seen[home].append(args[1])
            if args[1] == "projects":
                barrier.wait()
            result = self.cli(args, **kwargs)
            if args[1] == "projects":
                result.stdout = json.dumps({"projects": [self.projects[int(home == self.secondary)]]})
            return result

        self.run.side_effect = concurrent
        second = ["--account", self.other, "--org", "beta", "--project-ref", "b" * 20, "--verify"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(setup.supabase_command, (self.args, second))), [0, 0])
        for calls in seen.values():
            self.assertEqual(calls, ["whoami", "orgs", "projects", "whoami"])
        self.assertEqual(os.environ["SUPABASE_HOME"], "other")
        self.assertEqual(self.out.getvalue().split(), ["SUPABASE_PROJECT_VERIFIED"] * 2)

    def test_missing_changed_or_inaccessible_session_never_falls_back(self):
        second = ["--account", self.other, *self.args[2:]]
        token = self.secondary / "access-token"
        token.unlink()
        self.assertEqual(setup.supabase_command(second), 1)
        token.symlink_to(self.primary / "access-token")
        self.assertEqual(setup.supabase_command(second), 1)
        token.unlink()
        self.write_session(self.secondary)
        self.run.assert_not_called()
        self.run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(self.user))]
        self.assertEqual(setup.supabase_command(second), 1)
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.kwargs["env"]["SUPABASE_HOME"], str(self.secondary))

        def switch(args, **kwargs):
            if args[1] == "orgs":
                token.unlink()
                self.write_session(self.secondary)
            return self.cli(args, **kwargs)

        self.run.side_effect = switch
        self.assertEqual(setup.supabase_command(second), 1)
        self.assertNotIn("projects", [call.args[0][1] for call in self.run.call_args_list])

    def test_reject_path_components_and_symlinked_account_root(self):
        for email in ("../user@example.invalid", "x/y@example.invalid", "a:b@example.invalid"):
            self.assertEqual(setup.supabase_command(["--account", email, *self.args[2:]]), 2)
        folder = self.secondary.parent
        folder.rename(self.root / "other")
        folder.symlink_to(self.root / "other", target_is_directory=True)
        self.assertEqual(setup.supabase_command(["--account", self.other, *self.args[2:]]), 1)
        self.run.assert_not_called()

    def menu(self, *choices, consent=True):
        ui = RecordingUI(consent)
        ui.entry = Mock(return_value=None)
        ui.menu = Mock(side_effect=[*choices, "back"])
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=ui).native("Supabase")
        return ui

    def test_tui_single_add_then_select_verify_and_cancel(self):
        token = self.secondary / "access-token"
        token.unlink()
        ui = self.menu("add", consent=False)
        self.assertIn(("add", "Agregar cuenta"), ui.menu.call_args_list[0].args[1])
        self.assertIn(self.user["email"], str(ui.menu.call_args_list[0].kwargs["descriptions"]))
        self.assertFalse(token.exists())
        self.write_session(self.secondary)
        row = "account:" + self.other
        for choice in ("back", "repair", "disconnect"):
            ui = self.menu(row, choice, consent=False)
            self.assertIn((row, self.other), ui.menu.call_args_list[0].args[1])
            self.assertIn(self.other, ui.menu.call_args_list[1].args[0])
            self.assertTrue(token.exists())
        ui = self.menu(row, "verify")
        self.assertIn("Conexión confirmada", str(ui.shown))
        self.assertEqual([call.kwargs["env"]["SUPABASE_HOME"] for call in self.run.call_args_list
                          if call.args[0][1] == "projects"], [str(self.secondary)])
        self.assertNotIn("private", str(ui.shown))

    def login(self, email, code=0, identifier=None):
        def launch(args, *, cwd, env):
            self.assertEqual(args, ["supabase", "login", "--profile", "supabase"])
            self.assertEqual(cwd, "/")
            self.assertNotIn("SUPABASE_ACCESS_TOKEN", env)
            stage = Path(env["SUPABASE_HOME"])
            self.assertNotIn(stage, (self.primary, self.secondary))
            self.write_session(stage)
            self.login_email = email
            self.login_id = identifier or (self.user["id"] if email == self.user["email"] else "private-second")
            return code
        return patch.object(setup, "execute", side_effect=launch)

    def test_wrong_secondary_identity_before_menu_blocks_both_actions(self):
        def wrong_identity(args, **kwargs):
            if args[1] == "whoami" and kwargs["env"]["SUPABASE_HOME"] == str(self.secondary):
                user = dict(email="third@example.invalid", id="private-third")
                return subprocess.CompletedProcess(args, 0, json.dumps(user))
            return self.cli(args, **kwargs)

        self.run.side_effect = wrong_identity
        before = setup.supabase_accounts()
        for action in ("repair", "disconnect"):
            with self.subTest(action=action), self.login(self.other) as login:
                ui = self.menu("account:" + self.other, action)
                self.assertFalse(ui.confirmations)
                self.assertIn("identidad", str(ui.shown))
                self.assertNotIn("third@example.invalid", str(ui.shown))
                login.assert_not_called()
                self.assertEqual(setup.supabase_accounts(), before)
        self.assertFalse(any(c.args[0][1] == "logout" for c in self.run.call_args_list))

    def test_unavailable_identity_preserves_primary_and_secondary(self):
        self.run.side_effect = lambda *args, **kwargs: subprocess.CompletedProcess([], 1, "", "private")
        before = setup.supabase_accounts()
        for email in ("", self.other):
            for action in ("repair", "disconnect"):
                with self.subTest(email=email, action=action):
                    ui = self.menu("account:" + email, action)
                    self.assertFalse(ui.confirmations)
                    ui.entry.assert_not_called()
                    self.assertIn("vencida", str(ui.shown))
                    self.assertNotIn("private", str(ui.shown))
                    self.assertEqual(setup.supabase_accounts(), before)
        self.assertTrue(all(c.args[0][1] == "whoami" for c in self.run.call_args_list))

    def test_identity_changes_after_confirmation_without_file_change(self):
        before = setup.supabase_accounts()
        for action in ("repair", "disconnect"):
            calls = []

            def changed(args, **kwargs):
                if args[1] == "whoami" and kwargs["env"]["SUPABASE_HOME"] == str(self.secondary):
                    calls.append(args)
                    if len(calls) > 1:
                        return subprocess.CompletedProcess(args, 0, json.dumps(dict(email=self.other, id="new-id")))
                return self.cli(args, **kwargs)

            self.run.side_effect = changed
            with self.subTest(action=action), self.login(self.other):
                ui = self.menu("account:" + self.other, action)
                self.assertIn(self.other, str(ui.confirmations))
                self.assertGreaterEqual(len(calls), 2)
                self.assertEqual(setup.supabase_accounts(), before)
                self.assertFalse(list(self.primary.glob(".login-*")))
        self.assertFalse(any(c.args[0][1] == "logout" for c in self.run.call_args_list))

    def test_same_email_different_native_id_cannot_replace_session(self):
        before = setup.supabase_accounts()
        with self.login(self.other, identifier="different-id"):
            ui = self.menu("account:" + self.other, "repair")
        self.assertIn("Cuenta distinta", str(ui.shown))
        self.assertEqual(setup.supabase_accounts(), before)
        self.assertFalse(list(self.primary.glob(".login-*")))

    def test_native_add_reconnect_disconnect_leave_primary_untouched(self):
        before = setup.supabase_stamp(self.primary)
        token = self.secondary / "access-token"
        token.unlink()
        with self.login(self.other):
            ui = self.menu("add")
            self.assertIn("Cuenta conectada", str(ui.shown))
            first = setup.supabase_stamp(self.secondary)
            self.assertTrue(first)
            self.menu("account:" + self.other, "repair")
            self.assertNotEqual(setup.supabase_stamp(self.secondary), first)
        ui = self.menu("account:" + self.other, "disconnect")
        self.assertIn("Sesión local retirada", str(ui.shown))
        self.assertFalse(token.exists())
        self.assertEqual(setup.supabase_stamp(self.primary), before)
        self.assertEqual(setup.supabase_command(self.args), 0)

    def test_readd_last_disconnected_account_with_empty_directory(self):
        self.menu("account:" + self.other, "disconnect")
        self.menu("disconnect")
        self.assertEqual(setup.supabase_accounts(), {})
        with self.login(self.other):
            self.menu("add")
        self.assertEqual(list(setup.supabase_accounts()), [self.other])
        self.assertFalse((self.primary / "access-token").exists())
        self.assertEqual(setup.supabase_command(["--account", self.other, *self.args[2:]]), 0)

    def test_first_login_and_primary_repair_keep_other_accounts_isolated(self):
        for home in (self.primary, self.secondary):
            (home / "access-token").unlink()
        with self.login(self.user["email"]):
            self.menu("add")
        first = setup.supabase_stamp(self.primary)
        self.assertTrue(first)
        self.write_session(self.secondary)
        other = setup.supabase_stamp(self.secondary)
        with self.login(self.user["email"]):
            self.menu("account:" + self.user["email"], "repair")
        self.assertNotEqual(setup.supabase_stamp(self.primary), first)
        self.assertEqual(setup.supabase_stamp(self.secondary), other)

    def test_stale_menu_cannot_overwrite_concurrent_login(self):
        accounts = setup.supabase_accounts()
        before = setup.supabase_stamp(self.primary)
        with self.login(self.user["email"]), setup.supabase_change(self.primary):
            with self.assertRaises(BlockingIOError):
                setup.supabase_action(RecordingUI(), accounts, "repair", self.user["email"])
        self.assertEqual(setup.supabase_stamp(self.primary), before)
        self.assertFalse(list(self.primary.glob(".login-*")))

    def test_cancelled_wrong_or_duplicate_login_preserves_sessions(self):
        accounts = setup.supabase_accounts()
        for email, code, actions in ((self.other, 1, ["account:" + self.other, "repair"]),
                                     (self.user["email"], 0, ["account:" + self.other, "repair"]),
                                     (self.user["email"], 0, ["add"]), (self.other, 0, ["add"])):
            with self.login(email, code):
                self.menu(*actions)
            self.assertEqual(setup.supabase_accounts(), accounts)
            self.assertFalse(list(self.primary.glob(".login-*")))

    def test_no_implicit_disconnect_after_change_or_with_old_cli(self):
        sessions = setup.supabase_accounts()
        token = self.secondary / "access-token"
        token.unlink()
        self.write_session(self.secondary)
        ui = RecordingUI()
        setup.supabase_action(ui, sessions, "disconnect", self.other)
        self.assertFalse(ui.confirmations)
        self.assertIn("identidad", str(ui.shown))
        with patch.object(setup, "binary_version", return_value="2.99.0"):
            self.menu("account:" + self.other, "disconnect")
            self.assertEqual(setup.supabase_command(["--account", self.other, *self.args[2:]]), 1)
        self.assertTrue(token.exists())
        self.assertFalse(any(c.args[0][1] == "logout" for c in self.run.call_args_list))

    def test_diagnostics_require_explicit_account_when_ambiguous(self):
        self.assertEqual(setup.integration_verify(self.root, "Supabase"), 1)
        self.assertIn("account_required", self.out.getvalue())
        self.assertNotIn("projects", [c.args[0][1] for c in self.run.call_args_list])
        (self.primary / "access-token").unlink()
        self.assertEqual(setup.integration_verify(self.root, "Supabase"), 0)

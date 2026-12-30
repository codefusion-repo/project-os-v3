"""Vercel CLI 69.4 contracts with synthetic responses, homes and links."""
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


class Vercel(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "PATH": "/fixture", "VERCEL_TOKEN": "private",
            "VERCEL_API_URL": "other", "NOW_TOKEN": "private", "VERCEL_ORG_ID": "team_B",
            "VERCEL_PROJECT_ID": "prj_B", "NODE_OPTIONS": "other", "VERCEL_AUTH_CONFIG_DIR": "other",
            "VERCEL_TOKEN_STORAGE": "keyring", "XDG_DATA_HOME": "other", "XDG_CONFIG_HOME": "other"}, clear=True))
        self.cwd = self.enterContext(patch.object(Path, "cwd", return_value=self.root))
        self.link = self.root / ".vercel/project.json"
        self.run = self.enterContext(patch.object(subprocess, "run", side_effect=self.cli))
        self.launch = self.enterContext(patch.object(setup, "execute"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.user = {"user": {"id": "user123", "email": "private"}}
        self.teams = [{"id": "team_A", "slug": "first"}, {"id": "team_B", "slug": "second"}]
        self.projects = [{"name": "same", "id": "prj_" + key, "accountId": "team_" + key} for key in "AB"]
        self.args = ["--user", "user123", "--team", "team_A", "--project", "prj_A", "--verify"]

    def tearDown(self):
        for value in ("private", "team_", "prj_", "user123"):
            self.assertNotIn(value, self.out.getvalue() + self.err.getvalue())
        self.launch.assert_not_called()

    def cli(self, args, **kwargs):
        self.assertEqual(kwargs["cwd"], "/")
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        env = kwargs["env"]
        self.assertEqual(env["CI"], "1")
        user = self.user
        if args[-2] == "--global-config":
            directory = Path(args[-1])
            self.assertEqual(env["VERCEL_AUTH_CONFIG_DIR"], str(directory))
            self.assertEqual(env["VERCEL_TOKEN_STORAGE"], "file")
            self.assertNotIn("XDG_DATA_HOME", env)
            self.assertNotIn("XDG_CONFIG_HOME", env)
            self.assertTrue(directory.is_relative_to(self.root))
            user = {"user": {"id": self.login_user if directory.name == "new" else directory.name}}
            args = args[:-2]
        self.assertFalse(any(k.startswith(("VERCEL_", "NOW_", "NODE_")) for k in env
                             if k not in ("VERCEL_AUTH_CONFIG_DIR", "VERCEL_TOKEN_STORAGE")))
        if user is self.user:
            self.assertNotIn("VERCEL_AUTH_CONFIG_DIR", env)
            self.assertNotIn("VERCEL_TOKEN_STORAGE", env)
        self.assertEqual(args[:2], ["vercel", "api"])
        self.assertEqual(args[3:5], ["--raw", "--non-interactive"])
        endpoint = args[2]
        if endpoint == "/v2/user":
            self.assertEqual(args[5:], [])
            data = user
        elif endpoint == "/v2/teams":
            self.assertEqual(args[5:], ["--paginate"])
            data = self.teams
        elif endpoint == "/v10/projects":
            self.assertEqual(args[5:], ["--scope", args[6], "--paginate"])
            data = [row for row in self.projects if row["accountId"] == args[6]]
        else:
            data, = [row for row in self.projects if endpoint == "/v9/projects/" + row["id"]]
            self.assertEqual(args[5:], ["--scope", data["accountId"]])
        return subprocess.CompletedProcess(args, 0, json.dumps(data), "private")

    def profile(self, name="work", user="second"):
        directory = setup.vercel_root(create=True) / name / user
        directory.parent.mkdir(mode=0o700)
        directory.mkdir(mode=0o700)
        (directory / "auth.json").touch(mode=0o600)
        return directory

    def login(self, args, **kwargs):
        self.assertEqual(args[:3], ["vercel", "login", "--global-config"])
        self.assertEqual(kwargs, {"cwd": "/"})
        env = setup.native_environment(args)
        self.assertEqual(env["VERCEL_AUTH_CONFIG_DIR"], args[3])
        self.assertEqual(env["VERCEL_TOKEN_STORAGE"], "file")
        self.assertFalse({"VERCEL_TOKEN", "VERCEL_API_URL", "NOW_TOKEN", "NODE_OPTIONS",
                          "XDG_DATA_HOME", "XDG_CONFIG_HOME", "VERCEL_ORG_ID", "VERCEL_PROJECT_ID"} & env.keys())
        directory = Path(args[3])
        self.assertTrue(setup.owned_directory(directory, private=True))
        (directory / "credentials.json").touch(mode=0o600)
        return 0

    def menu(self, *choices, consent=False, alias="work"):
        ui = RecordingUI(consent)
        ui.menu = Mock(side_effect=choices)
        ui.entry = Mock(return_value=alias)
        ui.command_result = ui.show
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=ui).native("Vercel")
        self.assertNotIn("private", str(ui.shown) + str(ui.menu.call_args_list))
        self.assertNotIn("disconnect", dict(ui.menu.call_args_list[0].args[1]))
        return ui

    def test_job_discovers_projects_for_explicit_profile(self):
        directory = self.profile()
        session = setup.vercel_accounts([])["work"]
        teams = setup.vercel_read("/v2/teams", session, paginate=True)
        self.assertEqual(teams, self.teams)
        for team in teams:
            projects = setup.vercel_read("/v10/projects", session, team=team["id"], paginate=True)
            self.assertEqual(projects, [row for row in self.projects if row["accountId"] == team["id"]])
        for call in self.run.call_args_list:
            self.assertEqual(call.args[0][-2:], ["--global-config", str(directory)])

    def test_tui_only_verifies_identity_even_with_a_conflicting_link(self):
        self.link.parent.mkdir()
        self.link.write_text('{"orgId":"team_B","projectId":"prj_B"}')
        ui = self.menu("account:default", "verify", "back")
        self.assertEqual(set(dict(ui.menu.call_args_list[0].args[1])),
                         {"account:default", "add", "versions", "skills", "back"})
        self.assertIn("user123", str(ui.shown))
        self.assertEqual(self.run.call_count, 1)
        self.run.side_effect = [subprocess.CompletedProcess([], 1, "private", "private")]
        self.assertIn("sesión", str(self.menu("account:default", "verify", "back").shown))

    def test_session_reuse_and_explicit_reconnect_only(self):
        ui = self.menu("account:default", "verify", "account:default", "repair", "back")
        self.assertIn("user123", str(ui.shown))
        self.assertIn("Jobs", str(ui.confirmations))
        self.assertEqual(self.run.call_count, 1)
        with patch.object(setup, "execute", return_value=0) as login:
            ui = self.menu("account:default", "repair", "back", consent=True)
            login.assert_called_once_with(["vercel", "login"], cwd="/")
            self.assertIn("user123", str(ui.shown))
        self.assertFalse(setup.native_disconnect("Vercel", setup.NATIVE["Vercel"], ui, root=self.root))

    def test_jobs_allow_isolated_login_and_repair_but_protect_default_and_disconnect(self):
        self.login_user = "second"
        (self.root / ".project-os-bridge").mkdir()
        for alias, status in (("busy", {"active_jobs": 1}), ("unknown", {"jobs_unverified": True}),
                              ("pending", {"unconfirmed_process_trees": 1}), ("missing", {"prepared": True})):
            before = setup.vercel_accounts([])
            with (self.subTest(alias=alias), patch.object(tui.Administration, "status", return_value=status),
                  patch.object(setup, "execute", side_effect=self.login) as login):
                ui = self.menu("add", "back", consent=True, alias=alias)
                login.assert_called_once()
                self.assertNotIn("Espera", str(ui.confirmations))
                after = setup.vercel_accounts([])
                self.assertEqual(after[alias][0].name, "second")
                self.assertEqual(after.keys() - before.keys(), {alias})
                self.assertEqual({key: after[key] for key in before}, before)
                login.reset_mock()
                profile = "account:" + alias
                self.menu(profile, "repair", "back", consent=True)
                login.assert_called_once()
                self.assertNotEqual(after[alias], setup.vercel_profile(alias))
                after = setup.vercel_accounts([])
                login.reset_mock()
                ui = self.menu("add", profile, "disconnect", "account:default", "repair",
                               profile, "verify", "back", consent=True, alias=alias)
                self.assertFalse(ui.confirmations)
                login.assert_not_called()
                self.assertIn("second", str(ui.shown))
                self.assertEqual(setup.vercel_accounts([]), after)

    def test_account_list_with_legacy_cli_metadata(self):
        for alias, user in (("work", "second"), ("personal", "third")):
            directory = self.profile(alias, user)
            residue = directory.parent / "new"
            residue.mkdir(mode=0o755)
            for name in ("config.json", "telemetry-version-context.json"):
                (residue / name).touch()
            self.assertEqual(setup.vercel_profile(alias)[0], directory)
            args = ["--account", alias, "--user", user, *self.args[2:]]
            self.assertEqual(setup.vercel_command(args), 0)
            self.assertTrue((residue / "config.json").exists())
        ui = self.menu("account:personal", "verify", "back")
        self.assertEqual(list(dict(ui.menu.call_args_list[0].args[1])),
                         ["account:default", "account:personal", "account:work", "add", "versions", "skills", "back"])
        self.assertIn("third", str(ui.shown))

    def test_ambiguous_or_untrusted_sibling_never_uses_default(self):
        folder = self.profile().parent
        residue = folder / "new"
        residue.mkdir(mode=0o700)

        def reject():
            with self.assertRaises((PermissionError, ValueError)):
                setup.vercel_profile("work")
            self.assertEqual(setup.vercel_command(["--account", "work", *self.args]), 1)
            self.run.assert_not_called()

        for name in ("auth.json", "credentials.json", "other"):
            (residue / name).touch(mode=0o600)
            reject()
            (residue / name).unlink()
        (residue / "config.json").symlink_to(folder / "second/config.json")
        reject()
        (residue / "config.json").unlink()
        residue.rename(folder / "another")
        reject()
        (folder / "another").rmdir()
        residue.symlink_to(folder / "second")
        reject()

    def test_late_metadata_stays_outside_published_profile(self):
        self.login_user = "second"
        rename = Path.rename

        def late_write(source, target):
            result = rename(source, target)
            if source.name == "new":
                source.mkdir()
                (source / "config.json").touch()
            return result

        with patch.object(setup, "execute", side_effect=self.login), patch.object(Path, "rename", late_write):
            self.menu("add", "back", consent=True)
        directory, = (setup.vercel_root() / "work").iterdir()
        self.assertEqual(directory.name, "second")

    def test_reconnect_during_job_preserves_reader_and_can_renew_other_profile(self):
        self.login_user = "second"
        self.profile()
        self.profile("other", "third")
        before = setup.vercel_accounts([])
        original = self.cli

        def during_read(args, **kwargs):
            if args[2] == "/v9/projects/prj_A":
                self.run.side_effect = original
                with (patch.object(tui.Administration, "status", return_value={"active_jobs": 1}),
                      patch.object(setup, "execute", side_effect=self.login)):
                    ui = self.menu("account:work", "repair", "back", consent=True)
                    self.assertIn("ocupado", str(ui.shown))
                    self.login_user = "third"
                    self.menu("account:other", "repair", "back", consent=True)
            return original(args, **kwargs)

        self.run.side_effect = during_read
        args = ["--account", "work", "--user", "second", *self.args[2:]]
        self.assertEqual(setup.vercel_command(args), 0)
        self.assertEqual(setup.vercel_profile("work"), before["work"])
        self.assertNotEqual(setup.vercel_profile("other"), before["other"])

    def test_add_requires_integrity_even_after_login(self):
        self.login_user = "second"
        invalid = {"mutation_reason": "distribution_unverified"}
        for status in (invalid, {"unavailable": True}):
            with patch.object(tui.Administration, "status", return_value=status):
                self.assertFalse(self.menu("add", "back", consent=True).confirmations)
        with (patch.object(tui.Administration, "status", side_effect=[{}, {}, invalid]),
              patch.object(setup, "execute", side_effect=self.login) as login):
            self.menu("add", "back", consent=True)
            login.assert_called_once()
        self.assertEqual(list(setup.vercel_root().iterdir()), [])

    def test_add_rejects_alias_claimed_during_login(self):
        self.login_user = "newuser"

        def competing_login(*args, **kwargs):
            self.profile()
            return self.login(*args, **kwargs)

        with (patch.object(tui.Administration, "status", return_value={"active_jobs": 1}),
              patch.object(setup, "execute", side_effect=competing_login)):
            self.menu("add", "back", consent=True)
        self.assertEqual(setup.vercel_profile("work")[0].name, "second")
        self.assertEqual(list(setup.vercel_root().iterdir()), [setup.vercel_root() / "work"])

    def test_add_select_verify_reconnect_and_disconnect_only_this_profile(self):
        self.login_user = "second"
        with patch.object(setup, "execute", side_effect=self.login) as login:
            ui = self.menu("add", "account:work", "verify",
                           "account:work", "repair", "back", consent=True)
            self.assertEqual(login.call_count, 2)
        self.assertIn("account:default", dict(ui.menu.call_args_list[1].args[1]))
        self.assertEqual(set(dict(ui.menu.call_args_list[2].args[1])),
                         {"verify", "repair", "disconnect", "back"})
        self.assertIn("second", str(ui.shown))
        home = setup.vercel_root() / "work/second"
        self.assertTrue((home / "credentials.json").is_file())
        self.assertEqual(sum(c.args[0][-1] == str(home) for c in self.run.call_args_list), 1)
        other = self.profile("personal", "third")
        self.menu("account:work", "disconnect", "back")
        self.assertTrue(home.exists())
        self.menu("account:work", "disconnect", "account:default", "verify", "back", consent=True)
        self.assertEqual(set(setup.vercel_accounts([])), {"personal", "default"})
        self.assertTrue(other.exists())
        self.assertNotIn("--global-config", self.run.call_args.args[0])
        self.assertFalse(self.link.parent.exists())

    def test_failed_login_wrong_browser_and_jobs_starting_during_login(self):
        self.menu("add", "back")
        with patch.object(setup, "execute", return_value=1):
            self.menu("add", "back", consent=True)
        self.assertEqual(list(setup.vercel_root().iterdir()), [])
        self.profile()
        before = setup.vercel_accounts([])
        with patch.object(setup, "execute", side_effect=self.login):
            self.login_user = "second"
            with patch.object(tui.Administration, "status", side_effect=[{}, {}, {"unavailable": True}]):
                self.menu("account:work", "repair", "back", consent=True)
            self.assertEqual(before, setup.vercel_accounts([]))
            self.login_user = "other"
            ui = self.menu("account:work", "repair", "back", consent=True)
            self.assertIn("no coincide", str(ui.shown))
            self.run.side_effect = [subprocess.CompletedProcess([], 1, "", "private")]
            self.menu("add", "back", consent=True, alias="another")
            self.assertEqual(before, setup.vercel_accounts([]))

    def test_interrupted_replacement_restores_only_previous_profile(self):
        self.login_user = "second"
        directory = self.profile()
        before = setup.vercel_accounts([])
        rename = Path.rename

        def interrupt(source, target):
            if target == directory.parent and source.name == "profile":
                raise KeyboardInterrupt
            return rename(source, target)

        with patch.object(setup, "execute", side_effect=self.login), patch.object(Path, "rename", interrupt):
            self.menu("account:work", "repair", "back", consent=True)
        self.assertEqual(before, setup.vercel_accounts([]))
        self.assertEqual(list(setup.vercel_root().iterdir()), [directory.parent])
        (directory / "unrelated").touch()
        self.menu("account:work", "disconnect", "back", consent=True)
        self.assertTrue((directory / "unrelated").exists())
        self.assertEqual(before, setup.vercel_accounts([]))

    def test_explicit_default_missing_profile_and_wrong_user(self):
        self.assertEqual(setup.vercel_command(["--account", "default", *self.args]), 0)
        self.profile()
        self.assertEqual(setup.vercel_command(["--account", "work", *self.args]), 1)
        self.menu("account:work", "disconnect", "back", consent=True)
        self.run.reset_mock()
        self.assertEqual(setup.vercel_command(["--account", "work", *self.args]), 1)
        self.run.assert_not_called()

    def test_alias_path_and_native_links_fail_closed(self):
        for name in ("", "Default", "a/b", "..", "-bad", "a" * 49):
            self.menu("add", "back", consent=True, alias=name)
            self.assertEqual(setup.vercel_command(["--account", name, *self.args]), 2)
        self.menu("add", "back", consent=True, alias="default")

        def verify():
            self.assertEqual(setup.vercel_command(["--account", "work", *self.args]), 1)
        verify()
        directory = self.profile()
        self.menu("add", "back", consent=True)
        (directory / "config.json").symlink_to("missing")
        verify()
        (directory / "config.json").unlink()
        folder = directory.parent
        folder.rename(self.root / "outside")
        folder.symlink_to(self.root / "outside")
        verify()
        self.run.assert_not_called()

    def test_profile_replaced_during_read_or_before_disconnect(self):
        directory = self.profile()

        def replace(args, **kwargs):
            (directory / "auth.json").unlink()
            (directory / "auth.json").touch(mode=0o600)
            return self.cli(args, **kwargs)
        accounts = setup.vercel_accounts([])
        self.run.side_effect = replace
        self.assertEqual(setup.vercel_command(["--account", "work", *self.args]), 1)
        self.assertEqual(self.run.call_count, 1)
        with self.assertRaises(ValueError):
            setup.vercel_change(RecordingUI(), accounts, "disconnect", "work", lambda action, account: True)
        self.assertTrue(directory.exists())

    def test_inventory_distinguishes_user_from_project(self):
        inventory = setup.integration_inventory(self.root, which=lambda _: None)
        method, = inventory["integrations"]["Vercel"]["authentication"]
        self.assertEqual(method["verify_project"], "luchtar " + setup.VERCEL_VERIFY)
        self.run.assert_not_called()
        self.assertEqual(setup.integration_verify(self.root, "Vercel"), 0)
        self.assertEqual(json.loads(self.out.getvalue())["state"], "verified")
        self.assertEqual(self.run.call_count, 1)

    def test_concurrent_jobs_verify_explicit_ids_and_preserve_links(self):
        self.profile("job-a", "userA")
        self.profile("job-b", "userB")
        local = threading.local()
        self.cwd.side_effect = lambda: local.cwd
        barrier = threading.Barrier(2, timeout=5)

        def concurrent(args, **kwargs):
            self.assertEqual(args[-2:], ["--global-config", str(local.profile)])
            if args[2].startswith("/v9/"):
                barrier.wait()
            return self.cli(args, **kwargs)

        def job(row):
            local.cwd = self.root / row["id"]
            link = local.cwd / ".vercel/project.json"
            link.parent.mkdir(parents=True)
            data = json.dumps(dict(orgId=row["accountId"], projectId=row["id"], projectName="same"))
            link.write_text(data)
            key = row["id"][-1]
            alias = "job-" + key.lower()
            local.profile = setup.vercel_root() / alias / ("user" + key)
            result = selector.main(["vercel", "--account", alias, "--user", "user" + key, "--team", row["accountId"],
                                    "--project", row["id"], "--verify"])
            self.assertEqual(link.read_text(), data)
            return result

        self.run.side_effect = concurrent
        with (patch.object(selector.project_local, "managed_revision", return_value="a" * 40),
              patch.object(selector, "load_tool", return_value=setup), patch.object(setup, "activate_native_paths"),
              ThreadPoolExecutor(max_workers=2) as pool):
            self.assertEqual(list(pool.map(job, self.projects)), [0, 0])
        self.assertEqual(self.out.getvalue().split(), ["VERCEL_PROJECT_VERIFIED"] * 2)
        self.assertEqual(self.run.call_count, 6)

    def test_invalid_arguments_never_probe(self):
        for args in ([], self.args[:-1], self.args + ["--prod"], [*self.args[:3], "slug", *self.args[4:]],
                     *([*self.args[:5], value, "--verify"] for value in ("same", "prj_A?x", "prj_../x"))):
            self.assertEqual(setup.vercel_command(args), 2)
        self.run.assert_not_called()

    def test_wrong_identity_owner_project_or_unusable_response(self):
        def response(value):
            return subprocess.CompletedProcess([], 0, json.dumps(value), "private")

        user = response(self.user)
        other = response({"user": {"id": "other"}})
        project = self.projects[0]
        for replies in ([other], [user, response(project), other],
                        [user, response(dict(project, id="prj_B"))],
                        [user, response(dict(project, accountId="team_B"))],
                        [user, response({"error": "private"})], [user, subprocess.TimeoutExpired([], 1)],
                        [user, subprocess.CompletedProcess([], 0, "private", "")],
                        [subprocess.CompletedProcess([], 1, "private", "private")]):
            self.run.side_effect = replies
            self.assertEqual(setup.vercel_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

    def test_conflicting_ancestor_malformed_ambiguous_or_linked_file(self):
        self.cwd.return_value = self.root / "sub"
        self.cwd.return_value.mkdir()
        self.link.parent.mkdir()
        for content in ('{"orgId":"team_B","projectId":"prj_A"}', '{"orgId":"team_A","projectId":"prj_B"}',
                        '{"orgId":"team_A","projectId":"prj_B","projectId":"prj_A"}', "private"):
            self.link.write_text(content)
            self.assertEqual(setup.vercel_command(self.args), 1)
            self.assertEqual(self.link.read_text(), content)
        self.link.unlink()
        self.link.symlink_to("absent")
        self.assertEqual(setup.vercel_command(self.args), 1)
        self.link.unlink()
        (self.link.parent / "repo.json").write_text("{}")
        self.assertEqual(setup.vercel_command(self.args), 1)
        self.run.assert_not_called()

    def test_link_changed_during_lookup(self):
        def change(args, **kwargs):
            if args[2].startswith("/v9/"):
                self.link.parent.mkdir()
                self.link.write_text('{"orgId":"team_B","projectId":"prj_B"}')
            return self.cli(args, **kwargs)
        self.run.side_effect = change
        self.assertEqual(setup.vercel_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

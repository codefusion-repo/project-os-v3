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
            "VERCEL_PROJECT_ID": "prj_B", "NODE_OPTIONS": "other"}, clear=True))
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
        self.assertFalse(any(k.startswith(("VERCEL_", "NOW_", "NODE_")) for k in env))
        self.assertEqual(args[:2], ["vercel", "api"])
        self.assertEqual(args[3:5], ["--raw", "--non-interactive"])
        endpoint = args[2]
        if endpoint == "/v2/user":
            self.assertEqual(args[5:], [])
            data = self.user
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

    def menu(self, *choices, consent=False):
        ui = RecordingUI(consent)
        ui.menu = Mock(side_effect=choices)
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=ui).native("Vercel")
        self.assertNotIn("private", str(ui.shown) + str(ui.menu.call_args_list))
        self.assertNotIn("disconnect", dict(ui.menu.call_args_list[0].args[1]))
        return ui

    def test_tui_release_one_target_then_verify_its_namesake(self):
        ui = self.menu("target", "team_B", "back", "target", "team_A", "back", "back")
        for call, key in zip((ui.menu.call_args_list[2], ui.menu.call_args_list[5]), "BA"):
            self.assertEqual(call.kwargs["descriptions"][:3],
                             ["Usuario · user123", "Equipo · team_" + key, "Proyecto · prj_" + key])
        self.assertFalse(self.link.parent.exists())
        self.assertFalse(ui.confirmations)
        self.assertEqual(os.environ["VERCEL_ORG_ID"], "team_B")

    def test_single_team_and_project_skip_selectors_and_cancel_multiple(self):
        self.menu("target", None, "back")
        self.assertEqual(self.run.call_count, 2)
        self.teams.pop()
        self.projects[1]["accountId"] = "team_A"
        self.menu("target", None, "back")
        self.assertEqual(self.run.call_count, 5)
        self.projects.pop()
        ui = self.menu("target", "back", "back")
        self.assertIn("Proyecto · prj_A", ui.menu.call_args_list[1].kwargs["descriptions"])

    def test_tui_ambiguous_empty_expired_or_local_conflict(self):
        first, second = self.teams
        for self.teams in ([], [first, first], [{"id": "--help"}]):
            self.assertTrue(self.menu("target", "back").shown)
        self.teams = [second]
        self.link.parent.mkdir()
        self.link.write_text('{"orgId":"team_A","projectId":"prj_A"}')
        self.assertIn("Vínculo", str(self.menu("target", "back").shown))
        self.run.side_effect = [subprocess.CompletedProcess([], 1, "private", "private")]
        self.assertIn("sesión", str(self.menu("target", "back").shown))

    def test_session_reuse_and_explicit_reconnect_only(self):
        ui = self.menu("verify", "repair", "back")
        self.assertIn("user123", str(ui.shown))
        self.assertIn("Jobs", str(ui.confirmations))
        self.assertEqual(self.run.call_count, 1)
        with patch.object(setup, "execute", return_value=0) as login:
            ui = self.menu("repair", "back", consent=True)
            login.assert_called_once_with(["vercel", "login"], cwd="/")
            self.assertIn("user123", str(ui.shown))
        self.assertFalse(setup.native_disconnect("Vercel", setup.NATIVE["Vercel"], ui, root=self.root))

    def test_active_or_unverified_jobs_prevent_login_but_not_reads(self):
        for status in ({"active_jobs": 1}, {"jobs_unverified": True}, {"unavailable": True}):
            with patch.object(tui.Administration, "status", return_value=status):
                ui = self.menu("repair", "verify", "back", consent=True)
                self.assertFalse(ui.confirmations)
                self.assertIn("user123", str(ui.shown))

    def test_inventory_distinguishes_user_from_project(self):
        inventory = setup.integration_inventory(self.root, which=lambda _: None)
        method, = inventory["integrations"]["Vercel"]["authentication"]
        self.assertEqual(method["verify_project"], "luchtar " + setup.VERCEL_VERIFY)
        self.run.assert_not_called()
        self.assertEqual(setup.integration_verify(self.root, "Vercel"), 0)
        self.assertEqual(json.loads(self.out.getvalue())["state"], "verified")
        self.assertEqual(self.run.call_count, 1)

    def test_concurrent_jobs_verify_explicit_ids_and_preserve_links(self):
        local = threading.local()
        self.cwd.side_effect = lambda: local.cwd
        barrier = threading.Barrier(2, timeout=5)

        def concurrent(args, **kwargs):
            if args[2].startswith("/v9/"):
                barrier.wait()
            return self.cli(args, **kwargs)

        def job(row):
            local.cwd = self.root / row["id"]
            link = local.cwd / ".vercel/project.json"
            link.parent.mkdir(parents=True)
            data = json.dumps(dict(orgId=row["accountId"], projectId=row["id"], projectName="same"))
            link.write_text(data)
            result = selector.main(["vercel", "--user", "user123", "--team", row["accountId"],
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

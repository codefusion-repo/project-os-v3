"""Netlify CLI 27 file sessions, scoped reads and the account menu."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_administration import RecordingUI, selector, setup, tui, write_netlify_fixture


def row(uid, token):
    return {"id": uid, "email": uid + "@example.invalid", "auth": {"token": token}}


class Netlify(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": "/fixture",
            "NETLIFY_AUTH_TOKEN": "ambient", "NODE_OPTIONS": "unsafe", "NETLIFY_SITE_ID": "other",
            "NETLIFY_API_URL": "other", "INFISICAL_TOKEN": "other"}, clear=True))
        self.cwd = self.home / "project/subdir"
        self.cwd.mkdir(parents=True)
        self.enterContext(patch.object(Path, "cwd", return_value=self.cwd))
        self.path = setup.netlify_file()
        self.path.parent.mkdir(parents=True)
        self.path.touch(mode=0o600)
        self.data = {"userId": "one", "users": {"one": row("one", "oauth1"), "two": row("two", "oauth2")},
                     "telemetryDisabled": True}
        self.path.write_text(json.dumps(self.data))
        write_netlify_fixture({"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"})
        self.enterContext(patch.object(setup, "credential_cli", return_value=("/fixture/netlify", "/bin")))
        self.secret = self.enterContext(patch.object(setup, "netlify_secret", return_value="service-token"))
        self.read = self.enterContext(patch.object(setup, "probe", side_effect=self.api))
        self.launch = self.enterContext(patch.object(setup, "execute", side_effect=self.login))
        self.stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.ui = RecordingUI()
        self.login_as = "two"
        self.oauth = ["--oauth", "one", "--team", "a", "--site", "left", "--verify"]
        self.pat = ["--service", "bot", "--team", "b", "--site", "right", "--verify"]

    def tearDown(self):
        output = self.stdout.getvalue() + self.stderr.getvalue() + str(self.ui.shown)
        for value in ("oauth1", "oauth2", "service-token", "new-secret", "sensitive-output"):
            self.assertNotIn(value, output)

    def api(self, args, *, cwd, env, **kwargs):
        self.assertEqual(args[:2], ["/fixture/netlify", "api"])
        self.assertEqual(env["HOME"], str(cwd))
        self.assertNotEqual(Path(cwd), self.home)
        self.assertFalse({"NETLIFY_SITE_ID", "NODE_OPTIONS", "INFISICAL_TOKEN", "NETLIFY_API_URL"} & env.keys())
        token = env["NETLIFY_AUTH_TOKEN"]
        self.assertNotIn(token, str(args))
        uid = {"oauth1": "one", "oauth2": "two", "service-token": "bot", "new-secret": self.login_as}[token]
        sites = [{"name": "same", "id": site, "account_id": team, "private": "sensitive-output"}
                 for site, team in (("left", "a"), ("right", "b"))]
        if args[2] == "getCurrentUser":
            return 0, json.dumps({"id": uid, "private": "sensitive-output"})
        if args[2] == "listSites":
            return 0, json.dumps(sites)
        self.assertEqual(args[2:4], ["getSite", "--data"])
        site = json.loads(args[4])["site_id"]
        if site != ("right" if uid == "bot" else "left"):
            return 1, "sensitive-output"
        return 0, json.dumps(next(r for r in sites if r["id"] == site))

    def login(self, args, *, cwd, env):
        self.assertEqual(args, ["/fixture/netlify", "login", "--new"])
        self.assertNotIn("NETLIFY_AUTH_TOKEN", env)
        self.assertNotIn("XDG_CONFIG_HOME", env)
        self.assertEqual(env["NETLIFY_USE_LEGACY_AUTH_STORAGE"], "1")
        self.stage = Path(cwd)
        path = self.stage / ".config/netlify/config.json"
        path.parent.mkdir(parents=True)
        path.touch(mode=0o600)
        path.write_text(json.dumps({"userId": self.login_as, "users": {
            self.login_as: row(self.login_as, "new-secret")}}))
        (self.stage / "cli-cache").touch()
        return 0

    def test_rows_each_open_a_menu_without_network(self):
        ui = Mock()
        ui.menu.side_effect = ["account:one", "back", "account:two", "back", "pat", "back", "back"]
        with patch.object(setup, "native_detect", return_value="Instalado"):
            tui.Administration(selector, setup, ui=ui).native("Netlify")
        menus = ui.menu.call_args_list
        options = dict(menus[0].args[1])
        self.assertIn("one@example.invalid", options["account:one"])
        self.assertIn("OAuth", options["account:two"])
        self.assertIn("Infisical", options["pat"])
        for menu in menus[1:6:2]:
            self.assertEqual(list(dict(menu.args[1])), ["verify", "repair", "disconnect", "back"])
        self.read.assert_not_called()
        self.secret.assert_not_called()

    def test_two_sites_same_name_and_wrong_team_or_user(self):
        self.assertEqual(setup.netlify_command(["--oauth", "one", "--sites"]), 0)
        self.assertEqual([s["team"] for s in json.loads(self.stdout.getvalue())["sites"]], ["a", "b"])
        self.assertEqual(setup.netlify_command(self.oauth), 0)
        self.assertEqual(setup.netlify_command(self.oauth[:3] + ["b"] + self.oauth[4:]), 1)
        self.secret.assert_not_called()
        self.assertEqual(setup.netlify_command(self.pat), 0)
        self.assertEqual(setup.netlify_command(["--service", "one"] + self.pat[2:]), 1)
        self.assertEqual(setup.netlify_command(self.pat + ["--auth=fixture"]), 2)
        self.assertEqual(setup.netlify_command(["--oauth", "one", "--verify"]), 2)
        self.assertEqual(setup.netlify_command(["--oauth", "one", "--sites", "--debug"]), 2)

    def test_service_inventory_pages_without_returning_private_fields(self):
        page = [{"id": str(i), "account_id": "team", "name": "site", "private": "sensitive-output"}
                for i in range(100)]
        self.read.side_effect = [(0, '{"id":"bot"}'), (0, json.dumps(page)), (0, "[]")]
        self.assertEqual(setup.netlify_command(["--service", "--sites"]), 0)
        self.assertEqual(len(json.loads(self.stdout.getvalue())["sites"]), 100)
        self.assertEqual(json.loads(self.read.call_args.args[0][-1]), {"page": 2, "per_page": 100})

    def test_conflicting_ancestor_link_never_changes_or_calls_provider(self):
        link = self.cwd.parent / ".netlify/state.json"
        link.parent.mkdir()
        link.write_text('{"siteId":"right"}')
        self.assertEqual(setup.netlify_command(self.oauth), 1)
        self.read.assert_not_called()
        self.assertEqual(setup.netlify_command(self.pat), 0)
        self.assertEqual(link.read_text(), '{"siteId":"right"}')
        self.assertFalse((self.cwd / ".netlify").exists())

    def test_expired_denied_and_missing_service_never_try_oauth(self):
        with patch.object(setup, "netlify_config", side_effect=AssertionError):
            self.read.side_effect = [(1, "sensitive-output"), (0, '{"id":"bot"}'), (1, "sensitive-output")]
            self.assertEqual(setup.netlify_command(self.pat), 1)
            self.assertEqual(setup.netlify_command(self.pat), 1)
            self.assertTrue(setup.disconnect_netlify_reference(self.ui))
            self.secret.reset_mock()
            self.assertEqual(setup.netlify_command(self.pat), 1)
            self.secret.assert_not_called()
            self.assertEqual(self.read.call_count, 3)
        self.assertEqual(setup.netlify_config(self.path), self.data)

    def test_overlapping_jobs_only_receive_their_token(self):
        barrier = threading.Barrier(2)
        def overlap(args, **kwargs):
            barrier.wait(timeout=5)
            return self.api(args, **kwargs)
        self.read.side_effect = overlap
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(setup.netlify_command, [self.oauth, self.pat])), [0, 0])
        self.assertEqual(setup.netlify_config(self.path), self.data)
        self.assertEqual(os.environ["NETLIFY_AUTH_TOKEN"], "ambient")

    def test_reconnect_during_unrelated_read_and_complete_disconnect(self):
        started, finish = threading.Event(), threading.Event()
        def wait(args, **kwargs):
            if kwargs["env"]["NETLIFY_AUTH_TOKEN"] == "oauth1":
                started.set()
                self.assertTrue(finish.wait(5))
            return self.api(args, **kwargs)
        self.read.side_effect = wait
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(setup.netlify_command, self.oauth)
            try:
                self.assertTrue(started.wait(5))
                setup.netlify_oauth(self.ui, "repair", "two")
                self.assertFalse(self.stage.exists())
                self.assertEqual(setup.netlify_config(self.path)["users"]["two"]["auth"]["token"], "new-secret")
                setup.netlify_oauth(self.ui, "disconnect", "two")
            finally:
                finish.set()
            self.assertEqual(job.result(), 0)
        del self.data["users"]["two"]
        self.assertEqual(setup.netlify_config(self.path), self.data)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertTrue(setup.private_netlify_reference())

    def test_cancel_duplicate_wrong_identity_failed_login_and_add(self):
        old = self.path.read_bytes()
        for action in ("repair", "disconnect", "add"):
            setup.netlify_oauth(RecordingUI(False), action, None if action == "add" else "one")
        self.launch.assert_not_called()
        setup.netlify_oauth(self.ui, "repair", "one")
        setup.netlify_oauth(self.ui, "add", None)
        self.assertEqual(self.path.read_bytes(), old)
        self.login_as = "three"
        with patch.object(setup, "execute", return_value=1):
            setup.netlify_oauth(self.ui, "add", None)
        self.assertEqual(self.path.read_bytes(), old)
        setup.netlify_oauth(self.ui, "add", None)
        self.assertFalse(self.stage.exists())
        self.assertEqual(setup.netlify_config(self.path)["userId"], "one")
        self.assertIn("three", setup.netlify_accounts())
        setup.netlify_oauth(self.ui, "disconnect", "one")
        data = setup.netlify_config(self.path)
        self.assertIsNone(data["userId"])
        self.assertNotIn("one", data["users"])

    def test_login_keeps_concurrent_changes_and_rejects_stale_selection(self):
        def change(args, **kwargs):
            self.login(args, **kwargs)
            live = setup.netlify_config(self.path)
            live["users"][changed]["auth"]["token"] = "refreshed"
            self.path.write_text(json.dumps(live))
            return 0

        self.launch.side_effect = change
        for changed in ("one", "two"):
            setup.netlify_oauth(self.ui, "repair", "two")
            self.assertEqual(setup.netlify_config(self.path)["users"][changed]["auth"]["token"], "refreshed")

    def test_link_change_during_read_invalidates_the_result(self):
        def change(args, **kwargs):
            if args[2] == "getSite":
                (self.cwd / ".netlify").mkdir()
                (self.cwd / ".netlify/state.json").write_text('{"siteId":"right"}')
            return self.api(args, **kwargs)
        self.read.side_effect = change
        self.assertEqual(setup.netlify_command(self.oauth), 1)

    def test_unsafe_config_cannot_redirect_a_login(self):
        other = self.home / "other"
        self.path.rename(other)
        self.path.symlink_to(other)
        self.assertEqual(setup.netlify_command(self.oauth), 1)
        with self.assertRaises(PermissionError):
            setup.netlify_oauth(self.ui, "repair", "one")
        self.launch.assert_not_called()

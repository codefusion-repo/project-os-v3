"""Isolated Sentry CLI contracts. No installation, sessions or network required."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_administration import RecordingUI, selector, setup, tui


class Sentry(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"HOME": home, "XDG_CONFIG_HOME": "", "SENTRY_CONFIG_DIR": "",
                                                "SENTRY_AUTH_TOKEN": "private",
                                                "SENTRY_URL": "https://other.invalid", "NODE_OPTIONS": "private"}))
        self.first = dict(email="one@example.invalid", id="11111111-1111-7111-a111-111111111111",
                          host="https://sentry.io", usable=True)
        self.other = dict(self.first, email="two@example.invalid", id="22222222-2222-7222-a222-222222222222")
        self.argv = ["--account", self.first["email"], "--org", "first", "--project", "web", "--verify"]
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.run = self.enterContext(patch.object(setup, "probe"))
        self.launch = self.enterContext(patch.object(setup, "execute", return_value=0))

    def tearDown(self):
        for private in ("private", "@example.invalid", self.first["id"]):
            self.assertNotIn(private, self.out.getvalue() + self.err.getvalue())

    @staticmethod
    def listing(*rows):
        return 0, json.dumps(rows)

    @staticmethod
    def result(org, status=200):
        body = {"slug": "web", "organization": {"slug": org}, "detail": "private"}
        return int(status != 200), json.dumps({"status": status, "body": body})

    def test_simultaneous_jobs_use_explicit_organizations_and_same_slug(self):
        barrier = threading.Barrier(2, timeout=5)

        def probe(args, *, cwd, **kwargs):
            self.assertEqual(cwd, "/")
            if args[:3] == ["sentry", "auth", "list"]:
                return self.listing(self.first)
            org = args[2].split("/")[1]
            self.assertEqual(args, ["sentry", "api", f"projects/{org}/web/", "--method", "GET",
                                    "--json", "--fields", "slug,organization.slug"])
            barrier.wait()
            return self.result(org, 403 if org == "second" else 200)

        self.run.side_effect = probe
        with (patch.object(selector.project_local, "managed_revision", return_value="a" * 40),
              patch.object(selector, "load_tool", return_value=setup), patch.object(setup, "activate_native_paths"),
              ThreadPoolExecutor(max_workers=2) as pool):
            first = pool.submit(selector.main, ["sentry", *self.argv])
            second = pool.submit(selector.main, ["sentry", *self.argv[:3], "second", *self.argv[4:]])
            self.assertEqual((first.result(), second.result()), (0, 1))
        self.assertEqual(self.out.getvalue().strip(), "SENTRY_PROJECT_VERIFIED")
        self.assertIn("Permisos insuficientes", self.err.getvalue())
        self.launch.assert_not_called()

    def test_reject_untrusted_destinations_before_cli(self):
        for org in ("", "../bad", "--help", "a?b", "a/b", "%2f", "a#b"):
            self.assertEqual(setup.sentry_command([*self.argv[:3], org, *self.argv[4:]]), 2)
        self.assertEqual(setup.sentry_command(self.argv[:-1]), 2)
        self.run.assert_not_called()

    def test_no_implicit_or_ambiguous_identity(self):
        for rows in ([], [self.other], [self.first, self.other], [dict(self.first, usable=False)],
                     [dict(self.first, host="https://other.invalid")], [dict(self.first, id="all")], [None]):
            self.run.reset_mock()
            self.run.return_value = self.listing(*rows)
            self.assertEqual(setup.sentry_command(self.argv), 1)
            self.run.assert_called_once()
        self.assertFalse(self.out.getvalue())

    def test_http_errors_wrong_destination_and_session_change(self):
        for code, message in [(401, "vencida"), (403, "Permisos"), (404, "ausente"), (429, "Límite")]:
            self.run.side_effect = [self.listing(self.first), self.result("first", code)]
            self.assertEqual(setup.sentry_command(self.argv), 1)
            self.assertIn(message, self.err.getvalue())
        for response in (self.result("second"), (0, "private"), (0, "{}"),
                         (0, self.result("first")[1].replace("web", "wrong")), self.result("first")):
            self.run.side_effect = [self.listing(self.first), response, self.listing(self.other)]
            self.assertEqual(setup.sentry_command(self.argv), 1)
        self.assertFalse(self.out.getvalue())

    def test_no_ambient_token_or_legacy_rc(self):
        env = setup.native_environment(["sentry", "auth", "list"])
        self.assertEqual(env["SENTRY_URL"], "https://sentry.io")
        self.assertNotIn("private", env.values())
        self.assertEqual(env["SENTRY_CLI_NO_TELEMETRY"], "1")
        (Path.home() / ".sentryclirc").touch()
        self.assertIsNone(setup.sentry_accounts())
        self.run.assert_not_called()

    def test_connect_from_integrations_only_uses_native_login(self):
        ui = Mock()
        ui.menu.side_effect = ["Sentry", "add", "back", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        self.run.side_effect = [self.listing(), self.listing(), self.listing(self.first), self.listing(self.first)]
        with patch.object(admin, "status", return_value={}), patch.object(tui.shutil, "which", return_value="/bin/sentry"):
            admin.integrations()
        self.assertIn("Sentry", dict(ui.menu.call_args_list[0].args[1]))
        self.launch.assert_called_once_with(["sentry", "auth", "login", "--scope", "project:read",
                                             "--scope", "org:read"], cwd="/")
        ui.entry.assert_not_called()

    def test_cancel_reconnect_or_disconnect_and_never_fall_back(self):
        ui = RecordingUI(consent=False)
        email = self.first["email"]
        accounts = {email: (self.first["id"], True)}
        setup.sentry_session(ui, accounts, email)
        setup.sentry_session(ui, accounts, email, disconnect=True)
        self.run.assert_not_called()
        self.run.return_value = self.listing(dict(self.first, id=self.other["id"]))
        setup.sentry_session(RecordingUI(), accounts, email, disconnect=True)
        self.launch.assert_not_called()
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0][:3], ["sentry", "auth", "list"])

    def test_failed_reconnect_and_custom_store_never_select_a_different_login(self):
        ui = RecordingUI()
        email = self.first["email"]
        self.run.return_value = self.listing(self.first)
        self.launch.side_effect = OSError("private")
        setup.sentry_session(ui, {email: (self.first["id"], True)}, email)
        self.assertEqual(self.launch.call_args.args[0][:4], ["sentry", "auth", "login", email])
        self.assertIn("sin confirmar", str(ui.shown))
        self.assertNotIn("private", str(ui.shown))
        self.run.reset_mock()
        with patch.dict(os.environ, {"SENTRY_CONFIG_DIR": "/untrusted"}):
            self.assertIsNone(setup.sentry_accounts())
        self.run.assert_not_called()

    def test_disconnect_targets_only_selected_native_id(self):
        ui = Mock()
        both = self.listing(self.first, self.other)
        ui.menu.side_effect = ["account:" + self.other["email"], "disconnect", "back"]
        self.run.side_effect = [both, both, (0, ""), self.listing(self.first), self.listing(self.first)]
        with patch.object(tui.shutil, "which", return_value="/bin/sentry"):
            tui.Administration(selector, setup, ui=ui).native("Sentry")
        self.assertEqual(self.run.call_args_list[2].args[0], ["sentry", "auth", "logout", self.other["id"]])
        self.assertIn(self.first["email"], str(ui.menu.call_args_list[-1].kwargs))
        self.assertNotIn(self.other["email"], str(ui.menu.call_args_list[-1].kwargs))

    def test_inventory_distinguishes_local_session_from_access(self):
        self.run.return_value = self.listing(self.first)
        self.assertEqual(setup.integration_verify(Path.home(), "Sentry"), 0)
        result = json.loads(self.out.getvalue())
        self.assertEqual((result["scope"], result["state"]), ("local_sessions_only", "observed"))
        self.run.assert_called_once()

"""No live account, network, ADC or project is required."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from email.message import Message
from unittest.mock import Mock, patch
from urllib.response import addinfourl

from test_administration import selector, setup, tui


class GooglePlay(unittest.TestCase):
    account = "source@example.invalid"
    service = "reader01@fixture-project.iam.gserviceaccount.com"
    identity = ["--account", account, "--service-account", service]
    target = ["--package", "org.example.demo", "--track", "qa"]

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"HOME": home}))
        self.path = Path(home) / ".config/project-os/play/profiles.json"
        accounts = [{"account": "other@example.invalid", "status": "ACTIVE"}, {"account": self.account}]
        self.session = [(0, json.dumps(accounts)), (0, "{}"), (0, "fixture-source\n")]
        self.probe = self.enterContext(patch.object(setup, "probe", side_effect=self.session))
        self.requests = []
        self.responses = [(200, {"accessToken": "fixture-play"})]

        def respond(handler, request):
            self.assertFalse(request.has_proxy())
            self.requests.append(request)
            status, data = self.responses.pop(0)
            headers = Message()
            if status == 302:
                headers["Location"] = "https://example.invalid/private"
            reply = addinfourl(io.BytesIO(json.dumps(data).encode()), headers, request.full_url, status)
            reply.msg = "private-error"
            return reply

        self.enterContext(patch.object(setup.urllib.request.HTTPSHandler, "https_open", respond))

    def invoke(self, target, expected=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            result = setup.play_command(self.identity + target + ["--verify"])
        self.assertEqual(result, expected)
        self.assertNotRegex(out.getvalue(), r"fixture-|private|@|org\.example")
        return out.getvalue()

    def test_identity_only_uses_explicit_source_and_scoped_iam_without_app(self):
        self.assertEqual(self.invoke([]), "PLAY_TOKEN_ISSUED ACCESS_NOT_CHECKED\n")
        self.assertEqual([call.args[0] for call in self.probe.call_args_list], [
            list(setup.GCLOUD_ACCOUNTS), ["gcloud", "config", "list", "--format=json"],
            ["gcloud", "auth", "print-access-token", "--account", self.account, "--quiet"]])
        request, = self.requests
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
                         + self.service + ":generateAccessToken")
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-source")
        self.assertEqual(json.loads(request.data), {"lifetime": "300s",
                         "scope": ["https://www.googleapis.com/auth/androidpublisher"]})

    def test_track_get_reports_only_state_and_versions(self):
        self.responses.append((200, {"releases": [{"track": "qa", "releaseName": "private-name",
                               "activeArtifacts": [{"versionCode": 42}],
                               "releaseLifecycleState": "RELEASE_LIFECYCLE_STATE_IN_REVIEW"}]}))
        self.assertEqual(self.invoke(self.target), "PLAY_TRACK_READ_VERIFIED 1\nIN_REVIEW · versionCode 42\n")
        _, request = self.requests
        self.assertEqual(request.full_url, "https://androidpublisher.googleapis.com/androidpublisher/v3/"
                         "applications/org.example.demo/tracks/qa/releases")
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-play")

    def test_another_app_and_track_can_be_empty(self):
        self.responses.append((200, {}))
        self.assertEqual(self.invoke(["--package", "com.example.second", "--track", "wear:beta"]),
                         "PLAY_TRACK_READ_VERIFIED 0\n")
        self.assertTrue(self.requests[1].full_url.endswith("/com.example.second/tracks/wear:beta/releases"))

    def test_invalid_or_partial_destination_stops_before_auth(self):
        self.invoke(self.target[:2], 2)
        for package, track in [("a/b.c", "qa"), ("a.b", "../qa"), ("a.b", "qa?alt=json"), ("a.b", "")]:
            self.invoke(["--package", package, "--track", track], 1)
        self.assertTrue(setup.play_verify(self.account, "x@y.invalid")[1])
        self.probe.assert_not_called()

    def test_missing_account_and_overrides_do_not_request_tokens(self):
        for responses in [[(0, "[]")], [(0, json.dumps([{"account": self.account}])),
                                        (0, '{"auth":{"impersonate_service_account":"private"}}')]]:
            self.probe.side_effect = responses
            self.invoke([], 1)
        self.assertFalse(self.requests)

    def test_iam_denial_and_redirect_are_terminal(self):
        for code in (403, 302):
            self.probe.side_effect = self.session
            self.responses = [(code, {"error": "private-error"})]
            self.assertIn(f"IAM Credentials · HTTP {code}", self.invoke(self.target, 1))
        self.assertEqual(len(self.requests), 2)

    def test_play_errors_are_not_empty_success(self):
        for code, data in [(401, {}), (403, {}), (404, {}), (200, {"error": "private-error"}),
                           (200, {"releases": [{"track": "production"}]}),
                           (200, {"releases": [{"track": "qa", "activeArtifacts": [{"versionCode": True}]}]})]:
            self.probe.side_effect = self.session
            self.responses = [(200, {"accessToken": "fixture-play"}), (code, data)]
            self.assertIn("HTTP " + str(code) if code != 200 else "incompatible", self.invoke(self.target, 1))

    def test_expired_source_and_malformed_iam_token_stop_before_play(self):
        self.probe.side_effect = [*self.session[:2], (1, "private-error")]
        self.invoke([], 1)
        self.assertFalse(self.requests)
        self.probe.side_effect = self.session
        self.responses = [(200, {"accessToken": "private-error\r\nInjected: value"})]
        self.assertIn("IAM Credentials", self.invoke(self.target, 1))
        self.assertEqual(len(self.requests), 1)

    def test_menu_verifies_identity_without_package_and_respects_cancellation(self):
        ui = Mock()
        ui.menu.side_effect = ["identity", self.account, "releases", self.account]
        ui.entry.side_effect = [self.service, self.service, "com.example.demo", "qa"]
        ui.confirm.side_effect = [True, False]
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(setup, "gcloud_accounts", return_value={self.account: False, "other": True}), \
                patch.object(setup, "play_verify", return_value=(None, None)) as verify:
            admin.play()
            ui.entry.assert_called_once()
            admin.play()
            verify.assert_called_once_with(self.account, self.service, None, None)
            self.assertIn("sin comprobar", ui.show.call_args.args[1][0])

    def test_launcher_dispatch_requires_managed_checkout(self):
        with patch.object(selector.project_local, "managed_revision", side_effect=[None, "a" * 40]), \
                patch.object(selector, "load_tool", return_value=setup), patch.object(setup, "activate_native_paths"), \
                patch.object(setup, "play_command", return_value=0) as run, contextlib.redirect_stderr(io.StringIO()):
            args = self.identity + ["--verify"]
            self.assertEqual(selector.main(["play", *args]), 2)
            self.assertEqual(selector.main(["play", *args]), 0)
            run.assert_called_once_with(args)

    def menu(self, choices, entries=(), consent=True):
        ui = Mock()
        ui.menu.side_effect = choices
        ui.entry.side_effect = entries
        ui.confirm.return_value = consent
        tui.Administration(selector, setup, ui=ui).play()
        return ui

    def test_guide_works_without_google_or_local_configuration(self):
        ui = self.menu(["guide"])
        self.assertIn("https://developers.google.com/android-publisher/getting_started", ui.show.call_args.args[1])
        self.probe.assert_not_called()
        self.assertFalse(self.requests)

    def test_create_reuse_edit_and_delete_preserve_source_and_never_persist_targets(self):
        with patch.object(setup, "gcloud_accounts", return_value={self.account: False, "other@example.invalid": True}):
            self.menu(["profiles", "+", self.account], ["reader", self.service], False)
            self.assertFalse(self.path.exists())
            self.menu(["profiles", "+", self.account], ["reader", self.service])
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            before = self.path.read_bytes()
            self.assertEqual(json.loads(before), [["reader", self.account, self.service]])
            self.menu(["profiles", "+"], ["reader"])
            with patch.object(setup, "play_verify", return_value=([], None)) as verify:
                for package, track in (("org.example.one", "internal"), ("org.example.two", "beta")):
                    self.menu(["releases", "reader"], [package, track])
                    verify.assert_called_with(self.account, self.service, package, track)
                self.menu(["identity", "reader"], consent=False)
                self.assertEqual(verify.call_count, 2)
            self.assertEqual(self.path.read_bytes(), before)
            self.menu(["profiles", "reader", "Editar", "other@example.invalid"], [self.service])
            self.assertEqual(json.loads(self.path.read_text()), [["reader", "other@example.invalid", self.service]])
        self.menu(["profiles", "reader", "Eliminar"])
        self.assertEqual(json.loads(self.path.read_text()), [])
        self.probe.assert_not_called()
        self.assertFalse(self.requests)

    def test_saved_origin_missing_never_uses_another_account(self):
        with patch.object(setup, "gcloud_accounts", return_value={self.account: True}):
            self.menu(["profiles", "+"], ["one", self.service])
        self.probe.side_effect = [(0, json.dumps([{"account": "other@example.invalid", "status": "ACTIVE"}]))]
        ui = self.menu(["identity", "one"])
        self.assertIn("origen sin confirmar", ui.show.call_args.args[1][0])
        self.assertFalse(self.requests)

    def test_unsafe_or_malformed_profiles_block_use_and_are_not_overwritten(self):
        self.path.parent.mkdir(parents=True, mode=0o700)
        sentinel = self.path.parent / "other"
        sentinel.write_text("private-data")
        self.path.symlink_to(sentinel)
        self.menu(["profiles"])
        self.assertTrue(self.path.is_symlink())
        self.path.unlink()
        self.path.touch(mode=0o600)
        row = ["one", self.account, self.service]
        for data in ([row, row], [[*row, "private-data"]], [["../other", self.account, self.service]]):
            self.path.write_text(json.dumps(data))
            ui = self.menu(["identity"])
            self.assertNotIn("private-data", str(ui.mock_calls))
            ui.confirm.assert_not_called()
            self.assertEqual(json.loads(self.path.read_text()), data)
        self.assertEqual(sentinel.read_text(), "private-data")
        self.probe.assert_not_called()
        self.assertFalse(self.requests)

    def test_conflicting_edit_is_preserved(self):
        with patch.object(setup, "gcloud_accounts", return_value={self.account: True}):
            self.menu(["profiles", "+"], ["one", self.service])
            ui = Mock()
            ui.menu.side_effect = ["profiles", "one", "Eliminar"]
            ui.confirm.side_effect = lambda *_: self.path.write_text("[]")
            tui.Administration(selector, setup, ui=ui).play()
        self.assertEqual(self.path.read_text(), "[]")
        self.assertIn("cambiaron", ui.show.call_args.args[1][0])

    def test_diagnosis_identifies_iam_or_play_without_exposing_failure_body(self):
        for stage, hint in (("IAM Credentials", "getAccessToken"), ("Google Play", "Android Publisher")):
            self.probe.side_effect = [self.session[0], *self.session]
            self.responses = ([(200, {"accessToken": "fixture-play"})] if stage == "Google Play" else [])
            self.responses.append((403, {"error": "private-error"}))
            ui = self.menu(["releases", self.account], [self.service, "org.example.app", "internal"])
            message = ui.show.call_args.args[1][0]
            self.assertIn(stage, message)
            self.assertIn(hint, message)
            self.assertNotRegex(message, "private-error|fixture-play")
        self.assertEqual([req.get_method() for req in self.requests], ["POST", "POST", "GET"])

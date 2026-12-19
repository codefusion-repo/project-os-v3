"""No live account, network, ADC or project is required."""
import contextlib
import io
import json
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

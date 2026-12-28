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

    def test_json_envelope_is_rejected_before_building_an_http_header(self):
        for output in (json.dumps({"token": "fixture-source"}, indent=2), "fixture-source\ninjected"):
            with self.subTest(output=output):
                self.probe.side_effect = [*self.session[:2], (0, output)]
                self.assertIn("sin token válido", self.invoke([], 1))
                self.assertFalse(self.requests)

    def test_google_token_cannot_replace_infisical_access_or_cross_origins(self):
        domain = "https://one.invalid"
        issued = "fixture-machine"
        self.responses = [(200, {"accessToken": issued})]
        values = dict(zip(setup.INFISICAL_MACHINE_KEYS, (domain, "fixture-id", "fixture-secret")))
        _, access = setup.infisical_access(values)
        machine = access
        self.probe.side_effect = [(0, "fixture-source")]
        access, error = setup._gcloud_token(self.account)
        self.assertIsNone(error)
        self.assertNotIn("fixture-", repr((machine, access)))
        for target, credential in ((domain, access), (domain, "fixture-source"),
                                   ("https://two.invalid", machine)):
            with self.assertRaisesRegex(ValueError, "^INFISICAL_REQUEST_FAILED$"):
                setup.infisical_json(target, "/api/v4/secrets/example", token=credential)
        self.assertEqual(len(self.requests), 1)  # Only the simulated machine login.
        self.responses = [(200, {})]
        setup.infisical_json(domain, "/api/v4/secrets/example", token=machine)
        self.assertEqual(self.requests[-1].get_header("Authorization"), "Bearer " + issued)

    def test_http_exception_never_includes_raw_values_in_the_diagnostic(self):
        failure = setup.http.client.HTTPException("fixture-source")
        with patch.object(setup, "_https_json", side_effect=failure) as send:
            with self.assertRaisesRegex(ValueError, "^INFISICAL_REQUEST_FAILED$"):
                setup.infisical_json("https://one.invalid", "/api/v1/example")
            send.assert_called_once()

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
            message = self.invoke(self.target, 1)
            self.assertIn(f"IAM Credentials · HTTP {code}", message)
            if code == 403:
                self.assertIn("getAccessToken", message)
        self.assertEqual(len(self.requests), 2)

    def test_play_errors_are_not_empty_success(self):
        for code, data in [(401, {}), (403, {}), (404, {}), (200, {"error": "private-error"}),
                           (200, {"releases": [{"track": "production"}]}),
                           (200, {"releases": [{"track": "qa", "activeArtifacts": [{"versionCode": True}]}]})]:
            self.probe.side_effect = self.session
            self.responses = [(200, {"accessToken": "fixture-play"}), (code, data)]
            message = self.invoke(self.target, 1)
            self.assertIn("HTTP " + str(code) if code != 200 else "incompatible", message)
            if code == 403:
                self.assertIn("Android Publisher", message)

    def test_expired_source_and_malformed_iam_token_stop_before_play(self):
        self.probe.side_effect = [*self.session[:2], (1, "private-error")]
        self.invoke([], 1)
        self.assertFalse(self.requests)
        self.probe.side_effect = self.session
        self.responses = [(200, {"accessToken": "private-error\r\nInjected: value"})]
        self.assertIn("IAM Credentials", self.invoke(self.target, 1))
        self.assertEqual(len(self.requests), 1)

    def test_launcher_dispatch_requires_managed_checkout(self):
        with patch.object(selector.project_local, "managed_revision", side_effect=[None, "a" * 40]), \
                patch.object(selector, "load_tool", return_value=setup), patch.object(setup, "activate_native_paths"), \
                patch.object(setup, "play_command", return_value=0) as run, contextlib.redirect_stderr(io.StringIO()):
            args = self.identity + ["--verify"]
            self.assertEqual(selector.main(["play", *args]), 2)
            self.assertEqual(selector.main(["play", *args]), 0)
            run.assert_called_once_with(args)

    def test_only_native_gcloud_connects_from_integrations(self):
        ui = Mock()
        ui.menu.side_effect = ["Google Cloud CLI", "add", "back", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with (patch.object(admin, "status", return_value={}),
              patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "gcloud_accounts", return_value={}),
              patch.object(setup, "connect_gcloud") as connect,
              patch.object(setup, "play_verify") as verify):
            admin.integrations()
        choices = dict(ui.menu.call_args_list[0].args[1])
        self.assertNotIn("Google Play", choices)
        connect.assert_called_once_with(ui, cwd=admin.root)
        verify.assert_not_called()
        ui.entry.assert_not_called()
        self.assertFalse(self.path.parent.exists())
        self.assertFalse(self.requests)

    def test_jobs_ignore_old_profiles_and_require_both_identities(self):
        self.path.parent.mkdir(parents=True)
        previous = json.dumps([["old", "other@example.invalid", self.service]])
        self.path.write_text(previous)
        with contextlib.redirect_stderr(io.StringIO()):
            for args in ([], self.identity[:2], self.identity[2:], ["--profile", "old"]):
                self.assertEqual(setup.play_command([*args, "--verify"]), 2)
        self.probe.assert_not_called()
        self.assertIn("PLAY_TOKEN_ISSUED", self.invoke([]))
        self.assertEqual(self.probe.call_args.args[0][-2], self.account)
        self.assertEqual(self.path.read_text(), previous)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_missing_source_never_falls_back_to_active_session(self):
        self.probe.side_effect = [(0, json.dumps([{"account": "other@example.invalid", "status": "ACTIVE"}]))]
        self.assertIn("origen sin confirmar", self.invoke(self.target, 1))
        self.assertFalse(self.requests)
        self.assertFalse(self.path.parent.exists())

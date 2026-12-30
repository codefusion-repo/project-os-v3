"""Internal testing only. HTTP and the credentials boundary are always doubled."""
import contextlib
import hashlib
import io
import json
import os
from email.message import Message
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.response import addinfourl

from test_administration import load, selector, setup

play = load("play_publish")
real_prepare = play.prepare
ACCOUNT = "fixture@example.invalid"
SERVICE = "reader01@fixture-project.iam.gserviceaccount.com"
DIGEST = hashlib.sha256(b"approved").hexdigest()
APP = "/androidpublisher/v3/applications/org.example.sample"
EDIT = APP + "/edits/fixture-edit"
TRACK = {"track": "internal", "releases": [{"status": "completed", "versionCodes": ["42"]}]}
LIVE = {"releases": [{"track": "internal", "activeArtifacts": [{"versionCode": 42}],
                      "releaseLifecycleState": "RELEASE_LIFECYCLE_STATE_PUBLISHED"}]}


class PublishInternal(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(root)}))
        self.enterContext(patch.object(setup, "provider_directory", return_value=root))
        self.enterContext(patch.object(setup, "owned_directory", return_value=True))
        token = setup._Bearer(setup.PLAY_ORIGIN, "private-token")
        self.auth = self.enterContext(patch.object(setup, "play_token", return_value=(token, None)))
        self.enterContext(patch.object(setup, "probe", side_effect=AssertionError("native credentials")))
        self.source = root / "test.aab"
        self.source.write_bytes(b"approved")
        self.params = ["--package", "org.example.sample", "--version-code", "42", "--aab", str(self.source),
                       "--sha256", DIGEST, "--cert-sha256", "a" * 64]
        self.online = ["--account", ACCOUNT, "--service-account", SERVICE, "--track", "internal"]
        self.requests = []
        edit = {"id": "fixture-edit"}
        self.responses = [{}, edit, {"tracks": [{"track": "internal"}]}, {"versionCode": 42, "sha256": DIGEST},
                          TRACK, edit, edit, LIVE]

        def prepared(args, directory, folder, verifier):
            snapshot = folder / "approved.aab"
            snapshot.write_bytes(self.source.read_bytes())
            self.source.write_bytes(b"replaced")
            return snapshot

        self.check = self.enterContext(patch.object(play, "prepare", side_effect=prepared))

        def respond(handler, request):
            self.assertEqual(request.host, "androidpublisher.googleapis.com")
            self.assertEqual(request.get_header("Authorization"), "Bearer private-token")
            self.requests.append((request.get_method(), request.selector))
            if request.selector.startswith("/upload/"):
                self.assertEqual(request.data.read(), b"approved")
                self.assertEqual(request.get_header("Content-length"), "8")
            if request.selector.endswith(":validate") or ":commit?" in request.selector:
                self.assertIsNone(request.data)
            if request.get_method() == "PUT":
                self.assertEqual(json.loads(request.data), TRACK)
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            code = response if isinstance(response, int) else 200
            reply = addinfourl(io.BytesIO(json.dumps(response).encode()), Message(), request.full_url, code)
            reply.msg = "private-body"
            return reply

        self.enterContext(patch.object(setup.urllib.request.HTTPSHandler, "https_open", respond))

    def invoke(self, expected=1, offline=False):
        output = io.StringIO()
        args = (["--check-bundle"] if offline else ["--publish-internal", *self.online]) + self.params
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = play.command(args, setup, "fixture")
        self.assertEqual(code, expected, output.getvalue())
        self.assertNotRegex(output.getvalue(), "private-|@|org.example.sample|fixture-edit")
        return output.getvalue()

    def test_exact_bytes_scoped_edit_and_confirmation(self):
        self.assertIn("PLAY_INTERNAL_VERSION_OBSERVED 42 PUBLISHED", self.invoke(0))
        self.auth.assert_called_once_with(ACCOUNT, SERVICE, "org.example.sample", "internal")
        listing = ("GET", APP + "/tracks/internal/releases")
        self.assertEqual(self.requests, [
            listing, ("POST", APP + "/edits"), ("GET", EDIT + "/tracks"),
            ("POST", "/upload" + EDIT + "/bundles?uploadType=media"),
            ("PUT", EDIT + "/tracks/internal"), ("POST", EDIT + ":validate"),
            ("POST", EDIT + ":commit?changesInReviewBehavior=ERROR_IF_IN_REVIEW"), listing])

    def test_wrong_local_digest_or_link_never_reaches_auth(self):
        self.check.side_effect = real_prepare
        self.source.write_bytes(b"unapproved")
        self.assertIn("SHA-256", self.invoke())
        self.source.unlink()
        self.source.symlink_to("missing.aab")
        self.invoke()
        self.auth.assert_not_called()
        self.assertFalse(self.requests)

    def test_missing_sdk_never_reaches_auth(self):
        self.check.side_effect = real_prepare
        self.assertIn("Android SDK", self.invoke())
        self.auth.assert_not_called()

    def test_offline_never_authenticates(self):
        self.assertIn("PLAY_BUNDLE_VERIFIED", self.invoke(0, offline=True))
        self.auth.assert_not_called()
        self.assertFalse(self.requests)

    def test_production_or_duplicate_target_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            play.command(["--publish-internal", *self.online[:-1], "production", *self.params], setup, "")
        self.online.extend(["--track", "qa"])
        self.invoke(2)
        self.auth.assert_not_called()
        self.check.assert_not_called()

    def test_existing_release_is_not_replayed(self):
        self.responses[0] = LIVE
        self.invoke()
        self.assertEqual(len(self.requests), 1)

    def test_read_permission_does_not_imply_edit_access(self):
        self.responses[1] = 403
        self.assertIn("403", self.invoke())
        self.assertEqual(len(self.requests), 2)

    def test_same_app_is_busy_before_authentication(self):
        package_hash = hashlib.sha256(b"org.example.sample").hexdigest()
        with setup.private_lock(setup.provider_directory() / f".play-{package_hash}.lock"):
            self.assertIn("Otra operación", self.invoke())
        self.auth.assert_not_called()
        self.assertFalse(self.requests)

    def test_edit_conflict_stops_before_upload(self):
        self.responses[1] = 409
        self.assertIn("HTTP 409", self.invoke())
        self.assertEqual([method for method, _ in self.requests], ["GET", "POST"])

    def test_commit_conflict_only_reconciles_by_reading(self):
        self.responses[6] = 409
        output = self.invoke()
        self.assertIn("HTTP 409", output)
        self.assertIn("PLAY_INTERNAL_RECONCILIATION 42 PUBLISHED", output)
        self.assertEqual([method for method, _ in self.requests[6:]], ["POST", "GET"])

    def test_ambiguous_track_stops_before_upload(self):
        self.responses[2]["tracks"].append({"track": "qa"})
        self.invoke()
        self.assertEqual(len(self.requests), 3)

    def test_existing_draft_not_overwritten(self):
        self.responses[2]["tracks"][0]["releases"] = [{"status": "draft", "versionCodes": ["40"]}]
        self.invoke()
        self.assertEqual(len(self.requests), 3)

    def test_wrong_digest_stops_before_track_update(self):
        self.responses[3]["sha256"] = "0" * 64
        self.invoke()
        self.assertEqual(len(self.requests), 4)

    def test_wrong_version_stops_before_track_update(self):
        self.responses[3]["versionCode"] = 41
        self.invoke()
        self.assertEqual(len(self.requests), 4)

    def test_wrong_track_stops_before_validate(self):
        self.responses[4] = dict(TRACK, track="production")
        self.invoke()
        self.assertEqual(len(self.requests), 5)

    def test_invalid_edit_never_commits(self):
        self.responses[5] = {"id": "another"}
        self.invoke()
        self.assertEqual(len(self.requests), 6)

    def test_timeout_only_reconciles_by_reading(self):
        self.responses[6] = TimeoutError("private-message")
        self.assertIn("PLAY_INTERNAL_RECONCILIATION 42 PUBLISHED", self.invoke())
        self.assertEqual([method for method, _ in self.requests[6:]], ["POST", "GET"])

    def test_unknown_commit_result_only_reads_again(self):
        self.responses[6] = {}
        self.assertIn("PLAY_INTERNAL_RECONCILIATION", self.invoke())
        self.assertEqual([method for method, _ in self.requests[6:]], ["POST", "GET"])

    def test_in_review_is_not_published(self):
        self.responses[-1] = {"releases": [dict(LIVE["releases"][0],
                                           releaseLifecycleState="RELEASE_LIFECYCLE_STATE_IN_REVIEW")]}
        self.assertIn("42 IN_REVIEW", self.invoke(3))

    def test_missing_post_commit_version_not_success(self):
        self.responses[-1] = {}
        self.invoke()
        self.assertEqual(len(self.requests), 8)

    def test_selector_uses_installed_verifier(self):
        with patch.object(selector.project_local, "managed_revision", return_value="c" * 40), \
                patch.object(selector.project_local, "git_document", return_value="reviewed") as get, \
                patch.object(selector, "load_tool", side_effect=[setup, play]), \
                patch.object(setup, "activate_native_paths"), patch.object(play, "command", return_value=0) as run:
            self.assertEqual(selector.main(["play", "--check-bundle", *self.params]), 0)
            get.assert_called_once_with(selector.ROOT, "c" * 40, "tools/PlayBundle.java", isolated=True)
            run.assert_called_once_with(["--check-bundle", *self.params], setup, "reviewed")

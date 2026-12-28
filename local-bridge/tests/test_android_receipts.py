"""Adapter checks with synthetic APKs, SDK output and private Job artifacts."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from project_os_bridge.android_input import inputs
from project_os_bridge.qa import Project, Target, bind, current_job

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import expo_artifacts
import unity_qa


class AndroidReceiptTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE=str(self.root)))
        self.apk = self.root / "test.apk"
        self.package = "org.example.qa"
        self.revision = "1" * 40
        self.signer = "2" * 64
        self.badge = f"package: name='{self.package}' versionCode='7'\nlaunchable-activity: name='org.example.Demo'"

    def sdk(self, tool, *args):
        if tool.name == "apksigner":
            return "Signer #1 certificate SHA-256 digest: " + self.signer
        if "badging" in args:
            return self.badge
        return ""

    def accept(self, adapter, receipt):
        profile = receipt["profile"]
        digest = hashlib.sha256(self.apk.read_bytes()).hexdigest()
        project = Project(self.root, adapter, profile)
        target = Target(current_job(), "one", "demo", self.root, self.package, "android", profile,
                        self.revision, digest, frozenset({"tap", "inspect"}))
        session = bind(project, [target], current=lambda: target, verified=receipt)
        self.assertEqual(session.adapter, adapter)
        session.close()
        jobs = Mock()
        jobs.get.return_value = {"state": "SUCCEEDED", "cwd": str(self.root)}
        job = {"principal": "actor", "cwd": str(self.root)}
        request = {"receipt_id": "a"*32, "apk_id": "b"*32, "package": self.package,
                   "actions": {"hit": {"action": "tap", "pixels": [1, 1]}}}
        apk = {"sha256": digest, "job_id": "build", "location": str(self.apk)}

        def resolve(actor, ident):
            if ident == request["apk_id"]:
                return apk
            return {"inline_base64": base64.b64encode(json.dumps(receipt).encode()), "job_id": "build"}

        with (patch("project_os_bridge.android_input.Artifacts") as store,
              patch("project_os_bridge.android_input.build_tools", return_value=self.root)):
            store.return_value.get.side_effect = resolve
            grant = inputs(jobs, job, request)
            self.assertEqual((grant.digest, grant.apk.path, grant.commands), (digest, self.apk, {"hit": "tap 1 1"}))
            self.assertEqual(grant.apk.activity, "org.example.Demo")
            for change in ({"stage": "release"}, {"signer": "f"*64}, {"version_code": "8"},
                           {"package": "org.other.qa"}, {"sha256": "d"*64}):
                with patch.dict(receipt, change), self.assertRaises(PermissionError):
                    inputs(jobs, job, request)
            with patch.dict(apk, job_id="other"), self.assertRaises(PermissionError):
                inputs(jobs, job, request)

    def test_expo_qa_and_custom_profiles(self):
        with ZipFile(self.apk, "w") as apk:
            for name in ("classes.dex", "resources.arsc", "AndroidManifest.xml", "assets/index.android.bundle"):
                apk.writestr(name, b"synthetic")
        with patch("subprocess.run", side_effect=lambda args, **_: Mock(stdout=self.sdk(*args))):
            for name in ("qa", "preview"):
                policy = {"qa": dict(profile=name, package=self.package, signer=self.signer, updates=None)}
                receipt = expo_artifacts.evidence(self.apk, policy, "qa", self.revision, self.root)
                self.accept("expo", receipt)

    def test_unity_android_identity_comes_from_verified_package(self):
        with ZipFile(self.apk, "w") as apk:
            apk.writestr("Managed/Luchtar.QA.dll", b"LuchtarClock")
        self.badge += "\napplication-debuggable"
        with patch("subprocess.run", side_effect=lambda args, **_: Mock(stdout=self.sdk(*args))):
            receipt = unity_qa.receipt(self.apk, self.revision, "qa", "Android", self.root)
            unity_qa.verify(self.apk, receipt, self.revision, "qa", "Android", self.root)
            self.accept("unity", receipt)
            self.badge = self.badge.replace(self.package, "org.other")
            with self.assertRaises(ValueError):
                unity_qa.verify(self.apk, receipt, self.revision, "qa", "Android", self.root)

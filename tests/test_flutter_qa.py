import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("flutter_qa", Path(__file__).parents[1] / "tools/flutter_qa.py")
qa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qa)


class FlutterProjectTests(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.lab / "shop"
        self.lib = self.root / "lib"
        self.lib.mkdir(parents=True)
        (self.lib / "main.dart").write_text("void main() {}")
        (self.root / "pubspec.yaml").write_text("name: shop")
        (self.root / "pubspec.lock").write_text("locked")

    def test_resolve_single_project_and_require_explicit_flavor(self):
        self.assertEqual(qa.app_root(self.lab), self.root)
        self.assertEqual(qa.select_entry(self.root, None), "main.dart")
        (self.lib / "main_demo.dart").touch()
        for choice in (None, "../main.dart", "main_prod.dart"):
            with self.assertRaises(ValueError):
                qa.select_entry(self.root, choice)
        self.assertEqual(qa.select_entry(self.root, "main_demo.dart"), "main_demo.dart")
        (self.lab / "other/lib").mkdir(parents=True)
        (self.lab / "other/pubspec.yaml").touch()
        with self.assertRaises(ValueError):
            qa.app_root(self.lab)

    def test_missing_sdk_or_lock_is_read_only(self):
        with patch.object(qa.shutil, "which", return_value=None), self.assertRaisesRegex(ValueError, "Flutter"):
            qa.inspect_project(self.root, "main.dart")
        (self.root / "pubspec.lock").unlink()
        with patch.object(qa.shutil, "which", return_value="flutter"), self.assertRaisesRegex(ValueError, "lock"):
            qa.inspect_project(self.root, "main.dart")
        self.assertFalse((self.root / "pubspec.lock").exists())

    def test_job_snapshot_rollback_and_original_integrity(self):
        def git(*args):
            return qa.git(self.lab, *args)

        (self.root / "web").mkdir()
        (self.root / "web/manifest.json").write_text("{}")
        git("init", "-q")
        git("add", "shop")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.org", "commit", "-qm", "sample")
        with tempfile.TemporaryDirectory(dir=self.lab) as other:
            copy = Path(other) / "copy"
            qa.snapshot(self.root, copy, git("rev-parse", "HEAD"))

            qa.inject(copy, "main.dart", "1.38.2")
            self.assertTrue((copy / "lib/luchtar_flame.dart").is_file())
            for error in (InterruptedError(), subprocess.CalledProcessError(1, "flutter")):
                with (patch.object(qa, "inspect_project", return_value=None),
                      patch.object(qa, "compile_web", side_effect=error),
                      self.assertRaises(type(error))):
                    qa.build(self.root, "main.dart", "qa", self.lab / "output", {})
                self.assertFalse((self.lab / "output").exists())
                self.assertFalse(list(self.lab.glob("flutter-*")))
                self.assertEqual((copy / "pubspec.lock").read_text(), "locked")
                self.assertEqual(git("status", "--porcelain", "--", "shop"), "")

    def test_add_preview_cancel_resolution_failure_and_reuse(self):
        before = (self.root / "pubspec.yaml").read_bytes()

        def resolve(*args, cwd, **kwargs):
            (cwd / "pubspec.yaml").write_text("updated")
            (cwd / "pubspec.lock").write_text("updated")

        for failure in (resolve, KeyboardInterrupt(), subprocess.CalledProcessError(1, "flutter")):
            with (patch.object(qa, "inspect_project", side_effect=[None, "1.38.2"]),
                  patch.object(qa.subprocess, "run", side_effect=failure)):
                if failure is resolve:
                    qa.add_flame(self.root, "main.dart", "1.38.2", False)
                else:
                    with self.assertRaises(type(failure)):
                        qa.add_flame(self.root, "main.dart", "1.38.2", True)
            self.assertEqual((self.root / "pubspec.yaml").read_bytes(), before)
            self.assertEqual((self.root / "pubspec.lock").read_text(), "locked")
        with (patch.object(qa, "inspect_project", return_value="1.38.2"),
              patch.object(qa.subprocess, "run") as run):
            qa.add_flame(self.root, "main.dart", "1.38.2", True)
            run.assert_not_called()

    def test_failed_lock_update_restores_the_original_manifest(self):
        staged = self.lab / "staged"
        staged.mkdir()
        (staged / "pubspec.yaml").write_text("updated")
        with self.assertRaises(FileNotFoundError):
            qa.replace_pair(self.root, staged, ("pubspec.yaml", "pubspec.lock"))
        self.assertEqual((self.root / "pubspec.yaml").read_text(), "name: shop")
        self.assertEqual((self.root / "pubspec.lock").read_text(), "locked")

    def test_plain_app_entry_does_not_add_flame(self):
        qa.inject(self.root, "main.dart", None)
        entry = (self.lib / "luchtar_qa.dart").read_text()
        self.assertIn("main.dart", entry)
        self.assertNotIn("flame", entry.lower())
        self.assertFalse((self.lib / "luchtar_flame.dart").exists())


class WebEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.source = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.web = self.source / "web"
        self.web.mkdir()
        for name in ("index.html", "flutter_bootstrap.js", "main.dart.js", "manifest.json"):
            (self.web / name).write_bytes(b"sample")
        self.manifest = {"name": "Shop", "start_url": ".", "id": "/shop"}
        (self.web / "index.html").write_text('<link rel="manifest" href="manifest.json">')
        (self.web / "manifest.json").write_text(json.dumps(self.manifest))
        self.args = ("a" * 40, "main.dart", "release", self.manifest)

    def test_rejects_wrong_manifest_even_with_matching_digest(self):
        for changed in ({"id": "/qa"}, {"name": "Shop QA"}, {"start_url": "/qa/"}):
            (self.web / "manifest.json").write_text(json.dumps(self.manifest | changed))
            with self.assertRaisesRegex(ValueError, "manifiesto"):
                qa.receipt(self.web, *self.args)
            evidence = dict(revision=self.args[0], entry="main.dart", platform="web", profile="release",
                            app_id="/shop", sha256=qa.web_digest(self.web, "release"))
            with self.assertRaisesRegex(ValueError, "manifiesto"):
                qa.verify(self.web, evidence, *self.args)
        (self.web / "manifest.json").write_text(json.dumps(self.manifest))
        (self.web / "index.html").write_text('<link rel="manifest" href="qa.json">')
        with self.assertRaisesRegex(ValueError, "manifiesto"):
            qa.receipt(self.web, *self.args)

    def test_external_base_cannot_redirect_the_manifest(self):
        (self.web / "index.html").write_text(
            '<base href="https://qa.invalid/"><link rel="manifest" href="manifest.json">')
        with self.assertRaisesRegex(ValueError, "manifiesto"):
            qa.receipt(self.web, *self.args)

    def test_profiles_resolve_distinct_flavors_and_identities(self):
        policy = self.source / "profiles.json"
        profiles = {"qa": {"entry": "main_demo.dart", "manifest": dict(self.manifest, id="/demo")},
                    "release": {"entry": "main.dart", "manifest": self.manifest}}
        policy.write_text(json.dumps(profiles))
        self.assertEqual(qa.web_profile(policy, "qa")["entry"], "main_demo.dart")
        policy.write_text(json.dumps({"qa": profiles["qa"]}))
        with self.assertRaises(KeyError):
            qa.web_profile(policy, "qa")
        profiles["qa"]["manifest"]["id"] = "shop#demo"
        policy.write_text(json.dumps(profiles))
        with self.assertRaisesRegex(ValueError, "identidades"):
            qa.web_profile(policy, "release")

    def test_unsigned_or_invalid_release_receipt_is_rejected(self):
        path = self.source / "receipt.json"
        path.write_text("{}")
        options = SimpleNamespace(profile="release", evidence=path, public_key=None, signature=None)
        with self.assertRaisesRegex(ValueError, "firma"):
            qa.read_evidence(options)
        options.public_key = self.source / "signer.pem"
        options.signature = self.source / "receipt.sig"
        with (patch.object(qa.subprocess, "run", return_value=SimpleNamespace(returncode=1)),
              self.assertRaisesRegex(ValueError, "Firma")):
            qa.read_evidence(options)

    def test_artifact_requires_independent_matching_evidence(self):
        valid = qa.receipt(self.web, *self.args)
        qa.verify(self.web, valid, *self.args)
        for changed in (None, {}, dict(valid, revision="b" * 40), dict(valid, profile="qa"),
                        dict(valid, entry="main_beta.dart"), dict(valid, platform="android")):
            with self.assertRaises(ValueError):
                qa.verify(self.web, changed, *self.args)
        (self.web / "main.dart.js").write_text("altered")
        with self.assertRaises(ValueError):
            qa.verify(self.web, valid, *self.args)

    def test_qa_resource_container_and_link_rejected_before_receipt(self):
        asset = self.web / "extra.bin"
        for data in (b"window.luchtarQA", b"luchtar_flame.dart", b"LUCHTAR_QA_SESSION", b"PK\x03\x04"):
            asset.write_bytes(data)
            with self.assertRaises(ValueError):
                qa.receipt(self.web, *self.args)
        asset.unlink()
        asset.symlink_to("index.html")
        with self.assertRaises(ValueError):
            qa.receipt(self.web, *self.args)

    def test_both_compiler_inputs_and_emitted_code_are_checked(self):
        deps = self.source / ".dart_tool/flutter_build/id/app.dill.deps"
        deps.parent.mkdir(parents=True)
        source_map = self.web / "main.dart.js.map"
        main = (self.source / "lib/main.dart").as_uri()
        for files, sources, js in [
            ([main, "luchtar_qa.dart"], ["main.dart"], "code"),
            ([main], ["main.dart", "luchtar_flame.dart"], "code"),
            ([main], ["main.dart"], "luchtarSemantics"),
            ([], ["main.dart"], "code"),
        ]:
            deps.write_text("\n".join(files))
            source_map.write_text(json.dumps({"sources": sources}))
            (self.web / "main.dart.js").write_text(js)
            with self.assertRaises(ValueError):
                qa.inspect_compilation(self.source, self.web, "main.dart", "release", None)

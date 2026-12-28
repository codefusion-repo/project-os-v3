import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from qa import discover


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = self.root / "packages/mobile/app"
        self.app.mkdir(parents=True)

    def expo(self):
        deps = {"expo": "54.0.38", "react-native": "0.81.5"}
        packages = {"": {"dependencies": deps}}
        packages.update({"node_modules/" + name: {"version": v} for name, v in deps.items()})
        (self.app / "package.json").write_text(json.dumps({"dependencies": deps}))
        (self.app / "package-lock.json").write_text(json.dumps({"packages": packages}))
        (self.app / "app.config.js").write_text("throw Error('must not execute')")

    def unity(self, root):
        for folder in ("Assets", "ProjectSettings", "Packages"):
            (root / folder).mkdir(parents=True)
        (root / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.3.0f1\n")

    def test_nested_expo_skips_generated_and_linked_projects(self):
        self.expo()
        self.unity(self.root / "node_modules/example")
        (self.root / "shortcut").symlink_to(self.app)
        with patch("subprocess.run", side_effect=AssertionError):
            project = discover(self.root)
        self.assertEqual((project.root, project.adapter, project.profile), (self.app, "expo", "qa"))

    def test_ambiguous_workspace_and_exact_unity_root(self):
        self.expo()
        game = self.root / "game"
        self.unity(game)
        with self.assertRaisesRegex(ValueError, "Varias"):
            discover(self.root)
        self.assertEqual(discover(game).adapter, "unity")

    def test_custom_expo_profile_requires_policy(self):
        self.expo()
        (self.app / "eas.json").write_text('{"build":{"preview":{},"production":{}}}')
        with self.assertRaisesRegex(ValueError, "policy"):
            discover(self.root)
        policy = self.root / "policy.json"
        policy.write_text(json.dumps({stage: {"profile": name, "package": "example." + stage,
                                             "signer": digit * 64, "script": "apk",
                                             "updates": None, "apk": "app.apk"}
                                     for stage, name, digit in [("qa", "preview", "a"),
                                                                ("release", "production", "b")]}))
        self.assertEqual(discover(self.root, policy=policy).profile, "preview")

    def test_flutter_flavors_and_flame_use_adapter_inspection(self):
        (self.app / "pubspec.yaml").touch()
        (self.app / "lib").mkdir()
        for name in ("main.dart", "main_demo.dart"):
            (self.app / "lib" / name).touch()
        with self.assertRaisesRegex(ValueError, "entry"):
            discover(self.root)
        with patch("flutter_qa.inspect_project", side_effect=[None, "1.38.2"]):
            for adapter in ("flutter", "flame"):
                project = discover(self.root, entry="main_demo.dart")
                self.assertEqual((project.adapter, project.entry), (adapter, "main_demo.dart"))

    def test_exact_root_with_nested_app_and_two_adapters_at_same_root(self):
        self.unity(self.root)
        self.expo()
        with self.assertRaisesRegex(ValueError, "exact"):
            discover(self.root)
        self.assertEqual(discover(self.root, exact=True).adapter, "unity")
        self.assertEqual(discover(self.app, exact=True).adapter, "expo")
        self.unity(self.app)
        with self.assertRaisesRegex(ValueError, "Varias"):
            discover(self.app, exact=True)

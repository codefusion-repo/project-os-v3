import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from expo_android import channel
import expo_artifacts as artifacts
import expo_qa as qa


def profile(stage):
    return {"profile": stage, "package": "org.example." + stage, "script": "apk",
            "signer": ("a" if stage == "qa" else "b") * 64, "updates": None,
            "apk": "dist/app.apk"}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = self.lab / "app"
        deps = {"expo": "~54.0.0", "react-native": "0.81.5"}
        write(self.app / "app.json", {"expo": {"name": "Demo"}})
        write(self.app / "package.json", {"dependencies": deps, "scripts": {"apk": "build"}})
        self.lock = self.app / "package-lock.json"
        write(self.lock, {"packages": {"": {"dependencies": deps}, "node_modules/expo": {"version": "54.0.38"},
                                       "node_modules/react-native": {"version": "0.81.5"}}})

    def test_static_then_dynamic_diagnostic_never_runs_project_code(self):
        self.assertEqual(qa.find_app(self.lab), self.app)
        with patch.object(qa.subprocess, "run") as run:
            self.assertEqual(qa.inspect_project(self.app)[1:], ({}, False))
            (self.app / "app.config.js").write_text("throw Error('not authorized')")
            profiles = {"preview": {}, "production": {}}
            write(self.app / "eas.json", {"build": profiles})
            self.assertEqual(qa.inspect_project(self.app)[1:], (profiles, True))
            run.assert_not_called()

    def test_static_qa_changes_only_the_disposable_copy_and_is_repeatable(self):
        copy = self.lab / "snapshot"
        qa.shutil.copytree(self.app, copy)
        before = (self.app / "app.json").read_bytes()
        lock = self.lock.read_bytes()
        for _ in range(2):
            qa.prepare_static_qa(copy, "org.example.qa")
            config = qa.read(copy, "app.json")["expo"]
            self.assertEqual(config["android"], {"package": "org.example.qa"})
        self.assertEqual((self.app / "app.json").read_bytes(), before)
        self.assertEqual((copy / "package-lock.json").read_bytes(), lock)

    def test_static_non_eas_variant_rejects_profile_disagreement(self):
        target = profile("qa") | {"env": {"APP_VARIANT": "qa"}}
        self.assertEqual(qa.profile_env({}, target), target["env"])
        with self.assertRaisesRegex(ValueError, "Variables"):
            qa.profile_env({"qa": {"env": {"APP_VARIANT": "prod"}}}, target)

    def test_ambiguous_root_lock_and_profile(self):
        write(self.lab / "other/package.json", {})
        write(self.lab / "other/app.json", {})
        with self.assertRaises(ValueError):
            qa.find_app(self.lab)
        (self.app / "yarn.lock").touch()
        with self.assertRaises(ValueError):
            qa.inspect_project(self.app)
        with self.assertRaises((KeyError, ValueError)):
            qa.profile_env({"preview": {}, "production": {}}, profile("qa"))

    def test_unsupported_profile_cannot_replace_build_environment(self):
        for settings in ({"developmentClient": True}, {"extends": "base"}, {"env": {"PATH": "/tmp"}}):
            with self.assertRaises(ValueError):
                qa.profile_env({"qa": settings}, profile("qa"))

    def test_resolved_config_requires_expected_identifier_and_runtime(self):
        target = profile("qa")
        write(self.app / "node_modules/expo/bundledNativeModules.json", {"react-native": "0.81.5"})
        config = {"android": {"package": "org.example.release"}}
        with patch.object(qa, "run", return_value=config):
            with self.assertRaisesRegex(ValueError, "Identificador"):
                qa.resolve(self.app, target, {})
            config["android"]["package"] = target["package"]
            target["updates"] = {"url": "https://example.invalid", "runtimeVersion": "qa", "channel": "internal"}
            with self.assertRaisesRegex(ValueError, "Runtime"):
                qa.resolve(self.app, target, {})

    def test_resolved_updates_require_installed_client_and_matching_channel(self):
        target = profile("qa")
        target["updates"] = {"url": "https://example.invalid", "runtimeVersion": "qa", "channel": "internal"}
        write(self.app / "node_modules/expo/bundledNativeModules.json", {"react-native": "0.81.5"})
        updates = {"url": target["updates"]["url"], "requestHeaders": {"expo-channel-name": "internal"}}
        config = {"android": {"package": target["package"]}, "updates": updates, "runtimeVersion": "qa"}
        with patch.object(qa, "run", return_value=config):
            with self.assertRaisesRegex(ValueError, "expo-updates"):
                qa.resolve(self.app, target, {})
            write(self.app / "node_modules/expo-updates/package.json", {})
            qa.resolve(self.app, target, {})
            for headers in ({}, {"expo-channel-name": "production"},
                            {"Expo-Channel-Name": "production", "expo-channel-name": "internal"}):
                updates["requestHeaders"] = headers
                with self.assertRaisesRegex(ValueError, "Canal"):
                    qa.resolve(self.app, target, {})

    def test_cancel_and_failed_build_remove_only_own_snapshot(self):
        original = self.lock.read_bytes()
        sibling = self.lab / "other-job"
        sibling.write_text("active")
        qa.git(self.app, "init", "-q")
        qa.git(self.app, "add", ".")
        qa.git(self.app, "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid", "commit", "-qm", "demo")
        args = SimpleNamespace(stage="qa", output=self.lab / "qa", signing_file=None)
        for error in (KeyboardInterrupt, subprocess.CalledProcessError(1, "npm")):
            with patch.object(qa, "resolve"), patch.object(qa, "run", side_effect=error):
                with self.assertRaises((KeyboardInterrupt, subprocess.CalledProcessError)):
                    qa.build(self.app, args, {"qa": profile("qa")})
            self.assertFalse(args.output.exists())
            self.assertFalse(list(self.lab.glob("expo-*")))
            self.assertEqual(self.lock.read_bytes(), original)
            self.assertEqual(sibling.read_text(), "active")
            self.assertEqual(qa.git(self.app, "status", "--porcelain"), "")


class AndroidEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.policy = {k: profile(k) for k in ("qa", "release")}
        self.path = self.lab / "policy.json"
        self.apk = self.lab / "app.apk"
        self.files = {"classes.dex": b"dex", "resources.arsc": b"image", "AndroidManifest.xml": b"xml",
                      "assets/index.android.bundle": b"hermes", "lib/x86_64/libapp.so": b"native"}
        self.release = self.policy["release"]

    def package(self):
        with ZipFile(self.apk, "w") as apk:
            for name, data in self.files.items():
                apk.writestr(name, data)

    def test_identifiers_keys_and_profiles_are_separate(self):
        for key in ("package", "signer", "profile"):
            write(self.path, self.policy | {"qa": self.policy["qa"] | {key: self.release[key]}})
            with self.assertRaises(ValueError):
                artifacts.read_policy(self.path)

    def test_native_updates_must_be_explicitly_disabled_when_present(self):
        entry = ('E: manifest\n  E: application\n    E: meta-data\n'
                 '      A: android:name="expo.modules.updates.ENABLED"\n      A: android:value=(type 0x12)')
        artifacts.check_update_client(entry + "0x0", self.release)
        for value in ("0xffffffff", "@0x1", ""):
            with self.assertRaises(ValueError):
                artifacts.check_update_client(entry + value, self.release)

    def test_updates_diagnostic_does_not_hide_development_client(self):
        warning = (b"launchAssetFile should not be called from expo-dev-client build, "
                   b"except for Detox testing")
        dex = b"dex\n039\0" + bytes([len(warning)]) + warning + b"\0"
        artifacts.check_content("classes2.dex", dex, [], apk=True)
        for extra in (b"expo-dev-client", b"Lexpo/modules/devclient/Main;",
                      b"Lexpo/modules/devlauncher/Main;", "expo-dev-client".encode("utf-16le")):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                artifacts.check_content("classes2.dex", dex + extra, [], apk=True)
        with self.assertRaises(ValueError):
            artifacts.check_content("classes.dex", dex, [])
        with self.assertRaises(ValueError):
            artifacts.check_content("assets/index.android.bundle", dex, [], apk=True)
        with self.assertRaises(ValueError):
            artifacts.check_content("classes.dex", dex, ["expo-dev-client"], apk=True)

    def test_reserved_headers_cannot_override_native_route(self):
        for header in ("Expo-Runtime-Version", "expo-platform"):
            with self.assertRaisesRegex(ValueError, "reservada"):
                channel({"expo-channel-name": "production", header: "qa"})

    def test_native_route_requires_matching_application_metadata_and_resources(self):
        route = {"url": "https://example.invalid/app", "runtimeVersion": "1-prod", "channel": "production"}
        target = self.release | {"updates": route}
        fields = {"ENABLED": "(type 0x12)0xffffffff", "EXPO_UPDATE_URL": json.dumps(route["url"]),
                  "EXPO_RUNTIME_VERSION": "@0x7f010000", "UPDATES_CONFIGURATION_REQUEST_HEADERS_KEY":
                  json.dumps(json.dumps({"expo-channel-name": "production"}))}
        entries = [f'    E: meta-data (line=1)\n'
                   f'      A: ns0:name(0x01010003)="expo.modules.updates.{name}"\n'
                   f'      A: ns0:value(0x01010024)={value}\n' for name, value in fields.items()]
        manifest = "E: manifest\n  E: application\n" + "".join(entries)
        resources = ('config (default):\n  resource 0x7f010000 org.example:string/runtime: t=0x03\n'
                     '    (string8) "1-prod"\n')
        artifacts.check_update_client(manifest, target, resources)
        artifacts.check_update_client(manifest.replace("@0x7f010000", '"1-prod"'), target)
        for invalid in (manifest.replace("production", "internal"), manifest.replace("/app", "/qa"),
                        manifest.replace("0xffffffff", "0x0"), manifest.replace("application", "activity"),
                        manifest + entries[-1], manifest.replace(entries[2], "")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                artifacts.check_update_client(invalid, target, resources)
        alternative = resources.replace("(default)", "fr").replace("1-prod", "1-qa")
        for invalid in ("", resources.replace("1-prod", "1-qa"), resources + alternative,
                        resources.replace("(default)", "fr")):
            with self.subTest(resources=invalid), self.assertRaises(ValueError):
                artifacts.check_update_client(manifest, target, invalid)
        with self.assertRaises(ValueError):
            artifacts.check_update_client(manifest, self.release, resources)

    def test_wrong_signature_debug_and_native_update_configuration(self):
        signer = "Signer #1 certificate SHA-256 digest: " + self.release["signer"]
        badge = "package: name='org.example.release' versionCode='4'"
        for replies in ([""], [signer, badge + "\napplication-debuggable"],
                        [signer, badge, "expo.modules.updates.EXPO_UPDATE_URL"]):
            with patch.object(artifacts, "tool_output", side_effect=replies), self.assertRaises(ValueError):
                artifacts.check_android(self.apk, self.release, self.lab)

    @patch.object(artifacts, "check_android")
    def test_even_disabled_markers_in_manifest_native_resources_or_hermes_fail(self, android):
        for name in self.files:
            before = self.files[name]
            self.files[name] = before + "LuchtarQA_disabled".encode("utf-16le")
            self.package()
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Componente"):
                artifacts.evidence(self.apk, self.policy, "release", "a" * 40, self.lab)
            self.files[name] = before

    @patch.object(artifacts, "check_android")
    def test_missing_or_mismatched_evidence_blocks_verification(self, android):
        self.package()
        write(self.path, self.policy)
        proof = self.lab / "evidence.json"
        args = ["expo_qa", "verify", str(self.apk), "--stage", "release", "--revision", "a" * 40,
                "--tools", str(self.lab), "--policy", str(self.path), "--evidence", str(proof)]
        with patch.object(sys, "argv", args):
            with self.assertRaises(FileNotFoundError):
                qa.main()
            write(proof, artifacts.evidence(self.apk, self.policy, "release", "a" * 40, self.lab))
            self.files["classes.dex"] += b"extra"
            self.package()
            with self.assertRaisesRegex(ValueError, "Evidencia"):
                qa.main()

    def test_offline_destination_runtime_and_payload(self):
        folder = self.lab / "update"
        folder.mkdir()
        with self.assertRaisesRegex(ValueError, "desactivadas"):
            artifacts.inspect_update(folder, self.release, [])
        for stage, target in self.policy.items():
            target["updates"] = {"url": "https://example.invalid", "runtimeVersion": stage, "channel": stage}
        write(self.path, self.policy)
        self.assertEqual(artifacts.read_policy(self.path), self.policy)
        payload = folder / "main.hbc"
        payload.write_bytes(b"clean")
        descriptor = {"package": self.release["package"], "destination": self.release["updates"],
                      "platform": "android", "bundle": payload.name,
                      "files": {payload.name: artifacts.digest(payload.read_bytes())}}
        write(folder / "update.json", descriptor)
        artifacts.inspect_update(folder, self.release, [])
        with self.assertRaises(ValueError):
            artifacts.inspect_update(folder, self.policy["qa"], [])
        for key in ("url", "runtimeVersion", "channel"):
            write(folder / "update.json", descriptor | {"destination": descriptor["destination"] | {key: "qa"}})
            with self.assertRaises(ValueError):
                artifacts.inspect_update(folder, self.release, [])
        write(folder / "update.json", descriptor)
        payload.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Inventario"):
            artifacts.inspect_update(folder, self.release, [])
        payload.write_bytes(b"luchtarQA")
        with self.assertRaisesRegex(ValueError, "Componente"):
            artifacts.inspect_update(folder, self.release, [])

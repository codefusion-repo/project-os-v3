import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from test_administration import setup

sdk = setup.build_toolchains()


class ReleaseTests(unittest.TestCase):
    def test_all_official_release_catalogs_and_digests(self):
        node = [{"version": "v24.22.3", "lts": "Krypton"}]
        with patch.object(sdk, "metadata", side_effect=[json.dumps(node).encode(),
                (("a" * 64) + "  node-v24.22.3-linux-x64.tar.xz\n").encode()]):
            self.assertEqual(sdk.release("node", "x86_64")[2], "a" * 64)
        flutter = {"current_release": {"stable": "x"}, "releases": [
            {"hash": "x", "channel": "stable", "version": "3.50.2", "dart_sdk_arch": "x64",
             "archive": "stable/linux/flutter_linux_3.50.2-stable.tar.xz", "sha256": "b" * 64},
            {"hash": "x", "channel": "stable", "version": "3.50.2", "dart_sdk_arch": "arm64",
             "archive": "stable/linux/flutter_linux_arm64_3.50.2-stable.tar.xz", "sha256": "c" * 64}]}
        with patch.object(sdk, "metadata", return_value=json.dumps(flutter).encode()):
            self.assertEqual(sdk.release("flutter", "aarch64")[2], "c" * 64)
        jdk = [{"binary": {"architecture": "x64", "os": "linux", "image_type": "jdk",
                           "package": {"link": "https://github.com/adoptium/temurin17-binaries/releases/download/fixture/jdk.tar.gz",
                                       "checksum": "d" * 64}}, "version": {"semver": "17.0.21.1+2"}}]
        with patch.object(sdk, "metadata", return_value=json.dumps(jdk).encode()):
            self.assertEqual(sdk.release("jdk", "x86_64")[2], "d" * 64)
        jdk[0]["binary"]["package"]["link"] = "https://github.com/other/release"
        with patch.object(sdk, "metadata", return_value=json.dumps(jdk).encode()):
            with self.assertRaises(ValueError):
                sdk.release("jdk", "x86_64")
        with patch.object(sdk, "metadata", return_value=json.dumps(
                {"version": "9.9.3", "final": True, "checksum": "e" * 64}).encode()):
            self.assertEqual(sdk.release("gradle", "x86_64")[2], "e" * 64)
        self.assertEqual(sdk.release("android", "x86_64")[2], sdk.ANDROID_SHA)
        with self.assertRaises(ValueError):
            sdk.release("android", "aarch64")

    def test_rejects_untrusted_url_and_bad_digest(self):
        for url in ("http://nodejs.org/a", "https://evil.invalid/a", "https://user@github.com/a"):
            with self.assertRaises(ValueError):
                sdk.safe_url(url)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(sdk, "opened", return_value=io.BytesIO(b"archive")):
                sdk.download("https://nodejs.org/a", hashlib.sha256(b"archive").hexdigest(), root / "ok")
            with patch.object(sdk, "opened", return_value=io.BytesIO(b"corrupt")):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    sdk.download("https://nodejs.org/a", "a" * 64, root / "bad")

    def test_zip_and_tar_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with zipfile.ZipFile(root / "zip", "w") as archive:
                archive.writestr("../outside", "bad")
            with self.assertRaises(ValueError):
                sdk.extract(root / "zip", root / "zip-content", True)
            with tarfile.open(root / "tar", "w") as archive:
                member = tarfile.TarInfo("../outside")
                member.size = 3
                archive.addfile(member, io.BytesIO(b"bad"))
            with self.assertRaises((ValueError, tarfile.TarError)):
                sdk.extract(root / "tar", root / "tar-content", False)
            self.assertFalse((root / "outside").exists())


@unittest.skipIf(os.getuid() == 0, "Requires unprivileged installation owner")
class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.object(setup, "ubuntu", return_value=True))
        self.enterContext(patch.object(setup, "activate_native_paths"))
        self.ui = Mock()
        self.ui.confirm.return_value = True
        self.root = setup.provider_directory()

    def managed(self, tool, version="1.0"):
        folder = self.root / tool
        self.assertTrue(setup.owned_directory(folder, create=True, private=True))
        sdk.write_receipt(folder, tool, version, "https://nodejs.org/fixture", "a" * 64)
        return folder

    def stage(self, provider, ui, tool, stage, version, url, digest, folder):
        source = stage / "sdk"
        source.mkdir(mode=0o700)
        (source / "version").write_text(version)
        if tool == "android":
            (source / "cmdline-tools/latest").mkdir(parents=True)
            (source / "cmdline-tools/latest/version").write_text(version)
        sdk.write_receipt(source, tool, version, url, digest)
        return source

    def test_install_update_rollback_remove_and_preserve_external(self):
        with patch.object(sdk, "observe", return_value=(False, [])), \
                patch.object(sdk.shutil, "which", side_effect=lambda n: "/usr/bin/javac" if n == "javac" else None), \
                patch.object(sdk, "release", return_value=("1.0", "https://services.gradle.org/a.zip", "a" * 64, "gradle")) as release, \
                patch.object(sdk, "staged_source", side_effect=self.stage):
            self.assertFalse(sdk.manage(setup, "gradle", "configure", self.ui, quiescent=lambda: False))
            self.assertFalse(self.root.exists())
            # Observe is deliberately false: installed SDK exists, but no claim of version verification.
            sdk.manage(setup, "gradle", "configure", self.ui, quiescent=lambda: True)
            self.assertEqual(sdk.receipt(setup, "gradle")["version"], "1.0")
            release.return_value = ("2.0", "https://services.gradle.org/b.zip", "b" * 64, "gradle")
            with patch.object(sdk, "staged_source", side_effect=ValueError("bad hash")):
                self.assertFalse(sdk.manage(setup, "gradle", "update", self.ui, quiescent=lambda: True))
            self.assertEqual(sdk.receipt(setup, "gradle")["version"], "1.0")
            original = Path.rename
            def fail_publish(path, destination):
                if path.name == "sdk" and destination == self.root / "gradle":
                    raise OSError("fixture failure")
                return original(path, destination)
            with patch.object(Path, "rename", fail_publish):
                self.assertFalse(sdk.manage(setup, "gradle", "update", self.ui, quiescent=lambda: True))
            self.assertEqual(sdk.receipt(setup, "gradle")["version"], "1.0")
            sdk.manage(setup, "gradle", "update", self.ui, quiescent=lambda: True)
            self.assertEqual(sdk.receipt(setup, "gradle")["version"], "2.0")
            self.assertTrue(sdk.manage(setup, "gradle", "remove", self.ui, quiescent=lambda: True))
            external = self.root / "gradle"
            external.mkdir()
            self.assertFalse(sdk.manage(setup, "gradle", "remove", self.ui, quiescent=lambda: True))
            self.assertTrue(external.exists())

    def test_node_and_jdk_dependencies_preserved(self):
        node = self.managed("node")
        (node / "lib/node_modules/codex").mkdir(parents=True)
        self.managed("jdk")
        self.managed("android")
        with patch.object(sdk, "release") as release:
            self.assertFalse(sdk.manage(setup, "node", "update", self.ui, quiescent=lambda: True))
            self.assertFalse(sdk.manage(setup, "node", "remove", self.ui, quiescent=lambda: True))
            self.assertFalse(sdk.manage(setup, "jdk", "remove", self.ui, quiescent=lambda: True))
            release.assert_not_called()
        self.assertTrue((node / "lib/node_modules/codex").is_dir())

    def test_android_update_preserves_packages_and_licenses(self):
        root = self.managed("android")
        for name in ("cmdline-tools/latest", "platforms/android-36", "licenses"):
            (root / name).mkdir(parents=True)
        (root / "licenses/fixture").write_text("accepted")
        (root / "platforms/android-36/android.jar").touch()
        with patch.object(sdk.shutil, "which", return_value="/usr/bin/javac"), \
                patch.object(sdk, "release", return_value=("2", "https://dl.google.com/a.zip", "b" * 64, "cmdline-tools")), \
                patch.object(sdk, "staged_source", side_effect=self.stage), \
                patch.object(sdk, "android_packages", return_value=True):
            self.assertTrue(sdk.manage(setup, "android", "update", self.ui, quiescent=lambda: True))
        self.assertEqual(sdk.receipt(setup, "android")["version"], "2")
        self.assertEqual((root / "licenses/fixture").read_text(), "accepted")
        self.assertTrue((root / "platforms/android-36/android.jar").is_file())

    def test_external_android_reused_with_explicit_native_licenses(self):
        root = self.home / "external"
        binary = root / "cmdline-tools/19/bin/sdkmanager"
        for path in (binary, root / "platform-tools/adb", root / "platforms/android-36/android.jar",
                     root / "build-tools/36.0.0/aapt2"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        with patch.object(sdk.shutil, "which", side_effect=lambda n: str(binary) if n == "sdkmanager" else "/usr/bin/javac"), \
                patch.object(sdk, "observe", return_value=(False, [])), \
                patch.object(setup, "execute", return_value=0) as execute:
            self.ui.entry.side_effect = ["36", "36.0.0", "36", "36.0.0"]
            self.ui.confirm.return_value = False
            self.assertFalse(sdk.manage(setup, "android", "configure", self.ui, quiescent=lambda: True))
            execute.assert_not_called()
            self.ui.confirm.return_value = True
            self.assertTrue(sdk.manage(setup, "android", "configure", self.ui, quiescent=lambda: True))
            args = [str(binary), "--sdk_root=" + str(root)]
            self.assertEqual([call.args[0] for call in execute.call_args_list], [
                args + ["--licenses"], args + ["--install", "platform-tools", "platforms;android-36", "build-tools;36.0.0"]])
        self.assertFalse((self.root / "android").exists())

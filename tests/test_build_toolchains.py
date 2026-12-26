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
    def test_unity_cli_linux_manifest_and_binary_digest(self):
        item = {"filename": "unity-linux-x64", "sha256": "a" * 64}
        manifest = {"version": "1.4.0", "binaries": {"linux-x64": item}}
        with patch.object(sdk, "metadata", side_effect=lambda url: json.dumps(manifest)):
            version, url, digest, folder = sdk.release("unity", "x86_64")
            self.assertEqual((version, digest, folder), ("1.4.0", item["sha256"], "unity"))
            self.assertEqual(url, "https://public-cdn.cloud.unity3d.com/hub/prod/cli/1.4.0/unity-linux-x64")
            for name, sha in (("unity-linux-x64", "bad"), ("../unity", "a" * 64)):
                item.update(filename=name, sha256=sha)
                with self.assertRaises(ValueError):
                    sdk.release("unity", "x86_64")

    def test_android_defaults_use_numeric_stable_versions_independently(self):
        repo = sdk.ET.fromstring("""<repository>
            <remotePackage path="platforms;android-40.1"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="platforms;android-40"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="platforms;android-9"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="platforms;android-41"><channelRef ref="channel-1"/></remotePackage>
            <remotePackage path="platforms;android-42"><channelRef ref="channel-0"/>
                <type-details><codename>Preview</codename></type-details></remotePackage>
            <remotePackage path="platforms;android-43-ext2"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="build-tools;39.10.2"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="build-tools;39.9.9"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="build-tools;40.0.0-rc1"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="build-tools;41.0.0" obsolete="true"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="build-tools;42.0.0"><channelRef ref="channel-0"/>
                <revision><preview>1</preview></revision></remotePackage>
            <remotePackage path="build-tools;43.0.0"/>
        </repository>""")
        self.assertEqual(sdk.android_defaults(repo), ("40.1", "39.10.2"))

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
                           "package": {"link": "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz",
                                       "name": "OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz",
                                       "checksum": "d" * 64}}, "version": {
                                           "semver": "17.0.21+100000002", "openjdk_version": "17.0.21.1+2"}}]
        with patch.object(sdk, "metadata", return_value=json.dumps(jdk).encode()):
            self.assertEqual(sdk.release("jdk", "x86_64")[::2], ("17.0.21.1+2", "d" * 64))
        jdk[0]["binary"]["package"]["link"] = "https://github.com/other/release"
        with patch.object(sdk, "metadata", return_value=json.dumps(jdk).encode()):
            with self.assertRaises(ValueError):
                sdk.release("jdk", "x86_64")
        with patch.object(sdk, "metadata", return_value=json.dumps(
                {"version": "9.9.3", "final": True, "checksum": "e" * 64}).encode()):
            self.assertEqual(sdk.release("gradle", "x86_64")[2], "e" * 64)

    def test_android_exact_archive_or_unique_catalog_sha256(self):
        def resolve(filename, extra=""):
            xml = f"""<repository><remotePackage path="cmdline-tools;latest"><channelRef ref="channel-0"/>
                <archives><archive><host-os>linux</host-os><complete><url>{filename}</url>
                <checksum type="sha1">{"1"*40}</checksum>{extra}</complete></archive></archives></remotePackage></repository>"""
            with patch.object(sdk, "metadata", side_effect=[xml.encode()]):
                return sdk.release("android", "x86_64")[:3]

        linux = "commandlinetools-linux-17093898_latest.zip"
        base = "https://dl.google.com/android/repository/"
        self.assertEqual(resolve(linux), ("17093898", base + linux,
                         "c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3"))
        other = "commandlinetools-linux-777_latest.zip"
        checksum = f'<checksum type="sha256">{"a"*64}</checksum>'
        self.assertEqual(resolve(other, checksum), ("777", base + other, "a" * 64))
        for filename, extra in ((other, ""), (other, checksum * 2), (linux, checksum),
                                (linux, '<checksum type="sha256"/>')):
            with self.subTest(filename=filename, extra=extra), self.assertRaisesRegex(ValueError, "SHA-256"):
                resolve(filename, extra)
        with self.assertRaisesRegex(ValueError, "Archivo Android"):
            resolve("commandlinetools-linux_latest.zip", checksum)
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
        self.catalog = self.enterContext(patch.object(sdk, "metadata", return_value=b"""<repository>
            <remotePackage path="platforms;android-38"><channelRef ref="channel-0"/></remotePackage>
            <remotePackage path="build-tools;37.1.2"><channelRef ref="channel-0"/></remotePackage>
        </repository>"""))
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

    def test_unity_reuse_cancel_and_failed_download(self):
        with patch.object(sdk, "observe", return_value=(True, [])), patch.object(sdk, "release") as release:
            self.assertTrue(sdk.manage(setup, "unity", "configure", self.ui, quiescent=lambda: False))
            release.assert_not_called()
        candidate = ("1.4.0", "https://public-cdn.cloud.unity3d.com/fixture", "a" * 64, "unity")
        with (patch.object(sdk, "observe", return_value=(False, [])),
              patch.object(sdk, "release", return_value=candidate),
              patch.object(sdk, "download", side_effect=ValueError("digest")) as download):
            self.ui.confirm.return_value = False
            self.assertFalse(sdk.manage(setup, "unity", "configure", self.ui, quiescent=lambda: True))
            download.assert_not_called()
            self.ui.confirm.return_value = True
            self.assertFalse(sdk.manage(setup, "unity", "configure", self.ui, quiescent=lambda: True))
            download.assert_called_once()
            self.assertFalse((self.root / "unity").exists())

    def test_install_update_rollback_remove_and_preserve_external(self):
        with patch.object(sdk, "observe", side_effect=lambda provider, tool: (tool == "jdk", [])), \
                patch.object(sdk.shutil, "which", side_effect=lambda n: "/usr/bin/javac" if n == "javac" else None), \
                patch.object(sdk, "release", return_value=("1.0", "https://services.gradle.org/a.zip", "a" * 64, "gradle")) as release, \
                patch.object(sdk, "staged_source", side_effect=self.stage):
            # New install succeeds even with an active Bridge; observe is deliberately false for Gradle.
            sdk.manage(setup, "gradle", "configure", self.ui, quiescent=lambda: False)
            self.assertEqual(sdk.receipt(setup, "gradle")["version"], "1.0")
            release.return_value = ("2.0", "https://services.gradle.org/b.zip", "b" * 64, "gradle")
            self.assertFalse(sdk.manage(setup, "gradle", "update", self.ui, quiescent=lambda: False))
            self.assertEqual(sdk.receipt(setup, "gradle")["version"], "1.0")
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
            with patch.object(sdk, "observe", return_value=(True, [])):
                self.assertTrue(sdk.manage(setup, "gradle", "update", self.ui, quiescent=lambda: True))
            self.assertEqual(sdk.receipt(setup, "gradle")["version"], "2.0")
            self.assertFalse((self.root / ".previous-gradle").exists())
            self.assertTrue(sdk.manage(setup, "gradle", "remove", self.ui, quiescent=lambda: True))
            external = self.root / "gradle"
            external.mkdir()
            self.assertFalse(sdk.manage(setup, "gradle", "remove", self.ui, quiescent=lambda: True))
            self.assertTrue(external.exists())

    def test_failed_effective_sdk_update_retains_previous_release(self):
        for tool in ("jdk", "android"):
            with self.subTest(tool=tool):
                previous = self.managed(tool, "1.0")
                if tool == "android":
                    (previous / "cmdline-tools/latest").mkdir(parents=True)
                    (previous / "cmdline-tools/latest/version").write_text("1.0")
                    (previous / "licenses").mkdir()
                    (previous / "licenses/fixture").write_text("accepted")
                else:
                    (previous / "version").write_text("1.0")
                with (patch.object(sdk, "release", return_value=("2.0", "https://nodejs.org/fixture", "b"*64, None)),
                      patch.object(sdk, "staged_source", side_effect=self.stage),
                      patch.object(sdk, "observe", return_value=(False, ["pending"])),
                      patch.object(sdk, "android_packages", return_value=True)):
                    self.assertFalse(sdk._manage(setup, tool, "update", self.ui, quiescent=lambda: True))
                    backup = self.root / (".previous-" + tool)
                    self.assertEqual(json.loads((backup / sdk.MARKER).read_text())["version"], "1.0")
                    old = backup / ("latest/version" if tool == "android" else "version")
                    self.assertEqual(old.read_text(), "1.0")
                    self.assertEqual(sdk.receipt(setup, tool)["version"], "2.0")
                    self.assertFalse(sdk._manage(setup, tool, "update", self.ui, quiescent=lambda: True))
                    if tool == "android":
                        self.assertEqual((previous / "licenses/fixture").read_text(), "accepted")

    def test_same_release_requires_effective_managed_sdk(self):
        root = self.managed("node", "v24.22.3")
        for name in ("node", "npm", "npx"):
            binary = root / "bin" / name
            binary.parent.mkdir(exist_ok=True)
            binary.write_text("#!/bin/sh\n")
            binary.chmod(0o700)
        foreign = self.home / "foreign"
        foreign.write_text("fixture")
        with (patch.object(sdk, "release", return_value=("v24.22.3", "https://nodejs.org/fixture", "a"*64, None)),
              patch.object(sdk, "staged_source") as staged,
              patch.object(sdk.shutil, "which") as which,
              patch.object(sdk, "version_probe") as version):
            which.side_effect = lambda name: str(root / "bin" / name)
            version.side_effect = lambda provider, binary, flag: (0, "24.22.3" if Path(binary).name == "node" else "11.1.0", "")
            self.assertTrue(sdk.manage(setup, "node", "update", self.ui, quiescent=lambda: True))
            which.side_effect = lambda name: None if name == "node" else str(root / "bin" / name)
            self.assertFalse(sdk.manage(setup, "node", "update", self.ui, quiescent=lambda: True))
            which.side_effect = lambda name: str(foreign if name == "node" else root / "bin" / name)
            self.assertFalse(sdk.manage(setup, "node", "update", self.ui, quiescent=lambda: True))
            which.side_effect = lambda name: str(root / "bin" / name)
            version.side_effect = lambda *args: (0, "24.22.2", "")
            self.assertFalse(sdk.manage(setup, "node", "update", self.ui, quiescent=lambda: True))
            staged.assert_not_called()
            self.assertEqual(sdk.receipt(setup, "node")["version"], "v24.22.3")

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

    def test_android_package_cancellation_allows_configure_after_update(self):
        root = self.managed("android")
        (root / "cmdline-tools/latest").mkdir(parents=True)
        with (patch.object(sdk, "observe", return_value=(True, [])),
              patch.object(sdk, "release", return_value=("2", "https://dl.google.com/a.zip", "b"*64, None)),
              patch.object(sdk, "staged_source", side_effect=self.stage),
              patch.object(sdk, "android_packages", side_effect=[False, True]) as packages):
            self.assertFalse(sdk.manage(setup, "android", "update", self.ui, quiescent=lambda: True))
            self.assertFalse((self.root / ".previous-android").exists())
            self.assertEqual(sdk.receipt(setup, "android")["version"], "2")
            self.assertTrue(sdk.manage(setup, "android", "configure", self.ui, quiescent=lambda: True))
            self.assertEqual(packages.call_count, 2)

    def test_android_update_preserves_packages_and_licenses(self):
        root = self.managed("android")
        for name in ("cmdline-tools/latest", "platforms/android-36", "licenses"):
            (root / name).mkdir(parents=True)
        (root / "licenses/fixture").write_text("accepted")
        (root / "platforms/android-36/android.jar").touch()
        with patch.object(sdk.shutil, "which", return_value="/usr/bin/javac"), \
                patch.object(sdk, "observe", return_value=(True, [])), \
                patch.object(sdk, "release", return_value=("2", "https://dl.google.com/a.zip", "b" * 64, "cmdline-tools")), \
                patch.object(sdk, "staged_source", side_effect=self.stage), \
                patch.object(sdk, "android_packages", return_value=True):
            self.assertTrue(sdk.manage(setup, "android", "update", self.ui, quiescent=lambda: True))
        self.assertEqual(sdk.receipt(setup, "android")["version"], "2")
        self.assertEqual((root / "licenses/fixture").read_text(), "accepted")
        self.assertTrue((root / "platforms/android-36/android.jar").is_file())

    def test_android_install_reuses_catalog_and_accepts_defaults(self):
        self.catalog.return_value = self.catalog.return_value.replace(b"</repository>", b"""
            <remotePackage path="cmdline-tools;latest"><channelRef ref="channel-0"/>
                <archives><archive><host-os>linux</host-os><complete>
                    <url>commandlinetools-linux-123_latest.zip</url>
                    <checksum type="sha256">""" + b"a"*64 + b"""</checksum>
                </complete></archive></archives>
            </remotePackage></repository>""")
        self.ui.entry.side_effect = lambda label, default: default
        def stage(*args):
            source = self.stage(*args)
            for path in ("cmdline-tools/latest/bin/sdkmanager", "platform-tools/adb",
                         "platforms/android-38/android.jar", "build-tools/37.1.2/aapt2"):
                (source / path).parent.mkdir(parents=True, exist_ok=True)
                (source / path).touch()
            return source

        with (patch.object(sdk.platform, "machine", return_value="x86_64"),
              patch.object(sdk.shutil, "which", side_effect=lambda n: "/usr/bin/javac" if n == "javac" else None),
              patch.object(sdk, "observe", side_effect=[(True, []), (False, []), (True, [])]),
              patch.object(sdk, "staged_source", side_effect=stage),
              patch.object(setup, "execute", return_value=0) as execute):
            self.assertTrue(sdk.manage(setup, "android", "configure", self.ui, quiescent=lambda: True))
        self.catalog.assert_called_once()
        self.assertEqual(execute.call_args.args[0][-4:], [
            "--install", "platform-tools", "platforms;android-38", "build-tools;37.1.2"])

    def test_android_catalog_failure_allows_cancel_without_licenses(self):
        binary = self.home / "sdkmanager"
        binary.touch()
        self.ui.entry.return_value = ""
        with (patch.object(sdk.shutil, "which", return_value="/usr/bin/javac"),
              patch.object(setup, "execute") as execute):
            for failure in (OSError(), sdk.ET.ParseError()):
                self.catalog.side_effect = failure
                self.assertFalse(sdk.android_packages(setup, self.ui, self.home, executable=binary))
                self.assertEqual(self.ui.entry.call_args.kwargs["default"], "")
            execute.assert_not_called()

    def test_external_android_reused_with_explicit_native_licenses(self):
        root = self.home / "external"
        binary = root / "cmdline-tools/19/bin/sdkmanager"
        for path in (binary, root / "platform-tools/adb", root / "platforms/android-36/android.jar",
                     root / "build-tools/36.0.0/aapt2"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        with patch.object(sdk.shutil, "which", side_effect=lambda n: str(binary) if n == "sdkmanager" else "/usr/bin/javac"), \
                patch.object(sdk, "observe", side_effect=lambda provider, tool: (tool == "jdk", [])), \
                patch.object(setup, "execute", return_value=0) as execute:
            self.ui.entry.side_effect = ["36", "36.0.0", "36", "36.0.0"]
            self.ui.confirm.return_value = False
            self.assertFalse(sdk.manage(setup, "android", "configure", self.ui, quiescent=lambda: True))
            execute.assert_not_called()
            self.ui.confirm.return_value = True
            self.assertTrue(sdk.manage(setup, "android", "configure", self.ui, quiescent=lambda: True))
            self.assertEqual([c.kwargs["default"] for c in self.ui.entry.call_args_list],
                             ["38", "37.1.2", "38", "37.1.2"])
            args = [str(binary), "--sdk_root=" + str(root)]
            self.assertEqual([call.args[0] for call in execute.call_args_list], [
                args + ["--licenses"], args + ["--install", "platform-tools", "platforms;android-36", "build-tools;36.0.0"]])
        self.assertFalse((self.root / "android").exists())


class RecoveryTests(unittest.TestCase):
    def test_temurin_403_falls_back_to_exact_official_asset(self):
        import urllib.error
        tag = "jdk-17.0.21.1+2"
        name = "OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz"
        asset = {"name": name, "browser_download_url":
                 "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/" + name,
                 "digest": "sha256:" + "a" * 64}
        response = {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset]}
        error = urllib.error.HTTPError("https://api.adoptium.net/", 403, "Forbidden", {}, None)
        with patch.object(sdk, "metadata", side_effect=[error, json.dumps(response).encode()]):
            self.assertEqual(sdk.release("jdk", "x86_64"), ("17.0.21.1+2", asset["browser_download_url"], "a" * 64, None))
        asset["digest"] = ""
        with patch.object(sdk, "metadata", side_effect=[error, json.dumps(response).encode()]):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                sdk.release("jdk", "x86_64")

    def test_dependency_install_is_guided_and_cancelable(self):
        ui = Mock()
        with patch.object(sdk, "observe", return_value=(False, [])), patch.object(sdk, "_manage", return_value=True) as manage:
            ui.confirm.return_value = False
            self.assertFalse(sdk.manage(setup, "android", "configure", ui, quiescent=lambda: False))
            manage.assert_not_called()
            ui.confirm.return_value = True
            self.assertTrue(sdk.manage(setup, "android", "configure", ui, quiescent=lambda: False))
            self.assertEqual([c.args[1:3] for c in manage.call_args_list], [("jdk", "configure"), ("android", "configure")])

    def test_stderr_reports_known_diagnostic_without_private_output(self):
        self.assertEqual(sdk.stderr_reason("error while loading shared libraries: libz.so.1: secret"), "Falta biblioteca: libz.so.1")
        self.assertNotIn("secret", sdk.stderr_reason("token=secret"))
        result = Mock(returncode=0, stdout="", stderr='openjdk version "17.0.21.1"')
        with patch.object(sdk.subprocess, "run", return_value=result):
            self.assertEqual(sdk.version_probe(setup.installer_environment, "/fixture/java", "-version")[:2], (0, "17.0.21.1"))

    def test_version_probe_isolates_environment_and_parses_full_node_version(self):
        def run(args, **kwargs):
            self.assertEqual(kwargs["env"]["HOME"], str(kwargs["cwd"]))
            self.assertNotEqual(kwargs["env"]["HOME"], str(Path.home()))
            self.assertNotIn("FIXTURE_SECRET", kwargs["env"])
            self.assertNotIn("NODE_OPTIONS", kwargs["env"])
            self.assertEqual(kwargs["env"]["PATH"], os.environ["PATH"])
            return Mock(returncode=0, stdout="v24.22.3\n", stderr="")
        with (patch.dict(os.environ, {"FIXTURE_SECRET": "fixture", "NODE_OPTIONS": "fixture"}),
              patch.object(sdk.subprocess, "run", side_effect=run)):
            self.assertEqual(sdk.version_probe(setup.installer_environment, "/fixture/node", "--version")[:2], (0, "24.22.3"))

class ReleaseReceiptTests(unittest.TestCase):
    def test_staging_preserves_release_identity_not_executable_version(self):
        for tool, release_version, observed_version, folder, url, names in (
            ("jdk", "17.0.21.1+2", "17.0.21.1", "jdk", "https://github.com/adoptium/fixture.tar.gz", ("bin/java", "bin/javac")),
            ("android", "15859902", "22.0", "cmdline-tools", "https://dl.google.com/fixture.zip", ("bin/sdkmanager",)),
        ):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as temp:
                stage = Path(temp)
                def extracted(archive, target, zipped):
                    for name in names:
                        binary = target / folder / name
                        binary.parent.mkdir(parents=True, exist_ok=True)
                        binary.write_text("#!/bin/sh\n")
                        binary.chmod(0o700)
                    if tool == "android":
                        (target / folder / "source.properties").write_text("Pkg.Revision=22.0")
                    elif tool == "jdk":
                        (target / folder / "release").write_text('JAVA_RUNTIME_VERSION="' + release_version + '"\n')
                with patch.object(sdk, "download"), patch.object(sdk, "extract", side_effect=extracted), \
                        patch.object(sdk, "version_probe", return_value=(0, observed_version, "")):
                    source = sdk.staged_source(setup.installer_environment, Mock(), tool, stage, release_version, url, "a" * 64, folder)
                self.assertEqual(json.loads((source / sdk.MARKER).read_text())["version"], release_version)
                if tool == "jdk":
                    (source / "release").write_text('JAVA_RUNTIME_VERSION="17.0.21.1+9"\n')
                    with self.assertRaisesRegex(sdk.ToolchainError, "build JDK"):
                        sdk.expected_version(tool, source, release_version)

    def test_android_cli_version_is_specific_to_the_verified_build(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def extract(archive, target, zipped):
                package = target / "cmdline-tools"
                (package / "bin").mkdir(parents=True)
                binary = package / "bin/sdkmanager"
                binary.write_text("#!/bin/sh\necho '1.1.17205650 (Android CLI)'\n")
                binary.chmod(0o700)
                (package / "source.properties").write_text("Pkg.Revision=24.0\n")

            with patch.object(sdk, "download"), patch.object(sdk, "extract", side_effect=extract):
                source = sdk.staged_source(setup.installer_environment, Mock(), "android", root,
                    "17093898", "https://dl.google.com/android/repository/" + sdk.ANDROID_ARCHIVE,
                    sdk.ANDROID_SHA256, "cmdline-tools")
            self.assertEqual(json.loads((source / sdk.MARKER).read_text())["version"], "17093898")
            self.assertEqual(sdk.expected_version("android", source, "99999999"), "24.0")
            source.rename(root / "android")
            package = root / "android/cmdline-tools/latest"
            with (patch.object(setup, "provider_directory", return_value=root),
                  patch.dict(os.environ, {"HOME": str(root), "PATH": str(package / "bin")})):
                self.assertTrue(sdk.observe(setup, "android", manager_only=True)[0])
                (package / "bin/sdkmanager").write_text("#!/bin/sh\necho '1.1.17205651 (Android CLI)'\n")
                self.assertFalse(sdk.observe(setup, "android", manager_only=True)[0])
            for revision in ("23.0", "24.0\nPkg.Revision=24.0"):
                (package / "source.properties").write_text("Pkg.Revision=" + revision)
                with self.assertRaises(sdk.ToolchainError):
                    sdk.expected_version("android", root / "android", "17093898")

    def test_staged_node_uses_complete_native_version(self):
        for output, valid in (("v24.22.3", True), ("v24.22.4", False)):
            with self.subTest(output=output), tempfile.TemporaryDirectory() as name:
                stage = Path(name)
                def extract(archive, target, zipped):
                    for binary in ("node", "npm", "npx"):
                        path = target / "sdk/bin" / binary
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text("#!/bin/sh\n")
                        path.chmod(0o700)
                def run(args, **kwargs):
                    return Mock(returncode=0, stdout=output if Path(args[0]).name == "node" else "11.1.0", stderr="")
                with (patch.object(sdk, "download"), patch.object(sdk, "extract", side_effect=extract),
                      patch.object(sdk.subprocess, "run", side_effect=run)):
                    args = (setup.installer_environment, Mock(), "node", stage, "v24.22.3", "https://nodejs.org/fixture.tar.xz", "a"*64, "sdk")
                    if valid:
                        self.assertTrue((sdk.staged_source(*args) / sdk.MARKER).exists())
                    else:
                        with self.assertRaisesRegex(sdk.ToolchainError, "no corresponde"):
                            sdk.staged_source(*args)

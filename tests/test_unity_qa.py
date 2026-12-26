import hashlib
import importlib.util
import json
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("unity_qa", Path(__file__).parents[1] / "tools/unity_qa.py")
qa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qa)


class UnityBuildTests(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.lab / "game"
        for directory in qa.INPUTS:
            (self.root / directory).mkdir(parents=True)
        self.version = "6000.7.1f1"
        (self.root / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: " + self.version)
        for name in ("manifest.json", "packages-lock.json"):
            (self.root / "Packages" / name).write_text('{"dependencies":{}}')
        (self.root / "Assets/Scene.unity").write_bytes(b"sample")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args])

    def commit(self):
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@example.org", "commit", "-qm", "scene")

    def test_mcp_selects_only_the_cli_status_tool_for_the_requested_project(self):
        with patch("sys.argv", ["unity_qa.py", "mcp", str(self.root)]), patch.object(qa.os, "execlp") as launch:
            qa.main()
        launch.assert_called_once_with("unity", "unity", "mcp", "--project-path", str(self.root.resolve()),
                                       "--tools", "unity-status", "--cli-tools")

    def test_busy_missing_version_pending_license_and_missing_module(self):
        editor = self.lab / "Unity"
        editor.touch(mode=0o700)
        (self.lab / "Data/PlaybackEngines/LinuxStandaloneSupport").mkdir(parents=True)
        match = {"location": str(editor), "version": self.version, "installed": True}
        lock = self.root / "Temp/UnityLockfile"
        lock.parent.mkdir()
        lock.touch()
        with patch.object(qa, "cli") as cli:
            with self.assertRaisesRegex(ValueError, "ocupado"):
                qa.preflight(self.root, "Linux")
            cli.assert_not_called()
            self.assertTrue(lock.exists())
            lock.unlink()
            for licensed, items, target, reason in [
                (True, [dict(match, version="6000.0.1f1")], "Linux", "ausente"),
                (True, [match, match], "Linux", "ambiguo"),
                (False, [match], "Linux", "licencia"),
                (True, [match], "Android", "módulos"),
            ]:
                cli.side_effect = [{"active": licensed}, {"items": items}]
                with self.assertRaisesRegex(ValueError, reason):
                    qa.preflight(self.root, target)

    def test_same_revision_distinct_overlays_and_interruption(self):
        self.commit()
        for profile in ("qa", "release", "development"):
            destination = self.lab / profile
            self.assertEqual(qa.stage(self.root, destination, profile), self.git("rev-parse", "HEAD").decode().strip())
            self.assertEqual((destination / "Assets/LuchtarQA/LuchtarClock.cs").exists(), profile == "qa")
        with patch.object(qa, "preflight", return_value=("Unity", self.version)), \
                patch.object(qa.shutil, "copytree", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                qa.build(self.root, self.lab / "cancel", "qa", "Linux")
        self.assertFalse(list((self.lab / "cancel").iterdir()))
        self.assertFalse(self.git("status", "--porcelain"))

    def test_accidental_symbol_and_dirty_sources_fail_closed(self):
        settings = self.root / "ProjectSettings/ProjectSettings.asset"
        settings.write_text("scriptingDefineSymbols: LUCHTAR_QA")
        self.commit()
        with self.assertRaisesRegex(ValueError, "persistente"):
            qa.stage(self.root, self.lab / "release", "release")
        settings.write_text("local")
        with self.assertRaisesRegex(ValueError, "pendientes"):
            qa.stage(self.root, self.lab / "qa", "qa")
        self.assertEqual(settings.read_text(), "local")

    def test_response_file_cannot_enable_reserved_define(self):
        response = self.root / "Assets/csc.rsp"
        response.write_text("-define:LUCHTAR_QA\n")
        self.commit()
        with self.assertRaisesRegex(ValueError, "QA"):
            qa.stage(self.root, self.lab / "release", "release")
        self.assertFalse(self.git("status", "--porcelain"))

    def test_assembly_version_define_cannot_enable_qa(self):
        assembly = self.root / "Assets/Game.asmdef"
        assembly.write_text(json.dumps({"name": "Game", "versionDefines": [
            {"name": "Unity", "expression": "6000.0", "define": "LUCHTAR_QA"}
        ]}))
        self.commit()
        with self.assertRaisesRegex(ValueError, "QA"):
            qa.stage(self.root, self.lab / "release", "release")

    def test_clean_response_file_is_preserved(self):
        response = self.root / "Assets/csc.rsp"
        response.write_text("-define:GAME_FEATURE\n")
        self.commit()
        target = self.lab / "clean"
        qa.stage(self.root, target, "release")
        self.assertEqual((target / "Assets/csc.rsp").read_bytes(), response.read_bytes())

    def test_zip_magic_in_compression_library_and_real_nested_archive(self):
        path = self.lab / "library.dll"
        path.write_bytes(b"MZ" + b"PK\x05\x06" + b"\xff" * 18)
        with path.open("rb") as stream:
            qa.check_container(stream)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("Luchtar.QA.dll", b"hidden")
        with path.open("rb") as stream, self.assertRaisesRegex(ValueError, "anidado"):
            qa.check_container(stream)

    def linux_player(self):
        player = self.lab / "player"
        managed = player / "Player_Data/Managed"
        managed.mkdir(parents=True)
        for path in (managed / "UnityEngine.CoreModule.dll", player / "Player", player / "UnityPlayer.so"):
            path.write_bytes(b"fixture")
        return player

    def test_opaque_streaming_asset_is_rejected_even_with_matching_receipt(self):
        player = self.linux_player()
        assets = player / "Player_Data/StreamingAssets"
        assets.mkdir()
        adapter = self.lab / "Luchtar.QA.dll"
        adapter.write_bytes(b"LuchtarClock")
        resource = assets / "sample.tgz"
        with tarfile.open(resource, "w:gz") as archive:
            archive.add(adapter, arcname=adapter.name)
        for name in ("sample.tgz", "sample.bytes"):
            if resource.name != name:
                resource = resource.rename(assets / name)
            with self.subTest(name=name, step="package"):
                with self.assertRaisesRegex(ValueError, "Contenedor"):
                    qa.package_linux(player, self.lab / (name + ".zip"), "release")
            with self.subTest(name=name, step="verify"):
                package = self.lab / ("existing-" + name + ".zip")
                with zipfile.ZipFile(package, "w") as output:
                    for path in player.rglob("*"):
                        if path.is_file():
                            output.write(path, path.relative_to(player))
                evidence = dict(revision="r", profile="release", target="Linux",
                                sha256=hashlib.sha256(package.read_bytes()).hexdigest())
                with self.assertRaisesRegex(ValueError, "Contenedor"):
                    qa.verify(package, evidence, "r", "release", "Linux")

    def test_package_contamination_and_missing_or_mutated_evidence(self):
        player = self.linux_player()
        managed = player / "Player_Data/Managed"
        package = self.lab / "clean.zip"
        qa.package_linux(player, package, "release")
        evidence = dict(revision="r", profile="release", target="Linux", sha256=hashlib.sha256(package.read_bytes()).hexdigest())
        qa.verify(package, evidence, "r", "release", "Linux")
        for invalid in (None, dict(evidence, profile="qa"), dict(evidence, revision="other")):
            with self.assertRaises(ValueError):
                qa.verify(package, invalid, "r", "release", "Linux")
        package.write_bytes(b"modified")
        with self.assertRaises(ValueError):
            qa.verify(package, evidence, "r", "release", "Linux")
        (managed / "renamed.dll").write_bytes(b"a" * (2**20 - 4) + "LuchtarClock".encode("utf-16le"))
        with self.assertRaisesRegex(ValueError, "Residuo"):
            qa.package_linux(player, self.lab / "bad.zip", "release")
        with self.assertRaisesRegex(ValueError, "Ensamblado"):
            qa.package_linux(player, self.lab / "empty.zip", "qa")

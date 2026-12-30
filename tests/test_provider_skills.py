"""Acceptance at the TUI, shared catalog and publication boundaries."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_select import selector

tools = selector.load_tool("provider_setup")
skills = selector.load_tool("provider_skills")
tui = selector.load_tool("administration_tui")


def document(name, marker):
    return f"---\nname: {name}\ndescription: Fixture\n---\n{marker}\n".encode()


class ProviderSkills(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(home / ".codex")}))
        self.files = {"SKILL.md": document("deploy-to-vercel", "preview-only"), "references/example.md": b"notes"}
        self.guide = skills.GUIDES["Vercel"]._replace(
            digest=skills.fingerprint(self.files), references="references/example.md")
        self.enterContext(patch.dict(skills.GUIDES, Vercel=self.guide))
        self.ui = Mock()
        self.ui.confirm.return_value = True
        self.connect = self.enterContext(patch.object(skills.http.client, "HTTPSConnection"))
        self.client = self.connect.return_value
        self.client.getresponse.side_effect = self.response

    def response(self):
        url = self.client.request.call_args.args[1]
        key = url.split(self.guide.folder + "/")[-1]
        result = io.BytesIO(self.files[key])
        result.status = 200
        return result

    def manage(self):
        skills.manage("Vercel", tools, self.ui)

    def test_connection_can_skip_resume_and_reopen_without_download_or_login(self):
        admin = tui.Administration(selector, tools, ui=self.ui)
        self.ui.menu.side_effect = ["add", "skills", "back", "skills", "skills", "back"]
        self.ui.confirm.side_effect = [False, True]
        with (patch.object(admin, "load_tool", return_value=skills),
              patch.object(tools, "native_detect", return_value="Instalado"),
              patch.object(tools, "vercel_accounts", side_effect=[{}, {"work": None}, {"work": None}]),
              patch.object(tools, "vercel_change") as connect):
            admin.native("Vercel")
            self.connect.assert_not_called()
            self.assertFalse(self.guide.target.exists())
            admin.native("Vercel")
        connect.assert_called_once()
        self.connect.assert_called_once_with("raw.githubusercontent.com", timeout=15)
        self.assertEqual(self.ui.confirm.call_count, 2)
        self.assertIn(self.guide.repo, str(self.ui.confirm.call_args))
        self.assertIn(self.guide.revision[:12], str(self.ui.confirm.call_args))
        self.assertEqual(skills.installed(self.guide, tools), self.guide.revision)
        self.assertEqual((self.guide.target / "references/example.md").read_bytes(), b"notes")

    def test_two_providers_expose_names_then_only_the_requested_body(self):
        aws = self.guide.target.parent / "aws-deployment/SKILL.md"
        aws.parent.mkdir(parents=True)
        original = document("aws-deployment", "pipeline-only")
        aws.write_bytes(original)
        self.manage()
        catalog = tools.skill_catalog()
        self.assertEqual(catalog, {"status": "available", "names": ["aws-deployment", "deploy-to-vercel"]})
        self.assertEqual(tools.skill_document("aws-deployment"), original.decode())
        self.assertEqual(tools.skill_document(self.guide.name), self.files["SKILL.md"].decode())
        self.assertEqual(aws.read_bytes(), original)
        with patch.object(tools, "probe", return_value=(0, '{"skills":[{"name":"aws-deployment"}]}')):
            skills.manage("AWS CLI v2", tools, self.ui)
        self.assertIn("1 guía", str(self.ui.show.call_args))

    def test_external_or_modified_installation_is_preserved(self):
        self.guide.target.mkdir(parents=True)
        file = self.guide.target / "SKILL.md"
        file.write_bytes(b"mine")
        self.manage()
        self.assertEqual(file.read_bytes(), b"mine")
        self.connect.assert_not_called()
        file.unlink()
        self.guide.target.rmdir()
        self.manage()
        file.write_bytes(b"edited")
        self.manage()
        self.assertEqual(file.read_bytes(), b"edited")
        self.assertEqual(self.connect.call_count, 1)

    def test_failure_and_cancel_leave_complete_old_release_until_confirmed_update(self):
        self.manage()
        old = self.guide.target / "SKILL.md"
        before = old.read_bytes()
        self.files["SKILL.md"] = document(self.guide.name, "updated")
        release = self.guide._replace(revision="b"*40, digest=skills.fingerprint(self.files))
        skills.GUIDES["Vercel"] = release
        self.ui.confirm.return_value = False
        self.manage()
        self.assertEqual(self.connect.call_count, 1)
        self.ui.confirm.return_value = True
        with patch.object(skills, "publish", side_effect=OSError):
            self.manage()
        self.assertEqual(old.read_bytes(), before)
        self.assertEqual(skills.installed(release, tools), self.guide.revision)
        self.manage()
        self.assertEqual(old.read_bytes(), self.files["SKILL.md"])
        self.assertEqual(skills.installed(release, tools), release.revision)

    def test_fail_closed_on_changed_reference_redirect_or_untrusted_path(self):
        self.files["references/example.md"] = b"unexpected"
        self.manage()
        self.assertFalse(self.guide.target.exists())
        redirect = io.BytesIO()
        redirect.status = 302
        self.client.getresponse.side_effect = [redirect]
        self.manage()
        self.assertFalse(self.guide.target.exists())
        self.guide.target.symlink_to(Path.home(), target_is_directory=True)
        self.manage()
        self.assertFalse((Path.home() / "SKILL.md").exists())
        self.assertEqual(self.connect.call_count, 2)

    def test_user_disable_survives_install_and_catalog_reads_no_bodies(self):
        config = Path.home() / ".codex/config.toml"
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600)
        config.write_text('[[skills.config]]\nname = "deploy-to-vercel"\nenabled = false\n')
        self.manage()
        self.assertEqual(skills.installed(self.guide, tools), self.guide.revision)
        with patch.object(tools, "skill_bytes", wraps=tools.skill_bytes) as read:
            self.assertEqual(tools.skill_catalog()["names"], [])
            read.assert_not_called()
            with self.assertRaises(ValueError):
                tools.skill_document(self.guide.name)
            config.unlink()
            self.assertEqual(tools.skill_catalog()["names"], [self.guide.name])
            read.assert_called_once_with(self.guide.target / "SKILL.md", prefix=True)

    def test_local_changes_during_update_win(self):
        self.manage()
        file = self.guide.target / "SKILL.md"
        release = self.guide._replace(revision="c"*40)
        def edit(guide, providers):
            file.write_bytes(b"local changes")
            return self.files
        with patch.object(skills, "download", side_effect=edit), self.assertRaises(ValueError):
            skills.install(release, self.guide.revision, tools)
        self.assertEqual(file.read_bytes(), b"local changes")

    def test_unknown_provider_cannot_trigger_a_download(self):
        skills.manage("Unknown", tools, self.ui)
        self.ui.confirm.assert_not_called()
        self.connect.assert_not_called()
        self.ui.show.assert_called_once()

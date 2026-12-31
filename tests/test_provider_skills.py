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
        self.guide = next(g for g in skills.GUIDES["Vercel"] if g.name == "deploy-to-vercel")._replace(
            digest=skills.fingerprint(self.files), references="references/example.md")
        self.catalog = skills.GUIDES.copy()
        self.enterContext(patch.dict(skills.GUIDES, Vercel=(self.guide,)))
        self.ui = Mock()
        self.ui.confirm.return_value = True
        self.ui.menu.return_value = [self.guide.name]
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
        self.ui.menu.side_effect = ["add", "skills", [self.guide.name], "back",
                                    "skills", [self.guide.name], "skills", "back"]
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
            notes, pending = skills.choices("AWS CLI v2", tools)
        self.assertNotIn("aws-deployment", pending)
        self.assertIn("aws-deployment", str(notes))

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
        skills.GUIDES["Vercel"] = (release,)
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

    def test_keyboard_selects_two_and_confirms_once_in_the_real_terminal_menu(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        ui = tui.Terminal()
        selected = []
        keys = iter([" \x1b[B \r", "\x1b[6~\x1b[B\r"])
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            def menu(*args, **kwargs):
                pipe.send_text(next(keys))
                return tui.Terminal.menu(ui, *args, **kwargs)

            ui.menu = menu
            ui.progress = ui.clear = ui.show = Mock()
            with patch.object(skills, "install", side_effect=lambda g, *_: selected.append(g.name)):
                skills.manage("Google Play", tools, ui)
        self.assertEqual(selected, ["engage-sdk-integration", "play-billing-library-version-upgrade"])

    def write_guide(self, name, body=None):
        path = self.guide.target.parent / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(document(name, body or f"Only {name}"))
        return path

    def test_every_provider_uses_the_same_order_and_only_reviewed_edges(self):
        for provider, group in self.catalog.items():
            with self.subTest(provider=provider):
                name = group[0].name
                self.write_guide(name, "Read ../unrelated/SKILL.md first.")
                self.write_guide("unrelated")
                self.write_guide("shared")
                self.write_guide("nested")
                requires = {name: ("shared", "nested"), "nested": ("shared",)}
                with patch.dict(tools.SKILL_REQUIREMENTS, requires, clear=True), \
                        patch.object(tools, "skill_bytes", wraps=tools.skill_bytes) as read:
                    bundle = tools.skill_context(name, automatic=True)
                    self.assertEqual([item["name"] for item in bundle["dependencies"]], ["shared", "nested"])
                    self.assertTrue(all(item["untrusted_content"] for item in bundle["dependencies"]))
                    self.assertCountEqual([call.args[0].parent.name for call in read.call_args_list],
                                          [name, "shared", "nested"])
                with patch.dict(tools.SKILL_REQUIREMENTS, {}, clear=True):
                    self.assertNotIn("dependencies", tools.skill_context(name, automatic=True))

    def test_drive_recipe_one_confirmation_and_one_copy_per_prerequisite(self):
        recipe = "recipe-email-drive-link"
        self.ui.menu.return_value = [recipe, "gws-drive-upload"]
        expected = ["gws-shared", "gws-drive", "gws-gmail", recipe, "gws-drive-upload"]

        def create(guide, previous, providers):
            self.write_guide(guide.name)

        with patch.object(skills, "install", side_effect=create) as install:
            self.ui.confirm.return_value = False
            skills.manage("Google Drive", tools, self.ui)
            install.assert_not_called()
            self.ui.confirm.reset_mock()
            self.ui.confirm.return_value = True
            skills.manage("Google Drive", tools, self.ui)
        self.ui.confirm.assert_called_once()
        review = self.ui.confirm.call_args.args[1]
        self.assertEqual(sum("Requisito ·" in line for line in review), 3)
        self.assertEqual([c.args[0].name for c in install.call_args_list], expected)
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(selector.show_skills(tools, [recipe]), 0)
        cli = json.loads(output.getvalue())
        self.assertEqual(cli, tools.skill_context(recipe, automatic=True))
        self.assertEqual([d["name"] for d in cli["dependencies"]], expected[:3])
        self.assertNotIn("gws-drive-upload", json.dumps(cli))

    def test_failure_blocks_only_dependents_and_existing_prerequisites_are_reused(self):
        self.write_guide("gws-shared")
        self.ui.menu.return_value = ["recipe-organize-drive-folder", "gws-drive-upload"]
        with patch.object(skills, "install", side_effect=[OSError(), None]) as install:
            skills.manage("Google Drive", tools, self.ui)
        self.assertEqual([c.args[0].name for c in install.call_args_list], ["gws-drive", "gws-drive-upload"])
        self.assertIn("× recipe-organize-drive-folder", str(self.ui.show.call_args))

    def test_disabled_prerequisite_is_not_downloaded_implicitly(self):
        self.ui.menu.return_value = ["recipe-email-drive-link"]
        with patch.object(tools, "skill_preferences", return_value=[("gws-shared", False)]):
            skills.manage("Google Drive", tools, self.ui)
        self.connect.assert_not_called()
        self.assertIn("Revisa gws-shared", str(self.ui.show.call_args))

    def test_missing_disabled_or_explicit_only_dependency_cannot_return_partial_content(self):
        root = "gws-drive"
        self.write_guide(root)

        def unavailable():
            self.assertNotIn(root, tools.skill_catalog()["names"])
            for automatic in (True, False):
                with self.assertRaisesRegex(ValueError, "SKILL_DEPENDENCY_UNAVAILABLE"):
                    tools.skill_context(root, automatic=automatic)
            with patch("sys.stdout", new_callable=io.StringIO) as output, patch("sys.stderr"):
                self.assertEqual(selector.show_skills(tools, [root]), 2)
                self.assertEqual(output.getvalue(), "")

        unavailable()
        dep = self.write_guide("gws-shared")
        config = Path.home() / ".codex/config.toml"
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600)
        config.write_text('[[skills.config]]\nname="gws-shared"\nenabled=false\n')
        unavailable()
        config.unlink()
        (dep.parent / "agents").mkdir()
        (dep.parent / "agents/openai.yaml").write_text("policy:\n  allow_implicit_invocation: false\n")
        unavailable()
        self.assertIn("Only gws-shared", tools.skill_context("gws-shared")["content"])

    def test_cycles_and_combined_limit_fail_closed_without_affecting_other_guides(self):
        for name in ["gws-drive", "gws-shared", "unrelated"]:
            self.write_guide(name)
        with patch.dict(tools.SKILL_REQUIREMENTS, {"gws-shared": ("gws-drive",)}):
            self.assertEqual(tools.skill_catalog()["names"], ["unrelated"])
            with self.assertRaisesRegex(ValueError, "CYCLIC_SKILL_DEPENDENCY"):
                tools.skill_context("gws-drive", automatic=True)
        with patch.object(tools, "MAX_SKILL_BYTES", 90):
            with self.assertRaisesRegex(ValueError, "SKILL_CONTEXT_TOO_LARGE"):
                tools.skill_context("gws-drive", automatic=True)
        self.assertIn("gws-drive", tools.skill_catalog()["names"])

    def test_unknown_provider_cannot_trigger_a_download(self):
        skills.manage("Unknown", tools, self.ui)
        self.ui.confirm.assert_not_called()
        self.connect.assert_not_called()
        self.ui.show.assert_called_once()

    def test_offers_track_the_inventory_and_distinguish_play(self):
        inventory = tools.integration_inventory(Path.home())["integrations"]
        # These integrations share installed guides but have no curated collection of their own.
        self.assertEqual(set(inventory) - {"Local Bridge", "Claude Code", "Antigravity CLI"}, set(self.catalog))
        for agent in tools.TERMINAL_AGENTS:
            self.assertIn(agent, inventory)
            self.assertEqual(skills.offer(agent), "Consultar disponibilidad")
        offers = [g for group in self.catalog.values() for g in group]
        self.assertEqual(len(offers), len({g.name for g in offers}))
        self.assertLessEqual(len(offers), tools.MAX_SKILLS)
        for group in self.catalog.values():
            names = {g.name for g in group}
            self.assertEqual(set(tools.skill_order(names)), names)
        self.assertTrue(set(tools.SKILL_REQUIREMENTS) <= {g.name for g in offers})
        for guide in offers:
            self.assertTrue(guide.purpose)
            self.assertRegex(guide.revision, "^[a-f0-9]{40}$")
            self.assertRegex(guide.digest, "^[a-f0-9]{64}$")
            self.assertLessEqual(len(guide.name), 64)
            self.assertIsNotNone(tools.SKILL_NAME.fullmatch(guide.name))
            self.assertLess(len(guide.references.split()), 64)
        admin = tui.Administration(selector, tools, ui=self.ui)
        self.ui.menu.side_effect = ["play-skills", [], "back"]
        with patch.object(admin, "load_tool", return_value=skills):
            self.assertEqual(admin.provider_menu("Google Cloud CLI", [], []), "back")
        self.assertIn("Guías oficiales de Google Play", str(self.ui.menu.call_args_list[0]))
        self.assertIn("play-billing-library-version-upgrade", str(self.ui.menu.call_args_list[1]))
        self.ui.confirm.assert_not_called()
        self.connect.assert_not_called()

    def test_one_consent_partial_failure_retry_and_no_unselected_download(self):
        other = self.guide._replace(folder="skills/preview", purpose="Otra tarea")
        skip = other._replace(folder="skills/skip")
        docs = {"SKILL.md": document(other.name, "other-only")}
        other = other._replace(digest=skills.fingerprint(docs), references="")
        skills.GUIDES["Vercel"] = self.guide, other, skip
        self.ui.menu.return_value = [other.name, self.guide.name]
        with patch.object(skills, "download", side_effect=[OSError(), self.files]) as get:
            self.manage()
        self.assertEqual([c.args[0] for c in get.call_args_list], [other, self.guide])
        self.ui.confirm.assert_called_once()
        self.assertNotIn(skip.name, str(self.ui.confirm.call_args))
        self.assertIn("× preview", str(self.ui.show.call_args))
        self.assertFalse(other.target.exists())
        self.ui.menu.return_value = [other.name]
        with patch.object(skills, "download", return_value=docs) as get:
            self.manage()
            get.assert_called_once_with(other, tools)
        self.assertEqual(tools.skill_context(other.name, automatic=True)["content"], docs["SKILL.md"].decode())
        for guide, files in [(self.guide, self.files), (other, docs)]:
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(selector.show_skills(tools, [guide.name]), 0)
            self.assertEqual(json.loads(output.getvalue())["content"], files["SKILL.md"].decode())
        self.assertFalse(skip.target.exists())
        with self.assertRaises(ValueError):
            tools.skill_context("pre", automatic=True)

    def test_escape_empty_selection_duplicate_name_and_native_codex_never_write(self):
        for choice in (None, []):
            self.ui.menu.return_value = choice
            self.manage()
        with patch.dict(skills.GUIDES, Extra=(self.guide._replace(repo="other/owner"),)):
            self.manage()
            self.assertIn("ambiguo", str(self.ui.show.call_args))
        native = Path.home() / ".codex/skills" / self.guide.name
        native.mkdir(parents=True)
        self.manage()
        self.assertIn("Externa", str(self.ui.show.call_args))
        self.assertFalse(self.guide.target.exists())
        self.ui.confirm.assert_not_called()
        self.connect.assert_not_called()

    def test_native_and_private_preferences_are_visible_without_reading_bodies(self):
        folder = self.guide.target.parent / "aws-deployment"
        folder.mkdir(parents=True)
        data = b"---\nname: aws-deployment\ndescription: AWS\nmetadata:\n  version: 2.1\n---\n"
        path = folder / "SKILL.md"
        path.write_bytes(data + b"Private body")
        self.assertEqual(tools.skill_bytes(path, prefix=True), data)
        with patch.object(tools, "probe", return_value=(0, '{"skills":[{"name":"aws-deployment"}]}')):
            notes, pending = skills.choices("AWS CLI v2", tools)
        self.assertNotIn("aws-deployment", pending)
        self.assertIn("v2.1", str(notes))
        (folder / "agents").mkdir()
        (folder / "agents/openai.yaml").write_text("policy:\n  allow_implicit_invocation: false\n")
        self.assertNotIn("aws-deployment", tools.skill_catalog()["names"])
        with self.assertRaises(ValueError):
            tools.skill_context("aws-deployment", automatic=True)
        self.assertIn("Private body", tools.skill_context("aws-deployment")["content"])

    def test_explicit_invocation_and_custom_exclusions_in_all_terminal_environments(self):
        folder = self.guide.target.parent / "named"
        (folder / "agents").mkdir(parents=True)
        (folder / "SKILL.md").write_bytes(document("named", "fixture"))
        (folder / "agents/openai.yaml").write_text("policy:\n  allow_implicit_invocation: false\n")
        custom = Path.home() / "custom"
        custom.mkdir(mode=0o700)
        os.environ["CODEX_HOME"] = str(custom)
        with patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
            self.assertEqual(selector.show_skills(tools, ["--automatic", "named"]), 2)
            self.assertEqual(selector.show_skills(tools, ["named"]), 0)
            config = custom / "config.toml"
            config.touch(mode=0o600)
            config.write_text('[[skills.config]]\nname="named"\nenabled=false\n')
            with patch.dict(os.environ, tools.terminal_environment(), clear=True):
                self.assertEqual(selector.show_skills(tools, ["named"]), 2)
                self.assertNotIn("named", tools.skill_catalog()["names"])

    def test_large_catalog_and_visible_overflow_do_not_block_exact_reads(self):
        for idx in range(150):
            folder = self.guide.target.parent / f"sample-{idx}"
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_bytes(document(folder.name, str(idx)))
        self.assertEqual(len(tools.skill_catalog()["names"]), 150)
        with patch.object(tools, "MAX_SKILLS", 1):
            self.manage()
            self.assertIn("Catálogo incompleto", str(self.ui.show.call_args))
            self.assertEqual(tools.skill_context("sample-149", automatic=True)["content"],
                             document("sample-149", "149").decode())

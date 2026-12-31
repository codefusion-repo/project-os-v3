"""Exercise the operator's menu without requiring a terminal or a live installation."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_administration import selector, setup, tui


editor = selector.load_tool("methodology_editor")
store = selector.load_tool("methodology_store", relative="local-bridge/src/project_os_bridge/methodology_store.py")
SOURCE = "# Demo\n\n## Uno\n\n- A\n  - anidada\n- B\n\n## Dos\n\nEjemplo\n\n~~~sh\n## texto\n- literal\n~~~\n"
REVISION = "a" * 40


class LocalMethodology(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        self.original = SOURCE
        self.revision = REVISION
        self.verified = lambda: (self.revision, self.original)
        self.ui = Mock()
        self.admin = tui.Administration(selector, setup, ui=self.ui)
        self.admin.verified_methodology = self.verified

    def operate(self, choices, text=(), approvals=(True,)):
        self.ui.menu.side_effect = choices
        self.ui.confirm.side_effect = approvals
        self.ui.markdown.side_effect = text
        self.admin.methodology()

    def read(self):
        return store.effective(self.original)[0]

    def save(self, value, token=store.OFFICIAL):
        return store.save(editor.compare(self.original, value), token, self.revision, self.original, self.verified)

    def test_terminal_accepts_multiline_and_cancels_without_an_external_editor(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
            terminal = tui.Terminal()
            keys.send_text("Tres\r- Regla\x13")
            self.assertEqual(terminal.markdown("Sección", "## "), "## Tres\n- Regla")
            keys.send_text("cambio\x07")
            self.assertIsNone(terminal.markdown("Cancelar", "Texto"))

    def test_official_roundtrip_and_markdown_boundaries(self):
        for doc in (SOURCE, (selector.ROOT / "PROJECT_OS.md").read_text(),
                    "## A\n\n1. Uno\n   sigue\n2. Dos\n\n" + chr(96) * 3 + "\n## B\n" + chr(96) * 3):
            data = editor.compare(doc, doc)
            self.assertEqual(store.render(data), doc)
            self.assertEqual(store.render(data, 0), doc)
        sections = editor.split(SOURCE)
        self.assertEqual(len(sections), 3)
        self.assertEqual(sections[1][1], ["- A\n  - anidada\n", "- B\n\n"])
        self.assertEqual(sections[2][1][-1], "~~~sh\n## texto\n- literal\n~~~\n")

    def test_edit_delete_and_restore_adjacent_instructions_without_losing_neighbors(self):
        self.operate([1, 0, "delete", 1, "edit", "add", "back", "current", "official", "save"],
                     ["- Modificada", "- Nueva"])
        edited = SOURCE.replace("- A\n  - anidada\n", "").replace("- B\n\n", "- Modificada\n\n- Nueva\n\n")
        self.assertEqual(self.read(), edited)
        self.assertGreaterEqual(self.ui.show.call_count, 3)
        self.operate([1, 0, "restore", 2, "delete", "back", "save"])
        self.assertEqual(self.read(), SOURCE.replace("- B", "- Modificada"))
        self.operate([1, 1, "restore", "back", "save"])
        self.assertEqual(store.effective(SOURCE), (SOURCE, None))

    def test_previous_edition_keeps_deleted_and_modified_neighbors_distinct(self):
        self.operate([1, 0, "delete", 1, "edit", "back", "save"], ["- Modificada"])
        self.operate(["reset", "save"], approvals=[True, True])
        self.operate(["previous", "save"], approvals=[True, True])
        self.operate([1, 0, "restore", "back", "save"])
        self.assertEqual(self.read(), SOURCE.replace("- B", "- Modificada"))

    def test_section_edit_preserves_deleted_slots_and_local_additions(self):
        self.operate([1, 0, "delete", 1, "edit", "add", "back", "save"], ["- Modificada", "- Propia"])
        self.operate([1, "edit", "back", "save"], ["## Otro\n\n- Modificada\n\n- Propia\n\n"])
        self.operate([1, 0, "restore", "back", "save"])
        expected = SOURCE.replace("## Uno", "## Otro").replace("- B", "- Modificada\n\n- Propia")
        self.assertEqual(self.read(), expected)
        self.operate([1, 1, "restore", 2, "delete", "back", "save"])
        self.assertEqual(self.read(), SOURCE.replace("## Uno", "## Otro"))

    def test_pasted_instructions_can_be_edited_independently(self):
        self.operate([1, "add", "back", "save"], ["- Primera\n  - anidada\n- Segunda"])
        items = store.edition(store.current())["sections"][1][1]
        self.assertEqual([text for old, text in items if old is None],
                         ["- Primera\n  - anidada\n", "- Segunda\n\n"])
        self.operate([1, 3, "delete", "back", "save"])
        self.assertEqual(self.read(), SOURCE.replace("## Dos", "- Primera\n  - anidada\n## Dos"))

    def test_merge_in_another_section_preserves_instruction_identity(self):
        self.operate([1, 0, "delete", 1, "edit", "back", "save"], ["- Editada"])
        self.original = SOURCE.replace("Ejemplo", "Nuevo ejemplo")
        self.revision = "b" * 40
        merged = self.original.replace("- A\n  - anidada\n", "").replace("- B", "- Editada")
        self.operate(["merge", "save"], [merged])
        self.operate([1, 0, "restore", "back", "save"])
        self.assertEqual(self.read(), self.original.replace("- B", "- Editada"))
        self.operate([1, 1, "restore", "back", "save"])
        self.assertEqual(self.read(), self.original)

    def test_combined_section_edit_never_assigns_a_replacement_to_the_wrong_neighbor(self):
        self.operate([1, "edit", "back", "save"], ["## Uno\n\n- Editada\n\n"])
        self.operate([1, 0, "restore", "back", "save"])
        self.assertEqual(self.read(), SOURCE.replace("- B", "- Editada"))

    def test_invalid_action_in_same_menu_preserves_last_valid_draft(self):
        self.operate([1, 1, "edit", "add", "add", "back", "save"], ["- Válida", " ", "á" * 32768])
        self.assertEqual(self.read(), SOURCE.replace("- B", "- Válida"))

    def test_list_content_does_not_start_another_section(self):
        for item in ("- Lista\n  ## Interior\n", "- ~~~sh\n  ## literal\n  ~~~\n",
                     "1. Lista\n   ~~~\n   ## literal\n   ~~~\n", "- Lista\n  - ~~~\n    ## literal\n    ~~~\n"):
            with self.subTest(item=item):
                text = "## Lista\n" + item + "- Segunda\n## Otra\nFinal\n"
                sections = editor.split(text)
                self.assertEqual(len(sections), 3)
                self.assertEqual(sections[1][1], [item, "- Segunda\n"])
                self.assertEqual(store.render(editor.compare(text, text)), text)
        with self.assertRaises(ValueError):
            editor.split("- ~~~sh\n  ## sin cierre\n")

    def test_sections_and_undo_full_reset(self):
        self.operate(["add", 1, "delete", 2, "edit", "back", "save"],
                     ["## Nueva\n\nTexto\n", "## Otro\n\nEditada\n"])
        edited = "# Demo\n\n## Otro\n\nEditada\n## Nueva\n\nTexto\n"
        self.assertEqual(self.read(), edited)
        self.operate([1, "restore", 2, "restore", 3, "delete", "save"])
        self.assertEqual(self.read(), SOURCE)
        self.operate(["previous", "save"], approvals=[True, True])
        self.assertEqual(self.read(), edited)
        self.operate(["reset", "back"], approvals=[False])
        self.assertEqual(self.read(), edited)
        self.operate(["reset", "save"], approvals=[True, True])
        self.assertEqual(self.read(), SOURCE)

    def test_cancel_invalid_and_nested_job_never_publish(self):
        self.operate([1, 0, "edit", "back", "save", "back"], ["new"], [False, True])
        for invalid in ("", "   ", "## Sin instrucciones\n", "## A\n~~~\n", "## A\n" + "á" * 32768):
            self.operate(["add", "back"], [invalid])
        with patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE="fixture"):
            self.operate([])
        self.assertFalse(store.directory().exists())
        for invalid in ("", " \n", "\x1b[2J", "á" * 32769):
            with self.assertRaises(ValueError):
                store.validate(invalid)
        store.validate("á" * 32768)

    def test_two_homes_and_concurrent_save(self):
        original = store.current()
        local = SOURCE.replace("- A", "- Local")
        token = self.save(local)
        with patch.dict(os.environ, HOME=str(self.home / "other")):
            self.assertEqual(self.read(), SOURCE)
            self.assertEqual(store.current(), store.OFFICIAL)
        with self.assertRaisesRegex(ValueError, "CONCURRENT_EDIT"):
            self.save("stale", original)
        self.assertEqual(self.read(), local)
        self.assertEqual(store.current(), token)
        self.assertEqual((store.directory() / token).stat().st_mode & 0o777, 0o600)

    def test_update_conflict_requires_review_and_preserves_previous(self):
        changed = SOURCE.replace("- B", "- Editada")
        token = self.save(changed)
        self.revision = "b" * 40
        self.assertEqual(self.read(), changed)
        self.original = SOURCE.replace("Ejemplo", "Nuevo ejemplo")
        with self.assertRaisesRegex(ValueError, "BASE_CHANGED"):
            self.read()
        self.operate(["diff", "back"])
        self.assertEqual(store.current(), token)
        merged = self.original.replace("- B", "- Editada")
        self.operate(["merge", "save"], [merged])
        self.assertEqual(self.read(), merged)
        self.assertEqual(store.effective(SOURCE, token=token)[0], changed)
        self.operate(["reset", "save"], approvals=[True, True])
        self.assertEqual(self.read(), self.original)

    def test_concurrent_update_write_failure_and_tamper(self):
        token = self.save("Edición\n")
        data = editor.compare(SOURCE, "Otra\n")
        with self.assertRaisesRegex(ValueError, "BASE_CHANGED"):
            store.save(data, token, REVISION, SOURCE, lambda: ("b" * 40, SOURCE))
        replace = os.replace

        def fail_pointer(source, target):
            if target.name == "current":
                raise OSError()
            replace(source, target)

        with patch.object(os, "replace", side_effect=fail_pointer), self.assertRaises(OSError):
            self.save("Otra\n", token)
        self.assertEqual(self.read(), "Edición\n")
        record = store.directory() / token
        record.write_bytes(record.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "INTEGRITY"):
            self.read()
        record.unlink()
        record.symlink_to(self.home)
        with self.assertRaises(OSError):
            self.read()

    def test_git_managed_or_linked_state_is_rejected(self):
        (self.home / ".git").mkdir()
        with self.assertRaises(ValueError):
            self.save("private")
        self.assertFalse(store.directory().exists())
        store.directory().symlink_to(self.home)
        with self.assertRaises(ValueError):
            self.read()

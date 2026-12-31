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

    def resolve_change(self, before, after):
        merged = self.read().replace(before, after)
        self.original = self.original.replace(before, after)
        self.revision = "b" * 40
        self.operate(["merge", "save"], [merged])
        self.assertEqual(self.read(), merged)

    def test_merge_in_same_section_keeps_deleted_rule_and_addition_separate(self):
        self.operate([1, 1, "delete", "add", "back", "save"], ["- Local"])
        self.resolve_change("- A\n", "- Oficial\n")
        self.operate([1, 1, "restore", "back", "save"])
        self.assertEqual(self.read(), self.original.replace("## Dos", "- Local\n\n## Dos"))

    def test_new_official_title_does_not_pair_independent_instructions_by_position(self):
        self.operate([1, 1, "delete", "add", "back", "save"], ["- Local"])
        self.resolve_change("## Uno", "## Título nuevo")
        self.operate([1, 1, "restore", "back", "save"])
        self.assertEqual(self.read(), self.original.replace("## Dos", "- Local\n\n## Dos"))

    def test_merge_retains_independent_last_section(self):
        self.operate([2, "delete", "add", "save"], ["## Personal\n\n- Local\n"])
        self.resolve_change("- A\n", "- Oficial\n")
        self.operate([2, "restore", "save"])
        self.assertEqual(self.read(), self.original + "## Personal\n\n- Local\n")

    def test_merge_keeps_renamed_section_with_reused_title(self):
        self.original += "## Tres\n\n- Final\n"
        self.operate([1, "delete", 2, "edit", "back", "save"], ["## Uno\n\n- Local\n\n"])
        self.resolve_change("- Final", "- Actualizada")
        self.operate([1, "restore", "save"])
        self.assertEqual(self.read(), self.original.split("## Dos")[0] + "## Uno\n\n- Local\n\n## Tres\n\n- Actualizada\n")

    def test_indented_siblings_can_be_removed_and_restored_independently(self):
        for spaces in range(4):
            with self.subTest(spaces=spaces):
                pad = " " * spaces
                first = f"{pad}- Primera\n{pad}  - Hija\n"
                last = f"{pad}- Segunda\n"
                code = f"{pad}- ~~~sh\n{pad}  ## literal\n{pad}  ~~~\n"
                self.assertEqual(editor.split(first + code + last)[0][1], [first, code, last])
        self.operate(["add", "save"], ["## Lista\n  - Primera\n  - Segunda\n"])
        self.operate([3, 0, "delete", "back", "save"])
        self.assertEqual(self.read(), SOURCE + "## Lista\n  - Segunda\n")
        self.original = SOURCE + "## Oficial\n  - Uno\n  - Dos\n"
        (self.home / "indented").mkdir()
        with patch.dict(os.environ, HOME=str(self.home / "indented")):
            self.operate([3, 0, "delete", "back", "save"])
            self.assertEqual(self.read(), self.original.replace("  - Uno\n", ""))
            self.operate([3, 0, "restore", "back", "save"])
            self.assertEqual(self.read(), self.original)

    def test_legacy_pair_can_restore_original_without_discarding_edited_text(self):
        sections = editor.compare(SOURCE, SOURCE)
        items = sections[1][1]
        items[0][1], items[1][1] = "- Local\n\n", None
        token = store.save(sections, store.current(), self.revision, SOURCE, self.verified)
        self.operate([1, 0, "restore_keep", "back", "save"])
        self.assertEqual(self.read(), SOURCE.replace("- B", "- Local"))
        self.assertEqual(store.edition(store.current())["parent"], token)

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

    def test_official_recovery_needs_no_parser_and_keeps_history(self):
        token = self.save(SOURCE.replace("- B", "- Personal"))
        self.original += "\n## Nueva\n\n- - ~~~sh\n    echo hola\n    ~~~\n"
        self.revision = "b" * 40
        with (patch.object(self.admin, "load_tool", side_effect=lambda name, **kw:
                           editor if name == "methodology_editor" else store),
              patch.object(editor, "split", side_effect=AssertionError("unexpected parsing"))):
            self.operate(["reset", "save", "back"], approvals=[False, True])
            self.assertEqual(store.current(), token)
            self.operate(["reset", "save"])
        self.assertEqual(store.effective(self.original), (self.original, None))
        self.assertEqual(store.edition(store.current())["parent"], token)
        self.assertIn("Personal", store.effective(SOURCE, token=token)[0])
        self.assertTrue(any("Nueva" in str(call) for call in self.ui.show.call_args_list))

    def test_compact_nested_list_fence_keeps_examples_together(self):
        example = "- - ~~~sh\n    ## literal\n    echo hola\n    ~~~\n"
        self.assertEqual(editor.split(example + "- Otra\n")[0][1], [example, "- Otra\n"])

    def test_independent_paragraphs_survive_rename_and_merge(self):
        self.operate(["add", 3, "add", "back", "save"], ["## Personal\n\nPrimera", "Segunda"])
        text = self.read()
        self.operate([3, "edit", "back", "save"], ["## Nueva\n\nPrimera\nSegunda\n\n"])
        self.assertEqual(self.read(), text.replace("Personal", "Nueva"))
        self.assertEqual(len(store.edition(store.current())["sections"][3][1]), 2)
        self.resolve_change("Ejemplo", "Nuevo ejemplo")
        self.operate([3, 0, "delete", "back", "save"])
        self.assertEqual(self.read(), self.original + "## Nueva\n\nSegunda\n\n")

    def test_independent_additions_survive_an_unrelated_update(self):
        self.operate(["add", 3, "add", "back", "save"], ["## Personal\n\n- Primera", "  - Segunda"])
        self.resolve_change("Ejemplo", "Otra versión")
        self.operate([3, 0, "delete", "back", "save"])
        self.assertTrue(self.read().endswith("## Personal\n\n  - Segunda\n\n"))

    def test_official_adoption_of_local_title_and_rule_creates_no_duplicates(self):
        local = "## Acuerdo\n\n- A\n  - anidada\n- Local\n\n"
        self.operate([1, "edit", "back", 2, 0, "edit", "back", "save"], [local, "Privada"])
        merged = self.read()
        self.original = SOURCE.replace("## Uno", "## Acuerdo").replace("- B", "- Local")
        self.operate(["merge", "save"], [merged])
        sections = store.edition(store.current())["sections"]
        self.assertEqual(len(sections), 3)
        self.assertEqual(editor.section_label(sections[1]), "Original · Acuerdo")
        self.assertEqual(self.read(), merged)

    def test_converged_instruction_keeps_other_local_edits(self):
        self.operate([1, 0, "edit", 1, "edit", "back", "save"], ["- Temporal", "- Conservar"])
        self.original = SOURCE.replace("Ejemplo", "Nuevo ejemplo")
        merged = self.original.replace("- B", "- Conservar")
        self.operate(["merge", "save"], [merged])
        items = store.edition(store.current())["sections"][1][1]
        self.assertEqual(items, [["- A\n  - anidada\n"] * 2, ["- B\n\n", "- Conservar\n\n"]])
        self.assertEqual(self.read(), merged)

    def test_accepted_official_rename_keeps_the_last_paragraph_and_addition_separate(self):
        self.original = (selector.ROOT / "PROJECT_OS.md").read_text()
        index = len(editor.split(self.original)) - 1
        title, blocks = editor.split(self.original)[index]
        self.operate([index, "add", "back", "save"], ["Regla añadida"])
        self.resolve_change(title, "## Título actualizado\n\n")
        items = store.edition(store.current())["sections"][index][1]
        self.assertEqual(items[-2:], [[blocks[-1], blocks[-1]], [None, "Regla añadida\n\n"]])
        self.operate([index, len(items) - 2, "delete", "back", "save"])
        self.assertEqual(self.read(), self.original.removesuffix(blocks[-1]) + "Regla añadida\n\n")
        self.operate([index, len(items) - 2, "restore", "back", "save"])
        self.assertEqual(self.read(), self.original + "Regla añadida\n\n")

    def test_official_rename_to_an_independent_title_does_not_absorb_it(self):
        addition = "## Personal\n\n- Regla propia\n"
        self.operate([2, "delete", "add", "save"], [addition])
        saved = self.read()
        self.original = SOURCE.replace("## Dos", "## Personal")
        self.operate(["merge", "save"], [saved])
        self.assertEqual(self.read(), saved)
        self.operate([2, "restore", "save"])
        self.assertEqual(self.read(), self.original + addition)
        self.operate(["previous", "save"], approvals=[True, True])
        self.assertEqual(self.read(), saved)

    def test_resolving_a_local_rename_does_not_absorb_a_deleted_section(self):
        self.operate([2, "delete", "add", "save"], ["## Personal\n\n- Mi texto\n"])
        saved = self.read()
        self.original = SOURCE.replace("- B", "- Nueva")
        merged = saved.replace("- B", "- Nueva").replace("## Personal", "## Dos")
        self.operate(["merge", "save"], [merged])
        self.operate([2, "restore", "save"])
        self.assertEqual(self.read(), self.original + "## Dos\n\n- Mi texto\n")

    def test_identical_bodies_with_different_history_do_not_transfer_slots(self):
        pairs = [["- A\n", None], [None, "- B\n"]]
        previous = [[["## A\n"] * 2, pairs], [["## B\n"] * 2, [["- A\n", "- B\n"]]]]
        merged = editor.compare("## C\n- A\n", "## C\n- B\n", previous)
        self.assertEqual(merged[1][1], pairs)

    def test_standalone_and_nested_examples_with_no_blank_line(self):
        for fence in ("~~~", chr(96) * 3):
            for pad in ("", "  "):
                example = f"{pad}{fence}sh\n{pad}## literal\n{pad}{fence}\n"
                text = "- A\n" + example + "- B\n"
                expected = ["- A\n" + example] if pad else ["- A\n", example]
                self.assertEqual(editor.split(text)[0][1], expected + ["- B\n"])

    def test_independent_fence_survives_neighbor_change_and_deletion(self):
        self.original = "## Inicio\n\n- A\n## Fin\n\n- B\n"
        example = "~~~sh\necho ejemplo\n~~~"
        self.operate([1, "add", "add", "back", "save"], [example, "- C"])
        self.resolve_change("- A", "- Actualizada")
        self.operate([1, 0, "delete", "back", "save"])
        self.assertEqual(self.read(), "## Inicio\n\n" + example + "\n\n- C\n\n## Fin\n\n- B\n")

    def test_preview_preserves_the_direction_of_tab_changes_after_terminal_cleanup(self):
        plain = "- Regla\n"
        for before, after, sign in [("\t" + plain, plain, "-"), (plain, "\t" + plain, "+")]:
            editor.preview(self.ui, before, after, "Guardada")
            rows = [tui.clean(line) for line in self.ui.show.call_args.args[1]]
            self.assertIn(sign + "⟦TAB⟧- Regla", rows)
            self.assertEqual(sum("⟦TAB⟧" in line for line in rows), 1)

    def test_structural_failure_keeps_last_valid_draft(self):
        self.operate([1, 0, "edit", "add", "back", "save"],
                     ["- Válida", "  ~~~sh\n  echo hola\n~~~"])
        self.assertEqual(self.read(), SOURCE.replace("- A\n  - anidada", "- Válida"))
        self.assertIn("bloque de código", str(self.ui.show.call_args_list))

    def test_reset_rechecks_base_and_writer_before_publication(self):
        token = self.save(SOURCE.replace("- B", "- Local"))
        with self.assertRaisesRegex(ValueError, "BASE_CHANGED"):
            store.save(None, token, REVISION, SOURCE, lambda: ("c" * 40, SOURCE))
        self.assertEqual(store.current(), token)
        winner = self.save(SOURCE.replace("- B", "- Otra edición"), token)
        with self.assertRaisesRegex(ValueError, "CONCURRENT_EDIT"):
            store.save(None, token, REVISION, SOURCE, self.verified)
        self.assertEqual(store.current(), winner)
        self.assertIn("Otra edición", self.read())

    def test_final_validation_failure_keeps_editor_and_draft_open(self):
        ui = Mock()
        ui.menu.side_effect = [1, 1, "edit", "back", "save", "save"]
        ui.markdown.return_value = "- Válida"
        ui.confirm.return_value = True
        validate = editor.validate_draft
        calls = 0

        def fail_once(storage, text):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValueError("Error de ensayo")
            validate(storage, text)

        with patch.object(editor, "validate_draft", side_effect=fail_once):
            editor.edit(ui, store, self.verified)
        self.assertEqual(self.read(), SOURCE.replace("- B", "- Válida"))
        self.assertIn("Error de ensayo", str(ui.show.call_args_list))
        ui.confirm.assert_called_once()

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

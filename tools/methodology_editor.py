"""Edit Markdown locally. Keep original slots even when adjacent blocks are removed."""
from collections import Counter
from copy import deepcopy
from difflib import SequenceMatcher, unified_diff
from itertools import zip_longest
import re

TITLE = "Project OS · Metodología local"
HEADING = re.compile(r"^ {0,3}##[ \t]+\S")
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
ITEM = re.compile(r"^ {0,3}(?:[-+*]|\d+[.)])[ \t]+")


def split(text):
    """Track list indentation for parsing while preserving the exact input bytes."""
    sections = [["", []]]
    fence = None
    indents = [0]
    previous_blank = False
    for line in text.splitlines(keepends=True):
        section = sections[-1]
        blocks = section[1]
        if fence:
            blocks[-1] += line
            if fence.fullmatch(line.expandtabs(4).rstrip("\r\n")):
                fence = None
            previous_blank = False
            continue

        body = line.expandtabs(4)
        if body.strip():
            while not body.startswith(" " * indents[-1]):
                indents.pop()
        nested = len(indents) > 1
        body = body[indents[-1]:]
        item = ITEM.match(body)
        marker = item
        while marker:
            indents.append(indents[-1] + marker.end())
            body = body[marker.end():]
            marker = ITEM.match(body)
        if not nested and not item and HEADING.match(body):
            sections.append([line, []])
        elif not line.strip() and not blocks:
            section[0] += line
        else:
            opening = FENCE.match(body)
            if opening:
                marker = opening[1]
                fence = re.compile(" " * indents[-1] + r" {0,3}" + marker[0] + "{%d,}" % len(marker) + r"[ \t]*")
            if not blocks or (not nested and (item or opening)) or (previous_blank and not line[0].isspace()):
                blocks.append(line)
            else:
                blocks[-1] += line
        previous_blank = not line.strip()
    if fence:
        raise ValueError("Cierra el bloque de código antes de guardar.")
    return sections


def pairs(before, after, key=str):
    matcher = SequenceMatcher(None, list(map(key, before)), list(map(key, after)))
    for tag, i, j, k, end in matcher.get_opcodes():
        # Without a unique counterpart, restoring any original must keep all new text.
        if tag == "replace" and (j - i > 1 or end - k > 1):
            yield from ((value, None) for value in before[i:j])
            yield from ((None, value) for value in after[k:end])
        else:
            yield from zip_longest(before[i:j], after[k:end])


def slot_keys(values, previous, column, key):
    """Map each side to its own history. A deletion and an addition have distinct slots."""
    visible = [(i, pair[column]) for i, pair in enumerate(previous) if pair[column] is not None]
    keys = [key(value) for value in values]
    matcher = SequenceMatcher(None, [text for _, text in visible], keys)
    slots = [(None, text) for text in keys]
    for old, new, length in matcher.get_matching_blocks():
        for offset in range(length):
            slots[new + offset] = (visible[old + offset][0], None)
    return slots


def align_converged(before, after, key, left, right, previous):
    """If just one side changed to the other's exact text, reuse its unambiguous slot."""
    old = [key(value) for value in before]
    new = [key(value) for value in after]
    old_counts = Counter(old)
    new_counts = Counter(new)
    positions = {text: i for i, text in enumerate(new) if new_counts[text] == 1}
    known_left, known_right = set(left), set(right)
    for i, text in enumerate(old):
        if old_counts[text] != 1 or text not in positions:
            continue
        j = positions[text]
        # A shared heading cannot turn a separate addition or deletion into a rename.
        if before[i] != after[j]:
            slot = left[i][0] if left[i][0] is not None else right[j][0]
            if slot is None or None in previous[slot]:
                continue
        if left[i][0] is None and right[j] not in known_left:
            left[i] = right[j]
        elif right[j][0] is None and left[i] not in known_right:
            right[j] = left[i]


def body_text(parts):
    """Use the same separators as the saved Markdown, including a missing final newline."""
    if not parts:
        return ""
    return "".join(part if part.endswith(("\r", "\n")) else part + "\n" for part in parts[:-1]) + parts[-1]


def visible_blocks(items, column):
    return [pair[column] for pair in items if pair[column] is not None]


def keep_boundaries(items, parsed):
    """Keep independent menu entries when the same body parses as fewer blocks."""
    visible = visible_blocks(items, 1)
    if len(visible) > len(parsed) and body_text(visible) == "".join(parsed):
        return visible
    return parsed


def renamed_sections(previous):
    """Recover instruction history only when both bodies identify one earlier section."""
    matches = {}
    for (old, new), items in previous:
        if old is None or new is None:
            continue
        bodies = tuple(body_text(visible_blocks(items, column)) for column in (0, 1))
        matches[bodies] = items if bodies not in matches else None
    return matches


def reconcile(before, after, previous, key=str):
    if previous is None:
        for left, right in pairs(before, after, key):
            yield left, right, None
        return

    left = slot_keys(before, previous, 0, key)
    right = slot_keys(after, previous, 1, key)
    align_converged(before, after, key, left, right, previous)
    for tag, i, j, k, end in SequenceMatcher(None, left, right).get_opcodes():
        if tag == "equal":
            for index in range(i, j):
                slot, _ = left[index]
                yield before[index], after[k + index - i], slot
        else:
            # Never infer a replacement from position when merging two editions.
            for value in before[i:j]:
                yield value, None, None
            for index in range(k, end):
                yield None, after[index], right[index][0]


def compare(original, edited, previous=()):
    headings = [pair for pair, _ in previous] if previous and original != edited else None
    renamed = renamed_sections(previous) if headings else {}
    result = []
    for left, right, slot in reconcile(split(original), split(edited), headings, lambda section: section[0]):
        a, before = left or (None, [])
        b, after = right or (None, [])
        prior = () if headings else None
        if slot is not None:
            prior = previous[slot][1]
        elif renamed and left and right:
            prior = renamed.get(("".join(before), "".join(after))) or ()
        if prior:
            after = keep_boundaries(prior, after)
        items = [[old, new] for old, new, _ in reconcile(before, after, prior)]
        result.append([[a, b], items])
    return result


def status(old, new):
    if old is None:
        return "Agregada"
    if new is None:
        return "Eliminada"
    return "Original" if old == new else "Modificada"


def caption(text):
    return " ".join(text.split())[:78] or "Introducción"


def section_label(section):
    (old, new), blocks = section
    state = status(old, new)
    if state == "Original" and any(a != b for a, b in blocks):
        state = "Modificada"
    return state + " · " + caption((new or old or "").lstrip("# "))


def change_block(ui, blocks, index):
    if index == "add":
        value = ui.markdown("Agregar instrucción", "")
        if value is None:
            return
    else:
        old, new = blocks[index]
        actions = []
        if new is not None:
            actions.append(("edit", "Editar instrucción"))
            actions.append(("delete", "Descartar adición" if old is None else "Eliminar instrucción"))
        if old is not None and old != new:
            actions.append(("restore", "Restaurar instrucción oficial"))
            if new is not None:
                actions.append(("restore_keep", "Restaurar y conservar mi texto como adición"))
        choice = ui.menu("Instrucción · " + status(old, new), actions + [("back", "Volver")],
                         descriptions=(new or old).splitlines(), review_scope=True)
        if choice == "delete":
            if old is None:
                blocks.pop(index)
            else:
                blocks[index][1] = None
            return
        if choice in ("restore", "restore_keep"):
            if choice == "restore_keep":
                blocks.insert(index + 1, [None, new])
            blocks[index][1] = old
            return
        if choice != "edit":
            return
        value = ui.markdown("Editar instrucción", new)
        if value is None or value == new:
            return
    if index == "add":
        index = len(blocks)
        suffix = "\n\n"
    else:
        suffix = new[len(new.rstrip("\n")):] or "\n"
    content = split(value.rstrip("\n") + suffix)
    if not value.strip() or len(content) != 1:
        raise ValueError("Escribe instrucciones sin encabezado de sección.")
    prefix, instructions = content[0]
    instructions[0] = prefix + instructions[0]
    blocks[index:index + 1] = update_blocks(blocks[index:index + 1], instructions)


def update_blocks(items, edited):
    """Align edits with visible text. Deleted originals have no line in the editor."""
    visible = visible_blocks(items, 1)
    remaining = iter(items)
    for before, after in pairs(visible, edited):
        if before is None:
            yield [None, after]
            continue
        for original, current in remaining:
            if current is None:
                yield [original, None]
                continue
            if original is not None or after is not None:
                yield [original, after]
            break
    yield from remaining


def edit_section(ui, store, sections, index):
    adding = index == "add"
    text = "## " if adding else store.render([sections[index]])
    value = ui.markdown("Agregar sección" if adding else "Editar sección", text)
    if value is None or not adding and value == text:
        return
    content = split(value)
    intro = not adding and index == 0
    if not value.strip() or (intro and len(content) != 1) or (
            not intro and (len(content) != 2 or content[0] != ["", []])):
        raise ValueError("Escribe una sola sección con título ## y su contenido.")
    heading, blocks = content[-1]
    if not blocks:
        raise ValueError("Agrega al menos una instrucción.")
    if adding:
        sections.append([[None, heading], [[None, b] for b in blocks]])
    else:
        (old, _), items = sections[index]
        blocks = keep_boundaries(items, blocks)
        sections[index] = [[old, heading], list(update_blocks(items, blocks))]


def section_step(ui, store, sections, index):
    section = sections[index]
    (old, new), blocks = section
    options = []
    if new is not None:
        options.extend((i, status(a, b) + " · " + caption(b or a)) for i, (a, b) in enumerate(blocks))
        options.extend([("add", "Agregar instrucción"), ("edit", "Editar sección completa")])
        if index:
            options.append(("delete", "Descartar sección propia" if old is None else "Eliminar sección"))
    if old is not None and (old != new or any(a != b for a, b in blocks)):
        options.append(("restore", "Restaurar sección oficial"))
    choice = ui.menu(section_label(section), options + [("back", "Volver")])
    if choice in (None, "back"):
        return
    if choice == "delete":
        if old is None:
            sections.pop(index)
        else:
            section[0][1] = None
        return
    if choice == "restore":
        sections[index] = [[old, old], [[a, a] for a, _ in blocks if a is not None]]
        return
    if choice == "edit":
        edit_section(ui, store, sections, index)
    else:
        change_block(ui, blocks, choice)
    return True


def validate_draft(store, text):
    store.validate(text)
    split(text)


def edit_draft(ui, store, sections, choice):
    """Commit one valid menu action at a time, including document-wide validation."""
    while True:
        proposed = deepcopy(sections)
        try:
            if choice == "add":
                edit_section(ui, store, proposed, choice)
                again = False
            else:
                again = section_step(ui, store, proposed, choice)
            if proposed == sections and not again:
                return sections
            validate_draft(store, store.render(proposed))
        except ValueError as exc:
            ui.show(TITLE, [str(exc), "Se conserva el borrador anterior."])
            if choice == "add":
                return sections
            continue
        if not again:
            return proposed
        sections = proposed


def diff(before, after, label):
    return list(unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                             fromfile=label, tofile="Propuesta local", lineterm=""))


def preview(ui, before, after, label):
    lines = [line.rstrip("\r\n").replace("\t", "⟦TAB⟧") for line in diff(before, after, label)]
    ui.show(TITLE, lines or ["Sin diferencias."])


def resolve(ui, store, record, original):
    saved = store.render(record["sections"])
    while True:
        choice = ui.menu("Cambió el original instalado", [
            ("diff", "Comparar copia guardada y nueva versión oficial"),
            ("merge", "Resolver en Markdown a partir de mi copia"),
            ("reset", "Preparar la versión oficial"), ("back", "Cancelar")],
            descriptions=["La lectura personalizada se detiene hasta resolver el cambio.",
                          "Revisa las diferencias antes de guardar. La copia anterior se conserva."])
        if choice == "diff":
            preview(ui, original, saved, "Nuevo original")
        elif choice == "merge":
            return ui.markdown("Resolver diferencias", saved)
        elif choice == "reset":
            return original
        else:
            return None


def edit(ui, store, verified):
    revision, original = verified()
    token = store.current()
    latest = store.edition(token)
    record = latest if latest and latest["sections"] is not None else None
    saved = store.render(record["sections"]) if record else original
    conflict = record and store.render(record["sections"], 0) != original
    if conflict:
        value = resolve(ui, store, record, original)
        if value is None:
            return
        # None stages the verified original without parsing it, even for preview and save.
        sections = None
        if value != original:
            store.validate(value)
            sections = compare(original, value, record["sections"])
    else:
        sections = record["sections"] if record else compare(original, original)
    while True:
        text = original if sections is None else store.render(sections)
        dirty = conflict or text != saved
        options = []
        if sections is not None:
            options.extend((i, section_label(section)) for i, section in enumerate(sections))
            options.append(("add", "Agregar sección"))
        options.extend([("current", "Comparar con la versión guardada"),
                        ("official", "Comparar con el original instalado")])
        if sections is not None:
            options.append(("reset", "Restaurar todo"))
        if latest:
            options.append(("previous", "Recuperar la versión anterior"))
        if dirty:
            options.append(("save", "Revisar y guardar"))
        choice = ui.menu(TITLE, options + [("back", "Salir")], descriptions=[
            "Base " + revision[:12] + (" · Cambios sin guardar" if dirty else " · Sin cambios pendientes"),
            "Solo para esta instalación. El contenido puede enviarse a tus agentes. No incluyas secretos."])
        if choice in (None, "back"):
            if not dirty or ui.confirm("Salir y descartar cambios"):
                return
        elif choice in ("current", "official"):
            preview(ui, saved if choice == "current" else original, text,
                    "Guardada" if choice == "current" else "Original")
        elif choice == "previous":
            prior = store.edition(latest["parent"])
            previous = prior["sections"] if prior else None
            value = store.render(previous) if previous is not None else original
            preview(ui, text, value, "Borrador")
            if ui.confirm("Usar la versión anterior como borrador"):
                if value == original:
                    sections = None
                elif previous is not None and store.render(previous, 0) == original:
                    sections = previous
                else:
                    sections = compare(original, value, previous or ())
        elif choice == "reset":
            if ui.confirm("Restaurar todas las secciones", ["Se descartarán también las adiciones locales."]):
                sections = None
        elif choice == "save":
            if sections is not None:
                try:
                    validate_draft(store, text)
                except ValueError as exc:
                    ui.show(TITLE, [str(exc), "Revisa el borrador antes de guardar."])
                    continue
            preview(ui, saved, text, "Guardada")
            if conflict:
                preview(ui, original, text, "Original")
            if ui.confirm("Guardar en esta instalación", ["El cambio afecta a las nuevas lecturas y Jobs.",
                                                         "La edición no concede permisos operativos."]):
                store.save(sections, token, revision, original, verified)
                ui.show(TITLE, ["Metodología guardada."])
                return
        else:
            sections = edit_draft(ui, store, sections, choice)

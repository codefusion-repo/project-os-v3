"""Edit Markdown locally. Keep original slots even when adjacent blocks are removed."""
from copy import deepcopy
from difflib import SequenceMatcher, unified_diff
from itertools import zip_longest
import re

TITLE = "Project OS · Metodología local"
HEADING = re.compile(r"^ {0,3}##[ \t]+\S")
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
ITEM = re.compile(r"^(?:[-+*]|\d+[.)])[ \t]+")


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
        if item:
            indents.append(indents[-1] + item.end())
            body = body[item.end():]
        if not nested and not item and HEADING.match(body):
            sections.append([line, []])
        elif not line.strip() and not blocks:
            section[0] += line
        else:
            opening = FENCE.match(body)
            if opening:
                marker = opening[1]
                fence = re.compile(" " * indents[-1] + r" {0,3}" + marker[0] + "{%d,}" % len(marker) + r"[ \t]*")
            if not blocks or (not nested and item) or (previous_blank and not line[0].isspace()):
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


def section_key(heading, blocks):
    return (heading, "".join(blocks)) if heading is not None else None


def compare(original, edited, previous=()):
    # A merge in a different section must not reconstruct known slots from visible text.
    known = {}
    for headings, items in previous:
        key = tuple(section_key(h, (pair[i] for pair in items if pair[i] is not None))
                    for i, h in enumerate(headings))
        known[key] = items if key not in known else None
    result = []
    for left, right in pairs(split(original), split(edited), lambda s: s[0].strip()):
        a, before = left or (None, [])
        b, after = right or (None, [])
        items = known.get((section_key(a, before), section_key(b, after)))
        if items is None:
            items = [list(pair) for pair in pairs(before, after)]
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
        choice = ui.menu("Instrucción · " + status(old, new), actions + [("back", "Volver")],
                         descriptions=(new or old).splitlines(), review_scope=True)
        if choice == "delete":
            if old is None:
                blocks.pop(index)
            else:
                blocks[index][1] = None
            return
        if choice == "restore":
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
    visible = [text for _, text in items if text is not None]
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
            store.validate(store.render(proposed))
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
    lines = [line.rstrip("\r\n") for line in diff(before, after, label)]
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
        store.validate(value)
        sections = compare(original, value, record["sections"])
    else:
        sections = record["sections"] if record else compare(original, original)
    while True:
        text = store.render(sections)
        dirty = conflict or text != saved
        options = [(i, section_label(section)) for i, section in enumerate(sections)]
        options.extend([("add", "Agregar sección"), ("current", "Comparar con la versión guardada"),
                        ("official", "Comparar con el original instalado"), ("reset", "Restaurar todo")])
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
                if previous is not None and store.render(previous, 0) == original:
                    sections = previous
                else:
                    sections = compare(original, value, previous or ())
        elif choice == "reset":
            if ui.confirm("Restaurar todas las secciones", ["Se descartarán también las adiciones locales."]):
                sections = compare(original, original)
        elif choice == "save":
            store.validate(text)
            split(text)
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

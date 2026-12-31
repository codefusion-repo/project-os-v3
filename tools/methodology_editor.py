"""Edit local Markdown while keeping persistent identities separate from the text."""
from collections import defaultdict
from copy import deepcopy
from difflib import SequenceMatcher, unified_diff
from hashlib import sha256
from uuid import NAMESPACE_OID, uuid4, uuid5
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


class Entry(list):
    """A pair of texts with immutable identity and a separate official position."""

    def __init__(self, original, local, uid=None, rank=None):
        super().__init__((original, local))
        self.uid = uid or uuid4().hex
        self.rank = rank

    def edited(self, text):
        return Entry(self[0], text, self.uid, self.rank)


def by_id(base, local):
    """Join two ordered sequences by UUID. Keep a deleted entry at its old anchor."""
    originals = {uid: (value, i) for i, (uid, value) in enumerate(base)}
    visible = dict(local)
    if len(originals) != len(base) or len(visible) != len(local):
        raise ValueError("Hay identidades repetidas. Revisa las instrucciones antes de guardar.")
    deleted = defaultdict(list)
    anchor = None
    for uid, value in base:
        if uid in visible:
            anchor = uid
        else:
            deleted[anchor].append(Entry(value, None, uid, originals[uid][1]))
    yield from deleted[None]
    for uid, value in local:
        old, rank = originals.get(uid, (None, None))
        yield Entry(old, value, uid, rank)
        yield from deleted[uid]


def ordered(entries, column):
    active = [entry for entry in entries if entry[column] is not None]
    if column == 0:
        active.sort(key=lambda e: e.rank)
    return [(e.uid, e[column]) for e in active]


def project_columns(entries):
    """Old readers consume two columns in order. Represent moves as two halves of one ID."""
    ranks = [e.rank for e in entries if e[0] is not None]
    if ranks == sorted(ranks):
        return entries
    return ([Entry(value, None, uid) for uid, value in ordered(entries, 0)] +
            [Entry(None, value, uid) for uid, value in ordered(entries, 1)])


def encode(sections):
    blocks = {heading.uid: items for heading, items in sections}
    rows, ids = [], []
    for heading in project_columns([h for h, _ in sections]):
        items = project_columns(blocks[heading.uid])
        if heading[0] is None:
            items = [Entry(None, b[1], b.uid) for b in items if b[1] is not None]
        elif heading[1] is None:
            items = [Entry(b[0], None, b.uid) for b in items if b[0] is not None]
        rows.append([heading, items])
        ids.append([heading.uid, [b.uid for b in items]])
    return rows, ids


def decode(rows, ids):
    columns = [[], []]
    children = defaultdict(lambda: [[], []])
    for (heading, blocks), (uid, keys) in zip(rows, ids, strict=True):
        for side in (0, 1):
            if heading[side] is None:
                continue
            columns[side].append((uid, heading[side]))
            children[uid][side].extend((key, b[side]) for key, b in zip(keys, blocks, strict=True)
                                       if b[side] is not None)
    return [[h, list(by_id(*children[h.uid]))] for h in by_id(*columns)]


def catalog_ids(text, catalog):
    if catalog is None:
        return None
    if not isinstance(catalog, dict) or catalog.get("sha256") != sha256(text.encode()).hexdigest():
        raise ValueError("El catálogo de identidades no corresponde al Markdown oficial.")
    sections = split(text)
    ids = catalog.get("sections")
    if not isinstance(ids, list) or len(ids) != len(sections):
        raise ValueError("Catálogo de secciones incompleto.")
    seen = set()
    for (_, items), row in zip(sections, ids):
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError("Catálogo de secciones inválido.")
        uid, keys = row
        if not isinstance(keys, list) or len(keys) != len(items):
            raise ValueError("Catálogo de instrucciones incompleto.")
        for key in [uid, *keys]:
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key) or key in seen:
                raise ValueError("Identidad oficial inválida o repetida.")
            seen.add(key)
    return ids


def migrate(rows, ids=None, token=None):
    """Assign IDs once to a legacy edition, without changing the immutable source."""
    def initial_id(path):
        return uuid5(NAMESPACE_OID, token + path).hex if token else uuid4().hex

    if ids and len(ids) != sum(heading[0] is not None for heading, _ in rows):
        raise ValueError("La edición anterior tiene otra estructura de secciones.")
    official = iter(ids or ())
    result = []
    for index, (heading, items) in enumerate(rows):
        uid, keys = next(official) if ids and heading[0] is not None else (None, [])
        official_keys = iter(keys)
        path = f"/{index}"
        section = Entry(*heading, uid or initial_id(path), index)
        children = []
        if ids and heading[0] is not None and len(keys) != sum(pair[0] is not None for pair in items):
            raise ValueError("La edición anterior requiere revisar las instrucciones de esta sección.")
        for j, pair in enumerate(items):
            key = next(official_keys) if keys and pair[0] is not None else initial_id(f"{path}/{j}")
            children.append(Entry(*pair, key, j))
        result.append([section, children])
    return result


def body_text(parts):
    if not parts:
        return ""
    return "".join(part if part.endswith(("\r", "\n")) else part + "\n" for part in parts[:-1]) + parts[-1]


def keep_boundaries(items, parsed):
    """A paragraph may contain several independently saved menu entries."""
    visible = [b[1] for b in items if b[1] is not None]
    if not visible or not parsed:
        return parsed
    if body_text(visible) == "".join(parsed):
        return visible
    # Recover intact fragments even if the surrounding paragraphs changed or moved.
    starts = defaultdict(list)
    for index, part in enumerate(visible):
        starts[part.splitlines()[0]].append(index)
    result = []
    for part in parsed:
        candidates = starts[part.splitlines()[0]]
        fragments = intact_run(visible, candidates[0], part) if len(candidates) == 1 else None
        result.extend(fragments or [part])
    return result


def intact_run(visible, begin, part):
    offset = 0
    for end in range(begin, len(visible)):
        piece = visible[end]
        if part.startswith(piece, offset) and offset + len(piece) == len(part):
            return visible[begin:end + 1]
        if not piece.endswith(("\n", "\r")):
            piece += "\n"
        if not part.startswith(piece, offset):
            return None
        offset += len(piece)
    return None


def assign(values, sources):
    """Map the raw Markdown input to IDs. Reserve exact matches before weaker evidence."""
    keys = [None] * len(values)
    used = set()
    for candidates, key in sources:
        available = defaultdict(list)
        for uid, value in candidates:
            if uid not in used:
                available[key(value)].append(uid)
        pending = defaultdict(list)
        for index, value in enumerate(values):
            if keys[index] is None:
                pending[key(value)].append(index)
        for text, positions in pending.items():
            choices = available.get(text, ())
            if len(choices) == len(positions):
                for index, uid in zip(positions, choices):
                    keys[index] = uid
                    used.add(uid)
    return keys


def match_blocks(items, parsed, base, *, edit=False):
    local = ordered(items, 1)
    keys = assign(parsed, [(pool, key) for key in (str, lambda text: text.rstrip("\r\n"))
                           for pool in (local, base)])
    if edit:
        # A single replacement between anchors is an edit. Never guess across a group.
        matcher = SequenceMatcher(None, [text for _, text in local], parsed, autojunk=False)
        for tag, i, j, k, end in matcher.get_opcodes():
            if tag == "replace" and j - i == end - k == 1 and keys[k] is None and local[i][0] not in keys:
                keys[k] = local[i][0]
    return [(key or uuid4().hex, text) for key, text in zip(keys, parsed)]


def section_values(sections, side):
    result = []
    for heading, blocks in sections:
        if heading[side] is not None:
            result.append((heading.uid, (heading[side], body_text([v for _, v in ordered(blocks, side)]))))
    return result


def section_keys(parsed, local, base):
    values = [(title, "".join(blocks)) for title, blocks in parsed]
    # A repeated heading must not override a full section match on either side.
    return assign(values, [(pool, key) for key in (tuple, lambda s: s[0], lambda s: s[1])
                           for pool in (local, base)])


def official_sections(parsed, ids, previous):
    if ids:
        return ids
    # Legacy installations predate the versioned catalog. Only inherit proven matches.
    old = {h.uid: items for h, items in previous}
    paired = [s for s in previous if None not in s[0]]
    keys = section_keys(parsed, section_values(previous, 0), section_values(paired, 1))
    result = []
    for key, (_, blocks) in zip(keys, parsed):
        items = old.get(key, [])
        known = ordered(items, 0)
        local = ordered([item for item in items if item[0] is not None], 1)
        children = assign(blocks, [(known, str), (local, str)])
        result.append((key or uuid4().hex, [uid or uuid4().hex for uid in children]))
    return result


def compare(original, edited, previous=(), ids=None):
    if previous and not isinstance(previous[0][0], Entry):
        previous = migrate(previous)
    source = split(original)
    layout = official_sections(source, ids, previous)
    base = migrate([[[h, h], [[b, b] for b in blocks]] for h, blocks in source], layout)
    if original == edited:
        return base
    proposed = split(edited)
    old = {h.uid: items for h, items in previous}
    official = {h.uid: items for h, items in base}
    local_values = section_values(previous, 1)
    base_values = section_values(base, 0)
    hidden = {h.uid for h, _ in previous if h[1] is None}
    # A title alone cannot claim a previously deleted section.
    available = [(uid, value) for uid, value in base_values if uid not in hidden]
    keys = section_keys(proposed, local_values, available)
    local = [(uid or uuid4().hex, title) for uid, (title, _) in zip(keys, proposed)]
    content = {uid: blocks for (uid, _), (_, blocks) in zip(local, proposed)}
    result = []
    for h in by_id(ordered([heading for heading, _ in base], 0), local):
        prior = old.get(h.uid, [])
        before = ordered(official.get(h.uid, []), 0)
        after = keep_boundaries(prior, content.get(h.uid, []))
        current = match_blocks(prior, after, before)
        result.append([h, list(by_id(before, current))])
    return result


def status(old, new):
    if old is None:
        return "Agregada"
    if new is None:
        return "Eliminada"
    return "Original" if old == new else "Modificada"


def caption(text):
    return " ".join(text.split())[:78] or "Introducción"


def changed(section):
    (old, new), blocks = section
    ranks = [item.rank for item in blocks if item[0] is not None and hasattr(item, "rank")]
    return old != new or any(a != b for a, b in blocks) or ranks != sorted(ranks)


def section_label(section):
    (old, new), blocks = section
    state = status(old, new)
    if state == "Original" and changed(section):
        state = "Modificada"
    return state + " · " + caption((new or old or "").lstrip("# "))


def moves(entries, index, start=0):
    """Move the selected object itself, including when its visible text is repeated."""
    choices = []
    if index > start:
        choices.append(("up", "Subir"))
    if index + 1 < len(entries):
        choices.append(("down", "Bajar"))
    return choices


def move(entries, index, direction):
    target = index + (1 if direction == "down" else -1)
    entries[index], entries[target] = entries[target], entries[index]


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
        if new is not None:
            actions.extend(moves(blocks, index))
        choice = ui.menu("Instrucción · " + status(old, new), actions + [("back", "Volver")],
                         descriptions=(new or old).splitlines(), review_scope=True)
        if choice in ("up", "down"):
            move(blocks, index, choice)
            return
        if choice == "delete":
            if old is None:
                blocks.pop(index)
            else:
                blocks[index][1] = None
            return
        if choice in ("restore", "restore_keep"):
            if choice == "restore_keep":
                blocks.insert(index + 1, Entry(None, new))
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
    if index < len(blocks) and len(instructions) == 1:
        blocks[index] = blocks[index].edited(instructions[0])
    else:
        blocks[index:index + 1] = update_blocks(blocks[index:index + 1], instructions)


def update_blocks(items, edited):
    base = ordered(items, 0)
    current = match_blocks(items, edited, base, edit=True)
    # Editing a single rule may split it after a move. Its rank belongs to the whole section.
    ranks = {item.uid: item.rank for item in items}
    result = list(by_id(base, current))
    for item in result:
        item.rank = ranks.get(item.uid)
    return result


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
        sections.append([Entry(None, heading), [Entry(None, b) for b in blocks]])
    else:
        title, items = sections[index]
        blocks = keep_boundaries(items, blocks)
        sections[index] = [title.edited(heading), update_blocks(items, blocks)]


def section_step(ui, store, sections, index):
    section = sections[index]
    (old, new), blocks = section
    options = []
    if new is not None:
        options.extend((i, status(a, b) + " · " + caption(b or a)) for i, (a, b) in enumerate(blocks))
        options.extend([("add", "Agregar instrucción"), ("edit", "Editar sección completa")])
        if index:
            options.append(("delete", "Descartar sección propia" if old is None else "Eliminar sección"))
    if old is not None and changed(section):
        options.append(("restore", "Restaurar sección oficial"))
    if index and new is not None:
        options.extend(moves(sections, index, start=1))
    choice = ui.menu(section_label(section), options + [("back", "Volver")])
    if choice in (None, "back"):
        return
    if choice in ("up", "down"):
        move(sections, index, choice)
        return
    if choice == "delete":
        if old is None:
            sections.pop(index)
        else:
            section[0][1] = None
        return
    if choice == "restore":
        originals = [Entry(text, text, uid, rank) for rank, (uid, text) in enumerate(ordered(blocks, 0))]
        sections[index] = [section[0].edited(old), originals]
        return
    if choice == "edit":
        edit_section(ui, store, sections, index)
    else:
        change_block(ui, blocks, choice)
    return True


def validate_draft(store, text):
    store.validate(text)
    split(text)


def visible_ids(sections):
    """Swapping two identical items changes their order without a Markdown diff."""
    return [(h.uid, [b.uid for b in items if b[1] is not None])
            for h, items in sections if h[1] is not None]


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
            if not again and proposed == sections and visible_ids(proposed) == visible_ids(sections):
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


def load_edition(record, token, original, ids, store):
    rows = record["sections"]
    if "ids" in record:
        return decode(rows, record["ids"])
    # Legacy rows already preserve both columns. Never rewrite a pinned edition.
    if not ids or store.render(rows, 0) == original:
        return migrate(rows, ids, token)
    # A pre-catalog edition can meet a newer catalog on its very first edit.
    # Link exact official history to the new IDs, keeping unrelated private IDs.
    current = compare(original, original, ids=ids)
    legacy = migrate(rows, token=token)
    former = [(h[0], [v for _, v in ordered(items, 0)]) for h, items in legacy if h[0] is not None]
    return migrate(rows, official_sections(former, None, current), token)


def edit(ui, store, verified, catalog=None):
    revision, original = verified()
    token = store.current()
    latest = store.edition(token)
    record = latest if latest and latest["sections"] is not None else None
    saved = store.render(record["sections"]) if record else original
    conflict = record and store.render(record["sections"], 0) != original

    def identities():
        return catalog_ids(original, catalog(revision)) if catalog else None

    if conflict:
        value = resolve(ui, store, record, original)
        if value is None:
            return
        # None stages the verified original without parsing it, even for preview and save.
        sections = None
        if value != original:
            store.validate(value)
            ids = identities()
            previous = load_edition(record, token, original, ids, store)
            sections = compare(original, value, previous, ids)
    else:
        ids = identities()
        if record:
            try:
                sections = load_edition(record, token, original, ids, store)
            except ValueError as exc:
                if "ids" in record:
                    raise
                if not ui.confirm("Preparar la versión oficial", [str(exc), "La copia se conserva en el historial."]):
                    return
                sections = None
        else:
            sections = compare(original, original, ids=ids)
    saved_ids = visible_ids(sections or [])
    while True:
        text = original if sections is None else store.render(sections)
        identity_change = text == saved != original and visible_ids(sections or []) != saved_ids
        dirty = conflict or text != saved or identity_change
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
                else:
                    ids = identities()
                    restored = load_edition(prior, latest["parent"], original, ids, store)
                    sections = (restored if store.render(previous, 0) == original
                                else compare(original, value, restored, ids))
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
            if identity_change:
                ui.show(TITLE, ["Cambió la identidad o el orden de elementos con el mismo texto."])
            else:
                preview(ui, saved, text, "Guardada")
            if conflict:
                preview(ui, original, text, "Original")
            if ui.confirm("Guardar en esta instalación", ["El cambio afecta a las nuevas lecturas y Jobs.",
                                                         "La edición no concede permisos operativos."]):
                rows, keys = encode(sections) if sections is not None else (None, None)
                store.save(rows, token, revision, original, verified, ids=keys)
                ui.show(TITLE, ["Metodología guardada."])
                return
        else:
            sections = edit_draft(ui, store, sections, choice)

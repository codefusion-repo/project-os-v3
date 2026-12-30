"""Manage optional documentation. The verified tool loader supplies GUIDES."""
import ctypes
import hashlib
import http.client
import json
import os
import re
import shutil
import tempfile
from collections import Counter
from pathlib import Path


RECEIPT = ".luchtar.json"
ERRORS = (OSError, ValueError, http.client.HTTPException, KeyError, TypeError, RecursionError)
NOTES = {
    "ADB": "Las guías de Android no instalan Android CLI ni autorizan dispositivos.",
    "AWS CLI v2": "Actualiza las guías nativas desde AWS Agent Toolkit.",
    "Codex": "Consulta las guías nativas en /skills. Se conservan las instalaciones de Codex.",
    "Google Drive": "Las guías de Workspace no conectan cuentas ni instalan la herramienta gws.",
    "Google Play": "Facturación y Engage. Para publicar usa la integración de Google Play de Luchtar.",
    "OCI CLI": "Algunos servicios requieren OCI API MCP u otras herramientas de Oracle.",
    "Sentry": "Las guías con asistentes o scripts se gestionan en el complemento oficial de Sentry.",
}


def fingerprint(files):
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def download(guide, tools):
    files = {}
    conn = http.client.HTTPSConnection("raw.githubusercontent.com", timeout=15)
    try:
        for name in ["SKILL.md", *guide.references.split()]:
            if not re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.md", name):
                raise ValueError("Invalid document name")
            conn.request("GET", f"/{guide.repo}/{guide.revision}/{guide.folder}/{name}")
            with conn.getresponse() as response:
                if response.status != 200:
                    raise ValueError("Document unavailable")
                data = response.read(tools.MAX_SKILL_BYTES + 1)
            if not 0 < len(data) <= tools.MAX_SKILL_BYTES or not data.decode("utf-8").strip():
                raise ValueError("Invalid document")
            files[name] = data
    finally:
        conn.close()
    if fingerprint(files) != guide.digest:
        raise ValueError("Unexpected document revision")
    tools.validate_skill_header(guide.name, files["SKILL.md"])
    return files


def installed(guide, tools, *, verify=True):
    """Missing, external or managed. Never take ownership of a user's existing guide."""
    folder = guide.target
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "skills"
    if any(os.path.lexists(root / guide.name) for root in (codex, codex / ".system")):
        return "external"
    if not os.path.lexists(folder):
        return None
    if not tools.owned_directory(folder):
        raise ValueError("Unsafe folder")
    raw = tools.private_provider_bytes(folder / RECEIPT)
    if raw is None:
        return "external"
    record = json.loads(raw)
    if (not isinstance(record, dict) or record.get("source") != f"{guide.repo}/{guide.folder}"
            or not isinstance(record.get("revision"), str) or not re.fullmatch("[0-9a-f]{40}", record["revision"])):
        raise ValueError("Unknown source")
    if not verify:
        return record["revision"]
    files = {}
    for path in folder.rglob("*"):
        if path == folder / RECEIPT:
            continue
        if path.is_symlink():
            raise ValueError("Unexpected link")
        if path.is_dir():
            if not tools.owned_directory(path) or not any(path.iterdir()):
                raise ValueError("Unexpected folder")
            continue
        if path.suffix != ".md" or len(files) >= 64:
            raise ValueError("Unexpected file")
        files[path.relative_to(folder).as_posix()] = tools.skill_bytes(path)
    if (not files.get("SKILL.md") or fingerprint(files) != record.get("digest")
            or record["revision"] == guide.revision and record["digest"] != guide.digest):
        raise ValueError("User edits")
    return record["revision"]


def publish(stage, target, *, update):
    # Linux/WSL: readers see either complete version. Never replace an unexpected first install.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError("Atomic rename unavailable")
    at_fdcwd, no_replace, exchange = -100, 1, 2
    if rename(at_fdcwd, os.fsencode(stage), at_fdcwd, os.fsencode(target), exchange if update else no_replace):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def install(guide, previous, tools):
    root = guide.target.parent
    if not tools.owned_directory(root, create=True):
        raise ValueError("Unsafe directory")
    with tools.private_lock(root.parent / ".luchtar-skills.lock"):
        if previous == "external" or installed(guide, tools) != previous:
            raise ValueError("Installation changed")
        if previous == guide.revision:
            return
        files = download(guide, tools)
        # Stage outside discovery, on the same filesystem. After exchange the old version is here.
        with tempfile.TemporaryDirectory(dir=root.parent) as folder:
            stage = Path(folder)
            for name, data in files.items():
                path = stage / name
                if not tools.owned_directory(path.parent, create=True):
                    raise ValueError("Unsafe staging directory")
                path.touch(mode=0o600, exist_ok=False)
                path.write_bytes(data)
            receipt = {"source": f"{guide.repo}/{guide.folder}", "revision": guide.revision, "digest": guide.digest}
            with (stage / RECEIPT).open("x") as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(receipt, stream)
            if installed(guide, tools) != previous:
                raise ValueError("Installation changed")
            publish(stage, guide.target, update=previous is not None)


def native_guides(provider, tools, notes):
    if provider == "Google Drive" and not shutil.which("gws"):
        notes.append("Falta el comando gws para ejecutar los ejemplos. La conexión de Drive es independiente.")
    if provider != "AWS CLI v2":
        return set()
    code, output = tools.probe(["aws", "agent-toolkit", "list-installed-skills", "--agent", "codex",
                                "--output", "json", "--no-cli-pager", "--no-cli-auto-prompt"], timeout=8)
    try:
        if code:
            raise ValueError()
        names = {entry["name"] for entry in json.loads(output)["skills"]}
        return {name for name in names if len(name) <= 64 and tools.SKILL_NAME.fullmatch(name)}
    except ERRORS:
        notes.append("No se pudo consultar AWS Agent Toolkit. Se respetan las carpetas existentes.")
        return set()


def external_version(name, tools):
    try:
        fields = tools.skill_document(name, header_only=True)
        version = re.search(r"""(?m)^[ \t]*version:[ \t]*["']?([0-9][\w.+-]{0,31})["']?[ \t]*\r?$""", fields)
        if version:
            return "v" + version[1]
    except ERRORS:
        pass
    return "versión sin confirmar"


def offer(provider):
    count = len(GUIDES.get(provider, ()))
    if not count:
        return "Consultar disponibilidad"
    return "1 guía" if count == 1 else f"{count} guías"


def choices(provider, tools):
    guides = GUIDES[provider]
    notes = [NOTES[provider]] if provider in NOTES else []
    native = native_guides(provider, tools, notes)
    names = Counter(g.name for group in GUIDES.values() for g in group)
    pending = {}
    for guide in guides:
        name = guide.name
        label = f"{name} — {guide.purpose} · {guide.repo} · {guide.revision[:12]}"
        requires = tools.SKILL_REQUIREMENTS.get(name)
        if requires:
            label += " · Requiere " + ", ".join(requires)
        if names[name] != 1:
            notes.append(label + " · Nombre ambiguo, no se instalará.")
            continue
        try:
            previous = installed(guide, tools, verify=False)
        except ERRORS:
            notes.append(label + " · Revisa los archivos locales. Se conservan.")
            continue
        if previous == "external" or name in native and not previous:
            notes.append(f"{label} · Externa ({external_version(name, tools)}). Actualiza desde su origen.")
        elif previous == guide.revision:
            notes.append(label + " · Versión registrada al día.")
        else:
            action = f"Actualizar desde {previous[:12]}" if previous else "Instalar"
            pending[name] = (guide, previous, label + " · " + action)
    for name in sorted(native.difference(g.name for g in guides)):
        notes.append(f"{name} · AWS Agent Toolkit · {external_version(name, tools)}")
    return notes, pending


def unavailable_requirement(tools, name, selected, failed):
    required = name
    try:
        if name not in selected:
            tools.skill_path(name)  # Never fetch a disabled guide as an implicit prerequisite.
        for required in tools.skill_order([name])[:-1]:
            if required in failed:
                return required
            tools.skill_document(required, header_only=True)
    except ERRORS:
        return required
    return None


def manage(provider, tools, ui):
    title = "Guías oficiales · " + provider
    if not GUIDES.get(provider):
        ui.show(title, ["Aún no hay guías compatibles. Puedes seguir usando la integración."])
        return
    notes, pending = choices(provider, tools)
    if not pending:
        ui.show(title, notes)
        return
    selected = ui.menu(title, [(name, row[2]) for name, row in pending.items()],
                       descriptions=notes, multiple=True)
    if not selected:
        return
    try:
        order = tools.skill_order(selected)
    except ValueError:
        ui.show(title, ["Hay un ciclo entre los requisitos. Revisa el catálogo de Luchtar."])
        return
    # Existing prerequisites stay at their current version unless explicitly selected.
    plan = [pending[name] for name in order if name in pending
            and (name in selected or pending[name][1] is None)]
    if not ui.confirm("Confirmar guías · " + provider, [
            *(label if guide.name in selected else "Requisito · " + label for guide, _, label in plan),
            "Se descargarán solo los documentos indicados. Omitir conserva tu conexión y tus guías."]):
        return

    results = []
    completed = []
    failed = set()
    for guide, previous, _ in plan:
        missing = unavailable_requirement(tools, guide.name, selected, failed)
        if missing:
            failed.add(guide.name)
            results.append(f"× {guide.name} · Requisito no disponible. Revisa {missing} antes de reintentar.")
            continue
        try:
            ui.progress("Descargando y verificando " + guide.name + "…")
            install(guide, previous, tools)
            completed.append(guide.name)
            results.append("✓ " + guide.name + (" · Actualizada" if previous else " · Instalada"))
        except ERRORS:
            failed.add(guide.name)
            results.append("× " + guide.name + " · Sin cambios. Revisa la red o los archivos y vuelve a marcarla.")
        except (KeyboardInterrupt, EOFError):
            results.append("Operación interrumpida. Vuelve al menú para comprobar el estado.")
            break
    catalog = tools.skill_catalog()
    if catalog["status"] != "available":
        results.append("Catálogo incompleto. Comprueba las guías disponibles con luchtar skills.")
    for name in completed:
        if name not in catalog["names"]:
            results.append(name + " · No figura en la selección automática. Se respetan tus preferencias.")
    ui.show(title, [*results, "Abre una sesión nueva para usar las guías disponibles."])

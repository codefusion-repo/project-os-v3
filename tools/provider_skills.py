"""Optional, reviewed documentation for integrations. No provider credentials or package scripts."""
import ctypes
import hashlib
import http.client
import json
import os
import re
import tempfile
from pathlib import Path
from typing import NamedTuple


class Guide(NamedTuple):
    repo: str
    folder: str
    revision: str
    digest: str
    references: str = ""

    @property
    def name(self):
        return self.folder.split("/")[-1]

    @property
    def target(self):
        return Path.home() / ".agents/skills" / self.name


# Pins belong to the verified release. Fetch only these text files, never an entire repository.
GUIDES = {
    "ADB": Guide("android/skills", "devtools/android-cli",
        "c3391a1fd07434c7d4e4b34838cbca26e5f569d0",
        "56518548c2a6a6c60547de72538027b6cbd539ec565cda382b479de084dfdd69"),
    "Cloudflare": Guide("cloudflare/skills", "skills/wrangler",
        "632f781b4a1f889050af7dbf70e83375135ba1ad",
        "95ccdf63622bf0515b6fd2a0c2f6ceea6cd148000bc644953a6e2f6b711f2a5c",
        "references/skill-feedback.md"),
    "Firebase": Guide("firebase/agent-skills", "skills/firebase-basics",
        "0cda37b501bfe644b95e821bbf872de4f6efe820",
        "e7a13eef1aa7c58941382725060fc0611cb7772a7d9d736028ee38655350c62f",
        "references/android_setup.md references/firebase-cli-guide.md "
        "references/firebase-service-init.md references/flutter_setup.md references/ios_setup.md "
        "references/local-env-setup.md references/refresh/android_studio.md "
        "references/refresh/antigravity.md references/refresh/claude.md "
        "references/refresh/gemini-cli.md references/refresh/other-agents.md "
        "references/setup/android_studio.md references/setup/antigravity.md "
        "references/setup/claude_code.md references/setup/cursor.md references/setup/gemini_cli.md "
        "references/setup/github_copilot.md references/setup/other_agents.md references/web_setup.md"),
    "Git y GitHub": Guide("github/gh-aw", ".github/skills/agentic-workflows",
        "a2d91a1c4b470235449a68215ce29bd7b9fa1d36",
        "e758aaa2fcfd511b25bf010476da24d17d5ac80f396b37053785d7ac4e1743cc"),
    "Google Cloud CLI": Guide("google/skills", "skills/cloud/cloud-run-basics",
        "aa26401c87c91299c5482fe141509b6f802979a5",
        "54a15e02a2cb4efc2b36666bb3950cff2dbb5bc43ec26cfa67c8ccd4c80ac3d9",
        "references/attribution.md references/cli-usage.md references/client-library-usage.md "
        "references/core-concepts.md references/iac-usage.md references/iam-security.md "
        "references/mcp-usage.md references/networking.md"),
    "Infisical": Guide("Infisical/ai-skills", "plugins/infisical-agent/skills/infisical-agent",
        "4bd1270d8a57f7433bfdc137b21686a9cccfa1a1",
        "414b73e87100f962e35239af62c8e20a4876255684856340c047d62a5aae8bf4",
        "references/agent-config.md references/deployment-examples.md "
        "references/template-functions.md"),
    "Netlify": Guide("netlify/context-and-tools", "skills/netlify-deploy",
        "ad0f24fd0e373f67a7db9d28b9dea81c6ca67aa6",
        "5d55b4c77b94058bc7b398814672d56fbe3e142e8b544e23b2a2db30ec61dc4f",
        "references/cli-commands.md references/deployment-patterns.md references/netlify-toml.md"),
    "Resend": Guide("resend/resend-skills", "skills/resend-cli",
        "cf55671722e130d74afe5166d222095007eb02c8",
        "486b6f089a206260547c593cd628b0b06c639742f0db20811317acf48eef02ad",
        "references/api-keys.md references/auth.md references/automations.md "
        "references/broadcasts.md references/contact-properties.md references/contacts.md "
        "references/domains.md references/emails.md references/error-codes.md references/inboxes.md "
        "references/logs.md references/security-checks.md references/segments.md "
        "references/suppressions.md references/templates.md references/topics.md "
        "references/webhooks.md references/workflows.md"),
    "Supabase": Guide("supabase/agent-skills", "skills/supabase",
        "c9be0e931b7930f7d02126d04774d904c381e7d7",
        "a5f461e428839907c2bf03bb5adfd5f7642ecf2105644ae00b0a90f73e55175b",
        "CHANGELOG.md assets/feedback-issue-template.md references/skill-feedback.md"),
    "Vercel": Guide("vercel-labs/agent-skills", "skills/deploy-to-vercel",
        "18e8440f8e9eebe072fe1617bf19af957e942a97",
        "b56c7c3b1dca87f4a4063752071e345dcb1d4e7c7f265c6891aefa806950f352"),
}

NATIVE = {
    "Codex": "Conserva las guías nativas de Codex. Consulta /skills en la CLI.",
    "Google Drive": "Las guías de Google Workspace requieren gwscli. Consulta gwscli skills list.",
    "Sentry": "Sentry distribuye las referencias de sus guías con su complemento oficial.",
    "OCI CLI": "Oracle distribuye varias guías y dependencias por servicio. Consulta oracle/skills.",
}

RECEIPT = ".luchtar.json"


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


def installed(guide, tools):
    """Missing, external or managed. Never take ownership of a user's existing guide."""
    folder = guide.target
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


def native_status(provider, tools):
    if provider != "AWS CLI v2":
        return NATIVE.get(provider, "Aún no hay una guía compatible para esta integración.")
    code, output = tools.probe(["aws", "agent-toolkit", "list-installed-skills", "--agent", "codex",
                                "--output", "json", "--no-cli-pager", "--no-cli-auto-prompt"], timeout=8)
    if code:
        return "Consulta las guías en AWS Agent Toolkit. No se pudo confirmar el inventario."
    entries = json.loads(output)["skills"]
    shared = set(tools.skill_catalog()["names"])
    count = len(shared.intersection(entry["name"] for entry in entries))
    status = "1 guía disponible" if count == 1 else f"{count} guías disponibles"
    return f"AWS Agent Toolkit · {status}. Gestiona sus versiones con AWS."


def offer(provider):
    guide = GUIDES.get(provider)
    if not guide:
        return "Consultar disponibilidad"
    action = "Revisar" if os.path.lexists(guide.target) else "Instalar"
    return f"{action} {guide.name} · {guide.repo} · {guide.revision[:12]}"


def manage(provider, tools, ui):
    title = "Guías oficiales · " + provider
    guide = GUIDES.get(provider)
    try:
        if not guide:
            ui.show(title, [native_status(provider, tools), "Luchtar conserva las guías existentes."])
            return
        previous = installed(guide, tools)
        info = [guide.name + " · " + guide.repo, "Versión ofrecida · " + guide.revision[:12]]
        if previous == "external":
            ui.show(title, [*info, "Instalación externa. Actualízala desde su origen."])
            return
        if previous:
            info.append("Versión instalada · " + previous[:12])
        if previous == guide.revision:
            ui.show(title, [*info, "La versión instalada está al día."])
            return
        action = "Actualizar" if previous else "Instalar"
        if not ui.confirm(action + " " + guide.name, [
                *info, "Se descargarán solo documentos verificados para ChatGPT y Codex CLI.",
                "Puedes omitir este paso y volver desde Integraciones. La conexión se conserva."]):
            return
        ui.progress("Descargando y verificando " + guide.name + "…")
        install(guide, previous, tools)
        ui.show(title, ["Guía instalada · " + guide.name, "Abre una sesión nueva. Se respetan tus preferencias."])
    except (KeyboardInterrupt, EOFError):
        ui.show(title, ["Operación interrumpida. Revisa el estado de la guía."])
    except (OSError, ValueError, http.client.HTTPException, KeyError, TypeError, RecursionError):
        ui.show(title, ["No se pudo verificar la guía. Se conserva la conexión.",
                        "Revisa la red y los archivos locales antes de reintentar."])

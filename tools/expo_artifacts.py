"""Inspect Android packages and offline Expo updates against independent expectations."""
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from zipfile import ZipFile

from expo_android import check_update_client

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local-bridge/src"))
from project_os_bridge.android_apk import identity, tool_output


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def local_path(root, name):
    path = root / name
    require(not Path(name).is_absolute() and ".." not in Path(name).parts
            and path.resolve() == path and path.is_file(), "Ruta de artefacto inválida")
    return path


def read_policy(path):
    policy = json.loads(path.read_text())
    qa, release = policy["qa"], policy["release"]
    markers = policy.get("qaMarkers", [])
    require(isinstance(markers, list) and all(isinstance(m, str) and m.strip() for m in markers),
            "Define marcadores de QA no vacíos")
    for target in (qa, release):
        require(re.fullmatch(r"[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)+", target["package"], re.ASCII),
                "Identificador Android inválido")
        require(re.fullmatch("[0-9a-f]{64}", target["signer"]), "Se requiere SHA-256 del firmante")
        require(re.fullmatch(r"[\w.:-]+", target["script"]) and not target["script"].startswith("-"),
                "Script npm inválido")
        apk = Path(target["apk"])
        require(not apk.is_absolute() and ".." not in apk.parts and apk.suffix == ".apk",
                "El APK debe generarse dentro de la copia del Job")
        updates = target["updates"]
        if updates is not None:
            url = urlsplit(updates["url"])
            require(url.scheme == "https" and url.hostname and not (url.username or url.password or
                    url.query or url.fragment), "Destino de actualizaciones inválido")
            for key in ("channel", "runtimeVersion"):
                require(isinstance(updates[key], str) and updates[key].strip(), "Falta canal o runtime")
    for key in ("package", "signer", "profile"):
        require(qa[key] and release[key] and qa[key] != release[key], f"QA y producción comparten {key}")
    if qa["updates"] and release["updates"]:
        # Require independent runtimes even if routing is changed remotely.
        for key in ("channel", "runtimeVersion"):
            require(qa["updates"][key] != release["updates"][key], f"Separar {key} por perfil")
    return policy


# expo-updates 29 ships this diagnostic even without the development client.
_UPDATES_WARNING = b"launchAssetFile should not be called from expo-dev-client build, except for Detox testing"


def _client_marker_data(name, data):
    if not re.fullmatch(r"classes\d*\.dex", name) or not data.startswith(b"dex\n"):
        return data
    # Only the complete length-prefixed DEX string, never a substring or a class descriptor.
    warning = bytes([len(_UPDATES_WARNING)]) + _UPDATES_WARNING + b"\0"
    return data.replace(warning, b"\0", 1)


def check_content(name, data, forbidden, *, apk=False):
    lower = data.lower()
    for marker in ("luchtarqa", "luchtar_qa", "expo.modules.devlauncher", "expo/modules/devlauncher",
                   "expo.modules.devclient", "expo/modules/devclient", *forbidden):
        token = marker.lower()
        require(token not in name.lower() and token.encode() not in lower and
                token.encode("utf-16le") not in lower, "Componente de prueba en el contenido")
    client = "expo-dev-client"
    if apk and client.encode() in lower:
        lower = _client_marker_data(name, data).lower()
    require(client not in name.lower() and client.encode() not in lower and client.encode("utf-16le") not in lower,
            "Cliente de desarrollo en el contenido")


def check_android(apk, target, tools):
    fields, badging = identity(apk, tools, run=tool_output)
    require(fields["signer"] == target["signer"], "Firma del APK inesperada")
    require(fields["package"] == target["package"] and "application-debuggable" not in badging,
            "APK de desarrollo o paquete incorrecto")
    manifest = tool_output(tools / "aapt", "dump", "xmltree", apk, "AndroidManifest.xml")
    require("E: instrumentation " not in manifest, "Instrumentación en el APK")
    resources = tool_output(tools / "aapt", "dump", "--values", "resources", apk) if target["updates"] else ""
    check_update_client(manifest, target, resources)
    return fields


def inspect_apk(apk, target, tools, forbidden):
    original = digest(apk.read_bytes())
    fields = check_android(apk, target, tools)
    with ZipFile(apk) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)) and {"AndroidManifest.xml", "classes.dex",
                "resources.arsc", "assets/index.android.bundle"} <= set(names), "APK incompleto o ambiguo")
        for name in names:
            data = archive.read(name)
            check_content(name, data, forbidden, apk=True)
            if name == "assets/index.android.bundle":
                require(data, "Bundle vacío")
                bundle = digest(data)
    require(original == digest(apk.read_bytes()), "APK modificado durante el análisis")
    return {"sha256": original, "bundle_sha256": bundle, "signer": target["signer"],
            "version_code": fields["version_code"]}


def inspect_update(folder, target, forbidden):
    expected = target["updates"]
    require(expected is not None, "Actualizaciones desactivadas")
    raw = local_path(folder, "update.json").read_bytes()
    descriptor = json.loads(raw)
    require(descriptor["destination"] == expected and descriptor["platform"] == "android"
            and descriptor["package"] == target["package"], "Destino o runtime cruzado")
    files = descriptor["files"]
    require(descriptor["bundle"] in files and files, "Falta el paquete de actualización")
    actual = {}
    for path in sorted(folder.rglob("*")):
        require(not path.is_symlink(), "Enlace en la actualización")
        if path.is_dir():
            continue
        name = path.relative_to(folder).as_posix()
        data = local_path(folder, name).read_bytes()
        check_content(name, data, forbidden)
        if name != "update.json":
            require(data or name != descriptor["bundle"], "Bundle vacío")
            actual[name] = digest(data)
    require(raw == (folder / "update.json").read_bytes(), "Descriptor modificado")
    require(actual == files, "Inventario de actualización distinto")
    return {"sha256": digest(raw),
            "bundle_sha256": actual[descriptor["bundle"]]}


def evidence(path, policy, stage, revision, tools=None):
    target = policy[stage]
    require(re.fullmatch("[0-9a-f]{40}", revision), "Falta el SHA completo de la revisión")
    forbidden = [policy["qa"]["package"], *policy.get("qaMarkers", [])] if stage == "release" else []
    if tools is None:
        result = inspect_update(path, target, forbidden)
    else:
        result = inspect_apk(path, target, tools, forbidden)
        if stage == "release":
            result.pop("version_code")  # Preserve the existing release receipt.
    return dict(result, kind="apk" if tools else "update", profile=target["profile"],
                platform="android", package=target["package"], revision=revision, stage=stage)

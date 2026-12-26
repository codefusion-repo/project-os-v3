"""Read Expo Updates settings from compiled Android application metadata."""
import json
import re

PREFIX = "expo.modules.updates."
HEADERS = "UPDATES_CONFIGURATION_REQUEST_HEADERS_KEY"
ROUTE = {"EXPO_UPDATE_URL", "EXPO_RUNTIME_VERSION", HEADERS}


def channel(headers):
    if not isinstance(headers, dict):
        raise ValueError("Faltan cabeceras de actualización")
    if any(key.lower() in ("expo-platform", "expo-runtime-version") for key in headers):
        raise ValueError("Cabecera reservada de actualización")
    values = [value for key, value in headers.items() if key.lower() == "expo-channel-name"]
    if len(values) != 1:
        raise ValueError("Canal ausente o ambiguo")
    return values[0]


def _unique_headers(pairs):
    headers = dict(pairs)
    if len(headers) != len(pairs):
        raise ValueError("Cabeceras de actualización duplicadas")
    return headers


def _string_resource(resources, reference):
    """Reject missing defaults, aliases and configuration-dependent values."""
    values = set()
    default = False
    config = None
    lines = iter(resources.splitlines())
    for line in lines:
        entry = line.strip()
        if entry.startswith("config "):
            config = entry
        if not entry.startswith(f"resource {reference} "):
            continue
        match = re.fullmatch(r'\(string(?:8|16)\) (".*")', next(lines, "").strip())
        if not match or ":string/" not in entry:
            raise ValueError("Recurso de actualización no resuelto")
        values.add(json.loads(match[1]))
        default |= config == "config (default):"
    if not default or len(values) != 1:
        raise ValueError("Recurso de actualización ausente o ambiguo")
    return values.pop()


def _value(raw, resources):
    if re.fullmatch(r"@0x[0-9a-f]{8}", raw):
        return _string_resource(resources, raw[1:])
    return json.loads(raw)


def _entry(block):
    attrs = re.findall(r"^ *A: \w+:(name|value|resource)(?:\(0x\w+\))?=(.+?)(?: \(Raw: .*\))?$",
                       block, re.M)
    attributes = dict(attrs)
    if len(attrs) != 2 or set(attributes) != {"name", "value"}:
        raise ValueError("Metadatos de actualización incompletos")
    name = json.loads(attributes["name"])
    if not name.startswith(PREFIX):
        raise ValueError("Nombre de metadato de actualización inválido")
    key = name.removeprefix(PREFIX)
    return key, attributes["value"]


def _metadata(manifest):
    fields = {}
    parents = []
    for block in re.split(r"(?=^ *E: )", manifest, flags=re.M):
        element = re.match(r"( *)E: ([\w.-]+)", block)
        if not element:
            if PREFIX in block:
                raise ValueError("Metadatos de actualización ilegibles")
            continue
        depth = len(element[1])
        while parents and parents[-1][0] >= depth:
            parents.pop()
        if element[2] == "meta-data" and PREFIX in block:
            if [name for _, name in parents] != ["manifest", "application"]:
                raise ValueError("Metadatos de actualización fuera de la aplicación")
            key, value = _entry(block)
            if key in fields:
                raise ValueError("Metadatos de actualización duplicados")
            fields[key] = value
        parents.append((depth, element[2]))
    return fields


def check_update_client(manifest, target, resources=""):
    fields = _metadata(manifest)
    enabled = fields.get("ENABLED")
    expected = target["updates"]
    if expected is None:
        if ROUTE.intersection(fields) or (enabled and not re.fullmatch(r"\(type 0x12\)0x0+", enabled)):
            raise ValueError("Destino de actualización inesperado")
        return
    if enabled not in ("(type 0x12)0xffffffff", "(type 0x12)0x1") or not ROUTE <= fields.keys():
        raise ValueError("Cliente de actualización desactivado o incompleto")
    headers = json.loads(_value(fields[HEADERS], resources), object_pairs_hook=_unique_headers)
    runtime = _value(fields["EXPO_RUNTIME_VERSION"], resources).removeprefix("string:")
    if (_value(fields["EXPO_UPDATE_URL"], resources) != expected["url"]
            or runtime != expected["runtimeVersion"] or channel(headers) != expected["channel"]):
        raise ValueError("Destino de actualización nativo cruzado")

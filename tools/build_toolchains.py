"""Native SDK administration: official archives, private staging, no project or auth writes."""
from contextlib import nullcontext
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.request
import urllib.error
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

TOOLS = {
    "node": ("Node.js / npm / npx", ("node", "npm", "npx"), "LTS 24; Expo y React Native usan sus CLI locales"),
    "flutter": ("Flutter / Dart", ("flutter", "dart"), "Canal estable, Dart incluido"),
    "jdk": ("Java JDK", ("java", "javac"), "Temurin 17 LTS; respeta el JDK requerido por el proyecto"),
    "android": ("Android SDK", ("sdkmanager", "adb"), "Plataformas, build-tools y licencias nativas"),
    "unity": ("Unity CLI", ("unity",), "Opcional · Linux/WSL. Editor, licencia y módulos se verifican por proyecto."),
    "gradle": ("Gradle", ("gradle",), "Opcional; prioriza el wrapper ./gradlew del proyecto"),
}
MARKER = ".project-os-toolchain.json"
HOSTS = {"developer.android.com", "docs.cloud.google.com", "registry.npmjs.org", "awscli.amazonaws.com",
         "pypi.org", "files.pythonhosted.org", "nodejs.org", "storage.googleapis.com", "api.adoptium.net", "github.com",
         "release-assets.githubusercontent.com", "objects.githubusercontent.com",
         "services.gradle.org", "downloads.gradle.org", "public-cdn.cloud.unity3d.com", "dl.google.com", "api.github.com"}
VERSION = re.compile(r"[A-Za-z0-9.+-]{1,64}\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def safe_url(url):
    value = urlsplit(url)
    if (value.scheme != "https" or value.hostname not in HOSTS or value.username
            or value.password or value.port not in (None, 443)):
        raise ValueError("Fuente de descarga no admitida")
    return url


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, safe_url(newurl))


def opened(url):
    request = urllib.request.Request(safe_url(url), headers={"User-Agent": "Project-OS-v3"})
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), Redirect()).open(request, timeout=45)


def metadata(url, limit=8 * 1024 * 1024):
    with opened(url) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Metadatos demasiado grandes")
    return raw


class ToolchainError(ValueError):
    """Operator-safe failure message; no raw URLs, environment or exception dumps."""


def temurin_github(arch):
    cpu = "aarch64" if arch == "arm64" else "x64"
    item = json.loads(metadata("https://api.github.com/repos/adoptium/temurin17-binaries/releases/latest"))
    tag = item["tag_name"]
    match = re.fullmatch(r"jdk-(17\.\d+\.\d+(?:\.\d+)?\+\d+)", tag)
    if not match or item.get("draft") or item.get("prerelease"):
        raise ToolchainError("Release oficial Temurin 17 no confirmada")
    version = match[1]
    filename = "OpenJDK17U-jdk_" + cpu + "_linux_hotspot_" + version.replace("+", "_") + ".tar.gz"
    assets = [asset for asset in item["assets"] if asset["name"] == filename]
    if len(assets) != 1:
        raise ToolchainError("No se encontró un JDK Temurin Linux para esta arquitectura")
    asset = assets[0]
    url = asset["browser_download_url"]
    prefix = "https://github.com/adoptium/temurin17-binaries/releases/download/"
    from urllib.parse import unquote
    if not url.startswith(prefix) or unquote(url[len(prefix):]) != tag + "/" + filename:
        raise ToolchainError("Origen de release Temurin inesperado")
    digest = asset.get("digest") or ""
    if not digest.startswith("sha256:") or not DIGEST.fullmatch(digest[7:]):
        raise ToolchainError("GitHub no publicó el SHA-256 de este JDK")
    return version, safe_url(url), digest[7:], None


def node_checksum(base, filename):
    rows = [line.split() for line in metadata(base + "SHASUMS256.txt", 65536).decode("ascii").splitlines()]
    hashes = [row[0] for row in rows if len(row) == 2 and row[1].lstrip("*") == filename]
    if len(hashes) != 1 or not DIGEST.fullmatch(hashes[0]):
        raise ToolchainError("Checksum Node no confirmado")
    return hashes[0]


def table_checksum(page, filename):
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S | re.I)
    matches = [row for row in rows if ">" + filename + "<" in row]
    if len(matches) == 1:
        hashes = re.findall(r">\s*([a-f0-9]{64})\s*<", matches[0])
        if len(hashes) == 1:
            return hashes[0]
    raise ToolchainError("Google no acredita un SHA-256 único para " + filename)


ANDROID_BASE = "https://dl.google.com/android/repository/"
# Linux 24.0. Verified against the exact Google ZIP, never the unversioned alias.
ANDROID_ARCHIVE = "commandlinetools-linux-17093898_latest.zip"
ANDROID_SHA256 = "c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3"
ANDROID_API = re.compile(r"[0-9]{1,3}(?:\.[0-9]+)?")
ANDROID_BUILD = re.compile(r"[0-9]{1,3}\.[0-9]+\.[0-9]+")


def android_repository():
    return ET.fromstring(metadata(ANDROID_BASE + "repository2-4.xml"))


def android_release(repo=None):
    if repo is None:
        repo = android_repository()
    packages = repo.findall("./remotePackage[@path='cmdline-tools;latest']")
    if len(packages) != 1 or packages[0].find("channelRef[@ref='channel-0']") is None:
        raise ToolchainError("Canal estable Android no confirmado")
    archives = packages[0].findall("./archives/archive[host-os='linux']/complete")
    if len(archives) != 1:
        raise ToolchainError("Archivo Linux Android ambiguo")
    filename = archives[0].findtext("url")
    match = re.fullmatch(r"commandlinetools-linux-([0-9]+)_latest\.zip", filename)
    if not match:
        raise ToolchainError("Archivo Android inesperado")
    checksums = archives[0].findall("checksum[@type='sha256']")
    pinned = ANDROID_SHA256 if filename == ANDROID_ARCHIVE else None
    if checksums:
        digest = checksums[0].text or ""
        if len(checksums) != 1 or not DIGEST.fullmatch(digest) or (pinned and digest != pinned):
            raise ToolchainError("SHA-256 Android ambiguo, inválido o distinto del verificado")
    elif pinned:
        digest = pinned
    else:
        raise ToolchainError("Falta SHA-256 verificado para " + filename + ". Actualiza Luchtar antes de instalar.")
    return match[1], ANDROID_BASE + filename, digest, "cmdline-tools"


def release(tool, machine=None, *, android_repo=None):
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(machine or platform.machine())
    if not arch:
        raise ValueError("Arquitectura no soportada")
    if tool == "node":
        base = "https://nodejs.org/dist/"
        item = next(x for x in json.loads(metadata(base + "index.json"))
                    if x.get("lts") and re.fullmatch(r"v24\.\d+\.\d+", x["version"]))
        version = item["version"]
        folder = "node-" + version + "-linux-" + arch
        filename = folder + ".tar.xz"
        url = base + version + "/" + filename
        digest = node_checksum(base + version + "/", filename)
    elif tool == "flutter":
        base = "https://storage.googleapis.com/flutter_infra_release/releases/"
        data = json.loads(metadata(base + "releases_linux.json"))
        stable = next(x for x in data["releases"] if x["hash"] == data["current_release"]["stable"])
        item = next(x for x in data["releases"] if x["version"] == stable["version"]
                    and x["channel"] == "stable" and x.get("dart_sdk_arch", "x64") == arch)
        version, digest = item["version"], item["sha256"]
        filename = "stable/linux/flutter_linux_" + ("arm64_" if arch == "arm64" else "") + version + "-stable.tar.xz"
        if item["archive"] != filename or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError("Release Flutter inesperada")
        url, folder = base + filename, "flutter"
    elif tool == "jdk":
        cpu = "aarch64" if arch == "arm64" else "x64"
        try:
            data = json.loads(metadata("https://api.adoptium.net/v3/assets/latest/17/hotspot"
                                       "?architecture=" + cpu + "&image_type=jdk&os=linux&vendor=eclipse"))
        except (urllib.error.URLError, TimeoutError):
            # Same vendor, exact official GitHub release and independently published asset digest.
            return temurin_github(arch)
        item = next(x for x in data if x["binary"]["architecture"] == cpu
                    and x["binary"]["image_type"] == "jdk" and x["binary"]["os"] == "linux")
        package = item["binary"]["package"]
        # Adoptium's semver field encodes patch releases into a synthetic
        # build number. Use the actual OpenJDK release and exact asset name.
        version, url, digest = item["version"]["openjdk_version"], package["link"], package["checksum"]
        filename = "OpenJDK17U-jdk_" + cpu + "_linux_hotspot_" + version.replace("+", "_") + ".tar.gz"
        prefix = "https://github.com/adoptium/temurin17-binaries/releases/download/"
        from urllib.parse import unquote
        if (not re.fullmatch(r"17\.\d+\.\d+(?:\.\d+)?\+\d+", version)
                or package["name"] != filename or not url.startswith(prefix)
                or unquote(url[len(prefix):]) != "jdk-" + version + "/" + filename):
            raise ValueError("Release Temurin inesperada")
        folder = None
    elif tool == "unity":
        base = "https://public-cdn.cloud.unity3d.com/hub/prod/cli/"
        manifest = json.loads(metadata(base + "latest.json"))
        version = manifest["version"]
        item = manifest["binaries"]["linux-" + arch]
        filename = "unity-linux-" + arch
        if item["filename"] != filename or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError("Release Unity CLI no reconocida")
        url, digest, folder = base + version + "/" + filename, item["sha256"], "unity"
    elif tool == "gradle":
        base = "https://services.gradle.org/"
        item = json.loads(metadata(base + "versions/current"))
        version = item["version"]
        if not item.get("final") or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
            raise ValueError("Release Gradle no final")
        folder = "gradle-" + version
        url, digest = base + "distributions/" + folder + "-bin.zip", item["checksum"]
    elif tool == "android":
        if arch != "x64":
            raise ValueError("Android SDK Linux administrado requiere x86_64")
        version, url, digest, folder = android_release(android_repo)
    else:
        raise ValueError("SDK desconocido")
    if not VERSION.fullmatch(version) or not DIGEST.fullmatch(digest):
        raise ValueError("Versión o SHA-256 no confirmado")
    return version, safe_url(url), digest, folder


def download(url, digest, archive, *, sha512=False):
    hashed, size = (hashlib.sha512() if sha512 else hashlib.sha256()), 0
    with opened(url) as response, archive.open("xb") as output:
        for chunk in iter(lambda: response.read(1024 * 1024), b""):
            size += len(chunk)
            if size > 3 * 1024 ** 3:
                raise ValueError("Descarga demasiado grande")
            hashed.update(chunk)
            output.write(chunk)
    if not size or hashed.hexdigest() != digest:
        raise ToolchainError(("SHA-512" if sha512 else "SHA-256") + " de la descarga no coincide. Archivo rechazado")


def extract(archive, target, zipped):
    """Called only after digest verification; no traversal/special files."""
    target.mkdir(mode=0o700)
    total = 0
    if zipped:
        with zipfile.ZipFile(archive) as bundle:
            for item in bundle.infolist():
                relative = Path(item.filename)
                mode = item.external_attr >> 16
                total += item.file_size
                if (not relative.parts or relative.is_absolute() or ".." in relative.parts
                        or "\\" in item.filename or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or total > 12 * 1024 ** 3):
                    raise ValueError("ZIP inseguro")
                dst = target / relative
                if item.is_dir():
                    dst.mkdir(parents=True, exist_ok=True)
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(item) as src, dst.open("xb") as out:
                        shutil.copyfileobj(src, out)
                    dst.chmod(0o700 if mode & 0o111 or dst.parent.name == "bin" else 0o600)
    else:
        with tarfile.open(archive, "r:*") as bundle:
            if not hasattr(tarfile, "data_filter"):
                raise ValueError("Python requiere filtro tar seguro")
            def bounded(member, directory):
                nonlocal total
                total += member.size
                if total > 12 * 1024 ** 3:
                    raise ValueError("Archivo demasiado grande")
                return tarfile.data_filter(member, directory)
            bundle.extractall(target, filter=bounded)


def receipt(provider, tool):
    directory = provider.provider_directory() / tool
    if not provider.owned_directory(directory, private=True):
        return None
    try:
        fd = os.open(directory / MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
                return None
            data = json.loads(stream.read(4097))
        if (set(data) != {"tool", "version", "url", "sha256"} or data["tool"] != tool
                or not VERSION.fullmatch(data["version"]) or not DIGEST.fullmatch(data["sha256"])):
            return None
        safe_url(data["url"])
        return data
    except (OSError, ValueError, TypeError, KeyError):
        return None


def write_receipt(source, tool, version, url, digest):
    fd = os.open(source / MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({"tool": tool, "version": version, "url": url, "sha256": digest}, stream)


def stderr_reason(output):
    """Extract actionable diagnostics without printing arbitrary subprocess output."""
    if not output:
        return "sin detalle en stderr"
    patterns = (
        (r"error while loading shared libraries:\s*(lib[A-Za-z0-9_.+-]+\.so(?:\.\d+)*)", "Falta biblioteca: "),
        (r"UnsupportedClassVersionError", "Java incompatible: "),
        (r"JAVA_HOME is (?:not set|set to an invalid directory)", ""),
        (r"Could not create the Java Virtual Machine", ""),
        (r"Permission denied", ""),
        (r"No space left on device", ""),
        (r"Exec format error", ""),
        (r"Could not find or load main class", ""),
    )
    for pattern, label in patterns:
        match = re.search(pattern, output, re.I)
        if match:
            return label + (match[1] if match.lastindex else match[0])
    return "stderr no reconocido (contenido omitido por privacidad)"


def version_probe(installer_environment, binary, flag, *, env=None, cwd=None, timeout=30):
    try:
        with (tempfile.TemporaryDirectory(dir="/tmp") if env is None else nullcontext(cwd)) as directory:
            result = subprocess.run([str(binary), flag],
                                    env=installer_environment(Path(directory)) if env is None else env,
                                    cwd=directory, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                    errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, "", "Tiempo de espera agotado"
    except OSError as exc:
        return 1, "", "No se pudo ejecutar (errno " + str(exc.errno) + ")"
    output = result.stdout + "\n" + result.stderr
    match = re.search(r"\bv?(\d+(?:\.\d+){1,3}(?:[-+][A-Za-z0-9.]+)?)", output)
    return result.returncode, match[1] if match else "", stderr_reason(result.stderr)


def expected_version(tool, root, version):
    if tool == "jdk":
        properties = (root / "release").read_text()
        if re.findall(r'(?m)^JAVA_RUNTIME_VERSION="([^"\n]+)"$', properties) != [version]:
            raise ToolchainError("El build JDK no corresponde a la release")
    if tool == "android":
        properties = (root / "cmdline-tools/latest/source.properties").read_text()
        revisions = re.findall(r"(?m)^Pkg\.Revision[ \t]*=(.*)$", properties)
        if len(revisions) != 1 or not re.fullmatch(r"\d+(?:\.\d+)*", revisions[0].strip()):
            raise ToolchainError("Revision de sdkmanager no confirmada")
        revision = revisions[0].strip()
        # This verified Linux build delegates --version to its bundled Android CLI.
        if version == "17093898":
            if revision != "24.0":
                raise ToolchainError("La revisión del paquete Android no corresponde a la release")
            return "1.1.17205650"
        return revision
    return version.removeprefix("v").split("+")[0]


def observe(provider, tool, *, manager_only=False):
    lines, ok = [], True
    managed = receipt(provider, tool)
    root = provider.provider_directory() / tool
    expected = None
    if managed:
        try:
            expected = expected_version(tool, root, managed["version"])
        except (OSError, ValueError):
            ok = False
            lines.append("Identidad del SDK administrado sin confirmar.")
    for index, name in enumerate(TOOLS[tool][1]):
        if manager_only and index:
            break
        path = shutil.which(name)
        if not path:
            lines.append(name + " · fuera de PATH")
            ok = False
            continue
        arg = "version" if name == "adb" else "-version" if name in ("java", "javac") else "--version"
        rc, version, reason = version_probe(provider.installer_environment, path, arg)
        verified = rc == 0 and bool(version)
        if managed:
            binary = root / ("cmdline-tools/latest/bin/sdkmanager" if name == "sdkmanager"
                             else "platform-tools/adb" if name == "adb" else "bin/" + name)
            try:
                verified = (verified and binary.resolve(strict=True).is_relative_to(root)
                            and Path(path).resolve(strict=True) == binary.resolve(strict=True))
            except (OSError, RuntimeError):
                verified = False
            if tool == "jdk" or index == 0:
                verified = verified and expected is not None and version == expected
        lines.append(name + (" · verificado " + version if verified else
                             " · sin verificar (exit " + str(rc) + "; " + reason + ")"))
        ok = ok and verified
    if tool == "android" and not manager_only:
        root, _ = android_root(provider)
        root = root or Path("/nonexistent")
        platforms = [p.name for p in (root / "platforms").glob("android-*") if (p / "android.jar").is_file()]
        builds = [p.name for p in (root / "build-tools").glob("*") if (p / "aapt2").is_file()]
        lines.extend(["Plataformas: " + (", ".join(sorted(platforms)) or "ninguna confirmada"),
                      "Build-tools: " + (", ".join(sorted(builds)) or "ninguno confirmado")])
        ok = ok and bool(platforms and builds)
    lines.append("Verificar versiones no acredita una compilación.")
    return ok, lines


def android_root(provider):
    managed = provider.provider_directory() / "android"
    if (managed / "cmdline-tools/latest/bin/sdkmanager").is_file():
        return managed, managed / "cmdline-tools/latest/bin/sdkmanager"
    binary = shutil.which("sdkmanager")
    if not binary:
        return None, None
    binary = Path(binary).resolve()
    # sdkmanager lives at SDK/cmdline-tools/<version>/bin/sdkmanager.
    if binary.parent.name == "bin" and binary.parent.parent.parent.name == "cmdline-tools":
        root = binary.parent.parent.parent.parent
        return root, binary
    return None, None


def android_defaults(repo):
    apis, builds = [], []
    for package in repo.findall("./remotePackage"):
        if (package.find("channelRef[@ref='channel-0']") is None
                or package.get("obsolete", "false") != "false"
                or package.find("revision/preview") is not None
                or package.findtext("type-details/codename") not in (None, "", "REL")):
            continue
        kind, _, version = package.get("path", "").partition(";")
        if kind == "platforms" and version.startswith("android-"):
            api = version.removeprefix("android-")
            if ANDROID_API.fullmatch(api):
                apis.append(api)
        elif kind == "build-tools" and ANDROID_BUILD.fullmatch(version):
            builds.append(version)
    return max(apis, key=release_order, default=""), max(builds, key=release_order, default="")


def android_packages(provider, ui, root, *, executable=None, quiescent=lambda: True, repo=None):
    executable = executable or root / "cmdline-tools/latest/bin/sdkmanager"
    if not executable.is_file() or not shutil.which("javac"):
        ui.show("Android SDK", ["No se confirmó sdkmanager o Java JDK."])
        return False
    ui.progress("Buscando las últimas versiones estables de Android API y Build-tools…")
    try:
        api, ver = android_defaults(repo if repo is not None else android_repository())
    except (OSError, ValueError, ET.ParseError) as exc:
        ui.progress("Catálogo Android no disponible. " + error_detail(exc))
        api = ver = ""
    if not api or not ver:
        ui.progress("Faltan versiones estables confirmadas. Completa los campos vacíos o pulsa Esc para cancelar.")
    else:
        ui.progress("Pulsa Intro para aceptar cada versión o edítala si tu proyecto requiere otra.")
    api = ui.entry("Android API", default=api)
    ver = ui.entry("Versión de Build-tools", default=ver) if api else None
    if not api or not ver:
        return False
    if not ANDROID_API.fullmatch(api) or not ANDROID_BUILD.fullmatch(ver):
        raise ValueError("Versiones Android inválidas")
    packages = ["platform-tools", "platforms;android-" + api, "build-tools;" + ver]
    if not ui.confirm("Componentes Android", ["SDK: " + str(root), *packages,
            "sdkmanager oficial comprueba los paquetes de su repositorio.",
            "Lee y acepta las licencias en el proceso nativo; no se aceptan automáticamente."]):
        return False
    if not quiescent():
        return False
    args = [str(executable), "--sdk_root=" + str(root)]
    rc = provider.execute([*args, "--licenses"])
    if not rc:
        if not quiescent():
            return False
        rc = provider.execute([*args, "--install", *packages])
    ok = not rc and all(p.is_file() for p in (root / "platform-tools/adb",
              root / "platforms" / ("android-" + api) / "android.jar", root / "build-tools" / ver / "aapt2"))
    getattr(ui, "command_result", ui.show)("Android SDK", ["Componentes confirmados." if ok else
                                                        "Componentes pendientes; revisa la salida nativa."])
    return ok


def staged_source(installer_environment, ui, tool, stage, version, url, digest, folder):
    archive = stage / "archive"
    ui.progress("Descargando y verificando SHA-256 de " + TOOLS[tool][0] + "…")
    download(url, digest, archive)
    ui.progress("SHA-256 correcto. Extrayendo SDK…")
    target = stage / "content"
    if tool == "unity":
        binary = target / folder / "bin" / "unity"
        binary.parent.mkdir(parents=True, mode=0o700)
        archive.rename(binary)
        binary.chmod(0o700)
    else:
        extract(archive, target, url.endswith(".zip"))
    children = list(target.iterdir())
    source = target / folder if folder else children[0] if len(children) == 1 else None
    if source is None or source.is_symlink() or not source.is_dir():
        raise ToolchainError("Raíz de SDK inesperada")
    if tool == "android":
        android = stage / "sdk"
        (android / "cmdline-tools").mkdir(parents=True, mode=0o700)
        source.rename(android / "cmdline-tools/latest")
        source = android
        binaries = [source / "cmdline-tools/latest/bin/sdkmanager"]
    else:
        binaries = [source / "bin" / name for name in TOOLS[tool][1]]
    source.chmod(0o700)
    if not all(p.is_file() and os.access(p, os.X_OK) and p.resolve().is_relative_to(source.resolve()) for p in binaries):
        raise ToolchainError("Ejecutables esperados ausentes o fuera del SDK")
    # Run all version probes against the staged SDK. npm/npx must resolve its Node.
    env = installer_environment(stage)
    env["PATH"] = str(source / "bin") + os.pathsep + env["PATH"]
    if tool == "flutter":
        env["CI"] = "true"
        env["FLUTTER_SUPPRESS_ANALYTICS"] = "true"
    if tool == "jdk":
        env["JAVA_HOME"] = str(source)
    if tool == "android":
        env["ANDROID_HOME"] = env["ANDROID_SDK_ROOT"] = str(source)
    expected = expected_version(tool, source, version)
    for binary in binaries:
        flag = "-version" if tool == "jdk" else "--version"
        ui.progress("Verificando " + binary.name + "…")
        rc, observed_version, reason = version_probe(installer_environment, binary, flag, env=env, cwd=stage, timeout=180)
        if rc:
            raise ToolchainError(binary.name + " falló (exit " + str(rc) + "): " + reason)
        if tool == "jdk" or binary == binaries[0]:
            if not observed_version or observed_version != expected:
                raise ToolchainError("La versión de " + binary.name + " no corresponde a la release")
        ui.progress(binary.name + " · versión " + (observed_version or "disponible"))
    write_receipt(source, tool, version, url, digest)
    return source


def error_detail(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP " + str(exc.code) + " de la fuente oficial"
    if isinstance(exc, urllib.error.URLError):
        return "No se pudo conectar con la fuente oficial (" + type(exc.reason).__name__ + ")"
    if isinstance(exc, ToolchainError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "Permisos insuficientes (errno " + str(exc.errno) + ")"
    if isinstance(exc, OSError):
        return "Error del sistema (errno " + str(exc.errno) + ")"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "Tiempo de espera agotado"
    if isinstance(exc, (tarfile.TarError, zipfile.BadZipFile)):
        return "Archivo comprimido inválido o inseguro"
    if isinstance(exc, (ValueError, KeyError, TypeError, StopIteration)):
        return "Datos de release, integridad o estructura del SDK no válidos"
    return type(exc).__name__


def release_order(version):
    if not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){0,3}(?:\+[0-9]+)?", version):
        raise ToolchainError("Versión no comparable. Se conserva la instalación")
    number, _, build = version.removeprefix("v").partition("+")
    parts = tuple(map(int, number.split(".")))
    return parts + (0,) * (4 - len(parts)) + (int(build or 0),)


def manage(provider, tool, action, ui, *, quiescent):
    # Resolve dependencies before acquiring the shared SDK lock.
    if tool in ("android", "gradle") and action in ("configure", "update"):
        java_ok, _ = observe(provider, "jdk")
        if not java_ok:
            if not ui.confirm("Java JDK requerido", [
                    TOOLS[tool][0] + " necesita Java y javac.",
                    "Configurar Java primero; se conservarán las instalaciones existentes."]):
                return False
            if not manage(provider, "jdk", "configure", ui, quiescent=quiescent):
                ui.show(TOOLS[tool][0], ["Java sigue pendiente. Revisa el diagnóstico anterior."])
                return False
    return _manage(provider, tool, action, ui, quiescent=quiescent)


def _manage(provider, tool, action, ui, *, quiescent):
    title = TOOLS[tool][0]
    root = provider.provider_directory()
    dst = root / tool
    previous = receipt(provider, tool)
    if action == "verify":
        ok, lines = observe(provider, tool)
        ui.show(title, lines)
        return ok
    if action == "configure":
        ok, lines = observe(provider, tool)
        if ok and tool != "android":
            ui.show(title, ["Se reutiliza la instalación existente.", *lines])
            return True
        if tool == "android" and not previous and shutil.which("sdkmanager"):
            sdk, binary = android_root(provider)
            if not sdk or not quiescent():
                ui.show(title, ["SDK externo conservado. Confirma su raíz y detén el Bridge antes de añadir componentes."])
                return False
            try:
                return android_packages(provider, ui, sdk, executable=binary, quiescent=quiescent)
            except (OSError, ValueError) as exc:
                ui.show(title, ["Componentes Android: " + error_detail(exc)])
                return False
        if not previous and any(shutil.which(name) for name in TOOLS[tool][1]):
            # A lone adb or system Java may coexist with the full managed SDK.
            ui.show(title, ["Hay herramientas parciales o incompatibles. Se conservan; el SDK completo tendrá un prefijo propio."])
    if not provider.ubuntu() or os.getuid() == 0:
        ui.show(title, ["Se requiere Ubuntu/WSL y usuario sin privilegios."])
        return False
    if (os.path.lexists(dst) or action in ("update", "remove")) and not previous:
        ui.show(title, ["SDK sin receipt administrado. Se conserva; no se reemplazan ni retiran instalaciones ajenas."])
        return False
    if tool == "node" and previous and action in ("configure", "update", "remove"):
        globals_dir = dst / "lib/node_modules"
        bundled = {"npm", "corepack"}
        if globals_dir.is_dir() and any(p.name not in bundled for p in globals_dir.iterdir()):
            ui.show(title, ["Node se conserva: existen paquetes globales dentro del SDK.",
                            "Migra esos paquetes a un prefijo separado antes de actualizar o retirar Node."])
            return False
        npm_bin = root / "npm/bin"
        if action == "remove" and npm_bin.is_dir() and any(npm_bin.iterdir()):
            ui.show(title, ["Node se conserva porque existen proveedores npm gestionados."])
            return False
    if action == "remove" and tool == "jdk" and any((root / name).exists() for name in ("android", "gradle")):
        ui.show(title, ["Java se conserva porque existen SDKs gestionados que dependen de él."])
        return False
    # New SDKs are prepared privately and published by rename; existing SDK
    # replacements/removals still require a stopped Bridge and no builds.
    disruptive = bool(previous) and action in ("configure", "update", "remove")
    if disruptive and not quiescent():
        ui.show(title, ["Detén Local Bridge y cierra compilaciones locales antes de reemplazar o retirar SDKs."])
        return False
    stage_name = "Preparar prefijo privado"
    try:
        with provider.provider_lock():
            if receipt(provider, tool) != previous or os.path.lexists(dst) != bool(previous):
                raise ToolchainError("El estado del SDK cambió; vuelve a consultar")
            backup = root / (".previous-" + tool)
            if os.path.lexists(backup):
                ui.show(title, ["Existe una versión anterior retenida por una operación interrumpida.",
                                "Conserva ambos directorios y revisa el estado antes de reintentar."])
                return False
            if action == "remove":
                if not ui.confirm("Desinstalar " + title, [str(dst), "Solo se retira este SDK gestionado y sus componentes.",
                                                          "No se borran proyectos, sesiones ni cachés externas."]):
                    return False
                if not quiescent():
                    return False
                dst.rename(backup)
                shutil.rmtree(backup)
            else:
                if action not in ("configure", "update"):
                    raise ValueError("Acción desconocida")
                if previous and tool == "android" and action == "configure":
                    return android_packages(provider, ui, dst, quiescent=quiescent)
                stage_name = "Consultar release oficial"
                ui.progress(stage_name + " de " + title + "…")
                repo = android_repository() if tool == "android" else None
                version, url, digest, folder = release(tool, android_repo=repo)
                if previous and release_order(previous["version"]) >= release_order(version):
                    if previous["version"] != version:
                        raise ToolchainError("Versión instalada superior o equivalente. Se conserva el SDK")
                    if previous["sha256"] != digest:
                        raise ToolchainError("Cambió el digest de la misma release. Se conserva el SDK")
                    ok, lines = observe(provider, tool)
                    ui.show(title, [("Release administrada al día · " + version) if ok else
                                    "SDK administrado pendiente de verificación. Se conserva.", *lines])
                    return ok
                details = [
                    "Versión: " + version, "Fuente: " + url, "SHA-256: " + digest, "Destino: " + str(dst),
                    "Se verifica la release antes de sustituir el SDK; el anterior se conserva si falla la preparación.",
                    "Cierra compilaciones locales antes de instalar. Una nueva instalación no requiere detener el Bridge."]
                if tool == "unity":
                    details.extend(["Host Linux " + platform.machine() + " · solo CLI. No instala ni activa el Editor.",
                                    "Sin CLI verificada, licencia y módulos quedan pendientes de diagnóstico por proyecto."])
                if tool == "android":
                    details.extend(["Lee el acuerdo Android SDK en https://developer.android.com/studio#terms-and-conditions.",
                                    "Continuar confirma que aceptas ese acuerdo para descargar las herramientas.",
                                    "sdkmanager solicitará por separado las licencias de componentes."])
                if not ui.confirm(("Actualizar " if previous else "Instalar ") + title, details):
                    return False
                with tempfile.TemporaryDirectory(dir=root, prefix=".toolchain-") as name:
                    stage = Path(name)
                    stage_name = "Descarga, integridad, extracción y prueba de versión"
                    source = staged_source(provider.installer_environment, ui, tool, stage, version, url, digest, folder)
                    stage_name = "Publicar SDK verificado"
                    if (disruptive and not quiescent()) or receipt(provider, tool) != previous or (
                            os.path.lexists(dst) != bool(previous)):
                        raise ToolchainError("Estado de servicio o SDK cambió antes de publicar")
                    # Update Android command-line tools only; keep all packages and licenses.
                    if previous and tool == "android":
                        current = dst / "cmdline-tools/latest"
                        # Keep both the former command-line tools and their receipt
                        # together until the new effective SDK is confirmed.
                        backup.mkdir(mode=0o700)
                        shutil.copy2(dst / MARKER, backup / MARKER)
                        current.rename(backup / "latest")
                        (source / "cmdline-tools/latest").rename(current)
                        os.replace(source / MARKER, dst / MARKER)
                    else:
                        if previous:
                            dst.rename(backup)
                        try:
                            source.rename(dst)
                        except BaseException:
                            if previous:
                                backup.rename(dst)
                            raise
            provider.activate_native_paths()
            if action == "remove":
                ui.show(title, ["SDK retirado. Abre otra shell y reconecta el Bridge."])
                return True
            if tool == "android":
                if previous:
                    # The backup covers only sdkmanager and its receipt. Finish
                    # this update before the independent, cancelable package step.
                    stage_name = "Verificar sdkmanager instalado"
                    ok, lines = observe(provider, tool, manager_only=True)
                    if not ok:
                        ui.show(title, [*lines, "Versión anterior retenida. Revisa ambos directorios."])
                        return False
                    shutil.rmtree(backup)
                    ui.progress("sdkmanager actualizado. Puedes retomar componentes desde Configurar.")
                stage_name = "Instalar componentes Android"
                if not android_packages(provider, ui, dst, repo=repo, quiescent=quiescent if previous else lambda: True):
                    return False
                # platform-tools can appear only after the native component install.
                provider.activate_native_paths()
            stage_name = "Verificar SDK efectivo"
            ok, lines = observe(provider, tool)
            if ok and backup.exists():
                shutil.rmtree(backup)
            if not ok and backup.exists():
                lines = [*lines, "Versión anterior retenida; conserva ambos directorios y revisa el estado."]
            ui.show(title, [*lines, "Abre otra shell y reconecta el Bridge para aplicar el entorno."])
            return ok
    except (OSError, ValueError, TypeError, KeyError, StopIteration, RuntimeError, ET.ParseError, subprocess.TimeoutExpired, tarfile.TarError, zipfile.BadZipFile) as exc:
        getattr(ui, "command_result", ui.show)(title, [
            stage_name + ": " + error_detail(exc),
            "Operación no confirmada. Comprueba el estado antes de reintentar."])
        return False

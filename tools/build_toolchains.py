"""Native SDK administration: official archives, private staging, no project or auth writes."""
import fcntl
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
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

TOOLS = {
    "node": ("Node.js / npm / npx", ("node", "npm", "npx"), "LTS 24; Expo y React Native usan sus CLI locales"),
    "flutter": ("Flutter / Dart", ("flutter", "dart"), "Canal estable, Dart incluido"),
    "jdk": ("Java JDK", ("java", "javac"), "Temurin 17 LTS; respeta el JDK requerido por el proyecto"),
    "android": ("Android SDK", ("sdkmanager", "adb"), "Plataformas, build-tools y licencias nativas"),
    "gradle": ("Gradle", ("gradle",), "Opcional; prioriza el wrapper ./gradlew del proyecto"),
}
MARKER = ".project-os-toolchain.json"
ANDROID_VERSION = "15859902"
# https://developer.android.com/studio/#command-line-tools-only
ANDROID_SHA = "4e4c464f145a7512b57d088ac6c278c03c9eea610886b35a5e0804e74eedf583"
HOSTS = {"nodejs.org", "storage.googleapis.com", "api.adoptium.net", "github.com",
         "release-assets.githubusercontent.com", "objects.githubusercontent.com",
         "services.gradle.org", "downloads.gradle.org", "dl.google.com"}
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
    return urllib.request.build_opener(Redirect()).open(safe_url(url), timeout=45)


def metadata(url, limit=8 * 1024 * 1024):
    with opened(url) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Metadatos demasiado grandes")
    return raw


def release(tool, machine=None):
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
        rows = [line.split() for line in metadata(base + version + "/SHASUMS256.txt", 65536).decode("ascii").splitlines()]
        hashes = [row[0] for row in rows if len(row) == 2 and row[1].lstrip("*") == filename]
        if len(hashes) != 1:
            raise ValueError("Checksum Node no confirmado")
        digest = hashes[0]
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
        data = json.loads(metadata("https://api.adoptium.net/v3/assets/latest/17/hotspot"
                                   "?architecture=" + cpu + "&image_type=jdk&os=linux&vendor=eclipse"))
        item = next(x for x in data if x["binary"]["architecture"] == cpu
                    and x["binary"]["image_type"] == "jdk" and x["binary"]["os"] == "linux")
        package = item["binary"]["package"]
        version, url, digest = item["version"]["semver"], package["link"], package["checksum"]
        if not re.fullmatch(r"17\.\d+\.\d+(?:\.\d+)?\+\d+", version) or not url.startswith(
                "https://github.com/adoptium/temurin17-binaries/releases/download/"):
            raise ValueError("Release Temurin inesperada")
        folder = None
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
        version, digest, folder = ANDROID_VERSION, ANDROID_SHA, "cmdline-tools"
        url = "https://dl.google.com/android/repository/commandlinetools-linux-" + version + "_latest.zip"
    else:
        raise ValueError("SDK desconocido")
    if not VERSION.fullmatch(version) or not DIGEST.fullmatch(digest):
        raise ValueError("Versión o SHA-256 no confirmado")
    return version, safe_url(url), digest, folder


def download(url, digest, archive):
    hashed, size = hashlib.sha256(), 0
    with opened(url) as response, archive.open("xb") as output:
        for chunk in iter(lambda: response.read(1024 * 1024), b""):
            size += len(chunk)
            if size > 3 * 1024 ** 3:
                raise ValueError("Descarga demasiado grande")
            hashed.update(chunk)
            output.write(chunk)
    if not size or hashed.hexdigest() != digest:
        raise ValueError("SHA-256 no coincide")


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


def observe(provider, tool):
    lines, ok = [], True
    for name in TOOLS[tool][1]:
        path = shutil.which(name)
        if not path:
            lines.append(name + " · fuera de PATH")
            ok = False
            continue
        arg = "version" if name == "adb" else "-version" if name in ("java", "javac") else "--version"
        rc, output = provider.probe([path, arg])
        version = re.search(r"\b\d+(?:\.\d+){1,3}(?:[-+][A-Za-z0-9.]+)?", output)
        lines.append(name + (" · verificado" + (" " + version[0] if version else "") if rc == 0 else " · sin verificar"))
        ok = ok and rc == 0
    if tool == "android":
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


def android_packages(provider, ui, root, *, executable=None, quiescent=lambda: True):
    executable = executable or root / "cmdline-tools/latest/bin/sdkmanager"
    if not executable.is_file() or not shutil.which("javac"):
        ui.show("Android SDK", ["No se confirmó sdkmanager o Java JDK."])
        return False
    api = ui.entry("Android API del proyecto", default="36")
    ver = ui.entry("Versión build-tools del proyecto", default="36.0.0") if api else None
    if not api or not ver:
        return False
    if not re.fullmatch(r"\d{1,3}", api) or not re.fullmatch(r"\d{1,3}\.\d+\.\d+", ver):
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


def staged_source(provider, ui, tool, stage, version, url, digest, folder):
    archive = stage / "archive"
    ui.progress("Descargando y verificando " + TOOLS[tool][0] + "…")
    download(url, digest, archive)
    target = stage / "content"
    extract(archive, target, url.endswith(".zip"))
    children = list(target.iterdir())
    source = target / folder if folder else children[0] if len(children) == 1 else None
    if source is None or source.is_symlink() or not source.is_dir():
        raise ValueError("Raíz de SDK inesperada")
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
        raise ValueError("Ejecutables esperados ausentes")
    # Run all version probes against the staged SDK. npm/npx must resolve its Node.
    env = dict(os.environ, PATH=str(source / "bin") + os.pathsep + os.environ.get("PATH", ""))
    if tool == "flutter":
        env["CI"] = "true"
        env["FLUTTER_SUPPRESS_ANALYTICS"] = "true"
    if tool == "jdk":
        env["JAVA_HOME"] = str(source)
    if tool == "android":
        env["ANDROID_HOME"] = env["ANDROID_SDK_ROOT"] = str(source)
    for binary in binaries:
        flag = "-version" if tool == "jdk" else "--version"
        if subprocess.run([str(binary), flag], env=env, cwd=stage, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180).returncode:
            raise ValueError("Prueba de versión fallida")
    write_receipt(source, tool, version, url, digest)
    return source


def manage(provider, tool, action, ui, *, quiescent):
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
            return android_packages(provider, ui, sdk, executable=binary, quiescent=quiescent)
        if not previous and any(shutil.which(name) for name in TOOLS[tool][1]):
            # A lone adb or system Java may coexist with the full managed SDK.
            ui.show(title, ["Hay herramientas parciales o incompatibles. Se conservan; el SDK completo tendrá un prefijo propio."])
    if not provider.ubuntu() or os.getuid() == 0:
        ui.show(title, ["Se requiere Ubuntu/WSL y usuario sin privilegios."])
        return False
    if (os.path.lexists(dst) or action in ("update", "remove")) and not previous:
        ui.show(title, ["SDK sin receipt administrado. Se conserva; no se reemplazan ni retiran instalaciones ajenas."])
        return False
    if tool in ("android", "gradle") and action != "remove" and not shutil.which("javac"):
        ui.show(title, ["Configura Java JDK primero."])
        return False
    if tool == "node" and previous and action in ("update", "remove"):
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
    if not quiescent():
        ui.show(title, ["Detén Local Bridge y cierra compilaciones locales antes de cambiar SDKs."])
        return False
    if not provider.owned_directory(root, create=True, private=True):
        raise PermissionError("Prefijo de SDKs inseguro")
    lock = os.open(root / ".toolchains.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError("Lock inseguro")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if receipt(provider, tool) != previous or os.path.lexists(dst) != bool(previous):
            raise ValueError("Estado del SDK cambió")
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
            version, url, digest, folder = release(tool)
            if (previous and previous["version"] == version and previous["sha256"] == digest
                    and action == "update"):
                if tool == "android":
                    return android_packages(provider, ui, dst, quiescent=quiescent)
                ui.show(title, ["Release administrada al día."])
                return True
            details = [
                "Versión: " + version, "Fuente: " + url, "SHA-256: " + digest, "Destino: " + str(dst),
                "Se verifica la release antes de sustituir el SDK; el anterior se conserva si falla la preparación."]
            if tool == "android":
                details.extend(["Lee el acuerdo Android SDK en https://developer.android.com/studio#terms-and-conditions.",
                                "Continuar confirma que aceptas ese acuerdo para descargar las herramientas.",
                                "sdkmanager solicitará por separado las licencias de componentes."])
            if not ui.confirm(("Actualizar " if previous else "Instalar ") + title, details):
                return False
            with tempfile.TemporaryDirectory(dir=root, prefix=".toolchain-") as name:
                stage = Path(name)
                source = staged_source(provider, ui, tool, stage, version, url, digest, folder)
                if not quiescent() or receipt(provider, tool) != previous:
                    return False
                # Update Android command-line tools only; keep all packages and licenses.
                if previous and tool == "android":
                    current = dst / "cmdline-tools/latest"
                    current.rename(backup)
                    try:
                        (source / "cmdline-tools/latest").rename(current)
                        os.replace(source / MARKER, dst / MARKER)
                    except BaseException:
                        if current.exists():
                            current.rename(stage / "failed")
                        backup.rename(current)
                        raise
                else:
                    if previous:
                        dst.rename(backup)
                    try:
                        source.rename(dst)
                    except BaseException:
                        if previous:
                            backup.rename(dst)
                        raise
                if backup.exists():
                    shutil.rmtree(backup)
        provider.activate_native_paths()
        if action == "remove":
            ui.show(title, ["SDK retirado. Abre otra shell y reconecta el Bridge."])
            return True
        if tool == "android":
            return android_packages(provider, ui, dst, quiescent=quiescent)
        ok, lines = observe(provider, tool)
        ui.show(title, [*lines, "Abre otra shell y reconecta el Bridge para aplicar el entorno."])
        return ok
    except (OSError, ValueError, TypeError, KeyError, StopIteration, RuntimeError, subprocess.TimeoutExpired, tarfile.TarError, zipfile.BadZipFile):
        ui.show(title, ["Operación no confirmada. Revisa el estado antes de reintentar; no se reemplazan SDKs ajenos."])
        return False
    finally:
        os.close(lock)

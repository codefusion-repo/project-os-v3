"""Unity CLI preflight and disposable Unity 6 Player builds. Run with python3 -IB."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local-bridge/src"))
from project_os_bridge.android_apk import build_tools, identity

INPUTS = ("Assets", "Packages", "ProjectSettings")
OVERLAY = Path(__file__).with_name("unity")
TARGETS = {"Linux": "StandaloneLinux64", "Android": "Android"}
MARKERS = (b"luchtar.qa", b"luchtarclock", b"luchtarqa", b"luchtar_qa", b"luchtar/ready")
# Compressed data can hide QA markers from the byte scan, even in a .bytes asset.
CONTAINER_HEADERS = (b"PK", b"\x1f\x8b", b"BZh", b"\xfd7zXZ\0", b"7z\xbc\xaf\x27\x1c",
                     b"\x28\xb5\x2f\xfd", b"\x04\x22\x4d\x18", b"Rar!\x1a\x07", b"UnityFS\0")
CONTAINER_SUFFIXES = {".zip", ".apk", ".jar", ".aar", ".aab", ".7z", ".gz", ".tar", ".tgz",
                      ".bz2", ".xz", ".zst", ".rar", ".lz4", ".unitypackage"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def cli(*args):
    result = subprocess.run(["unity", "--non-interactive", "--json", *args], capture_output=True, timeout=30)
    require(not result.returncode, "Unity CLI no disponible o sesión pendiente")
    response = json.loads(result.stdout)
    require(response["success"] is True, "Consulta Unity incompleta")
    return response["data"]


def project_version(root):
    require(all((root / name).is_dir() and not (root / name).is_symlink() for name in INPUTS), "Selecciona una sola raíz Unity")
    settings = (root / "ProjectSettings/ProjectVersion.txt").read_text()
    versions = re.findall(r"(?m)^m_EditorVersion: (6000\.\d+\.\d+[abfp]\d+)$", settings)
    require(len(versions) == 1, "Se requiere una versión exacta de Unity 6")
    return versions[0]


def preflight(root, target):
    version = project_version(root)
    host = "WSL" if "microsoft" in platform.release().lower() else platform.system()
    print(f"{host} {platform.machine()} · Editor solicitado {version}")
    require(platform.system() == "Linux", "Usa el host nativo compatible sin cambiar interoperabilidad")
    require(not (root / "Temp/UnityLockfile").exists(), "Editor ocupado. Conserva la sesión")
    licensed = cli("license", "status").get("active") is True
    print("Licencia activa" if licensed else "Licencia pendiente")
    inventory = cli("editors", "--installed")
    matches = [item for item in inventory["items"] if item["installed"] and item["version"] == version]
    require(not inventory.get("nextPage") and not inventory.get("partial") and len(matches) == 1,
            "Editor exacto ausente o ambiguo")
    editor = Path(matches[0]["location"]).expanduser()
    require(editor.is_absolute() and editor.is_file() and os.access(editor, os.X_OK), "Editor no ejecutable")
    engines = editor.parent / "Data/PlaybackEngines"
    modules = {"Linux": ["LinuxStandaloneSupport"], "Android": [
        "AndroidPlayer/SDK/platforms", "AndroidPlayer/NDK", "AndroidPlayer/OpenJDK/bin/java"]}
    for name, paths in modules.items():
        missing = [path for path in paths if not (engines / path).exists()]
        print(name + (" · faltan " + ", ".join(missing) if missing else " · presente"))
        if name == target:
            require(not missing, "Completa los módulos desde el gestor del Editor")
    require(licensed, "Activa la licencia en el host compatible")
    return editor, version


def contaminated(data):
    plain = data.lower().replace(b"\0", b"")
    return any(marker in plain for marker in MARKERS)


def check_compiler_input(path):
    # Project flags are independent of the build's extraScriptingDefines.
    suffix = path.suffix.lower()
    if suffix == ".rsp":
        flags = path.read_bytes().replace(b"\0", b"")
        require(not re.search(rb"\bLUCHTAR_QA\b", flags), "Símbolo QA en archivo de respuesta")
    elif suffix == ".asmdef":
        assembly = json.loads(path.read_bytes())
        for entry in assembly.get("versionDefines") or []:
            require(entry.get("define") != "LUCHTAR_QA", "Símbolo QA en definición de ensamblado")


def stage(root, destination, profile):
    def git(*args, **options):
        return subprocess.run(["git", "-C", root, *args], check=True, stderr=subprocess.PIPE,
                              timeout=120, **options)

    head = git("rev-parse", "HEAD", stdout=subprocess.PIPE).stdout.decode().strip()
    require(not git("status", "--porcelain", "--", *INPUTS, stdout=subprocess.PIPE).stdout,
            "Entradas locales pendientes")
    with tempfile.TemporaryFile() as archive:
        git("archive", "--format=tar", head, "--", *INPUTS, stdout=archive)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as source:
            for item in source:
                require(item.isfile() or item.isdir(), "Enlace no admitido")
                require(not contaminated(item.name.encode()) and
                        not item.name.lower().endswith((".jks", ".keystore", ".p12", ".pem", ".key")),
                        "Entrada reservada o firma privada")
                source.extract(item, destination, filter="data")
                if item.isfile():
                    check_compiler_input(destination / item.name)
    for name in ("manifest.json", "packages-lock.json"):
        dependencies = json.loads((destination / "Packages" / name).read_text())["dependencies"]
        for dep in dependencies.values():
            value = dep if isinstance(dep, str) else dep["version"]
            require(re.fullmatch(r"[0-9][0-9a-zA-Z.+-]*", value), "Dependencia sin aislar o versión no fijada")
    for settings in (destination / "ProjectSettings").glob("*.asset"):
        require(not contaminated(settings.read_bytes()), "Se encontró configuración QA persistente")
    editor_script = destination / "Assets/Editor/LuchtarPlayerBuild.cs"
    require(not editor_script.exists(), "Ruta de preparación ocupada")
    editor_script.parent.mkdir(exist_ok=True)
    shutil.copyfile(OVERLAY / "Editor/PlayerBuild.cs", editor_script)
    if profile == "qa":
        shutil.copytree(OVERLAY / "Runtime", destination / "Assets/LuchtarQA")
    return head


def digest(stream, *, clean=False):
    sha = hashlib.sha256()
    if clean:
        check_container(stream)
    tail = b""
    while block := stream.read(1024 * 1024):
        if clean:
            require(not contaminated(tail + block), "Residuo QA en Player")
            tail = block[-80:]
        sha.update(block)
    return sha.hexdigest()


def check_container(stream):
    # Compression libraries can contain the end-of-directory signature as a constant.
    if zipfile.is_zipfile(stream):
        try:
            with zipfile.ZipFile(stream):
                raise ValueError("Archivo anidado sin verificar")
        except zipfile.BadZipFile:
            pass
    stream.seek(0)
    header = stream.read(512)
    require(not header.startswith(CONTAINER_HEADERS) and header[257:262] != b"ustar"
            and Path(stream.name).suffix.lower() not in CONTAINER_SUFFIXES, "Contenedor sin verificar")
    stream.seek(0)


def package_linux(player, package, profile):
    managed = player / "Player_Data/Managed"
    qa = profile == "qa"
    require((managed / "UnityEngine.CoreModule.dll").is_file(), "Solo se verifica Linux Mono")
    adapter = managed / "Luchtar.QA.dll"
    require(adapter.is_file() == qa, "Ensamblado QA inesperado")
    if qa:
        require(b"LuchtarClock" in adapter.read_bytes() and
                b"LuchtarClock" in (player / "Player_Data/RuntimeInitializeOnLoads.json").read_bytes(),
                "Inicio del adaptador sin verificar")
    require((player / "Player").is_file() and (player / "UnityPlayer.so").is_file(), "Player incompleto")
    files = {}
    with zipfile.ZipFile(package, "x") as output:
        for path in sorted(player.rglob("*")):
            require(not path.is_symlink(), "Enlace en Player")
            if path.is_dir():
                continue
            name = path.relative_to(player).as_posix()
            require(qa or not contaminated(name.encode()), "Archivo QA inesperado")
            with path.open("rb") as stream:
                files[name] = digest(stream, clean=not qa)
            output.write(path, name)
    with zipfile.ZipFile(package) as output:
        require(output.namelist() == list(files), "Composición de paquete distinta")
        for name, expected in files.items():
            with output.open(name) as stream:
                require(digest(stream) == expected, "Contenido de paquete distinto")


def receipt(package, revision, profile, target, tools=None):
    with package.open("rb") as stream:
        result = {"revision": revision, "profile": profile, "target": target, "sha256": digest(stream)}
    if target == "Android":
        require(profile == "qa", "Android solo admite QA")
        result.update(verify_android(package, tools or build_tools()), stage="qa", platform="android", kind="apk")
        with package.open("rb") as stream:
            require(digest(stream) == result["sha256"], "APK modificado durante el análisis")
    return result


def verify(package, evidence, revision, profile, target, tools=None):
    require(evidence == receipt(package, revision, profile, target, tools), "Evidencia ausente, ajena o artefacto modificado")
    # A matching receipt can predate the current production checks.
    if target == "Linux" and profile != "qa":
        with zipfile.ZipFile(package) as archive:
            for entry in archive.infolist():
                require(not contaminated(entry.filename.encode()), "Archivo QA inesperado")
                with archive.open(entry) as member:
                    digest(member, clean=True)


def verify_android(package, tools):
    with zipfile.ZipFile(package) as apk:
        require(any(name.endswith(("/Luchtar.QA.dll", "/global-metadata.dat")) and
                    b"LuchtarClock" in apk.read(name) for name in apk.namelist()), "Adaptador ausente")
    fields, badge = identity(package, tools)
    require(fields["package"].endswith(".qa") and "application-debuggable" in badge,
            "Se requiere identidad QA depurable")
    return fields


def build(root, output, profile, target):
    require(target == "Linux" or profile == "qa", "Android solo admite QA. Usa la vía de publicación del proyecto")
    require(output.is_absolute() and not output.resolve().is_relative_to(root), "Usa una salida nueva fuera del proyecto")
    editor, version = preflight(root, target)
    output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=output) as work:
        scratch = Path(work)
        source = scratch / "source"
        revision = stage(root, source, profile)
        require(project_version(source) == version, "Cambió la versión del proyecto")
        android = target == "Android"
        player = scratch / "player"
        player.mkdir()
        binary = player / ("Player.apk" if android else "Player")
        env = dict(os.environ, LUCHTAR_PROFILE=profile, LUCHTAR_OUTPUT=str(binary))
        result = subprocess.run([editor, "-batchmode", "-nographics", "-quit", "-buildTarget", TARGETS[target],
                                 "-projectPath", source, "-executeMethod", "Luchtar.PlayerBuild.Run",
                                 "-logFile", scratch / "editor.log"], env=env, cwd=scratch, timeout=3600,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(result.returncode == 0 and binary.is_file(), "No se completó el Player")
        package = binary if android else scratch / "Player.zip"
        tools = build_tools(editor.parent / "Data/PlaybackEngines/AndroidPlayer/SDK") if android else None
        if not android:
            package_linux(player, package, profile)
        evidence = receipt(package, revision, profile, target, tools)
        package.rename(output / package.name)
        verify(output / package.name, evidence, revision, profile, target, tools)
        (output / "evidence.json").write_text(json.dumps(evidence) + "\n")


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify")
    check.add_argument("package", type=Path)
    check.add_argument("--evidence", type=Path, required=True)
    check.add_argument("--revision", required=True)
    check.add_argument("--profile", choices=("development", "qa", "release"), required=True)
    check.add_argument("--target", choices=TARGETS, required=True)
    for command in ("check", "build", "mcp"):
        sub = commands.add_parser(command)
        sub.add_argument("project", type=Path)
        if command == "build":
            sub.add_argument("--target", choices=TARGETS, required=True)
            sub.add_argument("--profile", choices=("development", "qa", "release"), required=True)
            sub.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    if options.command == "verify":
        verify(options.package, json.loads(options.evidence.read_text()), options.revision, options.profile, options.target)
        return
    root = options.project.expanduser().resolve(strict=True)
    if options.command == "build":
        build(root, options.output, options.profile, options.target)
    elif options.command == "mcp":
        project_version(root)
        os.execlp("unity", "unity", "mcp", "--project-path", str(root), "--tools", "unity-status", "--cli-tools")
    else:
        preflight(root, None)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, zipfile.BadZipFile, tarfile.TarError) as exc:
        print(str(exc) if type(exc) is ValueError else "Diagnóstico o compilación incompleta. Verifica CLI, proyecto y módulos.")
        raise SystemExit(1)

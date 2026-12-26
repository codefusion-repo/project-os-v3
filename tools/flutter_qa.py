"""Inspect a Flutter app and build isolated Flutter/Flame web variants."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile

ADAPTER = Path(__file__).resolve().with_name("flutter")
MARKERS = (b"luchtarqa", b"luchtarsemantics", b"luchtar_qa", b"luchtar_flame")
FLUTTER = ("flutter", "--no-version-check")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


def app_root(directory):
    root = directory.resolve(strict=True)
    if (root / "pubspec.yaml").is_file():
        return root
    candidates = [p.parent for p in root.glob("*/pubspec.yaml")
                  if not p.parent.is_symlink() and (p.parent / "lib").is_dir()]
    require(len(candidates) == 1, "Indica la raíz Flutter exacta")
    return candidates[0].resolve()


def select_entry(root, entry):
    require(not (root / "lib").is_symlink(), "Usa un directorio lib del proyecto")
    choices = [p.name for p in (root / "lib").glob("main*.dart")
               if re.fullmatch(r"main(?:_[a-zA-Z0-9_]+)?\.dart", p.name) and p.is_file() and not p.is_symlink()]
    if not entry:
        require(len(choices) == 1, "Elige --entry entre " + ", ".join(sorted(choices)))
        entry = choices[0]
    require(entry in choices, "Entrada Flutter ausente o inválida")
    return entry


def inspect_project(root, entry):
    require(shutil.which("flutter"), "Flutter no disponible")
    for name in ("pubspec.yaml", "pubspec.lock"):
        path = root / name
        require(path.is_file() and not path.is_symlink(), f"Falta {name} regular")
    require(not (root / "pubspec_overrides.yaml").exists(), "Resuelve los overrides antes de preparar QA")
    sdk = json.loads(subprocess.check_output([*FLUTTER, "--version", "--machine"], timeout=60))
    home = Path(sdk["flutterRoot"])
    # Use the selected SDK's YAML and semver libraries, without resolving the app.
    config = home / "packages/flutter_tools/.dart_tool/package_config.json"
    require(config.is_file(), "Falta la configuración de flutter_tools del SDK")
    result = subprocess.run([home / "bin/cache/dart-sdk/bin/dart", f"--packages={config}",
                             ADAPTER / "inspect.dart", sdk["dartSdkVersion"], sdk["flutterVersion"]],
                            cwd=root, text=True, capture_output=True, timeout=45)
    require(not result.returncode, result.stderr.strip() or "No se pudo leer el proyecto")
    flame = json.loads(result.stdout)["flame"]
    print(f"Flutter {sdk['flutterVersion']} · Dart {sdk['dartSdkVersion']} · {entry} · Flame {flame or 'ausente'}")
    return flame


def snapshot(root, dest, revision):
    repository = git(root, "rev-parse", "--show-toplevel")
    tree = revision + ":" + git(root, "rev-parse", "--show-prefix").rstrip("/")
    with tempfile.TemporaryFile() as stream:
        subprocess.run(["git", "-C", repository, "archive", "--format=tar", tree], stdout=stream, check=True)
        stream.seek(0)
        with tarfile.open(fileobj=stream) as archive:
            require(all(item.isfile() or item.isdir() for item in archive), "No se admiten enlaces en el proyecto")
            archive.extractall(dest, filter="data")
    for path in (".dart_tool", "build", "lib/luchtar_qa.dart", "lib/luchtar_flame.dart"):
        require(not (dest / path).exists(), f"Ruta reservada en el proyecto: {path}")


def inject(source, entry, flame):
    wrapper = (ADAPTER / "entry.dart.in").read_text().replace("ENTRY", entry)
    wrapper = wrapper.replace("FLAME_IMPORT", "import 'luchtar_flame.dart';" if flame else "")
    wrapper = wrapper.replace("FLAME_ATTACH", "attachFlame();" if flame else "")
    (source / "lib/luchtar_qa.dart").write_text(wrapper)
    if flame:
        shutil.copyfile(ADAPTER / "flame.dart", source / "lib/luchtar_flame.dart")


def compile_web(source, entry, flame, session):
    lock = (source / "pubspec.lock").read_bytes()
    subprocess.run([*FLUTTER, "pub", "get", "--offline", "--enforce-lockfile"], cwd=source, check=True)
    args = ["build", "web", "--release", "--no-pub", "--no-web-resources-cdn",
            "--no-wasm-dry-run", "--no-web-content-hash", "--source-maps"]
    if session:
        inject(source, entry, flame)
        entry = "luchtar_qa.dart"
        args.append("--dart-define=LUCHTAR_QA_SESSION=" + session)
    subprocess.run([*FLUTTER, *args, "--target", "lib/" + entry], cwd=source, check=True)
    require((source / "pubspec.lock").read_bytes() == lock, "Cambió el archivo de bloqueo")
    return source / "build/web"


def inspect_compilation(source, web, entry, profile, flame):
    maps = web / "main.dart.js.map"
    deps = list((source / ".dart_tool/flutter_build").glob("*/app.dill.deps"))
    require(len(deps) == 1 and maps.is_file(), "Faltan dependencias o mapa del compilador")
    sources = json.loads(maps.read_text())["sources"]
    expected = set()
    if profile == "qa":
        expected.add("luchtar_qa.dart")
        if flame:
            expected.add("luchtar_flame.dart")
    inputs = deps[0].read_text().splitlines()
    require((source / "lib" / entry).as_uri() in inputs, "Entrada ausente de las dependencias")
    for files in (inputs, sources):
        names = {Path(name).name for name in files}
        adapters = {name for name in names if name.startswith("luchtar_")}
        require(entry in names and adapters == expected, "Composición Dart inesperada")
    js = (web / "main.dart.js").read_bytes()
    require((b"luchtarSemantics" in js) == (profile == "qa"), "Entrada QA inesperada")
    require((b"luchtarQA" in js) == (profile == "qa" and bool(flame)), "Control de juego inesperado")
    maps.unlink()  # Keep local source paths outside the delivered directory.


def web_digest(web, profile):
    require(web.is_dir() and not web.is_symlink(), "Directorio web inválido")
    for name in ("index.html", "flutter_bootstrap.js", "main.dart.js", "manifest.json"):
        require((web / name).is_file(), "Build web incompleto")
    digest = hashlib.sha256()
    for path in sorted(web.rglob("*")):
        require(not path.is_symlink(), "Enlace en el artefacto")
        if path.is_dir():
            continue
        require(path.is_file(), "Recurso web no regular")
        name = path.relative_to(web).as_posix().encode()
        data = path.read_bytes()
        if profile == "release":
            require(not data.startswith((b"PK\x03\x04", b"\x1f\x8b", b"BZh", b"7z\xbc\xaf", b"\xfd7zXZ")),
                    "Contenedor sin inspeccionar en producción")
            lower = data.lower()
            require(not any(m in lower or m in name.lower() for m in MARKERS), "Recurso QA en producción")
        digest.update(name + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def receipt(web, revision, entry, profile):
    return {"platform": "web", "revision": revision, "entry": entry, "profile": profile,
            "sha256": web_digest(web, profile)}


def verify(web, evidence, revision, entry, profile):
    require(receipt(web, revision, entry, profile) == evidence, "Evidencia ausente o artefacto distinto")


def build(root, entry, profile, output):
    require(not output.is_relative_to(root) and not output.exists(), "Elige una salida externa nueva")
    require(not (root / "pubspec_overrides.yaml").exists(), "No se admiten overrides locales")
    require(not git(root, "status", "--porcelain", "--", "."), "El proyecto debe estar limpio")
    revision = git(root, "rev-parse", "HEAD")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="flutter-") as work:
        source = Path(work) / "source"
        snapshot(root, source, revision)
        flame = inspect_project(source, select_entry(source, entry))
        session = secrets.token_hex(16) if profile == "qa" else ""
        web = compile_web(source, entry, flame, session)
        inspect_compilation(source, web, entry, profile, flame)
        evidence = receipt(web, revision, entry, profile)
        stage = Path(work) / "result"
        stage.mkdir(mode=0o700)
        (stage / "evidence.json").write_text(json.dumps(evidence) + "\n")
        if session and flame:
            (stage / "session").write_text(session)
        web.rename(stage / "web")
        stage.rename(output)
    print(f"Web {profile} · {revision} · SHA-256 {evidence['sha256']}")


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    package = commands.add_parser("build")
    audit = commands.add_parser("verify")
    for command in (check, package, audit):
        command.add_argument("path", type=Path)
        command.add_argument("--entry", required=command is audit)
    for command in (package, audit):
        command.add_argument("--profile", choices=("qa", "release"), required=True)
    package.add_argument("--output", type=Path, required=True)
    audit.add_argument("--revision", required=True)
    audit.add_argument("--evidence", type=Path, required=True)
    options = parser.parse_args()
    if options.command == "verify":
        verify(options.path, json.loads(options.evidence.read_text()), options.revision,
               options.entry, options.profile)
        print("Artefacto web verificado")
        return
    root = app_root(options.path)
    entry = select_entry(root, options.entry)
    if options.command == "check":
        inspect_project(root, entry)
    else:
        build(root, entry, options.profile, options.output.expanduser().resolve())


if __name__ == "__main__":
    try:
        main()
    except subprocess.SubprocessError as error:
        raise SystemExit("Falló Git o Flutter. Revisa el diagnóstico del Job.") from error
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(f"Flutter QA: {error}") from None

"""Prepare an authorized, disposable Expo Android build or verify one offline."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from expo_android import channel
from expo_artifacts import evidence, local_path, read_policy, require

LOCKS = {"package-lock.json": "npm", "yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm",
         "bun.lock": "bun", "bun.lockb": "bun", "npm-shrinkwrap.json": "npm"}
DYNAMIC = ("app.config.js", "app.config.ts")


def read(root, name):
    return json.loads(local_path(root, name).read_text())


def is_app(path):
    return (path / "package.json").is_file() and any(
        (path / name).is_file() for name in (*DYNAMIC, "app.json", "app.config.json"))


def find_app(path):
    root = path.resolve(strict=True)
    if is_app(root):
        return root
    apps = [p for p in root.iterdir() if p.name != "node_modules" and not p.is_symlink() and is_app(p)]
    require(len(apps) == 1, "Selecciona una única aplicación Expo")
    return apps[0]


def inspect_project(root):
    package = read(root, "package.json")
    locks = [name for name in LOCKS if (root / name).exists()]
    require(len(locks) == 1, "Falta el lock o hay varios gestores")
    lock = locks[0]
    manager = LOCKS[lock]
    require(package.get("packageManager", manager).split("@")[0] == manager,
            "El gestor declarado contradice el lock")
    require(lock == "package-lock.json" and "workspaces" not in package,
            f"Se detectó {manager} con {lock}. Usa una app npm independiente")
    packages = read(root, lock)["packages"]
    versions = {}
    for name in ("expo", "react-native"):
        constraint = package["dependencies"][name]
        require(packages[""]["dependencies"][name] == constraint, "Dependencia pendiente de resolver")
        versions[name] = packages["node_modules/" + name]["version"]
    profiles = read(root, "eas.json")["build"] if (root / "eas.json").exists() else {}
    dynamic = [name for name in DYNAMIC if (root / name).exists()]
    require(len(dynamic) < 2, "Configuración dinámica ambigua")
    if not dynamic:
        require(sum((root / name).exists() for name in ("app.config.json", "app.json")) == 1,
                "Configuración estática ambigua")
    return versions, profiles, bool(dynamic)


def profile_env(profiles, target):
    profile = profiles[target["profile"]] if profiles else {"env": target.get("env", {})}
    require(not profile.get("extends") and not profile.get("developmentClient")
            and not profile.get("environment"), "No se pueden reproducir los perfiles heredados o remotos")
    values = profile.get("env", {})
    if "env" in target:
        require(values == target["env"], "Variables distintas de la política")
    for key, value in values.items():
        require(re.fullmatch(r"APP_VARIANT|EXPO_PUBLIC_[A-Z0-9_]+", key) and isinstance(value, str),
                "Usa solo variables públicas de variante")
    if profiles and target["updates"]:
        require(profile.get("channel") == target["updates"]["channel"], "Canal de perfil incorrecto")
    return values


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


def snapshot(root, work, revision):
    source = work / "app"
    prefix = git(root, "rev-parse", "--show-prefix").rstrip("/")
    with tempfile.TemporaryFile() as stream:
        subprocess.run(["git", "-C", root, "archive", "--format=tar", revision + ":" + prefix],
                       stdout=stream, check=True)
        stream.seek(0)
        with tarfile.open(fileobj=stream) as archive:
            require(all(item.isfile() or item.isdir() for item in archive), "No se admiten enlaces")
            archive.extractall(source, filter="data")
    require(not (source / "node_modules").exists(), "Dependencias vendorizadas no compatibles")
    return source


def run(source, env, *command):
    # Config and build scripts can print credentials. Return only the selected evidence.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(command, cwd=source, env=env, stdout=output, stderr=subprocess.DEVNULL)
        require(result.returncode == 0, f"Falló {Path(command[0]).name} {command[1]} ({result.returncode})")
        if command[1] == "config":
            output.seek(0)
            return json.load(output)


def prepare_static_qa(source, package):
    candidates = [name for name in ("app.json", "app.config.json") if (source / name).exists()]
    name, = candidates
    manifest = read(source, name)
    config = manifest.get("expo", manifest)
    config.setdefault("android", {})["package"] = package
    (source / name).write_text(json.dumps(manifest))


def resolve(source, target, env, *, qa=False):
    versions, profiles, dynamic = inspect_project(source)
    env.update(profile_env(profiles, target))
    if not dynamic and qa:
        prepare_static_qa(source, target["package"])
    run(source, env, "npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund")
    supported = read(source, "node_modules/expo/bundledNativeModules.json")["react-native"]
    require(versions["react-native"] == supported, "React Native distinto de la versión fijada por Expo")
    config = run(source, env, source / "node_modules/.bin/expo", "config", "--type", "public", "--json")
    require(config["android"]["package"] == target["package"], "Identificador Android cruzado")
    updates = config.get("updates", {})
    if target["updates"] is None:
        require(not updates.get("url") and not (source / "node_modules/expo-updates").exists(),
                "Cliente o destino de actualizaciones no previsto")
    else:
        route = target["updates"]
        require(updates.get("enabled", True) is True and updates.get("url") == route["url"]
                and config.get("runtimeVersion") == route["runtimeVersion"], "Runtime o URL inesperados")
        require((source / "node_modules/expo-updates/package.json").is_file(), "Falta expo-updates")
        require(channel(updates.get("requestHeaders")) == route["channel"], "Canal resuelto incorrecto")


def build(root, options, policy):
    target = policy[options.stage]
    output = options.output.resolve()
    require(not output.exists() and not output.is_relative_to(root), "Elige una carpeta externa nueva")
    require(not git(root, "status", "--porcelain", "--", "."), "Selecciona una revisión limpia")
    revision = git(root, "rev-parse", "HEAD")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="expo-") as folder:
        work = Path(folder)
        source = snapshot(root, work, revision)
        lock = source / "package-lock.json"
        before = lock.read_bytes()
        require(target["script"] in read(source, "package.json")["scripts"], "Falta el script de compilación")
        require(not (source / target["apk"]).exists(), "Salida APK preexistente")
        env = {k: os.environ[k] for k in ("PATH", "JAVA_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT",
                                         "LANG") if k in os.environ}
        env.update(HOME=folder, TMPDIR=folder, GRADLE_USER_HOME=str(work / "gradle"),
                   npm_config_cache=str(Path.home() / ".npm"), CI="1", EXPO_NO_TELEMETRY="1",
                   EXPO_NO_DOTENV="1", EXPO_OFFLINE="1")
        resolve(source, target, env, qa=options.stage == "qa")
        if options.signing_file:
            env["LUCHTAR_SIGNING_FILE"] = str(options.signing_file.resolve(strict=True))
        run(source, env, "npm", "run", target["script"])
        require(before == lock.read_bytes(), "El build cambió el lock")
        result = work / "result"
        result.mkdir(mode=0o700)
        apk = result / "app.apk"
        shutil.copyfile(local_path(source, target["apk"]), apk)
        receipt = evidence(apk, policy, options.stage, revision, options.tools)
        (result / "evidence.json").write_text(json.dumps(receipt) + "\n")
        result.rename(output)
        return receipt


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("check")
    package = commands.add_parser("build")
    verify = commands.add_parser("verify")
    inspect_update = commands.add_parser("inspect-update")
    update = commands.add_parser("verify-update")
    for command in (check, package, verify, inspect_update, update):
        command.add_argument("path", type=Path)
        if command is not check:
            command.add_argument("--policy", type=Path, required=True)
            command.add_argument("--stage", choices=("qa", "release"), required=True)
    for command in (package, verify):
        command.add_argument("--tools", type=Path, required=True, help="Android SDK build-tools")
    for command in (verify, inspect_update, update):
        command.add_argument("--revision", required=True)
    for command in (verify, update):
        command.add_argument("--evidence", type=Path, required=True)
    package.add_argument("--output", type=Path, required=True)
    package.add_argument("--signing-file", type=Path)
    options = parser.parse_args()
    if options.action == "check":
        versions, profiles, dynamic = inspect_project(find_app(options.path))
        print(f"Expo {versions['expo']} · React Native {versions['react-native']} · npm/package-lock.json")
        print("Configuración", "dinámica sin ejecutar" if dynamic else "estática",
              "· perfiles", ", ".join(sorted(profiles)) or "locales sin EAS")
        print("Diagnóstico de fuentes. No acredita un build nativo.")
        return
    policy = read_policy(options.policy)
    if options.action == "build":
        receipt = build(find_app(options.path), options, policy)
    else:
        require(not options.path.is_symlink(), "Artefacto enlazado")
        receipt = evidence(options.path.resolve(), policy, options.stage, options.revision,
                           getattr(options, "tools", None))
        if options.action != "inspect-update":
            expected = json.loads(options.evidence.read_text())
            require(expected == receipt, "Evidencia incompleta o artefacto diferente")
    print(json.dumps(receipt))


if __name__ == "__main__":
    from zipfile import BadZipFile
    try:
        main()
    except (OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, BadZipFile) as error:
        raise SystemExit(f"Expo QA: revisa archivos, dependencias y herramientas ({type(error).__name__})") from None
    except ValueError as error:
        raise SystemExit(f"Expo QA: {error}") from None

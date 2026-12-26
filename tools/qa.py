"""Resolve a QA project without evaluating its application code."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local-bridge/src"))
import expo_qa
import flutter_qa
import unity_qa
from project_os_bridge.qa import Project


# Generated trees can contain whole copies of a project.
SKIP = {".git", ".venv", ".gradle", ".dart_tool", ".expo", "node_modules", "build",
        "dist", "Library", "Temp", "Pods", "vendor"}


def _candidates(directory, exact):
    def fail(error):
        raise error

    for path, dirs, files in os.walk(directory, onerror=fail):
        root = Path(path)
        dirs[:] = [d for d in dirs if d not in SKIP and not (root / d).is_symlink()]
        if set(unity_qa.INPUTS) <= set(dirs):
            yield root, "unity"
        if "pubspec.yaml" in files and "lib" in dirs and any((root / "lib").glob("main*.dart")):
            yield root, "flutter"
        if expo_qa.is_app(root) and "expo" in expo_qa.read(root, "package.json").get("dependencies", {}):
            yield root, "expo"
        if exact:
            return


def _expo_profile(root, policy):
    versions, profiles, _ = expo_qa.inspect_project(root)
    if not all(versions.values()):
        raise ValueError("Faltan las versiones de Expo o React Native")
    if policy:
        target = expo_qa.read_policy(policy)["qa"]
    else:
        if profiles and "qa" not in profiles:
            raise ValueError("Indica --policy para identificar el perfil de QA")
        target = {"profile": "qa", "updates": None}
    expo_qa.profile_env(profiles, target)
    return target["profile"]


def discover(directory, *, entry=None, policy=None, exact=False):
    """Require an exact app path when a workspace contains several candidates."""
    candidates = _candidates(directory.resolve(strict=True), exact)
    first = next(candidates, None)
    if not first:
        raise ValueError("No se encontró una aplicación compatible")
    if next(candidates, None):
        raise ValueError("Varias aplicaciones o tecnologías. Indica la raíz con --exact")
    root, adapter = first
    if (entry and adapter != "flutter") or (policy and adapter != "expo"):
        raise ValueError("La selección de variante no corresponde al proyecto")
    if adapter == "expo":
        return Project(root, adapter, _expo_profile(root, policy))
    if adapter == "unity":
        if (root / "ProjectSettings/ProjectVersion.txt").is_symlink():
            raise ValueError("Usa la versión de Unity del proyecto seleccionado")
        unity_qa.project_version(root)
    else:
        entry = flutter_qa.select_entry(root, entry)
        if flutter_qa.inspect_project(root, entry, report=False):
            adapter = "flame"
    return Project(root, adapter, "qa", entry)


def main():
    parser = argparse.ArgumentParser(description="Detectar proyecto de QA sin compilar ni instalar")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--exact", action="store_true", help="Inspeccionar solo la raíz indicada")
    parser.add_argument("--entry", help="Entrada Flutter o Flame")
    parser.add_argument("--policy", type=Path, help="Política de perfiles Expo")
    args = parser.parse_args()
    try:
        project = discover(args.directory, entry=args.entry, policy=args.policy, exact=args.exact)
    except (OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, json.JSONDecodeError):
        parser.error("Revisa la raíz, las dependencias, la política y las herramientas del proyecto")
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps({"root": str(project.root.relative_to(args.directory.resolve())),
                      "adapter": project.adapter, "profile": project.profile, "entry": project.entry}))


if __name__ == "__main__":
    main()

"""Owner-local enrollment for the existing supervised Bridge instance."""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import warnings
import sys
import tempfile
from contextlib import contextmanager
from getpass import getpass, GetPassWarning
from pathlib import Path

from .core import Jobs, Policy, now
from .github_operational import FLAG, registry_entries, read_project_binding
from .infisical import BINDINGS, ENROLLMENT, InfisicalBindings, InfisicalClient, reader_credential
from .lifecycle import exclusive_lifecycle, prepared_unit, snapshot
from .maintenance import FLAG as MAINTENANCE, private_bytes, sync_dir
from .maintenance_guard import require_no_installation
from .notifications import config as resend_config, validate_config
from .observability import list_authorized
from .project_enrollment import update_runtime
from .remote_wsl import MANIFEST, read_manifest
from .setup_instance import enable_remote_wsl
from .workos_auth import load_config, private_directory, private_file
from .workspace_jobs import (
    SUPERVISED_EXECUTION, SUPERVISED_GRANTS, WORKSPACE_OPS, SupervisedWorkspacePolicy,
)
from .workspace_profiles import CODEX_PROFILE, PROFILES, QA_PROFILES, qa_plan
from .wsl_enrollment_v1 import raw_config

BROWSER = "allow-authenticated-probe"
DIAGNOSTICS = "allow-operational-diagnostics"
INSTANCE_FLAGS = {"browser": BROWSER, "diagnostics": DIAGNOSTICS, "maintenance": MAINTENANCE}
INSTALLATION_FLAGS = {"browser": BROWSER, "github": FLAG, "admin": MANIFEST,
                      "diagnostics": DIAGNOSTICS, "maintenance": MAINTENANCE}
EXECUTE = {"workspace_prepare", "workspace_materialize", "workspace_execute"}
GROUPS = {
    "prepare": {"workspace_prepare", "workspace_context", "workspace_materialize"},
    "git-read": {"workspace_prepare", "workspace_git_read"},
    "git-fetch": {"workspace_prepare", "workspace_git_fetch"},
    "dirty": {"workspace_prepare", "workspace_context", "workspace_dirty_context"},
    "changes": {"workspace_prepare", "workspace_materialize", "workspace_change"},
    "infisical-read": {"infisical_read"},
    "infisical-enroll": {"infisical_enroll", "infisical_use"},
    "infisical-create": {"infisical_create"},
    "infisical-write": {"infisical_public_write"},
    "drive-delivery": {"workspace_delivery"},
    **{profile: EXECUTE | {profile} for profile in (*PROFILES, CODEX_PROFILE)},
}


def write_private(path, old, data, limit=65536):
    """Compare then replace within the existing owner-local lifecycle lock."""
    if old is not None and json.loads(old) == data:
        return False
    payload = (json.dumps(data, indent=2) + "\n").encode()
    if len(payload) > limit:
        raise ValueError("CONFIG_CAPACITY")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".enrollment-", delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            current, _ = raw_config(path, limit, missing=True)
            if old != current:
                raise PermissionError("CONFIG_CHANGED")
            os.replace(pending, path)
            sync_dir(path.parent)
        finally:
            pending.unlink(missing_ok=True)
    return True


@contextmanager
def local_change(root):
    unit = prepared_unit(root)
    private_directory(root / "state")
    with exclusive_lifecycle():
        require_no_installation(Path(sys.executable))
        state = snapshot(unit)
        if state["pending_job"] or state["active"] not in {"active", "inactive"}:
            raise RuntimeError("BRIDGE_LIFECYCLE_BUSY")
        yield root / "state"


def service_operation(root, action):
    """Owner-local control of the exact unit; serialize with dispatch and admission."""
    from contextlib import closing
    from .lifecycle import operate
    from .maintenance import Maintenance
    from .worker import exclusive_worker
    unit = prepared_unit(root)
    if action not in {"start", "stop", "restart"}:
        raise ValueError("INVALID_SERVICE_OPERATION")
    maintenance = Maintenance(root, Path(sys.executable).parent.parent.parent.parent)
    with exclusive_lifecycle(), maintenance.locked():
        require_no_installation(Path(sys.executable))
        before = snapshot(unit)
        if before["pending_job"] or before["active"] in {"activating", "deactivating"}:
            raise RuntimeError("BRIDGE_LIFECYCLE_BUSY")
        record = maintenance.current()
        if record and record["state"] not in {"SUCCEEDED", "BLOCKED"}:
            raise RuntimeError("BRIDGE_MAINTENANCE_BUSY")
        if action == "restart" or (action == "stop" and before["active"] == "active"):
            jobs = Jobs(root / "state", Policy([]), read_only=True)
            # Prevent claims and new durable submissions between idle check and stop.
            with exclusive_worker(jobs), closing(sqlite3.connect(jobs.db, timeout=1)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                maintenance.idle_jobs(allow_unresolved_effects=action == "stop")
                if before["active"] == "active":
                    operate(unit, "stop")
        if action in {"start", "restart"}:
            current = snapshot(unit)
            if not current["linked"]:
                operate(unit, "link")
            if current["active"] == "failed":
                operate(unit, "reset-failed")
            operate(unit, "start")
        elif action != "stop":
            raise ValueError("INVALID_SERVICE_OPERATION")
        return snapshot(unit)


def marker(path, enabled, *, manifest=False):
    if os.path.lexists(path):
        if manifest:
            read_manifest(path)
        else:
            private_bytes(path, 0)
        if not enabled:
            path.unlink()
            sync_dir(path.parent)
        return not enabled
    if not enabled:
        return False
    if manifest:
        raise ValueError("USE_REVIEWED_WSL_ENROLLMENT")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    sync_dir(path.parent)
    return True


def installation_selection(root):
    return {name for name, filename in INSTALLATION_FLAGS.items()
            if marker_present(root / "state" / filename)}


def installation(root, capability, enabled, *, expected=None):
    def check():
        if expected is not None and installation_selection(root) != set(expected):
            raise PermissionError("INSTALLATION_PERMISSIONS_CHANGED")
    if capability == "admin" and enabled:
        return enable_remote_wsl(root, check=check)
    with local_change(root) as state:
        check()
        if enabled and capability in {"browser", "github", "maintenance", "diagnostics"}:
            require_https(root, state)
            if capability == "github":
                registry_entries(root / "service/runtime.json")
        check()
        return marker(state / INSTALLATION_FLAGS[capability], enabled, manifest=capability == "admin")


def apply_installation(root, selected, expected, *, start=False, wait_seconds=30):
    """One confirmed selection, with independent and verified outcomes."""
    import time
    selected, expected = set(selected), set(expected)
    if not (selected | expected) <= INSTALLATION_FLAGS.keys():
        raise ValueError("INVALID_INSTALLATION_SELECTION")
    if installation_selection(root) != expected:
        raise PermissionError("INSTALLATION_PERMISSIONS_CHANGED")
    outcomes = {}
    if start:
        service_operation(root, "start")
    if selected - expected:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                require_https(root, root / "state")
                break
            except OPERATION_ERRORS:
                if time.monotonic() >= deadline:
                    break
                time.sleep(min(1, max(0, deadline - time.monotonic())))
    for name in (*[n for n in reversed(INSTALLATION_FLAGS) if n in expected - selected],
                 *[n for n in INSTALLATION_FLAGS if n in selected - expected]):
        if installation_selection(root) != expected:
            raise PermissionError("INSTALLATION_PERMISSIONS_CHANGED")
        try:
            if name == "admin" and name in selected:
                require_https(root, root / "state")
            installation(root, name, name in selected, expected=expected)
            expected.symmetric_difference_update({name})
            if installation_selection(root) != expected:
                raise PermissionError("INSTALLATION_PERMISSIONS_CHANGED")
            outcomes[name] = "guardado" if name in selected else "revocado"
        except OPERATION_ERRORS as exc:
            outcomes[name] = "pendiente · " + category(exc)
            if installation_selection(root) != expected:
                raise PermissionError("INSTALLATION_PERMISSIONS_CHANGED") from None
    actual = installation_selection(root)
    for name in INSTALLATION_FLAGS:
        outcomes.setdefault(name, "autorizado" if name in actual else "omitido")
        if (name in actual) != (name in selected):
            outcomes[name] = "pendiente · " + outcomes[name]
    return outcomes


def change_grants(current, selected, enable):
    chosen = set().union(*(GROUPS[name] for name in selected))
    if enable:
        return current | chosen
    remove = set(selected) & {*PROFILES, CODEX_PROFILE}
    for name in set(selected) - {*PROFILES, CODEX_PROFILE}:
        remove.update(GROUPS[name] - {"workspace_prepare", "workspace_materialize"})
    if "prepare" in selected:
        remove.update({"workspace_prepare", "workspace_materialize", "workspace_execute",
                       "workspace_dirty_context", "workspace_git_read", "workspace_git_fetch",
                       "workspace_change", "workspace_delivery", *PROFILES, CODEX_PROFILE})
    remaining = current - remove
    if not remaining & {*PROFILES, CODEX_PROFILE}:
        remaining.discard("workspace_execute")
    return remaining


def project_file(checkout, relative, *, limit=1024 * 1024):
    """Bounded static project metadata; never execute config or follow links."""
    file = checkout / relative
    if file.resolve(strict=True) != file:
        raise PermissionError("PROJECT_METADATA_UNSAFE")
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        import stat
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("PROJECT_METADATA_UNAVAILABLE")
        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit or len(data) != info.st_size:
            raise ValueError("PROJECT_METADATA_CHANGED")
        after = os.fstat(fd)
        current = file.lstat()
        stamp = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if stamp(info) != stamp(after) or stamp(after) != stamp(current):
            raise ValueError("PROJECT_METADATA_CHANGED")
        return data.decode("utf-8")
    finally:
        os.close(fd)


def expo_manifest(checkout):
    manifest = json.loads(project_file(checkout, "package.json"))
    if not isinstance(manifest, dict) or not any(
            isinstance(manifest.get(key), dict) and "expo" in manifest[key]
            for key in ("dependencies", "devDependencies")):
        raise ValueError("EXPO_PROJECT_REQUIRED")
    return manifest


def profile_requirements(checkout, profile):
    from .workspace_profiles import profile_for
    for name in profile_for(profile).required:
        file = checkout / name
        if not file.is_file() or file.resolve(strict=True) != file:
            raise ValueError("PROFILE_INPUT_MISSING")
    if profile.startswith("flutter-"):
        if not re.search(r"(?m)^\s*sdk:\s*flutter\s*(?:#.*)?$", project_file(checkout, "pubspec.yaml")):
            raise ValueError("FLUTTER_PROJECT_REQUIRED")
    if profile.startswith("expo-"):
        manifest = expo_manifest(checkout)
        script = {"expo-test": "test", "expo-typecheck": "typecheck"}.get(profile)
        scripts = manifest.get("scripts", {})
        if script and (not isinstance(scripts, dict) or not isinstance(scripts.get(script), str)
                       or not scripts[script].strip()):
            raise ValueError("EXPO_SCRIPT_REQUIRED")
        if profile == "expo-apk-debug" and not (checkout / "android/gradlew").is_file():
            raise ValueError("EXPO_NATIVE_WRAPPER_REQUIRED")


def qa_metadata(checkout, profile):
    package = None
    native = "native"
    if profile == "expo-apk-qa":
        manifest = expo_manifest(checkout)
        try:
            app = json.loads(project_file(checkout, "app.json"))
            package = app.get("expo", {}).get("android", {}).get("package")
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        if not (checkout / "android/gradlew").is_file():
            scripts = manifest.get("scripts", {})
            native = "managed-script" if isinstance(scripts, dict) and scripts.get("prebuild") else "managed-expo"
    packages = set()
    for name in ("android/app/build.gradle", "android/app/build.gradle.kts"):
        try:
            content = project_file(checkout, name)
        except FileNotFoundError:
            continue
        packages.update(re.findall(r"""(?m)^\s*applicationId\s*(?:=\s*)?["']([A-Za-z0-9_.]+)["']\s*$""", content))
    if package:
        packages.add(package)
    if len(packages) != 1:
        package = None
    else:
        package = next(iter(packages))
    return package, native


def configure_profiles(state, alias, repository_id, selected, checkout, *, preview=False):
    from .android_qa import AndroidQATools, QASignerBinding
    from .execution import _environment
    from .workspace_jobs import project_toolchain

    profiles = set(selected) & {*PROFILES, CODEX_PROFILE}
    if not profiles:
        return False
    path = state / SUPERVISED_EXECUTION
    raw, data = raw_config(path, 65536, missing=True)
    for profile in sorted(profiles):
        existing = data.get(alias, {}).get(profile, {})
        if profile in QA_PROFILES and existing and existing.get("repository_id") != repository_id:
            raise PermissionError("QA_REPOSITORY_BINDING_REQUIRED")
        profile_requirements(checkout, profile)
        choices = [per_project[profile]["toolchain"] for key, per_project in data.items()
                   if key != "$toolchains" and "toolchain" in per_project.get(profile, {})]
        known = project_toolchain(data, profile, existing)
        if known is None and choices:
            if any(choice != choices[0] for choice in choices):
                raise ValueError("TOOLCHAIN_AMBIGUOUS")
            known = choices[0]
        required = ("codex",) if profile == CODEX_PROFILE else (
            ("flutter",) if profile.startswith("flutter-") else ("node", "npm"))
        environment = known or discover_toolchain(required, checkout, android=profile in QA_PROFILES or "apk" in profile)
        _environment(environment)
        for tool in required:
            executable = shutil.which(tool, path=environment["PATH"])
            if not executable or Path(executable).resolve(strict=True).is_relative_to(checkout):
                raise ValueError("TOOLCHAIN_MISSING")
        if "apk" in profile:
            java = environment.get("JAVA_HOME")
            sdk = environment.get("ANDROID_SDK_ROOT", environment.get("ANDROID_HOME"))
            if not java or not sdk or not (Path(java) / "bin/java").is_file() or not (Path(sdk) / "platforms").is_dir():
                raise ValueError("ANDROID_SDK_OR_JAVA_MISSING")
        if preview and profile == CODEX_PROFILE:
            result = subprocess.run([shutil.which("codex", path=environment["PATH"]), "login", "status"],
                env=_environment(environment), cwd=state, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False)
            if result.returncode:
                raise ValueError("CODEX_SESSION_UNVERIFIED")
        if known is None:
            data.setdefault("$toolchains", {})[profile] = environment
        if profile in QA_PROFILES and not {"qa", "qa_signing"} <= set(existing):
            java = environment.get("JAVA_HOME")
            sdk = environment.get("ANDROID_SDK_ROOT", environment.get("ANDROID_HOME"))
            tools = sdk_build_tools(sdk)
            if not java or not tools:
                raise ValueError("ANDROID_SIGNING_TOOLS_MISSING")
            AndroidQATools(java, tools)
            package, native = qa_metadata(checkout, profile)
            if not package:
                if preview:
                    raise ValueError("QA_PACKAGE_METADATA_REQUIRED")
                package = input("Identificador Android de la app QA: ").strip()
            qa = {"native": native} if profile == "expo-apk-qa" else {}
            signer = {"package": package, "java_home": java, "build_tools": str(tools)}
            QASignerBinding(signer)
            qa_plan(profile, qa)
            data.setdefault(alias, {})[profile] = {**existing, "qa": qa, "qa_signing": signer,
                                                            "repository_id": repository_id}
        elif profile in QA_PROFILES:
            QASignerBinding(existing["qa_signing"])
            qa_plan(profile, existing["qa"])
    return False if preview else write_private(path, raw, data)


def sdk_build_tools(sdk):
    if not sdk:
        return None
    candidates = []
    for child in (Path(sdk) / "build-tools").iterdir():
        if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", child.name):
            candidates.append(child)
    return max(candidates, key=lambda path: tuple(map(int, path.name.split("."))), default=None)


def discover_toolchain(required, checkout, *, android):
    paths = []
    for tool in required:
        found = shutil.which(tool)
        if not found:
            raise ValueError("TOOLCHAIN_MISSING")
        executable = Path(found).resolve(strict=True)
        if executable.is_relative_to(checkout):
            raise PermissionError("TOOLCHAIN_INSIDE_PROJECT")
        paths.append(str(Path(found).absolute().parent))
    environment = {"PATH": os.pathsep.join(dict.fromkeys([*paths, "/usr/bin", "/bin"]))}
    if android:
        java = os.environ.get("JAVA_HOME") or (
            str(Path(shutil.which("java")).resolve().parent.parent) if shutil.which("java") else "")
        sdk = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
        if not java or not sdk or not (Path(sdk) / "platforms").is_dir():
            raise ValueError("ANDROID_SDK_OR_JAVA_MISSING")
        for key, value in (("JAVA_HOME", java), ("ANDROID_HOME", sdk), ("ANDROID_SDK_ROOT", sdk)):
            path = Path(value).resolve(strict=True)
            if path.is_relative_to(checkout):
                raise PermissionError("TOOLCHAIN_INSIDE_PROJECT")
            environment[key] = str(path)
    return environment


def eligible_project_groups(root, checkout, alias, repository, repository_id):
    from .methodology import checkout as verify_checkout
    from .project_enrollment import repository_identity
    from .infisical import PROFILE_FOLDERS, PUBLIC_PROFILES
    verify_checkout(checkout, repository)
    if repository_identity(root, repository) != repository_id:
        raise PermissionError("GITHUB_REPOSITORY_ID_CHANGED")
    status = local_status(root)
    state = root / "state"
    selected = {"prepare", "git-read", "git-fetch", "dirty", "changes"}
    for profile in (*PROFILES, CODEX_PROFILE):
        try:
            configure_profiles(state, alias, repository_id, [profile], checkout, preview=True)
        except OPERATION_ERRORS:
            continue
        selected.add(profile)
    if status.get("infisical", {}).get("reader_configured"):
        try:
            if verify_infisical(root)["authenticated"]:
                selected.add("infisical-read")
                if selected & PROFILE_FOLDERS.keys():
                    selected.update({"infisical-enroll", "infisical-create"})
                if selected & PUBLIC_PROFILES:
                    selected.add("infisical-write")
        except OPERATION_ERRORS:
            pass
    if status.get("drive", {}).get("credential_present") and selected & QA_PROFILES:
        try:
            verify_drive(state)
            selected.add("drive-delivery")
        except OPERATION_ERRORS:
            pass
    resend = status.get("resend", {})
    if resend.get("configured") and resend.get("authorized_recipients") == 1:
        selected.add("notifications")
    return sorted(selected)


def configure_codex_toolchain(root):
    """Bind the installed Codex CLI to the Bridge without a project or execution grant."""
    from .execution import _environment
    from .workspace_jobs import default_toolchain
    with local_change(root) as state:
        path = state / SUPERVISED_EXECUTION
        raw, data = raw_config(path, 65536, missing=True)
        current = default_toolchain(data, CODEX_PROFILE)
        if current is not None:
            if not shutil.which("codex", path=_environment(current)["PATH"]):
                raise ValueError("CONFIGURED_CODEX_TOOLCHAIN_UNAVAILABLE")
            toolchain = dict(current)
        else:
            configured = any(CODEX_PROFILE in profiles for alias, profiles in data.items() if alias != "$toolchains")
            if configured:
                raise ValueError("CODEX_TOOLCHAIN_AMBIGUOUS")
            toolchain = discover_toolchain(("codex",), root, android=False)
        # Match the native CLI config/auth home selected by the operator.
        if os.environ.get("CODEX_HOME"):
            toolchain["CODEX_HOME"] = str(Path(os.environ["CODEX_HOME"]).expanduser().resolve())
        _environment(toolchain)
        data.setdefault("$toolchains", {})[CODEX_PROFILE] = toolchain
        return write_private(path, raw, data)


def project_change(root, alias, selected, enabled, *, retain=(), expected=None):
    with local_change(root) as state:
        entries = registry_entries(root / "service/runtime.json")
        entry = entries.get(alias)
        if entry is None:
            raise PermissionError("REGISTER_PROJECT_FIRST")
        file = Path(entry["config"])
        if enabled:
            from .methodology import checkout
            if read_project_binding(file) != (alias, entry["repository"], entry["repository_id"]):
                raise PermissionError("PROJECT_BINDING_MISMATCH")
            checkout(file.parent.parent, entry["repository"])
        path = state / SUPERVISED_GRANTS
        raw, data = raw_config(path, 65536, missing=True)
        validate_grants(data)
        current = set(data.get(alias, []))
        if expected is not None and current != set(expected):
            raise PermissionError("PROJECT_PERMISSIONS_CHANGED")
        if set(selected) & set(retain) or (retain and enabled):
            raise ValueError("INVALID_PERMISSION_SELECTION")
        updated = change_grants(current, selected, enabled)
        # Preserve shared prerequisites only if they already existed and the
        # user explicitly retained a group; never grant through revocation.
        if retain:
            shared = set().union(*(GROUPS[name] for name in retain))
            updated |= current & shared
        changed = False
        if enabled:
            if any(name.startswith("infisical-") for name in selected):
                if not os.path.lexists(state / BINDINGS):
                    raise ValueError("INFISICAL_POLICY_REQUIRED")
                bindings = InfisicalBindings(state, data, entries=entries)
                bindings.check_binding(alias)
                policy = bindings.enrollment_policy(alias)
                from .infisical import connection_only, environment_scopes, PUBLIC_PROFILES
                connected = connection_only(bindings.enrollment)
                if alias not in bindings.bindings and policy is None and not connected:
                    raise ValueError("INFISICAL_POLICY_REQUIRED")
                if "infisical-write" in selected and not (
                        "writer" in (policy or {}) or (alias in bindings.bindings and any(
                            "writer" in item for item in environment_scopes(bindings.bindings[alias]).values()))
                        or (connected and updated & PUBLIC_PROFILES)):
                    raise PermissionError("INFISICAL_WRITER_REQUIRED")
            if "drive-delivery" in selected:
                verify_drive(state)
                if not updated & QA_PROFILES:
                    raise PermissionError("QA_PROFILE_REQUIRED")
            if "infisical-enroll" in selected or "infisical-create" in selected:
                from .infisical import PROFILE_FOLDERS
                if not updated & PROFILE_FOLDERS.keys():
                    raise PermissionError("INFISICAL_PROFILE_REQUIRED")
            changed = configure_profiles(state, alias, entry["repository_id"], selected, file.parent.parent)
        if updated:
            data[alias] = sorted(updated)
        else:
            data.pop(alias, None)
        return write_private(path, raw, data) or changed


OPERATION_ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError,
                    subprocess.SubprocessError, sqlite3.Error)


def category(error):
    message = str(error)
    return message if re.fullmatch(r"[A-Z][A-Z0-9_]{2,79}", message) else "CONFIGURACION_O_AUTORIZACION_NO_VERIFICADA"


def enable_selected(root, alias, selected, *, expected=None):
    """Keep independent successes when an optional prerequisite is missing."""
    ordered = sorted(set(selected), key=lambda name: (
        name.startswith("infisical-") or name == "drive-delivery", name))
    outcomes = {}
    for group in ordered:
        try:
            changed = (project_change(root, alias, [group], True) if expected is None else
                       project_change(root, alias, [group], True, expected=expected))
            if expected is not None:
                expected = set(expected) | GROUPS[group]
            outcomes[group] = "guardado" if changed else "ya configurado"
        except OPERATION_ERRORS as exc:
            if category(exc) == "PROJECT_PERMISSIONS_CHANGED":
                raise
            outcomes[group] = "pendiente · " + category(exc)
    from .infisical import ENROLL, PROFILE_FOLDERS
    completed = {group for group, outcome in outcomes.items() if not outcome.startswith("pendiente")}
    refresh = "infisical-enroll" in completed
    if not refresh and completed & (set(PROFILE_FOLDERS) | {"infisical-write"}):
        _, live = raw_config(root / "state" / SUPERVISED_GRANTS, 65536, missing=True)
        refresh = ENROLL in live.get(alias, [])
    if refresh:
        try:
            prepare_infisical_scope(root, alias)
            outcomes["infisical-enroll"] = "reserva local guardada · verifica entornos al operar"
        except OPERATION_ERRORS as exc:
            outcomes["infisical-enroll"] = "grant guardado · binding pendiente · " + category(exc)
    return outcomes


def validate_grants(data):
    from .github_context import PROJECT
    if any(not PROJECT.fullmatch(alias) or not isinstance(ops, list) or not ops
           or any(not isinstance(op, str) or op not in WORKSPACE_OPS for op in ops)
           or len(ops) != len(set(ops)) for alias, ops in data.items()):
        raise ValueError("INVALID_WORKSPACE_GRANTS")


def verify_drive(state):
    from .drive_delivery import API, DrivePublisher
    directory = state / "drive-delivery"
    _, data = raw_config(directory / "binding.json", 16384)
    if data.get("state") != "READY":
        raise ValueError("DRIVE_ENROLLMENT_PENDING")
    publisher = DrivePublisher(directory / "credentials.json", data["folder_id"], data["owner_permission_id"])
    try:
        user = publisher._json("GET", API + "/about", params={"fields": "user(permissionId)"})
        if user.get("user", {}).get("permissionId") != publisher.owner:
            raise PermissionError("DRIVE_OWNER_CHANGED")
        publisher.require_folder()
    finally:
        publisher.close()


def resend_scope(data, project, address, enabled, timestamp):
    matches = [known for known in data["recipients"] if known.casefold() == address.casefold()]
    address = matches[0] if matches else address
    recipients = data["recipients"]
    scopes = data.get("scope_since", {})
    projects = recipients.get(address, [])
    if enabled and project not in projects:
        recipients[address] = [*projects, project]
        scopes.setdefault(address, {})[project] = timestamp
        data["scope_since"] = scopes
    elif not enabled and project in projects:
        projects.remove(project)
        if address in scopes:
            scopes[address].pop(project, None)
            if not scopes[address]:
                del scopes[address]
        if not projects:
            del recipients[address]
    return data


def remove_dormant_authority(state, alias):
    """Never reactivate orphaned workspace grants or mail when registering an alias."""
    path = state / SUPERVISED_GRANTS
    raw, data = raw_config(path, 65536, missing=True)
    if alias in data:
        validate_grants(data)
        del data[alias]
        write_private(path, raw, data)
    if alias.casefold() == "installation":
        return  # Reserved for maintenance; legacy aliases cannot own this scope.
    path = state / "resend.json"
    raw, data = raw_config(path, 16384, missing=True)
    if raw is not None:
        normalized = validate_config(data, allow_disconnected=True)
        recipients = [recipient for recipient, aliases in normalized["recipients"].items() if alias in aliases]
        for recipient in recipients:
            resend_scope(normalized, alias, recipient, False, now())
        if recipients:
            write_private(path, raw, normalized, 16384)


def hidden(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        try:
            return getpass(prompt)
        except GetPassWarning:
            raise PermissionError("PRIVATE_TERMINAL_REQUIRED") from None


def configure_resend(root, project, enabled, *, configure_only=False, revoke_all=False, expected_count=None, reuse_recipient=False):
    from .notifications import EMAIL, KEY
    with local_change(root) as state:
        if project != "installation" and project not in registry_entries(root / "service/runtime.json"):
            raise PermissionError("REGISTER_PROJECT_FIRST")
        path = state / "resend.json"
        raw, data = raw_config(path, 16384, missing=True)
        timestamp = now()
        if raw is None:
            if revoke_all and expected_count != 0:
                raise PermissionError("NOTIFICATION_PERMISSIONS_CHANGED")
            if not enabled and not configure_only:
                return False
            data = {"from": "", "api_key": "", "enabled_since": timestamp, "recipients": {}}
        else:
            data = validate_config(data, allow_disconnected=True)
        if raw is None or configure_only or (enabled and not data["api_key"]):
            while True:
                sender = input("Remitente verificado en Resend" + (
                    " [" + data["from"] + "] (Enter conserva): " if data["from"] else " (vacío cancela): ")).strip()
                sender = sender or data["from"]
                if not sender:
                    return False
                if len(sender) <= 254 and EMAIL.fullmatch(sender):
                    break
                print("Introduce el correo del remitente autorizado en Resend.")
            while True:
                key = hidden("API Key de envío de Resend (Enter conserva la existente): ") or data["api_key"]
                if not key:
                    return False
                if KEY.fullmatch(key):
                    break
                print("API Key inválida. Usa una clave de envío de Resend; no se mostrará.")
            data.update({"from": sender, "api_key": key})
        if configure_only:
            return write_private(path, raw, validate_config(data), 16384)
        if expected_count is not None and sum(project in aliases for aliases in data["recipients"].values()) != expected_count:
            raise PermissionError("NOTIFICATION_PERMISSIONS_CHANGED")
        if revoke_all:
            if project == "installation" or enabled:
                raise ValueError("INVALID_NOTIFICATION_SCOPE")
            recipients = [address for address, aliases in data["recipients"].items() if project in aliases]
            if len(recipients) != expected_count:
                raise PermissionError("NOTIFICATION_PERMISSIONS_CHANGED")
            for address in recipients:
                resend_scope(data, project, address, False, timestamp)
            return write_private(path, raw, validate_config(data, allow_disconnected=True), 16384)
        recipients = list(data["recipients"])
        address = recipients[0] if enabled and reuse_recipient and len(recipients) == 1 else input(
            "Correo interno autorizado (vacío cancela): ").strip()
        if not address:
            return False
        if len(address) > 254 or not EMAIL.fullmatch(address):
            raise ValueError("INVALID_INTERNAL_RECIPIENT")
        modified = resend_scope(data, project, address, enabled, timestamp)
        return write_private(path, raw, validate_config(modified, allow_disconnected=not enabled), 16384)


def resend_recipients(root):
    """Owner-local projection: no sender key, secrets or mutation."""
    prepared_unit(root)
    raw, data = raw_config(root / "state/resend.json", 16384, missing=True)
    if raw is None:
        return {"recipients": [], "configured": False}
    data = validate_config(data, allow_disconnected=True)
    return {"recipients": [{"email": address, "scopes": sorted(scopes)}
                           for address, scopes in sorted(data["recipients"].items(), key=lambda item: item[0].casefold())],
            "configured": bool(data["api_key"])}


def notification_count(root, alias):
    cfg = resend_config(root / "state")
    return sum(alias in values for values in cfg["recipients"].values()) if cfg else 0


def enable_notifications(root, alias, *, expected_count=None):
    configure_resend(root, alias, True, reuse_recipient=True, expected_count=expected_count)
    return "verificado" if notification_count(root, alias) else "pendiente · DESTINATARIO_NO_AUTORIZADO"


def edit_project(root, alias, add, remove, retain, expected, *, notifications="keep", expected_count=0):
    """Apply only the explicitly selected delta; retain partial grants as-is."""
    expected = set(expected)
    if set(add) & set(remove) or set(remove) & set(retain):
        raise ValueError("INVALID_PERMISSION_SELECTION")
    with local_change(root) as state:
        entries = registry_entries(root / "service/runtime.json")
        _, grants = raw_config(state / SUPERVISED_GRANTS, 65536, missing=True)
        validate_grants(grants)
        if alias not in entries or set(grants.get(alias, [])) != expected:
            raise PermissionError("PROJECT_PERMISSIONS_CHANGED")
    if notifications != "keep" and notification_count(root, alias) != expected_count:
        raise PermissionError("NOTIFICATION_PERMISSIONS_CHANGED")
    outcomes = {}
    if remove:
        project_change(root, alias, remove, False, retain=retain, expected=expected)
        updated = change_grants(expected, remove, False)
        if retain:
            updated |= expected & set().union(*(GROUPS[name] for name in retain))
        expected = updated
        outcomes.update({group: "revocado" for group in remove})
    if add:
        outcomes.update(enable_selected(root, alias, add, expected=expected))
    if notifications != "keep":
        try:
            if notification_count(root, alias) != expected_count:
                raise PermissionError("NOTIFICATION_PERMISSIONS_CHANGED")
            if notifications == "enable":
                outcomes["notifications"] = enable_notifications(root, alias, expected_count=expected_count)
            else:
                configure_resend(root, alias, False, revoke_all=True, expected_count=expected_count)
                outcomes["notifications"] = "revocado" if not notification_count(root, alias) else "pendiente"
        except OPERATION_ERRORS as exc:
            outcomes["notifications"] = "pendiente · " + category(exc)
    return outcomes


def prepare_project_config(root, config, alias, repository, repository_id):
    """Write only the confirmed binding, preserving existing v2 preferences."""
    from .github_context import PROJECT
    from .github_operational import checked_project_config
    from .methodology import checkout, git
    from .project_enrollment import repository_identity
    project = config.parent.parent
    if (config != project / ".project-os/config.json" or not PROJECT.fullmatch(alias)
            or alias.casefold() == "installation" or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
            or any(part in {".", ".."} for part in repository.split("/"))
            or type(repository_id) is not int or not 0 < repository_id <= 2**63 - 1):
        raise ValueError("INVALID_PROJECT_BINDING")
    checkout(project, repository)
    if repository_identity(root, repository) != repository_id:
        raise PermissionError("GITHUB_REPOSITORY_ID_CHANGED")
    with local_change(root):
        entries = registry_entries(root / "service/runtime.json")
        if any(name.casefold() == alias.casefold() or entry["repository_id"] == repository_id
               for name, entry in entries.items()):
            raise PermissionError("PROJECT_ALREADY_REGISTERED")
        if git(project, "ls-files", "--", ".project-os/"):
            raise PermissionError("PROJECT_CONFIG_TRACKED")
        git(project, "check-ignore", "--", ".project-os/config.json")
        git(project, "check-ignore", "--", ".project-os/.enrollment-probe")
        config.parent.mkdir(mode=0o700, exist_ok=True)
        checked_project_config(config)
        raw, data = raw_config(config, 65536, missing=True)
        if raw is None:
            data = {"version": 2, "name": project.name, "repositories": [], "checkouts": {}}
        if (type(data.get("version")) is not int or data["version"] != 2
                or not set(data) <= {"version", "name", "repositories", "checkouts", "prompt_dir", "github_context"}
                or not isinstance(data.get("repositories"), list)
                or not all(isinstance(item, str) for item in data["repositories"])
                or not isinstance(data.get("checkouts", {}), dict)):
            raise ValueError("INVALID_PROJECT_CONFIG")
        binding = {"project": alias, "repository": repository, "repository_id": repository_id}
        if data.get("github_context", binding) != binding:
            raise PermissionError("PROJECT_BINDING_MISMATCH")
        repos = {item.casefold(): item for item in data["repositories"]}
        if len(repos) != len(data["repositories"]):
            raise ValueError("INVALID_PROJECT_CONFIG")
        name = repos.setdefault(repository.casefold(), repository)
        locations = data.get("checkouts", {})
        if any(key.casefold() == name.casefold() and value != str(project)
               for key, value in locations.items()):
            raise PermissionError("PROJECT_BINDING_MISMATCH")
        locations[name] = str(project)
        data.update(repositories=list(repos.values()), checkouts=locations, github_context=binding)
        write_private(config, raw, data)
        if read_project_binding(config) != (alias, repository, repository_id):
            raise PermissionError("PROJECT_BINDING_MISMATCH")


def disconnect_provider(root, provider):
    """Retira acceso local; conserva recursos, vínculos y autorizaciones."""
    from .maintenance import Maintenance
    from .infisical import binding_write_lock, connection_only, validate_connection
    unit = prepared_unit(root)
    controller = Maintenance(root, Path(sys.executable).parents[3])
    with exclusive_lifecycle(), controller.locked():
        require_no_installation(Path(sys.executable))
        service = snapshot(unit)
        if service["active"] not in {"inactive", "failed"} or service["pending_job"]:
            raise PermissionError("STOP_BRIDGE_FIRST")
        record = controller.current()
        if record and record["state"] not in {"SUCCEEDED", "BLOCKED"}:
            raise PermissionError("BRIDGE_MAINTENANCE_BUSY")
        state = root / "state"
        private_directory(state)
        if os.path.lexists(state / "jobs.sqlite3"):
            controller.idle_jobs()
        if provider == "resend":
            path = state / "resend.json"
            raw, data = raw_config(path, 16384, missing=True)
            if raw is None:
                return False
            data = validate_config(data, allow_disconnected=True)
            data["api_key"] = ""
            return write_private(path, raw, data, 16384)
        if provider == "infisical":
            with binding_write_lock(state):
                _, data = raw_config(state / BINDINGS, 65536, missing=True)
                connection = data.get(ENROLLMENT)
                if connection is None:
                    return False
                if not connection_only(connection):
                    raise PermissionError("INFISICAL_NATIVE_CONNECTION_REQUIRED")
                validate_connection(connection)
                path = reader_credential(state, connection)
                if not os.path.lexists(path):
                    return False
                private_directory(path.parent)
                private_file(path)
                path.unlink()
                sync_dir(path.parent)
                return True
        if provider == "drive":
            from .drive_enroll import disconnect
            return disconnect(state)
        raise ValueError("UNKNOWN_PROVIDER")


def infisical_field(label, valid, *, default="", secret=False):
    while True:
        value = (hidden(label + " (Enter conserva; Ctrl+C cancela): ") if secret else
                 input(label + (" [" + default + "] (Enter conserva; Ctrl+C cancela): " if default
                                else " (Ctrl+C cancela): ")).strip())
        value = value or default
        if valid(value):
            return value
        print("Valor inválido. Revisa " + label + ".")


def edit_bridge(root):
    """Edit the existing stopped service without granting a new principal access."""
    from .maintenance import Maintenance
    from .service_setup import generate_tls
    from .setup_instance import validate_subject
    from .workos_auth import validate_issuer, validate_resource, Verifier
    from .supervised import commands
    from .github_operational import read_runtime
    unit = prepared_unit(root)
    controller = Maintenance(root, Path(sys.executable).parents[3])
    with exclusive_lifecycle(), controller.locked():
        require_no_installation(Path(sys.executable))
        status = snapshot(unit)
        if status["active"] not in {"inactive", "failed"} or status["pending_job"]:
            raise PermissionError("STOP_BRIDGE_FIRST")
        record = controller.current()
        if record and record["state"] not in {"SUCCEEDED", "BLOCKED"}:
            raise PermissionError("BRIDGE_MAINTENANCE_BUSY")
        state = root / "state"
        if os.path.lexists(state / "jobs.sqlite3"):
            controller.idle_jobs()
        service = root / "service"
        oauth_path, runtime_path = root / "oauth.json", service / "runtime.json"
        old_oauth, oauth = raw_config(oauth_path, 16384)
        old_runtime, runtime = raw_config(runtime_path, 65536)
        read_runtime(runtime_path)
        key_path = service / "runtime-key"
        old_key = private_bytes(key_path, 4096)
        def valid(validator, value):
            try:
                validator(value)
                return True
            except ValueError:
                return False
        updated = {
            "issuer": infisical_field("Dominio AuthKit (WorkOS)", lambda v: valid(validate_issuer, v), default=oauth["issuer"]),
            "resource": infisical_field("URL MCP del túnel", lambda v: valid(validate_resource, v), default=oauth["resource"]),
            "subject": infisical_field("ID de usuario WorkOS", lambda v: valid(validate_subject, v),
                                       default=oauth["subject"], secret=True),
        }
        Verifier(updated["issuer"], updated["resource"], updated["subject"], state)
        if updated != oauth:
            # A new principal or tunnel must not inherit old remote authority.
            if any(os.path.lexists(state / name) for name in (*INSTANCE_FLAGS.values(), FLAG, MANIFEST)):
                raise PermissionError("REVOKE_INSTALLATION_PERMISSIONS_FIRST")
            if (updated["issuer"], updated["subject"]) != (oauth["issuer"], oauth["subject"]):
                _, grants = raw_config(state / SUPERVISED_GRANTS, 65536, missing=True)
                if grants or runtime.get("github_projects") or runtime.get("project_config"):
                    raise PermissionError("REVOKE_PROJECT_PERMISSIONS_FIRST")
        key = infisical_field("Clave runtime del túnel (Read + Use)", lambda v: bool(re.fullmatch(r"[!-~]{16,4096}", v)),
                               default=old_key.decode("ascii") if updated["resource"] == oauth["resource"] else "",
                               secret=True).encode("ascii")
        renew = input("¿Renovar TLS local? (s/N; Ctrl+C cancela): ").strip().casefold() in {"s", "si", "sí"}
        updated_runtime = {**runtime, "tunnel_id": updated["resource"].rsplit("/", 1)[-1]}
        replacements = {}
        if updated != oauth:
            replacements[oauth_path] = (json.dumps(updated) + "\n").encode()
        if updated_runtime != runtime:
            replacements[runtime_path] = (json.dumps(updated_runtime) + "\n").encode()
        if key != old_key:
            replacements[key_path] = key
        with tempfile.TemporaryDirectory(dir=service) as folder:
            stage = Path(folder)
            if renew:
                generate_tls(stage)
                for name in ("ca.pem", "server.pem", "server-key.pem"):
                    replacements[service / name] = private_bytes(stage / name, 16384)
            originals = {path: private_bytes(path, 65536) for path in replacements}
            applied = []
            def replace_bytes(path, value):
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".bridge-edit-", delete=False) as stream:
                    pending = Path(stream.name)
                    try:
                        stream.write(value)
                        stream.flush()
                        os.fsync(stream.fileno())
                        os.replace(pending, path)
                        sync_dir(path.parent)
                    finally:
                        pending.unlink(missing_ok=True)
            try:
                for path, value in replacements.items():
                    if private_bytes(path, 65536) != originals[path]:
                        raise PermissionError("CONFIG_CHANGED")
                    applied.append(path)
                    replace_bytes(path, value)
                commands(root)  # Local format, owner, tunnel and TLS consistency only.
            except BaseException:
                for path in reversed(applied):
                    replace_bytes(path, originals[path])
                raise
        return bool(replacements)


def configure_infisical(root):
    from .infisical import binding_write_lock, validate_connection, SLUG, UUID, connection_only
    with local_change(root) as state:
        path = state / BINDINGS
        raw, data = raw_config(path, 65536, missing=True)
        previous = data.get(ENROLLMENT) or {}
        region = infisical_field("Región Infisical (us/eu)", lambda v: v in {"us", "eu"},
                                 default=previous.get("region", ""))
        slug = infisical_field("Slug de organización (Settings de Infisical)", lambda v: SLUG.fullmatch(v),
                               default=previous.get("organization_slug", ""))
        org = infisical_field("ID de organización UUID (Settings de Infisical)", lambda v: UUID.fullmatch(v),
                              default=previous.get("organization_id", "") if slug == previous.get("organization_slug") else "")
        identities = state / "infisical-identities"
        identities.mkdir(mode=0o700, exist_ok=True)
        private_directory(identities)
        old = {}
        if connection_only(previous):
            _, old = raw_config(reader_credential(state, previous), 8192, missing=True)
        valid = lambda value: 0 < len(value) <= 2048 and value.isascii() and all(32 < ord(ch) < 127 for ch in value)
        client_id = infisical_field("Universal Auth Client ID (Machine Identities)", valid,
                                    default=old.get("clientId", ""), secret=True)
        secret = infisical_field("Universal Auth Client Secret", valid,
                                 default=old.get("clientSecret", "") if client_id == old.get("clientId") else "", secret=True)
        label = "machine-" + hashlib.sha256((region + ":" + org + ":" + client_id).encode()).hexdigest()[:48]
        policy = validate_connection({"region": region, "organization_slug": slug, "organization_id": org,
                                      "reader": label})
        credential = reader_credential(state, policy)
        value = {"clientId": client_id, "clientSecret": secret}
        with tempfile.TemporaryDirectory(dir=identities) as stage:
            candidate = Path(stage) / "identity.json"
            write_private(candidate, None, value, 8192)
            from .infisical import InfisicalError
            try:
                with InfisicalClient(policy, candidate, lambda: None) as client:
                    client.login()
            except InfisicalError as exc:
                if exc.code in {"INFISICAL_REJECTED", "INFISICAL_AUTH_REQUIRED", "INFISICAL_DENIED"}:
                    print("Revisa región, slug de organización, Client ID y Client Secret en Infisical; no se guardó el cambio.")
                elif exc.code == "INFISICAL_RATE_LIMIT":
                    print("Infisical limitó los intentos. Revisa la vigencia de la credencial antes de reintentar.")
                raise
            with binding_write_lock(state):
                before, _ = raw_config(credential, 8192, missing=True)
                if raw_config(path, 65536, missing=True)[0] != raw:
                    raise PermissionError("CONFIG_CHANGED")
                changed = write_private(credential, before, value, 8192)
                data[ENROLLMENT] = policy
                return write_private(path, raw, data) or changed


def verify_infisical(root):
    from .infisical import read_bindings
    state = root / "state"
    policy = read_bindings(state / BINDINGS).get(ENROLLMENT)
    if not policy:
        raise ValueError("INFISICAL_CONNECTION_REQUIRED")
    with InfisicalClient(policy, reader_credential(state, policy), lambda: None) as client:
        client.login()
    return {"authenticated": True}


def select_infisical_scope(state, project, repository_id, profiles, *, environment=None, allow_write=False):
    """Extend an explicitly selected reservation without replacing prior scopes."""
    from .infisical import (PROJECT_ENROLLMENT, PROFILE_FOLDERS, connection_only,
                            validate_enrollment, binding_write_lock, same_connection, environment_scopes,
                            CONNECTION_FIELDS)
    path = state / BINDINGS
    raw, data = raw_config(path, 65536)
    connection = data.get(ENROLLMENT)
    scoped = data.get(PROJECT_ENROLLMENT, {})
    existing = scoped.get(project)
    binding = data.get(project)
    legacy = not connection_only(connection)
    if legacy:
        # A technical legacy policy can be reused only for an explicitly
        # selected environment of an already bound, identical native resource.
        if environment is None or binding is None or existing is None and connection is None:
            return False
        authority = existing or connection
        validate_enrollment(authority, scoped=existing is not None)
        connection = {key: authority[key] for key in CONNECTION_FIELDS}
        if existing is None:
            existing = {**authority, "repository_id": repository_id}
    if binding is not None and (binding.get("repository_id") != repository_id
                                or not same_connection(connection, binding)):
        raise PermissionError("INFISICAL_BINDING_CHANGED")
    if existing is not None:
        if existing.get("repository_id") != repository_id:
            raise PermissionError("INFISICAL_BINDING_CHANGED")
        if not same_connection(connection, existing):
            raise PermissionError("INFISICAL_IDENTITY_CHANGED")
    paths = {PROFILE_FOLDERS[profile] for profile in profiles if profile in PROFILE_FOLDERS}
    if not paths:
        raise ValueError("INFISICAL_PROFILE_REQUIRED")
    defaults = {"public_path": "/build-public", "private_path": "/integration-tests"}
    policy = dict(existing or {**connection, "creator": connection["reader"], "repository_id": repository_id})
    if binding is not None:
        scopes = environment_scopes(binding)
        # A singular historical scope stays singular until an explicit
        # selection of another environment. Its original paths are retained.
        if existing is None and "environments" not in binding:
            policy["environment"] = binding["environment"]
        previous = scopes.get(policy.get("environment"), scopes.get(environment))
        if previous is not None:
            for key in (*defaults, "writer"):
                if key in previous:
                    policy.setdefault(key, previous[key])
    for key in paths:
        policy.setdefault(key, defaults[key])
    if allow_write and not legacy and "public_path" in paths:
        policy.setdefault("writer", connection["reader"])
    if environment is not None and policy.get("environment", environment) != environment:
        policy.pop("environment")
    validate_enrollment(policy, scoped=True)
    with binding_write_lock(state):
        data[PROJECT_ENROLLMENT] = {**scoped, project: policy}
        return write_private(path, raw, data)


def prepare_infisical_scope(root, alias):
    from .infisical import ENROLL, PROFILE_FOLDERS, WRITE
    from .remote_wsl import PENDING_EFFECT
    from .worker import exclusive_worker
    with local_change(root) as state:
        verifier, policy = local_policy(root)
        project = policy.canonical_project(alias)
        policy.require(verifier.subject, ENROLL, project)
        jobs = Jobs(state, policy, read_only=True)
        with exclusive_worker(jobs):
            with jobs.transaction() as conn:
                table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                     "AND name='remote_wsl_inputs'").fetchone()
                if table and conn.execute("SELECT 1 FROM remote_wsl_inputs i JOIN jobs j ON j.id=i.job_id "
                                          "WHERE i.project=? AND (j.state='RUNNING' OR (" + PENDING_EFFECT
                                          + ")) LIMIT 1", (project,)).fetchone():
                    raise PermissionError("RECONCILE_EXISTING_ENROLLMENT_JOB")
            repository_id, profiles = policy.enrollment_scope(verifier.subject, project, set(PROFILE_FOLDERS), verify=True)
            select_infisical_scope(state, project, repository_id, profiles,
                                   allow_write=WRITE in policy.current().get(project, ()))


def local_policy(root, *, owner_observation=False):
    from .github_operational import read_runtime
    state = root / "state"
    verifier = load_config(root / "oauth.json", state)
    if owner_observation:
        # This authority is constructed only for the owner-local, read-only
        # monitor. It has no token verifier and is never used by MCP or workers.
        from types import SimpleNamespace
        identity = (verifier.issuer, verifier.resource, verifier.subject)

        def local_enabled():
            try:
                prepared_unit(root)
                current = load_config(root / "oauth.json", state)
                return identity == (current.issuer, current.resource, current.subject)
            except (OSError, ValueError, RuntimeError):
                return False

        if not local_enabled():
            raise PermissionError("LOCAL_OBSERVATION_DENIED")
        verifier = SimpleNamespace(state_dir=state, subject=verifier.subject,
                                   enabled=local_enabled)
    grants = [(verifier.subject, "read", "disposable")]
    runtime = root / "service/runtime.json"
    if "github_projects" not in read_runtime(runtime):
        return verifier, Policy(grants)
    from .workspace_jobs import load_supervised_workspace_policy
    policy = load_supervised_workspace_policy(verifier, grants, supervised=True, multi=True)
    return verifier, policy


def observe_jobs(root, *, job=None, filters=None):
    from .observability import job_access, redact_delivery
    from .maintenance import Maintenance
    from .notifications import TERMINAL_MAINTENANCE, maintenance_receipt_states
    verifier, policy = local_policy(root, owner_observation=True)
    actor = verifier.subject
    supervised = type(policy) is SupervisedWorkspacePolicy
    jobs = Jobs(verifier.state_dir, policy, read_only=True)

    def check():
        if not verifier.enabled():
            raise PermissionError("LOCAL_OBSERVATION_DENIED")

    maintenance = Maintenance(root, Path(sys.executable).parents[3])

    def maintenance_check():
        check()
        if not marker_present(verifier.state_dir / MAINTENANCE):
            raise PermissionError("DENIED")

    def access(job_id):
        check()
        return job_access(jobs, actor, job_id, workspace=supervised,
                          allow_execute=supervised)

    if job is not None:
        if re.fullmatch(r"[0-9a-f]{64}", job):
            maintenance_check()
            record = maintenance.lookup(job)
            if record is None:
                raise PermissionError("DENIED")
            details = maintenance.public_status(record)
            details["workflow"] = "maintenance_" + record["request"]["action"]
            if record["state"] in TERMINAL_MAINTENANCE:
                try:
                    cfg = resend_config(verifier.state_dir)
                    receipts = maintenance_receipt_states(jobs, record, cfg)
                    if cfg != resend_config(verifier.state_dir):
                        raise PermissionError("DENIED")
                    details["resend_receipts"] = receipts or ["no_authorized_recipient"]
                    details["inbox_receipt"] = "not_observed"
                except FileNotFoundError:
                    details["resend_receipts"] = ["not_configured"]
                except (OSError, ValueError, TypeError):
                    details["resend_receipts"] = ["unavailable"]
            maintenance_check()
            if maintenance.lookup(job) != record:
                raise PermissionError("DENIED")
            return details
        if not re.fullmatch(r"[0-9a-f]{32}", job):
            raise ValueError("INVALID_JOB_ID")
        request = access(job)
        evidence = redact_delivery(jobs.evidence(actor, job))
        access(job)
        # The local monitor displays durable state and evidence without raw
        # provider logs, commands, prompts, private paths or artifact links.
        details = {"id": evidence["id"], "workflow": evidence["workflow"], "state": evidence["state"],
                   "events": evidence["events"][-100:]}
        payload = evidence["result"]
        if isinstance(payload, dict):
            for name in ("qa_finalization", "qa_delivery_request", "qa_delivery"):
                entry = payload.get(name)
                if isinstance(entry, dict) and isinstance(entry.get("state"), str):
                    details[name] = entry["state"]
        project = request.get("project") if isinstance(request, dict) else None
        if project and project.casefold() != "installation":
            try:
                from .wsl_enrollment_v1 import receipt_status
                cfg = resend_config(verifier.state_dir)
                recipients = [address for address, aliases in cfg["recipients"].items() if project in aliases]
                observed = set()
                for address in recipients:
                    result = receipt_status(jobs, actor, project, job, cfg, address, check)
                    observed.update(event["receipt"] for event in result["events"])
                if cfg == resend_config(verifier.state_dir) and observed:
                    details["resend_receipts"] = sorted(observed)
                    details["inbox_receipt"] = "not_observed"
            except (OSError, ValueError, AttributeError):
                pass
        access(job)
        return details
    filters = dict(filters or {})
    if filters.get("resource") == "maintenance" or filters.get("project") == "installation":
        maintenance_check()
    if filters.get("resource") not in (None, "maintenance"):
        policy.require(actor, "read", filters["resource"])
    if filters.get("project") not in (None, "installation") and supervised:
        filters["project"] = policy.canonical_project(filters["project"])
        if not policy.current().get(filters["project"]):
            raise PermissionError("DENIED")
    return list_authorized(jobs, actor, access, check, maintenance=maintenance,
                           maintenance_check=maintenance_check, **filters)


def rebind_infisical(state, project, bindings, check, scope):
    """Verifica la identidad nueva sobre el mismo recurso; no amplía grants."""
    from .infisical import (InfisicalError, PATH_FIELDS, PROJECT_ENROLLMENT,
                            binding_write_lock, connection_only, same_connection, validate_binding)
    from .infisical import environment_scopes
    previous = bindings.bindings[project]
    previous_scopes = environment_scopes(previous)
    eligible = set().union(*(set(item["profiles"]) for item in previous_scopes.values()))
    connection = bindings.enrollment
    if not connection_only(connection) or same_connection(connection, previous):
        return False
    if ("project_id" not in previous or previous["region"] != connection["region"]
            or previous["organization_id"] != connection["organization_id"]):
        raise InfisicalError("INFISICAL_RESOURCE_REQUIRES_EXPLICIT_ENROLLMENT")
    check()
    repository_id, profiles = scope(eligible, verify=True)
    if repository_id != previous.get("repository_id") or not profiles:
        raise InfisicalError("INFISICAL_BINDING_CHANGED")
    path = state / BINDINGS
    raw, data = raw_config(path, 65536)
    if data.get(project) != previous or data.get(ENROLLMENT) != connection:
        raise InfisicalError("INFISICAL_BINDING_CHANGED")
    updated = {**previous, **connection}
    if "writer" in previous:
        updated["writer"] = connection["reader"]
    if "environments" in updated:
        updated["environments"] = {env: {**item, **({"writer": connection["reader"]} if "writer" in item else {})}
                                   for env, item in previous["environments"].items()}
    validate_binding(updated)
    credential = reader_credential(state, connection)
    original = private_bytes(credential, 8192)

    def current():
        check()
        if (raw_config(path, 65536)[0] != raw or private_bytes(credential, 8192) != original
                or scope(eligible, verify=False) != (repository_id, profiles)):
            raise InfisicalError("INFISICAL_BINDING_CHANGED")

    for item in environment_scopes(updated).values():
        with InfisicalClient(item, credential, current) as client:
            details = client.project_details()
            client.verify_folders(details)
            for key in PATH_FIELDS:
                if key in item:
                    client.secrets(details[0], item[key])
            if client.project_details() != details:
                raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
    with binding_write_lock(state):
        current()
        if scope(eligible, verify=True) != (repository_id, profiles):
            raise InfisicalError("INFISICAL_AUTHORIZATION_REVOKED")
        current()
        data[project] = updated
        scoped = data.get(PROJECT_ENROLLMENT, {})
        if project in scoped:
            policy = scoped[project]
            if policy.get("repository_id") == repository_id and policy.get("organization_id") == connection["organization_id"]:
                scoped[project] = {**policy, **connection, "creator": connection["reader"]}
                if "writer" in policy:
                    scoped[project]["writer"] = connection["reader"]
        return write_private(path, raw, data)


def apply_infisical(root, project, *, create, environment=None):
    """Reuse the existing reserved-resource reconciler and live local grants."""
    from .infisical import CREATE, ENROLL
    from .remote_wsl import PENDING_EFFECT
    from .worker import exclusive_worker
    operation = CREATE if create else ENROLL
    with local_change(root):
        verifier, policy = local_policy(root)
        bindings = policy.infisical if type(policy) is SupervisedWorkspacePolicy else None
        if bindings is None:
            raise PermissionError("INFISICAL_POLICY_REQUIRED")
        actor = verifier.subject
        project = policy.canonical_project(project)
        jobs = Jobs(verifier.state_dir, policy, read_only=True)
        with exclusive_worker(jobs):
            with jobs.transaction() as conn:
                table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                     "AND name='remote_wsl_inputs'").fetchone()
                if table and conn.execute("SELECT 1 FROM remote_wsl_inputs i JOIN jobs j ON j.id=i.job_id "
                                          "WHERE i.project=? AND (j.state='RUNNING' OR (" + PENDING_EFFECT
                                          + ")) LIMIT 1", (project,)).fetchone():
                    raise PermissionError("RECONCILE_EXISTING_ENROLLMENT_JOB")

            grants = policy.current().get(project)

            def check():
                policy.canonical_project(project)
                policy.require(actor, operation, project)
                if policy.current().get(project) != grants:
                    raise PermissionError("PROJECT_PERMISSIONS_CHANGED")

            def scope(eligible, *, verify):
                return policy.enrollment_scope(actor, project, eligible, verify=verify)

            check()
            from .infisical import PROFILE_FOLDERS, connection_only
            if not create and project in bindings.bindings:
                from .infisical import same_connection
                if not same_connection(bindings.enrollment, bindings.bindings[project]):
                    if input("Verificar y actualizar la identidad del mismo recurso Infisical (sí/N): ").strip().casefold() not in {"sí", "si"}:
                        print("Cancelado.")
                        raise SystemExit(2)
                    rebind_infisical(verifier.state_dir, project, bindings, check, scope)
                    bindings = policy.infisical
            if connection_only(bindings.enrollment) or (
                    environment is not None and project in bindings.bindings):
                repo_id, profiles = scope(set(PROFILE_FOLDERS), verify=True)
                if create and environment == "prod":
                    raise PermissionError("INFISICAL_PRODUCTION_CREATE_DENIED")
                select_infisical_scope(verifier.state_dir, project, repo_id, profiles, environment=environment,
                                       allow_write="infisical_public_write" in policy.current().get(project, ()))
                bindings = policy.infisical
            handler = bindings.create if create else bindings.enroll
            result = handler(project, check, scope=scope, environment=environment)
            check()
            print("Infisical: " + result["status"])



def local_status(root):
    """Enumerate only local configuration and sanitized observation."""
    from .github_operational import read_runtime
    from .methodology import installed_receipt
    state = root / "state"
    private_directory(state)
    verifier = load_config(root / "oauth.json", state)
    result = {"prepared": False, "revision": installed_receipt()["sha"]}
    if not os.path.lexists(root / "service/runtime.json"):
        if os.path.lexists(root / "service"):
            raise ValueError("Incomplete existing service preparation; preserve for recovery")
        return result
    unit = prepared_unit(root)
    result.update(prepared=True, service=snapshot(unit))
    result["local_https"] = "No verificado" if result["service"]["active"] == "active" else "Pendiente"
    if result["service"]["active"] == "active":
        try:
            require_https(root, state)
            result["local_https"] = "Verificado"
        except (OSError, ValueError, RuntimeError):
            pass
    try:
        jobs = Jobs(state, Policy([]), read_only=True)
        with jobs.transaction() as conn:
            result["active_jobs"] = conn.execute(
                "SELECT count(*) FROM jobs WHERE state IN ('QUEUED','RUNNING')").fetchone()[0]
    except (OSError, ValueError, sqlite3.Error):
        result["active_jobs"] = "no verificado"
    # Owner-local TUI only: reuse the selected Codex home for native session and profiles.
    from .workspace_jobs import default_toolchain
    from .execution import _environment
    try:
        _, execution = raw_config(state / SUPERVISED_EXECUTION, 65536, missing=True)
        codex = default_toolchain(execution, CODEX_PROFILE)
        if codex and "CODEX_HOME" in codex:
            result["codex_home"] = _environment(codex)["CODEX_HOME"]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    runtime = root / "service/runtime.json"
    entries = registry_entries(runtime) if "github_projects" in read_runtime(runtime) else {}
    try:
        _, grants = raw_config(state / SUPERVISED_GRANTS, 65536, missing=True)
        validate_grants(grants)
        grants_readable = True
    except (OSError, ValueError, TypeError):
        grants, grants_readable = {}, False
    try:
        _, cfg = raw_config(state / "resend.json", 16384, missing=True)
        cfg = validate_config(cfg, allow_disconnected=True) if cfg else None
    except (OSError, ValueError):
        cfg = None
    try:
        bindings = InfisicalBindings(state, grants, entries=entries, allow_missing=True)
        reader_ok = bindings.enrollment and reader_credential(state, bindings.enrollment).is_file()
    except (OSError, ValueError, TypeError):
        bindings, reader_ok = None, False
    try:
        _, drive = raw_config(state / "drive-delivery/binding.json", 16384, missing=True)
    except (OSError, ValueError):
        drive = {}
    try:
        _, drive_credential = raw_config(state / "drive-delivery/credentials.json", 16384, missing=True)
        drive_connected = bool(drive_credential.get("refresh_token") and drive_credential.get("client_secret"))
    except (OSError, ValueError):
        drive_connected = False
    result.update(
        consent={name: marker_present(state / filename) for name, filename in INSTALLATION_FLAGS.items()},
        infisical={"policy": bool(bindings and bindings.enrollment), "reader_configured": bool(reader_ok),
                   "unverified": bindings is None and os.path.lexists(state / BINDINGS)},
        resend={"configured": bool(cfg and cfg["api_key"]), "disconnected": bool(cfg and not cfg["api_key"]), "unverified": cfg is None and os.path.lexists(state / "resend.json"),
                "installation_scope": sum("installation" in values for values in cfg["recipients"].values()) if cfg else 0,
                "authorized_recipients": len(cfg["recipients"]) if cfg else 0},
        drive={"configured": drive.get("state") == "READY",
               "credential_present": drive_connected,
               "unverified": not drive and os.path.lexists(state / "drive-delivery/binding.json")},
        projects={alias: {"repository": entry["repository"], "repository_id": entry["repository_id"],
                          "config": entry["config"], "grants": grants.get(alias, []),
                          "grants_readable": grants_readable, "infisical": bool(bindings and alias in bindings.bindings),
                          "resend_scopes": sum(alias in values for values in cfg["recipients"].values()) if cfg else 0}
                  for alias, entry in entries.items()},
    )
    if result["consent"]["browser"] and result["service"]["active"] == "active":
        from .observability import browser_connection
        result["browser_connection"] = browser_connection(verifier)
    return result


def marker_present(path):
    try:
        if path.name == MANIFEST:
            read_manifest(path)
        else:
            private_bytes(path, 0)
        return True
    except (OSError, ValueError):
        return False


def verify_project(root, alias):
    from .methodology import checkout
    from .project_enrollment import repository_identity
    state = root / "state"
    entries = registry_entries(root / "service/runtime.json")
    entry = entries[alias]
    binding = (alias, entry["repository"], entry["repository_id"])
    file = Path(entry["config"])
    checkout(file.parent.parent, binding[1])
    if read_project_binding(file) != binding:
        raise PermissionError("PROJECT_BINDING_MISMATCH")
    if repository_identity(root, binding[1]) != binding[2]:
        raise PermissionError("GITHUB_REPOSITORY_ID_CHANGED")
    _, grants = raw_config(state / SUPERVISED_GRANTS, 65536, missing=True)
    validate_grants(grants)
    if registry_entries(root / "service/runtime.json").get(alias) != entry:
        raise PermissionError("PROJECT_BINDING_MISMATCH")
    result = {"identity": True, "github_consent": marker_present(state / FLAG),
              "persisted_grants": sorted(grants.get(alias, [])), "active_admission": "not_checked"}
    return result


def require_https(root, state):
    import http.client
    import ssl
    from .readiness import read_metadata, verify_metadata
    verifier = load_config(root / "oauth.json", state)
    ca = root / "service/ca.pem"
    private_file(ca)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(ca))
    verify_metadata(read_metadata(context), verifier)
    connection = http.client.HTTPSConnection("127.0.0.1", 8765, timeout=3, context=context)
    try:
        connection.request("POST", "/mcp", b"{}",
                           headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        if connection.getresponse().status != 401:
            raise PermissionError("ANONYMOUS_MCP_NOT_DENIED")
    finally:
        connection.close()


def main():
    from .project_enrollment import repository_identity
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("capabilities")
    identity = commands.add_parser("identity")
    identity.add_argument("repository")
    eligible = commands.add_parser("eligible-project")
    eligible.add_argument("checkout", type=Path)
    eligible.add_argument("alias")
    eligible.add_argument("repository")
    eligible.add_argument("repository_id", type=int)
    monitor = commands.add_parser("jobs")
    for field in ("project", "resource", "state", "since", "cursor", "job"):
        monitor.add_argument("--" + field)
    monitor.add_argument("--limit", type=int, default=20)
    verify = commands.add_parser("verify-project")
    verify.add_argument("alias")
    commands.add_parser("resend-recipients")
    commands.add_parser("verify-drive")
    commands.add_parser("verify-infisical")
    commands.add_parser("update-info")
    update = commands.add_parser("update-apply")
    update.add_argument("expected")
    update.add_argument("target")
    update.add_argument("wheel")
    update.add_argument("run_id", type=int)
    service = commands.add_parser("service")
    service.add_argument("operation", choices=("start", "stop", "restart"))
    install = commands.add_parser("installation")
    install.add_argument("capability", choices=(*INSTANCE_FLAGS, "admin", "github"))
    install.add_argument("mode", choices=("enable", "revoke"))
    installation_set = commands.add_parser("installation-set")
    installation_set.add_argument("--selected", nargs="*", choices=tuple(INSTALLATION_FLAGS), required=True)
    installation_set.add_argument("--expected", nargs="*", choices=tuple(INSTALLATION_FLAGS), required=True)
    installation_set.add_argument("--start", action="store_true")
    register = commands.add_parser("register")
    register.add_argument("config", type=Path)
    register.add_argument("--alias")
    register.add_argument("--repository")
    register.add_argument("--repository-id", type=int)
    register.add_argument("--groups", nargs="*", choices=tuple(GROUPS), default=())
    register.add_argument("--notifications", action="store_true")
    revoke = commands.add_parser("unregister")
    revoke.add_argument("alias")
    grants = commands.add_parser("project")
    grants.add_argument("alias")
    grants.add_argument("mode", choices=("enable", "revoke"))
    grants.add_argument("groups", nargs="+", choices=tuple(GROUPS))
    grants.add_argument("--retain", nargs="*", choices=tuple(GROUPS), default=())
    grants.add_argument("--expected", nargs="*", choices=tuple(sorted(WORKSPACE_OPS)))
    edit = commands.add_parser("project-edit")
    edit.add_argument("alias")
    for field in ("add", "remove", "retain"):
        edit.add_argument("--" + field, nargs="*", choices=tuple(GROUPS), default=())
    edit.add_argument("--expected", nargs="*", choices=tuple(sorted(WORKSPACE_OPS)), required=True)
    edit.add_argument("--notifications", choices=("keep", "enable", "revoke"), default="keep")
    edit.add_argument("--expected-count", type=int, default=0)
    mail = commands.add_parser("resend")
    mail.add_argument("project")
    mail.add_argument("mode", choices=("enable", "revoke", "configure", "revoke-all"))
    mail.add_argument("--expected-count", type=int)
    commands.add_parser("infisical")
    commands.add_parser("bridge-edit")
    disconnect = commands.add_parser("disconnect-provider")
    disconnect.add_argument("provider", choices=("infisical", "resend", "drive"))
    commands.add_parser("codex-toolchain")
    infisical_project = commands.add_parser("infisical-project")
    infisical_project.add_argument("alias")
    infisical_project.add_argument("operation", choices=("create", "enroll"))
    infisical_project.add_argument("--environment", choices=("dev", "staging", "prod"))
    args = parser.parse_args()
    os.umask(0o077)
    root, action = args.root, args.command
    try:
        prepared = {"identity", "jobs", "verify-project", "verify-drive", "verify-infisical", "update-info", "update-apply"}
        if action in prepared:
            prepared_unit(root)
        if action == "capabilities":
            print(json.dumps({key: sorted(value) for key, value in GROUPS.items()}))
            return
        if action == "status":
            print(json.dumps(local_status(root)))
            return
        if action == "identity":
            print(json.dumps(repository_identity(root, args.repository)))
            return
        if action == "eligible-project":
            prepared_unit(root)
            print(json.dumps(eligible_project_groups(root, args.checkout, args.alias,
                                                     args.repository, args.repository_id)))
            return
        if action == "resend-recipients":
            print(json.dumps(resend_recipients(root)))
            return
        if action == "jobs":
            fields = {field: getattr(args, field) for field in ("project", "resource", "state", "since", "cursor", "limit")}
            print(json.dumps(observe_jobs(root, job=args.job, filters=fields)))
            return
        if action == "verify-project":
            print(json.dumps(verify_project(root, args.alias)))
            return
        if action == "update-info":
            from .maintenance import Maintenance
            service = Maintenance(root, Path(sys.executable).parents[3])
            print(json.dumps(service.update_info()))
            return
        if action == "verify-drive":
            verify_drive(root / "state")
            print(json.dumps({"verified": True}))
            return
        if action == "verify-infisical":
            print(json.dumps(verify_infisical(root)))
            return
        if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.getuid() == 0:
            raise PermissionError("LOCAL_INTERACTIVE_OWNER_REQUIRED")
        # The local executor owns the one confirmation for each actual effect.
        # Provider forms gather/validate their own values; the prompt describes
        # the destination instead of exposing internal action names.
        descriptions = {
            "register": "Registrar el repositorio y aplicar las capacidades seleccionadas",
            "project": "Modificar los permisos seleccionados de " + str(getattr(args, "alias", "")),
            "infisical": "Configurar la identidad Infisical",
            "resend": "Aplicar la configuración o alcance Resend seleccionado",
            "codex-toolchain": "Vincular la CLI Codex ya autenticada al Bridge",
            "infisical-project": "Preparar o verificar el recurso Infisical seleccionado",
            "service": "Cambiar el estado del servicio Local Bridge",
            "installation": "Cambiar la autorización de instalación seleccionada",
            "installation-set": "Aplicar el alcance de instalación seleccionado",
            "project-edit": "Aplicar los cambios de permisos seleccionados",
            "unregister": "Desvincular el repositorio seleccionado",
            "disconnect-provider": "Retirar la conexión local seleccionada",
            "bridge-edit": "Editar la configuración Local Bridge",
            "update-apply": "Aplicar la versión de mantenimiento revisada",
        }
        if action == "installation-set":
            print("Activar: " + (", ".join(sorted(set(args.selected) - set(args.expected))) or "ninguna"))
            print("Revocar: " + (", ".join(sorted(set(args.expected) - set(args.selected))) or "ninguna"))
            print("Iniciar servicio y túnel: " + ("sí" if args.start else "no"))
        if action == "project-edit":
            print("Proyecto: " + args.alias)
            print("Autorizar: " + (", ".join(args.add) or "ninguna"))
            print("Revocar: " + (", ".join(args.remove) or "ninguna"))
            print("Notificaciones: " + args.notifications)
        if action == "register":
            if any(value is not None for value in (args.alias, args.repository, args.repository_id)):
                if not args.alias or not args.repository or not args.repository_id:
                    raise ValueError("INVALID_PROJECT_BINDING")
                alias, repository = args.alias, args.repository
            else:
                alias, repository, _ = read_project_binding(args.config)
            print("Repositorio: " + repository + " → " + alias)
            print("Capacidades: " + (", ".join(args.groups) or "ninguna adicional"))
            if args.notifications:
                print("Notificaciones: autorizar destinatario interno.")
        if input(descriptions.get(action, "Aplicar el cambio seleccionado") + " [sí/N]: ").strip().casefold() not in {"sí", "si"}:
            print("Cancelado.")
            raise SystemExit(2)
        enabled = getattr(args, "mode", "") == "enable"
        if action == "update-apply":
            from .maintenance import Maintenance, request, request_id, approved_main
            controller = Maintenance(root, Path(sys.executable).parents[3])
            key = "tui-" + args.expected + "-" + args.target + "-" + str(args.run_id)
            req = request("update", args.expected, args.target, args.wheel, args.run_id, request_id(key))
            approved_main(req)
            def authorize():
                prepared_unit(root)
                require_no_installation(Path(sys.executable))
            outcome = controller.submit("update", args.expected, args.target, args.wheel,
                                        args.run_id, key, authorize=authorize)
            print("Mantenimiento: " + outcome["state"])
            if outcome["state"] not in {"ACCEPTED", "RUNNING", "SUCCEEDED"}:
                raise SystemExit(1)
            return
        if action == "service":
            service_operation(root, args.operation)
            print("Estado del servicio verificado.")
            return
        if action in {"installation-set", "project-edit"}:
            outcomes = (apply_installation(root, args.selected, args.expected, start=args.start)
                        if action == "installation-set" else
                        edit_project(root, args.alias, args.add, args.remove, args.retain, args.expected,
                                     notifications=args.notifications, expected_count=args.expected_count))
            for name, outcome in outcomes.items():
                print(f"{name}  {outcome}")
            if any("pendiente" in outcome for outcome in outcomes.values()):
                raise SystemExit(1)
            return
        if action == "installation":
            changed = installation(root, args.capability, enabled)
        elif action == "register":
            if args.alias is not None:
                prepare_project_config(root, args.config, args.alias, args.repository, args.repository_id)
            alias, _, _ = read_project_binding(args.config)
            changed, _ = update_runtime(root, config=args.config)
            if changed:
                outcomes = enable_selected(root, alias, args.groups)
                if args.notifications:
                    try:
                        outcomes["notifications"] = enable_notifications(root, alias)
                    except OPERATION_ERRORS as exc:
                        outcomes["notifications"] = "pendiente · " + category(exc)
                for name, outcome in outcomes.items():
                    print(f"{name}  {outcome}")
                if any("pendiente" in outcome for outcome in outcomes.values()):
                    raise SystemExit(1)
            elif args.groups or args.notifications:
                raise PermissionError("REGISTERED_PROJECT_USE_PERMISSIONS")
        elif action == "unregister":
            changed, _ = update_runtime(root, revoke=args.alias)
        elif action == "project":
            if enabled:
                outcomes = enable_selected(root, args.alias, args.groups)
                for name, outcome in outcomes.items():
                    print(f"{name}  {outcome}")
                if any("pendiente" in outcome for outcome in outcomes.values()):
                    raise SystemExit(1)
                return
            changed = project_change(root, args.alias, args.groups, False,
                                     retain=args.retain, expected=args.expected)
        elif action == "resend":
            changed = configure_resend(root, args.project, enabled, configure_only=args.mode == "configure",
                                       revoke_all=args.mode == "revoke-all", expected_count=args.expected_count)
        elif action == "disconnect-provider":
            changed = disconnect_provider(root, args.provider)
        elif action == "bridge-edit":
            changed = edit_bridge(root)
        elif action == "codex-toolchain":
            changed = configure_codex_toolchain(root)
        elif action == "infisical-project":
            apply_infisical(root, args.alias, create=args.operation == "create", environment=args.environment)
            return
        else:
            changed = configure_infisical(root)
        print("Configuración guardada." if changed else "La configuración permanece como estaba.")
    except (*OPERATION_ERRORS, EOFError, KeyboardInterrupt) as exc:
        # Fixed categories only. Never expose paths, upstream bodies or values.
        print(category(exc), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

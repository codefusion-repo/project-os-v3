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


def installation(root, capability, enabled):
    if capability == "admin" and enabled:
        return enable_remote_wsl(root)
    with local_change(root) as state:
        if enabled and capability in {"browser", "github", "maintenance", "diagnostics"}:
            require_https(root, state)
            if capability == "github":
                registry_entries(root / "service/runtime.json")
        return marker(state / (MANIFEST if capability == "admin" else (FLAG if capability == "github" else INSTANCE_FLAGS[capability])),
                      enabled, manifest=capability == "admin")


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


def legacy_history(jobs, alias, entry, profile, *, signer=None, plan=None, execution=None):
    """Require a successful old Job with the exact checkout and resource recipe."""
    from .workspace_preflight import binding_digest
    expected = binding_digest(entry, Path(entry["config"]).parent.parent)
    matched = []
    with jobs.transaction() as conn:
        rows = conn.execute(
            "SELECT j.result, i.request FROM jobs j JOIN workspace_inputs i ON j.id=i.job_id "
            "WHERE j.workflow='workspace_execute' AND j.state='SUCCEEDED' "
            "AND json_extract(i.request,'$.project')=? AND json_extract(i.request,'$.profile')=?",
            (alias, profile))
        for row in rows:
            request, result = json.loads(row["request"]), json.loads(row["result"])
            if signer is not None and (request.get("qa_signer_sha256") != signer
                                       or request.get("qa_plan_sha256") != plan):
                continue
            if execution is not None and (request.get("execution_id") != execution
                                           or request.get("context_id") != execution):
                continue
            if (request.get("binding") != expected
                    or result.get("repository_id") != entry["repository_id"]):
                raise PermissionError("LEGACY_HISTORY_AMBIGUOUS")
            matched.append(result)
    return matched


def verify_legacy_qa(state, jobs, alias, entry, profile, binding):
    from .android_qa import CERT, QASignerBinding, _read_json
    signer = QASignerBinding(binding["qa_signing"])
    plan = qa_plan(profile, binding["qa"]).digest()
    history = legacy_history(jobs, alias, entry, profile, signer=signer.digest, plan=plan)
    directory = state / "qa-signing" / str(entry["repository_id"]) / "identity"
    # Never provision a key during reconciliation, even when history is absent.
    for parent in (directory.parent.parent, directory.parent, directory):
        private_directory(parent)
    private_file(directory / "qa.p12")
    identity = _read_json(directory / "identity.json")
    password = private_bytes(directory / "password", 64).decode("ascii")
    cert = identity.get("certificate_sha256", "")
    if (identity.get("package") != signer.package or not CERT.fullmatch(cert)
            or not re.fullmatch(r"[0-9a-f]{64}", password)):
        raise PermissionError("LEGACY_QA_IDENTITY_MISMATCH")
    receipts = [item.get("qa_finalization", {}).get("receipt", {}) for item in history
                if item.get("qa_finalization", {}).get("state") == "SUCCEEDED"]
    if not receipts or any(receipt.get("repository_id") != entry["repository_id"]
                           or receipt.get("certificate_sha256") != cert
                           or receipt.get("metadata", {}).get("package") != signer.package
                           for receipt in receipts):
        raise PermissionError("LEGACY_QA_HISTORY_REQUIRED")
    with tempfile.TemporaryDirectory(prefix=".verify-qa-", dir=state) as work:
        if signer.tools.certificate(directory, password, Path(work)) != cert:
            raise PermissionError("LEGACY_QA_IDENTITY_MISMATCH")


def verify_legacy_infisical(state, jobs, alias, entry, binding, current):
    from .execution import WorkspaceWSL, _environment
    from .infisical import (PATH_FIELDS, creation_description, reservation, validate_binding)
    from .workspace_jobs import default_toolchain
    from .workspace_profiles import execution_route
    validate_binding(binding)
    marker = reservation(binding["organization_id"], entry["repository_id"])
    # A pending reservation is not an enrolled native resource. Do not revive
    # its creator authority or make a slug into a durable project identity.
    if "project_id" not in binding:
        raise PermissionError("LEGACY_INFISICAL_PROJECT_ID_REQUIRED")
    with InfisicalClient(binding, reader_credential(state, binding), current) as client:
        metadata = client.project_metadata()
        native_match = (metadata.get("slug") == marker["slug"]
                        and metadata.get("description") == creation_description(marker))
        if not native_match:
            # Manually enrolled resources may lack the deterministic marker.
            # Match the exact old binding digest inside a successful execution.
            _, execution = raw_config(state / SUPERVISED_EXECUTION, 65536, missing=True)
            digest = hashlib.sha256(json.dumps(binding, sort_keys=True,
                                              separators=(",", ":")).encode()).hexdigest()
            found = False
            for profile in binding["profiles"]:
                route = execution_route(profile, alias)
                config = execution.get(alias, {}).get(profile, {}).get("toolchain",
                                                                         default_toolchain(execution, profile))
                if config is None:
                    continue
                identity = WorkspaceWSL._identity(route, _environment(config), digest)
                if legacy_history(jobs, alias, entry, profile, execution=identity):
                    found = True
            if not found:
                raise PermissionError("LEGACY_INFISICAL_HISTORY_REQUIRED")
        details = client.project_details()
        if details[0] != metadata["id"]:
            raise PermissionError("LEGACY_INFISICAL_IDENTITY_MISMATCH")
        for key in PATH_FIELDS:
            if key in binding:
                client.secrets(details[0], binding[key])  # metadata only
        if (client.project_details() != details
                or client.project_metadata() != metadata):
            raise PermissionError("LEGACY_INFISICAL_IDENTITY_MISMATCH")


def reconcile_legacy(root, alias, resource):
    """Owner-local, explicit repair. Add only identity to a proven binding."""
    from .infisical import (PROJECT_ENROLLMENT, SCOPE_FIELDS, PATH_FIELDS, binding_write_lock,
                            validate_binding, validate_enrollment, reservation)
    from .worker import exclusive_worker
    from .workspace_preflight import binding_digest
    from .remote_wsl import PENDING_EFFECT
    if resource not in {*QA_PROFILES, "infisical"}:
        raise ValueError("LEGACY_RESOURCE_INVALID")
    with local_change(root) as state:
        runtime = root / "service/runtime.json"
        entries = registry_entries(runtime)
        entry = entries[alias]
        repo_id = entry["repository_id"]
        checkout = Path(entry["config"]).parent.parent
        original = binding_digest(entry, checkout)
        verification = verify_project(root, alias)
        path = state / (BINDINGS if resource == "infisical" else SUPERVISED_EXECUTION)
        jobs = Jobs(state, Policy([]), read_only=True)
        with exclusive_worker(jobs), binding_write_lock(state):
            raw, data = raw_config(path, 65536)
            binding = data.get(alias) if resource == "infisical" else data.get(alias, {}).get(resource)
            if not isinstance(binding, dict) or not binding:
                raise PermissionError("LEGACY_BINDING_UNAVAILABLE")
            if "repository_id" in binding:
                if type(binding["repository_id"]) is not int or binding["repository_id"] != repo_id:
                    raise PermissionError("LEGACY_REPOSITORY_MISMATCH")
                return False
            def current():
                if (registry_entries(runtime) != entries or binding_digest(entry, checkout) != original
                        or read_project_binding(Path(entry["config"])) != (alias, entry["repository"], repo_id)
                        or raw_config(path, 65536)[0] != raw):
                    raise PermissionError("LEGACY_BINDING_CHANGED")
            current()
            with jobs.transaction() as conn:
                table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                     "AND name='remote_wsl_inputs'").fetchone()
                if table and conn.execute("SELECT 1 FROM remote_wsl_inputs i JOIN jobs j ON j.id=i.job_id "
                                          "WHERE i.project=? AND (j.state IN ('QUEUED','RUNNING') OR ("
                                          + PENDING_EFFECT + ")) LIMIT 1", (alias,)).fetchone():
                    raise PermissionError("RECONCILE_EXISTING_ENROLLMENT_JOB")
                if conn.execute("SELECT 1 FROM workspace_inputs i JOIN jobs j ON j.id=i.job_id "
                                "WHERE json_extract(i.request,'$.project')=? "
                                "AND j.state IN ('QUEUED','RUNNING') LIMIT 1", (alias,)).fetchone():
                    raise PermissionError("LEGACY_JOB_ACTIVE")
            if resource == "infisical":
                validate_binding(binding)
                # A legacy scoped policy must not gain authority through an unrelated binding.
                scoped = data.get(PROJECT_ENROLLMENT, {}).get(alias)
                if scoped is not None:
                    validate_enrollment(scoped, scoped=True)
                    if (scoped.get("repository_id") != repo_id
                            or any(scoped.get(k) != binding.get(k) for k in SCOPE_FIELDS)
                            or any(scoped.get(k) != binding.get(k) for k in (*PATH_FIELDS, "writer")
                                   if k in scoped)):
                        raise PermissionError("LEGACY_INFISICAL_POLICY_AMBIGUOUS")
                marker = reservation(binding["organization_id"], repo_id)
                for other, value in data.items():
                    if other == alias or other.startswith("$"):
                        continue
                    validate_binding(value)
                    if (value["region"] == binding["region"]
                            and value["organization_id"] == binding["organization_id"]
                            and (("project_id" in binding and value.get("project_id") == binding["project_id"])
                                 or value.get("new_project", {}).get("slug") == marker["slug"])):
                        raise PermissionError("LEGACY_INFISICAL_HISTORY_AMBIGUOUS")
                verify_legacy_infisical(state, jobs, alias, entry, binding, current)
            else:
                verify_legacy_qa(state, jobs, alias, entry, resource, binding)
            if verify_project(root, alias) != verification:
                raise PermissionError("LEGACY_BINDING_CHANGED")
            current()
            binding["repository_id"] = repo_id
            return write_private(path, raw, data)


def configure_profiles(state, alias, repository_id, selected, checkout):
    from .android_qa import AndroidQATools, QASignerBinding
    from .execution import _environment

    profiles = set(selected) & {*PROFILES, CODEX_PROFILE}
    if not profiles:
        return False
    path = state / SUPERVISED_EXECUTION
    raw, data = raw_config(path, 65536, missing=True)
    for profile in sorted(profiles):
        existing = data.get(alias, {}).get(profile, {})
        if profile in QA_PROFILES and existing and existing.get("repository_id") != repository_id:
            raise PermissionError("QA_REPOSITORY_BINDING_REQUIRED")
        choices = [per_project[profile]["toolchain"] for key, per_project in data.items()
                   if key != "$toolchains" and "toolchain" in per_project.get(profile, {})]
        known = existing.get("toolchain", data.get("$toolchains", {}).get(profile))
        if known is None and choices:
            if any(choice != choices[0] for choice in choices):
                raise ValueError("TOOLCHAIN_AMBIGUOUS")
            known = choices[0]
        required = ("codex",) if profile == CODEX_PROFILE else (
            ("flutter",) if profile.startswith("flutter-") else ("node", "npm"))
        environment = known or discover_toolchain(required, checkout, android=profile in QA_PROFILES or "apk" in profile)
        _environment(environment)
        if not all(shutil.which(tool, path=environment["PATH"]) for tool in required):
            raise ValueError("TOOLCHAIN_MISSING")
        if known is None:
            data.setdefault("$toolchains", {})[profile] = environment
        if profile in QA_PROFILES and not {"qa", "qa_signing"} <= set(existing):
            java = environment.get("JAVA_HOME")
            sdk = environment.get("ANDROID_SDK_ROOT", environment.get("ANDROID_HOME"))
            tools = sdk_build_tools(sdk)
            if not java or not tools:
                raise ValueError("ANDROID_SIGNING_TOOLS_MISSING")
            AndroidQATools(java, tools)
            package = input("Identificador Android de la app QA: ").strip()
            native = "native"
            if profile == "expo-apk-qa" and not (checkout / "android/gradlew").is_file():
                native = input("Modo Expo (managed-expo / managed-script): ").strip()
                if native not in {"managed-expo", "managed-script"}:
                    raise ValueError("EXPO_NATIVE_MODE_REQUIRED")
            qa = {"native": native} if profile == "expo-apk-qa" else {}
            signer = {"package": package, "java_home": java, "build_tools": str(tools)}
            QASignerBinding(signer)
            qa_plan(profile, qa)
            data.setdefault(alias, {})[profile] = {**existing, "qa": qa, "qa_signing": signer,
                                                            "repository_id": repository_id}
    return write_private(path, raw, data)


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


def configure_codex_toolchain(root):
    """Bind the installed Codex CLI to the Bridge without a project or execution grant."""
    from .execution import _environment
    from .workspace_jobs import default_toolchain
    with local_change(root) as state:
        path = state / SUPERVISED_EXECUTION
        raw, data = raw_config(path, 65536, missing=True)
        current = default_toolchain(data, CODEX_PROFILE)
        if current is not None:
            if shutil.which("codex", path=_environment(current)["PATH"]):
                return False
            raise ValueError("CONFIGURED_CODEX_TOOLCHAIN_UNAVAILABLE")
        configured = any(CODEX_PROFILE in profiles for alias, profiles in data.items() if alias != "$toolchains")
        if configured:
            raise ValueError("CODEX_TOOLCHAIN_AMBIGUOUS")
        toolchain = discover_toolchain(("codex",), root, android=False)
        _environment(toolchain)
        data.setdefault("$toolchains", {})[CODEX_PROFILE] = toolchain
        return write_private(path, raw, data)


def project_change(root, alias, selected, enabled):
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
        updated = change_grants(current, selected, enabled)
        changed = False
        if enabled:
            if any(name.startswith("infisical-") for name in selected):
                if not os.path.lexists(state / BINDINGS):
                    raise ValueError("INFISICAL_POLICY_REQUIRED")
                bindings = InfisicalBindings(state, data, entries=entries)
                bindings.check_binding(alias)
                policy = bindings.enrollment_policy(alias)
                if alias not in bindings.bindings and policy is None:
                    raise ValueError("INFISICAL_POLICY_REQUIRED")
                if "infisical-write" in selected and "writer" not in bindings.bindings.get(alias, policy or {}):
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


def enable_selected(root, alias, selected):
    """Keep independent successes when an optional prerequisite is missing."""
    ordered = sorted(set(selected), key=lambda name: (
        name.startswith("infisical-") or name == "drive-delivery", name))
    outcomes = {}
    for group in ordered:
        try:
            changed = project_change(root, alias, [group], True)
            outcomes[group] = "guardado" if changed else "ya configurado"
        except OPERATION_ERRORS as exc:
            outcomes[group] = "pendiente · " + category(exc)
    if "infisical-enroll" in outcomes and not outcomes["infisical-enroll"].startswith("pendiente"):
        try:
            apply_infisical(root, alias, create=False)
            outcomes["infisical-enroll"] = "binding verificado"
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
        normalized = validate_config(data)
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


def configure_github_reader(root):
    from .github_operational import CONFIG_DIR
    with local_change(root):
        directory = root / CONFIG_DIR
        program = Path("/usr/bin/gh")
        if not program.is_file():
            raise ValueError("SYSTEM_GITHUB_CLI_REQUIRED")

        def command(path, *args, input_data=None):
            return subprocess.run([str(program), "auth", *args], input=input_data, text=True,
                                  stdin=subprocess.DEVNULL if input_data is None else None,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
                                  env={"PATH": "/usr/bin:/bin", "HOME": str(path), "GH_CONFIG_DIR": str(path),
                                       "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1"}).returncode

        if os.path.lexists(directory):
            private_directory(directory)
            if command(directory, "status", "--hostname", "github.com"):
                raise PermissionError("REVIEW_DEDICATED_GITHUB_CREDENTIAL")
            return False
        token = hidden("Credencial existente de lectura GitHub: ")
        if not token or len(token) > 2048 or any(char.isspace() for char in token):
            raise ValueError("INVALID_GITHUB_CREDENTIAL")
        with tempfile.TemporaryDirectory(dir=root, prefix=".github-reader-") as stage:
            staged = Path(stage)
            if command(staged, "login", "--hostname", "github.com", "--with-token", "--insecure-storage", input_data=token + "\n"):
                raise PermissionError("GITHUB_READ_CREDENTIAL_REJECTED")
            if command(staged, "status", "--hostname", "github.com"):
                raise PermissionError("GITHUB_READ_CREDENTIAL_UNCONFIRMED")
            if os.path.lexists(directory):
                raise PermissionError("GITHUB_READ_CONFIGURATION_CHANGED")
            # Keep only the official CLI configuration in the existing private location.
            os.rename(staged, directory)
            sync_dir(root)
        return True


def configure_resend(root, project, enabled, *, configure_only=False):
    from .notifications import EMAIL
    with local_change(root) as state:
        if project != "installation" and project not in registry_entries(root / "service/runtime.json"):
            raise PermissionError("REGISTER_PROJECT_FIRST")
        path = state / "resend.json"
        raw, data = raw_config(path, 16384, missing=True)
        timestamp = now()
        if raw is None:
            if not enabled and not configure_only:
                return False
            sender = input("Remitente verificado en Resend: ").strip()
            key = hidden("Credencial Resend de solo envío: ")
            data = {"from": sender, "api_key": key, "enabled_since": timestamp, "recipients": {}}
        else:
            data = validate_config(data)
        if configure_only:
            return write_private(path, raw, validate_config(data), 16384)
        address = input("Correo interno autorizado (vacío cancela): ").strip()
        if not address:
            return False
        if len(address) > 254 or not EMAIL.fullmatch(address):
            raise ValueError("INVALID_INTERNAL_RECIPIENT")
        modified = resend_scope(data, project, address, enabled, timestamp)
        return write_private(path, raw, validate_config(modified), 16384)


def configure_infisical(root):
    from .infisical import binding_write_lock, validate_enrollment, SLUG
    with local_change(root) as state:
        path = state / BINDINGS
        raw, data = raw_config(path, 65536, missing=True)
        policy = data.get(ENROLLMENT)
        if policy is None:
            policy = {
                "region": input("Región Infisical (us/eu): ").strip(),
                "organization_slug": input("Slug de organización: ").strip(),
                "organization_id": input("ID de organización (UUID): ").strip(),
                "environment": input("Entorno (dev/staging): ").strip(),
                "reader": input("Etiqueta privada de la identidad lectora: ").strip(),
                "creator": input("Etiqueta privada de la identidad de creación: ").strip(),
            }
            for kind in ("public", "private"):
                value = input("Carpeta " + kind + " autorizada (vacío omite): ").strip()
                if value:
                    policy[kind + "_path"] = value
            validate_enrollment(policy)
        identities = state / "infisical-identities"
        identities.mkdir(mode=0o700, exist_ok=True)
        private_directory(identities)
        for role in ("reader", "creator"):
            label = policy[role]
            if not SLUG.fullmatch(label):
                raise ValueError("INVALID_INFISICAL_IDENTITY")
            credential = identities / (label + ".json")
            previous, _ = raw_config(credential, 8192, missing=True)
            if previous is None:
                value = {"clientId": hidden("Universal Auth client ID (" + role + "): "),
                         "clientSecret": hidden("Universal Auth client secret (" + role + "): ")}
                if not all(0 < len(item) <= 2048 and item.isascii() and item.isprintable()
                           and not any(char.isspace() for char in item) for item in value.values()):
                    raise ValueError("INVALID_INFISICAL_IDENTITY")
                with tempfile.TemporaryDirectory(dir=identities) as stage:
                    candidate = Path(stage) / "identity.json"
                    write_private(candidate, None, value, 8192)
                    with InfisicalClient(policy, candidate, lambda: None) as client:
                        client.login()
                    write_private(credential, previous, value, 8192)
            else:
                with InfisicalClient(policy, credential, lambda: None) as client:
                    client.login()
        data[ENROLLMENT] = policy
        with binding_write_lock(state):
            return write_private(path, raw, data)


def local_policy(root):
    from .github_operational import read_runtime
    state = root / "state"
    verifier = load_config(root / "oauth.json", state)
    grants = [(verifier.subject, "read", "disposable")]
    runtime = root / "service/runtime.json"
    if "github_projects" not in read_runtime(runtime):
        return verifier, Policy(grants)
    from .workspace_jobs import load_supervised_workspace_policy
    policy = load_supervised_workspace_policy(verifier, grants, supervised=True, multi=True)
    return verifier, policy


def observe_jobs(root, *, job=None, filters=None):
    from .observability import job_access, redact_delivery
    verifier, policy = local_policy(root)
    actor = verifier.subject
    supervised = type(policy) is SupervisedWorkspacePolicy
    jobs = Jobs(verifier.state_dir, policy, read_only=True)

    def check():
        if not verifier.enabled():
            raise PermissionError("BROWSER_OPT_IN_REQUIRED")

    def access(job_id):
        check()
        return job_access(jobs, actor, job_id, workspace=supervised,
                          allow_execute=supervised)

    if job is not None:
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
    if filters.get("project") and supervised:
        filters["project"] = policy.canonical_project(filters["project"])
    return list_authorized(jobs, actor, access, check, **filters)


def apply_infisical(root, project, *, create):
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

            def check():
                policy.canonical_project(project)
                policy.require(actor, operation, project)

            def scope(eligible, *, verify):
                return policy.enrollment_scope(actor, project, eligible, verify=verify)

            check()
            handler = bindings.create if create else bindings.enroll
            result = handler(project, check, scope=scope)
            check()
            print("Infisical: " + result["status"])



def pending_legacy(execution, bindings, alias):
    """Expose only fixed resource names, never binding contents or credentials."""
    profiles = execution.get(alias, {})
    pending = [profile for profile in sorted(QA_PROFILES)
               if isinstance(profiles, dict) and isinstance(profiles.get(profile), dict)
               and {"qa", "qa_signing"} <= set(profiles[profile])
               and "repository_id" not in profiles[profile]]
    binding = bindings.get(alias)
    if isinstance(binding, dict) and "repository_id" not in binding:
        pending.append("infisical")
    return pending


def local_status(root):
    """Enumerate only local configuration and sanitized observation."""
    from .github_operational import read_runtime
    from .methodology import installed_receipt
    state = root / "state"
    private_directory(state)
    load_config(root / "oauth.json", state)
    result = {"prepared": False, "revision": installed_receipt()["sha"]}
    if not os.path.lexists(root / "service/runtime.json"):
        return result
    unit = prepared_unit(root)
    result.update(prepared=True, service=snapshot(unit))
    runtime = root / "service/runtime.json"
    entries = registry_entries(runtime) if "github_projects" in read_runtime(runtime) else {}
    try:
        _, grants = raw_config(state / SUPERVISED_GRANTS, 65536, missing=True)
        validate_grants(grants)
        grants_readable = True
    except (OSError, ValueError, TypeError):
        grants, grants_readable = {}, False
    try:
        cfg = resend_config(state)
    except (OSError, ValueError):
        cfg = None
    try:
        bindings = InfisicalBindings(state, grants, entries=entries, allow_missing=True)
        reader_ok = bindings.enrollment and reader_credential(state, bindings.enrollment).is_file()
    except (OSError, ValueError, TypeError):
        bindings, reader_ok = None, False
    try:
        _, execution = raw_config(state / SUPERVISED_EXECUTION, 65536, missing=True)
    except (OSError, ValueError, TypeError):
        execution = {}
    try:
        _, drive = raw_config(state / "drive-delivery/binding.json", 16384, missing=True)
    except (OSError, ValueError):
        drive = {}
    result.update(
        consent={name: marker_present(state / filename) for name, filename in
                 {**INSTANCE_FLAGS, "github": FLAG, "admin": MANIFEST}.items()},
        infisical={"policy": bool(bindings and bindings.enrollment), "reader_configured": bool(reader_ok)},
        resend={"configured": cfg is not None,
                "installation_scope": sum("installation" in values for values in cfg["recipients"].values()) if cfg else 0},
        drive={"configured": drive.get("state") == "READY",
               "credential_present": (state / "drive-delivery/credentials.json").is_file()},
        projects={alias: {"repository": entry["repository"], "repository_id": entry["repository_id"],
                          "config": entry["config"], "grants": grants.get(alias, []),
                          "grants_readable": grants_readable, "infisical": bool(bindings and alias in bindings.bindings),
                          "legacy_pending": pending_legacy(execution, bindings.bindings if bindings else {}, alias),
                          "resend_scopes": sum(alias in values for values in cfg["recipients"].values()) if cfg else 0}
                  for alias, entry in entries.items()},
    )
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
    monitor = commands.add_parser("jobs")
    for field in ("project", "resource", "state", "since", "cursor", "job"):
        monitor.add_argument("--" + field)
    monitor.add_argument("--limit", type=int, default=20)
    verify = commands.add_parser("verify-project")
    verify.add_argument("alias")
    commands.add_parser("verify-drive")
    repair = commands.add_parser("reconcile-legacy")
    repair.add_argument("alias")
    repair.add_argument("resource", choices=(*sorted(QA_PROFILES), "infisical"))
    install = commands.add_parser("installation")
    install.add_argument("capability", choices=(*INSTANCE_FLAGS, "admin", "github"))
    install.add_argument("mode", choices=("enable", "revoke"))
    register = commands.add_parser("register")
    register.add_argument("config", type=Path)
    revoke = commands.add_parser("unregister")
    revoke.add_argument("alias")
    grants = commands.add_parser("project")
    grants.add_argument("alias")
    grants.add_argument("mode", choices=("enable", "revoke"))
    grants.add_argument("groups", nargs="+", choices=tuple(GROUPS))
    mail = commands.add_parser("resend")
    mail.add_argument("project")
    mail.add_argument("mode", choices=("enable", "revoke", "configure"))
    commands.add_parser("infisical")
    commands.add_parser("github-reader")
    commands.add_parser("codex-toolchain")
    infisical_project = commands.add_parser("infisical-project")
    infisical_project.add_argument("alias")
    infisical_project.add_argument("operation", choices=("create", "enroll"))
    args = parser.parse_args()
    os.umask(0o077)
    root, action = args.root, args.command
    try:
        prepared = {"identity", "jobs", "verify-project", "verify-drive"}
        if action in prepared:
            prepared_unit(root)
        if action == "capabilities":
            print(json.dumps(list(GROUPS)))
            return
        if action == "status":
            print(json.dumps(local_status(root)))
            return
        if action == "identity":
            print(json.dumps(repository_identity(root, args.repository)))
            return
        if action == "jobs":
            fields = {field: getattr(args, field) for field in ("project", "resource", "state", "since", "cursor", "limit")}
            print(json.dumps(observe_jobs(root, job=args.job, filters=fields)))
            return
        if action == "verify-project":
            print(json.dumps(verify_project(root, args.alias)))
            return
        if action == "verify-drive":
            verify_drive(root / "state")
            print(json.dumps({"verified": True}))
            return
        if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.getuid() == 0:
            raise PermissionError("LOCAL_INTERACTIVE_OWNER_REQUIRED")
        if input("Aplica únicamente el alcance mostrado en Project OS. Escribe sí para continuar: ").strip().casefold() not in {"sí", "si"}:
            print("Cancelado.")
            raise SystemExit(2)
        enabled = getattr(args, "mode", "") == "enable"
        if action == "installation":
            changed = installation(root, args.capability, enabled)
        elif action == "register":
            changed, _ = update_runtime(root, config=args.config)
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
            changed = project_change(root, args.alias, args.groups, False)
        elif action == "reconcile-legacy":
            changed = reconcile_legacy(root, args.alias, args.resource)
        elif action == "resend":
            changed = configure_resend(root, args.project, enabled, configure_only=args.mode == "configure")
        elif action == "codex-toolchain":
            changed = configure_codex_toolchain(root)
        elif action == "github-reader":
            changed = configure_github_reader(root)
        elif action == "infisical-project":
            apply_infisical(root, args.alias, create=args.operation == "create")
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

"""Policy for the protected canonical main and its exact integrated CI."""
import base64
import fcntl
import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

REPO = "codefusion-repo/project-os-v3"
ORIGIN = "https://github.com/" + REPO + ".git"
REPO_ID = 1456935737
WORKFLOW_ID = 417662346
WORKFLOW_PATH = ".github/workflows/selector-ci.yml"
APP_ID = 15368
CHECKS = frozenset({"tests", "probe", "dependency-evidence", "build-backend-evidence"})
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")


class ProjectError(ValueError):
    pass


def canonical_json(endpoint):
    """Read public metadata without CLI credentials, proxies or redirects."""
    url = "https://api.github.com/repos/" + REPO + "/" + endpoint
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "project-os-v3"})

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=10) as response:
            payload = response.read(1024 * 1024 + 1)
            if response.status != 200 or response.geturl() != url or len(payload) > 1024 * 1024:
                raise ValueError()
            return json.loads(payload)
    except urllib.error.HTTPError as exc:
        reset = exc.headers.get("X-RateLimit-Reset", "")
        retry = exc.headers.get("Retry-After", "")
        detail = ""
        if exc.code in (403, 429) and exc.headers.get("X-RateLimit-Remaining") == "0":
            detail = " Cuota pública agotada." + (" Reset Unix UTC: " + reset if reset.isdecimal() else "")
        elif exc.code == 429 or exc.code == 403 and retry:
            detail = " Límite de solicitudes." + (" Retry-After: " + retry + " s" if retry.isdecimal() else "")
        raise ProjectError(f"GitHub HTTP {exc.code}.{detail} Conserva la instalación y repite cuando corresponda.") from exc
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ProjectError("No se pudo consultar evidencia pública del repositorio canónico.") from exc


def canonical_main(*, api=None):
    api = api or canonical_json
    try:
        ref = api("git/ref/heads/main")
        sha = ref["object"]["sha"]
        if not SHA.fullmatch(sha):
            raise ValueError()
        return sha
    except ProjectError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise ProjectError("No se confirmó main del remoto oficial.") from exc


def complete(result, key):
    rows = result[key]
    if not isinstance(rows, list) or result["total_count"] != len(rows):
        raise ProjectError("Respuesta de CI incompleta.")
    return rows


def integrated_run(run, sha):
    return (run["workflow_id"] == WORKFLOW_ID and run["path"].split("@", 1)[0] == WORKFLOW_PATH
            and run["event"] == "push" and run["head_branch"] == "main" and run["head_sha"] == sha
            and run["repository"]["id"] == REPO_ID and run["head_repository"]["id"] == REPO_ID)


def administrative_source(code, policy):
    first, rest = code.split(b"\n", 1)
    return (first + b"\nPOLICY = __import__(\"base64\").b64decode(\""
            + base64.b64encode(policy) + b"\")\n" + rest)


def previous_administrative_source(previous, current, official, *, api=None, hint=None):
    """Recognize prior official bytes for replacement, never for execution."""
    api = api or canonical_json
    hints = [hint, None] if hint and SHA.fullmatch(hint) and hint != current else [None]
    seen = set()
    for candidate in hints:
        page = 1
        while True:
            endpoint = (f"actions/workflows/{WORKFLOW_ID}/runs?event=push&branch=main"
                        f"&status=success&per_page=100&page={page}")
            if candidate:
                endpoint += "&head_sha=" + candidate
            runs = api(endpoint)["workflow_runs"]
            for run in runs:
                revision = run["head_sha"]
                if (revision == current or not SHA.fullmatch(revision)
                        or candidate and revision != candidate or revision in seen
                        or not integrated_run(run, revision)
                        or run["status"] != "completed" or run["conclusion"] != "success"):
                    continue
                seen.add(revision)
                try:
                    code, policy = official("tools/wsl.py", revision), official(POLICY, revision)
                except urllib.error.HTTPError as exc:
                    if exc.code != 404:
                        raise
                    continue
                first, rest = code.split(b"\n", 1)
                legacy = first + b"\nPOLICY = " + repr(policy).encode() + b"\n" + rest
                if previous in (administrative_source(code, policy), legacy):
                    return True
            if candidate or len(runs) < 100:
                break
            page += 1
    return False

@contextmanager
def public_check(_step):
    try:
        yield
    except ProjectError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ProjectError("No se confirmó la evidencia pública de la revisión integrada.") from exc


def successful_run(sha, *, api=None, step=public_check, expected=None):
    """Accredit the exact integrated workflow once; its mandatory jobs run in CI."""
    api = api or canonical_json
    with step("github_run"):
        if not SHA.fullmatch(sha):
            raise ProjectError("Revisión inválida.")
        runs = complete(api("actions/runs?head_sha=" + sha + "&event=push&branch=main&per_page=100"),
                        "workflow_runs")
        matching = [run for run in runs if integrated_run(run, sha)]
        run = max(matching, key=lambda row: row["id"])
        run_id, attempt = run["id"], run["run_attempt"]
        if (type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0
                or run["status"] != "completed" or run["conclusion"] != "success"
                or expected is not None and run_id != expected):
            raise ProjectError("CI integrado pendiente, fallido o distinto del autorizado.")
        return run


def wheel_receipt(sha, run_id, attempt, *, api, expected=None):
    artifacts = complete(api(f"actions/runs/{run_id}/artifacts?per_page=100"), "artifacts")
    prefix = f"maintenance-wheel-{attempt}-"
    artifact, = [item for item in artifacts if item["name"].startswith(prefix)]
    identity = artifact["workflow_run"]
    wheel = artifact["name"][len(prefix):]
    if (artifact["expired"] is not False or not DIGEST.fullmatch(wheel)
            or identity["id"] != run_id or identity["repository_id"] != REPO_ID
            or identity["head_repository_id"] != REPO_ID or identity["head_branch"] != "main"
            or identity["head_sha"] != sha or expected is not None and wheel != expected):
        raise ProjectError("Receipt de wheel inválido, vencido o distinto del autorizado.")
    return wheel


def evidence(sha, *, api=None, step=public_check, expected=None):
    """Full wheel and maintenance evidence, only for the Bridge lifecycle."""
    api = api or canonical_json
    run = successful_run(sha, api=api, step=step, expected=expected[0] if expected else None)
    run_id, attempt = run["id"], run["run_attempt"]
    with step("github_rules"):
        rules = api("rules/branches/main")
        if not any(rule["type"] == "pull_request" for rule in rules):
            raise ProjectError("No se confirmó la protección de main.")
        required = {(check["context"], check["integration_id"])
                    for rule in rules if rule["type"] == "required_status_checks"
                    for check in rule["parameters"]["required_status_checks"]}
        if not {(name, APP_ID) for name in CHECKS} <= required:
            raise ProjectError("No se confirmaron los cuatro checks requeridos.")
    with step("github_checks"):
        jobs = complete(api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"), "jobs")
        names = [job["name"] for job in jobs if job["name"] in CHECKS]
        if set(names) != CHECKS or len(names) != len(CHECKS) or any(
                job["head_sha"] != sha or job["status"] != "completed" or job["conclusion"] != "success"
                for job in jobs if job["name"] in CHECKS):
            raise ProjectError("Fallaron los jobs exactos del intento de CI.")
        checks = complete(api(f"commits/{sha}/check-runs?per_page=100"), "check_runs")
        passed = {(check["name"], check["app"]["id"]) for check in checks
                  if check["head_sha"] == sha and check["check_suite"]["id"] == run["check_suite_id"]
                  and check["status"] == "completed" and check["conclusion"] == "success"}
        if not required <= passed:
            raise ProjectError("Fallaron los checks requeridos del SHA integrado.")
    with step("wheel_evidence"):
        wheel = wheel_receipt(sha, run_id, attempt, api=api, expected=expected[1] if expected else None)
    with step("github_main"):
        if canonical_main(api=api) != sha:
            raise ProjectError("main cambió durante la verificación.")
    return run_id, wheel


def approved_bootstrap(revision, *, api=None, initial=False):
    if initial:
        # The exact successful workflow already ran the required jobs.
        # First installation needs its wheel, not a second audit of CI policy.
        api = api or canonical_json
        run = successful_run(revision, api=api)
        with public_check("wheel_evidence"):
            wheel = wheel_receipt(revision, run["id"], run["run_attempt"], api=api)
        if canonical_main(api=api) != revision:
            raise ProjectError("main cambió durante la verificación.")
        return wheel
    if canonical_main(api=api) != revision:
        raise ProjectError("main cambió respecto de la revisión seleccionada.")
    return evidence(revision, api=api)[1]


INSTALL_REF = "refs/project-os/installed-v1"
INTEGRATED_REF = "refs/project-os/integrated-main-v1"
POLICY = "local-bridge/src/project_os_bridge/distribution.py"
UI = "local-bridge/src/project_os_bridge/distribution_ui.py"
LAUNCHER = "tools/launcher.py"
RECEIPT = ".project-os-bridge-install.json"
PENDING = ".git/project-os-ui-pending"
HOST = "/usr/bin/python3"
MANAGED_DIRECTORY = ".local/share/luchtar"


def managed_path():
    return Path.home() / MANAGED_DIRECTORY


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def parse_receipt(raw):
    data = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(data, dict) or set(data) != {"sha", "wheel_sha256"}
            or not isinstance(data["sha"], str) or not SHA.fullmatch(data["sha"])
            or not isinstance(data["wheel_sha256"], str) or not DIGEST.fullmatch(data["wheel_sha256"])):
        raise ValueError("Invalid receipt")
    return data


PUBLIC_LAUNCHER = "luchtar"


def launcher_path():
    directory = Path.home() / ".local/bin"
    public = directory / PUBLIC_LAUNCHER
    legacy = directory / "project-os"
    if public.is_symlink():
        if os.readlink(public) != legacy.name or not present(managed_path()):
            raise ProjectError("Alias de launcher ajeno. Se conserva.")
        return legacy
    if present(legacy):
        if present(public):
            raise ProjectError("Hay dos rutas de launcher. Se conservan; revisa su procedencia.")
        return legacy
    return public


def publish_public_launcher(kit, path, revision):
    """Expose one verified executable under the public name on legacy installs."""
    if path != Path.home() / ".local/bin/project-os":
        return
    public = path.with_name(PUBLIC_LAUNCHER)
    if present(public):
        if launcher_path() != path:
            raise ProjectError("Alias de launcher ajeno. Se conserva.")
        return
    with installation_lock(kit):
        if checkout(kit, launcher=path)[:2] != ((revision, revision, revision), None):
            return
        if launcher_path() != path:
            raise ProjectError("Cambió la ruta del launcher. Se conserva.")
        load_blob(kit, revision, UI).check_launcher(kit, path, revision)
        if not present(public):
            public.symlink_to(path.name)
            sync_dir(path.parent)


def git(kit, *args, raw=False, lock_fd=None):
    output = subprocess.check_output(
        ["/usr/bin/git", "-C", str(kit), "-c", "core.hooksPath=/dev/null",
         "-c", "core.fsmonitor=false", "-c", "http.followRedirects=false",
         "-c", "fetch.fsckObjects=true", "-c", "core.fsync=reference", *args],
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1",
             "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
        stderr=subprocess.DEVNULL, timeout=120, pass_fds=() if lock_fd is None else (lock_fd,))
    return output if raw else output.decode().rstrip("\n")


def blob(kit, revision, relative):
    entry = git(kit, "ls-tree", "-z", revision, "--", relative, raw=True)
    metadata, _, path = entry.partition(b"\t")
    if not metadata.startswith((b"100644 blob ", b"100755 blob ")) or path != relative.encode() + b"\0":
        raise ProjectError("Falta un archivo regular de la distribución acreditada.")
    data = git(kit, "show", revision + ":" + relative, raw=True)
    oid = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    if metadata.split()[-1] != oid.encode():
        raise ProjectError("El blob Git no coincide con la revisión acreditada.")
    return data


def load_blob(kit, revision, relative):
    filename = str(kit / relative)
    scope = {"__name__": Path(relative).stem, "__file__": filename, "policy": SimpleNamespace(**globals())}
    exec(compile(blob(kit, revision, relative), filename, "exec"), scope)
    return SimpleNamespace(**scope)


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def private_dir(path, *, mask=0o077):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & mask or path.resolve(strict=True) != path):
        raise ProjectError("La ruta de instalación es ajena o insegura. Se conserva.")


def installation_parent(kit, home, *, create=False):
    for ancestor in reversed(home.parents):
        info = ancestor.lstat()
        sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
                or info.st_mode & 0o022 and not sticky):
            raise ProjectError("Un directorio padre de la instalación es inseguro. Se conserva.")
    private_dir(home, mask=0o022)
    for directory in (kit.parent.parent, kit.parent):
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if not present(directory):
            break
        private_dir(directory, mask=0o022)
    if any(present(parent / ".git") for parent in kit.parents):
        raise ProjectError("La instalación debe estar fuera de un proyecto Git.")


def private_file(path, limit, *, mode=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size > limit
                or mode is not None and stat.S_IMODE(info.st_mode) != mode):
            raise ProjectError("El archivo gestionado es ajeno o inseguro. Se conserva.")
        return stream.read(limit + 1)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_file(path, data, *, mode=0o600, replace=False):
    fd, temporary = tempfile.mkstemp(prefix=".project-os-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            publish_new(Path(temporary), path)
        sync_dir(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def publish_new(source, target):
    subprocess.run(["/usr/bin/mv", "-nT", "--", str(source), str(target)], check=True)
    if source.exists():
        raise ProjectError("El destino se ocupó antes de la publicación. Se conserva.")


@contextmanager
def installation_lock(kit):
    private_dir(kit)
    private_dir(kit / ".git")
    fd = os.open(kit / ".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def first_parent(kit, ancestor, revision):
    return ancestor in git(kit, "rev-list", "--first-parent", revision).splitlines()


def checkout(kit, *, launcher=None):
    keys = git(kit, "config", "--local", "--no-includes", "--name-only", "--list").lower().splitlines()
    if (any(key.startswith(("url.", "include.", "includeif.", "http.", "filter.")) for key in keys)
            or git(kit, "rev-parse", "--show-toplevel") != str(kit)
            or git(kit, "config", "--local", "--get-all", "remote.origin.url") != ORIGIN
            or git(kit, "symbolic-ref", "--quiet", "--short", "HEAD") != "main"
            or any(not row.startswith("H ") for row in git(kit, "ls-files", "-v").splitlines())
            or any(os.path.lexists(kit / ".git" / name) for name in
                   ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG"))):
        raise ProjectError("La distribución no tiene el origen, rama o checkout limpio esperados. Se conserva.")
    head = git(kit, "rev-parse", "--verify", "HEAD")
    bound = git(kit, "show-ref", "--verify", "--hash", INSTALL_REF)
    integrated = git(kit, "show-ref", "--verify", "--hash", INTEGRATED_REF)
    if not all(SHA.fullmatch(sha) for sha in (head, bound, integrated)) or not first_parent(kit, bound, integrated):
        raise ProjectError("Distribución sin refs de instalación verificables. Se conserva.")
    state = head, bound, integrated
    attempt = pending_attempt(kit, launcher, *state) if launcher is not None else None
    status = git(kit, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", raw=True)
    tree = head
    if status:
        # Git may publish the index and worktree before updating main.
        # Only the other complete tree of this exact precommit attempt is safe.
        if (not attempt or bound != attempt[0] or integrated != attempt[1]
                or any(row[1:2] != b" " for row in status.split(b"\0")[:-1])):
            raise ProjectError("La distribución no tiene el checkout limpio esperado. Se conserva.")
        tree = bound if head == integrated else integrated
        if git(kit, "diff-index", "--cached", "--name-only", tree, "--"):
            raise ProjectError("La distribución no tiene el checkout limpio esperado. Se conserva.")
    return state, attempt, tree


def move_checkout(kit, head, tree, target, lock_fd):
    # A partial publication already has the exact destination tree. Align
    # main by CAS before moving again; the installed ref and journal stay put.
    if head != tree:
        git(kit, "update-ref", "refs/heads/main", tree, head, lock_fd=lock_fd)
    if tree != target:
        git(kit, "checkout", "--no-overwrite-ignore", "-B", "main", target, lock_fd=lock_fd)


def check_git_main(kit, target):
    try:
        remote = git(kit, "ls-remote", "--exit-code", ORIGIN, "refs/heads/main")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProjectError("No se pudo consultar main por el transporte Git canónico.") from exc
    if remote != target + "\trefs/heads/main":
        raise ProjectError("main cambió durante la preparación. Se conserva la instalación.")


def fetch_revision(kit, target, *, lock_fd=None):
    git(kit, "fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head", ORIGIN, target, lock_fd=lock_fd)
    if git(kit, "rev-parse", "--verify", target + "^{commit}") != target:
        raise ProjectError("Git no entregó la revisión acreditada.")


def pending_attempt(kit, launcher, head, bound, integrated):
    try:
        journal = private_file(kit / PENDING, 8192, mode=0o600)
    except FileNotFoundError:
        return None
    try:
        identity, ci, end = journal.decode().split("\n")
        first, target, path = identity.split(" ", 2)
        # Accept old journals with a wheel digest; the UI does not use it.
        match = re.fullmatch(r"([1-9][0-9]*)(?: [0-9a-f]{64})?", ci)
        if end or match is None:
            raise ValueError()
        approved = int(match[1])
    except ValueError:
        raise ProjectError("Evidencia inválida o incompleta en el intento pendiente. Se conserva.") from None
    if (path != str(launcher) or not SHA.fullmatch(target)
            or (first != "initial" and (not SHA.fullmatch(first) or first == target))
            or bound not in (first, target) or head not in (first, target)
            or bound == target and head != target
            or integrated != target and (integrated, bound, head) != (first, first, first)
            or first != "initial" and not first_parent(kit, first, target)):
        raise ProjectError("Intento pendiente sin verificar. Se conserva su identidad.")
    return first, target, approved


def record_attempt(kit, first, target, launcher, approved):
    atomic_file(kit / PENDING, f"{first} {target} {launcher}\n{approved}\n".encode())


def terminal_consent(title, lines):
    if not sys.stdin.isatty():
        raise ProjectError("Ejecuta la instalación desde un terminal interactivo para confirmar.")
    print(*lines, sep="\n")
    return input(title + " [s/N]: ").strip().casefold() == "s"


def apply_bridge_update(query, update):
    """Dispatch the consented request and look up that same ID if the reply is lost."""
    ident = update["request_id"]
    reply = query("update-apply", update["expected_sha"], update["target_sha"], update["wheel_sha256"],
                  str(update["ci_run_id"]), update["after"])
    if not reply or reply.get("id") != ident:
        return query("update-status", "--id", ident)
    return reply


def current_ui(kit, launcher, revision, confirm, lock_fd, *, committed=False):
    ui = load_blob(kit, revision, UI)
    ui.check_launcher(kit, launcher, revision)
    repaired = ui.prepare(kit, revision, previous=revision, lock_fd=lock_fd, confirm_repair=confirm)
    if repaired is None:
        return None
    if committed:
        (kit / PENDING).unlink()
        sync_dir(kit / ".git")
        print("Publicación de la distribución confirmada.")
        return True
    print("Entorno UI reparado." if repaired else "Luchtar está al día.")
    return repaired


def bridge_update(kit, head, confirm):
    if present(kit / PENDING):
        raise ProjectError("Hay un intento de distribución pendiente. Consulta la recuperación local.")
    venv = kit / "local-bridge/.venv"
    if not venv.exists():
        raise ProjectError("Hay una instancia o un alta Bridge pendiente. Consulta la recuperación local.")
    provider = load_blob(kit, head, "tools/provider_setup.py")
    instance = Path.home() / ".project-os-bridge"
    code, previous = provider.bridge_local(kit, instance, "update-status")
    if code or not previous:
        raise ProjectError("No se pudo comprobar el registro de mantenimiento Bridge.")
    if (previous["state"] in ("ACCEPTED", "RUNNING")
            or previous["state"] == "LOCAL_RECOVERY_REQUIRED" and not previous.get("archived")
            or previous.get("outcome_pending") or previous.get("archive_pending")):
        ident = previous["id"]
        raise ProjectError(f"Mantenimiento pendiente. Consulta {PUBLIC_LAUNCHER} bridge-local update-status {ident}.")
    python = provider.bridge_runtime(kit)
    if not python:
        raise ProjectError("El runtime Bridge no se pudo acreditar. Usa la recuperación local.")

    def query(*args):
        code, result = provider.bridge_local(kit, instance, *args, python=python)
        return result if code == 0 else {}

    result = query("update-info")
    if result.get("state") == "current":
        with installation_lock(kit) as lock_fd:
            (current, bound, _), _, _ = checkout(kit)
            if current != head or bound != head or present(kit / PENDING):
                raise ProjectError("La publicación de la distribución cambió. Se conserva.")
            return current_ui(kit, launcher_path(), head, confirm, lock_fd)
    if result.get("state") != "available":
        raise ProjectError("Actualización Bridge indisponible: " + result.get("state", "sin verificar") + ".")
    after = previous.get("id", "none")
    if result["after"] != after:
        raise ProjectError("El registro Bridge cambió; vuelve a consultar el estado.")
    target = result["target_sha"]
    if not confirm("Actualizar distribución y runtime Bridge",
                   ["Revisión " + target, "Si hace falta, se reparará el entorno UI instalado.",
                    "El mantenimiento comprueba los Jobs y detiene el servicio."]):
        return False
    ident = result["request_id"]
    reply = apply_bridge_update(query, result)
    if reply.get("id") != ident or reply["state"] in ("BUSY", "BLOCKED", "LOCAL_RECOVERY_REQUIRED"):
        raise ProjectError("Actualización Bridge sin confirmar. Consulta la solicitud " + ident + ".")
    print("Mantenimiento Bridge " + reply["state"] + " · " + ident)
    return reply["state"] == "SUCCEEDED"


def retire_attempt(kit, launcher, snapshot, confirm, lock_fd, reason):
    (head, first, integrated), (_, target, _), tree = snapshot
    if not confirm("Retirar actualización interrumpida",
                   [reason, "Intento " + target, "Restaurar la publicación instalada " + first]):
        return False
    ui = load_blob(kit, first, UI)
    ui.verify_import(ui.environment(kit, first))
    if checkout(kit, launcher=launcher) != snapshot:
        raise ProjectError("La publicación o el intento cambiaron. Se conservan.")
    # Use only the installed UI code. The candidate launcher is recognized by
    # its blob for replacement, even though the candidate is no longer main.
    ui.publish(kit, first, launcher, integrated)
    move_checkout(kit, head, tree, first, lock_fd)
    if integrated != first:
        git(kit, "update-ref", INTEGRATED_REF, first, integrated, lock_fd=lock_fd)
    if checkout(kit)[0] != (first, first, first):
        raise ProjectError("No se confirmó la revisión previa. Se conserva el intento.")
    ui.check_launcher(kit, launcher, first)
    archive = kit / f".git/project-os-ui-retired-{target}"
    destination = archive
    suffix = 0
    while present(destination):
        suffix += 1
        destination = archive.with_name(f"{archive.name}-{suffix}")
    publish_new(kit / PENDING, destination)
    sync_dir(kit / ".git")
    print("Publicación previa restaurada · " + first + ". Usa Actualización en la TUI para actualizar.")
    return True


def trusted_stage(source):
    """The Windows/root invocation owns the transient policy, not the operator."""
    if source is None or not source.is_absolute() or source.parent != Path("/opt"):
        raise ProjectError("Falta la fuente administrativa protegida.")
    verifier = source / POLICY
    for path in reversed(verifier.parents):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ProjectError("Fuente administrativa ajena o insegura.")
    info = verifier.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
            or info.st_mode & 0o022 or Path(__file__) != verifier):
        raise ProjectError("Verificador administrativo ajeno o inseguro.")
    snapshot = source / "ci-snapshot"
    try:
        info = snapshot.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or info.st_mode & 0o022 or not 42 <= info.st_size <= 60):
            raise ProjectError("Evidencia CI del staging ajena o insegura.")
        return snapshot.read_bytes()
    except OSError as exc:
        raise ProjectError("Evidencia CI del staging no disponible.") from exc


def ui_ci_run(target, source, ci_run):
    if ci_run is None:
        return successful_run(target)["id"]
    if type(ci_run) is not int or ci_run <= 0:
        raise ProjectError("CI autorizado inválido.")
    if trusted_stage(source) != f"{target}:{ci_run}".encode("ascii"):
        raise ProjectError("SHA o CI distinto del snapshot acreditado por Windows.")
    return ci_run


def standalone(kit, launcher, confirm, snapshot, lock_fd, *, recover=None, startup=False,
               expected_revision=None, initial_approved=False, source=None, ci_run=None):
    state, attempt, tree = snapshot
    head, bound, integrated = state
    if not attempt and (head != bound or integrated != bound):
        raise ProjectError("HEAD o el ref integrado difieren de la distribución instalada. Se conserva.")
    if recover:
        if bound != recover:
            raise ProjectError("Cambió la instalación. Repite la entrada.")
        if not attempt:
            # UI only, including a runtime installed before instance setup.
            return current_ui(kit, launcher, bound, confirm, lock_fd) is not None
    if attempt and head == bound == attempt[1] and attempt[0] != "initial":
        # The installed ref is the commit point. Main is no longer needed.
        return current_ui(kit, launcher, bound, confirm, lock_fd, committed=True)
    if tree != head and tree == bound:
        return retire_attempt(kit, launcher, snapshot, confirm, lock_fd, "El retiro anterior quedó interrumpido.")
    try:
        target = expected_revision if expected_revision is not None else canonical_main()
        if attempt and target != attempt[1]:
            if attempt[0] == "initial":
                raise ProjectError("main difiere del alta pendiente " + attempt[1] + ". Consulta su retiro local.")
            raise ProjectError("main difiere de la actualización pendiente.")
        approved = ui_ci_run(target, source, ci_run) if attempt or target != bound else None
        if attempt and approved != attempt[2]:
            raise ProjectError("CI integrado distinto del intento autorizado. Se conserva.")
    except ProjectError as exc:
        if startup:
            return False  # No eligible revision could be established before consent.
        if attempt and attempt[0] != "initial":
            return retire_attempt(kit, launcher, snapshot, confirm, lock_fd, str(exc))
        raise
    if approved is None:
        if startup:
            return False
        return current_ui(kit, launcher, bound, confirm, lock_fd)
    if not initial_approved and not confirm("Reanudar instalación" if attempt else "Actualizar Luchtar",
                   ["Revisión " + target, "Si hace falta, se reparará el entorno UI instalado."]):
        return False
    if not attempt:
        fetch_revision(kit, target, lock_fd=lock_fd)
    if not first_parent(kit, bound, target):
        raise ProjectError("main no avanza el historial integrado. Se conserva.")
    ui = load_blob(kit, target, UI)
    first = attempt[0] if attempt else bound
    ui.check_launcher(kit, launcher, bound, target if attempt and integrated == target else None,
                      missing=first == "initial")
    ui.prepare(kit, target, previous=None if first == "initial" else first, lock_fd=lock_fd)
    check_git_main(kit, target)
    if checkout(kit, launcher=launcher) != snapshot:
        raise ProjectError("El checkout cambió durante la preparación.")
    if not attempt:
        record_attempt(kit, first, target, launcher, approved)
    git(kit, "update-ref", INTEGRATED_REF, target, integrated, lock_fd=lock_fd)
    move_checkout(kit, head, tree, target, lock_fd)
    publish_installation(kit, launcher, ui, first, bound, target, approved, lock_fd)
    return True


def publish_installation(kit, launcher, ui, first, bound, target, approved, lock_fd):
    initial = first == "initial"
    ui.publish(kit, target, launcher, bound, missing=initial)
    if initial:
        ui.configure_bash(kit, launcher.parent)
    if bound != target:
        git(kit, "update-ref", "--create-reflog", "-m", f"CI {approved}",
            INSTALL_REF, target, bound, lock_fd=lock_fd)
    (kit / PENDING).unlink()
    sync_dir(kit / ".git")
    print("Luchtar instalado · " + target)


def bridge_present(kit):
    bridge = kit / "local-bridge"
    guard = bridge / ".venv-install.guard"
    if present(guard):
        private_dir(guard)
    return present(guard / "active.json") or present(bridge / ".venv") or present(Path.home() / ".project-os-bridge")


def install(confirm=terminal_consent, *, source=None, recover=None, startup=False,
            expected_revision=None, initial_approved=False, ci_run=None):
    if ((initial_approved or ci_run is not None) and expected_revision is None or
            expected_revision is not None and (not SHA.fullmatch(expected_revision) or recover or startup)):
        raise ProjectError("Autorización de alta inválida.")
    home = Path.home()
    kit = managed_path()
    if source is not None and (source == kit or source in kit.parents or kit in source.parents):
        raise ProjectError("Ejecuta install.sh desde un clon separado de la distribución gestionada.")
    installation_parent(kit, home)
    if recover or startup or os.path.lexists(kit):
        # Do not hold the Git lock across a systemd dispatch. Bridge uses its
        # own admission lock and the coordinator acquires this lock for writes.
        with installation_lock(kit) as lock_fd:
            launcher = launcher_path()
            managed_bridge = bridge_present(kit)
            if startup and (managed_bridge or present(kit / PENDING)):
                raise ProjectError("Revisa el estado de instalación en Actualización antes de continuar.")
            if expected_revision is not None and managed_bridge:
                raise ProjectError("El alta no autoriza mantenimiento Bridge.")
            if recover or not managed_bridge:
                snapshot = checkout(kit, launcher=launcher)
                if managed_bridge and snapshot[1]:
                    raise ProjectError("Intento de distribución en conflicto con Bridge. Se conserva.")
                if expected_revision is not None and (
                        not snapshot[1] or snapshot[1][:2] != ("initial", expected_revision)):
                    raise ProjectError("El alta no autoriza modificar una instalación existente.")
                return standalone(kit, launcher, confirm, snapshot, lock_fd, recover=recover, startup=startup,
                                  expected_revision=expected_revision, initial_approved=initial_approved,
                                  source=source, ci_run=ci_run)
            (_, bound, _), _, _ = checkout(kit)
        return bridge_update(kit, bound, confirm)
    if os.path.lexists(home / ".project-os-bridge"):
        raise ProjectError("Existe una instancia privada sin distribución vinculada. Se conserva.")
    # A Windows preparation supplies one accredited CI snapshot for its pinned
    # revision. Autonomous UI operations accredit their own selected revision.
    target = expected_revision if expected_revision is not None else canonical_main()
    approved = ui_ci_run(target, source, ci_run)
    if initial_approved:
        print("Instalar Luchtar", "Revisión " + target, "Destino " + str(kit), sep="\n")
    elif not confirm("Instalar Luchtar", ["Revisión " + target, "Destino " + str(kit)]):
        return False
    installation_parent(kit, home, create=True)
    with tempfile.TemporaryDirectory(prefix=".project-os-bootstrap.", dir=kit.parent) as stage:
        stage = Path(stage)
        git(stage, "-c", "init.templateDir=", "init", "--quiet", "--initial-branch=main")
        git(stage, "remote", "add", "origin", ORIGIN)
        fetch_revision(stage, target)
        ui = load_blob(stage, target, UI)
        launcher = launcher_path()
        ui.check_launcher(stage, launcher, target, missing=True)
        git(stage, "reset", "--quiet", "--hard", target)
        git(stage, "update-ref", INTEGRATED_REF, target)
        # The initial ref anchors the checked-out source. The journal keeps
        # the launcher and UI closed until their installation is complete.
        git(stage, "update-ref", "--create-reflog", "-m", f"CI {approved}",
            INSTALL_REF, target)
        record_attempt(stage, "initial", target, launcher, approved)
        with installation_lock(stage) as lock_fd:
            if os.path.lexists(home / ".project-os-bridge"):
                raise ProjectError("Apareció una instancia privada. Se conserva.")
            publish_new(stage, kit)
            sync_dir(kit.parent)
            # No second consent or evidence query after renaming the stage.
            ui.prepare(kit, target, lock_fd=lock_fd)
            check_git_main(kit, target)
            publish_installation(kit, launcher, ui, "initial", target, target, approved, lock_fd)
    return True


def main(*, source=None, recover=None, expected_revision=None, initial_approved=False, ci_run=None):
    if len(sys.argv) != 1 or sys.platform != "linux" or os.getuid() == 0 or sys.version_info[:2] < (3, 9):
        raise SystemExit("Usa la entrada oficial sin argumentos en Linux/WSL con Python y un usuario sin privilegios.")
    os.umask(0o077)
    try:
        return install(source=source, recover=recover, expected_revision=expected_revision,
                       initial_approved=initial_approved, ci_run=ci_run)
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        message = str(exc) if isinstance(exc, ProjectError) else (
            "No se pudo completar la instalación. Conserva la evidencia y consulta la recuperación local.")
        raise SystemExit(message) from None


if __name__ == "__main__":
    main()

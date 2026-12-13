"""Project-local preferences and Git privacy preflight; no central project registry."""
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from collections import deque
import uuid
from runpy import run_path
from pathlib import Path


class ProjectError(ValueError):
    pass


INSTALL_REF = 'refs/project-os/installed-v1'
INTEGRATED_REF = 'refs/project-os/integrated-main-v1'
OFFICIAL_ORIGIN = 'https://github.com/codefusion-repo/project-os-v3.git'


def managed_path():
    return Path.home() / '.local/share/luchtar'


def within(location, root):
    return location == root or root in location.parents


def installation_resource(location, root):
    home = Path.home()
    return any(within(location, directory) for directory in
               (root, home / '.project-os-bridge', home / '.local/share/project-os-v3'))


def distribution_path(root):
    """Identity of the UI distribution without consulting the working tree."""
    try:
        if root != managed_path() or path(root) != root:
            return False
        for directory in (root, root / '.git', root / '.venv'):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return False
        marker = root / '.venv/.project-os-v3'
        info = marker.lstat()
        expected = b'project-os-v3 isolated environment\n'
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                and not info.st_mode & 0o077 and info.st_size == len(expected)
                and marker.read_bytes() == expected)
    except (OSError, ValueError):
        return False


def distribution_expected(root):
    """An incomplete installation is still reserved, even without its UI marker."""
    return (root == managed_path()
            or any(os.path.lexists(root / name) for name in
                   ('.venv/.project-os-v3', '.git/refs/project-os/installed-v1', '.git/project-os-ui-pending')))


def integrated_base(root, revision, ref):
    history = git(root, 'rev-list', '--first-parent', ref, timeout=10, isolated=True)
    return revision.encode() in history.stdout.splitlines()


def managed_revision(root, *, clean=False):
    """The bootstrap owns one private distribution, even if other clones exist."""
    try:
        if not distribution_path(root):
            return None
        run = lambda *args: git(root, *args, timeout=5, isolated=True).stdout.rstrip(b'\n')
        if run('rev-parse', '--show-toplevel') != os.fsencode(root):
            return None
        if run('config', '--local', '--get-all', 'remote.origin.url') != OFFICIAL_ORIGIN.encode():
            return None
        keys = run('config', '--local', '--name-only', '--list').lower().splitlines()
        if any(key.startswith((b'url.', b'include.', b'includeif.', b'http.', b'filter.')) for key in keys):
            return None
        if os.path.lexists(root / '.git/project-os-ui-pending'):
            return None
        sha = commit(root, run('show-ref', '--verify', '--hash', INSTALL_REF).decode('ascii'), isolated=True)
        if run('rev-parse', 'HEAD').decode('ascii') != sha or not integrated_base(root, sha, INTEGRATED_REF):
            return None
        if clean and (run('status', '--porcelain', '--untracked-files=all')
                      or any(row[:1] != b'H' for row in run('ls-files', '-v').splitlines())):
            return None
        return sha
    except (OSError, ValueError):
        return None



def retained_rollback(root, installed, head, instance):
    """The coordinator's retained transaction binds the restored wheel to this HEAD."""
    bridge = root / 'local-bridge'
    archived = '.venv-install.archive-' + head
    for location in (bridge / '.venv-install.rollback', bridge / archived,
                     *bridge.glob(archived + '-[0-9a-f]*')):
        if not os.path.lexists(location):
            continue
        try:
            info = location.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return False
            with os.fdopen(os.open(location / 'transaction.json',
                                   os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 16384):
                    return False
                tx = json.loads(stream.read(16385))
            if (type(tx['format']) is int and tx['format'] == 1 and tx['phase'] == 'restored'
                    and tx['root'] == str(instance) and tx['sha'] == head
                    and tx['path'] == str(bridge / '.venv') and tx['prior']['reviewed'] == installed
                    and tx['prior']['identity']['receipt'] == installed):
                venv = bridge / '.venv'
                coordinator = root / 'local-bridge/scripts/upgrade.py'
                if coordinator.resolve(strict=True) != coordinator:
                    return False
                blob = git(root, 'show', head + ':local-bridge/scripts/upgrade.py',
                           isolated=True, timeout=5).stdout
                if coordinator.read_bytes() != blob:
                    return False
                checked = run_path(str(coordinator))
                if checked['identity'](venv) != tx['prior']['identity']:
                    continue
                revision = installed['sha']
                schema = 'local-bridge/src/project_os_bridge/core.py'
                return (integrated_base(root, revision, head)
                        and all('PRODUCTION_STATE_SCHEMA = 1' in git_document(root, sha, schema, isolated=True).splitlines()
                                for sha in (revision, head)))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return False
    return False

def path(value):
    value = Path(value).expanduser()
    if '..' in value.parts:
        raise ProjectError('La ruta no puede contener ..')
    value = Path(os.path.abspath(value))
    current = Path(value.anchor)
    for part in value.parts[1:]:
        current /= part
        if current.is_symlink():
            raise ProjectError('La ruta no admite enlaces simbólicos.')
    return value


def git(root, *args, check=True, timeout=None, isolated=False):
    environment = dict(os.environ)
    for key in tuple(environment):
        if key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR', 'GIT_OBJECT_DIRECTORY',
                   'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_REPLACE_REF_BASE', 'GIT_CONFIG_COUNT') or key.startswith(('GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_')):
            environment.pop(key, None)
    if isolated:
        environment = {'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), 'LC_ALL': 'C',
                       'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                       'GIT_OPTIONAL_LOCKS': '0'}
    environment['GIT_NO_REPLACE_OBJECTS'] = '1'
    environment['GIT_NO_LAZY_FETCH'] = '1'
    try:
        result = subprocess.run(['/usr/bin/git' if isolated else 'git', '-C', str(root), '-c', 'core.fsmonitor=false', *args],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, env=environment, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProjectError('No se pudo consultar Git localmente.') from exc
    if check and result.returncode:
        raise ProjectError('Git no pudo comprobar la ruta o referencia indicada.')
    return result


def git_root(location, *, timeout=None):
    location = path(location)
    existing = location
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    # Do not use a nonexistent path as git -C, and reject links in the whole path.
    result = git(existing, 'rev-parse', '--show-toplevel', check=False, timeout=timeout)
    if result.returncode == 0:
        return path(os.fsdecode(result.stdout).strip())
    bare = git(existing, 'rev-parse', '--is-bare-repository', check=False, timeout=timeout)
    if bare.returncode == 0 and bare.stdout.strip() == b'true':
        raise ProjectError('No se guardan datos privados dentro de un repositorio Git bare.')
    # A visible .git marker with failed Git access is not proof of safety.
    for ancestor in (existing, *existing.parents):
        marker = ancestor / '.git'
        if marker.is_symlink() or marker.is_file() or (marker.is_dir() and ((marker / 'HEAD').exists() or (marker / 'config').exists())):
            raise ProjectError('No se puede verificar el repositorio Git de destino.')
    return None


def preflight(target, prepare=False, names=None):
    """Check exact destination, including tracked descendants, before private writes."""
    target = path(target)
    root = git_root(target)
    if root is None:
        return 'Fuera de Git; destino local seleccionado.'
    try:
        relative = target.relative_to(root).as_posix()
    except ValueError as exc:
        raise ProjectError('El destino no pertenece al repositorio detectado.') from exc
    tracked = git(root, 'ls-files', '-z', '--', relative).stdout
    if tracked:
        raise ProjectError('Hay archivos privados bajo seguimiento Git; no se escribirá en este destino. Prepara una corrección y evalúa exposición histórica.')
    if names is None:
        names = ('config.json', '.config-' + 'a' * 32, 'prompts/project-os-prompt-' + 'a' * 32 + '.md') if target.name == '.project-os' else ('.prompt-' + 'a' * 32, 'project-os-prompt-' + 'a' * 32 + '.md')
    probes = [relative.rstrip('/') + '/' + name for name in names]
    def all_ignored():
        for probe in probes:
            result = git(root, 'check-ignore', '-q', '--no-index', '--', probe, check=False)
            if result.returncode not in (0, 1):
                raise ProjectError('No se pudo verificar la exclusión Git.')
            if result.returncode:
                return False
        return True
    if all_ignored():
        return 'Exclusión Git verificada.'
    if not prepare:
        raise ProjectError('Destino no ignorado por Git; selecciona un destino protegido.')
    # Only .project-os can receive the strictly local provisional exclusion.
    if target.name != '.project-os':
        raise ProjectError('El destino no está ignorado; selecciona otro explícitamente.')
    exclude_raw = os.fsdecode(git(root, 'rev-parse', '--git-path', 'info/exclude').stdout).strip()
    exclude = path(exclude_raw if os.path.isabs(exclude_raw) else root / exclude_raw)
    parent = exclude.parent
    if not parent.is_dir():
        raise ProjectError('No se puede preparar la exclusión local.')
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    try:
        directory = open_directory(parent)
        try:
            fd = os.open(exclude.name, flags, 0o600, dir_fd=directory)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ProjectError('La exclusión local no es un archivo regular.')
                # Literal path: reject Git pattern characters instead of changing semantics.
                if any(c in relative for c in '*?[]!\\\n\r'):
                    raise ProjectError('La ruta necesita una exclusión manual.')
                os.write(fd, ('\n/' + relative + '/\n').encode())
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.close(directory)
    except OSError as exc:
        raise ProjectError('No se pudo preparar la exclusión local.') from exc
    if not all_ignored():
        raise ProjectError('La exclusión local no es efectiva; no se escribirán datos privados.')
    return 'Protección local preparada en Git info/exclude y verificada; añade .project-os/ a .gitignore en la adopción.'


def private_tracked(target):
    target = path(target)
    root = git_root(target)
    if root is None:
        return False
    return bool(git(root, 'ls-files', '-z', '--', target.relative_to(root).as_posix()).stdout)


def open_directory(value, create=False):
    value = path(value)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(value.anchor, flags)
    try:
        for component in value.parts[1:]:
            try:
                child = os.open(component, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(component, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def validate_repository(value):
    if not isinstance(value, str):
        raise ProjectError('Repositorio inválido; usa owner/repo.')
    parts = value.split('/')
    if (len(parts) != 2 or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', parts[0])
            or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', parts[1]) or parts[1] in ('.', '..')):
        raise ProjectError('Repositorio inválido; usa owner/repo.')
    return value


def validate_config(data):
    allowed = {'version', 'name', 'prompt_dir', 'checkouts', 'repositories'}
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 2 or set(data) - allowed:
        raise ProjectError('Formato local desconocido; se conserva sin cambios.')
    if not isinstance(data.get('name', ''), str) or not isinstance(data.get('prompt_dir', '.project-os/prompts'), str):
        raise ProjectError('Configuración local inválida.')
    checkouts, repos = data.get('checkouts', {}), data.get('repositories')
    if not isinstance(checkouts, dict) or not isinstance(repos, list):
        raise ProjectError('Configuración local inválida.')
    names = {validate_repository(name).casefold() for name in repos}
    if len(names) != len(repos) or len({name.casefold() for name in checkouts}) != len(checkouts):
        raise ProjectError('La configuración contiene repositorios duplicados.')
    for name, location in checkouts.items():
        if validate_repository(name).casefold() not in names or not isinstance(location, str) or not location:
            raise ProjectError('Hay un checkout sin repositorio o ruta asociado.')
        path(location)
    return data


def _read_config_dir(directory):
    try:
        fd = os.open('config.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProjectError('La configuración local no es accesible de forma segura.') from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ProjectError('La configuración no es un archivo regular.')
        with os.fdopen(fd, encoding='utf-8') as stream:
            fd = -1
            data = json.load(stream)
    except (ValueError, UnicodeError, OSError) as exc:
        raise ProjectError('Configuración local inválida; se preservará sin cambios.') from exc
    finally:
        if fd >= 0:
            os.close(fd)
    return validate_config(data)


def read_config(project):
    try:
        directory = open_directory(path(project) / '.project-os')
    except FileNotFoundError:
        return None
    try:
        return _read_config_dir(directory)
    finally:
        os.close(directory)


EXPECTED_UNSPECIFIED = object()


def save_config(project, data, expected=EXPECTED_UNSPECIFIED):
    project = path(project)
    validate_config(data)
    temporary_name = '.config-' + uuid.uuid4().hex
    message = preflight(project / '.project-os', prepare=True, names=('config.json', temporary_name))
    directory = open_directory(project / '.project-os', create=True)
    try:
        # Never replace a symlink, unknown or incompatible configuration.
        existing = _read_config_dir(directory)
        if expected is not EXPECTED_UNSPECIFIED and existing != expected:
            raise ProjectError('La configuración cambió durante la edición; se conserva sin sobrescribir.')
        fd = os.open(temporary_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            if _read_config_dir(directory) != existing:
                raise ProjectError('La configuración cambió durante la escritura; se conserva sin sobrescribir.')
            os.replace(temporary_name, 'config.json', src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(temporary_name, dir_fd=directory)
            except FileNotFoundError:
                pass
    finally:
        os.close(directory)
    return message


def discover_projects(start, exclude=None):
    start = path(start)
    if not start.is_dir():
        raise ProjectError('La ruta de proyecto debe ser un directorio accesible.')
    found = []
    for candidate in (start, *start.parents):
        if exclude is not None and installation_resource(candidate, exclude):
            continue
        if (candidate / '.project-os' / 'config.json').exists():
            config = {'_blocked': True} if private_tracked(candidate / '.project-os') else read_config(candidate)
            if config is not None:
                found.append((candidate, config))
    return found


def commit(root, revision, *, isolated=False):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ProjectError('La referencia del kit debe ser un SHA completo.')
    result = git(root, 'rev-parse', '--verify', revision + '^{commit}', check=False, isolated=isolated)
    if result.returncode or result.stdout.decode('ascii', 'ignore').strip() != revision:
        raise ProjectError('La revisión solicitada no está disponible localmente; no se mezclaron instrucciones.')
    return revision


def distribution_gate(operation, *args, **kwargs):
    root = Path(__file__).resolve().parents[1]
    relative = 'local-bridge/src/project_os_bridge/distribution.py'
    if distribution_expected(root):
        revision = managed_revision(root, clean=True)
        if not revision:
            raise ProjectError('La distribución instalada no se pudo acreditar.')
        filename = str(root / relative)
        gate = {'__file__': filename, '__name__': 'distribution'}
        exec(compile(git_document(root, revision, relative, isolated=True), filename, 'exec'), gate)
    else:
        gate = run_path(str(root / relative))
    try:
        return gate[operation](*args, **kwargs)
    except gate['ProjectError'] as exc:
        raise ProjectError(str(exc)) from None


def canonical_json(endpoint):
    return distribution_gate('canonical_json', endpoint)


def verify_canonical(root, revision):
    """Verify the exact local commit is retrievable from the canonical GitHub repo."""
    revision = commit(root, revision, isolated=True)
    data = canonical_json('commits/' + revision)
    if not isinstance(data, dict) or data.get('sha') != revision:
        raise ProjectError('El repositorio canónico no confirmó el SHA solicitado.')
    return revision


def canonical_main(*, api=None):
    return distribution_gate('canonical_main', api=api)


def approved_bootstrap(revision, *, api=None):
    return distribution_gate('approved_bootstrap', revision, api=api)


def git_document(root, revision, relative, *, isolated=False):
    if not re.fullmatch(r'[a-zA-Z0-9_./-]+', relative) or '..' in Path(relative).parts:
        raise ProjectError('Ruta operativa inválida.')
    tree = git(root, 'ls-tree', '-z', revision, '--', relative, check=False, isolated=isolated)
    entry = tree.stdout.rstrip(b'\0').split(b'\t', 1)
    if tree.returncode or len(entry) != 2 or entry[1] != relative.encode('utf-8') or not entry[0].startswith((b'100644 blob ', b'100755 blob ')):
        raise ProjectError('El documento operativo no es un archivo regular de la revisión seleccionada.')
    result = git(root, 'show', revision + ':' + relative, check=False, isolated=isolated)
    object_id = hashlib.sha1(b'blob ' + str(len(result.stdout)).encode() + b'\0' + result.stdout).hexdigest()
    if result.returncode or entry[0].split()[-1] != object_id.encode():
        raise ProjectError('Falta un documento operativo en la revisión seleccionada.')
    try:
        return result.stdout.decode('utf-8')
    except UnicodeError as exc:
        raise ProjectError('Documento operativo no válido.') from exc


# Discovery only reads Git identity and manifest names from directories selected by the operator.
DISCOVERY_EXCLUDED = frozenset({
    "node_modules", "vendor", "build", "dist", "target", "out", "sdk", "sdks",
    "flutter", "android-sdk", "Android", "venv", "cache", "__pycache__",
})


def github_origin(root, *, timeout=None, isolated=False):
    raw = git(root, "config", "--local", "--get-all", "remote.origin.url", check=False, timeout=timeout, isolated=isolated)
    urls = os.fsdecode(raw.stdout).splitlines()
    if len(urls) != 1:
        return None
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?", urls[0], re.I,
    )
    return validate_repository(match[1]) if match else None


def discover_checkouts(location, *, exclude=None, max_depth=4, max_directories=512,
                       automatic=False, max_seconds=5):
    """Bounded local discovery; automatic mode permits the operator's home only."""
    root = path(location)
    if not root.is_dir():
        raise ProjectError("La carpeta seleccionada no está disponible.")
    if root == Path(root.anchor) or (root == Path.home() and not automatic):
        raise ProjectError("Selecciona una carpeta de trabajo dentro del home o un checkout.")
    if automatic and root != path(Path.home()):
        raise ProjectError("La detección automática está limitada al home.")
    exclude = path(exclude) if exclude is not None else None
    def excluded(candidate):
        return exclude is not None and within(candidate, exclude)
    if excluded(root):
        return [], False
    if not automatic:
        containing = git_root(root, timeout=2)
        if containing is not None:
            return ([containing] if not excluded(containing) else []), False
    deadline = time.monotonic() + max_seconds
    device = root.stat().st_dev
    seen, scanned, found, truncated = 0, 0, [], False
    pending = deque([(root, 0)])
    while pending and seen < max_directories and time.monotonic() < deadline:
        current, depth = pending.popleft()
        seen += 1
        try:
            if excluded(current) or current.is_symlink() or current.stat().st_dev != device:
                continue
            if os.path.lexists(current / ".git"):
                if git_root(current, timeout=min(1, max(.01, deadline - time.monotonic()))) == current:
                    found.append(current)
                continue
            if depth >= max_depth:
                truncated = True
                continue
            with os.scandir(current) as children:
                for child in children:
                    scanned += 1
                    if scanned > max_directories * 8 or time.monotonic() >= deadline:
                        truncated = True
                        break
                    if (not child.name.startswith(".") and child.name not in DISCOVERY_EXCLUDED
                            and child.is_dir(follow_symlinks=False)):
                        if seen + len(pending) >= max_directories:
                            truncated = True
                            break
                        pending.append((Path(child.path), depth + 1))
        except (OSError, ProjectError):
            continue
        if scanned > max_directories * 8:
            break
    return sorted(found), truncated or bool(pending) or time.monotonic() >= deadline


def checkout_identity(root, *, timeout=2):
    """Read only Git identity. Never display an arbitrary remote URL or use the network."""
    if git_root(root, timeout=timeout) != root:
        raise ProjectError("No se confirmó el checkout Git.")
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False, timeout=timeout)
    if branch.returncode == 0:
        label = os.fsdecode(branch.stdout).strip()
    else:
        head = git(root, "rev-parse", "--short", "HEAD", check=False, timeout=timeout)
        label = "HEAD separado " + os.fsdecode(head.stdout).strip() if head.returncode == 0 else "HEAD sin confirmar"
    repository = github_origin(root, timeout=timeout)
    return label, repository


def checkout_details(root):
    repository = github_origin(root)
    adopted = git(root, "cat-file", "-t", "HEAD:AGENTS.md", check=False).stdout == b"blob\n"
    if adopted:
        size = git(root, "cat-file", "-s", "HEAD:AGENTS.md").stdout
        adopted = (size.strip().isdigit() and int(size) <= 65536
                   and b"codefusion-repo/project-os-v3" in git(root, "show", "HEAD:AGENTS.md").stdout)
    recommendations = []
    for manifest, capability in (
        ("pubspec.yaml", "Flutter"), ("package.json", "Node.js"), ("android", "Android"),
        ("supabase/config.toml", "Supabase"), ("supabase/config.jsonc", "Supabase"), ("vercel.json", "Vercel"),
    ):
        entry = root / manifest
        if not entry.is_symlink() and not entry.parent.is_symlink() and entry.exists():
            recommendations.append(capability)
    return repository, adopted, list(dict.fromkeys(recommendations))


def save_workspace(directory, checkouts, name=None):
    """Extend the existing v2 preferences with explicitly selected checkout relationships."""
    if private_tracked(directory / ".project-os"):
        raise ProjectError("Hay datos privados versionados. Se conserva su contenido.")
    existing = read_config(directory)
    data = dict(existing or {"version": 2, "name": name or directory.name, "repositories": []})
    repositories = {repo.casefold(): repo for repo in data["repositories"]}
    locations = dict(data.get("checkouts", {}))
    for root, repo in checkouts:
        if git_root(root) != root or github_origin(root) != repo:
            raise ProjectError("La identidad del checkout cambió durante la selección.")
        canonical = repositories.setdefault(repo.casefold(), repo)
        if canonical in locations and locations[canonical] != str(root):
            raise ProjectError("Ya existe otra ruta para ese repositorio; corrígela de forma explícita.")
        locations[canonical] = str(root)
    data.update(repositories=list(repositories.values()), checkouts=locations)
    if data == existing:
        return "Preferencias existentes verificadas."
    return save_config(directory, data, expected=existing)


LEGACY_BOOTSTRAP = """# Project OS

Referencia canónica: codefusion-repo/project-os-v3.
Lee PROJECT_OS.md y adapters/terminal-agent.md de la instalación central vigente y verificable.
Aplica la metodología y el workflow pertinentes junto con las reglas técnicas de este repositorio.
"""


def adopt_checkout(root, central, revision, *, preview=False):
    """Prepare a minimal reviewable local diff, preserving the repo's own rules."""
    import tempfile

    if installation_resource(root, central) or git_root(root) != root:
        raise ProjectError("Selecciona la raíz de un checkout separado.")
    if private_tracked(root / ".project-os"):
        raise ProjectError("Hay configuración privada versionada. Requiere una corrección separada.")
    verify_canonical(central, revision)
    git_document(central, revision, "PROJECT_OS.md", isolated=True)
    adapter = git_document(central, revision, "adapters/terminal-agent.md", isolated=True).rstrip("\n") + "\n"
    notes = "\n## Notas técnicas del proyecto\n\n"
    changes = []
    for name in ("AGENTS.md", ".gitignore"):
        target = root / name
        try:
            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            original, mode = None, 0o644
        else:
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
                    raise ProjectError("Archivo de adopción no compatible. Se conserva.")
                original, mode = stream.read(), stat.S_IMODE(info.st_mode)
        content = (original or b"").decode("utf-8")
        if name == "AGENTS.md":
            if content == adapter or content.startswith(adapter + notes):
                continue
            if content.startswith(LEGACY_BOOTSTRAP):
                content = content[len(LEGACY_BOOTSTRAP):].lstrip("\n")
            if ("codefusion-repo/project-os-v3" in content and "PROJECT_OS.md" in content
                    or "Project-OS-Version" in content or "Project OS v2" in content
                    or content.startswith("# Adapter: agente de terminal")):
                raise ProjectError("Usa el encargo de adopción para reconciliar instrucciones anteriores.")
            updated = adapter + (notes + content if content else "")
        else:
            if "/.project-os/" in content.splitlines()[-1:]:
                continue
            updated = content.rstrip("\n") + ("\n" if content else "") + "/.project-os/\n"
        changes.append((target, original, mode, updated))
    if preview:
        return [target.name for target, _, _, _ in changes]
    for target, original, mode, updated in changes:
        with tempfile.NamedTemporaryFile(dir=root, prefix=".project-os-adopt-", delete=False) as stream:
            pending = Path(stream.name)
            try:
                stream.write(updated.encode("utf-8"))
                os.fchmod(stream.fileno(), mode)
                stream.flush()
                os.fsync(stream.fileno())
                if target.is_symlink() or (target.read_bytes() if target.exists() else None) != original:
                    raise ProjectError("El archivo cambió durante la adopción. Revisa el diff antes de repetir.")
                os.replace(pending, target)
            finally:
                pending.unlink(missing_ok=True)
    return [target.name for target, _, _, _ in changes]

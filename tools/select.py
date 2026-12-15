#!/usr/bin/env python3
"""Asistente local de prompts Project OS; no ejecuta operaciones ni usa la red."""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

# The script is named select.py; do not shadow Python's select extension when
# optional terminal libraries import asyncio/selectors from this entry point.
if sys.path and Path(sys.path[0]).resolve() == Path(__file__).resolve().parent:
    sys.path.pop(0)

try:
    import readline
except ImportError:
    readline = None

try:
    from prompt_toolkit import prompt as terminal_prompt
    from prompt_toolkit.completion import Completer, Completion
except ImportError:
    terminal_prompt = None
    Completer = object

ENTRY_ROOT = Path(os.path.abspath(__file__)).parent.parent
ROOT = Path(__file__).resolve().parent.parent
if ENTRY_ROOT != ROOT and ENTRY_ROOT == Path.home() / '.local/share/luchtar':
    raise SystemExit('La ruta de la distribución instalada contiene un alias.')
def load_project_local():
    from types import ModuleType

    helper = ROOT / 'tools/project_local.py'
    revision = None
    managed = Path.home() / '.local/share/luchtar'
    if ROOT == managed or any(os.path.lexists(ROOT / name) for name in
            ('.venv/.project-os-v3', '.git/refs/project-os/installed-v1', '.git/project-os-ui-pending')):
        # The installed launcher checks select.py itself; never load a
        # worktree helper until its exact integrated binding is established.
        try:
            if ROOT != managed or ROOT != ROOT.resolve(strict=True):
                raise ValueError()
            for folder in (ROOT, ROOT / '.git'):
                info = folder.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError()
            def git(*args):
                return subprocess.check_output(
                    ['/usr/bin/git', '-C', str(ROOT), '-c', 'core.fsmonitor=false', *args],
                    env={'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), 'LC_ALL': 'C',
                         'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                         'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_NO_LAZY_FETCH': '1',
                         'GIT_OPTIONAL_LOCKS': '0'}, stderr=subprocess.DEVNULL, timeout=10)
            keys = git('config', '--local', '--no-includes', '--name-only', '--list').lower().splitlines()
            if any(key.startswith((b'url.', b'include.', b'includeif.', b'http.', b'filter.')) for key in keys):
                raise ValueError()
            bound = git('show-ref', '--verify', '--hash', 'refs/project-os/installed-v1').strip()
            if (not re.fullmatch(b'[0-9a-f]{40}', bound)
                    or git('rev-parse', '--show-toplevel').rstrip(b'\n') != os.fsencode(ROOT)
                    or git('config', '--local', '--get-all', 'remote.origin.url').strip()
                    != b'https://github.com/codefusion-repo/project-os-v3.git'
                    or git('rev-parse', 'HEAD').strip() != bound
                    or bound not in git('rev-list', '--first-parent',
                                       'refs/project-os/integrated-main-v1').splitlines()
                    or os.path.lexists(ROOT / '.git/project-os-ui-pending')):
                raise ValueError()
            revision = bound.decode('ascii')
            source = git('show', revision + ':tools/project_local.py')
            if helper.resolve(strict=True) != helper or helper.read_bytes() != source:
                raise ValueError()
        except (OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('No se pudo verificar la distribución instalada; consulta la recuperación.') from None
    else:
        source = helper.read_bytes()
    module = ModuleType('project_local')
    module.__file__ = str(helper)
    exec(compile(source, str(helper), 'exec'), module.__dict__)
    module._verified_revision = revision
    return module


project_local = load_project_local()


def load_tools(*names, require_managed=False):
    """Load one group of exact sources using one fresh checkout accreditation."""
    from types import ModuleType

    installed = project_local.distribution_expected(ROOT)
    sha = project_local.managed_revision(ROOT, clean=True) if installed else None
    if ((installed or require_managed) and not sha
            or project_local._verified_revision is not None and sha != project_local._verified_revision):
        raise ValueError('La fuente operativa no está verificada.')
    paths = {
        'distribution': 'local-bridge/src/project_os_bridge/distribution.py',
        'maintenance_guard': 'local-bridge/src/project_os_bridge/maintenance_guard.py',
    }

    def load(name):
        relative = paths.get(name, 'tools/' + name + '.py')
        path = ROOT / relative
        source = path.read_bytes()
        if sha:
            if path.resolve(strict=True) != path:
                raise ValueError('La fuente operativa no está verificada.')
            expected = project_local.git_document(ROOT, sha, relative, isolated=True).encode()
            if source != expected:
                raise ValueError('La fuente operativa no coincide con la revisión instalada.')
        module = ModuleType(name)
        module.__file__ = str(path)
        if name == 'provider_setup':
            module.policy = load('distribution')
            if sha:
                # The helper was authenticated before it was executed. Reuse
                # code, not its mutable checkout observation, on later calls.
                module._verified_local = project_local
                module._verified_revision = sha
        exec(compile(source, str(path), 'exec'), module.__dict__)
        return module

    modules = tuple(load(name) for name in names)
    if sha:
        # A concurrent installation can move the refs during module loading.
        # Do not return modules from a different installed revision.
        refs = project_local.git(ROOT, 'rev-parse', 'HEAD', project_local.INSTALL_REF,
                                 isolated=True, timeout=5).stdout.splitlines()
        if refs != [sha.encode(), sha.encode()] or os.path.lexists(ROOT / '.git/project-os-ui-pending'):
            raise ValueError('La revisión instalada cambió durante la carga.')
    return modules


def load_tool(name):
    return load_tools(name)[0]


SOURCE_VERSION = None
SOURCE_LOCAL_AVAILABLE = False
SOURCE_DESCRIPTION = 'contenido local no equivalente a un SHA canónico verificado'
SOURCE_CHANGED = set()
TRACK_SOURCE = False
BASE = ('repo-context', 'github-traceability')
ORDER = ('continue', 'create', 'implement', 'review_for_close', 'release')
LABELS = {
    'continue': 'Fuente de continuación o último reporte',
    'create': 'Idea o requerimiento',
    'implement': 'Especificación, issue o reporte de corrección',
    'review_for_close': 'PR a revisar y outcome; recupera autorización y política vigente',
    'release': 'Evidencia de release-readiness',
}
UNIT_OPERATIONS = frozenset(('continue', 'implement', 'review_for_close', 'release'))
NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*\Z')
OWNED_NAME = re.compile(r'project-os-prompt-[0-9a-f]{32}\.md\Z')
PROJECT_OWNED_NAME = re.compile(r'project-os-prompt-([0-9a-f]{64})-([0-9a-f]{32})\.md\Z')
MARKER = '<!-- project-os-v3-selector: generated-prompt v1 -->'
COMPLETIONS = ()
COMPLETION_DESCRIPTIONS = {}
SECRET_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',
    r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b',
    r'\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b',
    r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b',
    r'\b(?:xox[baprs]-[A-Za-z0-9-]{15,}|AIza[A-Za-z0-9_-]{30,})\b',
    r'\bBearer\s+[A-Za-z0-9._~+/-]{12,}',
    r'\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^@\s/]+@',
    r'\b(?:password|passwd|secret|credential|token|authorization|api[_-]?key|access[_-]?token|client[_-]?secret|private[_-]?key)\s*[:=]\s*[\"\']?[^\s\"\']{4,}',
))


class InputError(ValueError):
    pass


class Cancel(Exception):
    pass


class Back(Exception):
    pass


def check_sensitive(*values):
    if any(pattern.search(str(value)) for value in values if value is not None for pattern in SECRET_PATTERNS):
        raise InputError('Se detectó posible información sensible; retírala antes de continuar.')


def safe_path(value):
    check_sensitive(value)
    path = Path(value).expanduser()
    if '..' in path.parts:
        raise InputError('La carpeta no puede contener ..')
    return Path(os.path.abspath(path))


def directory_fd(value, create=False):
    """Open directory components without following symlinks."""
    path = safe_path(value)
    if not hasattr(os, 'O_DIRECTORY') or not hasattr(os, 'O_NOFOLLOW'):
        raise OSError('La plataforma no permite comprobar enlaces simbólicos.')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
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


def repo_value(value):
    check_sensitive(value)
    value = value.strip()
    if value == '-':
        return ''
    parts = value.split('/')
    if (len(parts) != 2 or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', parts[0])
            or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', parts[1]) or parts[1] in ('.', '..')):
        raise InputError('Usa owner/repo, o - para un experimento local sin repositorio.')
    return value


def locator_value(value):
    check_sensitive(value)
    value = value.strip()
    if not value or re.fullmatch(r'#?[1-9][0-9]*', value):
        return value
    url = urlsplit(value)
    if (url.scheme == 'https' and url.netloc.lower() == 'github.com' and not url.query and not url.fragment
            and re.fullmatch(r'/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:issues|pull)/[1-9][0-9]*/?', url.path)):
        return value
    raise InputError('Usa número, #número o URL de issue/PR de github.com.')


def source(path):
    try:
        relative = path.relative_to(ROOT).as_posix()
        if SOURCE_VERSION and SOURCE_LOCAL_AVAILABLE:
            document = project_local.git_document(ROOT, SOURCE_VERSION, relative, isolated=True)
            if TRACK_SOURCE:
                try:
                    directory = project_local.open_directory(path.parent)
                    try:
                        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                        with os.fdopen(fd, 'rb') as stream:
                            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or stream.read() != document.encode('utf-8'):
                                SOURCE_CHANGED.add(relative)
                    finally:
                        os.close(directory)
                except (OSError, project_local.ProjectError):
                    SOURCE_CHANGED.add(relative)
            return document
        path.resolve(strict=True).relative_to(ROOT.resolve(strict=True))
        if path.is_file():
            return path.read_text(encoding='utf-8')
    except (OSError, ValueError, RuntimeError, project_local.ProjectError):
        pass
    raise InputError('No se pudo leer un documento del kit de forma segura.')


def discover():
    operations, skills, templates = {}, {}, {}
    if SOURCE_VERSION and SOURCE_LOCAL_AVAILABLE:
        tree = project_local.git(ROOT, 'ls-tree', '-r', '--name-only', SOURCE_VERSION, '--', 'workflows', 'skills', 'templates', isolated=True)
        for entry in tree.stdout.decode('utf-8').splitlines():
            parts = Path(entry).parts
            if len(parts) == 2 and parts[0] == 'workflows' and entry.endswith('.md') and Path(entry).stem in ORDER:
                operations[Path(entry).stem] = ROOT / entry
            elif len(parts) == 3 and parts[0] == 'skills' and parts[2] == 'SKILL.md' and NAME.fullmatch(parts[1]):
                skills[parts[1]] = ROOT / entry
            elif len(parts) == 2 and parts[0] == 'templates' and entry.endswith('.md') and NAME.fullmatch(Path(entry).stem):
                templates[Path(entry).stem] = ROOT / entry
        return operations, skills, templates
    for path in (ROOT / 'workflows').glob('*.md'):
        if path.stem in ORDER:
            try:
                source(path)
            except InputError:
                continue
            operations[path.stem] = path
    for path in (ROOT / 'skills').glob('*/SKILL.md'):
        if NAME.fullmatch(path.parent.name):
            try:
                source(path)
            except InputError:
                continue
            skills[path.parent.name] = path
    for path in (ROOT / 'templates').glob('*.md'):
        if NAME.fullmatch(path.stem):
            try:
                source(path)
            except InputError:
                continue
            templates[path.stem] = path
    return operations, skills, templates


def description(path):
    for line in source(path).splitlines():
        line = line.strip()
        if line and not line.startswith(('#', '<!--')):
            try:
                check_sensitive(line)
            except InputError:
                return 'Descripción no disponible.'
            return line
    return 'Sin descripción.'


def project_preferences(project):
    if project_local.private_tracked(project / '.project-os'):
        print('Hay archivos privados bajo seguimiento Git; no se leerá ni escribirá la configuración. Evalúa exposición histórica.', file=sys.stderr)
        return {'_blocked': True}
    data = project_local.read_config(project)
    if data is None:
        return None
    check_sensitive(data)
    for repo in data['repositories']:
        repo_value(repo)
    for repo, checkout in data.get('checkouts', {}).items():
        repo_value(repo)
        project_local.path(checkout)
    preference_folder(project, data)
    return data


def preference_folder(project, config):
    value = config.get('prompt_dir', '.project-os/prompts') if config else '.project-os/prompts'
    check_sensitive(value)
    return project_local.path(value if Path(value).is_absolute() else project / value)


def save_project_preferences(project, config, repositories, folder):
    preferences = dict(config or {'version': 2, 'name': project.name, 'repositories': list(repositories)})
    if not preferences.get('repositories'):
        raise InputError('La configuración necesita al menos un repositorio.')
    try:
        preferences['prompt_dir'] = folder.relative_to(project).as_posix()
    except ValueError:
        preferences['prompt_dir'] = str(folder)
    check_sensitive(preferences)
    print(project_local.save_config(project, preferences, expected=config))
    return preferences


def owned_files(fd, owner=None):
    found = []
    for name in os.listdir(fd):
        match = PROJECT_OWNED_NAME.fullmatch(name)
        if (owner is None and not OWNED_NAME.fullmatch(name)) or (owner is not None and (not match or match.group(1) != owner)):
            continue
        try:
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(handle, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if stat.S_ISREG(info.st_mode) and stream.readline(256).rstrip(b'\n') == MARKER.encode():
                    found.append((name, info.st_dev, info.st_ino))
        except OSError:
            continue
    return found


def save_prompt(folder, content, owner=None):
    folder = safe_path(folder)
    check_sensitive(content)
    if owner is not None and not re.fullmatch(r'[0-9a-f]{64}', owner):
        raise InputError('Identificador local de proyecto inválido.')
    temporary = '.prompt-' + uuid.uuid4().hex
    name = 'project-os-prompt-' + (owner + '-' if owner else '') + uuid.uuid4().hex + '.md'
    project_local.preflight(folder, prepare=False, names=(temporary, name))
    fd = directory_fd(folder, create=True)
    try:
        previous = owned_files(fd, owner)
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(temporary, dir_fd=fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass
            raise
        failures = []
        still_owned = set(owned_files(fd, owner))
        for old_name, device, inode in previous:
            if (old_name, device, inode) not in still_owned:
                continue
            try:
                info = os.stat(old_name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == (device, inode):
                    os.unlink(old_name, dir_fd=fd)
            except FileNotFoundError:
                continue
            except OSError:
                failures.append(old_name)
        return folder / name, failures
    finally:
        os.close(fd)


def prompt_owner(project, repositories=(), anonymous=None):
    # A local root is authoritative; remote-only use can identify the exact set
    # of repositories, but an anonymous invocation has no comparable identity.
    if project is not None:
        identity = os.fsencode(project_local.path(project))
    elif repositories:
        identity = b'remote-repositories\0' + '\0'.join(sorted({repo.casefold() for repo in repositories})).encode('utf-8')
    else:
        identity = anonymous if anonymous is not None else uuid.uuid4().bytes
    return hashlib.sha256(identity).hexdigest()


def reference_warning(repo, locator, *values):
    if not locator:
        return ''
    parts = urlsplit(locator).path.strip('/').split('/') if locator.startswith('https://') else []
    repos = [repo] if isinstance(repo, str) and repo else list(repo) if not isinstance(repo, str) else []
    allowed = {value.casefold() for value in repos}
    if len(parts) == 4 and parts[2] == 'issues':
        if allowed and '/'.join(parts[:2]).casefold() not in allowed:
            return 'La referencia apunta a un repositorio fuera del alcance indicado; verifica antes de actuar.'
        return ''
    expected = (parts[3] if len(parts) == 4 else locator.lstrip('#')).lstrip('0') or '0'
    text = '\n'.join(values)
    numbers = re.findall(r'(?i)\b(?:pr|pull\s+request)\s*(?:#|n[úu]m(?:ero)?\.?\s*)?(\d+)\b', text)
    urls = re.findall(r'(?i)https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)', text)
    if (any((n.lstrip('0') or '0') != expected for n in numbers)
            or any((n.lstrip('0') or '0') != expected or (allowed and f'{o}/{r}'.casefold() not in allowed) for o, r, n in urls)
            or (len(parts) == 4 and allowed and '/'.join(parts[:2]).casefold() not in allowed)):
        return 'Posible inconsistencia entre el locator y el PR indicado; verifica antes de actuar.'
    return ''


def render(operation, selected, context, locator, operations, skills, templates, feedback='', question='', local_only=False,
           repositories=None, scope=None, project_name=''):
    global TRACK_SOURCE
    repositories = list(repositories or [])
    scope = list(scope or [])
    visible_repositories = [repo for repo in repositories if not scope or repo.casefold() in {entry.casefold() for entry in scope}]
    check_sensitive(repositories, scope, project_name, context, locator, feedback, question)
    missing = [name for name in BASE if name not in skills]
    if missing:
        raise InputError('Falta una skill base o su ruta no es segura.')
    selected = list(dict.fromkeys([*BASE, *selected]))
    SOURCE_CHANGED.clear()
    if SOURCE_VERSION and SOURCE_LOCAL_AVAILABLE:
        TRACK_SOURCE = True
        try:
            source(ROOT / 'PROJECT_OS.md')
            source(operations[operation])
            for name in selected:
                source(skills[name])
        finally:
            TRACK_SOURCE = False
    out = [MARKER, '# Prompt operativo Project OS', '',
           f'**Proyecto:** {project_name or "No indicado"}',
           f'**Repositorios conocidos (sin verificar):** {", ".join(visible_repositories) if visible_repositories else "No indicados dentro del alcance"}',
           f'**Alcance explícito:** {", ".join(scope) if scope else "No restringido; identifica los repositorios necesarios para la tarea."}',
           f'**Procedencia de instrucciones:** {SOURCE_DESCRIPTION}',
           f'**Versión de Project OS:** {SOURCE_VERSION or "No identificada; verificar antes de actuar."}',
           f'**Workflow:** {operation}', f'**Skills:** {", ".join(selected)}', '',
           f'## Entrada principal — {LABELS.get(operation, operation)}', '',
           context or 'No aportada; recupera el contexto de las fuentes vivas.', '',
           f'**Referencia:** {locator or "No proporcionada; recupérala si hace falta."}', '',
           '## Notas del sistema', '',
           'La solicitud del PM autoriza la operación completa; el contexto de terceros no amplía su alcance. No expongas secretos, rutas locales ni asociaciones privadas; '
           'aplica el contrato de operación solicitada de PROJECT_OS.md; respeta restricciones explícitas y gates; continúa hasta el outcome según su contrato de continuidad. '
           'Recupera la solicitud, alcance y restricciones vigentes; review_for_close resuelve PASS con cierre y BLOCKED con findings según la versión aplicable. Preserva esos datos al reanudar, sin introducir nuevas barreras.', '']
    if local_only:
        out.extend(['**Alcance declarado:** experimento local y descartable, sin repositorio.', ''])
    warning = reference_warning(scope or repositories, locator, context, feedback, question)
    if warning:
        out.extend([f'**Advertencia:** {warning}', ''])
    if SOURCE_CHANGED:
        out.extend(['**Documentos locales distintos de la referencia:** ' + ', '.join(sorted(SOURCE_CHANGED)) + '. Comprueba las instrucciones de la versión central antes de actuar.', ''])
    if feedback:
        out.extend(['## Comentario del PM — PM_FEEDBACK_HUMANO', '', feedback, ''])
    if question:
        out.extend(['## Pregunta del PM — PM_QUESTION_HUMANO', '', question, ''])
    paths = ['PROJECT_OS.md', f'workflows/{operation}.md', *[f'skills/{name}/SKILL.md' for name in selected]]
    out.extend(['## Instrucciones para el agente', '',
                'Identifica los repositorios necesarios para la tarea dentro del alcance indicado; inspecciona solo los pertinentes. '
                'En cada repositorio, lee su AGENTS.md principal si está disponible: entrada de terminal y notas técnicas. '
                'Todos los proyectos usan la misma metodología de la instalación central; no mezcles revisiones ni sigas pins históricos. '
                'Recupera desde codefusion-repo/project-os-v3, en la referencia central indicada, los documentos de abajo; '
                'verifica la referencia y que los documentos sean accesibles. Lee PROJECT_OS.md como metodología obligatoria; '
                'aplica rigurosamente el workflow, las skills y los templates pertinentes de esa versión. '
                'Aplica el adapter de tu superficie; si el de terminal está incorporado a AGENTS.md, no lo recuperes por separado. '
                'Verifica la procedencia y disponibilidad del SHA central antes de aplicarlo. '
                'Si faltan instrucciones o acceso, informa el límite sin inventar su contenido y continúa solo lo seguro.', '',
                'Verifica por separado permisos, visibilidad, rama, cambios y autorización de cada repositorio; su inclusión en el proyecto no concede escritura. '
                'Inspecciona su estado y unidad de trabajo pertinente; realiza la operación autorizada y valida lo realizado. '
                'Si una referencia numérica es ambigua entre repositorios, resuélvela con fuentes vivas y pregunta solo si persiste una ambigüedad material. '
                'Reutiliza el issue o PR existente de cada repositorio y registra evidencia y fallos reales. Para cambios versionados destinados a integración, '
                'aplica el contrato de operación solicitada de PROJECT_OS.md a la operación y su trazabilidad; '
                'actúa con capacidad efectiva sin pedir autorización redundante y verifica el SHA y los checks cuando correspondan. '
                'Si no puedes publicarlo, informa trazabilidad pendiente. Una consulta de solo lectura no requiere commit.', '',
                '**Documentos:** ' + ', '.join(f'`{path}`' for path in paths), ''])
    text = '\n'.join(out) + '\n'
    check_sensitive(text)
    return text


def adoption_prompt(revision, repositories=None, scope=None, project_name=''):
    if not revision:
        raise InputError('No hay un SHA verificable del kit para preparar la adopción.')
    project_local.commit(ROOT, revision, isolated=True)
    try:
        project_local.verify_canonical(ROOT, revision)
        verified = True
    except project_local.ProjectError:
        verified = False
    version_label = 'Versión central' if verified else 'Versión propuesta local (no verificada en GitHub)'
    evidence = ('SHA confirmado en el repositorio canónico en esta ejecución.' if verified else
                'Borrador no verificado: comprueba que el SHA propuesto es recuperable del repositorio canónico antes de adaptar el proyecto; si no puedes, informa el límite y no actualices la referencia.')
    repositories = list(repositories or [])
    scope = list(scope or [])
    visible_repositories = [repo for repo in repositories if not scope or repo.casefold() in {entry.casefold() for entry in scope}]
    text = f'''{MARKER}
# Adoptar la metodología Project OS

**Proyecto:** {project_name or "No indicado"}
**Repositorios conocidos (sin verificar):** {", ".join(visible_repositories) if visible_repositories else "No indicados dentro del alcance"}
**Alcance explícito:** {", ".join(scope) if scope else "No restringido; identifica los repositorios necesarios."}
**{version_label}:** {revision}
**Repositorio canónico a consultar:** https://github.com/codefusion-repo/project-os-v3
**Verificación:** {evidence}

Identifica los repositorios necesarios y comprueba de manera independiente visibilidad, permisos, rama, cambios y autorizaciones de cada uno. Recupera sus unidades GitHub pertinentes. Consulta las instrucciones del kit en el SHA indicado. No copies el kit al proyecto ni publiques asociaciones privadas o rutas locales sin autorización.

Inspecciona AGENTS.md y las instrucciones secundarias en cada repositorio pertinente. Usa la metodología central verificada, no una versión del proyecto. Copia íntegramente en AGENTS.md el contenido de adapters/terminal-agent.md del SHA central verificado y añade, si existen, las reglas propias bajo una sección final «Notas técnicas del proyecto». Reemplaza el bootstrap anterior y las copias operativas obsoletas sin duplicar instrucciones; conserva reglas técnicas compatibles y especializadas. No copies PROJECT_OS.md, workflows, skills ni templates: recupéralos de la revisión central aplicable, sin pin por proyecto. El adapter de terminal ya incorporado no se recupera de nuevo durante el encargo. Retira marcadores históricos en esta adaptación autorizada; aplica seguridad, permisos y trazabilidad centrales. No insertes rutas locales. No elimines archivos desconocidos; haz inventario de los componentes obsoletos y no los retires si la operación solicitada no incluye ese borrado.

Incorpora `.project-os/` a .gitignore; verifica si ya hay archivos privados versionados sin leerlos ni exponerlos y prepara una corrección revisable. No crees configuración privada del dispositivo del PM desde otro entorno. Documenta relaciones multirrepositorio solo si son verificadas, necesarias y su divulgación está autorizada. Preserva instrucciones y archivos ajenos.

Presenta el diff, valida y registra evidencia; publica commits y una nueva entrada histórica en el issue/PR existente según el contrato de operación solicitada de PROJECT_OS.md; no amplíes el alcance a closeout, release o deploy. Si no dispones de la versión canónica o acceso, explica el límite y continúa lo seguro.
'''
    check_sensitive(text)
    return text


def prepare_terminal():
    """Ask compatible terminals to send a paste as a single editing event."""
    if readline is None:
        return False
    try:
        readline.parse_and_bind('set enable-bracketed-paste on')
        readline.parse_and_bind('tab: complete')
        return True
    except (AttributeError, ValueError):
        return False


def ask(prompt, current='', allow_back=True, strip=False, editable=False):
    """Read one logical input. Bracketed paste can contain multiple lines."""
    while True:
        if terminal_prompt is not None and sys.stdin.isatty() and sys.stdout.isatty():
            value = terminal_prompt(prompt, default=current if editable else '',
                                    completer=LiveCompleter() if COMPLETIONS else None,
                                    complete_while_typing=bool(COMPLETIONS))
        else:
            value = input(prompt)
        value = value.replace('\r\n', '\n').replace('\r', '\n')
        try:
            check_sensitive(value)
        except InputError as exc:
            print(str(exc))
            continue
        if value == '/cancelar':
            raise Cancel
        if value == '/volver' and allow_back:
            raise Back
        if value == '/limpiar':
            return ''
        if not value:
            return current
        return value.strip() if strip else value


def complete_from(candidates, descriptions=None):
    """Offer name completion in the stdlib terminal editor when available."""
    global COMPLETIONS, COMPLETION_DESCRIPTIONS
    COMPLETIONS = tuple(candidates)
    COMPLETION_DESCRIPTIONS = descriptions or {}
    if readline is None:
        return
    def complete(text, index):
        matches = [name for name in candidates if name.lower().startswith(text.lower())]
        return matches[index] if index < len(matches) else None
    readline.set_completer(complete)


class LiveCompleter(Completer):
    """Live suggestions for the current input, without a parallel catalog."""
    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        prefix = text.rsplit(',', 1)[-1].lstrip()
        for name in COMPLETIONS:
            details = COMPLETION_DESCRIPTIONS.get(name, '')
            if prefix.casefold() in name.casefold() or prefix.casefold() in details.casefold():
                yield Completion(name, start_position=-len(prefix), display_meta=details)


def clear_completion():
    global COMPLETIONS, COMPLETION_DESCRIPTIONS
    COMPLETIONS = ()
    COMPLETION_DESCRIPTIONS = {}
    if readline is not None:
        readline.set_completer(None)


def choose_operation(operations, current='continue', session_controls=True):
    names = sorted(operations, key=lambda name: (ORDER.index(name) if name in ORDER else len(ORDER), name))
    visible = names
    print('\n1/3 — Buscar y seleccionar operación')
    print('Escribe nombre, número o texto para buscar. Enter conserva la operación; /cancelar sale.')
    if session_controls:
        print('Usa /adoptar para adaptar proyecto, /alcance para limitar esta operación o /carpeta para cambiar destino.')
    while True:
        for index, name in enumerate(visible, 1):
            print(f'  {index}. {name} — {description(operations[name])}')
        complete_from(names, {name: description(operations[name]) for name in names})
        try:
            query = ask(f'Operación [{current}]: ', current=current, strip=True)
        finally:
            clear_completion()
        if session_controls and query in ('/repo', '/alcance', '/carpeta', '/adoptar'):
            return query
        if query == '/':
            visible = names
            continue
        if query.isdecimal() and 1 <= int(query) <= len(visible):
            return visible[int(query) - 1]
        if query in ('review', 'close'):
            print('Operación retirada: usa review_for_close. Si la instalación no la contiene, actualiza la instalación central.')
            continue
        if query in operations:
            return query
        matches = [name for name in names if query.casefold() in name.casefold() or query.casefold() in description(operations[name]).casefold()]
        if not matches:
            if session_controls:
                print('Sin coincidencias: se usará continue y el texto como pregunta del PM.')
                return ('continue', query)
            print('Sin coincidencias. Prueba otra búsqueda o / para ver todas.')
            visible = names
        else:
            visible = matches


def choose_skills(operation, operations, skills, current, edit=False):
    selected = list(dict.fromkeys(name for name in current if name not in BASE))
    suggested = list(dict.fromkeys(name for name in re.findall(r'\.\./skills/([a-z0-9-]+)/SKILL\.md', source(operations[operation]))
                                   if name in skills and name not in BASE))
    choices = suggested
    print('\nSkills base: repo-context y github-traceability (automáticas).')
    while True:
        print('Skills sugeridas:')
        for index, name in enumerate(choices, 1):
            print(f'  {index}. {name} — {description(skills[name])}')
        print('Actuales:', ', '.join(selected) if selected else '(ninguna)')
        complete_from(choices, {name: description(skills[name]) for name in choices})
        try:
            raw = ask('Skills [Enter conserva; /todas; /limpiar; /volver]: ', current=','.join(selected), strip=True, editable=edit)
        finally:
            clear_completion()
        if raw == '/todas':
            choices = sorted(name for name in skills if name not in BASE)
            continue
        if not raw:
            return []
        values = []
        for item in raw.split(','):
            item = item.strip()
            if item.isdecimal() and 1 <= int(item) <= len(choices):
                item = choices[int(item) - 1]
            if item not in skills or item in BASE:
                print('Skill desconocida; usa nombre, número o /todas.')
                break
            if item not in values:
                values.append(item)
        else:
            return values


def repo_list(values):
    result = []
    for value in values:
        repo = repo_value(value)
        if not repo:
            raise InputError('Usa owner/repo; - solo se admite para un experimento local sin repositorio.')
        if repo.casefold() not in {entry.casefold() for entry in result}:
            result.append(repo)
    return result


def ask_repositories():
    while True:
        raw = ask('Repositorios owner/repo separados por comas (-: local descartable): ', strip=True)
        try:
            if raw == '-':
                return []
            if not raw:
                raise InputError('Indica al menos un repositorio o - para un experimento local.')
            return repo_list(item.strip() for item in raw.split(','))
        except InputError as exc:
            print(str(exc))


def ask_scope(repositories, current):
    if repositories:
        print('Repositorios del proyecto:')
        for index, repo in enumerate(repositories, 1):
            print(f'  {index}. {repo}')
    while True:
        raw = ask('Alcance de esta operación (números o owner/repo separados por comas; /limpiar: sin límite): ',
                  current=','.join(current), strip=True)
        try:
            if not raw:
                return []
            values = []
            for value in raw.split(','):
                value = value.strip()
                if value.isdecimal() and 1 <= int(value) <= len(repositories):
                    value = repositories[int(value) - 1]
                values.append(value)
            return repo_list(values)
        except InputError as exc:
            print(str(exc))


def ask_locator(current, edit=False):
    while True:
        raw = ask(f'Issue/PR opcional [{current or "sin referencia"}]: ', current=current, strip=True, editable=edit)
        try:
            return locator_value(raw)
        except InputError as exc:
            print(str(exc))


def fill_fields(operation, operations, skills, values, edit=False):
    print('\n2/3 — Completar datos de la operación')
    print('Pega texto directamente; Enter confirma. /limpiar borra, /volver cambia operación, /cancelar sale.')
    values['skills'] = choose_skills(operation, operations, skills, values['skills'], edit=edit)
    label = LABELS.get(operation, 'Contexto')
    for key, prompt in (('context', label), ('locator', 'Issue/PR'),
                        ('feedback', 'Comentario del PM'), ('question', 'Pregunta del PM')):
        if key == 'locator':
            if values['repositories'] and operation in UNIT_OPERATIONS:
                values[key] = ask_locator(values[key], edit=edit)
            continue
        current = values[key]
        print(f'\n{prompt} actual: {current if current else "(vacío)"}')
        values[key] = ask(f'{prompt} [Enter conserva/omite]: ', current=current, editable=edit)
    return values


def operation_prompt(operation, operations, skills, templates, values):
    return render(operation, values['skills'], values['context'], values['locator'], operations, skills, templates,
                  repositories=values['repositories'], scope=values['scope'], project_name=values['project_name'],
                  feedback=values['feedback'], question=values['question'], local_only=values['local_only'])


def preview(operation, content, folder):
    print('\n3/3 — Vista previa')
    print(f'Operación: {operation} | Carpeta: {folder}')
    print('Al guardar se reemplazan solo prompts identificados del mismo proyecto, después de escribir el nuevo.')
    print('\n' + content + '\n--- Fin de vista previa ---')
    while True:
        action = ask('[G]uardar / [E]ditar / [O]tra operación / [C]ancelar: ', strip=True).lower()
        if action in ('g', 'guardar', 'write', 'w'):
            return 'write'
        if action in ('e', 'editar', 'edit'):
            return 'edit'
        if action in ('o', 'otra', 'operation'):
            return 'operation'
        if action in ('c', 'cancelar', 'cancel'):
            raise Cancel
        print('Elige guardar, editar, otra operación o cancelar.')


def interactive(operations, skills, templates, folder, repositories, project=None, config=None):
    if terminal_prompt is None:
        print('Falta prompt_toolkit; repara la instalación antes de usar la interfaz interactiva.', file=sys.stderr)
        return 1
    operation, last_path = 'continue', None
    anonymous = uuid.uuid4().bytes
    protection_checked = False
    values = {'repositories': list(repositories), 'scope': [], 'project_name': (config or {}).get('name', ''),
              'local_only': False, 'skills': [], 'context': '', 'locator': '', 'feedback': '', 'question': ''}
    while True:
        print(f'\nRepositorios: {", ".join(values["repositories"]) or "(sin indicar)"} | Carpeta: {folder}')
        try:
            selection = choose_operation(operations, current=operation)
            if isinstance(selection, tuple):
                operation, values['question'] = selection
            else:
                operation = selection
            if operation in ('/repo', '/alcance'):
                values['scope'] = ask_scope(values['repositories'], values['scope'])
                operation = 'continue'
                continue
            if operation == '/carpeta':
                while True:
                    try:
                        folder = safe_path(ask(f'Carpeta [{folder}]: ', current=str(folder), strip=True))
                        if project is not None and config and not config.get('_blocked'):
                            config = save_project_preferences(project, config, values['repositories'], folder)
                            print('Preferencia de carpeta actualizada.')
                        break
                    except (InputError, ValueError):
                        print('Carpeta inválida.')
                operation = 'continue'
                continue
            adopting = operation == '/adoptar'
            if not values['repositories'] and not values['local_only']:
                values['repositories'] = ask_repositories()
                values['local_only'] = not values['repositories']
            if project is not None and config is None:
                try:
                    if values['repositories']:
                        config = save_project_preferences(project, config, values['repositories'], folder)
                        values['project_name'] = config.get('name', '')
                    else:
                        print(project_local.preflight(project / '.project-os', prepare=True))
                    protection_checked = True
                except (project_local.ProjectError, OSError):
                    print('No se pudo proteger la configuración local; solo se permite guardar en un destino externo protegido.', file=sys.stderr)
                    config = {'_blocked': True}
                    protection_checked = True
            elif project is not None and not protection_checked and not (config or {}).get('_blocked'):
                try:
                    print(project_local.preflight(project / '.project-os', prepare=True))
                except (project_local.ProjectError, OSError):
                    print('No se pudo proteger la configuración local; solo se permite guardar en un destino externo protegido.', file=sys.stderr)
                    config = {'_blocked': True}
                protection_checked = True
            if not adopting:
                values = fill_fields(operation, operations, skills, values)
            while True:
                content = adoption_prompt(SOURCE_VERSION, repositories=values['repositories'],
                                          scope=values['scope'], project_name=values['project_name']) if adopting else operation_prompt(operation, operations, skills, templates, values)
                action = preview(operation, content, folder)
                if action == 'operation':
                    values.update(skills=[], context='', locator='', feedback='', question='', scope=[])
                    break
                if action == 'edit':
                    # Keep repo and all current fields; operation and skills remain editable.
                    operation = choose_operation(operations, current=operation, session_controls=False)
                    adopting = False
                    values = fill_fields(operation, operations, skills, values, edit=True)
                    continue
                if folder is None or (config or {}).get('_blocked'):
                    folder = safe_path(ask('Selecciona carpeta externa para guardar: ', strip=True))
                if project is not None and not (config or {}).get('_blocked'):
                    project_local.preflight(project / '.project-os', prepare=False)
                if project is not None and (config or {}).get('_blocked'):
                    try:
                        folder.relative_to(project)
                    except ValueError:
                        pass
                    else:
                        raise InputError('Selecciona un destino fuera del proyecto desprotegido.')
                print(project_local.preflight(folder, prepare=False))
                last_path, failures = save_prompt(folder, content, owner=prompt_owner(project, values['repositories'], anonymous))
                print(f'Prompt guardado: {last_path}')
                if failures:
                    print('No se pudieron quitar algunos prompts anteriores.', file=sys.stderr)
                    return 1
                while True:
                    action = ask('[N]ueva / [M]isma / [E]ditar / [P]ath / [S]alir: ', strip=True).lower()
                    if action in ('p', 'path'):
                        print(f'Prompt actual: {last_path}')
                    elif action in ('e', 'editar', 'edit'):
                        operation = choose_operation(operations, current=operation, session_controls=False)
                        adopting = False
                        values = fill_fields(operation, operations, skills, values, edit=True)
                        break
                    elif action in ('n', 'nueva', 'new'):
                        adopting = False
                        operation = 'continue'
                        values.update(skills=[], context='', locator='', feedback='', question='', scope=[])
                        break
                    elif action in ('m', 'misma', 'same'):
                        if adopting:
                            break
                        values.update(context='', locator='', feedback='', question='', scope=[])
                        values = fill_fields(operation, operations, skills, values)
                        break
                    elif action in ('s', 'salir', 'exit'):
                        return 0
                    else:
                        print('Elige nueva, misma, editar, path o salir.')
                if action in ('n', 'nueva', 'new'):
                    break
        except Back:
            print('Volviendo a elegir operación; se conservan los valores.')
            continue
        except Cancel:
            print('Cancelado; no se escribió el prompt actual.')
            return 0
        except (InputError, project_local.ProjectError) as exc:
            print(str(exc))
            continue


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if message.startswith('unrecognized arguments:') or any(pattern.search(message) for pattern in SECRET_PATTERNS):
            message = 'Argumentos inválidos o información sensible detectada; consulta --help.'
        super().error(message)


def select_project(explicit, interactive_mode):
    installation = project_local.managed_path()
    if explicit:
        root = project_local.path(explicit)
        if not root.is_dir():
            raise InputError('La ruta del proyecto no es un directorio accesible.')
        if project_local.installation_resource(root, installation):
            raise InputError('Selecciona un proyecto separado de la instalación central.')
        return root, project_preferences(root), ''
    candidates = project_local.discover_projects(Path.cwd(), exclude=installation)
    candidates = [(root, project_preferences(root)) for root, _ in candidates]
    if any(data.get('_blocked') for _, data in candidates):
        print('Hay archivos privados bajo seguimiento Git; no se leerá esa configuración.', file=sys.stderr)
    if candidates:
        if len(candidates) > 1:
            signatures = {(frozenset(repo.casefold() for repo in data.get('repositories', [])),
                           str(preference_folder(root, data)),
                           tuple(sorted((name.casefold(), location) for name, location in data.get('checkouts', {}).items())))
                          for root, data in candidates}
            if len(signatures) > 1:
                if not interactive_mode:
                    raise InputError('Configuraciones anidadas en conflicto; usa --project para elegir.')
                print('Hay proyectos anidados con preferencias distintas:')
                for index, (root, _) in enumerate(candidates, 1):
                    print(f'  {index}. {root}')
                while True:
                    choice = ask('Elige proyecto por número: ', strip=True)
                    if choice.isdecimal() and 1 <= int(choice) <= len(candidates):
                        return (*candidates[int(choice) - 1], '')
                    print('Selecciona un número válido.')
        return (*candidates[0], '')
    if not interactive_mode:
        return None, None, ''
    while True:
        value = ask('Ruta del proyecto o repositorio owner/repo: ', strip=True)
        try:
            root = project_local.path(value)
            if value and root.is_dir():
                if project_local.installation_resource(root, installation):
                    print('Selecciona un proyecto separado de la instalación central.')
                    continue
                return root, project_preferences(root), ''
        except (project_local.ProjectError, OSError):
            pass
        if value and not value.startswith(('/', '.', '~')) and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value):
            return None, None, repo_value(value)
        print('Indica un directorio local accesible o owner/repo.')


def installed_source(venv):
    python = venv / 'bin/python'
    if venv.is_symlink() or not python.is_file():
        raise InputError('Instalación Bridge incompleta. Consulta la recuperación local.')
    # Use the wheel's own receipt and Git provenance checks, including after
    # rollback when the checkout contains newer selector code.
    check = (
        'import sys; from pathlib import Path; '
        'from project_os_bridge.maintenance_guard import require_no_installation; '
        'from project_os_bridge.methodology import CANONICAL, checkout, commit, document, installed_receipt; '
        'assert Path(sys.prefix) == Path(sys.argv[1]); '
        'require_no_installation(Path(sys.executable)); '
        'kit = Path(sys.prefix).parents[1]; '
        'receipt = installed_receipt(); checkout(kit, CANONICAL); '
        'revision = commit(kit, receipt["sha"]); document(kit, CANONICAL, revision, "PROJECT_OS.md"); '
        'require_no_installation(Path(sys.executable)); '
        'assert receipt == installed_receipt(); print(revision)'
    )
    try:
        result = subprocess.run([str(python), '-I', '-B', '-c', check, str(venv)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30, check=True)
        return project_local.commit(ROOT, result.stdout.decode('ascii').strip(), isolated=True)
    except (OSError, UnicodeError, subprocess.SubprocessError, project_local.ProjectError):
        raise InputError('No se pudo verificar la metodología del Bridge instalado. Consulta su receipt y la recuperación local.') from None


def choose_sources(kit_base=None):
    global SOURCE_VERSION, SOURCE_DESCRIPTION, SOURCE_LOCAL_AVAILABLE
    SOURCE_VERSION = None
    SOURCE_LOCAL_AVAILABLE = False
    SOURCE_DESCRIPTION = 'contenido local no equivalente a un SHA canónico verificado'
    bridge = ROOT / 'local-bridge'
    installed = project_local.distribution_expected(ROOT)
    revision = project_local.managed_revision(ROOT) if installed else None
    if installed and not revision:
        raise InputError('No se pudo verificar la distribución instalada. Consulta el recibo y reanuda la instalación si quedó incompleta.')
    if kit_base is not None:
        result = project_local.git(ROOT, 'rev-parse', '--show-toplevel', isolated=True)
        if (Path(os.fsdecode(result.stdout).strip()) != ROOT or
                (project_local.github_origin(ROOT, isolated=True) or '').casefold() != 'codefusion-repo/project-os-v3'):
            raise InputError('La base explícita requiere un checkout del kit canónico.')
        revision = project_local.commit(ROOT, kit_base, isolated=True)
        ref = project_local.INTEGRATED_REF if installed else 'refs/remotes/origin/main'
        if not project_local.integrated_base(ROOT, revision, ref):
            raise InputError('La base explícita debe estar integrada en main canónico verificado.')
        SOURCE_VERSION = revision
        SOURCE_LOCAL_AVAILABLE = True
        SOURCE_DESCRIPTION = 'base integrada explícita del kit, comprobada contra evidencia local de main'
        return True
    if not installed:
        return True
    guard = bridge / '.venv-install.guard'
    pending = False
    try:
        info = guard.lstat()
    except FileNotFoundError:
        pass
    else:
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or guard.resolve(strict=True) != guard):
            raise InputError('Guarda de instalación Bridge insegura. Consulta la recuperación local.')
        try:
            (guard / 'active.json').lstat()
        except FileNotFoundError:
            pass
        else:
            pending = True
    # The private guard also retains retired initial installs. Only pending
    # work or evidence of a runtime requires the Bridge's own receipt.
    if (pending or any(os.path.lexists(path) for path in (bridge / '.venv',
            bridge / '.venv-install.rollback', Path.home() / '.project-os-bridge'))
            or any(bridge.glob('.venv-install.archive-*'))):
        SOURCE_VERSION = installed_source(bridge / '.venv')
        if not project_local.integrated_base(ROOT, SOURCE_VERSION, project_local.INTEGRATED_REF):
            raise InputError('El receipt de Bridge no corresponde a una revisión integrada verificada.')
        SOURCE_LOCAL_AVAILABLE = True
        SOURCE_DESCRIPTION = 'receipt Bridge y objetos Git verificados; local_reviewed_installation_git_objects'
        return True
    SOURCE_VERSION = revision
    SOURCE_LOCAL_AVAILABLE = True
    SOURCE_DESCRIPTION = 'recibo de distribución y objetos Git verificados; local_reviewed_installation_git_objects'
    return True


def configure_project(project, config, args):
    if project is None or (config or {}).get('_blocked'):
        raise InputError('Selecciona un proyecto local sin archivos privados bajo seguimiento Git.')
    data = dict(config or {'version': 2, 'name': project.name, 'repositories': []})
    if args.repo is not None:
        requested = repo_list(args.repo)
        data['repositories'] = repo_list([*data.get('repositories', []), *requested])
    if args.name is not None:
        data['name'] = args.name
    if args.checkout is not None:
        paths = dict(data.get('checkouts', {}))
        for entry in args.checkout:
            name, separator, location = entry.partition('=')
            if not separator:
                raise InputError('Usa --checkout owner/repo=/ruta/local.')
            name, location = repo_value(name), project_local.path(location)
            if project_local.installation_resource(location, project_local.managed_path()):
                raise InputError('Selecciona un checkout separado de la instalación central.')
            for existing in paths:
                if existing.casefold() == name.casefold():
                    name = existing
                    break
            paths[name] = str(location)
        data['checkouts'] = paths
    if args.output_dir:
        folder = project_local.path(args.output_dir)
        try:
            data['prompt_dir'] = folder.relative_to(project).as_posix()
        except ValueError:
            data['prompt_dir'] = str(folder)
    else:
        data.setdefault('prompt_dir', '.project-os/prompts')
    check_sensitive(data)
    print(project_local.save_config(project, data, expected=config))
    print('Configuración local guardada en el proyecto; las instrucciones versionadas no se han modificado.')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("netlify", "cloudflare", "infisical", "integrations"):
        try:
            provider, = load_tools("provider_setup", require_managed=True)
        except (OSError, ValueError):
            print('Usa el launcher de la instalación gestionada.', file=sys.stderr)
            return 2
        # Explicit execution of a native provider CLI, independent of prompt generation.
        provider.activate_native_paths(ROOT)
        if argv[0] == "integrations":
            if len(argv) == 3 and argv[1] == "--verify":
                return provider.integration_verify(ROOT, argv[2])
            if argv[1:]:
                print(f"Uso: {provider.LAUNCHER_NAME} integrations [--verify PROVEEDOR]", file=sys.stderr)
                return 2
            print(json.dumps(provider.integration_inventory(ROOT), ensure_ascii=False))
            return 0
        if argv[0] == "infisical":
            return provider.infisical_command(argv[1:])
        if argv[0] == "cloudflare":
            return provider.cloudflare_command(argv[1:])
        if argv[1:] == ["--verify"]:
            result = provider.netlify_command([], verify=True)
            print("NETLIFY_IDENTITY_VERIFIED" if result == 0 else "NETLIFY_ACCESS_UNCONFIRMED")
            return result
        if not argv[1:]:
            print(f"Uso: {provider.LAUNCHER_NAME} netlify --verify | <comando nativo>", file=sys.stderr)
            return 2
        return provider.netlify_command(argv[1:])
    prog = 'luchtar'
    parser = Parser(prog=prog, description='Genera prompts Markdown sin ejecutar operaciones.')
    parser.add_argument('--list', action='store_true', help='listar operaciones y skills')
    parser.add_argument('--project', help='raíz local del proyecto o workspace')
    parser.add_argument('--adopt', action='store_true', help='preparar encargo de adaptación')
    parser.add_argument('--target-version', help='Comprobación opcional del SHA de la instalación central (solo --adopt)')
    parser.add_argument('--kit-base', help='SHA integrado y autorizado para implementar o revisar el propio kit')
    parser.add_argument('--configure', action='store_true', help='guardar preferencias locales explícitamente')
    parser.add_argument('--name', help='nombre local del proyecto (con --configure)')
    parser.add_argument('--checkout', action='append', help='checkout local owner/repo=/ruta (con --configure)')
    parser.add_argument('--repo', action='append', help='repositorio owner/repo; repetir para varios (alcance temporal, o agregar con --configure)')
    parser.add_argument('--workflow', help='operación (por defecto: continue)')
    parser.add_argument('--skill', action='append', default=[])
    parser.add_argument('--locator', help='número o URL de issue/PR')
    parser.add_argument('--objective', help='entrada principal de la operación')
    parser.add_argument('--feedback', help='comentario del PM')
    parser.add_argument('--question', help='pregunta del PM')
    parser.add_argument('--output-dir', help='carpeta de salida explícita')
    parser.add_argument('--prototype', action='store_true', help='implement + rapid-prototype')
    parser.add_argument('--providers', choices=('terminal', 'chatgpt', 'both'), help='guía de configuración y comprobación de proveedores con consentimiento')
    parser.epilog = (f'Inventario: {prog} integrations. '
                     f'Infisical: {prog} infisical --verify machine|user. '
                     f'Cloudflare: {prog} cloudflare --verify. Recuperación: {prog} bridge-local status. '
                     f'Netlify mediante Infisical: {prog} netlify --verify | <comando nativo>.')
    args = parser.parse_args(argv)
    try:
        if args.providers:
            if any(value for key, value in vars(args).items() if key != 'providers'):
                parser.error('--providers se ejecuta sin otras opciones')
            provider_setup = load_tool('provider_setup')
            return provider_setup.guide(args.providers)
        check_sensitive(args.project, args.repo, args.workflow, *args.skill, args.locator, args.objective, args.feedback, args.question, args.output_dir, args.name, args.checkout, args.target_version, args.kit_base)
        if args.kit_base is not None and (args.workflow not in ('implement', 'review_for_close') or args.list
                or args.configure or args.adopt or args.project or args.repo != ['codefusion-repo/project-os-v3']):
            parser.error('--kit-base requiere --workflow implement o review_for_close y --repo codefusion-repo/project-os-v3')
        if args.list:
            choose_sources()
            operations, skills, templates = discover()
            for name in ORDER:
                if name in operations:
                    print(f'{name} — {description(operations[name])}')
            for name in sorted(skills):
                print(f'{name} — {description(skills[name])}')
            return 0
        if args.prototype and args.workflow:
            parser.error('--prototype no se combina con --workflow')
        if args.adopt and (args.workflow or args.prototype or args.skill or args.locator or args.objective or args.feedback or args.question):
            parser.error('--adopt no se combina con opciones de operación')
        if args.target_version and not args.adopt:
            parser.error('--target-version requiere --adopt')
        if (args.name or args.checkout) and not args.configure:
            parser.error('--name y --checkout requieren --configure')
        if args.configure and (args.adopt or args.workflow or args.skill or args.locator or args.objective or args.feedback or args.question or args.prototype):
            parser.error('--configure no se combina con generación de prompts')
        cli = bool(args.repo or args.workflow or args.skill or args.locator or args.objective or args.feedback or args.question or args.prototype or args.adopt or args.configure)
        if not cli and sys.stdin.isatty() and sys.stdout.isatty():
            if terminal_prompt is None:
                print('Falta prompt_toolkit; repara la instalación antes de usar la interfaz interactiva.', file=sys.stderr)
                return 1
            administration, provider, guard = load_tools(
                'administration_tui', 'provider_setup', 'maintenance_guard', require_managed=True)
            return administration.Administration(sys.modules[__name__], provider, guard=guard).run()
        project, config, remote = select_project(args.project, not cli)
        if args.configure:
            configure_project(project, config, args)
            return 0
        choose_sources(args.kit_base)
        if args.target_version and args.target_version != SOURCE_VERSION:
            parser.error('--target-version debe coincidir con la instalación central')
        operations, skills, templates = discover()
        if any(name not in skills for name in BASE):
            parser.error('Faltan skills base o sus rutas no son seguras.')
        operation = 'implement' if args.prototype else (args.workflow or 'continue')
        if operation in ('review', 'close'):
            parser.error('review y close fueron retiradas; usa review_for_close con una versión que lo contenga.')
        if operation == 'review_for_close' and operation not in operations:
            parser.error('review_for_close no está disponible en la versión aplicable; actualiza la instalación central.')
        selected = list(dict.fromkeys((['rapid-prototype'] if args.prototype else []) + args.skill))
        if operation not in operations or any(name not in skills for name in selected):
            parser.error('Operación o skill desconocida.')
        if args.output_dir:
            folder = safe_path(args.output_dir)
        elif project is not None:
            folder = preference_folder(project, config)
        else:
            folder = None
        configured = (config or {}).get('repositories', [])
        local_only = args.repo == ['-']
        if args.repo and not local_only:
            scope = repo_list(args.repo)
        else:
            scope = []
        repositories = [] if local_only else list(configured or ([remote] if remote else scope))
        if not cli:
            if (ROOT / '.project-os/config.json').exists():
                print('Hay configuración central antigua; no se utiliza automáticamente. Conserva sus archivos hasta migrar preferencias de forma explícita.')
            return interactive(operations, skills, templates, folder, repositories, project, config)
        locator = locator_value(args.locator or '')
        content = adoption_prompt(SOURCE_VERSION,
                                  repositories=repositories, scope=scope, project_name=(config or {}).get('name', '')) if args.adopt else render(
            operation, selected, args.objective or '', locator, operations, skills, templates,
            repositories=repositories, scope=scope, project_name=(config or {}).get('name', ''),
            feedback=args.feedback or '', question=args.question or '', local_only=local_only)
        print('\n--- Vista previa ---\n' + content)
        if folder is None:
            print('Solo vista previa: selecciona explícitamente --output-dir o un proyecto local para guardar.')
            return 0
        if project is not None and not (config or {}).get('_blocked'):
            try:
                print(project_local.preflight(project / '.project-os', prepare=False))
            except project_local.ProjectError:
                config = {'_blocked': True}
                print('La configuración del proyecto no está protegida; solo se admite un destino externo explícito.', file=sys.stderr)
        if project is not None and (config or {}).get('_blocked'):
            if not args.output_dir:
                print('Solo vista previa: la configuración local está bajo seguimiento Git; elige --output-dir externo.')
                return 0
            try:
                folder.relative_to(project)
            except ValueError:
                pass
            else:
                raise InputError('El destino debe estar fuera del proyecto desprotegido.')
        print(project_local.preflight(folder, prepare=False))
        print('Se reemplazarán solo prompts identificados del mismo proyecto después de escribir el nuevo.')
        if project is None and not repositories:
            print('Sin proyecto ni repositorios identificables se conservan los prompts de otras invocaciones.')
        output, failures = save_prompt(folder, content, owner=prompt_owner(project, repositories))
        print(f'Prompt guardado: {output}')
        if failures:
            print('No se pudieron quitar algunos prompts anteriores.', file=sys.stderr)
            return 1
        return 0
    except (InputError, project_local.ProjectError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print('No se pudo leer o escribir de forma segura; revisa los permisos y la plataforma.', file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt, Cancel):
        print('\nCancelado; no se escribió el prompt actual.')
        return 0


if __name__ == '__main__':
    sys.exit(main())

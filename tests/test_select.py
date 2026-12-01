import importlib.util
import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools' / 'select.py'
spec = importlib.util.spec_from_file_location('selector', SCRIPT)
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


def install(root):
    root = Path(root)
    (root / 'tools').mkdir(parents=True)
    shutil.copy2(SCRIPT, root / 'tools/select.py')
    for name in ('project_local.py', 'provider_setup.py', 'enrollment_tui.py'):
        shutil.copy2(ROOT / 'tools' / name, root / 'tools' / name)
    (root / 'project').mkdir()
    shutil.copy2(ROOT / 'PROJECT_OS.md', root / 'PROJECT_OS.md')
    for name in ('workflows', 'skills', 'templates'):
        shutil.copytree(ROOT / name, root / name)
    return root


def run(folder, *args, input_text=None, kit=None):
    script = Path(kit) / 'tools/select.py' if kit else SCRIPT
    project_args = ['--project', str(Path(kit) / 'project')] if kit else []
    return subprocess.run([sys.executable, str(script), *project_args, '--output-dir', str(folder), *args],
                          input=input_text, text=True, capture_output=True, cwd=ROOT)


def outputs(folder):
    return list(Path(folder).glob('project-os-prompt-*.md'))


class CommandLine(unittest.TestCase):
    def test_list_without_writes_and_invalid_options(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / 'out'
            result = run(dest, '--list')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('continue', result.stdout)
            self.assertIn('review_for_close —', result.stdout)
            self.assertNotRegex(result.stdout, r'(?m)^(review|close) —')
            self.assertIn('rapid-prototype', result.stdout)
            self.assertFalse(dest.exists())
            for legacy in ('review', 'close'):
                old = run(dest, '--workflow', legacy)
                self.assertNotEqual(old.returncode, 0)
                self.assertIn('usa review_for_close', old.stderr)
            for args in [('--workflow', '../review'), ('--skill', '../debug'),
                         ('--locator', '../../secret'), ('--locator', 'https://evil.test/a/b/pull/1'),
                         ('--prototype', '--workflow', 'review_for_close'), ('--template', 'review_for_close')]:
                with self.subTest(args=args):
                    self.assertNotEqual(run(dest, *args).returncode, 0)
            self.assertFalse(dest.exists())

    def test_prototype_composes_skills_and_preserves_context(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run(temp, '--prototype', '--skill', 'testing', '--skill', 'security-review',
                         '--skill', 'repo-context', '--skill', 'testing', '--repo', 'org/repo',
                         '--locator', 'https://github.com/org/repo/pull/12',
                         '--objective', 'Validar PR #12', '--feedback', 'Primera\nSegunda',
                         '--question', 'Qué falta')
            self.assertEqual(result.returncode, 0, result.stderr)
            files = outputs(temp)
            self.assertEqual(len(files), 1)
            text = files[0].read_text()
            self.assertIn('**Workflow:** implement', text)
            self.assertIn('**Skills:** repo-context, github-traceability, rapid-prototype, testing, security-review', text)
            self.assertIn('**Referencia:** https://github.com/org/repo/pull/12', text)
            self.assertIn('## Comentario del PM — PM_FEEDBACK_HUMANO\n\nPrimera\nSegunda\n\n##', text)
            self.assertIn('## Pregunta del PM — PM_QUESTION_HUMANO\n\nQué falta\n\n##', text)
            self.assertNotIn('**Advertencia:**', text)
            documents = next(line for line in text.splitlines() if line.startswith('**Documentos:**'))
            for name in ('repo-context', 'github-traceability', 'rapid-prototype', 'testing', 'security-review'):
                self.assertEqual(documents.count('skills/' + name + '/SKILL.md'), 1)

    def test_all_operations_include_base_skills_and_contextual_heading(self):
        with tempfile.TemporaryDirectory() as temp:
            for operation in selector.ORDER:
                with self.subTest(operation=operation):
                    folder = Path(temp) / operation
                    result = run(folder, '--workflow', operation, '--skill', 'github-traceability')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    text = outputs(folder)[0].read_text()
                    self.assertIn('## Entrada principal — ' + selector.LABELS[operation], text)
                    documents = next(line for line in text.splitlines() if line.startswith('**Documentos:**'))
                    for name in selector.BASE:
                        self.assertEqual(documents.count('skills/' + name + '/SKILL.md'), 1)

    def test_inconsistent_reference_is_warned_without_changing_pm_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run(temp, '--repo', 'org/repo', '--workflow', 'review_for_close', '--locator', '#9',
                         '--objective', 'Revisar PR #7', '--feedback', 'Nota exacta', '--question', 'Consulta exacta')
            self.assertEqual(result.returncode, 0, result.stderr)
            text = outputs(temp)[0].read_text()
            self.assertIn('**Advertencia:** Posible inconsistencia', text)
            self.assertIn('## Comentario del PM — PM_FEEDBACK_HUMANO\n\nNota exacta\n\n##', text)
            self.assertIn('## Pregunta del PM — PM_QUESTION_HUMANO\n\nConsulta exacta\n\n##', text)
            self.assertFalse(selector.reference_warning('org/repo', 'https://github.com/org/repo/issues/7', 'PR #9'))

    def test_rejects_sensitive_values_without_echo_or_replacement(self):
        token = 'ghp_' + 'A' * 36
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(run(temp, '--workflow', 'continue').returncode, 0)
            previous = outputs(temp)[0]
            before = previous.read_bytes()
            for option in ('--objective', '--feedback', '--question', '--repo', '--locator', '--workflow', '--skill'):
                with self.subTest(option=option):
                    result = run(temp, '--workflow', 'review_for_close', option, token)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn(token, result.stdout + result.stderr)
                    self.assertEqual(previous.read_bytes(), before)
            result = run(temp, '--invalid=' + token)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(token, result.stdout + result.stderr)

    def test_sensitive_source_is_not_copied_into_prompt(self):
        with patch.object(selector, 'SOURCE_VERSION', None), patch.object(selector, 'SOURCE_LOCAL_AVAILABLE', False):
            operations, skills, templates = selector.discover()
        token = 'ghp_' + 'C' * 36
        with patch.object(selector, 'SOURCE_VERSION', 'a' * 40), patch.object(selector, 'SOURCE_LOCAL_AVAILABLE', True), patch.object(selector, 'source', side_effect=lambda path: token if path == operations['review_for_close'] else '# Documento'):
            text = selector.render('review_for_close', [], '', '', operations, skills, templates)
        self.assertNotIn(token, text)

    def test_path_traversal_and_directory_symlinks_rejected(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp)
            link = root / 'link'
            link.symlink_to(outside, target_is_directory=True)
            for path in (root / '..' / 'escape', link, link / 'nested'):
                with self.subTest(path=path):
                    self.assertNotEqual(run(path, '--prototype').returncode, 0)
                    self.assertEqual(list(Path(outside).iterdir()), [])


class Persistence(unittest.TestCase):
    def test_replaces_only_own_files_after_success(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest, other = root / 'out', root / 'other'
            dest.mkdir()
            other.mkdir()
            manual = dest / 'manual.md'
            manual.write_text('manual')
            mimic = dest / ('project-os-prompt-' + 'a' * 32 + '.md')
            mimic.write_text('sin marcador')
            external = other / ('project-os-prompt-' + 'b' * 32 + '.md')
            external.write_text(selector.MARKER + '\nexterno')
            link = dest / ('project-os-prompt-' + 'c' * 32 + '.md')
            link.symlink_to(external)
            first = run(dest, '--prototype', kit=kit)
            self.assertEqual(first.returncode, 0, first.stderr)
            previous = next(p for p in outputs(dest) if p not in (mimic, link))
            result = run(dest, '--workflow', 'continue', kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(previous.exists())
            self.assertEqual(manual.read_text(), 'manual')
            self.assertEqual(mimic.read_text(), 'sin marcador')
            self.assertTrue(link.is_symlink())
            self.assertEqual(external.read_text(), selector.MARKER + '\nexterno')

    def test_failed_publish_preserves_previous_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old, _ = selector.save_prompt(root, selector.MARKER + '\noriginal\n')
            for fail in ('fsync', 'link'):
                with self.subTest(fail=fail), patch.object(selector.os, fail, side_effect=OSError('fallo')):
                    with self.assertRaises(OSError):
                        selector.save_prompt(root, selector.MARKER + '\nnew\n')
                    self.assertEqual(old.read_text(), selector.MARKER + '\noriginal\n')
                    self.assertEqual(list(root.iterdir()), [old])

    def test_configuration_is_atomic_and_contains_only_preferences(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(selector, 'ROOT', root):
                selector.project_local.save_config(root, {'version': 2, 'repositories': ['org/repo'], 'prompt_dir': 'out'})
                path = root / '.project-os/config.json'
                before = path.read_bytes()
                self.assertEqual(json.loads(before), {'version': 2, 'repositories': ['org/repo'], 'prompt_dir': 'out'})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                with patch.object(selector.project_local.os, 'fsync', side_effect=OSError('fallo')):
                    with self.assertRaises(OSError):
                        selector.project_local.save_config(root, {'version': 2, 'repositories': ['other/repo']})
                self.assertEqual(path.read_bytes(), before)

    def test_source_symlinks_outside_kit_are_not_discovered(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp)
            (root / 'workflows').mkdir()
            (root / 'skills').mkdir()
            (root / 'templates').mkdir()
            file = Path(outside) / 'x.md'
            file.write_text('# External')
            (root / 'workflows' / 'escape.md').symlink_to(file)
            with patch.object(selector, 'ROOT', root), patch.object(selector, 'SOURCE_VERSION', None), \
                    patch.object(selector, 'SOURCE_LOCAL_AVAILABLE', False):
                operations, _, _ = selector.discover()
                self.assertNotIn('escape', operations)


class Wizard(unittest.TestCase):
    def test_freeform_intent_uses_continue_without_losing_question(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            entries = ['Qué falta para terminar el proyecto', 'org/repo', '', '', '', '', '', 'g', 's']
            result = run(dest, input_text=chr(10).join(entries) + chr(10), kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = outputs(dest)[0].read_text()
            self.assertIn('**Workflow:** continue', text)
            self.assertIn('Qué falta para terminar el proyecto', text)

    def test_search_filters_and_selects_a_matching_operation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            entries = ['revisar', '1', 'org/repo', '', '', '', '', '', 'g', 's']
            result = run(dest, input_text=chr(10).join(entries) + chr(10), kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('**Workflow:** review_for_close', outputs(dest)[0].read_text())

    def test_operation_first_relevant_skills_and_optional_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            result = run(dest, input_text='review_for_close\norg/repo\ncode-review,testing\nReporte PR #1\n#1\nNota\nPregunta\ng\ns\n', kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertLess(result.stdout.index('1/3'), result.stdout.index('Repositorios owner/repo'))
            menu = result.stdout.split('Skills sugeridas:', 1)[1].split('Skills [Enter', 1)[0]
            self.assertIn('code-review', menu)
            self.assertNotIn('implement-change', menu)
            text = outputs(dest)[0].read_text()
            self.assertIn('**Referencia:** #1', text)
            self.assertIn('Reporte PR #1', text)
            self.assertIn('Nota', text)
            self.assertIn('Pregunta', text)

    def test_edit_preserves_fields_and_reasks_workflow_and_skills_not_repo(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            data = ('review_for_close\norg/repo\ncode-review\nReporte\n#1\nComentario\nPregunta\n'
                    'e\nimplement\ndebug,testing\n\n\n\n\ng\ns\n')
            result = run(dest, input_text=data, kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.count('Repositorios owner/repo'), 1)
            self.assertEqual(result.stdout.count('1/3 — Buscar'), 2)
            text = outputs(dest)[0].read_text()
            self.assertIn('**Workflow:** implement', text)
            self.assertIn('debug, testing', text)
            self.assertIn('Reporte', text)
            self.assertIn('**Referencia:** #1', text)
            self.assertIn('Comentario', text)
            self.assertIn('Pregunta', text)

    def test_same_clears_pm_fields_and_reuses_repo(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            data = ('review_for_close\norg/repo\n\nPrimero\n#1\nComentario anterior\nPregunta anterior\ng\n'
                    'm\n\nSegundo\n#2\n\n\ng\ns\n')
            result = run(dest, input_text=data, kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.count('Repositorios owner/repo'), 1)
            text = outputs(dest)[0].read_text()
            self.assertIn('Segundo', text)
            self.assertIn('**Referencia:** #2', text)
            self.assertNotIn('Comentario anterior', text)
            self.assertNotIn('Pregunta anterior', text)

    def test_cancel_does_not_write_or_remove(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            self.assertEqual(run(dest, '--prototype').returncode, 0)
            old = outputs(dest)[0]
            result = run(dest, input_text='review_for_close\norg/repo\n\nReporte\n\n\n\nc\n', kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(outputs(dest), [old])

    def test_session_can_change_repo_and_output_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'other'
            data = '/alcance\norg/other\n/carpeta\n' + str(dest) + '\ncontinue\norg/base\n\n\n\n\n\ng\ns\n'
            result = run(root / 'unused', input_text=data, kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('org/other', outputs(dest)[0].read_text())
            prefs = json.loads((kit / 'project/.project-os/config.json').read_text())
            self.assertEqual(prefs['repositories'], ['org/base'])
            self.assertEqual(prefs['prompt_dir'], str(dest))

    def test_saved_preferences_are_reused_without_pm_values(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            first = run(dest, input_text='review_for_close\norg/repo\n\nReporte\n#1\nNota privada\nPregunta\ng\ns\n', kit=kit)
            self.assertEqual(first.returncode, 0, first.stderr)
            second = subprocess.run([sys.executable, str(kit / 'tools/select.py')],
                                    input='continue\n\n\n\n\n\ng\ns\n', text=True,
                                    capture_output=True, cwd=kit / 'project')
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn(f'Repositorios: org/repo | Carpeta: {dest}', second.stdout)
            self.assertNotIn('Repositorios owner/repo', second.stdout)
            text = outputs(dest)[0].read_text()
            self.assertNotIn('Nota privada', text)
            self.assertNotIn('## Pregunta del PM — PM_QUESTION_HUMANO', text)
            self.assertNotIn('Nota privada', (kit / 'project/.project-os/config.json').read_text())

    def test_edit_can_explicitly_clear_one_field(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            data = ('review_for_close\norg/repo\ncode-review\nReporte\n#1\nComentario\nPregunta\n'
                    'e\n\n\n/limpiar\n\n/limpiar\n\ng\ns\n')
            result = run(dest, input_text=data, kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = outputs(dest)[0].read_text()
            self.assertNotIn('Comentario', text.split('## Reglas compartidas')[0])
            self.assertIn('**Referencia:** #1', text)
            self.assertIn('## Pregunta del PM — PM_QUESTION_HUMANO\n\nPregunta\n', text)

    def test_cli_does_not_invoke_github(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bindir = root / 'bin'
            bindir.mkdir()
            marker = root / 'invoked'
            for name in ('gh',):
                path = bindir / name
                path.write_text('#!/bin/sh\n: > "$PROJECT_OS_TEST_SENTINEL"\n')
                path.chmod(0o755)
            result = subprocess.run([sys.executable, str(SCRIPT), '--workflow', 'review_for_close', '--output-dir', str(root / 'out')],
                                    text=True, capture_output=True,
                                    env=dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ.get('PATH', ''), PROJECT_OS_TEST_SENTINEL=str(marker)))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(marker.exists())


@unittest.skipIf(selector.terminal_prompt is None, 'prompt_toolkit no está instalado')
class AdministrationTerminal(unittest.TestCase):
    def test_tui_projects_navigation_has_no_interactive_prompt_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (28, 90))
            process = subprocess.Popen([sys.executable, str(kit / 'tools/select.py'), '--project',
                                       str(kit / 'project'), '--output-dir', str(dest)],
                                       stdin=slave, stdout=slave, stderr=slave, cwd=kit,
                                       env=dict(os.environ, TERM='xterm'))
            os.close(slave)
            pending = bytearray()
            observed = bytearray()
            def until(marker):
                deadline = time.monotonic() + 8
                while marker not in pending:
                    timeout = deadline - time.monotonic()
                    if timeout <= 0 or not select.select([master], [], [], timeout)[0]:
                        self.fail(f'No apareció {marker!r}: {pending[-2048:]!r}')
                    data = os.read(master, 65536)
                    pending.extend(data)
                    observed.extend(data)
                index = pending.index(marker) + len(marker)
                del pending[:index]
            try:
                # Consume the main menu through its last option before entering.
                # "Proyecto" is also present in "Proyectos" on the old screen.
                until(b'Salir')
                os.write(master, b'\x0e\r')
                until(b'A\xc3\xb1adir carpeta o repositorio')
                os.write(master, b'\x03')
                # The unique final option must be rendered again on return.
                until(b'Salir')
                # Focus is preserved on Proyectos; move upward twice to wrap to Salir.
                os.write(master, b'\x10\x10\r')
                deadline = time.monotonic() + 8
                while process.poll() is None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.fail(f'La TUI no salió: {observed[-2048:]!r}')
                    if select.select([master], [], [], min(remaining, 0.1))[0]:
                        try:
                            observed.extend(os.read(master, 65536))
                        except OSError as exc:
                            import errno
                            if exc.errno != errno.EIO:
                                raise
                self.assertEqual(process.returncode, 0)
                for label in (b'Workflows sin checkout', b'Elegir workflow', b'generar prompt'):
                    self.assertNotIn(label, observed)
                self.assertFalse(dest.exists())
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=8)
                os.close(master)

    def test_tui_integrations_enter_dispatches_and_escape_returns(self):
        # Real Terminal, real Enrollment loop and keys. Only external provider
        # boundary is synthetic; no credentials, installations or network.
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy, sys; from types import SimpleNamespace; "
                      "sys.path.insert(0," + repr(str(kit / "tools")) + "); "
                      "import enrollment_tui as tui, provider_setup as p; "
                      "from pathlib import Path; "
                      "s=SimpleNamespace(ROOT=Path(" + repr(str(kit)) + "), project_local=None); "
                      "p.native_detect=lambda config:'Ausente'; "
                      "f=tui.Enrollment(s,p); f.status=lambda:{}; "
                      "f.integrations({}); print('INTEGRATIONS_RETURNED')")
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (28, 90))
            proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave,
                                    stderr=slave, env=dict(os.environ, TERM="xterm", HOME=temp))
            os.close(slave)
            pending = bytearray()
            def wait_for(marker):
                deadline = time.monotonic() + 10
                while marker not in pending:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {pending[-2048:]!r}")
                    pending.extend(os.read(master, 65536))
                del pending[:pending.index(marker) + len(marker)]
            try:
                wait_for(b"Actualizar observaciones")
                os.write(master, b"\r")  # Git and GitHub, no Space
                wait_for(b"Configurar")
                os.write(master, b"\x03")  # cancel submenu
                wait_for(b"Actualizar observaciones")
                os.write(master, b"\x03")
                wait_for(b"INTEGRATIONS_RETURNED")
                self.assertEqual(proc.wait(timeout=8), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                os.close(master)

    def test_tui_browser_resume_and_cancel_do_not_reinstall(self):
        # External status and executor are fixture boundaries; real navigation
        # and confirmation-result screens remain active.
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = (
                "import sys; from pathlib import Path; from types import SimpleNamespace; "
                "sys.path.insert(0," + repr(str(kit / "tools")) + "); "
                "import enrollment_tui as tui, provider_setup as p; "
                "s=SimpleNamespace(ROOT=Path(" + repr(str(kit)) + "), project_local=None); "
                "f=tui.Enrollment(s,p); "
                "state={'prepared':True,'service':{'active':'active','pending_job':False},"
                "'consent':{'browser':False},'local_https':'Verificado'}; "
                "f.status=lambda:state; p.bridge_runtime=lambda root:sys.executable; "
                "p.bridge_action=lambda *args: (print('EXECUTOR_BROWSER',flush=True) or 2); "
                "f.bridge_setup(state); print('RETURNED_WITHOUT_GRANT',state['consent']['browser'])")
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (28, 90))
            proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave,
                                    stderr=slave, env=dict(os.environ, TERM="xterm", HOME=temp))
            os.close(slave)
            pending = bytearray()
            def wait_for(marker):
                deadline = time.monotonic() + 10
                while marker not in pending:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {pending[-2048:]!r}")
                    pending.extend(os.read(master, 65536))
                del pending[:pending.index(marker) + len(marker)]
            try:
                wait_for(b"Completar")
                os.write(master, b"\r")
                wait_for(b"Autoridad de")
                os.write(master, b" \r")
                wait_for(b"EXECUTOR_BROWSER")
                wait_for(b"Cancelado.")
                os.write(master, b"\r")
                wait_for(b"Completar")
                os.write(master, b"\x03")
                wait_for(b"RETURNED_WITHOUT_GRANT False")
                self.assertEqual(proc.wait(timeout=8), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                os.close(master)

    def terminal_flow(self, kit, temp, dimensions, source, steps):
        # Exercise real key bindings and windows. Only external services are fixtures.
        script = ("import sys\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
                  "sys.path.insert(0," + repr(str(kit / "tools")) + ")\n"
                  "import enrollment_tui as tui, provider_setup as p, project_local as local\n"
                  "s=SimpleNamespace(ROOT=Path(" + repr(str(kit)) + "), project_local=local)\n"
                  "f=tui.Enrollment(s,p)\n" + source)
        master, slave = pty.openpty()
        termios.tcsetwinsize(slave, dimensions)
        proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave,
                                stderr=slave, env=dict(os.environ, TERM="xterm", HOME=temp))
        os.close(slave)
        pending = bytearray()
        try:
            for marker, keys in steps:
                marker = marker.encode()
                deadline = time.monotonic() + 10
                while marker not in pending:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {pending[-2048:]!r}")
                    try:
                        pending.extend(os.read(master, 65536))
                    except OSError as exc:
                        self.fail(f"Missing {marker!r}: {exc}; {pending[-2048:]!r}")
                del pending[:pending.index(marker) + len(marker)]
                if keys:
                    os.write(master, keys)
            self.assertEqual(proc.wait(timeout=8), 0)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)
            os.close(master)

    def test_tui_welcome_opens_individual_provider_and_returns(self):
        for dimensions in ((12, 40), (28, 90)):
            with self.subTest(dimensions=dimensions), tempfile.TemporaryDirectory() as temp:
                kit = install(Path(temp) / "kit")
                self.terminal_flow(kit, temp, dimensions,
                    "f.status=lambda:{}\nlocal.discover_projects=lambda *a,**k:[]\n"
                    "p.activate_native_paths=lambda:None\np.native_detect=lambda *a,**k:'Instalado'\n"
                    "p.probe=lambda *a,**k:(0,'fixture')\n"
                    "calls=[]\n"
                    "def provider(name,*a,**k):\n"
                    "    calls.append(name)\n"
                    "    print('PROVIDER_SELECTED',flush=True)\n"
                    "    return False\n"
                    "p.native_setup=provider\n"
                    "assert f.run()==0\nassert calls==['GitHub CLI']\nprint('WELCOME_RETURNED')\n", [
                    ("Seleccionar herramientas", b"\r"),
                    ("Git y GitHub", b"\r"),
                    ("Editar configuraci", b"\r"),
                    ("Conservar sesi", b"\r"),
                    ("PROVIDER_SELECTED", b""),
                    ("Editar configuraci", b"\x1b"),
                    ("Git y GitHub", b"\x1b"),
                    ("Configurar Local Bridge", b"\x1b"),
                    ("WELCOME_RETURNED", b""),
                ])

    def test_tui_native_verify_disconnect_and_return(self):
        for dimensions in ((12, 40), (28, 90)):
            with self.subTest(dimensions=dimensions), tempfile.TemporaryDirectory() as temp:
                kit = install(Path(temp) / "kit")
                self.terminal_flow(kit, temp, dimensions,
                    "f.status=lambda:{}\n"
                    "f.integration_states=lambda *a,**k:{'Vercel':'Sesión verificada'}\n"
                    "calls=[]\n"
                    "def verify(*a,**k):\n    calls.append('verify'); print('VERIFIED_FIXTURE',flush=True); return True\n"
                    "def disconnect(*a,**k):\n    calls.append('disconnect'); print('DISCONNECTED_FIXTURE',flush=True); return True\n"
                    "p.native_verify=verify\np.native_disconnect=disconnect\n"
                    "f.native_provider('Vercel')\nassert calls==['verify','disconnect']\nprint('NATIVE_RETURNED')\n", [
                    ("Editar configuraci", b"\x0e\r"),
                    ("VERIFIED_FIXTURE", b""),
                    ("Verificar conexi", b"\x0e\r"),
                    ("DISCONNECTED_FIXTURE", b""),
                    ("Desconectar", b"\x1b"),
                    ("NATIVE_RETURNED", b""),
                ])

    def test_tui_infisical_cancel_edit_returns_to_provider(self):
        for dimensions in ((12, 40), (28, 90)):
            with self.subTest(dimensions=dimensions), tempfile.TemporaryDirectory() as temp:
                kit = install(Path(temp) / "kit")
                self.terminal_flow(kit, temp, dimensions,
                    "state={'prepared':True,'service':{'active':'inactive','pending_job':False},'infisical':{'reader_configured':True}}\n"
                    "f.status=lambda:state\np.bridge_runtime=lambda *a:sys.executable\n"
                    "p.native_detect=lambda *a,**k:'Ausente'\n"
                    "calls=[]\ndef action(*args):\n"
                    "    calls.append(args[-1]); print('CONFIRMACION_LOCAL',flush=True)\n"
                    "    return 2 if input()!='si' else 0\n"
                    "p.bridge_action=action\n"
                    "f.bridge_provider('Infisical',state)\nassert calls==['infisical']\nprint('INFISICAL_RETURNED')\n", [
                    ("Editar configuraci", b"\r"),
                    ("CONFIRMACION_LOCAL", b"no\r"),
                    ("Cancelado", b"\r"),
                    ("Editar configuraci", b"\x1b"),
                    ("INFISICAL_RETURNED", b""),
                ])

    def test_tui_discovery_empty_selection_stays_in_discovery(self):
        for dimensions in ((12, 40), (28, 90)):
            with self.subTest(dimensions=dimensions), tempfile.TemporaryDirectory() as temp:
                kit = install(Path(temp) / "kit")
                self.terminal_flow(kit, temp, dimensions,
                    "f.status=lambda:{}\n"
                    "local.discover_checkouts=lambda *a,**k:([Path('/fixture/demo')],False)\n"
                    "f.project_label=lambda *a:'Demo'\n"
                    "f.add_projects()\n"
                    "assert not f.known\nprint('DISCOVERY_RETURNED')\n", [
                    ("Descubrir repositorios Git", b"\x0e\r"),
                    ("Sin repositorios", b"\r"),
                    ("Descubrir repositorios Git", b"\r"),
                    ("Carpeta de trabajo o checkout", b"\r"),
                    ("Descubrir repositorios Git", b"\x0e\r"),
                    ("Seleccionar checkouts", b"\r"),
                    ("Selección vacía", b"\r"),
                    ("Descubrir repositorios Git", b"\x1b"),
                    ("DISCOVERY_RETURNED", b""),
                ])

    def test_tui_public_update_while_stopped_never_applies(self):
        for dimensions in ((12, 40), (28, 90)):
            with self.subTest(dimensions=dimensions), tempfile.TemporaryDirectory() as temp:
                kit = install(Path(temp) / "kit")
                self.terminal_flow(kit, temp, dimensions,
                    "f.status=lambda:{'prepared':True,'revision':'a'*40,'service':{'active':'inactive','pending_job':False}}\n"
                    "local.canonical_json=lambda *a:{'object':{'sha':'b'*40}}\n"
                    "local.bootstrap_wheel=lambda *a:'c'*64\n"
                    "def forbidden(*a): raise AssertionError('Unexpected authenticated operation')\n"
                    "f.query=f.action=forbidden\n"
                    "assert not f.update()\nprint('UPDATE_RETURNED')\n", [
                    ("Buscar actualizaciones", b"\r"),
                    ("Actualización disponible", b"\x1b[6~\r"),
                    ("La consulta", b"\x1b[6~\r"),
                    ("Buscar actualizaciones", b"\x1b"),
                    ("UPDATE_RETURNED", b""),
                ])

    def test_tui_local_monitor_reads_without_browser_and_reports_denial(self):
        for dimensions in ((12, 40), (28, 90)):
            with self.subTest(dimensions=dimensions), tempfile.TemporaryDirectory() as temp:
                kit = install(Path(temp) / "kit")
                self.terminal_flow(kit, temp, dimensions,
                    "f.status=lambda:{'prepared':True,'consent':{'browser':False}}\n"
                    "calls=[]\n"
                    "def query(*args):\n"
                    "    calls.append(args)\n"
                    "    if args[1:2]==('--job',): return {'state':'SUCCEEDED','events':[]}\n"
                    "    if len(calls)>3: return None\n"
                    "    return {'jobs':[{'id':'a'*32,'state':'SUCCEEDED','elapsed_seconds':2,'project':'demo','resource':'workspace','operation':'test'}]}\n"
                    "f.query=query\n"
                    "f.monitor()\n"
                    "assert len(calls)==4\nprint('MONITOR_RETURNED')\n", [
                    ("SUCCEEDED", b"\r"),
                    ("Evidencia de Job", b"\r"),
                    ("SUCCEEDED", b"\x0e\r"),
                    ("No se pudo leer", b"\x1b[6~\r"),
                    ("MONITOR_RETURNED", b""),
                ])

    def test_tui_browser_consent_once_and_remote_not_confirmed(self):
        for dimensions in ((12, 40), (28, 90)):
            with self.subTest(dimensions=dimensions), tempfile.TemporaryDirectory() as temp:
                kit = install(Path(temp) / "kit")
                self.terminal_flow(kit, temp, dimensions,
                    "state={'prepared':True,'service':{'active':'active','pending_job':False},'local_https':'Verificado','consent':{'browser':False}}\n"
                    "f.status=lambda:state\np.bridge_runtime=lambda *a:sys.executable\n"
                    "calls=[]\ndef consent(*args):\n"
                    "    calls.append(args[2:])\n"
                    "    if input('CONFIRMACION LOCAL: ')!='si': return 2\n"
                    "    state['consent'].update(dict.fromkeys(('admin','browser','diagnostics','github','maintenance'),True))\n"
                    "    return 0\n"
                    "p.bridge_action=consent\n"
                    "assert f.complete_browser(initial=True)\n"
                    "assert calls==[('installation-set','--selected','admin','browser','diagnostics','github','maintenance','--expected')]\nprint('BROWSER_RETURNED')\n", [
                    ("Autoridad de", b"\r"),
                    ("CONFIRMACION LOCAL:", b"si\r"),
                    ("Operación confirmada", b"\r"),
                    ("Acceso Browser autorizado", b"\x1b[6~\r"),
                    ("BROWSER_RETURNED", b""),
                ])

    def test_tui_narrow_terminal_scrolls_to_selected_description(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy; T=runpy.run_path(" + repr(str(kit / "tools/enrollment_tui.py")) +
                      ")['Terminal']; print('RESULT:', T().menu('Menu', "
                      "[(i, 'Option '+str(i)+' — Description '+str(i)) for i in range(9)]))")
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (12, 40))
            proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave,
                                    stderr=slave, env=dict(os.environ, TERM="xterm"))
            os.close(slave)
            data = bytearray()
            def wait_for(marker):
                deadline = time.monotonic() + 8
                while marker not in data:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {data[-1024:]!r}")
                    try:
                        data.extend(os.read(master, 65536))
                    except OSError as exc:
                        self.fail(str(exc))
            try:
                wait_for(b"Description 0")
                os.write(master, b"\x10")
                wait_for(b"Description 8")
                os.write(master, b"\r")
                wait_for(b"RESULT: 8")
                self.assertEqual(proc.wait(timeout=8), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                os.close(master)

    def test_tui_narrow_confirmation_keeps_scope_readable_and_non_actionable(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy; T=runpy.run_path(" + repr(str(kit / "tools/enrollment_tui.py")) +
                      ")['Terminal']; print('RESULT:', T().menu('Confirm', "
                      "[(False, 'Cancel'), (True, 'Apply')], descriptions="
                      "['Scope '+str(i) for i in range(10)], review_scope=True))")
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (12, 40))
            proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave,
                                    stderr=slave, env=dict(os.environ, TERM="xterm"))
            os.close(slave)
            data = bytearray()
            def wait_for(marker):
                deadline = time.monotonic() + 8
                while marker not in data:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {data[-1024:]!r}")
                    data.extend(os.read(master, 65536))
                del data[:data.index(marker) + len(marker)]
            try:
                wait_for(b"Scope 0")
                # Enter on instructions is inert, not navigation or approval.
                os.write(master, b"\r")
                os.write(master, b"\x1b[6~")
                wait_for(b"Cancel")
                os.write(master, b"\x1b[5~\r")
                # Enter must remain inert after returning to instructions.
                os.write(master, b"\x1b[6~\r")
                wait_for(b"RESULT: False")
                self.assertEqual(proc.wait(timeout=8), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                os.close(master)

    def test_noninteractive_cli_preserves_multiline_report(self):
        with tempfile.TemporaryDirectory() as temp:
            report = '# Reporte de ejecución\n\nPrimera línea\ng\ne\nc\nÚltima línea'
            feedback = 'Comentario uno\n\nComentario dos'
            result = run(temp, '--repo', 'org/repo', '--workflow', 'review_for_close',
                         '--skill', 'code-review', '--objective', report,
                         '--feedback', feedback, '--question', 'Pregunta?X', '--locator', '#1')
            self.assertEqual(result.returncode, 0, result.stderr)
            content = outputs(temp)[0].read_text()
            self.assertIn(report, content)
            self.assertIn(feedback, content)
            self.assertIn('Pregunta?X', content)
            self.assertIn('**Referencia:** #1', content)


@unittest.skipIf(selector.terminal_prompt is None, 'prompt_toolkit opcional no está instalado')
class EnhancedCompletion(unittest.TestCase):
    def test_live_completion_filters_and_supports_multiple_skills(self):
        from prompt_toolkit.document import Document
        selector.complete_from(['code-review', 'testing', 'security-review'])
        try:
            completer = selector.LiveCompleter()
            matches = list(completer.get_completions(Document('testing,rev'), None))
            self.assertEqual([item.text for item in matches], ['code-review', 'security-review'])
            self.assertTrue(all(item.start_position == -3 for item in matches))
        finally:
            selector.clear_completion()
        self.assertEqual(selector.COMPLETIONS, ())


if __name__ == '__main__':
    unittest.main()

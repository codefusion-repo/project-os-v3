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
    for name in ('project_local.py', 'provider_setup.py', 'administration_tui.py'):
        shutil.copy2(ROOT / 'tools' / name, root / 'tools' / name)
    relative = Path('local-bridge/src/project_os_bridge/distribution.py')
    (root / relative).parent.mkdir(parents=True)
    shutil.copy2(ROOT / relative, root / relative)
    (root / 'project').mkdir()
    shutil.copy2(ROOT / 'PROJECT_OS.md', root / 'PROJECT_OS.md')
    return root


def run(folder, *args, input_text=None, kit=None):
    script = Path(kit) / 'tools/select.py' if kit else SCRIPT
    project_args = ['--project', str(Path(kit) / 'project')] if kit else []
    return subprocess.run([sys.executable, str(script), *project_args, '--output-dir', str(folder), *args],
                          input=input_text, text=True, capture_output=True, cwd=ROOT)


def outputs(folder):
    return list(Path(folder).glob('project-os-prompt-*.md'))


class CommandLine(unittest.TestCase):
    def test_memory_route_requires_the_reviewed_ui_and_preserves_existing_instances(self):
        with patch.object(selector.project_local, "managed_revision", return_value=None), \
                patch.object(selector, "load_tool") as load:
            self.assertEqual(selector.main(["memory", "read"]), 2)
            load.assert_not_called()
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)), \
                patch.object(selector.project_local, "managed_revision", return_value="a" * 40), \
                patch.object(selector, "load_tool") as load:
            provider = load.return_value
            provider.local_source_command.return_value = ["reviewed"]
            root = Path(directory) / ".project-os-bridge"
            args = ["--root", str(root), "memory", "write", "owner/repo"]
            self.assertEqual(selector.memory_command("write", "owner/repo"), ["reviewed", "--local-only", *args])
            provider.local_source_command.assert_called_once_with(
                ROOT, "a" * 40, "project_os_bridge.admin", sys.executable)
            provider.bridge_runtime.assert_not_called()
            root.mkdir()
            with self.assertRaisesRegex(selector.InputError, "Cambió la memoria"):
                selector.memory_command("bind", "Store", expected_local=True)
            provider.bridge_runtime.return_value = None
            self.assertEqual(selector.main(["memory", "read"]), 2)
            provider.bridge_runtime.return_value = Path("/verified/python")
            self.assertEqual(selector.memory_command("write", "owner/repo"),
                             ["/verified/python", "-I", "-B", "-m", "project_os_bridge.admin", *args])
            provider.local_source_command.assert_called_once()

    def test_delivery_commands_execute_only_the_reviewed_client(self):
        for command, module in (("drive", "drive_delivery"), ("resend", "resend")):
            with (patch.object(selector.project_local, "managed_revision", return_value="b" * 40),
                  patch.object(selector, "load_tool") as load, patch.object(subprocess, "call", return_value=1) as run):
                provider = load.return_value
                provider.local_source_command.return_value = ["reviewed"]
                self.assertEqual(selector.main([command, "--help"]), 1)
                provider.local_source_command.assert_called_once_with(
                    ROOT, "b" * 40, "project_os_bridge." + module, sys.executable)
                run.assert_called_once_with(["reviewed", "--help"])

    def test_netlify_explicit_entrypoint_requires_the_managed_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, str(SCRIPT), "netlify", "--verify"],
                                    cwd=directory, env={**os.environ, "HOME": directory},
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("launcher de la instalación gestionada", result.stderr)
            self.assertFalse((Path(directory) / ".config").exists())

    def test_list_without_writes_and_invalid_options(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / 'out'
            result = run(dest, '--list')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('continue', result.stdout)
            self.assertIn('review_for_close —', result.stdout)
            self.assertNotRegex(result.stdout, r'(?m)^(review|close) —')
            self.assertNotIn('rapid-prototype', result.stdout)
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

    def test_prototype_preserves_intent_and_context(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run(temp, '--prototype', '--repo', 'org/repo',
                         '--locator', 'https://github.com/org/repo/pull/12',
                         '--objective', 'Validar PR #12', '--feedback', 'Primera\nSegunda',
                         '--question', 'Qué falta')
            self.assertEqual(result.returncode, 0, result.stderr)
            files = outputs(temp)
            self.assertEqual(len(files), 1)
            text = files[0].read_text()
            self.assertIn('**Workflow:** implement', text)
            self.assertIn('**Modalidad:** prototipo', text)
            self.assertIn('**Referencia:** https://github.com/org/repo/pull/12', text)
            self.assertIn('## Comentario del PM — PM_FEEDBACK_HUMANO\n\nPrimera\nSegunda\n\n##', text)
            self.assertIn('## Pregunta del PM — PM_QUESTION_HUMANO\n\nQué falta\n\n##', text)
            self.assertNotIn('**Advertencia:**', text)
            self.assertNotIn('**Skills:**', text)

    def test_all_operations_use_the_same_central_document(self):
        with tempfile.TemporaryDirectory() as temp:
            for operation in selector.LABELS:
                with self.subTest(operation=operation):
                    folder = Path(temp) / operation
                    result = run(folder, '--workflow', operation)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    text = outputs(folder)[0].read_text()
                    self.assertIn('## Entrada principal — ' + selector.LABELS[operation], text)
                    self.assertIn('`PROJECT_OS.md`', text)
                    self.assertNotRegex(text, r'(workflows|skills|templates)/')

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
        token = 'ghp_' + 'C' * 36
        with patch.object(selector, 'methodology', return_value=token):
            text = selector.render('review_for_close', '', '')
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

    def test_unverified_checkout_cannot_export_methodology(self):
        with tempfile.TemporaryDirectory() as temp:
            root = install(Path(temp) / 'kit')
            document = root / 'PROJECT_OS.md'
            document.unlink()
            document.symlink_to('tools/select.py')
            result = subprocess.run([sys.executable, str(root / 'tools/select.py'), '--methodology'],
                                    capture_output=True, text=True, cwd=root)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')


class Wizard(unittest.TestCase):
    def test_freeform_intent_uses_continue_without_losing_question(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            entries = ['Qué falta para terminar el proyecto', 'org/repo', '', '', '', '', 'g', 's']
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
            entries = ['revisar', '1', 'org/repo', '', '', '', '', 'g', 's']
            result = run(dest, input_text=chr(10).join(entries) + chr(10), kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('**Workflow:** review_for_close', outputs(dest)[0].read_text())

    def test_operation_leads_directly_to_task_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            result = run(dest, input_text='review_for_close\norg/repo\nReporte PR #1\n#1\nNota\nPregunta\ng\ns\n', kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertLess(result.stdout.index('1/3'), result.stdout.index('Repositorios owner/repo'))
            self.assertNotIn('Skills', result.stdout)
            text = outputs(dest)[0].read_text()
            self.assertIn('**Referencia:** #1', text)
            self.assertIn('Reporte PR #1', text)
            self.assertIn('Nota', text)
            self.assertIn('Pregunta', text)

    def test_edit_preserves_fields_and_reasks_operation_not_repo(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            data = ('review_for_close\norg/repo\nReporte\n#1\nComentario\nPregunta\n'
                    'e\nimplement\n\n\n\n\ng\ns\n')
            result = run(dest, input_text=data, kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.count('Repositorios owner/repo'), 1)
            self.assertEqual(result.stdout.count('1/3 — Buscar'), 2)
            text = outputs(dest)[0].read_text()
            self.assertIn('**Workflow:** implement', text)
            self.assertNotIn('**Skills:**', text)
            self.assertIn('Reporte', text)
            self.assertIn('**Referencia:** #1', text)
            self.assertIn('Comentario', text)
            self.assertIn('Pregunta', text)

    def test_same_clears_pm_fields_and_reuses_repo(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'out'
            data = ('review_for_close\norg/repo\nPrimero\n#1\nComentario anterior\nPregunta anterior\ng\n'
                    'm\nSegundo\n#2\n\n\ng\ns\n')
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
            result = run(dest, input_text='review_for_close\norg/repo\nReporte\n\n\n\nc\n', kit=kit)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(outputs(dest), [old])

    def test_session_can_change_repo_and_output_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install(root / 'kit')
            dest = root / 'other'
            data = '/alcance\norg/other\n/carpeta\n' + str(dest) + '\ncontinue\norg/base\n\n\n\n\ng\ns\n'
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
            first = run(dest, input_text='review_for_close\norg/repo\nReporte\n#1\nNota privada\nPregunta\ng\ns\n', kit=kit)
            self.assertEqual(first.returncode, 0, first.stderr)
            second = subprocess.run([sys.executable, str(kit / 'tools/select.py')],
                                    input='continue\n\n\n\n\ng\ns\n', text=True,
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
            data = ('review_for_close\norg/repo\nReporte\n#1\nComentario\nPregunta\n'
                    'e\n\n/limpiar\n\n/limpiar\n\ng\ns\n')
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
    def test_tui_narrow_terminal_scrolls_to_selected_description(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy; T=runpy.run_path(" + repr(str(kit / "tools/administration_tui.py")) +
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
            script = ("import runpy; T=runpy.run_path(" + repr(str(kit / "tools/administration_tui.py")) +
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

    def test_separate_intents_are_navigable_at_two_terminal_sizes(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy; T=runpy.run_path(" + repr(str(kit / "tools/administration_tui.py")) +
                      ")['Terminal']; print('RESULT:', T().menu('Git y GitHub', "
                      "[('configure', 'Configurar'), ('repair', 'Reconectar'), "
                      "('verify', 'Verificar'), ('disconnect', 'Desconectar'), ('back', 'Volver')], "
                      "descriptions=['Estado: sesión pendiente']))")
            for size in ((12, 40), (28, 100)):
                with self.subTest(size=size):
                    master, slave = pty.openpty()
                    termios.tcsetwinsize(slave, size)
                    proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave,
                                            stdout=slave, stderr=slave, env=dict(os.environ, TERM="xterm"))
                    os.close(slave)
                    data = bytearray()
                    def wait_for(marker):
                        deadline = time.monotonic() + 8
                        while marker not in data:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                                self.fail(f"Missing {marker!r}: {data[-1024:]!r}")
                            data.extend(os.read(master, 65536))
                    try:
                        wait_for(b"Configurar")
                        os.write(master, b"\x1b[B")
                        wait_for(b"Reconectar")
                        os.write(master, b"\r")
                        wait_for(b"RESULT: repair")
                        self.assertEqual(proc.wait(timeout=8), 0)
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
                            proc.wait(timeout=8)
                        os.close(master)

    def test_main_menu_renders_mvp_hierarchy_and_semantic_colors(self):
        # Actual prompt_toolkit render through a PTY, not a mock of Terminal.menu.
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy; from unittest.mock import Mock; from pathlib import Path; "
                      "ns=runpy.run_path(" + repr(str(kit / "tools/administration_tui.py")) + "); "
                      "admin=ns['Administration'](Mock(ROOT=Path('.')), Mock()); "
                      "admin.status=Mock(return_value={'prepared':True,'service':{'active':'active'},"
                      "'browser_enabled':True,'browser_connection':'2026-12-05T08:00:00+00:00'}); "
                      "print('RESULT:',admin.run())")
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (30, 120))
            proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave,
                                    stdout=slave, stderr=slave, env=dict(os.environ, LUCHTAR_CONSOLE="1", TERM="xterm-256color",
                                    NO_COLOR="", COLORTERM="truecolor", PROMPT_TOOLKIT_COLOR_DEPTH="DEPTH_24_BIT"))
            os.close(slave)
            data = bytearray()
            def wait_for(marker):
                deadline = time.monotonic() + 8
                while marker not in data:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {data[-2048:]!r}")
                    data.extend(os.read(master, 65536))
            try:
                wait_for("Esc volver".encode())
                for fragment in ("LUCHTAR", "Menú principal", "Local Bridge",
                                 "Conexión Browser comprobada", "última verificación:",
                                 "Gestionar la memoria de los agentes",
                                 "Instalar y conectar proveedores", "Consultar ejecuciones y resultados",
                                 "Cerrar la interfaz. Revisa antes los Jobs activos"):
                    self.assertIn(fragment.encode(), data)
                # Truecolor SGR values from the historical palette. Assert that
                # the title, active action, and successful observation are rendered.
                for color in (b"38;2;135;173;240", b"38;2;166;200;255", b"38;2;134;201;154"):
                    self.assertIn(color, data)
                os.write(master, b"\x1b")
                wait_for(b"RESULT: 0")
                self.assertEqual(proc.wait(timeout=8), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                os.close(master)

    def test_project_multiselect_action_rows_are_not_checkboxes(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy; T=runpy.run_path(" + repr(str(kit / "tools/administration_tui.py")) +
                      ")['Terminal']; print('RESULT:', T().menu('Repositorios del proyecto', "
                      "[('a','Repo A'),('b','Repo B'),('save','Guardar proyecto'),"
                      "('manual','Ingresar ruta de repositorio'),('back','Volver')], "
                      "multiple=True,actions=('save','manual','back')))")
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (24, 100))
            proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave,
                                    stdout=slave, stderr=slave, env=dict(os.environ, TERM="xterm"))
            os.close(slave)
            data = bytearray()
            def wait_for(marker):
                deadline = time.monotonic() + 8
                while marker not in data:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {data[-2048:]!r}")
                    data.extend(os.read(master, 65536))
            try:
                wait_for(b"Guardar proyecto")
                self.assertIn(b"[ ] Repo A", data)
                self.assertNotIn(b"[ ] Guardar proyecto", data)
                os.write(master, b" \x0e \x0e\r")
                wait_for(b"RESULT: ('save', ['a', 'b'])")
                self.assertEqual(proc.wait(timeout=8), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                os.close(master)

    def test_menu_clears_visible_buffer_after_return_without_erasing_scrollback(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = install(Path(temp) / "kit")
            script = ("import runpy; T=runpy.run_path(" + repr(str(kit / "tools/administration_tui.py")) +
                      ")['Terminal']; print('PREVIOUS'); print('RESULT:', T().menu('Menu', [('back','Volver')]))")
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (24, 100))
            proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave,
                                    stdout=slave, stderr=slave, env=dict(os.environ, TERM="xterm"))
            os.close(slave)
            data = bytearray()
            def wait_for(marker):
                deadline = time.monotonic() + 8
                while marker not in data:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"Missing {marker!r}: {data[-2048:]!r}")
                    data.extend(os.read(master, 65536))
            try:
                wait_for(b"Volver")
                os.write(master, b"\r")
                wait_for(b"RESULT: back")
                self.assertIn(b"\x1b[2J\x1b[H", data)
                self.assertNotIn(b"\x1b[3J", data)
                self.assertLess(data.rindex(b"\x1b[2J\x1b[H"), data.index(b"RESULT: back"))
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
                         '--objective', report,
                         '--feedback', feedback, '--question', 'Pregunta?X', '--locator', '#1')
            self.assertEqual(result.returncode, 0, result.stderr)
            content = outputs(temp)[0].read_text()
            self.assertIn(report, content)
            self.assertIn(feedback, content)
            self.assertIn('Pregunta?X', content)
            self.assertIn('**Referencia:** #1', content)


@unittest.skipIf(selector.terminal_prompt is None, 'prompt_toolkit opcional no está instalado')
class EnhancedCompletion(unittest.TestCase):
    def test_live_completion_filters_operations(self):
        from prompt_toolkit.document import Document
        selector.complete_from(list(selector.LABELS), selector.LABELS)
        try:
            completer = selector.LiveCompleter()
            matches = list(completer.get_completions(Document('rev'), None))
            self.assertEqual([item.text for item in matches], ['review_for_close'])
            self.assertEqual(matches[0].start_position, -3)
        finally:
            selector.clear_completion()
        self.assertEqual(selector.COMPLETIONS, ())


if __name__ == '__main__':
    unittest.main()

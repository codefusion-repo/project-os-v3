import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from test_review_fixes import fixture
from test_select import outputs, selector


class PromptContent(unittest.TestCase):
    def test_missing_central_document_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            kit, project, _, _ = fixture(base)
            subprocess.run(['git', '-C', str(kit), 'rm', '-q', 'PROJECT_OS.md'], check=True)
            subprocess.run(['git', '-C', str(kit), '-c', 'user.name=Test', '-c',
                            'user.email=test@example.invalid', 'commit', '-qm', 'legacy fixture'], check=True)
            sha = subprocess.check_output(['git', '-C', str(kit), 'rev-parse', 'HEAD'], text=True).strip()
            for ref in (selector.project_local.INSTALL_REF, selector.project_local.INTEGRATED_REF):
                subprocess.run(['git', '-C', str(kit), 'update-ref', ref, sha], check=True)
            (kit / 'PROJECT_OS.md').write_text('This working file must not be used.\n')
            (project / 'PROJECT_OS.md').write_text('This project file must not be used.\n')
            result = subprocess.run([sys.executable, str(kit / 'tools/select.py'), '--project', str(project),
                                     '--workflow', 'review_for_close', '--output-dir', str(base / 'out')],
                                    text=True, capture_output=True, env={**os.environ, 'HOME': temp})
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('must not be used', result.stdout + result.stderr)
            self.assertFalse((base / 'out').exists())

    def test_cli_keeps_request_and_version_without_copying_the_kit(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            kit, project, _, central = fixture(base)
            folder = base / 'out'
            args = [sys.executable, str(kit / 'tools/select.py'), '--project', str(project),
                     '--workflow', 'review_for_close',
                    '--locator', 'https://github.com/org/main/pull/42',
                    '--objective', 'Reporte uno\n\nReporte dos',
                    '--feedback', 'Comentario uno\n\nComentario dos', '--question', 'Pregunta uno\nPregunta dos',
                    '--output-dir', str(folder)]
            result = subprocess.run(args, text=True, capture_output=True, env={**os.environ, 'HOME': temp})
            self.assertEqual(result.returncode, 0, result.stderr)
            text = outputs(folder)[0].read_text()
            self.assertIn('**Versión de Project OS:** ' + central, text)
            self.assertIn('**Workflow:** review_for_close', text)
            self.assertNotIn('**Skills:**', text)
            self.assertIn('**Referencia:** https://github.com/org/main/pull/42', text)
            self.assertIn('Reporte uno\n\nReporte dos', text)
            self.assertIn('## Comentario del PM — PM_FEEDBACK_HUMANO\n\nComentario uno\n\nComentario dos\n\n##', text)
            self.assertIn('## Pregunta del PM — PM_QUESTION_HUMANO\n\nPregunta uno\nPregunta dos\n\n##', text)
            self.assertNotIn('# Skill: repo-context', text)
            self.assertNotIn('## Trazabilidad GitHub obligatoria', text)
            self.assertNotIn('# Comentario de ejecución', text)
            self.assertIn('`PROJECT_OS.md`', text)
            self.assertNotRegex(text, r'(workflows|skills|templates)/')
            self.assertNotIn('docs/PRODUCT.md', text)
            self.assertNotIn('Documentos locales distintos de la referencia:** PROJECT_OS.md', text)
            self.assertNotIn('Cambio local para prueba.', text)

    def test_continue_preserves_explicit_scope_and_exclusions(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            kit, project, _, _ = fixture(base)
            folder = base / 'out'
            request = 'Retoma outcome autorizado en PR #42. Sin deploy ni cambios de permisos.'
            feedback = 'Política vigente registrada en issue #41: GO closeout; NO GO review.'
            result = subprocess.run([sys.executable, str(kit / 'tools/select.py'),
                                     '--project', str(project), '--workflow', 'continue',
                                     '--locator', '#42', '--objective', request,
                                     '--feedback', feedback, '--output-dir', str(folder)],
                                    text=True, capture_output=True, env={**os.environ, 'HOME': temp})
            self.assertEqual(result.returncode, 0, result.stderr)
            text = outputs(folder)[0].read_text()
            self.assertIn(request, text)
            self.assertIn(feedback, text)
            self.assertNotIn('este mensaje no la concede', text)
            self.assertNotIn('solicita una nueva autorización', text)

    def test_wizard_has_no_format_switch_and_preserves_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            kit, project, _, central = fixture(Path(temp))
            dest = Path(temp) / 'out'
            entries = ['review_for_close', 'Solicitud', '#42', 'Nota', 'Pregunta', 'g', 's']
            result = subprocess.run([sys.executable, str(kit / 'tools/select.py'), '--project', str(project),
                                     '--output-dir', str(dest)], input='\n'.join(entries) + '\n',
                                    text=True, capture_output=True, env={**os.environ, 'HOME': temp})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('/autocontenido', result.stdout)
            self.assertNotIn('/compacto', result.stdout)
            self.assertNotIn('[F]ormato', result.stdout)
            text = outputs(dest)[0].read_text()
            self.assertIn('**Versión de Project OS:** ' + central, text)
            self.assertIn('Solicitud', text)
            self.assertIn('Nota', text)
            self.assertIn('Pregunta', text)
            self.assertNotIn('# Skill: repo-context', text)
            help_result = subprocess.run([sys.executable, str(kit / 'tools/select.py'), '--help'], text=True, capture_output=True)
            self.assertNotIn('--self-contained', help_result.stdout)
            unsupported = subprocess.run([sys.executable, str(kit / 'tools/select.py'), '--self-contained'], text=True, capture_output=True)
            self.assertNotEqual(unsupported.returncode, 0)

    def test_prompt_works_offline_and_rejects_sensitive_input(self):
        with tempfile.TemporaryDirectory() as temp:
            kit, project, _, _ = fixture(Path(temp))
            with (patch.object(selector, 'ROOT', kit), patch.object(Path, 'home', return_value=Path(temp)),
                  patch.object(urllib.request, 'build_opener', side_effect=AssertionError('unexpected network'))):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(selector.main(['--project', str(project), '--workflow', 'review_for_close']), 0)
                    token = 'ghp_' + 'K' * 36
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        self.assertNotEqual(selector.main(['--project', str(project), '--workflow', 'review_for_close', '--feedback', token]), 0)
                    self.assertNotIn(token, err.getvalue())


if __name__ == '__main__':
    unittest.main()

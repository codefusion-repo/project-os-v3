"""Objective repository and distribution document checks, not agent behavior."""
import re
import unittest
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = {'continue', 'create', 'implement', 'review_for_close', 'release'}
SKILLS = {'repo-context', 'rapid-prototype', 'implement-change', 'debug', 'testing',
          'security-review', 'code-review', 'github-traceability', 'documentation'}
TEMPLATES = {'task', 'issue', 'pull-request', 'review', 'execution', 'decision',
             'prototype', 'handoff', 'release', 'dogfood', 'merge', 'close', 'comment', 'review-comment'}


class Structure(unittest.TestCase):
    def test_required_files(self):
        for path in ['AGENTS.md', 'PROJECT_OS.md', 'README.md', 'docs/PRODUCT.md', 'adapters/terminal-agent.md', 'adapters/browser-chat.md',
                     'tools/select.py', 'tests/test_select.py', 'tests/test_structure.py',
                     '.github/workflows/selector-ci.yml']:
            self.assertTrue((ROOT / path).is_file(), path)
        self.assertLessEqual({'PRODUCT.md', 'luchtar.svg'}, {p.name for p in (ROOT / 'docs').iterdir()})
        self.assertLessEqual(WORKFLOWS, {p.stem for p in (ROOT / 'workflows').glob('*.md')})
        self.assertLessEqual(SKILLS, {p.parent.name for p in (ROOT / 'skills').glob('*/SKILL.md')})
        self.assertLessEqual(TEMPLATES, {p.stem for p in (ROOT / 'templates').glob('*.md')})

    def test_open_source_distribution_documents(self):
        for name in ("LICENSE", "NOTICE", "TRADEMARKS.md", "CONTRIBUTING.md",
                     "CODE_OF_CONDUCT.md", "SECURITY.md", "SUPPORT.md",
                     "GOVERNANCE.md", "THIRD_PARTY_NOTICES.md"):
            self.assertTrue((ROOT / name).is_file(), name)
            self.assertIn(f"]({name})", (ROOT / "README.md").read_text(), name)
        for name in ("LICENSE", "NOTICE"):
            self.assertEqual((ROOT / name).read_bytes(),
                             (ROOT / "local-bridge" / name).read_bytes())
        self.assertIn('license = "Apache-2.0"',
                      (ROOT / "local-bridge/pyproject.toml").read_text())
        for name in ("bug.yml", "feature.yml", "config.yml"):
            self.assertTrue((ROOT / ".github/ISSUE_TEMPLATE" / name).is_file())
        self.assertTrue((ROOT / ".github/PULL_REQUEST_TEMPLATE.md").is_file())

    def test_cold_start_has_direct_operational_path(self):
        bootstrap = (ROOT / 'AGENTS.md').read_text()
        shared = (ROOT / 'PROJECT_OS.md').read_text()
        self.assertIn('[PROJECT_OS.md](https://github.com/codefusion-repo/project-os-v3/blob/main/PROJECT_OS.md)', bootstrap)
        self.assertIn('workflows/continue.md', bootstrap)
        for name in WORKFLOWS:
            self.assertIn(f'workflows/{name}.md', shared)
        for name in SKILLS:
            self.assertIn(f'skills/{name}/SKILL.md', shared)
        self.assertIn('adapters/browser-chat.md', shared)
        self.assertIn('adapters/terminal-agent.md', shared)
        for name in TEMPLATES:
            self.assertIn(f"templates/{name}.md", shared)

    def test_terminal_entrypoint_copies_adapter_and_preserves_project_notes(self):
        terminal = (ROOT / 'adapters/terminal-agent.md').read_text()
        bootstrap = (ROOT / 'AGENTS.md').read_text()
        self.assertTrue(bootstrap.startswith(terminal.rstrip('\n') + '\n\n## Notas técnicas del proyecto\n'))

    def test_browser_adapter_fits_paste_limit(self):
        adapter = (ROOT / 'adapters/browser-chat.md').read_text(encoding='utf-8')
        self.assertLessEqual(len(adapter), 8000,
                             f'Complete adapter: {len(adapter)} Unicode code points')

    def test_relative_markdown_links(self):
        for path in ROOT.rglob('*.md'):
            if '.git' in path.parts or '.project-os' in path.parts:
                continue
            content = re.sub(r'```.*?```', '', path.read_text(), flags=re.S)
            for target in re.findall(r'\[[^\]]+\]\(([^\s)]+)(?:\s+[^)]*)?\)', content):
                parsed = urlsplit(target)
                if parsed.scheme:
                    continue
                resolved = (path.parent / unquote(parsed.path)).resolve() if parsed.path else path.resolve()
                with self.subTest(file=str(path.relative_to(ROOT)), target=target):
                    self.assertTrue(resolved.is_relative_to(ROOT), target)
                    self.assertTrue(resolved.exists(), target)
                    if parsed.fragment and resolved.suffix == '.md':
                        headings = re.sub(r'```.*?```', '', resolved.read_text(), flags=re.S)
                        # ATX headings used by this kit; preserve Unicode letters and hyphens.
                        anchors = set()
                        for heading in re.findall(r'^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$', headings, re.M):
                            heading = unicodedata.normalize('NFC', heading.lower())
                            slug = re.sub(r'[^\w\s-]', '', heading).replace(' ', '-')
                            candidate = slug
                            index = 1
                            while candidate in anchors:
                                candidate = f'{slug}-{index}'
                                index += 1
                            anchors.add(candidate)
                        self.assertIn(unquote(parsed.fragment), anchors, target)


if __name__ == '__main__':
    unittest.main()

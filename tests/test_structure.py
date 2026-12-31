"""Objective repository and distribution document checks, not agent behavior."""
import ast
import re
import unittest
import unicodedata
from pathlib import Path
from runpy import run_path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


class Structure(unittest.TestCase):
    def test_required_files(self):
        for path in ['AGENTS.md', 'PROJECT_OS.md', 'README.md', 'docs/PRODUCT.md', 'adapters/terminal-agent.md', 'adapters/browser-chat.md',
                     'tools/select.py', 'tests/test_select.py', 'tests/test_structure.py',
                     '.github/workflows/selector-ci.yml']:
            self.assertTrue((ROOT / path).is_file(), path)
        self.assertLessEqual({'PRODUCT.md', 'luchtar.svg'}, {p.name for p in (ROOT / 'docs').iterdir()})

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

    def test_functional_matrix_classifies_every_mcp_tool_and_cli_family(self):
        from test_select import selector

        product = (ROOT / "docs/PRODUCT.md").read_text()
        matrix, jobs = product.split("### Matriz de paridad funcional\n", 1)[1].split("### Jobs de terminal\n", 1)
        rows = [line.split("|")[1:-1] for line in matrix.splitlines() if line.startswith("| ")][1:]
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(len(row), 6)
            for column in row[1:5]:
                self.assertIn(column.strip(), {"Real", "Sim", "Ruta", "Parcial", "Falta", "—"})
        package = ROOT / "local-bridge/src/project_os_bridge"
        tree = ast.parse((package / "authenticated.py").read_text())
        tools = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and any(isinstance(d, ast.Call) and ast.unparse(d.func) == "mcp.tool" for d in node.decorator_list)}
        self.assertTrue(tools)
        for tool in tools:
            self.assertTrue(any(f"`{tool}`" in row[-1] for row in rows), tool)
        for command in (*selector.ADMIN_COMMANDS, *selector.NATIVE_COMMANDS):
            self.assertTrue(any(f"`{command}`" in row[0] for row in rows), command)
        agents = selector.load_tool("terminal_agents")
        for name in (*selector.LABELS, *agents.CHECKS, *agents.OPERATIONS):
            self.assertIn(f"`{name}`", matrix)
        for name in selector.load_tool("provider_setup").INTEGRATIONS:
            self.assertIn(f"`{name}`", matrix)

        # Inspect the actual menu and diagnostic sections without starting a TUI or a service.
        ui = ast.parse((ROOT / "tools/administration_tui.py").read_text())
        menu = next(call.args[1] for call in ast.walk(ui) if isinstance(call, ast.Call)
                    and len(call.args) > 1 and isinstance(call.args[0], ast.Constant)
                    and call.args[0].value == "Menú principal")
        for key, _ in ast.literal_eval(menu):
            self.assertIn(f"`{key}`", matrix)
        diagnostics = ast.parse((package / "diagnostics.py").read_text())
        sections = next(node.value.slice for node in diagnostics.body if isinstance(node, ast.Assign)
                        and ast.unparse(node.targets[0]) == "Section")
        for section in ast.literal_eval(sections):
            self.assertIn(f"`{section}`", matrix)
        # Exercise the actual parser using only UI dependencies.
        import argparse
        import sys
        from unittest.mock import patch
        with patch.object(sys, "path", [str(package.parent), *sys.path]):
            from project_os_bridge import job_cli
            parser = argparse.ArgumentParser()
            actions = job_cli.add_commands(parser.add_subparsers()).choices
        names = re.findall(r"^\| `([a-z]+(?:-[a-z]+)*)` \|", jobs.split("\n### ", 1)[0], re.M)
        self.assertEqual(set(names), set(actions))

    def test_methodology_is_self_contained(self):
        shared = (ROOT / 'PROJECT_OS.md').read_text()
        self.assertNotRegex(shared, r'\]\([^)]*\.md\b')
        self.assertIn('operational_diagnostics(section="integrations")', shared)
        self.assertIn('luchtar skills', shared)
        for name in ('browser-chat', 'terminal-agent'):
            entry = (ROOT / 'adapters' / (name + '.md')).read_text()
            self.assertIn('PROJECT_OS.md', entry)
            self.assertIn('methodology_context()', entry)
            self.assertNotRegex(entry, r'(workflows|skills|templates)/')
            self.assertNotIn('luchtar skills', entry)
            self.assertNotIn('operational_diagnostics(section="integrations")', entry)

    def test_terminal_entrypoint_copies_adapter_and_preserves_project_notes(self):
        terminal = (ROOT / 'adapters/terminal-agent.md').read_text()
        bootstrap = (ROOT / 'AGENTS.md').read_text()
        self.assertTrue(bootstrap.startswith(terminal.rstrip('\n') + '\n\n## Notas técnicas del proyecto\n'))

    def test_browser_adapter_fits_paste_limit(self):
        adapter = (ROOT / 'adapters/browser-chat.md').read_text(encoding='utf-8')
        self.assertLessEqual(len(adapter), 8000,
                             f'Complete adapter: {len(adapter)} Unicode code points')

    def test_browser_memory_block_only_contains_an_empty_reference(self):
        adapter = (ROOT / 'adapters/browser-chat.md').read_text(encoding='utf-8')
        memory = adapter.partition('## Memoria de este proyecto')[2]
        self.assertEqual(memory.strip(), '```json\n{"project_ref": ""}\n```')

    def test_guide_navigation(self):
        guide = (ROOT / "README.md").read_text()
        index = guide.split("## Instalar y actualizar", 1)[0]
        for section in ("instalar-y-actualizar", "configuración-inicial", "primera-tarea",
                        "proyectos-y-memoria", "integraciones-y-herramientas", "guías-oficiales",
                        "job-monitor", "qa-android-asistido", "actualización-y-recuperación",
                        "si-algo-falla"):
            self.assertIn(f"](#{section})", index)
        self.assertEqual(guide.count("https://luchtar.codefusion.cl/luchtar-install.ps1"), 1)
        self.assertNotIn("](docs/PRODUCT.md", guide)
        self.assertNotIn("](local-bridge/README.md", guide)

    def test_first_task_matches_terminal_menus(self):
        guide = (ROOT / "README.md").read_text()
        first = guide.split("## Primera tarea\n", 1)[1].split("\n## ", 1)[0]
        setup = guide.split("## Configuración inicial\n", 1)[1].split("\n## ", 1)[0]
        local, remote = setup.split("### Conectar con ChatGPT")
        self.assertIn("**Abrir Codex**", local)
        self.assertIn("Terminal Agent", local)
        self.assertIn("Codex", first)
        self.assertIn("ChatGPT", first)
        self.assertIn("PROJECT_OS.md", first)
        self.assertIn("### Probar un Job desde ChatGPT", remote)
        self.assertIn("SDKs y herramientas de build", guide)
        self.assertIn("Integraciones → Herramientas de compilación", guide)
        self.assertIn("Ver historial", remote)
        self.assertIn("**stdout**", remote)
        self.assertIn("**Resultado y eventos**", remote)

    def test_shared_context_in_guide(self):
        guide = (ROOT / "README.md").read_text()
        memory = guide.split("## Proyectos y memoria", 1)[1].split("\n## ", 1)[0]
        self.assertIn("sin Local Bridge", memory)
        self.assertIn("Mostrar referencia de Browser Chat", memory)
        self.assertIn("project_ref", memory)
        skills = guide.split("### Guías oficiales", 1)[1].split("\n### ", 1)[0]
        self.assertIn("Integraciones → proveedor → Guías oficiales", skills)
        self.assertIn("Omitir", skills)
        self.assertIn("AWS Agent Toolkit", skills)
        self.assertIn("dependencias obligatorias", skills)
        catalog = run_path(str(ROOT / "tools/official_skills.py"))["GUIDES"]
        counts = {name: len(guides) for name, guides in catalog.items()}
        rows = re.findall(r"^\| ([^|]+) \| (\d+) \|", skills, re.M)
        self.assertEqual({name: int(count) for name, count in rows}, counts)
        self.assertIn(f"{len(counts)} integraciones", skills)
        self.assertIn(f"{sum(counts.values())} guías", skills)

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

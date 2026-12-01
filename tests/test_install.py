import base64
import csv
import hashlib
import io
import os
import pty
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def wheel(directory):
    # Controlled test wheel: validates installer isolation and launcher wiring without network.
    files = {
        'prompt_toolkit/__init__.py': b'def prompt(*a, **k): return input(a[0])\n',
        'prompt_toolkit/completion.py': b'class Completer: pass\nclass Completion: pass\n',
        'prompt_toolkit-3.0.53.dist-info/METADATA': b'Metadata-Version: 2.1\nName: prompt_toolkit\nVersion: 3.0.53\n',
        'prompt_toolkit-3.0.53.dist-info/WHEEL': b'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
    }
    record = io.StringIO(newline='')
    writer = csv.writer(record)
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
        writer.writerow((name, 'sha256=' + digest, len(data)))
    writer.writerow(('prompt_toolkit-3.0.53.dist-info/RECORD', '', ''))
    files['prompt_toolkit-3.0.53.dist-info/RECORD'] = record.getvalue().encode()
    name = directory / 'prompt_toolkit-3.0.53-py3-none-any.whl'
    with zipfile.ZipFile(name, 'w') as archive:
        for path, data in files.items():
            archive.writestr(path, data)


def install_fixture(root):
    kit = root / 'kit'
    kit.mkdir()
    shutil.copy2(ROOT / 'install.sh', kit / 'install.sh')
    shutil.copytree(ROOT / 'tools', kit / 'tools', ignore=shutil.ignore_patterns('__pycache__'))
    (kit / '.gitignore').write_text('.venv/\n.venv-install.*/\n__pycache__/\n')
    git = lambda *args: subprocess.run(['git', '-C', str(kit), *args], check=True, capture_output=True)
    git('init', '-q', '-b', 'main')
    git('add', '.')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'initial')
    subprocess.run(['git', 'clone', '--bare', '-q', str(kit), str(root / 'remote.git')], check=True)
    git('remote', 'add', 'origin', 'https://github.com/codefusion-repo/project-os-v3.git')
    return kit


def transport(root):
    return {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': f'url.{(root / "remote.git").as_uri()}.insteadOf',
            'GIT_CONFIG_VALUE_0': 'https://github.com/codefusion-repo/project-os-v3.git'}


class UbuntuBootstrap(unittest.TestCase):
    def run_bootstrap(self, answers, *, missing=False, args=(), interactive=True,
                      existing=False, fail_update=False):
        # Real installer entry point and TTY; never invoke real sudo/APT.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            bin_dir = root / "fake-bin"
            bin_dir.mkdir()
            log = root / "apt.log"
            if existing:
                (kit / ".venv").mkdir()
            def stub(name, content):
                path = bin_dir / name
                path.write_text("#!/bin/sh\n" + content + "\n")
                path.chmod(0o700)
            stub("id", 'if [ "$1" = -u ]; then echo 1000; else exec /usr/bin/id "$@"; fi')
            stub("grep", 'if [ "${3-}" = /etc/os-release ]; then exit 0; fi; exec /usr/bin/grep "$@"')
            stub("python3", 'if [ "$1" = -I ]; then [ "$MISSING" = no ]; else exit 1; fi')
            stub("sudo", 'printf "%s\\n" "$*" >> "$APT_LOG"; '
                 'if [ "$FAIL_UPDATE" = yes ] && [ "$2" = update ]; then exit 17; fi')
            env = dict(os.environ, HOME=str(root), PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                       APT_LOG=str(log), MISSING="yes" if missing else "no",
                       FAIL_UPDATE="yes" if fail_update else "no")
            command = [str(kit / "install.sh"), *args]
            if interactive:
                master, slave = pty.openpty()
                try:
                    os.write(master, answers.encode())
                    result = subprocess.run(command, stdin=slave, stdout=slave, stderr=subprocess.PIPE,
                                            env=env, timeout=10)
                    os.set_blocking(master, False)
                    output = bytearray()
                    while True:
                        try:
                            data = os.read(master, 65536)
                            if not data:
                                break
                            output.extend(data)
                        except BlockingIOError:
                            break
                    visible = output.decode(errors="replace")
                finally:
                    os.close(slave)
                    os.close(master)
            else:
                result = subprocess.run(command, input=answers.encode(), capture_output=True, env=env, timeout=10)
                visible = result.stdout.decode(errors="replace")
            # Stubbed Python intentionally stops after bootstrap; the existing
            # installer suite exercises actual launcher and venv preparation.
            self.assertNotEqual(result.returncode, 0)
            return log.read_text().splitlines() if log.exists() else [], visible, result.returncode

    def test_optional_upgrade_and_default_no(self):
        calls, visible, _ = self.run_bootstrap("\n")
        self.assertEqual(calls, [])
        self.assertIn("Actualizar los paquetes del sistema", visible)
        calls, _, _ = self.run_bootstrap("s\n")
        self.assertEqual(calls, ["apt-get update", "apt-get upgrade -y"])

    def test_required_packages_and_upgrade_share_index_refresh(self):
        calls, _, _ = self.run_bootstrap("s\ns\n", missing=True)
        self.assertEqual(calls, ["apt-get update", "apt-get upgrade -y", "apt-get install python3-venv"])
        calls, _, _ = self.run_bootstrap("s\n\n", missing=True)
        self.assertEqual(calls, ["apt-get update", "apt-get install python3-venv"])
        calls, _, _ = self.run_bootstrap("\n", missing=True)
        self.assertEqual(calls, [])

    def test_maintenance_unattended_existing_and_failed_refresh(self):
        for kwargs in ({"args": ("--prepare-current", "a"*40)},
                       {"args": ("--project-os-internal", "/fixture")},
                       {"interactive": False}, {"existing": True}):
            with self.subTest(kwargs=kwargs):
                calls, visible, _ = self.run_bootstrap("s\n", **kwargs)
                self.assertEqual(calls, [])
                self.assertNotIn("Actualizar los paquetes del sistema", visible)
        calls, _, code = self.run_bootstrap("s\ns\n", missing=True, fail_update=True)
        self.assertEqual(calls, ["apt-get update"])
        self.assertEqual(code, 17)


class Installer(unittest.TestCase):
    def test_prepare_current_installs_ui_without_fetch_or_advancing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            wheels = root / "wheels"
            wheels.mkdir()
            wheel(wheels)
            env = dict(os.environ, HOME=str(root), PIP_NO_INDEX="1", PIP_FIND_LINKS=wheels.as_uri())
            sha = subprocess.check_output(["git", "-C", str(kit), "rev-parse", "HEAD"], text=True).strip()
            result = subprocess.run([str(kit / "install.sh"), "--prepare-current", "f" * 40],
                                    env=env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / ".local/bin/project-os-v3").exists())
            result = subprocess.run([str(kit / "install.sh"), "--prepare-current", sha],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((root / ".local/bin/project-os-v3").exists())
            self.assertEqual(subprocess.check_output(["git", "-C", str(kit), "rev-parse", "HEAD"],
                                                    text=True).strip(), sha)

    def test_unexpected_origin_and_unsafe_bin_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            env = dict(os.environ, HOME=str(root), **transport(root))
            subprocess.run(['git', '-C', str(kit), 'remote', 'set-url', 'origin',
                            'https://example.invalid/foreign.git'], check=True)
            result = subprocess.run([str(kit / 'install.sh')], env=env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Origen no esperado', result.stderr)
            self.assertFalse((root / '.local/bin/project-os-v3').exists())
            subprocess.run(['git', '-C', str(kit), 'remote', 'set-url', 'origin',
                            'https://github.com/codefusion-repo/project-os-v3.git'], check=True)
            unsafe = root / 'unsafe'
            unsafe.mkdir(mode=0o777)
            unsafe.chmod(0o777)
            env['PROJECT_OS_BIN_DIR'] = str(unsafe)
            result = subprocess.run([str(kit / 'install.sh')], env=env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('inseguro', result.stderr)
            self.assertFalse((unsafe / 'project-os-v3').exists())
            link = root / 'bin-link'
            link.symlink_to(unsafe, target_is_directory=True)
            env['PROJECT_OS_BIN_DIR'] = str(link)
            result = subprocess.run([str(kit / 'install.sh')], env=env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('enlace simbólico', result.stderr)

    def test_update_fast_forward_and_preserves_conflicts_and_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            wheels = root / 'wheels'
            wheels.mkdir()
            wheel(wheels)
            project = root / 'project'
            project.mkdir()
            (project / 'AGENTS.md').write_text('pinned version\n')
            (project / '.project-os').mkdir()
            (project / '.project-os' / 'prompt').write_text('private fixture\n')
            env = dict(os.environ, HOME=str(root), PIP_NO_INDEX='1', PIP_FIND_LINKS=wheels.as_uri(), **transport(root))
            run = lambda: subprocess.run([str(kit / 'install.sh')], cwd=root, env=env, text=True, capture_output=True)
            first = run()
            self.assertEqual(first.returncode, 0, first.stderr)
            launcher = root / '.local/bin/project-os-v3'
            previous = launcher.read_bytes()
            timestamp = launcher.stat().st_mtime_ns
            again = run()
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertEqual(timestamp, launcher.stat().st_mtime_ns)
            writer = root / 'writer'
            subprocess.run(['git', 'clone', '-q', str(root / 'remote.git'), str(writer)], check=True)
            (writer / 'version.txt').write_text('new main\n')
            def git(*args):
                return subprocess.run(['git', '-C', str(writer), *args], check=True, capture_output=True, text=True).stdout.strip()
            git('add', 'version.txt')
            git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'update')
            expected = git('rev-parse', 'HEAD')
            git('push', '-q', 'origin', 'main')
            updated = run()
            self.assertEqual(updated.returncode, 0, updated.stderr)
            self.assertEqual(subprocess.check_output(['git', '-C', str(kit), 'rev-parse', 'HEAD'], text=True).strip(), expected)
            self.assertEqual(launcher.read_bytes(), previous)
            self.assertEqual((project / 'AGENTS.md').read_text(), 'pinned version\n')
            self.assertEqual((project / '.project-os/prompt').read_text(), 'private fixture\n')
            (kit / 'version.txt').write_text('local changes\n')
            conflict = run()
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn('cambios locales', conflict.stderr)
            self.assertEqual((kit / 'version.txt').read_text(), 'local changes\n')
            self.assertEqual(launcher.read_bytes(), previous)
            (kit / 'version.txt').write_text('new main\n')
            env.update(transport(root / 'offline'))
            offline = run()
            self.assertNotEqual(offline.returncode, 0)
            self.assertIn('se conserva la instalación anterior', offline.stderr)
            self.assertEqual(launcher.read_bytes(), previous)
            self.assertEqual(subprocess.check_output(['git', '-C', str(kit), 'rev-parse', 'HEAD'], text=True).strip(), expected)
            env.update(transport(root))
            (kit / 'local.txt').write_text('local commit\n')
            subprocess.run(['git', '-C', str(kit), 'add', 'local.txt'], check=True)
            subprocess.run(['git', '-C', str(kit), '-c', 'user.name=Test', '-c',
                            'user.email=test@example.invalid', 'commit', '-qm', 'local'], check=True)
            local_sha = subprocess.check_output(['git', '-C', str(kit), 'rev-parse', 'HEAD'], text=True).strip()
            diverged = run()
            self.assertNotEqual(diverged.returncode, 0)
            self.assertIn('no avanza limpiamente', diverged.stderr)
            self.assertEqual(subprocess.check_output(['git', '-C', str(kit), 'rev-parse', 'HEAD'], text=True).strip(), local_sha)
            self.assertEqual(launcher.read_bytes(), previous)

    def test_install_reinstall_and_launcher_from_elsewhere(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            wheels = root / 'wheels'
            wheels.mkdir()
            wheel(wheels)
            bindir = root / 'bin'
            rc = root / '.bashrc'
            rc.write_text('sentinel\n')
            env = dict(os.environ, HOME=str(root), PROJECT_OS_BIN_DIR=str(bindir), PIP_NO_INDEX='1', PIP_FIND_LINKS=wheels.as_uri(), **transport(root))
            for _ in range(2):
                result = subprocess.run([str(kit / 'install.sh')], env=env, cwd=root, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            launch = bindir / 'project-os-v3'
            self.assertTrue(launch.is_file())
            self.assertEqual(launch.stat().st_mode & 0o777, 0o700)
            self.assertEqual(rc.read_text(), 'sentinel\n')
            self.assertEqual(len(list(bindir.iterdir())), 1)
            previous_launcher = launch.read_bytes()
            other = root / 'other'
            other.mkdir()
            other_kit = install_fixture(other)
            second = subprocess.run([str(other_kit / 'install.sh')], env=env, cwd=root, text=True, capture_output=True)
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual(launch.read_bytes(), previous_launcher)
            result = subprocess.run([str(launch), '--help'], env=env, cwd='/', text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('--project', result.stdout)
            result = subprocess.run([str(kit / '.venv/bin/python'), '-c', 'import sys,prompt_toolkit; assert sys.prefix != sys.base_prefix'],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_dependency_fails_without_launcher(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            bindir = root / 'bin'
            env = dict(os.environ, HOME=str(root), PROJECT_OS_BIN_DIR=str(bindir), PIP_NO_INDEX='1', PIP_FIND_LINKS=str(root / 'missing'), **transport(root))
            result = subprocess.run([str(kit / 'install.sh')], env=env, cwd=root, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('dependencia requerida', result.stderr)
            self.assertFalse((bindir / 'project-os-v3').exists())

    def test_failed_dependency_upgrade_preserves_previous_revision_and_launcher(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            def git(*args, checkout=kit):
                return subprocess.check_output(
                    ['git', '-C', str(checkout), *args], text=True,
                    stderr=subprocess.PIPE).strip()

            # Synthetic prior selector and owned legacy launcher: both worked before
            # the new mandatory dependency was available.
            old_selector = kit / 'tools/select.py'
            old_selector.write_text("print('previous selector works')\n")
            git('add', 'tools/select.py')
            git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                'commit', '-qm', 'legacy selector')
            previous = git('rev-parse', 'HEAD')
            git('push', '-q', str(root / 'remote.git'), 'main', checkout=kit)
            bindir = root / 'bin'
            bindir.mkdir()
            launcher = bindir / 'project-os-v3'
            kit_id = hashlib.sha256(os.fsencode(kit)).hexdigest()
            launcher.write_text('#!/bin/sh\n# project-os-v3 launcher\n# kit-id: ' +
                                kit_id + '\nexec python3 ' + shlex.quote(str(old_selector)) + ' "$@"\n')
            launcher.chmod(0o700)
            original = launcher.read_bytes()
            writer = root / 'writer'
            subprocess.run(['git', 'clone', '-q', str(root / 'remote.git'), str(writer)], check=True)
            shutil.copy2(ROOT / 'tools/select.py', writer / 'tools/select.py')
            git('add', 'tools/select.py', checkout=writer)
            git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                'commit', '-qm', 'new selector', checkout=writer)
            target = git('rev-parse', 'HEAD', checkout=writer)
            git('push', '-q', 'origin', 'main', checkout=writer)
            self.assertNotEqual(previous, target)
            env = dict(os.environ, HOME=str(root), PROJECT_OS_BIN_DIR=str(bindir),
                       PIP_NO_INDEX='1', PIP_FIND_LINKS=str(root / 'missing'), **transport(root))

            def assert_preserved(args, diagnostic):
                result = subprocess.run([str(kit / 'install.sh'), *args], env=env,
                                        cwd=root, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)
                self.assertEqual(git('rev-parse', 'HEAD'), previous)
                self.assertEqual(git('status', '--porcelain'), '')
                self.assertEqual(launcher.read_bytes(), original)
                self.assertEqual(subprocess.check_output([str(launcher)], env=env,
                                                         text=True).strip(), 'previous selector works')

            assert_preserved([], 'dependencia requerida')
            assert_preserved([target], 'dependencia requerida')
            foreign = kit / '.venv'
            foreign.mkdir()
            sentinel = foreign / 'keep'
            sentinel.write_text('foreign environment')
            assert_preserved([target], 'Entorno existente incompleto o incompatible')
            self.assertEqual(sentinel.read_text(), 'foreign environment')

    def test_launcher_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            bindir = root / 'bin'
            bindir.mkdir()
            foreign = root / 'foreign'
            foreign.write_text('keep')
            (bindir / 'project-os-v3').symlink_to(foreign)
            env = dict(os.environ, HOME=str(root), PROJECT_OS_BIN_DIR=str(bindir))
            result = subprocess.run([str(kit / 'install.sh')], env=env, cwd=root, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(foreign.read_text(), 'keep')

    def test_unknown_existing_venv_is_preserved_without_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            kit = install_fixture(root)
            binary = kit / '.venv/bin/python'
            binary.parent.mkdir(parents=True)
            marker = root / 'ran-unknown-python'
            binary.write_text('#!/bin/sh\n: > "' + str(marker) + '"\n')
            binary.chmod(0o755)
            env = dict(os.environ, HOME=str(root), PROJECT_OS_BIN_DIR=str(root / 'bin'), **transport(root))
            result = subprocess.run([str(kit / 'install.sh')], env=env, cwd=root, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(marker.exists())
            self.assertTrue(binary.exists())


if __name__ == '__main__':
    unittest.main()

class ReviewedInstaller(unittest.TestCase):
    def test_sha_mismatch_and_exact_install(self):
        with tempfile.TemporaryDirectory(prefix="project os ") as tmp:
            root = Path(tmp)
            kit = install_fixture(root)
            sha = subprocess.check_output(["git", "-C", str(kit), "rev-parse", "HEAD"], text=True).strip()
            wheels = root / "wheels"
            wheels.mkdir()
            wheel(wheels)
            env = dict(os.environ, HOME=str(root), PIP_NO_INDEX="1", PIP_FIND_LINKS=wheels.as_uri(), **transport(root))
            run = lambda *args: subprocess.run([str(kit / "install.sh"), *args], env=env, capture_output=True, text=True)
            rejected = run("0"*40)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse((root / ".local/bin/project-os-v3").exists())
            accepted = run(sha)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            self.assertTrue((kit / ".venv/bin/python").exists())
            self.assertTrue((root / ".local/bin/project-os-v3").is_file())
            self.assertEqual(run(sha).returncode, 0)

    def test_reviewed_rollback_and_restore(self):
        with tempfile.TemporaryDirectory(prefix="project os rollback ") as tmp:
            root = Path(tmp)
            kit = install_fixture(root)
            wheels = root / "wheels"
            wheels.mkdir()
            wheel(wheels)
            env = dict(os.environ, HOME=str(root), PROJECT_OS_BIN_DIR=str(root / "bin"), PIP_NO_INDEX="1", PIP_FIND_LINKS=wheels.as_uri(), **transport(root))
            def git(*args, checkout=kit):
                return subprocess.check_output(["git", "-C", str(checkout), *args],
                                               text=True, stderr=subprocess.PIPE).strip()
            def install(sha):
                result = subprocess.run([str(kit / "install.sh"), sha], env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
            previous = git("rev-parse", "HEAD")
            install(previous)
            launcher = root / "bin/project-os-v3"
            original = launcher.read_bytes()
            private = kit / ".venv" / "keep"
            private.parent.mkdir(exist_ok=True)
            private.write_text("preserve environment")
            project = root / "project"
            project.mkdir()
            (project / "AGENTS.md").write_text("pinned version")
            (project / ".project-os").mkdir()
            (project / ".project-os" / "keep").write_text("private fixture")
            writer = root / "writer"
            subprocess.run(["git", "clone", "-q", str(root / "remote.git"), str(writer)], check=True)
            (writer / "version.txt").write_text("reviewed update")
            git("add", "version.txt", checkout=writer)
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "reviewed update", checkout=writer)
            updated = git("rev-parse", "HEAD", checkout=writer)
            git("push", "-q", "origin", "main", checkout=writer)
            install(updated)
            self.assertEqual(git("rev-parse", "HEAD"), updated)
            self.assertEqual(git("status", "--porcelain"), "")
            git("merge-base", "--is-ancestor", previous, updated)
            git("checkout", "--detach", "--no-overwrite-ignore", previous)
            self.assertEqual(git("rev-parse", "HEAD"), previous)
            self.assertFalse((kit / "version.txt").exists())
            self.assertEqual(git("rev-parse", "main"), updated)
            result = subprocess.run([str(launcher), "--help"], env=env,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--project", result.stdout)
            git("checkout", "--no-overwrite-ignore", "main")
            self.assertEqual(git("rev-parse", "HEAD"), updated)
            self.assertEqual((kit / "version.txt").read_text(), "reviewed update")
            self.assertEqual(launcher.read_bytes(), original)
            self.assertEqual(private.read_text(), "preserve environment")
            self.assertEqual((project / "AGENTS.md").read_text(), "pinned version")
            self.assertEqual((project / ".project-os" / "keep").read_text(), "private fixture")

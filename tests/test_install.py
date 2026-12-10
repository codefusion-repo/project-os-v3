import base64
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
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


ORIGIN = "https://github.com/codefusion-repo/project-os-v3.git"


class Installer(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.kit = self.home / "project-os-v3"
        self.remote = self.home / "remote.git"
        self.staging = self.home / "fixture-source"
        self.staging.mkdir()
        self.cwd = self.home / "unrelated-project"
        self.cwd.mkdir()
        (self.cwd / "AGENTS.md").write_text("original\n")
        self.bootstrap = self.home / "bootstrap.sh"
        shutil.copy2(ROOT / "install.sh", self.bootstrap)
        shutil.copy2(self.bootstrap, self.staging / "install.sh")
        shutil.copytree(ROOT / "tools", self.staging / "tools", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("PROJECT_OS.md", "workflows", "templates", "skills", "adapters"):
            source = ROOT / name
            target = self.staging / name
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
        shutil.copy2(ROOT / ".gitignore", self.staging / ".gitignore")
        self.evidence = self.home / "ci-evidence"
        self.set_evidence()
        helper = self.staging / "tools/project_local.py"
        with helper.open("a") as stream:
            stream.write(f"""

# Fixture GitHub metadata. The production git/HTTP gates are exercised with
# the same SHA, repository, run, jobs and artifact response shapes.
def canonical_json(endpoint):
    data = json.loads(Path({str(self.evidence)!r}).read_text())
    main = subprocess.check_output(["/usr/bin/git", "--git-dir", {str(self.remote)!r},
                                   "rev-parse", "refs/heads/main"], text=True).strip()
    if endpoint == "git/ref/heads/main":
        return {{"object": {{"sha": data.get("api_main", main)}}}}
    if endpoint == "commits/" + main:
        return {{"sha": main}}
    if endpoint.startswith("actions/runs?"):
        repo = {{"id": 1456935737}}
        return {{"total_count": 1, "workflow_runs": [{{
            "id": 42, "workflow_id": 417662346, "path": ".github/workflows/selector-ci.yml",
            "repository": repo, "head_repository": repo, "head_branch": "main", "head_sha": main,
            "event": data.get("event", "push"), "run_attempt": 1,
            "status": "completed", "conclusion": data.get("conclusion", "success")}}]}}
    if endpoint == "actions/runs/42/attempts/1/jobs?per_page=100":
        return {{"total_count": 4, "jobs": [{{"name": name, "head_sha": main, "status": "completed",
                                             "conclusion": "success"}} for name in
                  ("tests", "probe", "dependency-evidence", "build-backend-evidence")]}}
    if endpoint == "actions/runs/42/artifacts?per_page=100":
        if data.get("move_to"):
            subprocess.check_call(["/usr/bin/git", "--git-dir", {str(self.remote)!r},
                                   "update-ref", "refs/heads/main", data["move_to"]])
        return {{"total_count": 1, "artifacts": [{{
            "name": "maintenance-wheel-1-" + data.get("digest", "a" * 64), "expired": False,
            "workflow_run": {{"id": 42, "repository_id": 1456935737,
                              "head_repository_id": 1456935737, "head_branch": "main", "head_sha": main}}}}]}}
    raise AssertionError(endpoint)
""")
        self.git(self.staging, "init", "-q", "-b", "main")
        self.commit(self.staging, "initial")
        subprocess.run(["/usr/bin/git", "clone", "-q", "--bare", self.staging, self.remote], check=True)
        self.sha = self.git(self.staging, "rev-parse", "HEAD")
        self.wheels = self.home / "wheels"
        self.wheels.mkdir()
        wheel(self.wheels)
        self.transport = self.home / "fixture-transport"
        self.transport.mkdir()
        transport = self.transport / "git"
        transport.write_text("#!/usr/bin/python3\nimport os, sys\n"
                             f"args = [{str(self.remote)!r} if arg == {ORIGIN!r} and "
                             "(\"fetch\" in sys.argv or \"ls-remote\" in sys.argv) "
                             "else arg for arg in sys.argv[1:]]\n"
                             "os.execv('/usr/bin/git', ['/usr/bin/git', *args])\n")
        transport.chmod(0o700)
        self.env = {"HOME": str(self.home), "PATH": str(self.transport) + ":/usr/bin:/bin",
                    "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": self.wheels.as_uri(), "PYTHONDONTWRITEBYTECODE": "1"}
        self.launcher = self.home / ".local/bin/project-os-v3"

    def git(self, root, *args):
        return subprocess.run(["/usr/bin/git", "-C", root, *args], check=True,
                              text=True, capture_output=True).stdout.strip()

    def commit(self, root, message):
        self.git(root, "add", ".")
        self.git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", message)
        return self.git(root, "rev-parse", "HEAD")

    def set_evidence(self, **changes):
        self.evidence.write_text(json.dumps(changes))

    def install(self, *args, source=None):
        return subprocess.run(["/bin/sh", source or self.bootstrap, *args], cwd=self.cwd,
                              env=self.env, text=True, capture_output=True)

    def bootstrap_ui(self):
        result = self.install(self.sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.launcher.is_file())

    def next_main(self, *, publish=True):
        (self.staging / "version.txt").write_text("new main\n")
        sha = self.commit(self.staging, "next")
        self.git(self.staging, "push", "-q", str(self.remote), "HEAD:" + ("main" if publish else "next"))
        return sha

    def test_bootstrap_without_dev_checkout_and_launcher_from_two_ordinary_clones(self):
        # Only the fixture Git server remains; the installer starts from a
        # standalone script in a non-Git working directory.
        shutil.rmtree(self.staging)
        self.bootstrap_ui()
        self.assertEqual((self.cwd / "AGENTS.md").read_text(), "original\n")
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        self.assertEqual(self.launcher.stat().st_mode & 0o777, 0o700)
        self.assertTrue((self.kit / ".venv/bin/pip").read_text().startswith(f"#!{self.kit}/.venv/bin/python"))
        copies = [self.home / name for name in ("clone-a", "clone-b")]
        for clone in copies:
            subprocess.run(["/usr/bin/git", "clone", "-q", self.remote, clone], check=True)
            self.git(clone, "remote", "set-url", "origin", ORIGIN)
            self.git(clone, "checkout", "-qb", "topic")
            (clone / "tools/select.py").write_text("raise SystemExit('workspace source executed')\n")
            result = subprocess.run([self.launcher, "--project", clone, "--configure",
                                     "--repo", "codefusion-repo/project-os-v3"], cwd=self.cwd,
                                    env=self.env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([self.launcher, "--workflow", "implement", "--locator", "1"],
                                    cwd=clone / "workflows", env=self.env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            prompt = next((clone / ".project-os/prompts").glob("*.md")).read_text()
            self.assertIn(self.sha, prompt)
            self.assertIn("codefusion-repo/project-os-v3", prompt)
        old_git = copies[0] / ".git"
        (old_git / "HEAD").write_text("broken\n")
        shutil.rmtree(copies[1])
        result = subprocess.run([self.launcher, "--list"], cwd=copies[0], env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.kit, "status", "--porcelain"), "")
        for path in (self.kit, self.kit / "tools"):
            result = subprocess.run([self.launcher, "--project", path, "--configure"], cwd=self.cwd,
                                    env=self.env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        netlify = subprocess.run([self.launcher, "netlify", "--verify"], cwd=self.cwd,
                                 env=self.env, text=True, capture_output=True)
        self.assertEqual(netlify.returncode, 1, netlify.stderr)
        self.assertIn("NETLIFY_ACCESS_UNCONFIRMED", netlify.stdout)
        for name in (".bashrc", ".profile"):
            text = (self.home / name).read_text()
            self.assertEqual(text.count("# Project OS v3 managed tool PATH"), 1)
            self.assertIn(str(self.kit / "tools/native-path.sh"), text)
        shell = subprocess.run(["/bin/bash", "--noprofile", "-ic", "command -v project-os-v3"],
                               cwd=self.cwd, env=self.env, text=True, capture_output=True)
        self.assertEqual(shell.stdout.strip(), str(self.launcher), shell.stderr)

    def test_update_fast_forwards_only_after_exact_gate_and_preserves_launcher(self):
        self.bootstrap_ui()
        before = self.launcher.stat().st_mtime_ns
        next_sha = self.next_main()
        self.set_evidence(event="pull_request")
        result = self.install(next_sha, source=self.kit / "install.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        self.set_evidence()
        self.assertEqual(self.install(next_sha, source=self.kit / "install.sh").returncode, 0)
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), next_sha)
        self.assertEqual(self.launcher.stat().st_mtime_ns, before)
        (self.kit / "version.txt").write_text("dirty\n")
        self.assertNotEqual(self.install(next_sha, source=self.kit / "install.sh").returncode, 0)
        self.assertEqual((self.kit / "version.txt").read_text(), "dirty\n")
        self.git(self.kit, "restore", "version.txt")
        self.assertNotEqual(self.install("--prepare-current", next_sha, source=self.kit / "install.sh").returncode, 0)

    def test_foreign_venv_is_preserved_without_execution(self):
        self.bootstrap_ui()
        shutil.rmtree(self.kit / ".venv")
        rogue = self.kit / ".venv/bin/python"
        rogue.parent.mkdir(parents=True)
        sentinel = self.home / "rogue-executed"
        rogue.write_text(f'#!/bin/sh\ntouch "{sentinel}"\n')
        rogue.chmod(0o700)
        result = self.install(self.sha, source=self.kit / "install.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Entorno existente incompleto o incompatible", result.stderr)
        self.assertFalse(sentinel.exists())
        self.assertTrue(rogue.exists())

    def test_selector_uses_older_bridge_receipt_after_distribution_fast_forward(self):
        self.bootstrap_ui()
        next_sha = self.next_main()
        result = self.install(next_sha, source=self.kit / "install.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        bridge = self.kit / "local-bridge"
        venv = bridge / ".venv"
        venv.mkdir(parents=True, mode=0o700)
        subprocess.run(["/usr/bin/python3", "-I", "-B", "-m", "venv", "--without-pip", venv],
                       env=self.env, check=True)
        packages = next(venv.glob("lib/python*/site-packages"))
        shutil.copytree(ROOT / "local-bridge/src/project_os_bridge", packages / "project_os_bridge",
                        ignore=shutil.ignore_patterns("__pycache__"))
        receipt = venv / ".project-os-bridge-install.json"
        receipt.write_text(json.dumps({"sha": self.sha, "wheel_sha256": "a" * 64}))
        receipt.chmod(0o600)
        result = subprocess.run([self.launcher, "--repo", "example/fixture", "--workflow", "continue"],
                                cwd=self.cwd, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.sha, result.stdout)
        self.assertNotIn(next_sha, result.stdout)

    def test_rejects_foreign_destination_and_lexical_alias(self):
        self.kit.mkdir()
        sentinel = self.kit / "keep"
        sentinel.write_text("foreign\n")
        result = self.install(self.sha)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sentinel.read_text(), "foreign\n")
        shutil.rmtree(self.kit)
        self.kit.symlink_to(self.cwd, target_is_directory=True)
        self.assertNotEqual(self.install(self.sha).returncode, 0)
        self.assertTrue(self.kit.is_symlink())
        self.assertFalse(self.launcher.exists())

    def test_rejects_local_sha_wrong_ci_digest_moved_main_and_offline(self):
        candidate = self.next_main(publish=False)
        self.assertNotEqual(self.install(candidate).returncode, 0)
        for evidence in ({"conclusion": "failure"}, {"digest": "invalid"}, {"api_main": candidate},
                         {"move_to": candidate}):
            with self.subTest(evidence=evidence):
                self.set_evidence(**evidence)
                self.assertNotEqual(self.install(self.sha).returncode, 0)
                self.assertFalse(self.kit.exists())
                self.assertFalse(self.launcher.exists())
        self.remote.rename(self.home / "offline")
        self.assertNotEqual(self.install(candidate).returncode, 0)
        self.assertFalse(self.kit.exists())

    def test_launcher_symlink_and_failed_dependency_preserved(self):
        self.launcher.parent.mkdir(parents=True)
        foreign = self.home / "foreign"
        foreign.write_text("keep")
        self.launcher.symlink_to(foreign)
        result = self.install(self.sha)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual(foreign.read_text(), "keep")
        self.launcher.unlink()
        self.env["PIP_FIND_LINKS"] = str(self.home / "missing")
        result = self.install(self.sha, source=self.kit / "install.sh" if self.kit.exists() else None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dependencia requerida", result.stderr)
        self.assertFalse(self.launcher.exists())

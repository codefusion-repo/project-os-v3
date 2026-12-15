import base64
import csv
import hashlib
import io
import json
import os
import pty
from runpy import run_path
from types import SimpleNamespace
import shutil
import stat
import subprocess
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path("local-bridge/src/project_os_bridge")
POLICY = PACKAGE / "distribution.py"


def wheel(directory, *, alternative=False, version="3.0.53"):
    # Controlled test wheel: validates installer isolation and launcher wiring without network.
    files = {
        'prompt_toolkit/__init__.py': b'def prompt(*a, **k): return input(a[0])\n',
        'prompt_toolkit/completion.py': b'class Completer: pass\nclass Completion: pass\n',
        f"prompt_toolkit-{version}.dist-info/METADATA": f"Metadata-Version: 2.1\nName: prompt_toolkit\nVersion: {version}\n".encode(),
        f"prompt_toolkit-{version}.dist-info/WHEEL": b'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
    }
    if alternative:
        files['prompt_toolkit/__init__.py'] += b'# different wheel, same version\n'
    record = io.StringIO(newline='')
    writer = csv.writer(record)
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
        writer.writerow((name, 'sha256=' + digest, len(data)))
    writer.writerow((f"prompt_toolkit-{version}.dist-info/RECORD", '', ''))
    files[f"prompt_toolkit-{version}.dist-info/RECORD"] = record.getvalue().encode()
    name = directory / f"prompt_toolkit-{version}-py3-none-any.whl"
    with zipfile.ZipFile(name, 'w') as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return name


ORIGIN = "https://github.com/codefusion-repo/project-os-v3.git"


class Installer(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.kit = self.home / ".local/share/luchtar"
        self.clone = self.home / "project-os-v3"
        self.remote = self.home / "remote.git"
        self.staging = self.home / "fixture-source"
        self.staging.mkdir()
        self.cwd = self.home / "unrelated-project"
        self.cwd.mkdir()
        (self.cwd / "AGENTS.md").write_text("original\n")
        self.transport = self.home / "fixture-transport"
        self.transport.mkdir()
        self.wheels = self.home / "wheels"
        self.wheels.mkdir()
        self.ui_wheel = wheel(self.wheels)
        self.approved_wheel = self.ui_wheel.read_bytes()
        shutil.copytree(ROOT / "tools", self.staging / "tools", ignore=shutil.ignore_patterns("__pycache__"))
        (self.staging / "tools/requirements-ui.lock").write_text(
            "prompt-toolkit==3.0.53 " + chr(92) + "\n    --hash=sha256:"
            + hashlib.sha256(self.approved_wheel).hexdigest() + "\n")
        shutil.copytree(ROOT / "local-bridge/src", self.staging / "local-bridge/src",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("PROJECT_OS.md", "workflows", "templates", "skills", "adapters"):
            source = ROOT / name
            target = self.staging / name
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
        shutil.copy2(ROOT / ".gitignore", self.staging / ".gitignore")
        # Stop at the verified selector instead of interacting with a live menu.
        selector = self.staging / "tools/select.py"
        selector.write_text(selector.read_text().replace("    sys.exit(main())",
            '    if os.environ.get("LUCHTAR_CONSOLE") == "1": print("fixture TUI")\n    else: sys.exit(main())'))
        self.evidence = self.home / "ci-evidence"
        self.set_evidence()
        self.use_local_wheel()
        helper = self.staging / POLICY
        source = helper.read_text().replace('["/usr/bin/git", "-C"', f'[{str(self.transport / "git")!r}, "-C"')
        mocked_api = f"""

# Fixture GitHub metadata. The production git/HTTP gates are exercised with
# the same SHA, repository, run, jobs and artifact response shapes.
def canonical_json(endpoint):
    import subprocess
    from pathlib import Path

    data = json.loads(Path({str(self.evidence)!r}).read_text())
    main = subprocess.check_output(["/usr/bin/git", "--git-dir", {str(self.remote)!r},
                                   "rev-parse", "refs/heads/main"], text=True).strip()
    if endpoint == "git/ref/heads/main":
        if data.get("offline"):
            raise ProjectError("fixture transport unavailable")
        return {{"object": {{"sha": data.get("api_main", main)}}}}
    if endpoint == "commits/" + main:
        return {{"sha": main}}
    if endpoint.startswith("actions/runs?"):
        if data.get("offline"):
            raise ProjectError("fixture transport unavailable")
        if data.get("move_to"):
            subprocess.check_call(["/usr/bin/git", "--git-dir", {str(self.remote)!r},
                                   "update-ref", "refs/heads/main", data["move_to"]])
        repo = {{"id": 1456935737}}
        return {{"total_count": 1, "workflow_runs": [{{
            "id": data.get("run_id", 42), "workflow_id": 417662346, "path": ".github/workflows/selector-ci.yml",
            "repository": repo, "head_repository": repo, "head_branch": "main", "head_sha": main,
            "event": data.get("event", "push"), "run_attempt": 1, "check_suite_id": 7,
            "status": data.get("status", "completed"), "conclusion": data.get("conclusion", "success")}}]}}
    if endpoint == "rules/branches/main":
        return [{{"type": "pull_request"}}, {{"type": "required_status_checks", "parameters": {{
            "required_status_checks": [{{"context": name, "integration_id": APP_ID}} for name in CHECKS]}}}}]
    if endpoint == "commits/" + main + "/check-runs?per_page=100":
        return {{"total_count": 4, "check_runs": [{{"name": name, "head_sha": main, "status": "completed",
                   "app": {{"id": APP_ID}}, "check_suite": {{"id": 7}}, "conclusion": "success"}} for name in CHECKS]}}
    if endpoint == "actions/runs/42/attempts/1/jobs?per_page=100":
        return {{"total_count": 4, "jobs": [{{"name": name, "head_sha": main, "status": "completed",
                                             "conclusion": "success"}} for name in
                  ("tests", "probe", "dependency-evidence", "build-backend-evidence")]}}
    if endpoint == "actions/runs/42/artifacts?per_page=100":
        if data.get("move_to"):
            subprocess.check_call(["/usr/bin/git", "--git-dir", {str(self.remote)!r},
                                   "update-ref", "refs/heads/main", data["move_to"]])
        return {{"total_count": 1, "artifacts": [{{
            "name": "maintenance-wheel-1-" + data.get("digest", "a" * 64), "expired": data.get("expired", False),
            "workflow_run": {{"id": 42, "repository_id": 1456935737,
                              "head_repository_id": 1456935737, "head_branch": "main", "head_sha": main}}}}]}}
    raise AssertionError(endpoint)
"""
        helper.write_text(source.replace('if __name__ == "__main__":', mocked_api + '\nif __name__ == "__main__":'))
        entry = ROOT / "install.sh"
        script = entry.read_text()
        start = script.index("def official_get(url, limit):")
        end = script.index("\ndef official_policy(revision):", start)
        fixture_entry = self.staging / entry.name
        remote = json.dumps(str(self.remote))
        policy = json.dumps(str(POLICY))
        transport = (
            "def official_get(url, limit):\n"
            "    from urllib.parse import urlsplit, parse_qs\n"
            f"    remote = {remote}\n"
            '    if url.startswith("https://api.github.com/"):\n'
            '        revision = parse_qs(urlsplit(url).query)["head_sha"][0]\n'
            '        integrated = subprocess.check_output(["/usr/bin/git", "--git-dir", remote, '
            '"rev-list", "--first-parent", "refs/heads/main"], text=True).splitlines()\n'
            '        repo = {"full_name": "codefusion-repo/project-os-v3"}\n'
            '        runs = [{"id": 42, "path": ".github/workflows/selector-ci.yml", "event": "push", '
            '"head_branch": "main", "head_sha": revision, "repository": repo, "head_repository": repo, '
            '"status": "completed", "conclusion": "success"}] if revision in integrated else []\n'
            '        return json.dumps({"total_count": len(runs), "workflow_runs": runs}).encode()\n'
            '    revision = urlsplit(url).path.split("/")[3]\n'
            f'    return subprocess.check_output(["/usr/bin/git", "--git-dir", remote, "show", revision + ":" + {policy}])\n'
        )
        fixture_entry.write_text(script[:start] + transport + script[end:])
        fixture_entry.chmod(0o755)
        self.git(self.staging, "init", "-q", "-b", "main")
        self.commit(self.staging, "initial")
        subprocess.run(["/usr/bin/git", "clone", "-q", "--bare", self.staging, self.remote], check=True)
        self.sha = self.git(self.staging, "rev-parse", "HEAD")
        transport = self.transport / "git"
        self.cut = self.home / "cut-after-ref"
        transport.write_text("#!/usr/bin/python3\nimport os, signal, subprocess, sys\nfrom pathlib import Path\n"
                             f"args = [{str(self.remote)!r} if arg == {ORIGIN!r} and "
                             "(\"fetch\" in sys.argv or \"ls-remote\" in sys.argv) "
                             "else arg for arg in sys.argv[1:]]\n"
                             f"cut = Path({str(self.cut)!r})\n"
                             "if cut.is_file() and 'update-ref' in args and 'refs/project-os/installed-v1' in args:\n"
                             "    subprocess.run(['/usr/bin/git', *args], check=True)\n"
                             "    cut.unlink()\n"
                             "    os.kill(os.getppid(), signal.SIGKILL)\n"
                             "else:\n"
                             "    os.execv('/usr/bin/git', ['/usr/bin/git', *args])\n")
        transport.chmod(0o700)
        self.env = {"HOME": str(self.home), "PATH": str(self.transport) + ":/usr/bin:/bin",
                    "PYTHONDONTWRITEBYTECODE": "1"}
        # Redirect only the fixture clone of the official URL. Its configured
        # origin and public entry are the same as in the README.
        clone_env = {**self.env, "GIT_CONFIG_COUNT": "1",
                     "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf", "GIT_CONFIG_VALUE_0": ORIGIN}
        subprocess.run(["git", "clone", ORIGIN], cwd=self.home, env=clone_env, check=True, capture_output=True)
        self.launcher = self.home / ".local/bin/luchtar"

    def git(self, root, *args):
        return subprocess.run(["/usr/bin/git", "-C", root, *args], check=True,
                              text=True, capture_output=True).stdout.strip()

    def commit(self, root, message):
        self.git(root, "add", ".")
        self.git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", message)
        return self.git(root, "rev-parse", "HEAD")

    def use_local_wheel(self):
        ui = self.staging / PACKAGE / "distribution_ui.py"
        ui.write_text(ui.read_text().replace(
            '"--index-url", "https://pypi.org/simple"', f'"--no-index", "--find-links", {str(self.wheels)!r}'))

    def set_evidence(self, **changes):
        self.evidence.write_text(json.dumps(changes))

    def install(self, *args, reply="s", cwd=None, menu=None):
        command = [self.launcher] if menu else ["./install.sh", *args]
        env = dict(self.env, LUCHTAR_CONSOLE="1", LUCHTAR_RETURN=menu) if menu else self.env
        master, slave = pty.openpty()
        try:
            os.write(master, (reply + "\n").encode())
            return subprocess.run(command, cwd=cwd or self.clone, env=env, stdin=slave,
                                  text=True, capture_output=True, timeout=60)
        finally:
            os.close(slave)
            os.close(master)

    def bootstrap_ui(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.launcher.is_file())

    def next_main(self, *, publish=True):
        with (self.staging / "version.txt").open("a") as stream:
            stream.write("new main\n")
        sha = self.commit(self.staging, "next")
        self.git(self.staging, "push", "-q", str(self.remote), "HEAD:" + ("main" if publish else "next"))
        return sha

    def test_conventional_clone_install_and_launcher_from_two_ordinary_clones(self):
        shutil.rmtree(self.staging)
        before = {path.relative_to(self.clone): path.read_bytes()
                  for path in self.clone.rglob("*") if path.is_file()}
        self.bootstrap_ui()
        self.assertEqual(self.git(self.clone, "remote", "get-url", "origin"), ORIGIN)
        self.assertEqual(before, {path.relative_to(self.clone): path.read_bytes()
                                 for path in self.clone.rglob("*") if path.is_file()})
        self.assertEqual((self.cwd / "AGENTS.md").read_text(), "original\n")
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        self.assertEqual(self.launcher.stat().st_mode & 0o777, 0o700)
        pip, = (self.kit / ".venv").glob("*/bin/pip")
        self.assertTrue(pip.read_text().startswith(f"#!{pip.parent}/python"))
        log = self.git(self.kit, "reflog", "--format=%gs", "refs/project-os/installed-v1")
        self.assertEqual(log, "CI 42")
        self.assertFalse((self.home / ".project-os-bridge").exists())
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
        shell = subprocess.run(["/bin/bash", "--noprofile", "-ic", "command -v luchtar"],
                               cwd=self.cwd, env=self.env, text=True, capture_output=True)
        self.assertEqual(shell.stdout.strip(), str(self.launcher), shell.stderr)
        native = self.home / ".local/share/project-os-v3/providers/node/bin/node"
        native.parent.mkdir(parents=True)
        native.write_text("#!/bin/sh\nexit 0\n")
        native.chmod(0o700)
        shell = subprocess.run(["/bin/bash", "--noprofile", "-ic", "command -v node"],
                               cwd=self.cwd, env=self.env, text=True, capture_output=True)
        self.assertEqual(shell.stdout.strip(), str(native), shell.stderr)
        self.assertNotEqual(self.install(cwd=self.kit).returncode, 0)

    def test_verified_legacy_launcher_exposes_public_name_without_overwriting_a_collision(self):
        self.assertEqual(self.install().returncode, 0)
        legacy = self.launcher.with_name("project-os")
        self.launcher.rename(legacy)
        source = legacy.read_bytes()
        self.launcher.write_bytes(b"foreign")
        blocked = subprocess.run([legacy, "--list"], env=self.env, capture_output=True)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertEqual(self.launcher.read_bytes(), b"foreign")
        self.assertEqual(legacy.read_bytes(), source)
        self.launcher.unlink()
        result = subprocess.run([legacy, "--list"], env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(legacy.read_bytes(), source)
        self.assertTrue(self.launcher.is_symlink())
        self.assertEqual(os.readlink(self.launcher), "project-os")
        result = subprocess.run([self.launcher, "--list"], env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        help_text = subprocess.check_output([self.launcher, "--help"], env=self.env, text=True)
        self.assertIn("usage: luchtar ", help_text)

    def test_update_fast_forwards_only_after_exact_gate_and_preserves_launcher(self):
        self.bootstrap_ui()
        before = self.launcher.stat().st_mtime_ns
        next_sha = self.next_main()
        self.set_evidence(event="pull_request")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        self.set_evidence()
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), next_sha)
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), self.sha)
        self.assertEqual(self.launcher.stat().st_mtime_ns, before)
        (self.kit / "version.txt").write_text("dirty\n")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual((self.kit / "version.txt").read_text(), "dirty\n")
        self.git(self.kit, "restore", "version.txt")
        self.assertNotEqual(self.install(next_sha).returncode, 0)

    def test_retire_obsolete_initial_bridge_install_and_update_to_current_main(self):
        relative = Path("local-bridge/scripts/upgrade.py")
        (self.staging / relative).parent.mkdir()
        shutil.copy2(ROOT / relative, self.staging / relative)
        self.sha = self.commit(self.staging, "include the Bridge coordinator")
        self.git(self.staging, "push", "-q", self.remote, "HEAD:main")
        self.bootstrap_ui()
        bridge = self.kit / "local-bridge"
        venv = bridge / ".venv"
        venv.mkdir(mode=0o700)
        partial = venv / "partial"
        partial.write_bytes(b"private incomplete wheel installation")
        guard = bridge / ".venv-install.guard"
        guard.mkdir(mode=0o700)
        active = guard / "active.json"
        digest = "a" * 64
        current_boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        tx = {"format": 1, "path": str(venv), "sha": self.sha, "wheel": digest,
              "prior": None, "candidate_identity": None, "root": None,
              "phase": "writing", "group": os.getpgrp(), "boot": current_boot}
        active.touch(mode=0o600)
        active.write_text(json.dumps(tx) + "\n")

        def coordinator(action, wheel_digest=digest):
            return subprocess.run(
                ["/usr/bin/python3", "-I", "-B", self.kit / relative, action, self.sha,
                 "--expected-wheel", wheel_digest], cwd=self.cwd, env=self.env, text=True, capture_output=True)

        self.assertEqual(coordinator("retire-initial").returncode, 1)
        target = self.next_main()
        retry = coordinator("install")
        self.assertEqual(retry.returncode, 1, retry.stderr)
        self.assertIn("coordinator_install_provenance INVALID_DATA", retry.stderr)
        blocked = self.install()
        self.assertTrue("Bridge" in blocked.stderr or "insegura" in blocked.stderr, blocked.stderr)
        before = active.read_bytes()
        live_writer = coordinator("retire-initial")
        self.assertEqual(live_writer.returncode, 1, live_writer.stderr)
        self.assertIn("coordinator_retire_initial CHECK_FAILED", live_writer.stderr)
        self.assertEqual(active.read_bytes(), before)
        self.assertTrue(partial.exists())

        tx["boot"] = "00000000-0000-0000-0000-000000000000"
        active.write_text(json.dumps(tx) + "\n")
        before = active.read_bytes()
        wrong_digest = coordinator("retire-initial", "b" * 64)
        self.assertEqual(wrong_digest.returncode, 1, wrong_digest.stderr)
        self.assertIn("coordinator_retire_initial INVALID_DATA", wrong_digest.stderr)
        receipt = venv / ".project-os-bridge-install.json"
        receipt.touch(mode=0o600)
        receipt.write_text(json.dumps({"sha": self.sha, "wheel_sha256": "b" * 64}))
        self.assertEqual(coordinator("retire-initial").returncode, 1)
        receipt.write_text(json.dumps({"sha": self.sha, "wheel_sha256": digest}))
        receipt_bytes = receipt.read_bytes()
        instance = self.home / ".project-os-bridge"
        instance.mkdir()
        self.assertEqual(coordinator("retire-initial").returncode, 1)
        instance.rmdir()
        self.assertEqual(active.read_bytes(), before)
        partial_bytes = partial.read_bytes()

        for _ in range(2):
            retired = coordinator("retire-initial")
            self.assertEqual(retired.returncode, 0, retired.stderr)
            self.assertFalse(active.exists())
            self.assertFalse(venv.exists())
        journal, = guard.glob("retired-*.json")
        candidate, = guard.glob("candidate-*")
        self.assertEqual(journal.read_bytes(), before)
        self.assertEqual((candidate / "partial").read_bytes(), partial_bytes)
        self.assertEqual((candidate / receipt.name).read_bytes(), receipt_bytes)
        self.set_evidence(event="pull_request")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        self.set_evidence(digest="c" * 64)
        active.touch(mode=0o600)
        active.write_bytes(before)
        refs = self.git(self.kit, "show-ref")
        fetch_head = self.kit / ".git/FETCH_HEAD"
        self.assertFalse(fetch_head.exists())
        guard.chmod(0o600)
        try:
            self.assertNotEqual(os.getuid(), 0)
            with self.assertRaises(PermissionError):
                active.lstat()
            blocked = self.install()
            self.assertEqual(blocked.returncode, 1)
            self.assertIn("recuperación local", blocked.stderr)
        finally:
            guard.chmod(0o700)
        self.assertEqual(active.read_bytes(), before)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertFalse(fetch_head.exists())
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        active.unlink()
        updated = self.install()
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), target)

        def selector():
            return subprocess.run([self.launcher, "--workflow", "continue", "--repo", "-"],
                                  cwd=self.cwd, env=self.env, text=True, capture_output=True)

        prompt = selector()
        self.assertEqual(prompt.returncode, 0, prompt.stderr)
        self.assertIn(f"**Versión de Project OS:** {target}", prompt.stdout)
        self.assertIn("recibo de distribución y objetos Git verificados", prompt.stdout)

        # History is not a pending installation, but an active journal still is.
        active.touch(mode=0o600)
        active.write_bytes(before)
        self.assertEqual(selector().returncode, 1)
        guard.chmod(0o600)
        try:
            self.assertEqual(selector().returncode, 1, "inaccessible journal must not be treated as absent")
        finally:
            guard.chmod(0o700)
        self.assertEqual(active.read_bytes(), before)
        active.unlink()
        guard.chmod(0o755)
        self.assertEqual(selector().returncode, 1)
        guard.chmod(0o700)
        # A retained rollback is runtime evidence, not an initial archive.
        backup = bridge / ".venv-install.rollback"
        backup.mkdir(mode=0o700)
        self.assertEqual(selector().returncode, 1)
        backup.rmdir()
        self.assertEqual(selector().returncode, 0)
        self.assertEqual(journal.read_bytes(), before)
        self.assertEqual((candidate / "partial").read_bytes(), partial_bytes)
        self.assertEqual((candidate / receipt.name).read_bytes(), receipt_bytes)

        python = venv / "bin/python"
        python.parent.mkdir(parents=True, mode=0o700)
        python.touch(mode=0o700)
        receipt.touch(mode=0o600)
        receipt.write_bytes(receipt_bytes)
        require_no_installation = run_path(str(bridge / "src/project_os_bridge/maintenance_guard.py"))[
            "require_no_installation"]
        observe = run_path(str(self.kit / "tools/provider_setup.py"))["bridge_observer"]
        require_no_installation(python)
        self.assertEqual(observe(self.kit), (python, json.loads(receipt_bytes)))
        for field in ("sha", "wheel_sha256"):
            receipt.write_bytes(b'{"' + field.encode() + b'":"duplicate",' + receipt_bytes[1:])
            self.assertIsNone(observe(self.kit))
        receipt.write_bytes(receipt_bytes)
        active.touch(mode=0o600)
        active.write_bytes(before)
        guard.chmod(0o600)
        try:
            with self.assertRaisesRegex(RuntimeError, "Unresolved runtime installation"):
                require_no_installation(python)
            self.assertIsNone(observe(self.kit))
        finally:
            guard.chmod(0o700)
        self.assertEqual(active.read_bytes(), before)
        active.unlink()
        guard.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, "Unsafe runtime installation guard"):
            require_no_installation(python)
        self.assertIsNone(observe(self.kit))

    def test_update_preserves_foreign_launcher_and_publishes_reviewed_replacement(self):
        self.bootstrap_ui()
        before = self.launcher.read_bytes()
        self.launcher.write_bytes(b"foreign launcher\n")
        target = self.next_main()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.launcher.read_bytes(), b"foreign launcher\n")
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        self.launcher.write_bytes(before)
        with (self.staging / "tools/launcher.py").open("ab") as source:
            source.write(b"\n# A reviewed launcher transition.\n")
        target = self.next_main()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.launcher.read_bytes(), (self.staging / "tools/launcher.py").read_bytes())
        self.assertNotEqual(self.launcher.read_bytes(), before)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)
        result = subprocess.run([self.launcher, "--list"], env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_entry_dispatches_bridge_with_exact_consent_and_preserves_pending_id(self):
        commands = self.home / "maintenance-commands"
        ident = "1" * 64
        provider = self.staging / "tools/provider_setup.py"
        with provider.open("a") as stream:
            stream.write(f"""

def bridge_runtime(root):
    return root / "local-bridge/.venv/bin/python"

def bridge_local(root, instance, *args, python=None):
    import json
    assert root == Path({str(self.kit)!r})
    assert instance == Path({str(self.home / '.project-os-bridge')!r})
    log = Path({str(commands)!r})
    previous = log.read_text() if log.exists() else ""
    with log.open("a") as stream:
        stream.write(json.dumps(args) + "\\n")
    if args == ("update-status",):
        assert python is None
        return 0, {{"state": "ACCEPTED", "id": {ident!r}}} if "update-apply" in previous else {{"state": "NOT_FOUND"}}
    assert python == root / "local-bridge/.venv/bin/python"
    if args == ("update-info",):
        return 0, {{"state": "available", "expected_sha": "2" * 40, "target_sha": "3" * 40,
                   "wheel_sha256": "4" * 64, "ci_run_id": 42, "after": "none", "request_id": {ident!r}}}
    assert args == ("update-apply", "2" * 40, "3" * 40, "4" * 64, "42", "none")
    return 0, {{"state": "ACCEPTED", "id": {ident!r}}}
""")
        current = self.next_main()
        self.bootstrap_ui()
        (self.kit / "local-bridge/.venv").mkdir(mode=0o700)
        (self.home / ".project-os-bridge").mkdir(mode=0o700)
        self.set_evidence(offline=True)  # Bridge must not fall back to the public API.
        cancelled = self.install(reply="n")
        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertNotIn("update-apply", commands.read_text())
        accepted = self.install()
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn("ACCEPTED · " + ident, accepted.stdout)
        blocked = self.install()
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("update-status " + ident, blocked.stderr)
        self.assertEqual(commands.read_text().count("update-apply"), 1)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), current)

    def test_ui_lock_update_keeps_running_environment_on_dependency_failure(self):
        self.bootstrap_ui()
        previous, = (self.kit / ".venv").glob("*/bin/python")
        replacement = wheel(self.wheels, version="3.1.0")
        approved = replacement.read_bytes()
        lock = self.staging / "tools/requirements-ui.lock"
        lock.write_text(f"prompt-toolkit==3.1.0 --hash=sha256:{hashlib.sha256(approved).hexdigest()}\n")
        target = self.next_main()
        wheel(self.wheels, version="3.1.0", alternative=True)
        before = self.git(self.kit, "show-ref")
        failed = self.install()
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("DO NOT MATCH THE HASHES", failed.stderr)
        self.assertEqual(self.git(self.kit, "show-ref"), before)
        self.assertFalse((self.kit / ".git/project-os-ui-pending").exists())
        self.assertTrue(previous.is_file())
        self.assertEqual(subprocess.run([self.launcher, "--list"], env=self.env, capture_output=True).returncode, 0)

        replacement.write_bytes(approved)
        applied = self.install()
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)
        env = self.kit / ".venv" / hashlib.sha256(lock.read_bytes()).hexdigest()
        reported = subprocess.check_output(
            [env / "bin/python", "-I", "-c", "from importlib.metadata import version; print(version('prompt-toolkit'))"],
            env=self.env, text=True).strip()
        self.assertEqual(reported, "3.1.0")
        self.assertTrue(previous.is_file())

    def test_different_lock_repairs_installed_ui_after_failed_repair(self):
        self.bootstrap_ui()
        base = self.kit / ".venv"
        previous, = (path for path in base.iterdir() if path.is_dir())
        package, = previous.glob("lib/python*/site-packages/prompt_toolkit")
        shutil.rmtree(package)
        refs = self.git(self.kit, "show-ref")
        wheel(self.wheels, alternative=True)
        failed = self.install()
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn("DO NOT MATCH THE HASHES", failed.stderr)
        self.assertFalse((previous / ".project-os-v3").exists())

        replacement = wheel(self.wheels, version="3.1.0")
        lock = self.staging / "tools/requirements-ui.lock"
        lock.write_text(f"prompt-toolkit==3.1.0 --hash=sha256:{hashlib.sha256(replacement.read_bytes()).hexdigest()}\n")
        target = self.next_main()
        candidate = base / hashlib.sha256(lock.read_bytes()).hexdigest()
        failed = self.install()
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn("DO NOT MATCH THE HASHES", failed.stderr)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertFalse(candidate.exists())
        self.assertFalse((self.kit / ".git/project-os-ui-pending").exists())

        self.ui_wheel.write_bytes(self.approved_wheel)
        updated = self.install()
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertIn("se reparará el entorno UI instalado", updated.stdout)
        self.assertTrue((previous / ".project-os-v3").is_file())
        self.assertTrue(package.is_dir())
        self.assertTrue((candidate / ".project-os-v3").is_file())
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), target)
        self.check_prompt(target)

    def test_bridge_prepare_ui_repairs_installed_import_before_another_lock(self):
        self.bootstrap_ui()
        base = self.kit / ".venv"
        previous, = (path for path in base.iterdir() if path.is_dir())
        package, = previous.glob("lib/python*/site-packages/prompt_toolkit")
        shutil.rmtree(package)
        replacement = wheel(self.wheels, version="3.1.0")
        lock = self.staging / "tools/requirements-ui.lock"
        lock.write_text(f"prompt-toolkit==3.1.0 --hash=sha256:{hashlib.sha256(replacement.read_bytes()).hexdigest()}\n")
        target = self.next_main()
        self.git(self.kit, "fetch", "--no-write-fetch-head", str(self.remote), target)
        bridge = self.kit / "local-bridge/.venv"
        bridge.mkdir(mode=0o700)
        receipt = bridge / ".project-os-bridge-install.json"
        receipt.write_text(json.dumps({"sha": self.sha, "wheel_sha256": "a" * 64}))
        receipt.chmod(0o600)
        refs = self.git(self.kit, "show-ref")

        # Exercise the native preflight consumer after its CI and consent checks.
        code = """
import sys
from pathlib import Path
from runpy import run_path
source, current, target = sys.argv[1:]
kit = Path.home() / '.local/share/luchtar'
service = run_path(str(kit / source))['Maintenance'](Path.home() / '.project-os-bridge', kit)
service.prepare_ui(current, target)
"""
        result = subprocess.run(["/usr/bin/python3", "-I", "-B", "-c", code,
                                 str(PACKAGE / "maintenance.py"), self.sha, target],
                                env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(package.is_dir())
        candidate = base / hashlib.sha256(lock.read_bytes()).hexdigest()
        self.assertTrue((candidate / ".project-os-v3").is_file())
        self.assertEqual(self.git(self.kit, "show-ref"), refs)

    def test_startup_only_offers_an_eligible_update(self):
        self.bootstrap_ui()
        install = run_path(str(self.kit / POLICY))["install"]
        confirm = Mock(return_value=False)
        with patch.dict(os.environ, self.env):
            self.assertFalse(install(confirm, startup=True))  # current
            target = self.next_main()
            for failure in ({"conclusion": "failure"}, {"offline": True}):
                self.set_evidence(**failure)
                self.assertFalse(install(confirm, startup=True))
            confirm.assert_not_called()
            offline = self.install(menu="home")
            self.assertEqual(offline.returncode, 0, offline.stderr)
            self.assertIn("fixture TUI", offline.stdout)
            self.set_evidence()
            self.assertFalse(install(confirm, startup=True))
            confirm.assert_called_once()
            self.assertIn("Revisión " + target, confirm.call_args.args[1])
            self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
            self.assertIn("fixture TUI", self.install(menu="home").stdout)
            confirm.return_value = True
            self.assertTrue(install(confirm, startup=True))
            self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)

    def test_restore_missing_launcher_without_journal(self):
        self.bootstrap_ui()
        entry = run_path(str(ROOT / "tools/wsl.py"), init_globals={"POLICY": (ROOT / POLICY).read_bytes()})
        launcher = entry["launcher"]
        expected = self.launcher.read_bytes()
        self.launcher.unlink()
        self.set_evidence(offline=True)
        refs = self.git(self.kit, "show-ref")
        with patch.dict(os.environ, self.env), patch("sys.stdin.isatty", return_value=True):
            with patch("builtins.input", return_value="n"), self.assertRaisesRegex(SystemExit, "cancelada"):
                launcher()
            self.assertFalse(self.launcher.exists())
            def conflict(_):
                with self.assertRaises(BlockingIOError), run_path(str(ROOT / POLICY))["installation_lock"](self.kit):
                    self.fail("restoration prompt without lock")
                self.launcher.symlink_to(self.home / "foreign")
                return "s"
            with patch("builtins.input", conflict), self.assertRaisesRegex(SystemExit, "Cambió"):
                launcher()
            self.assertTrue(self.launcher.is_symlink())
            self.assertEqual(self.launcher.readlink(), self.home / "foreign")
            self.launcher.unlink()
            self.git(self.kit, "remote", "set-url", "origin", "foreign")
            with self.assertRaisesRegex(SystemExit, "origen"):
                launcher()
            self.git(self.kit, "remote", "set-url", "origin", ORIGIN)
            integrated = "refs/project-os/integrated-main-v1"
            later = self.git(self.kit, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                             "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "later")
            self.git(self.kit, "update-ref", integrated, later)
            with self.assertRaisesRegex(SystemExit, "refs difieren"):
                launcher()
            self.git(self.kit, "update-ref", integrated, self.sha)
            self.assertFalse(self.launcher.exists())
            with patch("builtins.input", return_value="s") as consent:
                self.assertEqual(launcher(), (self.launcher, expected))
                self.assertEqual(launcher(), (self.launcher, expected))
                consent.assert_called_once()
            self.assertEqual(self.launcher.stat().st_mode & 0o777, 0o700)
            self.assertEqual(self.git(self.kit, "show-ref"), refs)
            self.assertIn("fixture TUI", self.install(menu="home").stdout)

    def test_noop_preserves_refs_launcher_profile_and_ui(self):
        self.bootstrap_ui()
        target = self.next_main()
        updated = self.install()
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), self.sha)
        observed = [self.launcher, self.home / ".bashrc", self.home / ".profile",
                    self.kit / ".venv/.project-os-v3", self.kit / ".git/logs/refs/project-os/installed-v1"]
        before = {file: (file.stat().st_ino, file.stat().st_mtime_ns, file.read_bytes()) for file in observed}
        refs = self.git(self.kit, "show-ref")
        self.set_evidence(conclusion="failure")
        result = self.install(reply="n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("al día", result.stdout)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertEqual({file: (file.stat().st_ino, file.stat().st_mtime_ns, file.read_bytes())
                          for file in observed}, before)

    def test_foreign_venv_is_preserved_without_execution(self):
        self.bootstrap_ui()
        shutil.rmtree(self.kit / ".venv")
        rogue = self.kit / ".venv/bin/python"
        rogue.parent.mkdir(mode=0o700, parents=True)
        rogue.parent.parent.chmod(0o700)
        sentinel = self.home / "rogue-executed"
        rogue.write_text(f'#!/bin/sh\ntouch "{sentinel}"\n')
        rogue.chmod(0o700)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Falta el entorno UI acreditado", result.stderr)
        self.assertFalse(sentinel.exists())
        self.assertTrue(rogue.exists())

    def test_root_venv_marker_and_python_cannot_replace_the_locked_environment(self):
        self.bootstrap_ui()
        base = self.kit / ".venv"
        env, = (path for path in base.iterdir() if path.is_dir())
        shutil.rmtree(env)
        (base / "bin").mkdir(mode=0o700)
        (base / "bin/python").symlink_to("/usr/bin/python3")
        result = subprocess.run([self.launcher, "--list"], env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Falta el entorno UI acreditado", result.stderr)
        self.assertFalse(env.exists())
        self.assertTrue((base / ".project-os-v3").is_file())
        self.assertTrue((base / "bin/python").is_symlink())

    def test_previous_administrative_source_requires_integrated_push_and_exact_bytes(self):
        policy = run_path(str(ROOT / POLICY))
        previous, current = "a" * 40, "b" * 40
        repo = {"id": policy["REPO_ID"]}
        run = {"head_sha": previous, "workflow_id": policy["WORKFLOW_ID"], "path": policy["WORKFLOW_PATH"],
               "repository": repo, "head_repository": repo, "head_branch": "main", "event": "push",
               "status": "completed", "conclusion": "success"}
        sources = {"tools/wsl.py": b"#!/usr/bin/python3\n# Supported source\n", policy["POLICY"]: b"verified policy"}
        source = policy["administrative_source"](sources["tools/wsl.py"], sources[policy["POLICY"]])
        official = Mock(side_effect=lambda path, revision: sources[path])
        verify = policy["previous_administrative_source"]
        for altered in ({"event": "pull_request"}, {"head_repository": {"id": 1}},
                        {"status": "in_progress"}, {"conclusion": "failure"}, {"head_sha": current}):
            with self.subTest(altered=altered):
                self.assertFalse(verify(source, current, official,
                                        api=lambda _: {"workflow_runs": [dict(run, **altered)]}))
                official.assert_not_called()
        api = Mock(return_value={"workflow_runs": [run]})
        self.assertFalse(verify(source + b"foreign", current, official, api=api))
        self.assertTrue(verify(source, current, official, api=api))
        code = sources["tools/wsl.py"]
        first, rest = code.split(b"\n", 1)
        legacy = first + b"\nPOLICY = " + repr(sources[policy["POLICY"]]).encode() + b"\n" + rest
        self.assertTrue(verify(legacy, current, official, api=api))
        self.assertEqual([item.args for item in official.call_args_list[-2:]],
                         [("tools/wsl.py", previous), (policy["POLICY"], previous)])

        api.reset_mock()
        official.reset_mock()
        self.assertTrue(verify(source, current, official, api=api, hint=previous))
        self.assertEqual(api.call_count, 1)
        self.assertTrue(api.call_args.args[0].endswith("&head_sha=" + previous))
        self.assertEqual(official.call_count, 2)
        stale = "c" * 40
        api = Mock(side_effect=lambda endpoint: {"workflow_runs": [dict(run, head_sha=stale)]
                    if "&head_sha=" in endpoint else [run]})
        official = Mock(side_effect=lambda path, revision: sources[path] if revision == previous
                        else b"#!/usr/bin/python3\n# Different source\n")
        self.assertTrue(verify(source, current, official, api=api, hint=stale))
        self.assertEqual(api.call_count, 2)
        self.assertEqual(official.call_count, 4)
        api = Mock(return_value={"workflow_runs": [run]})
        official.reset_mock()
        self.assertFalse(verify(source + b"foreign", current, official, api=api, hint=previous))
        self.assertEqual(api.call_count, 2)
        self.assertEqual(official.call_count, 2)

    def test_repair_ui_without_instance_does_not_update_partial_bridge(self):
        self.bootstrap_ui()
        runtime = self.kit / "local-bridge/.venv"
        runtime.mkdir(mode=0o700)
        sentinel = runtime / "fixture"
        sentinel.write_bytes(b"preserved")
        installed, = (self.kit / ".venv").glob("*/lib/python*/site-packages/prompt_toolkit")
        shutil.rmtree(installed)
        self.next_main()
        self.set_evidence(offline=True)
        refs = self.git(self.kit, "show-ref")
        entry = run_path(str(ROOT / "tools/wsl.py"), init_globals={"POLICY": (ROOT / POLICY).read_bytes()})
        with patch.dict(os.environ, self.env), patch("sys.stdin.isatty", return_value=True):
            with patch("builtins.input", return_value="n"), self.assertRaisesRegex(SystemExit, "pendiente"):
                entry["launcher"](repair=True)
            self.assertFalse(installed.exists())
            with patch("builtins.input", return_value="s") as consent:
                self.assertEqual(entry["launcher"](repair=True), (self.launcher, self.launcher.read_bytes()))
                consent.assert_called_once()
        self.assertTrue(installed.is_dir())
        result = self.install(menu="home")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fixture TUI", result.stdout)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertEqual(sentinel.read_bytes(), b"preserved")
        self.assertFalse((self.home / ".project-os-bridge").exists())

    def test_same_lock_import_failure_blocks_noop_and_update_until_repaired(self):
        self.bootstrap_ui()
        env, = (path for path in (self.kit / ".venv").iterdir() if path.is_dir())
        installed, = env.glob("lib/python*/site-packages/prompt_toolkit")
        shutil.rmtree(installed)
        self.assertTrue((env / ".project-os-v3").is_file())
        self.assertTrue((env / "bin/python").is_file())
        result = self.install(reply="n")
        self.assertIn("Reparar entorno UI", result.stdout)
        self.assertNotIn("al día", result.stdout)
        self.assertFalse(installed.exists())

        target = self.next_main()
        wheel(self.wheels, alternative=True)
        refs = self.git(self.kit, "show-ref")
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("DO NOT MATCH THE HASHES", result.stderr)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertFalse((self.kit / ".git/project-os-ui-pending").exists())
        self.assertEqual((self.cwd / "AGENTS.md").read_text(), "original\n")

        self.ui_wheel.write_bytes(self.approved_wheel)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), target)
        self.check_prompt(target)
        shutil.rmtree(installed)
        refs = self.git(self.kit, "show-ref")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Entorno UI reparado", result.stdout)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.check_prompt(target)

        marker = env / ".project-os-v3"
        before = (marker.stat().st_ino, marker.stat().st_mtime_ns, marker.read_bytes())
        result = self.install(reply="n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("al día", result.stdout)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertEqual((marker.stat().st_ino, marker.stat().st_mtime_ns, marker.read_bytes()), before)

    def test_selector_uses_older_bridge_receipt_after_distribution_fast_forward(self):
        self.bootstrap_ui()
        next_sha = self.next_main()
        result = self.install()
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
        self.check_prompt(self.sha)
        self.check_prompt(next_sha)

    def test_rejects_foreign_destination_and_lexical_alias(self):
        self.kit.mkdir(parents=True)
        sentinel = self.kit / "keep"
        sentinel.write_text("foreign\n")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sentinel.read_text(), "foreign\n")
        shutil.rmtree(self.kit)
        self.kit.symlink_to(self.cwd, target_is_directory=True)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertTrue(self.kit.is_symlink())
        self.assertFalse(self.launcher.exists())

    def test_initial_bridge_wheel_evidence_is_single_and_exact(self):
        policy = run_path(str(self.staging / POLICY))
        approve = policy["approved_bootstrap"]
        api = Mock(side_effect=policy["canonical_json"])
        self.assertEqual(approve(self.sha, api=api, initial=True), "a" * 64)
        self.assertEqual([item.args[0] for item in api.call_args_list], [
            "actions/runs?head_sha=" + self.sha + "&event=push&branch=main&per_page=100",
            "actions/runs/42/artifacts?per_page=100", "git/ref/heads/main"])
        for failure in ({"status": "in_progress"}, {"conclusion": "failure"},
                        {"event": "pull_request"}, {"expired": True}, {"digest": "invalid"},
                        {"api_main": "f" * 40}, {"offline": True}):
            with self.subTest(failure=failure):
                self.set_evidence(**failure)
                with self.assertRaises(policy["ProjectError"]):
                    approve(self.sha, api=api, initial=True)
        self.set_evidence()
        artifact_endpoint = "actions/runs/42/artifacts?per_page=100"
        wrong = policy["canonical_json"](artifact_endpoint)
        wrong["artifacts"][0]["workflow_run"]["head_sha"] = "f" * 40
        with self.assertRaises(policy["ProjectError"]):
            approve(self.sha, initial=True, api=lambda endpoint:
                    wrong if endpoint == artifact_endpoint else policy["canonical_json"](endpoint))

    def test_approved_initial_is_exact_and_never_authorizes_an_update(self):
        policy = run_path(str(self.staging / POLICY))
        install = policy["install"]
        rejected = Mock(side_effect=AssertionError("unexpected consent"))
        with patch.dict(os.environ, {"HOME": str(self.home)}):
            with self.assertRaises(policy["ProjectError"]):
                install(rejected, expected_revision="f" * 40, initial_approved=True)
            self.assertFalse(self.kit.exists())
            rejected.assert_not_called()
            # Autonomous UI installation still rejects unaccredited CI.
            for failure in ({"status": "in_progress"}, {"conclusion": "failure"}, {"event": "pull_request"}):
                self.set_evidence(**failure)
                with self.assertRaises(policy["ProjectError"]):
                    install(rejected, expected_revision=self.sha, initial_approved=True)
                self.assertFalse(self.kit.exists())
            # The UI is independent of the Bridge wheel receipt.
            self.set_evidence(expired=True, digest="invalid")
            mask = os.umask(0o077)
            try:
                scope = install.__globals__
                original = scope["canonical_json"]
                with patch.dict(scope, {"canonical_json": Mock(side_effect=original),
                                        "check_git_main": Mock(wraps=scope["check_git_main"])}):
                    self.assertEqual(scope["ui_ci_run"](self.sha, None, None), 42)
                    scope["canonical_json"].assert_called_once()
                    self.assertTrue(scope["canonical_json"].call_args.args[0].startswith("actions/runs?"))
                    scope["canonical_json"].reset_mock()
                    with self.assertRaisesRegex(policy["ProjectError"], "fuente administrativa protegida"):
                        install(rejected, source=self.staging, expected_revision=self.sha, initial_approved=True, ci_run=42)
                    # Simulate the already verified root-owned staging of WSL.
                    # No REST is allowed from the operator, and only one final main guard.
                    with patch.dict(scope, {"trusted_stage": Mock(return_value=f"{self.sha}:42".encode("ascii"))}):
                        for sha, run in (("f" * 40, 42), (self.sha, 43)):
                            with self.assertRaisesRegex(policy["ProjectError"], "SHA o CI distinto"):
                                install(rejected, source=self.staging, expected_revision=sha,
                                        initial_approved=True, ci_run=run)
                            self.assertFalse(self.kit.exists())
                        scope["trusted_stage"].reset_mock()
                        self.assertTrue(install(rejected, source=self.staging, expected_revision=self.sha,
                                                initial_approved=True, ci_run=42))
                        scope["trusted_stage"].assert_called_once_with(self.staging)
                    scope["canonical_json"].assert_not_called()
                    scope["check_git_main"].assert_called_once_with(self.kit, self.sha)
            finally:
                os.umask(mask)
            self.assertTrue(self.launcher.is_file())
            rejected.assert_not_called()
            with self.assertRaisesRegex(policy["ProjectError"], "no autoriza"):
                install(rejected, expected_revision=self.sha, initial_approved=True)
            self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
            rejected.assert_not_called()

    def test_protected_ci_snapshot_identity_and_permissions(self):
        policy = run_path(str(ROOT / POLICY))
        check = policy["ui_ci_run"]
        scope = check.__globals__
        stage = Path("/opt/fixture-stage")
        verifier = stage / POLICY
        snapshot = stage / "ci-snapshot"
        identity = f"{self.sha}:42".encode("ascii")
        directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        file = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0, st_nlink=1, st_size=len(identity))
        with (patch.dict(scope, {"__file__": str(verifier)}),
              patch.object(Path, "lstat", lambda path: file if path in (verifier, snapshot) else directory),
              patch.object(Path, "read_bytes", return_value=identity) as read):
            self.assertEqual(check(self.sha, stage, 42), 42)
            read.assert_called_once_with()
            for sha, run in (("f" * 40, 42), (self.sha, 43)):
                with self.assertRaisesRegex(policy["ProjectError"], "SHA o CI distinto"):
                    check(sha, stage, run)
            for field, value in (("st_uid", 1000), ("st_mode", stat.S_IFLNK | 0o777),
                                 ("st_mode", stat.S_IFREG | 0o666), ("st_nlink", 2), ("st_size", 61)):
                def inspect(path):
                    if path == snapshot:
                        return SimpleNamespace(**{**vars(file), field: value})
                    return file if path == verifier else directory
                read.reset_mock()
                with patch.object(Path, "lstat", inspect), self.assertRaisesRegex(policy["ProjectError"], "staging ajena"):
                    check(self.sha, stage, 42)
                read.assert_not_called()

    def test_public_evidence_reports_quota_without_retrying(self):
        policy = run_path(str(ROOT / POLICY))
        for status, headers, message in (
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1797293012"}, "Cuota pública agotada.*1797293012"),
            (429, {"Retry-After": "60"}, "Límite de solicitudes.*60 s"),
            (403, {}, "GitHub HTTP 403\\. Conserva"),
        ):
            error = urllib.error.HTTPError("https://api.github.com/", status, "fixture", headers, None)
            opener = Mock()
            opener.open.side_effect = error
            with patch("urllib.request.build_opener", return_value=opener):
                with self.assertRaisesRegex(policy["ProjectError"], message):
                    policy["canonical_main"]()
            opener.open.assert_called_once()

    def test_unintegrated_official_blob_is_rejected_before_execution(self):
        sentinel = self.home / "unintegrated-verifier"
        with (self.staging / POLICY).open("a") as stream:
            stream.write(f"\nPath({str(sentinel)!r}).touch()\n")
        revision = self.commit(self.staging, "unintegrated policy")
        self.git(self.staging, "push", "-q", str(self.remote), "HEAD:next")
        self.git(self.clone, "fetch", str(self.remote), "next")
        self.git(self.clone, "checkout", "--detach", revision)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No se pudo acreditar el verificador", result.stderr)
        self.assertFalse(sentinel.exists())
        self.assertFalse(self.kit.exists())

    def test_source_verifier_tampering_is_rejected_before_execution(self):
        sentinel = self.home / "uncredited-verifier"
        with (self.clone / POLICY).open("a") as stream:
            stream.write(f"\nPath({str(sentinel)!r}).touch()\n")
        result = self.install()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no coincide con el acreditado", result.stderr)
        self.assertFalse(sentinel.exists())
        self.assertFalse(self.kit.exists())

    def test_clean_install_ignores_unrelated_clone_with_packed_receipt(self):
        self.git(self.clone, "update-ref", "refs/project-os/installed-v1", self.sha)
        self.git(self.clone, "pack-refs", "--all")
        packed = self.clone / ".git/packed-refs"
        before = packed.read_bytes()
        self.bootstrap_ui()
        self.assertEqual(packed.read_bytes(), before)

    def test_rejects_symlink_and_writable_distribution_parents(self):
        local = self.home / ".local"
        local.mkdir()
        share = self.kit.parent
        share.symlink_to(self.cwd, target_is_directory=True)
        result = self.install()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(share.is_symlink())
        self.assertFalse((self.cwd / self.kit.name).exists())
        share.unlink()
        share.mkdir()
        share.chmod(0o777)
        result = self.install()
        self.assertEqual(result.returncode, 1)
        self.assertIn("ajena o insegura", result.stderr)
        self.assertEqual(share.stat().st_mode & 0o777, 0o777)
        self.assertFalse(self.kit.exists())
        self.assertFalse(self.launcher.exists())

    def test_rejects_unaccredited_ci_and_main_move_before_final_publication(self):
        candidate = self.next_main(publish=False)
        for evidence in ({"status": "in_progress"}, {"conclusion": "failure"},
                         {"event": "pull_request"}, {"offline": True}, {"api_main": candidate}):
            with self.subTest(evidence=evidence):
                self.set_evidence(**evidence)
                self.assertNotEqual(self.install().returncode, 0)
                self.assertFalse(self.kit.exists())
                self.assertFalse(self.launcher.exists())
        self.set_evidence(move_to=candidate)
        result = self.install()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("main cambió", result.stderr)
        self.assertFalse(self.launcher.exists())
        pending = self.kit / ".git/project-os-ui-pending"
        journal = pending.read_bytes()
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), self.sha)
        self.remote.rename(self.home / "offline")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(pending.read_bytes(), journal)
        self.assertFalse(self.launcher.exists())

    def test_command_collision_and_technical_help(self):
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_bytes(b"foreign command")
        self.launcher.chmod(0o700)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.launcher.read_bytes(), b"foreign command")
        self.assertFalse(self.kit.exists())
        self.launcher.unlink()
        self.bootstrap_ui()
        help_text = subprocess.check_output([self.launcher, "--help"], env=self.env, text=True)
        self.assertIn("usage: luchtar ", help_text)
        for command in ("integrations", "infisical", "netlify", "cloudflare", "bridge-local"):
            self.assertIn("luchtar " + command, " ".join(help_text.split()))

    def test_launcher_symlink_preserved(self):
        self.launcher.parent.mkdir(parents=True)
        foreign = self.home / "foreign"
        foreign.write_text("keep")
        self.launcher.symlink_to(foreign)
        result = self.install()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual(foreign.read_text(), "keep")
        self.assertTrue(self.launcher.is_symlink())

    def test_retry_failed_dependency_from_source_clone(self):
        alternate = self.home / "alternative-wheels"
        alternate.mkdir()
        self.env["PIP_FIND_LINKS"] = alternate.as_uri()
        self.env["PIP_REQUIRE_HASHES"] = "false"
        self.env["PIP_CONFIG_FILE"] = str(self.home / "pip.conf")
        Path(self.env["PIP_CONFIG_FILE"]).write_text(f"[global]\nfind-links = {alternate.as_uri()}\n")
        wheel(self.wheels, alternative=True)
        # The exact approved bytes are available only from an inherited override.
        (alternate / self.ui_wheel.name).write_bytes(self.approved_wheel)
        initial = self.install()
        self.assertNotEqual(initial.returncode, 0)
        self.assertIn("DO NOT MATCH THE HASHES", initial.stderr)
        self.assertIn("consulta la recuperación local", initial.stderr)
        self.assertFalse(self.launcher.exists())
        pending = self.kit / ".git/project-os-ui-pending"
        self.assertTrue(pending.is_file())
        # The pre-release journal used to include an unrelated Bridge digest.
        pending.write_bytes(pending.read_bytes().rstrip(b"\n") + b" " + b"a" * 64 + b"\n")
        self.ui_wheel.write_bytes(self.approved_wheel)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.kit / ".git/project-os-ui-pending").exists())
        self.assertTrue(self.launcher.exists())

    def check_prompt(self, sha):
        out = self.cwd / "prompts"
        out.mkdir(exist_ok=True)
        before = set(out.glob("*.md"))
        result = subprocess.run([self.launcher, "--repo", "codefusion-repo/project-os-v3", "--kit-base", sha,
                                 "--workflow", "implement", "--objective", "Objetivo de fixture",
                                 "--output-dir", out], cwd=self.cwd, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        prompt, = set(out.glob("*.md")) - before
        body = prompt.read_text()
        self.assertIn(sha, body)
        self.assertIn("Objetivo de fixture", body)
        self.assertIn("workflows/implement.md", body)

    def test_binding_and_publication_after_ref_lock(self):
        self.bootstrap_ui()
        self.check_prompt(self.sha)
        old = self.launcher.read_bytes()
        with (self.staging / "tools/launcher.py").open("a") as source:
            source.write("\n# Updated before the installed ref.\n")
        target = self.next_main()
        ref_lock = self.kit / ".git/refs/project-os/installed-v1.lock"
        ref_lock.touch()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), self.sha)
        self.assertNotEqual(self.launcher.read_bytes(), old)
        instance = self.home / ".project-os-bridge"
        instance.mkdir(mode=0o700)
        (instance / "state").mkdir(mode=0o700)
        status = subprocess.run([self.launcher, "bridge-local", "status"], env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(status.returncode, 0, status.stderr)
        shutil.rmtree(instance)
        blocked = subprocess.run([self.launcher, "--list"], cwd=self.cwd, env=self.env,
                                 text=True, capture_output=True)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertEqual(blocked.stdout, "")
        ref_lock.unlink()
        result = self.install(menu="home")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fixture TUI", result.stdout)
        self.check_prompt(target)
        self.check_prompt(self.sha)

    def test_retires_precommit_attempt_and_restores_installed_ui_when_main_moves(self):
        self.bootstrap_ui()
        old = self.launcher.read_bytes()
        with (self.staging / "tools/launcher.py").open("a") as source:
            source.write("\n# Updated before the installed ref.\n")
        sentinel = self.home / "candidate-ui-executed"
        ui = self.staging / PACKAGE / "distribution_ui.py"
        with ui.open("a") as source:
            source.write(f"Path({str(sentinel)!r}).touch()\n")
        target = self.next_main()
        ref_lock = self.kit / ".git/refs/project-os/installed-v1.lock"
        ref_lock.touch()
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), self.sha)
        self.assertNotEqual(self.launcher.read_bytes(), old)
        self.assertTrue(sentinel.is_file())
        sentinel.unlink()
        pending = self.kit / ".git/project-os-ui-pending"
        attempt = pending.read_bytes()
        ref_lock.unlink()
        latest = self.next_main()

        candidate_launcher = self.launcher.read_bytes()
        self.launcher.write_bytes(b"foreign launcher\n")
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.launcher.read_bytes(), b"foreign launcher\n")
        self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), target)
        self.assertEqual(pending.read_bytes(), attempt)
        self.launcher.write_bytes(candidate_launcher)

        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        for ref in ("HEAD", "refs/project-os/installed-v1", "refs/project-os/integrated-main-v1"):
            self.assertEqual(self.git(self.kit, "rev-parse", ref), self.sha)
        self.assertEqual(self.launcher.read_bytes(), old)
        self.assertFalse(pending.exists())
        retired = pending.with_name("project-os-ui-retired-" + target)
        self.assertEqual(retired.read_bytes(), attempt)
        self.assertFalse(sentinel.exists())
        self.check_prompt(self.sha)

        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), latest)
        self.assertEqual(retired.read_bytes(), attempt)
        self.check_prompt(latest)

    def test_retires_failed_ci_precommit_attempt_after_main_ref_lock(self):
        self.bootstrap_ui()
        old_launcher = self.launcher.read_bytes()
        with (self.staging / "tools/launcher.py").open("a") as source:
            source.write("\n# Candidate launcher.\n")
        sentinel = self.home / "candidate-ui-executed"
        with (self.staging / PACKAGE / "distribution_ui.py").open("a") as source:
            source.write(f"Path({str(sentinel)!r}).touch()\n")
        target = self.next_main()
        installed_lock = self.kit / ".git/refs/project-os/installed-v1.lock"
        installed_lock.touch()
        cut = self.install()
        self.assertEqual(cut.returncode, 1, cut.stderr)
        installed_lock.unlink()
        sentinel.unlink()
        pending = self.kit / ".git/project-os-ui-pending"
        journal = pending.read_bytes()
        refs = self.git(self.kit, "show-ref")

        self.set_evidence(conclusion="failure")
        declined = self.install(reply="n", menu="home")
        self.assertEqual(declined.returncode, 0, declined.stderr)
        self.assertIn("CI integrado pendiente", declined.stdout)
        self.assertIn("Retirar actualización interrumpida", declined.stdout)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertEqual(pending.read_bytes(), journal)
        self.set_evidence(offline=True)
        offline = self.install(reply="n", menu="home")
        self.assertEqual(offline.returncode, 0, offline.stderr)
        self.assertIn("Retirar actualización interrumpida", offline.stdout)
        self.assertNotIn("fixture TUI", offline.stdout)
        self.assertEqual(pending.read_bytes(), journal)
        self.set_evidence(conclusion="failure")

        main_lock = self.kit / ".git/refs/heads/main.lock"
        main_lock.touch()
        interrupted = self.install(menu="home")
        self.assertEqual(interrupted.returncode, 1, interrupted.stderr)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        self.assertEqual(pending.read_bytes(), journal)
        self.assertEqual(self.git(self.kit, "diff", "--cached", "--name-only", self.sha), "")
        self.assertNotEqual(self.git(self.kit, "diff", "--cached", "--name-only", target), "")
        main_lock.unlink()

        tracked = self.kit / "tools/launcher.py"
        untracked = self.kit / "foreign.txt"
        for path, contents in ((tracked, old_launcher + b"\n# Local edit.\n"), (untracked, b"untracked\n")):
            path.write_bytes(contents)
            rejected = self.install()
            self.assertEqual(rejected.returncode, 1, rejected.stderr)
            self.assertIn("checkout limpio", rejected.stderr)
            self.assertEqual(path.read_bytes(), contents)
            self.assertEqual(pending.read_bytes(), journal)
            self.assertEqual(self.git(self.kit, "show-ref"), refs)
            if path == tracked:
                path.write_bytes(old_launcher)
            else:
                path.unlink()

        recovered = self.install(menu="home")
        self.assertIn("fixture TUI", recovered.stdout)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertIn("Publicación previa restaurada", recovered.stdout)
        for ref in ("HEAD", "refs/project-os/installed-v1", "refs/project-os/integrated-main-v1"):
            self.assertEqual(self.git(self.kit, "rev-parse", ref), self.sha)
        self.assertEqual(self.git(self.kit, "status", "--porcelain"), "")
        self.assertEqual(self.launcher.read_bytes(), old_launcher)
        self.assertFalse(pending.exists())
        self.assertEqual(pending.with_name("project-os-ui-retired-" + target).read_bytes(), journal)
        self.check_prompt(self.sha)

        fresh = self.install()
        self.assertEqual(fresh.returncode, 1, fresh.stderr)
        self.assertIn("CI integrado pendiente", fresh.stderr)
        self.assertFalse(sentinel.exists())
        self.assertFalse(pending.exists())

    def test_repeated_retirement_of_same_revision_preserves_journals(self):
        self.bootstrap_ui()
        target = self.next_main()
        pending = self.kit / ".git/project-os-ui-pending"
        archive = pending.with_name("project-os-ui-retired-" + target)
        occupied = archive.with_name(archive.name + "-1")
        installed_lock = self.kit / ".git/refs/project-os/installed-v1.lock"
        journals = []
        for run_id in (42, 43):
            self.set_evidence(run_id=run_id)
            installed_lock.touch()
            try:
                cut = self.install()
            finally:
                installed_lock.unlink()
            self.assertEqual(cut.returncode, 1, cut.stderr)
            journals.append(pending.read_bytes())
            self.assertEqual(journals[-1].splitlines()[1], str(run_id).encode())
            self.set_evidence(offline=True)
            retired = self.install()
            self.assertEqual(retired.returncode, 0, retired.stderr)
            self.assertFalse(pending.exists())
            for ref in ("HEAD", "refs/project-os/installed-v1", "refs/project-os/integrated-main-v1"):
                self.assertEqual(self.git(self.kit, "rev-parse", ref), self.sha)
            self.assertEqual(self.git(self.kit, "status", "--porcelain"), "")
            self.check_prompt(self.sha)
            self.assertEqual(archive.read_bytes(), journals[0])
            if len(journals) == 1:
                # Even a dangling symlink occupies an archive name; never replace it.
                occupied.symlink_to("foreign-archive")
        self.assertNotEqual(*journals)
        self.assertTrue(occupied.is_symlink())
        self.assertEqual(os.readlink(occupied), "foreign-archive")
        self.assertEqual(archive.with_name(archive.name + "-2").read_bytes(), journals[1])

    def test_forward_publication_cut_resumes_or_retires_exact_attempt(self):
        self.bootstrap_ui()
        old_launcher = self.launcher.read_bytes()
        pending = self.kit / ".git/project-os-ui-pending"
        main_lock = self.kit / ".git/refs/heads/main.lock"
        sentinel = self.home / "candidate-ui-executed"
        with (self.staging / PACKAGE / "distribution_ui.py").open("a") as source:
            source.write(f"Path({str(sentinel)!r}).touch()\n")
        previous = self.sha
        # Two directions share the same partial Git boundary. First retire
        # with failed CI, then resume a later eligible revision.
        for failed in (True, False):
            with (self.staging / "tools/launcher.py").open("a") as source:
                source.write(f"\n# Candidate {failed}.\n")
            target = self.next_main()
            self.set_evidence()
            main_lock.touch()
            cut = self.install()
            self.assertEqual(cut.returncode, 1, cut.stderr)
            main_lock.unlink()
            journal = pending.read_bytes()
            refs = self.git(self.kit, "show-ref")
            self.assertEqual(self.git(self.kit, "rev-parse", "HEAD"), previous)
            self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), previous)
            self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/integrated-main-v1"), target)
            self.assertEqual(self.git(self.kit, "diff", "--cached", "--name-only", target), "")
            self.assertNotEqual(self.git(self.kit, "status", "--porcelain"), "")
            self.assertEqual(self.launcher.read_bytes(), old_launcher)
            self.assertTrue(sentinel.is_file())
            sentinel.unlink()

            tracked = self.kit / "tools/launcher.py"
            original = tracked.read_bytes()
            tracked.write_bytes(original + b"# Local edit.\n")
            rejected = self.install()
            self.assertEqual(rejected.returncode, 1, rejected.stderr)
            self.assertIn("checkout limpio", rejected.stderr)
            self.assertEqual(tracked.read_bytes(), original + b"# Local edit.\n")
            self.assertEqual(pending.read_bytes(), journal)
            self.assertEqual(self.git(self.kit, "show-ref"), refs)
            tracked.write_bytes(original)

            self.set_evidence(conclusion="failure" if failed else "success")
            declined = self.install(reply="n")
            self.assertEqual(declined.returncode, 0, declined.stderr)
            self.assertEqual(pending.read_bytes(), journal)
            self.assertEqual(self.git(self.kit, "show-ref"), refs)
            self.assertFalse(sentinel.exists())

            recovered = self.install()
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertFalse(pending.exists())
            expected = previous if failed else target
            for ref in ("HEAD", "refs/project-os/installed-v1", "refs/project-os/integrated-main-v1"):
                self.assertEqual(self.git(self.kit, "rev-parse", ref), expected)
            self.assertEqual(self.git(self.kit, "status", "--porcelain"), "")
            if failed:
                self.assertEqual(pending.with_name("project-os-ui-retired-" + target).read_bytes(), journal)
                self.assertEqual(self.launcher.read_bytes(), old_launcher)
                self.assertFalse(sentinel.exists())
            else:
                self.assertTrue(sentinel.is_file())
            self.check_prompt(expected)

    def test_gate_does_not_run_fetched_module_and_ignores_cwd_executables(self):
        module = self.staging / "tools/project_local.py"
        sentinel = self.home / "module-executed"
        with module.open("a") as stream:
            stream.write(f"\nPath({str(sentinel)!r}).touch()\n")
        candidate_ui = self.home / "candidate-ui-executed"
        with (self.staging / PACKAGE / "distribution_ui.py").open("a") as stream:
            stream.write(f"\nPath({str(candidate_ui)!r}).touch()\n")
        candidate = self.commit(self.staging, "add sentinel")
        self.git(self.staging, "push", "-q", str(self.remote), "HEAD:main")
        evil = self.clone / "python3"
        evil.write_text(f"#!/bin/sh\ntouch {sentinel}\nexit 1\n")
        evil.chmod(0o700)
        self.env["PATH"] = ".:" + self.env["PATH"]
        self.set_evidence(conclusion="failure")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(sentinel.exists())
        self.assertFalse(candidate_ui.exists())
        self.assertFalse(self.kit.exists())
        self.set_evidence()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.check_prompt(candidate)
        self.assertTrue(sentinel.exists())
        self.assertTrue(candidate_ui.exists())

    def test_missing_distribution_marker_never_generates_a_prompt(self):
        self.bootstrap_ui()
        (self.kit / ".venv/.project-os-v3").unlink()
        out = self.cwd / "prompts"
        out.mkdir()
        result = subprocess.run([self.launcher, "--repo", "example/fixture", "--workflow", "continue",
                                 "--output-dir", out], cwd=self.cwd, env=self.env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(out.iterdir()), [])

    def test_installed_inventory_refuses_a_local_descendant_before_provider_import(self):
        self.bootstrap_ui()
        location = self.cwd / "tools"
        location.mkdir()
        (location / "provider_setup.py").write_text("raise SystemExit('workspace code executed')")
        result = subprocess.run([self.launcher, "integrations"], cwd=self.cwd, env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["scope"], "local_metadata")
        self.assertIn("Infisical", data["integrations"])
        self.assertIn("node", data["toolchains"])
        provider = self.kit / "tools/provider_setup.py"
        sentinel = self.home / "unverified-provider"
        with provider.open("a") as stream:
            stream.write(f"\nPath({str(sentinel)!r}).touch()\n")
        self.commit(self.kit, "unmanaged local descendant")
        result = subprocess.run([self.launcher, "integrations"], cwd=self.cwd, env=self.env,
                                text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(sentinel.exists())
        self.assertEqual(result.stdout, "")

    def test_launcher_rejects_unbound_helper_and_selector_before_execution(self):
        self.bootstrap_ui()
        sentinel = self.home / "unverified-entry"
        for name, args in (("project_local.py", ["--providers", "terminal"]),
                           ("select.py", ["--list"])):
            path = self.kit / "tools" / name
            before = path.read_bytes()
            path.write_bytes(f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n".encode())
            result = subprocess.run([self.launcher, *args], cwd=self.cwd, env=self.env,
                                    text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(sentinel.exists())
            path.write_bytes(before)

    def test_local_recovery_uses_bound_blobs_when_checkout_is_unbound(self):
        self.bootstrap_ui()
        instance = self.home / ".project-os-bridge"
        instance.mkdir(mode=0o700)
        (instance / "state").mkdir(mode=0o700)
        marker = instance / "state/allow-browser"
        marker.touch(mode=0o600)
        # HEAD is not the installed ref and the worktree source is malicious.
        source = self.kit / "local-bridge/src/project_os_bridge/admin.py"
        source.write_text("raise AssertionError('worktree source executed')\n")
        self.commit(self.kit, "unbound")
        result = subprocess.run([self.launcher, "bridge-local", "status"], env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["browser_marker"])
        result = subprocess.run([self.launcher, "bridge-local", "disconnect"], env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["browser_revoked"])
        self.assertFalse(marker.exists())
        marker.touch(mode=0o600)
        result = subprocess.run([self.launcher, "bridge-local", "stop"], env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)  # The fixture has no prepared unit.
        self.assertTrue(json.loads(result.stdout)["browser_revoked"])
        self.assertFalse(marker.exists())
        self.assertNotEqual(subprocess.run([self.launcher, "--list"], env=self.env,
                                          capture_output=True).returncode, 0)

    def test_launcher_reconciles_cut_after_managed_ref_even_if_main_moves(self):
        self.bootstrap_ui()
        target = self.next_main()
        before = self.launcher.stat()
        self.cut.touch()
        result = self.install()
        self.assertEqual(result.returncode, -9, result.stderr)
        pending = self.kit / ".git/project-os-ui-pending"
        self.assertTrue(pending.exists())
        self.assertEqual(self.git(self.kit, "rev-parse", "refs/project-os/installed-v1"), target)
        self.assertEqual(self.launcher.stat().st_ino, before.st_ino)
        self.assertEqual(self.launcher.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertNotEqual(subprocess.run([self.launcher, "--list"], env=self.env,
                                          capture_output=True).returncode, 0)
        journal = pending.read_bytes()
        incomplete = journal.splitlines(keepends=True)[0]
        pending.write_bytes(incomplete)
        refs = self.git(self.kit, "show-ref")
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Evidencia inválida o incompleta", result.stderr)
        self.assertEqual(pending.read_bytes(), incomplete)
        self.assertEqual(self.git(self.kit, "show-ref"), refs)
        pending.write_bytes(journal)
        self.next_main()
        self.set_evidence(offline=True)
        result = self.install(menu="home")
        self.assertIn("Publicación de la distribución confirmada", result.stdout)
        self.assertIn("fixture TUI", result.stdout)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(pending.exists())
        self.assertEqual(self.launcher.stat().st_mode & 0o777, 0o700)
        self.check_prompt(target)

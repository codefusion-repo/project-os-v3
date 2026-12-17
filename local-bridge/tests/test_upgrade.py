import hashlib
import importlib.util
import json
import os
import shutil
import sys
import signal
import time
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from project_os_bridge.core import Jobs
from project_os_bridge import admin, maintenance as m

spec = importlib.util.spec_from_file_location(
    "upgrade", Path(__file__).resolve().parents[1] / "scripts/upgrade.py")
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.kit = self.home / ".local/share/luchtar"
        self.kit.mkdir(mode=0o700, parents=True)
        self.bridge = self.kit / "local-bridge"
        self.bridge.mkdir(mode=0o700)
        self.venv = self.bridge / ".venv"
        self.backup = self.bridge / upgrade.BACKUP
        self.sha = "1" * 40
        self.wheel = "2" * 64
        self.make_venv(self.venv, "old")
        self.old_sha = "3" * 40
        self.old_wheel = "4" * 64
        self.write_receipt(self.venv, self.old_sha, self.old_wheel)
        self.guard = self.bridge / upgrade.GUARD
        self.guard.mkdir(mode=0o700)
        self.active = self.guard / upgrade.ACTIVE
        self.bound = self.venv / "bin/python"
        self.compatibility = self.enterContext(patch.object(upgrade, "require_production_revision",
                                                             wraps=upgrade.require_production_revision))
        self.compatibility.side_effect = lambda *args: None

    def make_venv(self, path, label):
        path.mkdir(mode=0o700)
        (path / "bin").mkdir(mode=0o700)
        (path / "bin/python").touch(mode=0o700)
        (path / "pyvenv.cfg").touch(mode=0o600)
        (path / "identity").write_text(label)

    def write_receipt(self, path, sha, wheel):
        receipt = path / upgrade.RECEIPT
        receipt.touch(mode=0o600)
        receipt.write_text(json.dumps({"sha": sha, "wheel_sha256": wheel}))

    def candidate(self, kit, sha, wheel, active, tx, fds):
        self.assertEqual((sha, wheel), (self.sha, self.wheel))
        self.assertFalse(self.venv.exists())
        self.assertEqual((self.backup / "previous/identity").read_text(), "old")
        self.make_venv(self.venv, "new")
        self.write_receipt(self.venv, sha, wheel)

    def replace(self, run):
        with upgrade.checkout_guard(self.kit) as (guard, fd):
            upgrade.replace(self.kit, self.sha, self.wheel, guard, (fd,),
                            self.bound, self.old_sha, self.old_wheel, run=run)

    def restore(self):
        with upgrade.checkout_guard(self.kit):
            return upgrade.restore(self.venv, self.backup, self.active, self.sha, self.bound)

    def test_direct_install_requires_managed_main_ci_digest_and_live_git(self):
        kit = self.kit
        reviewed = Mock(return_value=self.wheel)
        binding = Mock(return_value=self.sha)
        ref = f"{self.sha}\trefs/heads/main"
        with (patch.object(Path, "home", return_value=self.home),
              patch.object(upgrade, "run_path", return_value={"approved_bootstrap": reviewed,
                                                            "managed_revision": binding}),
              patch.object(upgrade, "git", side_effect=lambda _kit, op, *_args: ref if op == "ls-remote" else "")):
            with self.assertRaisesRegex(ValueError, "upgrade requires its exact digest"):
                upgrade.approved_direct_install(kit, self.sha, None, initial=False)
            with self.assertRaisesRegex(ValueError, "Initial install selects the CI wheel"):
                upgrade.approved_direct_install(kit, self.sha, self.wheel, initial=True)
            with self.assertRaisesRegex(PermissionError, "Managed installation required"):
                upgrade.approved_direct_install(self.home / "ordinary-clone", self.sha, None, initial=True)
            reviewed.assert_not_called()
            with self.assertRaisesRegex(ValueError, "Unapproved CI wheel digest"):
                upgrade.approved_direct_install(kit, self.sha, "f" * 64, initial=False)
            ref = f'{"f" * 40}\trefs/heads/main'
            with self.assertRaisesRegex(ValueError, "Main moved"):
                upgrade.approved_direct_install(kit, self.sha, None, initial=True)
            ref = f"{self.sha}\trefs/heads/main"
            reviewed.reset_mock()
            self.assertEqual(upgrade.approved_direct_install(kit, self.sha, None, initial=True), self.wheel)
            reviewed.assert_called_once_with(self.sha)
            binding.return_value = self.old_sha
            with self.assertRaisesRegex(PermissionError, "receipt mismatch"):
                upgrade.approved_direct_install(kit, self.sha, None, initial=True)

    def test_direct_install_retries_exact_initial_journal_with_or_without_partial_venv(self):
        (self.kit / ".git").mkdir(mode=0o700)

        def build(_kit, sha, wheel, active, tx, fds):
            self.assertFalse(self.venv.exists())
            self.assertEqual(upgrade.private_json(active), tx)
            self.assertEqual((sha, wheel, len(fds)), (self.sha, self.wheel, 1))
            with self.assertRaises(BlockingIOError), upgrade.checkout_guard(self.kit):
                self.fail("Build ran outside the checkout guard")
            self.make_venv(self.venv, "completed")
            self.write_receipt(self.venv, sha, wheel)

        def install(digest):
            approved.return_value = digest
            with patch.object(upgrade.sys, "argv", ["upgrade.py", "install", self.sha]):
                upgrade.main()

        with (patch.object(upgrade, "__file__", str(self.bridge / "scripts/upgrade.py")),
              patch.object(upgrade.sys, "prefix", sys.base_prefix),
              patch.object(upgrade, "verify_checkout"),
              patch.object(upgrade, "approved_direct_install") as approved,
              patch.object(upgrade, "build_runner", return_value=build)):
            for partial in (False, True):
                with self.subTest(partial=partial):
                    shutil.rmtree(self.venv)
                    tx = upgrade.new_transaction(self.venv, self.sha, self.wheel)
                    if partial:
                        self.venv.mkdir(mode=0o700)
                        (self.venv / "partial").write_bytes(b"private incomplete build")
                        tx.update(phase="writing", group=os.getpgrp())
                        upgrade.save_json(self.active, tx)
                        with self.assertRaises(SystemExit):
                            install(self.wheel)
                        self.assertTrue((self.venv / "partial").exists())
                        tx["group"] = None
                    upgrade.save_json(self.active, tx)
                    before = self.active.read_bytes()
                    with self.assertRaises(SystemExit):
                        install("a" * 64)
                    self.assertEqual(self.active.read_bytes(), before)
                    self.assertEqual(self.venv.exists(), partial)
                    install(self.wheel)
                    approved.assert_called_with(self.kit, self.sha, None, initial=True)
                    self.assertFalse(self.active.exists())
                    self.assertEqual(upgrade.identity(self.venv)["receipt"],
                                     {"sha": self.sha, "wheel_sha256": self.wheel})
                    archived = list(self.guard.glob("candidate-*"))
                    self.assertEqual(len(archived), int(partial))
                    if partial:
                        self.assertEqual((archived[0] / "partial").read_bytes(), b"private incomplete build")

    def test_initial_retry_after_reboot_publishes_current_boot_before_worker_permit(self):
        shutil.rmtree(self.venv)
        self.venv.mkdir(mode=0o700)
        (self.venv / "partial").write_bytes(b"incomplete before reboot")
        previous_boot = "00000000-0000-0000-0000-000000000001"
        current_boot = "00000000-0000-0000-0000-000000000002"
        old_group, new_group = 123, 456
        child = Mock(pid=new_group, wait=Mock(return_value=0))
        host = dict.fromkeys(upgrade.INTERPRETER_FIELDS)

        def permit(_fd, data):
            self.assertEqual(data, b"Y")
            published = upgrade.private_json(self.active)
            self.assertEqual((published["group"], published["boot"], published["phase"]),
                             (new_group, current_boot, "writing"))
            with self.assertRaisesRegex(RuntimeError, "process group"):
                upgrade.no_writers(published)
            self.make_venv(self.venv, "completed")
            self.write_receipt(self.venv, self.sha, self.wheel)
            return len(data)

        def build(*args):
            upgrade.launch_build(*args, host=host)

        with (patch.object(upgrade, "boot_id", return_value=previous_boot),
              upgrade.checkout_guard(self.kit)):
            tx = upgrade.new_transaction(self.venv, self.sha, self.wheel)
            tx.update(group=old_group, phase="writing")
            upgrade.save_json(self.active, tx)
        with (patch.object(upgrade, "boot_id", return_value=current_boot),
              patch.object(upgrade, "validated_host_python", return_value="/usr/bin/python3"),
              patch.object(upgrade.subprocess, "Popen", return_value=child),
              patch.object(upgrade.os, "killpg", side_effect=[None, ProcessLookupError(), ProcessLookupError()]) as kill,
              patch.object(upgrade.os, "write", side_effect=permit) as release,
              upgrade.checkout_guard(self.kit) as (guard, fd)):
            upgrade.initial_install(self.kit, self.sha, self.wheel, guard, fd, run=build)
        release.assert_called_once()
        child.wait.assert_called_once()
        self.assertEqual([attempt.args for attempt in kill.call_args_list], [(new_group, 0)] * 3)
        self.assertFalse(self.active.exists())
        archived, = self.guard.glob("candidate-*")
        self.assertEqual((archived / "partial").read_bytes(), b"incomplete before reboot")
        upgrade.validate_receipt(self.venv, self.sha, self.wheel)

    def test_archive_validation_detects_changed_prior_interpreter(self):
        self.replace(self.candidate)
        upgrade.validate_backup(self.venv, self.backup, self.bound, None)
        (self.backup / "previous/bin/python").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            upgrade.validate_backup(self.venv, self.backup, self.bound, None)
        self.assertTrue(self.backup.is_dir())

    def test_success_and_explicit_restore_at_original_path(self):
        self.replace(self.candidate)
        self.assertEqual((self.venv / "identity").read_text(), "new")
        self.assertEqual((self.backup / "previous/identity").read_text(), "old")
        self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "old")
        self.assertEqual((self.backup / "candidate/identity").read_text(), "new")


    def test_public_cli_rolls_back_and_rebuilds_same_approved_wheel(self):
        self.public_cli_recovery(legacy=True)

    def test_public_cli_confirms_physical_rollback_before_journal_release(self):
        self.public_cli_recovery(rollback_cut="after_restore")

    def test_public_cli_recovers_rollback_between_renames_by_id(self):
        self.public_cli_recovery(rollback_cut="between_renames")

    def test_public_cli_recovers_durable_rollback_before_first_rename(self):
        self.public_cli_recovery(rollback_cut="before_rename")

    def test_public_cli_recovers_fenced_rollback_after_failed_transition(self):
        self.public_cli_recovery(rollback_cut="before_restore")

    def test_public_cli_releases_verified_failed_production_restore(self):
        self.public_cli_recovery(failed=True)

    def test_public_cli_recovers_process_cut_by_maintenance_id(self):
        self.public_cli_recovery(cut=True)

    def test_public_cli_recovers_fenced_update_with_intact_predecessor(self):
        self.public_cli_recovery(interrupted_stage="fenced")

    def test_public_cli_recovers_after_updated_runtime_fails_readiness(self):
        self.public_cli_recovery(interrupted_stage="starting")

    def test_public_cli_recovers_changed_launcher_before_installed_ref(self):
        self.public_cli_recovery(publication_cut=True)

    def test_superseded_backup_rename_cut_does_not_block_rebuild(self):
        self.replace(self.candidate)
        self.restore()
        old = (self.backup / upgrade.TRANSACTION).read_bytes()
        sync = upgrade.sync_directory

        def interrupted(path):
            if path == self.bridge and not self.backup.exists():
                raise OSError("fixture EIO after archive rename")
            sync(path)

        never_run = Mock()
        with patch.object(upgrade, "sync_directory", side_effect=interrupted):
            with self.assertRaises(OSError):
                self.replace(never_run)
        never_run.assert_not_called()
        self.assertFalse(self.active.exists())
        archive, = self.bridge.glob(upgrade.ARCHIVE_PREFIX + self.sha + "-*")
        self.assertEqual((archive / upgrade.TRANSACTION).read_bytes(), old)
        self.assertEqual((archive / "candidate/identity").read_text(), "new")
        self.assertEqual((self.venv / "identity").read_text(), "old")
        with self.assertRaisesRegex(ValueError, "Released runtime is unverified"):
            upgrade.check_release(self.kit, self.sha, self.guard, self.bound)
        rebuilt = Mock(side_effect=self.candidate)
        self.replace(rebuilt)
        rebuilt.assert_called_once()
        self.assertEqual((archive / upgrade.TRANSACTION).read_bytes(), old)

    def test_reapply_never_runs_partial_candidate_and_preserves_legacy_archives(self):
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        archive.mkdir(mode=0o700)
        (archive / "sentinel").write_text("legacy archive")

        def fail(*args):
            self.make_venv(self.venv, "partial")
            raise subprocess.CalledProcessError(49, ["fixture"])

        for _ in range(2):
            with self.assertRaises(upgrade.InstallFailure):
                self.replace(fail)
        self.replace(self.candidate)
        for archived in self.bridge.glob(upgrade.ARCHIVE_PREFIX + self.sha + "-*"):
            self.assertEqual((archived / "candidate/identity").read_text(), "partial")
        self.assertEqual(len(list(self.bridge.glob(upgrade.ARCHIVE_PREFIX + self.sha + "-*"))), 2)
        self.assertEqual((archive / "sentinel").read_text(), "legacy archive")

    def test_conflicting_backup_and_mount_preserve_current_runtime(self):
        self.replace(self.candidate)
        (self.backup / "candidate").mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "new")
        (self.backup / "candidate").rmdir()
        mountinfo = b"1 2 0:1 / " + os.fsencode(self.backup / "previous/submount") + b" rw - tmpfs tmpfs rw\n"
        with patch("builtins.open", unittest.mock.mock_open(read_data=mountinfo)):
            with self.assertRaisesRegex(RuntimeError, "mount"):
                self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "new")
        self.assertTrue((self.backup / "previous").exists())

    def public_cli_recovery(self, *, failed=False, cut=False, interrupted_stage=None, rollback_cut=None,
                            publication_cut=False, legacy=False):
        # Real CLI parser, Git identity, SQLite and filesystem/locks. Mock only
        # external host state and package building.
        def git(*args):
            return upgrade.git(self.kit, *args)
        git("init", "-q", "-b", "main")
        (self.kit / ".git").chmod(0o700)
        git("config", "user.email", "fixture@example.invalid")
        git("config", "user.name", "fixture")
        git("remote", "add", "origin", upgrade.ORIGIN)
        (self.kit / ".gitignore").write_text(".venv/\n.venv-install.*/\n")
        (self.kit / "tracked").write_text("first")
        source = Path(upgrade.__file__).resolve().parents[2]
        launcher_src = self.kit / "tools/launcher.py"
        launcher_src.parent.mkdir()
        for relative in ("tools/launcher.py", "tools/project_local.py", "tools/requirements-ui.lock",
                         "local-bridge/scripts/upgrade.py",
                         *(f"local-bridge/src/project_os_bridge/{name}.py"
                           for name in ("core", "private_paths", "maintenance_guard", "distribution", "distribution_ui", "maintenance"))):
            dest = self.kit / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / relative, dest)
        base = self.kit / ".venv"
        base.mkdir(mode=0o700)
        ui_env = base / hashlib.sha256((self.kit / "tools/requirements-ui.lock").read_bytes()).hexdigest()
        subprocess.run(["/usr/bin/python3", "-I", "-B", "-m", "venv", "--without-pip", ui_env],
                       check=True, umask=0o077, env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        site, = ui_env.glob("lib/python*/site-packages")
        (site / "prompt_toolkit.py").touch(mode=0o600)
        for directory in (base, ui_env):
            marker = directory / ".project-os-v3"
            marker.touch(mode=0o600)
            marker.write_bytes(b"project-os-v3 isolated environment\n")
        git("add", ".")
        git("commit", "-qm", "first")
        self.old_sha = git("rev-parse", "HEAD")
        self.write_receipt(self.venv, self.old_sha, self.old_wheel)
        git("update-ref", upgrade.INSTALL_REF, self.old_sha)
        git("update-ref", upgrade.INTEGRATED_REF, self.old_sha)
        old_source = launcher_src.read_bytes()
        (self.kit / "tracked").write_text("second")
        if publication_cut:
            with launcher_src.open("a") as stream:
                stream.write("\n# Changed launcher for interrupted publication.\n")
        git("commit", "-qam", "second")
        self.sha = git("rev-parse", "HEAD")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fixture = Path(temp.name).resolve()
        launcher = self.home / ".local/bin" / ("project-os" if legacy else "luchtar")
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(old_source)
        launcher.chmod(0o700)
        old_launcher = (launcher.stat().st_ino, launcher.stat().st_mtime_ns, launcher.read_bytes())
        root = fixture / "instance"
        root.mkdir(mode=0o700)
        # Ignore only host Git markers above the owned fixture.
        host_markers = {parent / ".git" for parent in fixture.parents}
        lexists = os.path.lexists
        for name in ("service", "state"):
            (root / name).mkdir(mode=0o700)
        Jobs(root / "state")
        unit = root / "service" / upgrade.UNIT
        unit.touch(mode=0o600)
        unit.write_text(upgrade.unit_text(root, self.bound))
        loaded = False
        def manager(*args, **kwargs):
            nonlocal loaded
            fenced = unit.read_text() == upgrade.fenced_unit_text(root, self.bound)
            if args == ("daemon-reload",):
                loaded = fenced
                return SimpleNamespace(returncode=0, stdout="")
            self.assertEqual(args[0], "show")
            fields = dict(Id=upgrade.UNIT, LoadState="loaded", FragmentPath=str(unit),
                          DropInPaths="", NeedDaemonReload="no" if loaded == fenced else "yes",
                          ActiveState="inactive", UnitFileState="linked", Job="", MainPID="0",
                          ControlPID="0", RefuseManualStart="yes" if loaded else "no")
            return SimpleNamespace(returncode=0, stdout="\n".join(
                f"{key}={value}" for key, value in fields.items()))
        real_lock = upgrade.lock
        def local_lock(path):
            return real_lock(root / "service/lifecycle.lock" if path.name ==
                             "project-os-bridge-lifecycle.lock" else path)
        builds = []
        def build(kit, sha, wheel, active, tx, fds):
            builds.append(sha)
            self.make_venv(self.venv, sha)
            if failed and sha == self.sha:
                raise subprocess.CalledProcessError(49, ["private-fixture-argument"],
                                                    output="private fixture output")
            self.write_receipt(self.venv, sha, wheel)
        def cli(action, *args):
            head = git("rev-parse", "HEAD")
            with patch.object(upgrade.sys, "argv",
                              ["upgrade.py", action, head, "--root", str(root),
                               "--bound-python", str(self.bound), *args]):
                upgrade.main()
        with patch.object(upgrade, "__file__", str(self.bridge / "scripts/upgrade.py")), \
             patch.object(upgrade.sys, "prefix", sys.base_prefix), \
             patch.object(Path, "home", return_value=self.home), \
             patch.object(os.path, "lexists", side_effect=lambda path:
                          path not in host_markers and lexists(path)), \
             patch.object(upgrade, "systemctl", side_effect=manager), \
             patch.object(upgrade, "lock", side_effect=local_lock), \
             patch.object(upgrade, "approved_direct_install"), \
             patch.object(upgrade, "build_runner", return_value=build):
            installed = m.Maintenance(root, self.kit)
            if publication_cut:
                self.publication_cut_recovery(cli, git, installed, launcher, old_launcher[2])
                self.assertFalse(loaded)
                return
            if failed:
                self.failed_cli_recovery(cli, git, root, unit)
                return
            if cut:
                self.cut_cli_recovery(cli, git, root, unit)
                return
            if interrupted_stage:
                self.stopped_cli_recovery(cli, git, root, unit, builds, interrupted_stage)
                self.assertEqual((launcher.stat().st_ino, launcher.stat().st_mtime_ns, launcher.read_bytes()),
                                 old_launcher)
                self.assertFalse(loaded)
                return
            cli("fence")
            args = ("--expected-wheel", self.wheel, "--previous-sha", self.old_sha,
                    "--previous-wheel", self.old_wheel)
            cli("upgrade", *args)
            cli("release")
            self.assertEqual(git("rev-parse", upgrade.INSTALL_REF), self.sha)
            self.assertEqual(git("rev-parse", upgrade.INTEGRATED_REF), self.sha)
            if legacy:
                m.distribution.publish_public_launcher(self.kit, launcher, self.sha)
                public = launcher.with_name("luchtar")
                self.assertTrue(public.is_symlink())
                self.assertEqual(os.readlink(public), "project-os")
                self.assertEqual(public.read_bytes(), launcher.read_bytes())
            if not rollback_cut:
                self.rollback_preflight(m.Maintenance(root, self.kit), launcher)
            cli("fence")
            before_restore = rollback_cut == "before_restore"
            between = rollback_cut == "between_renames"
            pending_move = between or rollback_cut == "before_rename"
            intact = before_restore
            audit = root / "state/security-audit.jsonl"
            audit.touch(mode=0o600)
            audit.write_bytes(b"fixture audit\n")
            audit_before = (audit.stat().st_ino, audit.read_bytes())
            if intact:
                transaction = self.backup / upgrade.TRANSACTION
                before = {path: (path.stat().st_ino, path.read_bytes()) for path in
                          (audit, transaction, self.venv / upgrade.RECEIPT,
                           self.backup / "previous" / upgrade.RECEIPT)}
            elif pending_move:
                def interrupt(source, destination):
                    if between:
                        source.rename(destination)
                    raise OSError("cut at first rename")
                with patch.object(upgrade, "move", side_effect=interrupt), self.assertRaises(SystemExit):
                    cli("restore")
                self.assertEqual(self.venv.exists(), not between)
                self.assertTrue(self.active.exists())
            elif rollback_cut:
                with (patch.object(upgrade, "finish", side_effect=OSError("cut after physical restore")),
                      self.assertRaises(SystemExit)):
                    cli("restore")
                self.assertTrue(self.active.exists())
            else:
                cli("restore")
                cli("release")
            installed_sha, installed_wheel = ((self.sha, self.wheel) if intact else
                                               (self.old_sha, self.old_wheel))
            prior_path = self.backup / "previous" if pending_move else self.venv
            self.assertEqual(upgrade.identity(prior_path)["receipt"]["sha"], installed_sha)
            self.assertEqual(git("rev-parse", "HEAD"), self.sha)
            if not intact and not pending_move:
                self.assertTrue(installed.verify_launcher(self.sha))
                if rollback_cut:
                    with self.assertRaisesRegex(PermissionError, "Unverified installed revision"):
                        installed.bound_checkout(m.receipt(self.venv))
                else:
                    self.assertEqual(installed.bound_checkout(m.receipt(self.venv)), (self.sha, "main"))
            service = m.Maintenance(root, self.kit)
            ident = "b" * 64
            record = {"request": m.request("rollback", self.sha, self.old_sha, self.old_wheel, None, ident),
                      "previous": {"sha": self.sha, "wheel_sha256": self.wheel},
                      "state": "RUNNING",
                      "stage": "fenced" if before_restore else "restoring" if rollback_cut else "starting",
                      "flags": list(m.FLAGS), "updated_at": "fixture"}
            with service.locked():
                m.save(service.active, record)
                if before_restore:
                    with (patch.object(m, "save", side_effect=OSError("fixture transition cut")),
                          self.assertRaises(m.DiagnosticFailure) as failed_transition):
                        service.transition(record, "RUNNING", "restoring")
                    service.transition(record, "LOCAL_RECOVERY_REQUIRED", "fenced",
                                       failed_transition.exception.diagnostic)
                    diagnostic = service.store / (ident + ".diagnostic.json")
                    before[diagnostic] = (diagnostic.stat().st_ino, diagnostic.read_bytes())
                elif not intact and not pending_move:
                    service.transition(record, "LOCAL_RECOVERY_REQUIRED", record["stage"],
                                       m.failure(record["stage"], RuntimeError("fixture interruption")))
            db = service.state / "jobs.sqlite3"
            journal = db.with_name("jobs.sqlite3-journal")
            jobs = Jobs(service.state, create=False)
            jobs.submit("operator", "false", str(self.kit), "preserved")
            jobs.cancel_queued()
            queue = db.read_bytes()
            with (patch.object(service, "require_dispatch_slot"),
                  patch.object(service, "coordinator", side_effect=lambda _head, *args: cli(*args)),
                  patch.object(service, "lifecycle", side_effect=lambda *_args, **_kw:
                               upgrade.check_unit(root, self.bound)) as lifecycle):
                # Lose a small write before SQLite spills any dirty pages.
                subprocess.run([sys.executable, "-I", "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_spill=OFF")
db.execute("UPDATE jobs SET logs_removed=1")
os._exit(0)
""", str(db)], check=True)
                self.assertTrue(journal.exists())
                jobs.verify_schema()  # Readable without rollback, but still fenced.
                with self.assertRaises(SystemExit):
                    service.recover_local(ident)
                with (patch.object(admin, "exclusive_lifecycle"), patch.object(admin, "unit_path"),
                      patch.object(admin, "operate", return_value={"active": "inactive"})):
                    for _ in range(2):
                        self.assertTrue(admin.withdraw(root, service, stopping=True)["jobs_observed"])
                        self.assertFalse(journal.exists())
                        service.idle_jobs(check_schema=True)
                foreign_wheel = self.old_wheel if intact else self.wheel
                self.write_receipt(prior_path, installed_sha, foreign_wheel)
                with self.assertRaises(SystemExit):
                    service.recover_local(ident)
                self.write_receipt(prior_path, installed_sha, installed_wheel)
                if pending_move:
                    candidate = self.backup / "candidate" if between else self.venv
                    self.write_receipt(candidate, self.sha, self.old_wheel)
                    with self.assertRaises(SystemExit):
                        service.recover_local(ident)
                    self.assertEqual(self.venv.exists(), not between)
                    self.write_receipt(candidate, self.sha, self.wheel)
                self.assertFalse(service.history_path(ident).exists())
                if before_restore:
                    self.active.touch(mode=0o600)
                    with self.assertRaises(SystemExit):
                        service.recover_local(ident)
                    self.active.unlink()
                if intact:
                    with (patch.object(service, "archive_active", side_effect=OSError("fixture archive cut")),
                          self.assertRaisesRegex(OSError, "fixture archive cut")):
                        service.recover_local(ident)
                    self.write_receipt(self.venv, self.old_sha, self.old_wheel)
                    with self.assertRaises((PermissionError, RuntimeError)):
                        service.reconcile_local(ident)
                    self.assertFalse(service.history_path(ident).exists())
                    self.write_receipt(self.venv, installed_sha, installed_wheel)
                    if before_restore:
                        journal.touch(mode=0o600)
                        with self.assertRaises(SystemExit):
                            service.reconcile_local(ident)
                        journal.unlink()
                    result = service.reconcile_local(ident)
                    self.assertEqual(service.recover_local(ident), result)
                    status_checks = 3 if before_restore else 2
                    self.assertEqual(lifecycle.call_args_list, [call("status", active_states=("inactive",))] *
                                     status_checks)
                else:
                    result = service.recover_local(ident)
                    self.assertEqual(service.recover_local(ident), result)
                self.assertEqual((result["id"], result["recovery"]["state"], result["archived"]),
                                 (ident, "LOCAL_READY", True))
            self.assertEqual(db.read_bytes(), queue)
            self.assertEqual((audit.stat().st_ino, audit.read_bytes()), audit_before)
            self.assertFalse(service.enabled())
            self.assertFalse(self.active.exists())
            self.assertEqual(service.lookup(ident)["previous"], record["previous"])
            if intact:
                self.assertEqual(result["diagnostic"]["step"], "restoring")
                self.assertFalse(service.active.exists())
                self.assertFalse((self.backup / "candidate").exists())
                for path, original in before.items():
                    self.assertEqual((path.stat().st_ino, path.read_bytes()), original)
                for ref in ("HEAD", upgrade.INSTALL_REF, upgrade.INTEGRATED_REF):
                    self.assertEqual(git("rev-parse", ref), self.sha)
                self.assertEqual(builds, [self.sha])
                self.assertFalse(loaded)
                return
            self.assertEqual(installed.bound_checkout(m.receipt(self.venv)), (self.sha, "main"))
            saved_candidate = upgrade.identity(self.backup / "candidate")
            cli("fence")
            cli("upgrade", *args)
            cli("release")
            self.assertEqual(builds, [self.sha, self.sha])
            archive, = self.bridge.glob(upgrade.ARCHIVE_PREFIX + self.sha + "-*")
            self.assertEqual(upgrade.identity(archive / "candidate"), saved_candidate)
            self.assertNotEqual(upgrade.identity(self.venv)["ino"], saved_candidate["ino"])
            self.assertEqual((launcher.stat().st_ino, launcher.stat().st_mtime_ns, launcher.read_bytes()),
                             old_launcher)
            if legacy:
                self.assertTrue(public.is_symlink())
                self.assertEqual(public.read_bytes(), launcher.read_bytes())
            self.assertFalse(loaded)

    def rollback_preflight(self, service, launcher):
        m.save(service.root / "service/runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture"})
        for name in (m.FLAG, *m.FLAGS):
            (service.state / name).touch(mode=0o600)

        def blocked(key, step="rollback_identity"):
            with (patch.object(service, "launch"), patch.object(service, "require_dispatch_slot"),
                  patch.object(service, "lifecycle") as lifecycle, patch.object(service, "coordinator") as coordinator):
                request = service.submit("rollback", self.sha, self.old_sha, self.old_wheel, None, key,
                                         authorize=lambda: None)
                self.assertFalse(service.run(request["id"]))
            lifecycle.assert_called_once_with("status")
            coordinator.assert_not_called()
            status = service.status(key)
            self.assertEqual((status["state"], status["stage"], status["diagnostic"]["step"]),
                             ("BLOCKED", "preflight", step))
            self.assertTrue(service.enabled())

        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = service.state / ("jobs.sqlite3" + suffix)
            sidecar.touch(mode=0o600)
            blocked("pending" + suffix, "idle_jobs")
            self.assertTrue(sidecar.exists())
            sidecar.unlink()

        receipt = self.backup / "previous" / upgrade.RECEIPT
        original = receipt.read_bytes()
        receipt.write_bytes(b'{"sha":"duplicate",' + original[1:])
        blocked("invalid-backup")
        receipt.write_bytes(original)
        saved = launcher.rename(launcher.with_name("fixture-saved"))
        blocked("missing-launcher")
        # A dead runner cannot publish the normal preflight failure.
        with (patch.object(service, "launch") as launch, patch.object(service, "require_dispatch_slot"),
              patch.object(service, "preflight", side_effect=SystemExit)):
            ident = service.submit("rollback", self.sha, self.old_sha, self.old_wheel, None,
                                   "preflight-cut", authorize=lambda: None)["id"]
            with self.assertRaises(SystemExit):
                service.run(ident)
            with self.assertRaises((OSError, RuntimeError)):
                service.reconcile_local(ident)
            self.assertEqual(service.current()["state"], "RUNNING")
            saved.rename(launcher)
            self.active.touch(mode=0o600)
            with self.assertRaisesRegex(RuntimeError, "Unresolved runtime installation"):
                service.reconcile_local(ident)
            self.active.unlink()
            result = service.reconcile_local(ident)
            self.assertEqual((result["state"], result["diagnostic"]["step"]), ("BLOCKED", "preflight"))
            self.assertEqual(service.reconcile_local(ident), result)
            self.assertTrue(service.enabled())
            launch.assert_called_once()
        with patch.object(service, "lifecycle"):
            self.assertEqual(service.preflight(service.current()), (self.sha, "main", list(m.FLAGS)))
        for name in (m.FLAG, *m.FLAGS):
            (service.state / name).unlink()

    def publication_cut_recovery(self, cli, git, service, launcher, old_launcher):
        root = service.root
        ident = "d" * 64
        previous = upgrade.identity(self.venv)
        record = {"request": m.request("update", self.old_sha, self.sha, self.wheel, 1, ident),
                  "previous": previous["receipt"], "state": "RUNNING", "stage": "installing",
                  "flags": [m.FLAGS[0]], "updated_at": "fixture"}
        cli("fence")
        with service.locked():
            m.save(service.active, record)
        (service.state / m.FLAG).touch(mode=0o600)
        opt_in = service.state / m.FLAGS[0]
        opt_in.touch(mode=0o600)
        opt_in.write_text(f"maintenance:{ident}\n")
        ref_lock = self.kit / ".git/refs/project-os/installed-v1.lock"
        ref_lock.touch()
        with self.assertRaises(SystemExit) as cut:
            cli("upgrade", "--maintenance-request", ident, "--expected-wheel", self.wheel,
                "--previous-sha", self.old_sha, "--previous-wheel", self.old_wheel)
        self.assertEqual(cut.exception.code, 1)
        candidate = upgrade.identity(self.venv)
        self.assertEqual(candidate["receipt"], {"sha": self.sha, "wheel_sha256": self.wheel})
        self.assertEqual(git("rev-parse", upgrade.INTEGRATED_REF), self.sha)
        self.assertEqual(git("rev-parse", upgrade.INSTALL_REF), self.old_sha)
        self.assertEqual(launcher.read_bytes(), (self.kit / "tools/launcher.py").read_bytes())
        self.assertNotEqual(launcher.read_bytes(), old_launcher)
        ref_lock.unlink()
        opt_in.unlink()

        with (patch.object(service, "require_dispatch_slot"),
              patch.object(service, "coordinator", side_effect=lambda _head, *args: cli(*args)) as coordinator,
              patch.object(service, "lifecycle", side_effect=lambda *_args, **_kw:
                           upgrade.check_unit(root, self.bound))):
            result = service.recover_local(ident)
            self.assertEqual(service.recover_local(ident), result)
            coordinator.assert_called_once_with(self.sha, "recover", "--maintenance-request", ident)
        self.assertEqual((result["id"], result["recovery"]["state"], result["archived"]),
                         (ident, "LOCAL_READY", True))
        self.assertEqual(upgrade.identity(self.venv), previous)
        self.assertEqual(upgrade.identity(self.backup / "candidate"), candidate)
        self.assertEqual(git("rev-parse", "HEAD"), self.old_sha)
        self.assertEqual(git("rev-parse", upgrade.INSTALL_REF), self.old_sha)
        self.assertEqual(git("rev-parse", upgrade.INTEGRATED_REF), self.sha)
        self.assertEqual(launcher.read_bytes(), old_launcher)

    def stopped_cli_recovery(self, cli, git, root, unit, builds, stage):
        service = m.Maintenance(root, self.kit)
        ident = "d" * 64
        previous = upgrade.identity(self.venv)
        record = {"request": m.request("update", self.old_sha, self.sha, self.wheel, 1, ident),
                  "previous": previous["receipt"], "state": "RUNNING", "stage": stage,
                  "flags": list(m.FLAGS), "updated_at": "fixture"}
        cli("fence")
        if stage == "starting":
            cli("upgrade", "--expected-wheel", self.wheel, "--previous-sha", self.old_sha,
                "--previous-wheel", self.old_wheel)
            cli("release")
            candidate = upgrade.identity(self.venv)
            self.assertEqual(candidate["receipt"]["sha"], self.sha)
        audit = service.state / "security-audit.jsonl"
        audit.touch(mode=0o600)
        audit.write_bytes(b"fixture audit\n")
        paths = (audit, service.state / "jobs.sqlite3", service.state / m.FLAG)
        (service.state / m.FLAG).touch(mode=0o600)
        before = {path: (path.stat().st_ino, path.read_bytes()) for path in paths}
        with service.locked():
            m.save(service.active, record)
            if stage == "starting":
                diagnostic = m.failure(stage, RuntimeError("fixture readiness failure"))
                service.transition(record, "LOCAL_RECOVERY_REQUIRED", stage, diagnostic)
            else:
                with (patch.object(m, "save", side_effect=OSError("fixture transition cut")),
                      self.assertRaises(m.DiagnosticFailure) as failed_transition):
                    service.transition(record, "RUNNING", "installing")
                service.transition(record, "LOCAL_RECOVERY_REQUIRED", stage, failed_transition.exception.diagnostic)

        def lifecycle(action, *, active_states):
            self.assertEqual((action, active_states), ("status", ("inactive",)))
            upgrade.check_unit(root, self.bound)

        with (patch.object(service, "require_dispatch_slot"),
              patch.object(service, "coordinator", side_effect=lambda _head, *args: cli(*args)) as coordinator,
              patch.object(service, "lifecycle", side_effect=lifecycle)):
            if stage == "starting":
                pending = service.reconcile_local(ident)
                self.assertTrue(pending["outcome_confirmed"])
                self.assertFalse(pending["archived"])
            result = service.recover_local(ident)
            self.assertEqual(service.recover_local(ident), result)
            self.assertEqual(service.reconcile_local(ident), result)
            coordinator.assert_called_once_with(self.sha, "recover", "--maintenance-request", ident)
        self.assertEqual((result["id"], result["stage"], result["archived"]), (ident, stage, True))
        self.assertEqual(result["recovery"], {"state": "LOCAL_READY", "diagnostic": None})
        self.assertEqual(result["diagnostic"]["step"], "starting" if stage == "starting" else "installing")
        self.assertIsNone(service.current())
        self.assertEqual(service.lookup(ident)["previous"], previous["receipt"])
        self.assertEqual(upgrade.identity(self.venv), previous)
        self.assertEqual(unit.read_text(), upgrade.unit_text(root, self.bound))
        self.assertEqual({path: (path.stat().st_ino, path.read_bytes()) for path in paths}, before)
        self.assertFalse((service.state / m.FLAGS[0]).exists())
        if stage == "starting":
            self.assertEqual(builds, [self.sha])
            self.assertEqual(git("rev-parse", "HEAD"), self.sha)
            self.assertEqual(upgrade.identity(self.backup / "candidate"), candidate)
        else:
            self.assertEqual(builds, [])
            self.assertEqual(git("rev-parse", "HEAD"), self.old_sha)
            self.assertFalse(self.backup.exists())

    def cut_cli_recovery(self, cli, git, root, unit):
        from contextlib import redirect_stderr
        from io import StringIO

        ident = "b" * 64
        store = root / "service/maintenance"
        store.mkdir(mode=0o700)
        record = {"request": {"id": ident, "action": "update", "target_sha": self.sha,
                              "expected_sha": self.old_sha, "wheel_sha256": self.wheel, "ci_run_id": 1},
                  "previous": {"sha": self.old_sha, "wheel_sha256": self.old_wheel},
                  "flags": [upgrade.OPT_INS[0]], "state": "LOCAL_RECOVERY_REQUIRED",
                  "stage": "installing", "updated_at": "fixture"}
        upgrade.save_json(store / upgrade.ACTIVE, record)
        cli("fence")
        # Kill the writer after the physical rename, before its directory
        # sync. The retry uses the durable active record and the same paths.
        pid = os.fork()
        if pid == 0:
            try:
                def cut_after_rename(source, target):
                    source.rename(target)
                    os.kill(os.getpid(), signal.SIGKILL)
                with patch.object(upgrade, "move", side_effect=cut_after_rename):
                    cli("upgrade", "--expected-wheel", self.wheel, "--previous-sha",
                        self.old_sha, "--previous-wheel", self.old_wheel)
            finally:
                os._exit(2)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
        self.assertTrue(self.active.exists())
        self.assertFalse(self.venv.exists())
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            cli("recover", "--maintenance-request", "c" * 64)
        self.assertTrue(self.active.exists())
        for _ in range(2):
            cli("recover", "--maintenance-request", ident)
            self.assertFalse(self.active.exists())
            self.assertEqual(unit.read_text(), upgrade.unit_text(root, self.bound))
            self.assertEqual(upgrade.identity(self.venv)["receipt"], record["previous"])
            self.assertEqual(git("rev-parse", upgrade.INSTALL_REF), self.old_sha)
            self.assertFalse((root / "state" / upgrade.OPT_INS[0]).exists())

    def test_coordinator_rejects_instance_under_polluted_temp_ancestor(self):
        (self.kit / ".git").mkdir()
        root = self.kit / "instance"
        root.mkdir(mode=0o700)
        with self.assertRaisesRegex(PermissionError, "Instance must be outside Git"):
            with upgrade.maintenance(root, self.bound, action="fence"):
                self.fail("Instance admitted under a Git marker")

    def failed_cli_recovery(self, cli, git, root, unit):
        from contextlib import redirect_stderr
        from io import StringIO

        ident = "a" * 64
        request_arg = ("--maintenance-request", ident)
        flags = [upgrade.OPT_INS[0]]
        store = root / "service/maintenance"
        store.mkdir(mode=0o700)
        record = {"request": {"id": ident, "action": "update", "target_sha": self.sha,
                              "expected_sha": self.old_sha, "wheel_sha256": self.wheel, "ci_run_id": 1},
                  "previous": {"sha": self.old_sha, "wheel_sha256": self.old_wheel},
                  "flags": flags, "state": "RUNNING", "stage": "installing", "updated_at": "fixture"}
        marker = root / "state" / flags[0]
        marker.touch(mode=0o600)
        marker.write_text(f"maintenance:{ident}\n")
        authority = root / "state/allow-remote-maintenance"
        authority.touch(mode=0o600)
        upgrade.save_json(store / upgrade.ACTIVE, record)
        cli("fence", *request_arg)
        stderr = StringIO()
        with self.assertRaises(SystemExit), redirect_stderr(stderr):
            cli("upgrade", *request_arg, "--expected-wheel", self.wheel,
                "--previous-sha", self.old_sha, "--previous-wheel", self.old_wheel)
        self.assertIn("BRIDGE_DIAGNOSTIC installer_regressions COMMAND_FAILED 49 restored", stderr.getvalue())
        self.assertNotIn("private", stderr.getvalue())
        record["state"] = "LOCAL_RECOVERY_REQUIRED"
        upgrade.save_json(store / upgrade.ACTIVE, record)
        tx = upgrade.read_json(self.backup / upgrade.TRANSACTION)

        def blocked():
            with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                cli("recover-release", *request_arg)
            self.assertEqual(unit.read_text(), upgrade.fenced_unit_text(root, self.bound))

        upgrade.save_json(self.active, tx)
        blocked()
        self.active.unlink()
        for changed in ({"phase": "restoring"}, {"wheel": "b" * 64}):
            upgrade.save_json(self.backup / upgrade.TRANSACTION, {**tx, **changed})
            blocked()
        upgrade.save_json(self.backup / upgrade.TRANSACTION, tx)
        authority.unlink()
        blocked()
        authority.touch(mode=0o600)
        with patch.object(upgrade, "group_busy", return_value=True):
            blocked()
        jobs = Jobs(root / "state")
        jobs.submit("operator", ["false"], str(root), "fixture")
        with jobs.transaction() as conn:
            conn.execute("UPDATE jobs SET state='INTERRUPTED', cleanup='unconfirmed'")
        blocked()
        with jobs.transaction() as conn:
            conn.execute("UPDATE jobs SET cleanup='confirmed'")
        cli("recover-release", *request_arg)
        self.assertEqual(unit.read_text(), upgrade.unit_text(root, self.bound))

    def test_build_failure_preserves_partial_and_restores(self):
        def fail(*args):
            self.make_venv(self.venv, "partial")
            raise subprocess.CalledProcessError(1, ["fixture"])
        with self.assertRaises(upgrade.InstallFailure) as caught:
            self.replace(fail)
        self.assertEqual(caught.exception.rollback, "restored")
        self.assertIsInstance(caught.exception.cause, subprocess.CalledProcessError)
        self.assertEqual((self.venv / "identity").read_text(), "old")
        self.assertEqual((self.backup / "candidate/identity").read_text(), "partial")

    def test_receipt_mismatch_restores(self):
        def wrong(*args):
            self.candidate(*args)
            (self.venv / upgrade.RECEIPT).write_text("{}")
        with self.assertRaises(upgrade.InstallFailure) as caught:
            self.replace(wrong)
        self.assertEqual(caught.exception.stage, "candidate_validation")
        self.assertEqual((self.venv / "identity").read_text(), "old")

    def test_rollback_conflict_or_symlink_preserves_original(self):
        self.backup.mkdir(mode=0o700)
        run = Mock()
        with self.assertRaises(FileNotFoundError):
            self.replace(run)
        run.assert_not_called()
        self.backup.rmdir()
        self.venv.rename(self.bridge / "other")
        self.venv.symlink_to(self.bridge / "other")
        with self.assertRaises(ValueError):
            self.replace(run)
        self.assertTrue(self.venv.is_symlink())
        self.assertEqual((self.bridge / "other/identity").read_text(), "old")

    def interrupted(self):
        prior = upgrade.prior_identity(self.venv, self.bound, self.old_sha,
                                       self.old_wheel)
        self.backup.mkdir(mode=0o700)
        tx = upgrade.new_transaction(self.venv, self.sha, self.wheel, prior)
        upgrade.save_json(self.active, tx)
        self.venv.rename(self.backup / "previous")

    def test_interrupted_restore_without_candidate(self):
        self.interrupted()
        self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "old")

    def test_interrupted_between_restore_renames(self):
        self.interrupted()
        self.make_venv(self.backup / "candidate", "partial")
        self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "old")
        self.assertEqual((self.backup / "candidate/identity").read_text(), "partial")

    def test_foreign_backup_and_mismatched_receipt_block(self):
        self.interrupted()
        old = self.backup / "previous"
        (old / upgrade.RECEIPT).write_text(json.dumps(
            {"sha": self.sha, "wheel_sha256": self.wheel}))
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(self.venv.exists())
        self.write_receipt(old, self.old_sha, self.old_wheel)
        old.rename(self.backup / "other")
        self.make_venv(old, "foreign")
        self.write_receipt(old, self.old_sha, self.old_wheel)
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(self.venv.exists())

    def test_active_transaction_blocks_new_runtime_start(self):
        from project_os_bridge.maintenance_guard import require_no_installation
        require_no_installation(self.bound)
        self.interrupted()
        with self.assertRaises(RuntimeError):
            require_no_installation(self.bound)
        self.restore()
        require_no_installation(self.bound)

    def test_interpreter_symlink_swap_blocks_restore(self):
        executable = self.venv / "bin/python"
        executable.rename(executable.with_name("python3"))
        executable.symlink_to("python3")
        self.interrupted()
        old = self.backup / "previous"
        self.assertEqual(upgrade.identity(old), upgrade.read_json(self.active)["prior"]["identity"])
        link = old / "bin/python"
        link.unlink()
        alternative = link.with_name("other")
        alternative.write_bytes(b"other interpreter")
        alternative.chmod(0o700)
        link.symlink_to("other")
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(self.venv.exists())

    def test_interpreter_bytes_changed_blocks_restore(self):
        self.interrupted()
        (self.backup / "previous/bin/python").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(self.venv.exists())

    def test_host_interpreter_link_identity_survives_relocation(self):
        # Use a trusted system executable as a byte-identity fixture, not
        # the CI toolcache interpreter (its ancestors may be group writable).
        # The identity check never executes this file.
        path = self.venv / "bin/python"
        path.unlink()
        path.symlink_to(Path("/usr/bin/false").resolve(strict=True))
        self.interrupted()
        self.restore()

    def test_host_preflight_uses_same_strict_parent_policy(self):
        host = self.trusted_host_fixture()
        launcher = host / "python3"
        launcher.symlink_to(Path("/usr/bin/false").resolve(strict=True))
        upgrade.host_interpreter_identity(launcher)
        host.chmod(0o777)
        with self.assertRaisesRegex(PermissionError, "Unsafe host interpreter parent"):
            upgrade.host_interpreter_identity(launcher)
        self.assertFalse(self.active.exists())
        self.assertFalse(self.backup.exists())

    def test_untrusted_host_interpreter_parent_blocks_before_rename(self):
        path = self.venv / "bin/python"
        path.unlink()
        host = self.trusted_host_fixture()
        target = host / "python"
        target.write_bytes(b"fixture")
        target.chmod(0o700)
        path.symlink_to(target)
        upgrade.identity(self.venv)
        host.chmod(0o777)
        with self.assertRaises(PermissionError):
            self.interrupted()
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.active.exists())
        self.assertTrue(self.venv.exists())

    def trusted_host_fixture(self):
        # Use real permissions under a trusted home rather than masking /tmp
        # with a mock. A writable host ancestor must fail the positive control.
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def directory_alias(self):
        shared = self.trusted_host_fixture()
        (shared / "bin").symlink_to("target", target_is_directory=True)
        (shared / "target").symlink_to("/usr/bin", target_is_directory=True)
        return shared, shared / "bin/false"

    def test_lexical_host_parents_and_every_directory_link(self):
        shared, launcher = self.directory_alias()
        observed = upgrade.host_interpreter_identity(launcher)
        self.assertEqual(observed["resolved"], "host:" + str(Path("/usr/bin/false").resolve()))
        self.assertEqual([entry["path"] for entry in observed["links"]][:2],
                         ["host:" + str(shared / "bin"), "host:" + str(shared / "target")])
        shared.chmod(0o777)
        with self.assertRaisesRegex(PermissionError, "Unsafe host interpreter parent"):
            upgrade.host_interpreter_identity(launcher)
        self.assertFalse(self.active.exists())
        self.assertFalse(self.backup.exists())

    def test_directory_alias_cannot_hide_unsafe_destination(self):
        shared, launcher = self.directory_alias()
        destination = self.trusted_host_fixture()
        (destination / "false").symlink_to("/usr/bin/false")
        (shared / "target").unlink()
        (shared / "target").symlink_to(destination, target_is_directory=True)
        upgrade.host_interpreter_identity(launcher)
        destination.chmod(0o777)
        with self.assertRaisesRegex(PermissionError, "Unsafe host interpreter parent"):
            upgrade.host_interpreter_identity(launcher)

    def test_directory_alias_cycle_rejected(self):
        shared, launcher = self.directory_alias()
        (shared / "target").unlink()
        (shared / "target").symlink_to("bin", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Interpreter link cycle"):
            upgrade.host_interpreter_identity(launcher)

    def test_file_link_preserves_directory_requirements(self):
        root = self.trusted_host_fixture()
        launcher = root / "python"
        for target in ("/usr/bin/false/", "/usr/bin/false/.", "/usr/bin/../bin/false"):
            with self.subTest(target=target):
                launcher.symlink_to(target)
                with self.assertRaisesRegex(ValueError, "Unsupported interpreter link traversal"):
                    upgrade.host_interpreter_identity(launcher)
                launcher.unlink()

    def test_directory_and_file_link_budget(self):
        root = self.trusted_host_fixture()
        for i in range(17):
            (root / str(i)).symlink_to(str(i + 1) if i < 16 else "/usr/bin")
        with self.assertRaisesRegex(ValueError, "Interpreter link limit exceeded"):
            upgrade.host_interpreter_identity(root / "0/false")

    def test_unsafe_venv_ancestor_rejected_before_backup(self):
        self.kit.chmod(0o777)
        with self.assertRaisesRegex(PermissionError, "Unsafe host interpreter parent"):
            self.interrupted()
        self.assertFalse(self.active.exists())
        self.assertFalse(self.backup.exists())
        self.assertTrue(self.venv.exists())

    def test_hidden_writable_ancestor_blocks_backup_restore(self):
        shared, launcher = self.directory_alias()
        self.bound.unlink()
        self.bound.symlink_to(launcher)
        self.interrupted()
        shared.chmod(0o777)
        with self.assertRaisesRegex(PermissionError, "Unsafe host interpreter parent"):
            self.restore()
        self.assertFalse(self.venv.exists())
        self.assertTrue((self.backup / "previous").is_dir())
        self.assertTrue(self.active.exists())

    def test_system_directory_alias_and_venv_relocation(self):
        launcher = Path("/bin/false")
        host = upgrade.host_interpreter_identity(launcher)
        self.assertEqual(host["resolved"], "host:" + str(launcher.resolve(strict=True)))
        if Path("/bin").is_symlink():
            self.assertEqual(host["links"][0]["path"], "host:/bin")
        self.bound.unlink()
        self.bound.symlink_to(launcher)
        self.interrupted()
        self.restore()

    def test_host_preflight_cannot_bind_different_running_executable(self):
        launcher = Path("/bin/false")
        expected = upgrade.host_interpreter_identity(launcher)
        with patch.object(upgrade.sys, "executable", str(launcher)):
            with self.assertRaisesRegex(RuntimeError, "Running host interpreter identity mismatch"):
                upgrade.validated_host_python(expected)

    def test_host_preflight_rejects_identity_change(self):
        shared, launcher = self.directory_alias()
        with patch.object(upgrade.sys, "executable", str(launcher)):
            expected = upgrade.host_interpreter_identity()
            (shared / "target").unlink()
            (shared / "target").symlink_to("/bin", target_is_directory=True)
            with self.assertRaisesRegex(RuntimeError, "Host interpreter identity changed"):
                upgrade.validated_host_python(expected)

    def test_worker_rejects_mismatched_identity_before_build(self):
        expected = upgrade.host_interpreter_identity()
        canonical = upgrade.validated_host_python(expected)
        mismatched = {key: expected[key] for key in upgrade.INTERPRETER_FIELDS}
        mismatched["sha256"] = "0" * 64
        source = Path(__file__).resolve().parents[1] / "scripts/install-build.sh"
        worker = self.bridge / "scripts/install-build.sh"
        worker.parent.mkdir(mode=0o700)
        shutil.copyfile(source, worker)
        result = subprocess.run(
            ["/bin/bash", str(worker), "3", str(canonical), json.dumps(mismatched), self.sha],
            capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Host interpreter identity mismatch", result.stderr)
        self.assertFalse(self.active.exists())
        self.assertFalse(self.backup.exists())

    def test_fence_rejects_unfenced_lifecycle_and_requires_loaded_barrier(self):
        from project_os_bridge import lifecycle
        from project_os_bridge.service_setup import render_unit
        root = self.kit / "instance"
        root.mkdir(mode=0o700)
        service = root / "service"
        service.mkdir(mode=0o700)
        unit = service / upgrade.UNIT
        unit.touch(mode=0o600)
        unit.write_text(render_unit(root, self.bound))
        loaded = {"fenced": False}
        def manager(args, **kwargs):
            if args[-1] == "daemon-reload":
                loaded["fenced"] = unit.read_text() == upgrade.fenced_unit_text(root, self.bound)
                return SimpleNamespace(returncode=0, stdout="")
            on_disk = unit.read_text() == upgrade.fenced_unit_text(root, self.bound)
            fields = dict(Id=upgrade.UNIT, LoadState="loaded", FragmentPath=str(unit),
                          DropInPaths="", NeedDaemonReload="no" if loaded["fenced"] == on_disk else "yes",
                          ActiveState="inactive", UnitFileState="linked", Job="", MainPID="0",
                          ControlPID="0", RefuseManualStart="yes" if loaded["fenced"] else "no")
            return SimpleNamespace(returncode=0, stdout="\n".join(f"{k}={v}" for k,v in fields.items()))
        upgrade.write_unit(root, self.bound, fenced=True)
        with self.assertRaises(RuntimeError):
            upgrade.check_unit(root, self.bound, manager, fenced=True)
        upgrade.fence_unit(root, self.bound, manager)
        self.assertTrue(loaded["fenced"])
        self.assertIn("ExecStart=/usr/bin/false\n", unit.read_text())
        self.assertNotIn("ExecStart=" + str(self.bound), unit.read_text())
        # The lifecycle must also reject the fenced unit. Assert that
        # normal CLI entry rejects before reaching operate, not just new guard.
        with patch.object(lifecycle.sys, "executable", str(self.bound)), \
             patch.object(lifecycle.sys, "argv", ["lifecycle", "--root", str(root), "start"]), \
             patch.object(lifecycle, "operate") as operate, \
             patch.object(lifecycle, "exclusive_lifecycle") as lock:
            with self.assertRaises(SystemExit):
                lifecycle.main()
            operate.assert_not_called()
            lock.assert_not_called()
        self.interrupted()
        with self.assertRaises(RuntimeError):
            upgrade.check_release(self.kit, self.sha, self.guard, self.bound)
        self.assertTrue(loaded["fenced"])
        self.restore()
        upgrade.check_release(self.kit, self.sha, self.guard, self.bound)
        upgrade.release_unit(root, self.bound, manager)
        self.assertFalse(loaded["fenced"])
        self.assertEqual(unit.read_text(), render_unit(root, self.bound))

    def test_restore_waits_for_real_writer_group(self):
        self.interrupted()
        child = subprocess.Popen([sys.executable, "-I", "-c",
            "import sys; sys.stdout.write('ready\\n'); sys.stdout.flush(); sys.stdin.read(1)"],
            start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(child.stdout.readline(), b"ready\n")
            tx = upgrade.read_json(self.active)
            tx.update(group=child.pid, phase="writing")
            upgrade.save_json(self.active, tx)
            with self.assertRaises(RuntimeError):
                self.restore()
            self.assertFalse(self.venv.exists())
            self.assertTrue((self.backup / "previous").exists())
            child.stdin.write(b"x")
            child.stdin.flush()
            self.assertEqual(child.wait(timeout=5), 0)
            self.restore()
            self.assertEqual((self.venv / "identity").read_text(), "old")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdin.close()
            child.stdout.close()

    def test_exact_unit_and_quiescence(self):
        from project_os_bridge.service_setup import render_unit
        root = self.kit / "instance"
        root.mkdir(mode=0o700)
        service = root / "service"
        service.mkdir(mode=0o700)
        unit = service / upgrade.UNIT
        unit.touch(mode=0o600)
        python = self.venv / "bin/python"
        self.assertEqual(upgrade.unit_text(root, python), render_unit(root, python))
        unit.write_text(render_unit(root, python))
        fields = dict(Id=upgrade.UNIT, LoadState="loaded", FragmentPath=str(unit),
                      DropInPaths="", NeedDaemonReload="no", ActiveState="inactive",
                      UnitFileState="linked", Job="", MainPID="0", ControlPID="0", RefuseManualStart="no")
        def response(**changes):
            return SimpleNamespace(returncode=0, stdout="\n".join(
                f"{k}={v}" for k, v in (fields | changes).items()))
        upgrade.check_unit(root, python, Mock(return_value=response()))
        for changes in ({"ActiveState": "active"}, {"UnitFileState": "enabled"},
                        {"Job": "42"}, {"MainPID": "42"}, {"ControlPID": "42"},
                        {"DropInPaths": "/tmp/other"}, {"NeedDaemonReload": "yes"}):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                upgrade.check_unit(root, python, Mock(return_value=response(**changes)))
        unit.write_text("foreign")
        with self.assertRaises(PermissionError):
            upgrade.check_unit(root, python, Mock())

    def test_large_queue_keeps_idle_and_cleanup_guards(self):
        service = m.Maintenance(self.kit, self.kit)
        service.state.mkdir(mode=0o700)
        jobs = Jobs(service.state)
        jobs.submit("operator", ["false"], str(self.kit), "fixture")
        # Sparse padding outside SQLite's logical pages exercises physical size.
        with jobs.db.open("r+b") as stream:
            stream.truncate(129 * 1024 * 1024)
        with self.assertRaises(RuntimeError):
            service.idle_jobs(check_schema=True)
        with self.assertRaises(RuntimeError):
            upgrade.check_jobs(service.state)
        jobs.cancel_queued()
        self.assertGreater(jobs.db.stat().st_size, 128 * 1024 * 1024)
        service.idle_jobs(check_schema=True)
        upgrade.check_jobs(service.state)

    def test_pending_jobs_and_cleanup_are_checked_read_only(self):
        jobs = Jobs(self.kit)
        db = jobs.db
        jobs.submit("operator", ["false"], str(self.kit), "fixture")
        with jobs.transaction() as conn:
            conn.execute("UPDATE jobs SET state='SUCCEEDED'")
        before = db.read_bytes()
        upgrade.check_jobs(self.kit)
        self.assertEqual(before, db.read_bytes())
        for state in ("RUNNING", "QUEUED", "unexpected"):
            with jobs.transaction() as conn:
                conn.execute("UPDATE jobs SET state=?", (state,))
            with self.assertRaises(RuntimeError):
                upgrade.check_jobs(self.kit)
        with jobs.transaction() as conn:
            conn.execute("UPDATE jobs SET state='INTERRUPTED', cleanup='unconfirmed'")
        before = db.read_bytes()
        with self.assertRaises(RuntimeError):
            upgrade.check_jobs(self.kit)
        self.assertEqual(before, db.read_bytes())

    def test_production_schema_is_required(self):
        self.compatibility.side_effect = None
        with patch.object(upgrade, "git", return_value="PRODUCTION_STATE_SCHEMA = 2"):
            with self.assertRaisesRegex(PermissionError, "Incompatible production state schema"):
                upgrade.require_production_revision(self.kit, self.sha)
        with patch.object(upgrade, "git", return_value="PRODUCTION_STATE_SCHEMA = 1"):
            upgrade.require_production_revision(self.kit, self.sha)

    def test_lock_contention(self):
        path = self.kit / "maintenance.lock"
        with upgrade.lock(path):
            with self.assertRaises(BlockingIOError):
                with upgrade.lock(path):
                    self.fail("Concurrent maintenance admitted")

class WriterProcessTests(unittest.TestCase):
    def test_parent_and_worker_death_fences_recovery_and_another_install(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = Path(temp)
            scripts = kit / "local-bridge/scripts"
            scripts.mkdir(parents=True)
            source = Path(__file__).resolve().parents[1] / "scripts"
            for name in ("upgrade.py", "install.sh"):
                shutil.copyfile(source / name, scripts / name)
            # A trusted synthetic worker starts a descendant which deliberately
            # closes inherited lock FDs, then waits for a FIFO release byte.
            # This tests both flock inheritance and the persistent group fence.
            (scripts / "install-build.sh").write_text(
                'set -eu\npython3 -c \'import os, pathlib; '
                'os.closerange(3, 1024); '
                'p=pathlib.Path("ready"); p.write_text(str(os.getpid())); '
                'f=open("release","rb"); f.read(1); '
                'pathlib.Path("done").touch()\' &\nwait\n')
            (kit / ".gitignore").write_text(".venv-install.*/\nready\nrelease\ndone\n")
            def git(*args):
                return subprocess.check_output(["git", "-C", str(kit), *args], text=True).strip()
            git("init", "-q")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "fixture")
            git("remote", "add", "origin", upgrade.ORIGIN)
            git("add", ".")
            git("commit", "-qm", "fixture")
            sha = git("rev-parse", "HEAD")
            os.mkfifo(kit / "release", 0o600)
            # Keep a reader/writer open so release never blocks the test.
            release = os.open(kit / "release", os.O_RDWR | os.O_NONBLOCK)
            host = Path(sys._base_executable).parent
            env = {**os.environ, "PATH": str(host) + ":/usr/bin:/bin"}
            # The synthetic Git commit cannot enter the production gate.
            # Run the exact worker transaction boundary as a fixture.
            script = """
import os, sys
from pathlib import Path
from runpy import run_path
kit = Path.cwd()
api = run_path(sys.argv[1])
os.umask(0o077)
with api['checkout_guard'](kit) as (guard, fd):
    api['initial_install'](kit, sys.argv[2], None, guard, fd)
"""
            cmd = [str(host / "python3"), "-I", "-B", "-c", script, str(scripts / "upgrade.py"), sha]
            parent = subprocess.Popen(cmd, cwd=kit, env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            group = None
            try:
                deadline = time.monotonic() + 10
                while not (kit / "ready").exists():
                    if parent.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Synthetic installer did not reach barrier")
                    time.sleep(0.01)
                active = kit / "local-bridge" / upgrade.GUARD / upgrade.ACTIVE
                tx = upgrade.read_json(active)
                group = tx["group"]
                self.assertTrue(upgrade.group_busy(group, tx["boot"]))
                # Another install cannot acquire the live writer's guard.
                other = subprocess.run(cmd, cwd=kit, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(other.returncode, 0)
                parent.kill()
                parent.wait(timeout=5)
                with self.assertRaises(BlockingIOError):
                    with upgrade.checkout_guard(kit):
                        self.fail("Parent death released writer lock")
                # Kill session leader too; the descendant has closed lock FDs.
                os.kill(group, signal.SIGKILL)
                deadline = time.monotonic() + 5
                while True:
                    try:
                        with upgrade.checkout_guard(kit):
                            break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            self.fail("Writer lock not released after worker death")
                        time.sleep(0.01)
                with self.assertRaises(RuntimeError):
                    upgrade.no_writers(upgrade.read_json(active))
                other = subprocess.run(cmd, cwd=kit, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(other.returncode, 0)
                self.assertTrue(active.exists())
                self.assertFalse((kit / "done").exists())
                os.write(release, b"Y")
                deadline = time.monotonic() + 5
                while not (kit / "done").exists():
                    if time.monotonic() >= deadline:
                        self.fail("Surviving writer did not finish")
                    time.sleep(0.01)
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=5)
                if group is not None:
                    try:
                        os.killpg(group, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                os.close(release)

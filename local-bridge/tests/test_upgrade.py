import importlib.util
import json
import os
import shutil
import sys
import signal
import time
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "upgrade", Path(__file__).resolve().parents[1] / "scripts/upgrade.py")
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.kit = Path(temp.name)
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
        kit = self.kit / "project-os-v3"
        reviewed = Mock(return_value=self.wheel)
        binding = Mock(return_value=self.sha)
        ref = f"{self.sha}\trefs/heads/main"
        with (patch.object(Path, "home", return_value=self.kit),
              patch.object(upgrade, "run_path", return_value={"approved_bootstrap": reviewed,
                                                            "managed_revision": binding}),
              patch.object(upgrade, "git", side_effect=lambda _kit, op, *_args: ref if op == "ls-remote" else "")):
            with self.assertRaisesRegex(ValueError, "Expected CI wheel"):
                upgrade.approved_direct_install(kit, self.sha, None, initial=True)
            with self.assertRaisesRegex(PermissionError, "Managed installation required"):
                upgrade.approved_direct_install(self.kit, self.sha, self.wheel, initial=True)
            reviewed.assert_not_called()
            with self.assertRaisesRegex(ValueError, "Unapproved CI wheel digest"):
                upgrade.approved_direct_install(kit, self.sha, "f" * 64, initial=True)
            ref = f'{"f" * 40}\trefs/heads/main'
            with self.assertRaisesRegex(ValueError, "Main moved"):
                upgrade.approved_direct_install(kit, self.sha, self.wheel, initial=True)
            ref = f"{self.sha}\trefs/heads/main"
            upgrade.approved_direct_install(kit, self.sha, self.wheel, initial=True)
            binding.return_value = self.old_sha
            with self.assertRaisesRegex(PermissionError, "receipt mismatch"):
                upgrade.approved_direct_install(kit, self.sha, self.wheel, initial=True)

    def test_success_and_explicit_restore_at_original_path(self):
        self.replace(self.candidate)
        self.assertEqual((self.venv / "identity").read_text(), "new")
        self.assertEqual((self.backup / "previous/identity").read_text(), "old")
        self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "old")
        self.assertEqual((self.backup / "candidate/identity").read_text(), "new")


    def relocate(self, sha, *, unarchive=False, root=None):
        with upgrade.checkout_guard(self.kit) as (guard, fd):
            upgrade.relocate_backup(self.kit, guard, sha, self.bound, root,
                                    unarchive=unarchive)

    def test_consecutive_offline_upgrades_and_reverse_rollback(self):
        self.replace(self.candidate)
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        before = (self.backup / upgrade.TRANSACTION).read_bytes()
        self.relocate(self.sha)
        self.relocate(self.sha)  # idempotent, no new copy
        self.assertEqual((archive / upgrade.TRANSACTION).read_bytes(), before)
        self.assertFalse(self.backup.exists())
        with self.assertRaises(RuntimeError):
            upgrade.check_release(self.kit, self.sha, self.guard, self.bound)

        next_sha, next_wheel = "5" * 40, "6" * 64
        def build(kit, sha, wheel, active, tx, fds):
            self.make_venv(self.venv, "next")
            self.write_receipt(self.venv, sha, wheel)
        with upgrade.checkout_guard(self.kit) as (guard, fd):
            upgrade.replace(self.kit, next_sha, next_wheel, guard, (fd,),
                            self.bound, self.sha, self.wheel, run=build)
        self.assertTrue(archive.is_dir())
        upgrade.check_release(self.kit, next_sha, self.guard, self.bound)
        with self.assertRaises(RuntimeError):
            self.relocate(self.sha, unarchive=True)
        with upgrade.checkout_guard(self.kit):
            upgrade.restore(self.venv, self.backup, self.active,
                                            next_sha, self.bound)
        self.assertEqual((self.venv / "identity").read_text(), "new")
        self.relocate(next_sha)
        self.relocate(self.sha, unarchive=True)
        self.relocate(self.sha, unarchive=True)
        self.assertEqual((self.backup / upgrade.TRANSACTION).read_bytes(), before)
        self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "old")
        self.assertTrue((self.bridge / (upgrade.ARCHIVE_PREFIX + next_sha)).is_dir())

    def test_return_to_same_reviewed_sha_reuses_candidate_and_preserves_chain(self):
        self.replace(self.candidate)
        candidate = upgrade.identity(self.venv)
        prior = upgrade.identity(self.backup / "previous")
        for _ in range(2):
            self.restore()
            self.relocate(self.sha)
            archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
            self.assertFalse(self.backup.exists())
            upgrade.check_release(self.kit, self.sha, self.guard, self.bound)
            self.assertEqual(upgrade.identity(self.venv), prior)
            self.assertEqual(upgrade.identity(archive / "candidate"), candidate)
            run = Mock(side_effect=AssertionError("No rebuild"))
            self.replace(run)
            run.assert_not_called()
            self.assertFalse(archive.exists())
            self.assertEqual(upgrade.identity(self.venv), candidate)
            self.assertEqual(upgrade.identity(self.backup / "previous"), prior)
            upgrade.check_release(self.kit, self.sha, self.guard, self.bound)

    def test_return_rejects_wrong_wheel_and_changed_candidate(self):
        self.replace(self.candidate)
        self.restore()
        self.relocate(self.sha)
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        run = Mock()
        with upgrade.checkout_guard(self.kit) as (guard, fd):
            with self.assertRaises(ValueError):
                upgrade.replace(self.kit, self.sha, "9"*64, guard, (fd,), self.bound,
                                self.old_sha, self.old_wheel, run=run)
        self.write_receipt(archive / "candidate", self.sha, "9"*64)
        with self.assertRaises(RuntimeError):
            self.replace(run)
        run.assert_not_called()
        self.assertTrue(archive.is_dir())
        self.assertEqual((self.venv / "identity").read_text(), "old")

    def test_interrupted_return_recovers_prior_without_losing_candidate(self):
        self.replace(self.candidate)
        self.restore()
        self.relocate(self.sha)
        original_move = upgrade.move
        def fail(source, target):
            if source == self.backup / "candidate":
                raise OSError("synthetic interruption before candidate activation")
            return original_move(source, target)
        run = Mock()
        with patch.object(upgrade, "move", side_effect=fail):
            with self.assertRaises(upgrade.InstallFailure) as caught:
                self.replace(run)
        self.assertEqual(caught.exception.rollback, "restored")
        self.assertFalse(self.active.exists())
        self.assertEqual((self.venv / "identity").read_text(), "old")
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        self.assertFalse(self.backup.exists())
        self.assertEqual((archive / "candidate/identity").read_text(), "new")
        upgrade.check_release(self.kit, self.sha, self.guard, self.bound)
        record = {"stage": "installing", "request": {"action": "update",
                  "target_sha": self.sha, "expected_sha": self.old_sha,
                  "wheel_sha256": self.wheel},
                  "previous": {"sha": self.old_sha, "wheel_sha256": self.old_wheel}}
        with patch.object(upgrade, "suspended_request", return_value=record):
            upgrade.verify_failed_restore(self.kit, self.sha, self.guard, self.bound, None, "fixture")
            record["request"]["wheel_sha256"] = "9"*64
            with self.assertRaises(RuntimeError):
                upgrade.verify_failed_restore(self.kit, self.sha, self.guard, self.bound, None, "fixture")
        self.replace(run)
        run.assert_not_called()
        self.assertEqual((self.venv / "identity").read_text(), "new")

    def test_archive_refuses_active_writer_conflict_and_identity_change(self):
        self.replace(self.candidate)
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        upgrade.save_json(self.active, {})
        with self.assertRaises(RuntimeError):
            self.relocate(self.sha)
        self.active.unlink()
        with patch.object(upgrade, "group_busy", return_value=True):
            with self.assertRaises(RuntimeError):
                self.relocate(self.sha)
        archive.mkdir(mode=0o700)
        with self.assertRaises(RuntimeError):
            self.relocate(self.sha)
        archive.rmdir()
        self.write_receipt(self.backup / "previous", self.sha, self.wheel)
        with self.assertRaises(ValueError):
            self.relocate(self.sha)
        self.assertTrue(self.backup.is_dir())
        self.assertFalse(archive.exists())

    def test_upgrade_rejects_unknown_changed_or_disconnected_archive(self):
        self.replace(self.candidate)
        self.relocate(self.sha)
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        next_sha, next_wheel = "5" * 40, "6" * 64
        run = Mock()
        def attempt(sha=next_sha):
            with upgrade.checkout_guard(self.kit) as (guard, fd):
                upgrade.replace(self.kit, sha, next_wheel, guard, (fd,),
                                self.bound, self.sha, self.wheel, run=run)
        foreign = self.bridge / (upgrade.ARCHIVE_PREFIX + "unknown")
        foreign.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            attempt()
        foreign.rmdir()
        with self.assertRaises(ValueError):
            attempt(self.sha)
        tx = upgrade.read_json(archive / upgrade.TRANSACTION)
        changed = dict(tx, candidate_identity={**tx["candidate_identity"], "ino": -1})
        upgrade.save_json(archive / upgrade.TRANSACTION, changed)
        with self.assertRaises(RuntimeError):
            attempt()
        upgrade.save_json(archive / upgrade.TRANSACTION, tx)
        with patch.object(upgrade, "group_busy", return_value=True):
            with self.assertRaises(RuntimeError):
                attempt()
        self.write_receipt(archive / "previous", self.sha, self.wheel)
        with self.assertRaises(ValueError):
            attempt()
        run.assert_not_called()
        self.assertFalse(self.active.exists())
        self.assertFalse(self.backup.exists())
        self.assertEqual((self.venv / "identity").read_text(), "new")

    def test_public_cli_recovers_chain_without_changing_maintenance_checkout(self):
        self.public_cli_recovery()

    def test_public_cli_archives_verified_failed_production_restore(self):
        self.public_cli_recovery(failed=True)

    def public_cli_recovery(self, *, failed=False):
        # Real CLI parser, Git identity, SQLite and filesystem/locks. Mock only
        # external host state and package building.
        def git(*args):
            return upgrade.git(self.kit, *args)
        git("init", "-q")
        git("config", "user.email", "fixture@example.invalid")
        git("config", "user.name", "fixture")
        git("remote", "add", "origin", upgrade.ORIGIN)
        (self.kit / ".gitignore").write_text(".venv/\n.venv-install.*/\n")
        (self.kit / "tracked").write_text("first")
        guard = Path("src/project_os_bridge/maintenance_guard.py")
        (self.bridge / guard).parent.mkdir(parents=True)
        shutil.copyfile(Path(upgrade.__file__).resolve().parents[1] / guard, self.bridge / guard)
        git("add", ".")
        git("commit", "-qm", "first")
        self.sha = git("rev-parse", "HEAD")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fixture = Path(temp.name).resolve()
        root = fixture / "instance"
        root.mkdir(mode=0o700)
        # Ignore only host Git markers above the owned fixture.
        host_markers = {parent / ".git" for parent in fixture.parents}
        lexists = os.path.lexists
        for name in ("service", "state"):
            (root / name).mkdir(mode=0o700)
        db = root / "state/jobs.sqlite3"
        db.touch(mode=0o600)
        with sqlite3.connect(db) as conn:
            conn.executescript("CREATE TABLE jobs(state TEXT, cleanup TEXT);")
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
        def build(kit, sha, wheel, active, tx, fds):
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
             patch.object(os.path, "lexists", side_effect=lambda path:
                          path not in host_markers and lexists(path)), \
             patch.object(upgrade, "systemctl", side_effect=manager), \
             patch.object(upgrade, "lock", side_effect=local_lock), \
             patch.object(upgrade, "approved_direct_install"), \
             patch.object(upgrade, "build_runner", return_value=build):
            if failed:
                self.failed_cli_recovery(cli, git, root, unit)
                return
            cli("fence")
            cli("upgrade", "--expected-wheel", self.wheel, "--previous-sha",
                self.old_sha, "--previous-wheel", self.old_wheel)
            (self.kit / "tracked").write_text("second")
            git("commit", "-qam", "second")
            next_sha, next_wheel = git("rev-parse", "HEAD"), "6" * 64
            cli("archive", "--rollback-sha", self.sha)
            with self.assertRaises(SystemExit):
                cli("release")
            cli("upgrade", "--expected-wheel", next_wheel, "--previous-sha",
                self.sha, "--previous-wheel", self.wheel)
            cli("restore")
            cli("archive", "--rollback-sha", next_sha)
            cli("release")
            self.assertFalse(loaded)
            self.assertFalse(self.backup.exists())  # older runtime preflight
            cli("fence")
            with patch.object(upgrade, "build_runner", return_value=Mock(
                    side_effect=AssertionError("Retained runtime must not rebuild"))):
                cli("upgrade", "--expected-wheel", next_wheel, "--previous-sha",
                    self.sha, "--previous-wheel", self.wheel)
            cli("release")
            self.assertEqual(upgrade.identity(self.venv)["receipt"],
                             {"sha": next_sha, "wheel_sha256": next_wheel})
            cli("fence")
            cli("restore")
            cli("archive", "--rollback-sha", next_sha)
            cli("unarchive", "--rollback-sha", self.sha)
            cli("restore", "--rollback-sha", self.sha)
            cli("release", "--rollback-sha", self.sha)
            self.assertEqual(git("rev-parse", "HEAD"), next_sha)
            self.assertEqual((self.venv / "identity").read_text(), "old")
            self.assertFalse(loaded)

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
        with sqlite3.connect(root / "state/jobs.sqlite3") as conn:
            conn.execute("INSERT INTO jobs VALUES ('INTERRUPTED','unconfirmed')")
        blocked()
        with sqlite3.connect(root / "state/jobs.sqlite3") as conn:
            conn.execute("DELETE FROM jobs WHERE cleanup='unconfirmed'")
        cli("recover-release", *request_arg)
        self.assertEqual(unit.read_text(), upgrade.unit_text(root, self.bound))

        # The previous installed runner omits --maintenance-request and
        # selects archive by the failed SHA, on the new reviewed checkout.
        marker.unlink()
        (self.kit / "tracked").write_text("corrective")
        git("commit", "-qam", "corrective")
        sha = git("rev-parse", "HEAD")
        cli("fence")
        cli("archive", "--rollback-sha", self.sha)
        cli("upgrade", "--expected-wheel", self.wheel,
            "--previous-sha", self.old_sha, "--previous-wheel", self.old_wheel)
        cli("release")
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        self.assertEqual(upgrade.read_json(archive / upgrade.TRANSACTION), tx)

    def test_archive_rename_interruption_reconciles_same_directory(self):
        self.replace(self.candidate)
        archive = self.bridge / (upgrade.ARCHIVE_PREFIX + self.sha)
        with patch.object(upgrade, "sync_directory", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                self.relocate(self.sha)
        self.assertFalse(self.backup.exists())
        self.assertTrue(archive.is_dir())
        self.relocate(self.sha)
        self.relocate(self.sha, unarchive=True)
        self.restore()

    def test_failed_archive_is_opaque_and_preserves_installed_rollback_chain(self):
        self.replace(self.candidate)
        self.relocate(self.sha)
        failed_sha, failed_wheel = "5" * 40, "6" * 64
        archived = self.bridge / (upgrade.ARCHIVE_PREFIX + failed_sha)

        def partial(*_):
            self.venv.mkdir(mode=0o700)
            (self.venv / "partial").touch()
            raise subprocess.CalledProcessError(49, ["fixture"])

        with upgrade.checkout_guard(self.kit) as (guard, fd):
            with self.assertRaises(upgrade.InstallFailure):
                upgrade.replace(self.kit, failed_sha, failed_wheel, guard, (fd,), self.bound,
                                self.sha, self.wheel, run=partial)
        journal = (self.backup / upgrade.TRANSACTION).read_bytes()
        self.assertIsNone(json.loads(journal)["candidate_identity"])
        with patch.object(upgrade, "identity", wraps=upgrade.identity) as observe:
            self.relocate(failed_sha)
            self.relocate(failed_sha)
            self.assertFalse(any("candidate" in args.args[0].parts for args in observe.call_args_list))
        self.assertEqual((archived / upgrade.TRANSACTION).read_bytes(), journal)
        self.assertTrue((archived / "candidate/partial").is_file())

        def corrective(kit, sha, wheel, *_):
            self.make_venv(self.venv, "corrective")
            self.write_receipt(self.venv, sha, wheel)

        corrected_sha = "7" * 40
        with upgrade.checkout_guard(self.kit) as (guard, fd):
            upgrade.replace(self.kit, corrected_sha, failed_wheel, guard, (fd,), self.bound,
                            self.sha, self.wheel, run=corrective)
            upgrade.check_release(self.kit, corrected_sha, guard, self.bound)
            upgrade.restore(self.venv, self.backup, self.active, corrected_sha, self.bound)
        self.relocate(corrected_sha)
        self.relocate(self.sha, unarchive=True)
        self.restore()
        self.assertEqual((self.venv / "identity").read_text(), "old")

    def test_retry_same_sha_preserves_failed_candidates_as_opaque_history(self):
        def partial(*_):
            self.venv.mkdir(mode=0o700)
            (self.venv / "partial").write_text("failed fixture")
            raise subprocess.CalledProcessError(49, ["fixture"])
        for _ in range(2):
            with self.assertRaises(upgrade.InstallFailure):
                self.replace(partial)
            self.relocate(self.sha)
        self.replace(self.candidate)
        failed = list(self.bridge.glob(upgrade.ARCHIVE_PREFIX + self.sha + "-failed-*"))
        self.assertEqual(len(failed), 2)
        for location in failed:
            self.assertEqual((location / "candidate/partial").read_text(), "failed fixture")
            self.assertIsNone(json.loads((location / upgrade.TRANSACTION).read_bytes())["candidate_identity"])
        upgrade.validate_archives(self.venv, self.bound, None,
                                  upgrade.read_json(self.backup / upgrade.TRANSACTION)["prior"]["identity"])

    def test_failed_archive_rejects_unverified_restore_paths_identity_and_writers(self):
        def fail(*_):
            raise RuntimeError("before candidate creation")

        with self.assertRaises(upgrade.InstallFailure):
            self.replace(fail)
        path = self.backup / upgrade.TRANSACTION
        tx = upgrade.read_json(path)
        for changes in ({"phase": "restoring"}, {"path": str(self.backup)}, {"sha": "a" * 40},
                        {"prior": {**tx["prior"], "bound_identity": {}}}):
            with self.subTest(changes=tuple(changes)):
                upgrade.save_json(path, {**tx, **changes})
                with self.assertRaises((RuntimeError, ValueError)):
                    self.relocate(self.sha)
        upgrade.save_json(path, tx)
        with patch.object(upgrade, "group_busy", return_value=True):
            with self.assertRaises(RuntimeError):
                self.relocate(self.sha)
        for name in ("previous", "candidate"):
            ambiguous = self.backup / name
            ambiguous.symlink_to(self.venv, target_is_directory=True)
            with self.assertRaises((RuntimeError, ValueError)):
                self.relocate(self.sha)
            ambiguous.unlink()
        mountinfo = b"1 2 0:1 / " + os.fsencode(self.backup / "candidate/submount") + b" rw - tmpfs tmpfs rw\n"
        with patch("builtins.open", unittest.mock.mock_open(read_data=mountinfo)):
            with self.assertRaisesRegex(RuntimeError, "mount"):
                self.relocate(self.sha)
        self.assertTrue(path.exists())
        self.relocate(self.sha)
        self.assertFalse(self.backup.exists())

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
        with self.assertRaises(FileExistsError):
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

    def test_pending_jobs_and_cleanup_are_checked_read_only(self):
        db = self.kit / "jobs.sqlite3"
        db.touch(mode=0o600)
        with sqlite3.connect(db) as conn:
            conn.executescript("CREATE TABLE jobs(state TEXT, cleanup TEXT);"
                               "INSERT INTO jobs(state) VALUES('SUCCEEDED');")
        before = db.read_bytes()
        upgrade.check_jobs(self.kit)
        self.assertEqual(before, db.read_bytes())
        for state in ("RUNNING", "QUEUED", "unexpected", None):
            with sqlite3.connect(db) as conn:
                conn.execute("INSERT INTO jobs(state) VALUES(?)", (state,))
            with self.assertRaises(RuntimeError):
                upgrade.check_jobs(self.kit)
            with sqlite3.connect(db) as conn:
                conn.execute("DELETE FROM jobs WHERE state IS NOT 'SUCCEEDED'")
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO jobs VALUES('INTERRUPTED','unconfirmed')")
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

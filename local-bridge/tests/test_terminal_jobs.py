import base64
from concurrent.futures import ThreadPoolExecutor
import ctypes
from contextlib import closing, contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import memory_scope
from project_os_bridge.artifacts import Artifacts
from project_os_bridge.core import Jobs, LOG_LIMIT
from project_os_bridge.credential_output import OutputGuard
from project_os_bridge.maintenance import Maintenance
from project_os_bridge.process_owner import identity
from project_os_bridge import worker as dispatcher
from project_os_bridge.worker import reconcile, run_pending


class TerminalJobs(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp).resolve()
        self.jobs = Jobs(self.root)
        self.actor = "user_fixture"
        self.cwd = self.root / "workspace"
        self.cwd.mkdir()

    def submit(self, argv, key):
        return self.jobs.submit(self.actor, argv, str(self.cwd), key)["job_id"]

    def status(self, ident):
        return self.jobs.get(self.actor, ident)

    def test_job_keeps_its_private_edition_after_a_new_save(self):
        from project_os_bridge import methodology_store as store
        with patch.dict(os.environ, HOME=str(self.root)):
            command = [sys.executable, "-IB", "-c",
                       "import os; print(os.environ['LUCHTAR_METHODOLOGY_VERSION'])"]
            first = self.submit(command, "original")
            verify = lambda: ("a" * 40, "Original")
            sections = [[["", ""], [["Original", "Private note"]]]]
            version = store.save(sections, store.current(), *verify(), verify)
            middle = self.submit(command, "local")
            self.assertEqual(self.submit(command, "original"), first)
            sections[0][1][0][1] = "Other"
            newest = store.save(sections, version, *verify(), verify)
            last = self.submit(command, "latest")
            self.assertNotIn(b"Private note", self.jobs.db.read_bytes())
            run_pending(self.jobs, enabled=lambda: True)
            for ident, expected in ((first, store.OFFICIAL), (middle, version), (last, newest)):
                result = self.jobs.evidence(self.actor, ident, "stdout", 0, 1024)
                self.assertEqual(result["state"], "SUCCEEDED")
                self.assertEqual(result["log"]["text"].strip(), expected)
            self.assertEqual(store.effective("Original", token=version)[0], "Private note")

    def test_active_job_and_queued_sibling_keep_snapshot_during_save(self):
        from project_os_bridge import methodology_store as store
        with patch.dict(os.environ, HOME=str(self.root)):
            verify = lambda: ("a" * 40, "base")
            pending = [[["", ""], [["base", "v1"]]]]
            before = store.save(pending, store.current(), *verify(), verify)
            script = """import os, time, pathlib
pathlib.Path('running').touch()
for _ in range(200):
    if pathlib.Path('release').exists():
        break
    time.sleep(.05)
print(os.environ['LUCHTAR_METHODOLOGY_VERSION'])
"""
            cmd = [sys.executable, "-IB", "-c", script]
            first = self.submit(cmd, "one")
            second = self.submit(cmd, "two")
            with ThreadPoolExecutor(max_workers=1) as pool:
                owner = pool.submit(run_pending, self.jobs, enabled=lambda: True)
                try:
                    for _ in range(100):
                        if (self.cwd / "running").exists():
                            break
                        time.sleep(.05)
                    self.assertTrue((self.cwd / "running").exists())
                    self.assertEqual(self.status(first)["state"], "RUNNING")
                    self.assertEqual(self.status(second)["state"], "QUEUED")
                    pending[0][1][0][1] = "v2"
                    after = store.save(pending, before, *verify(), verify)
                    third = self.submit(cmd, "three")
                finally:
                    (self.cwd / "release").touch()
                owner.result(timeout=20)
            for ident, token in [(first, before), (second, before), (third, after)]:
                output = self.jobs.evidence(self.actor, ident, "stdout", 0, 1024)
                self.assertEqual(output["log"]["text"].strip(), token)

    def test_android_reconnect_and_direct_access_from_sibling_job(self):
        from project_os_bridge import android
        if ctypes.CDLL(None).syscall(444, 0, 0, 1) < 4:
            self.skipTest("Landlock network support required")
        registration = self.root / "registration"
        registration.touch()
        sibling = self.root / "sibling"
        sibling.mkdir()
        target = {"usb_id": "f00d:1234", "package": "org.example.qa"}
        # The authorized consumer can only ask for its own readiness.
        consumer = """import os, socket
s = socket.socket(fileno=int(os.environ["PROJECT_OS_ANDROID_FD"]))
s.settimeout(5)
for expected in (b"READY 1", b"WAITING_DEVICE 1", b"READY 2", b"INACTIVE 2"):
    s.sendall(b"?")
    assert s.recv(64) == expected
"""
        ordinary = """import errno, os, socket
assert "PROJECT_OS_ANDROID_FD" not in os.environ
with socket.socket() as s:
    assert s.connect_ex(("127.0.0.1", 5037)) == errno.EACCES
"""
        states = iter([android.Observation("READY", 7), android.Observation("WAITING_DEVICE"),
                       android.Observation("READY", 8), android.Observation("INACTIVE")])

        def probe(*, policy, **selection):
            self.assertEqual(selection, target)
            self.assertTrue(policy())
            return next(states)

        with (patch.dict(os.environ, LUCHTAR_ADB_ISOLATION="1"),
              patch.object(android, "POLICY", registration),
              patch.object(android, "_registered", return_value=b"a" * 64),
              patch.object(android, "observe", side_effect=probe)):
            first = self.jobs.submit(self.actor, [sys.executable, "-c", consumer], str(self.cwd),
                                     "phone", android_qa=target)["job_id"]
            other = self.jobs.submit(self.actor, [sys.executable, "-c", ordinary], str(sibling),
                                     "ordinary")["job_id"]
            run_pending(self.jobs, enabled=lambda: True)
        for job in (first, other):
            self.assertEqual(self.status(job)["state"], "SUCCEEDED",
                             self.jobs.evidence(self.actor, job, "stderr", 0, 1024)["log"]["text"])

    def checkout(self, folder, repo):
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        subprocess.run(["git", "remote", "add", "origin", f"https://github.com/{repo}.git"], cwd=folder, check=True)
        return folder

    def test_monitor_pages_preserve_focus_filters_counts_and_owner(self):
        from project_os_bridge.admin import monitor_snapshot
        service = Maintenance(self.root, self.cwd)
        nested = self.cwd / "child"
        nested.mkdir()
        ids = [self.jobs.submit(self.actor, "true", str(self.cwd if n == 0 else nested),
                               str(n))["job_id"] for n in range(11)]
        self.jobs.submit("other", "true", str(self.cwd), "other")
        with self.jobs.transaction() as conn:
            conn.execute("UPDATE jobs SET created_at='2026-01-01T00:00:00.000000+00:00'")
        ordered = sorted(ids, reverse=True)
        event = {"request": {"action": "update", "id": "f"*64}, "state": "ACCEPTED",
                 "updated_at": "2026-01-01T00:00:00+00:00"}
        def read(**filters):
            with patch("project_os_bridge.admin.maintenance_records", return_value=[event]):
                return monitor_snapshot(self.root, self.actor, service, **filters)
        first = read()
        self.assertEqual([row["job_id"] for row in first["jobs"]], ordered[:10])
        self.assertEqual((first["total"], first["more"]), (12, True))
        second = read(focus=ordered[-1])
        self.assertEqual((second["page"], second["more"]), (1, False))
        self.assertEqual([row["job_id"] for row in second["jobs"]], [ordered[-1], "f"*64])
        self.assertEqual(first["projects"], {})
        self.checkout(self.cwd, "test/outer")
        self.checkout(nested, "test/inner")
        with self.jobs.transaction() as conn:
            memory_scope.configure_project(conn, self.actor, "Outer", ["test/outer"])
            memory_scope.configure_project(conn, self.actor, "Inner", ["test/inner"])
        page = read(project="Outer", page=3, status="QUEUED")
        self.assertEqual((page["page"], page["total"], page["jobs"][0]["job_id"]), (0, 1, ids[0]))
        self.assertEqual(page["counts"], {"terminal": {"QUEUED": 11}, "maintenance": {"ACCEPTED": 1}})
        self.assertEqual(read(project="")["total"], 1)
        self.assertEqual(read(project="Inner")["total"], 10)
        self.jobs.cancel_queued()
        self.assertEqual(read(activity=True, kind="terminal")["total"], 0)
        self.assertEqual(read(activity=True)["jobs"][0]["job_id"], "f"*64)

    def test_monitor_one_project_across_checkouts_before_paging_without_mutating_jobs(self):
        from project_os_bridge.admin import monitor_snapshot
        service = Maintenance(self.root, self.cwd)
        def read(**filters):
            return monitor_snapshot(self.root, self.actor, service, **filters)

        web = self.checkout(self.cwd / "front", "Team/Web")
        api = self.checkout(self.root / "elsewhere" / "api", "team/api")
        sub = api / "src"
        sub.mkdir()
        other = self.checkout(self.cwd / "other", "team/other")
        with self.jobs.transaction() as conn:
            memory_scope.configure_project(conn, self.actor, "Store", ["team/web", "team/api"])
            memory_scope.configure_project(conn, self.actor, "Lab", ["team/other"])
            memory_scope.configure_project(conn, "other", "Foreign", ["team/web"])
        paths = (web, sub, api)
        ids = [self.jobs.submit(self.actor, "true", str(paths[i % 3]), str(i))["job_id"] for i in range(12)]
        self.jobs.submit("other", "true", str(web), "private")
        self.jobs.submit(self.actor, "true", str(other), "lab")
        self.jobs.submit(self.actor, "true", str(self.cwd), "plain")
        before = self.jobs.db.read_bytes()
        with patch.object(memory_scope, "checkout_repository", wraps=memory_scope.checkout_repository) as lookup:
            page = read(project="Store", activity=True, kind="terminal", status="QUEUED")
        self.assertEqual(sum(call.args == (api,) for call in lookup.call_args_list), 1)
        self.assertEqual(page["projects"], {"Lab": 1, "Store": 2})
        self.assertEqual((page["total"], page["more"], len(page["jobs"])), (12, True, 10))
        self.assertEqual(page["counts"]["terminal"], {"QUEUED": 14})
        following = read(project="Store", page=1)
        rows = page["jobs"] + following["jobs"]
        self.assertCountEqual([row["job_id"] for row in rows], ids)
        self.assertEqual({row["project"] for row in rows}, {"Store"})
        self.assertEqual(read(project="Store", focus=following["jobs"][0]["job_id"])["page"], 1)
        self.assertEqual(read(project="")["total"], 1)
        self.assertEqual(read(project="Lab")["total"], 1)
        self.assertEqual(read(project="Foreign")["total"], 0)
        self.assertEqual({job["project"] for job in read()["jobs"]}, {"Lab", "Store", ""})
        private = read(include_projects=False)
        self.assertEqual((private["projects"], private["total"]), ({}, 14))
        self.assertFalse(any(job["project"] for job in private["jobs"]))
        self.assertEqual(self.jobs.db.read_bytes(), before)

    def test_monitor_ambiguous_missing_changed_and_inactive_members_stay_unassigned(self):
        from project_os_bridge.admin import monitor_snapshot
        service = Maintenance(self.root, self.cwd)
        def unassigned():
            page = monitor_snapshot(self.root, self.actor, service, project="")
            return {row["job_id"] for row in page["jobs"]}

        web = self.checkout(self.cwd / "web", "team/web")
        api = self.checkout(self.cwd / "api", "team/api")
        front = self.jobs.submit(self.actor, "true", str(web), "web")["job_id"]
        back = self.jobs.submit(self.actor, "true", str(api), "api")["job_id"]
        with self.jobs.transaction() as conn:
            memory_scope.configure_project(conn, self.actor, "Store", ["team/web", "team/api"])
            memory_scope.configure_project(conn, self.actor, "Lab", ["team/web"])
        self.assertEqual(unassigned(), {front})
        with self.jobs.transaction() as conn:
            memory_scope.configure_project(conn, self.actor, "Lab", None)
        self.assertEqual(unassigned(), set())
        subprocess.run(["git", "remote", "set-url", "origin", "https://github.com/team/other"], cwd=api, check=True)
        self.assertEqual(unassigned(), {back})
        moved = web.rename(self.cwd / "moved")
        self.assertEqual(unassigned(), {front, back})
        web.symlink_to(moved)
        self.assertEqual(unassigned(), {front, back})
        with self.jobs.transaction() as conn:
            memory_scope.configure_project(conn, self.actor, "Store", None)
        page = monitor_snapshot(self.root, self.actor, service)
        self.assertEqual((page["projects"], page["total"]), ({}, 2))

    def test_log_removal_commits_after_both_unlinks_and_is_retryable(self):
        ident = self.submit("false", "remove")
        self.jobs.cancel_queued()
        folder = self.jobs.logs / ident
        folder.mkdir(mode=0o700)
        for stream in ("stdout", "stderr"):
            (folder / stream).touch(mode=0o600)
        (folder / "stderr").write_text("fixture")
        unlink = Path.unlink
        def fail_second(path, **kwargs):
            if path.name == "stderr":
                raise OSError("fixture")
            unlink(path, **kwargs)
        with patch.object(Path, "unlink", fail_second), self.assertRaises(OSError):
            self.jobs.remove_logs(self.actor, ident)
        log = self.jobs.evidence(self.actor, ident, "stderr", 0, 100)["log"]
        self.assertFalse(log["removed"])
        self.assertEqual(log["text"], "fixture")
        self.jobs.remove_logs(self.actor, ident)
        self.assertFalse(list(folder.iterdir()))
        self.assertTrue(self.jobs.evidence(self.actor, ident, "stderr", 0, 100)["log"]["removed"])

    def test_local_stop_recovers_hot_journal_without_replaying_jobs(self):
        self.check_hot_journal(orphan=False)

    def test_failed_integrity_check_survives_removal_of_hot_journal(self):
        self.check_hot_journal(orphan=True)

    def check_hot_journal(self, *, orphan):
        from project_os_bridge import admin

        state = self.root / "state"
        state.mkdir(mode=0o700)
        jobs = Jobs(state)
        request = (self.actor, "false", str(self.cwd), "durable")
        ident = jobs.submit(*request)["job_id"]
        jobs.cancel_queued()
        before = jobs.evidence(self.actor, ident, None, 0, 1024)
        if orphan:
            with sqlite3.connect(jobs.db) as conn:
                conn.execute("PRAGMA foreign_keys=OFF")
                conn.execute("INSERT INTO job_events VALUES ('missing', 'fixture', 'CANCELLED')")
            conn.close()
        # Spill uncommitted pages, then exit without closing the connection.
        subprocess.run([sys.executable, "-I", "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=2")
db.execute("UPDATE jobs SET request_key='lost', input=zeroblob(262144)")
os._exit(0)
""", str(jobs.db)], check=True)
        journal = state / "jobs.sqlite3-journal"
        with self.assertRaises(sqlite3.OperationalError) as failure:
            Jobs(state, read_only=True).verify_schema()
        self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_READONLY_ROLLBACK)
        maintenance = Maintenance(self.root, self.cwd)
        with (patch.object(admin, "exclusive_lifecycle"), patch.object(admin, "unit_path"),
              patch.object(admin, "operate", return_value={"active": "inactive"}) as operate):
            operate.side_effect = RuntimeError("stop unconfirmed")
            self.assertFalse(admin.withdraw(self.root, maintenance, stopping=True)["jobs_observed"])
            operate.side_effect = None
            self.assertTrue(journal.exists())
            with dispatcher.exclusive_worker(jobs):
                self.assertFalse(admin.withdraw(self.root, maintenance, stopping=True)["jobs_observed"])
                self.assertTrue(journal.exists())
            journal.chmod(0o644)
            self.assertFalse(admin.withdraw(self.root, maintenance, stopping=True)["jobs_observed"])
            journal.chmod(0o600)
            for suffix in ("-wal", "-shm"):
                sidecar = state / ("jobs.sqlite3" + suffix)
                sidecar.touch(mode=0o600)
                self.assertFalse(admin.withdraw(self.root, maintenance, stopping=True)["jobs_observed"])
                self.assertTrue(journal.exists())
                sidecar.unlink()
            for _ in range(2):
                self.assertEqual(admin.withdraw(self.root, maintenance, stopping=True)["jobs_observed"], not orphan)
                self.assertFalse(journal.exists())
                reopened = Jobs(state, create=False)
                self.assertEqual(reopened.evidence(self.actor, ident, None, 0, 1024), before)
                self.assertEqual(reopened.submit(*request)["job_id"], ident)
                if orphan:
                    with self.assertRaisesRegex(RuntimeError, "integrity"):
                        maintenance.idle_jobs(check_schema=True)
                else:
                    maintenance.idle_jobs(check_schema=True)

    def await_condition(self, check):
        deadline = time.monotonic() + 8
        while not check():
            self.assertLess(time.monotonic(), deadline, "Job did not reach the expected condition")
            time.sleep(0.02)

    def test_parallel_capacity_idempotency_and_isolated_results(self):
        folders = [self.root / f"project-{i}" for i in range(8)]
        for folder in folders[2:]:
            folder.mkdir()
        command = "printf ready > started; while [ ! -f release ]; do sleep .03; done; printf output"

        def admit(i):
            return self.jobs.submit(self.actor, command, str(folders[i]), f"parallel-{i}",
                                    create_cwd=i < 2)["job_id"]

        with ThreadPoolExecutor(max_workers=12) as admissions:
            ids = list(admissions.map(admit, list(range(7)) * 2))
        self.assertEqual(ids[:7], ids[7:])
        self.assertFalse(any(folder.exists() for folder in folders[:2]))
        eighth = self.jobs.submit(self.actor, "printf failure >&2; exit 9", str(folders[7]), "eighth")["job_id"]
        active = threading.Event()
        active.set()
        with ThreadPoolExecutor(max_workers=1) as coordinator:
            worker = coordinator.submit(run_pending, self.jobs, enabled=active.is_set)
            try:
                self.await_condition(lambda: all((folder / "started").is_file() for folder in folders[:7]))
                self.assertEqual({row["id"] for row in self.jobs.running()}, set(ids[:7]))
                self.assertEqual(self.status(eighth)["state"], "QUEUED")
                cancelled = self.jobs.submit(self.actor, "false", str(folders[7]), "queued-cancel")["job_id"]
                self.assertEqual(self.jobs.cancel(self.actor, cancelled)["state"], "CANCELLED")
                self.jobs.cancel(self.actor, ids[0])
                self.await_condition(lambda: self.status(eighth)["terminal"])
                self.assertEqual(self.status(ids[0])["state"], "CANCELLED")
                self.assertEqual(self.status(eighth)["exit_code"], 9)
                self.assertEqual(self.jobs.evidence(self.actor, eighth, "stderr", 0, 20)["log"]["text"], "failure")
                self.assertTrue(all(self.status(ident)["state"] == "RUNNING" for ident in ids[1:7]))
                for folder in folders[1:7]:
                    (folder / "release").touch()
                worker.result(timeout=8)
                for ident in ids[1:7]:
                    evidence = self.jobs.evidence(self.actor, ident, "stdout", 0, 20)
                    self.assertEqual((evidence["state"], evidence["log"]["text"]), ("SUCCEEDED", "output"))
                    self.assertGreater(evidence["duration_seconds"], 0)
                started = [self.status(ident)["started_at"] for ident in ids[:7]]
                ended = [self.status(ident)["ended_at"] for ident in ids[:7]]
                self.assertLess(max(started), min(ended))
                self.assertEqual(len(self.jobs.list(self.actor, {}, None, 50)["jobs"]), 9)
                with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
                    self.jobs.evidence("user_other", eighth, "stderr", 0, 20)
            finally:
                active.clear()

    def test_initialization_serializes_alias_parent_and_checkout_after_git_init(self):
        target = self.root / "new"
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        init = "git init -q && mkdir child && touch started; while [ ! -f release ]; do sleep .03; done"
        first = self.jobs.submit(self.actor, init, str(alias / "new"), "init", create_cwd=True)
        same = self.jobs.submit(self.actor, "touch unexpected", str(target), "same",
                                create_cwd=True)["job_id"]
        parent = self.jobs.submit(self.actor, "true", str(self.root), "parent")["job_id"]
        # A later eligible Job clones a fixture into its own empty cwd.
        subprocess.run(["git", "init", "-q", str(self.cwd)], check=True)
        clone = self.root / "new-clone"
        clone_id = self.jobs.submit(self.actor, ["git", "clone", "-q", str(self.cwd), "."],
                                    str(clone), "clone", create_cwd=True)["job_id"]
        self.assertEqual(first["cwd"], str(target))
        active = threading.Event()
        active.set()
        with ThreadPoolExecutor(max_workers=1) as coordinator:
            worker = coordinator.submit(run_pending, Jobs(self.root), enabled=active.is_set)
            try:
                self.await_condition(lambda: (target / "started").is_file()
                                     and self.status(clone_id)["terminal"])
                self.assertTrue((clone / ".git").is_dir())
                self.assertEqual(self.status(clone_id)["state"], "SUCCEEDED")
                self.assertEqual(self.status(first["job_id"])["state"], "RUNNING")
                child = self.jobs.submit(self.actor, "true", str(target / "child"), "child")["job_id"]
                from project_os_bridge.admin import monitor_snapshot
                snapshot = monitor_snapshot(self.root, self.actor, Maintenance(self.root, self.cwd))
                self.assertEqual((snapshot["running"], snapshot["unconfirmed"]), (1, 0))
                waiting = {row["job_id"] for row in snapshot["jobs"] if row.get("cwd_overlap")}
                self.assertEqual(waiting, {same, parent, child})
                for ident in waiting:
                    self.assertEqual(self.status(ident)["state"], "QUEUED")
                with self.assertRaisesRegex(ValueError, "CWD_INSIDE_CHECKOUT"):
                    self.jobs.submit(self.actor, "true", str(target / "missing"), "nested", create_cwd=True)
                (target / "release").touch()
                worker.result(timeout=8)
            finally:
                active.clear()
        self.assertEqual(self.status(same)["error"], "CWD_ALREADY_EXISTS")
        self.assertFalse((target / "unexpected").exists())
        self.assertEqual(self.status(child)["state"], "SUCCEEDED")
        self.assertEqual(self.status(parent)["state"], "SUCCEEDED")
        retry = self.jobs.submit(self.actor, init, str(alias / "new"), "init", create_cwd=True)
        self.assertEqual((retry["job_id"], retry["reused"]), (first["job_id"], True))
        with self.assertRaisesRegex(ValueError, "REQUEST_KEY_CONFLICT"):
            self.jobs.submit(self.actor, init, str(alias / "new"), "init")

    def test_initialization_rejects_changed_paths_and_cancel_before_creation(self):
        def submit(path, key, create=True):
            return self.jobs.submit(self.actor, "touch unexpected", str(path), key, create_cwd=create)["job_id"]

        target = self.root / "new"
        with self.assertRaisesRegex(ValueError, "CWD_UNAVAILABLE"):
            submit(target, "legacy", False)
        with self.assertRaisesRegex(ValueError, "CWD_UNAVAILABLE"):
            submit(target / "child", "no-parent")
        with self.assertRaisesRegex(ValueError, "CWD_UNAVAILABLE"):
            submit(self.root / ".git", "marker")
        cancelled = submit(target, "cancelled")
        self.jobs.cancel(self.actor, cancelled)
        before_start = submit(target, "before-start")
        claimed = self.jobs.claim()
        self.jobs.cancel(self.actor, before_start)
        dispatcher.dispatch(self.jobs, claimed, lambda: True)
        self.assertEqual(self.status(before_start)["state"], "CANCELLED")
        self.assertFalse(target.exists())

        rebound = self.root / "rebound"
        rebound.mkdir()
        replaced_parent = submit(rebound / "new", "replaced-parent")
        rebound.rename(self.root / "old-parent")
        rebound.mkdir()

        became_checkout = self.root / "became-checkout"
        became_checkout.mkdir()
        late_checkout = submit(became_checkout / "new", "late-checkout")
        subprocess.run(["git", "init", "-q", str(became_checkout)], check=True)

        symlink_job = submit(target, "symlink")
        target.symlink_to(self.cwd, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "CWD_ALREADY_EXISTS"):
            submit(target, "existing-symlink")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(symlink_job)["error"], "CWD_ALREADY_EXISTS")
        self.assertEqual(self.status(replaced_parent)["error"], "CWD_UNAVAILABLE")
        self.assertEqual(self.status(late_checkout)["error"], "CWD_INSIDE_CHECKOUT")
        self.assertFalse((rebound / "new").exists())
        self.assertFalse((became_checkout / "new").exists())
        self.assertFalse((self.cwd / "unexpected").exists())

    def test_initialization_failure_keeps_directory_and_releases_slot(self):
        target = self.root / "new"
        command = "touch partial; exit 13"
        first = self.jobs.submit(self.actor, command, str(target), "failure", create_cwd=True)["job_id"]
        later = self.jobs.submit(self.actor, "true", str(self.root), "after-failure")["job_id"]
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual((self.status(first)["exit_code"], self.status(first)["cleanup"]),
                         (13, "confirmed"))
        self.assertTrue((target / "partial").is_file())
        self.assertEqual(self.status(later)["state"], "SUCCEEDED")

    def test_initialization_rejects_replaced_cwd_before_owner_start(self):
        target = self.root / "new"
        ident = self.jobs.submit(self.actor, "touch unexpected", str(target), "replace",
                                 create_cwd=True)["job_id"]

        def replace(*_):
            target.rename(self.root / "moved")
            target.mkdir()

        with patch.object(dispatcher, "record_boundary", side_effect=replace):
            run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual((self.status(ident)["error"], self.status(ident)["cleanup"]),
                         ("OWNER_OR_CWD_CHANGED_BEFORE_START", "not_started"))
        self.assertFalse((target / "unexpected").exists())
        self.assertFalse((self.root / "moved" / "unexpected").exists())

    def test_queue_limit_includes_running_and_keeps_idempotent_retries(self):
        first = self.submit(["true"], "queue-first")
        self.assertEqual(self.jobs.claim()["id"], first)
        for index in range(31):
            self.submit(["true"], f"queued-{index}")
        with self.assertRaisesRegex(ValueError, "QUEUE_FULL"):
            self.submit(["true"], "overflow")
        self.assertEqual(self.submit(["true"], "queue-first"), first)
        self.jobs.finish(first, "SUCCEEDED", cleanup="confirmed")
        self.assertEqual(self.status(self.submit(["true"], "overflow"))["state"], "QUEUED")

    def test_optional_cleanup_index_on_existing_v1_is_idempotent_and_busy_safe(self):
        ident = self.submit("true", "cleanup-index")
        self.jobs.claim()
        self.jobs.finish(ident, "INTERRUPTED", cleanup="unconfirmed")
        before = self.status(ident)
        reader = Jobs(self.root, read_only=True)
        reader.verify_schema()
        with self.jobs.transaction() as conn:
            self.jobs.ensure_cleanup_index()
            self.assertNotIn("jobs_unconfirmed", {r[1] for r in conn.execute("PRAGMA index_list(jobs)")})
        writable = Jobs(self.root, create=False)
        writable.ensure_cleanup_index()
        writable.ensure_cleanup_index()
        reader.verify_schema()
        self.assertEqual(reader.recovery_count(), 1)
        self.assertEqual(self.status(ident), before)
        with reader.transaction(write=False) as conn:
            self.assertEqual(len(reader.reservations(conn)), 1)
            plans = conn.execute("EXPLAIN QUERY PLAN SELECT count(*) FROM jobs WHERE cleanup='unconfirmed'")
            self.assertTrue(any("jobs_unconfirmed" in row[3] for row in plans))

    def test_idle_poll_never_enters_writer_or_reservation_scan(self):
        with patch.object(self.jobs, "transaction", wraps=self.jobs.transaction) as transactions, \
                patch.object(self.jobs, "reservations") as reservations:
            run_pending(self.jobs, enabled=lambda: True)
        reservations.assert_not_called()
        self.assertTrue(all(call.kwargs.get("write") is False for call in transactions.call_args_list))

    def test_busy_claim_rolls_back_and_preserves_single_admission(self):
        ident = self.submit("printf 1 >> effect", "busy")
        for write in (True, False):
            # A reserved writer blocks BEGIN IMMEDIATE. A reader blocks COMMIT.
            with self.jobs.transaction(write=write) as blocker:
                blocker.execute("SELECT count(*) FROM jobs").fetchone()
                self.assertIsNone(self.jobs.claim())
                self.assertTrue(self.jobs.claim_deferred)
            self.assertEqual(self.status(ident)["state"], "QUEUED")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertFalse(self.jobs.claim_deferred)
        events = self.jobs.evidence(self.actor, ident, None, 0, 1)["events"]
        self.assertEqual([item["state"] for item in events], ["QUEUED", "RUNNING", "SUCCEEDED"])
        self.assertEqual((self.cwd / "effect").read_text(), "1")

    def two_waiting_jobs(self):
        other = self.root / "other"
        other.mkdir()
        folders = (self.cwd, other)
        command = "printf 1 >> begun; while [ ! -f release ]; do sleep .05; done"
        active = [self.jobs.submit(self.actor, command, str(folder), f"active-{i}")["job_id"]
                  for i, folder in enumerate(folders)]
        return folders, active

    def test_exclusive_lock_does_not_kill_workers_or_replay_jobs(self):
        from project_os_bridge.authenticated import serve_with_worker
        from project_os_bridge.core import DB_TIMEOUT

        folders, active = self.two_waiting_jobs()
        queued = self.submit("printf 1 >> later", "later")
        test = self

        class Server:
            started = should_exit = False

            def run(self):
                self.started = True
                test.await_condition(lambda: all((p / "begun").exists() for p in folders))
                with closing(sqlite3.connect(test.jobs.db)) as conn:
                    conn.execute("BEGIN EXCLUSIVE")
                    try:
                        (folders[0] / "release").touch()
                        time.sleep(DB_TIMEOUT + 0.6)
                    finally:
                        (folders[1] / "release").touch()
                test.await_condition(lambda: self.should_exit or test.status(queued)["terminal"])
                test.assertFalse(self.should_exit)

        serve_with_worker(Server(), self.jobs, Mock(), readiness=lambda: None)
        for ident in [*active, queued]:
            result = self.status(ident)
            self.assertEqual((result["state"], result["cleanup"]), ("SUCCEEDED", "confirmed"))
        self.assertEqual([(folder / "begun").read_text() for folder in folders], ["1", "1"])
        self.assertEqual((self.cwd / "later").read_text(), "1")

    def test_busy_finish_keeps_result_and_other_owner_running(self):
        folders, ids = self.two_waiting_jobs()
        with patch("project_os_bridge.core.WORKER_DB_TIMEOUT", 0.15), \
                patch.object(self.jobs, "finish", wraps=self.jobs.finish) as finish, \
                ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(run_pending, self.jobs, enabled=lambda: True)
            try:
                self.await_condition(lambda: all((p / "begun").exists() for p in folders))
                with self.jobs.transaction():
                    (self.cwd / "release").touch()
                    self.await_condition(lambda: finish.call_count >= 2 or pending.done())
                    self.assertFalse(pending.done())
                    self.assertEqual({call.args[0] for call in finish.call_args_list}, {ids[0]})
                    self.assertFalse((self.jobs.logs / ids[1] / "outcome.json").exists())
                self.await_condition(lambda: self.status(ids[0])["terminal"])
                self.assertEqual(self.status(ids[1])["state"], "RUNNING")
            finally:
                for folder in folders:
                    (folder / "release").touch()
            pending.result(timeout=10)
        for ident, folder in zip(ids, folders):
            events = self.jobs.evidence(self.actor, ident, None, 0, 1)["events"]
            self.assertEqual([event["state"] for event in events], ["QUEUED", "RUNNING", "SUCCEEDED"])
            self.assertEqual((folder / "begun").read_text(), "1")

    def test_busy_cleanup_preserves_reservation_until_next_observation(self):
        ident = self.submit("true", "lost")
        self.jobs.claim()
        self.jobs.finish(ident, "INTERRUPTED", cleanup="unconfirmed")
        with patch.object(dispatcher, "WORKER_DB_TIMEOUT", 0.05), self.jobs.transaction():
            dispatcher.reconcile_unconfirmed(self.jobs)
            self.assertEqual(self.status(ident)["cleanup"], "unconfirmed")
        dispatcher.reconcile_unconfirmed(self.jobs)
        self.assertEqual(self.status(ident)["cleanup"], "not_started")

    def test_busy_before_launch_does_not_repeat_directory_creation(self):
        directory = self.root / "new"
        ident = self.jobs.submit(self.actor, "true", str(directory), "create", create_cwd=True)["job_id"]
        job = self.jobs.claim()
        with patch("project_os_bridge.core.WORKER_DB_TIMEOUT", 0.1), \
                patch.object(self.jobs, "finish", wraps=self.jobs.finish) as finish, \
                ThreadPoolExecutor(max_workers=1) as pool:
            with self.jobs.transaction():
                pending = pool.submit(dispatcher.dispatch, self.jobs, job, lambda: True)
                self.await_condition(lambda: finish.called or pending.done())
            pending.result(timeout=5)
        result = self.status(ident)
        self.assertEqual((result["state"], result["cleanup"], result["error"]),
                         ("INTERRUPTED", "not_started", "WORKER_DATABASE_BUSY"))
        self.assertFalse(directory.exists())

    def test_revoke_during_exclusive_lock_stops_owner_before_database_unlocks(self):
        ident = self.submit("touch running; sleep 20", "revoke-locked")
        enabled = threading.Event()
        enabled.set()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(run_pending, self.jobs, enabled=enabled.is_set)
            try:
                self.await_condition(lambda: (self.cwd / "running").exists())
                with closing(sqlite3.connect(self.jobs.db)) as conn:
                    conn.execute("BEGIN EXCLUSIVE")
                    enabled.clear()
                    self.await_condition(lambda: (self.jobs.logs / ident / "outcome.json").exists())
            finally:
                enabled.clear()
            pending.result(timeout=10)
        self.assertEqual(self.status(ident)["state"], "INTERRUPTED")
        self.assertEqual(self.status(ident)["cleanup"], "confirmed")

    def test_claim_skips_overlap_and_reserves_unconfirmed_capacity(self):
        child = self.cwd / "child"
        child.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(child, target_is_directory=True)
        lost = self.submit("true", "lost")
        self.jobs.claim()
        self.jobs.attach(lost, identity(os.getpid()), str(self.cwd))
        self.jobs.finish(lost, "INTERRUPTED", cleanup="unconfirmed")
        blocked = self.jobs.submit(self.actor, "true", str(alias), "alias")["job_id"]
        parent = self.jobs.submit(self.actor, "true", str(self.root), "parent")["job_id"]
        independent = []
        for i in range(7):
            folder = self.root / f"independent-{i}"
            folder.mkdir()
            independent.append(self.jobs.submit(self.actor, "true", str(folder), f"independent-{i}")["job_id"])
        for ident in independent[:6]:
            self.assertEqual(self.jobs.claim()["id"], ident)
        self.assertIsNone(self.jobs.claim())
        self.assertEqual(self.status(independent[-1])["state"], "QUEUED")
        self.assertEqual(self.status(blocked)["cwd"], str(child))
        self.jobs.finish(independent[0], "SUCCEEDED", cleanup="confirmed")
        self.assertEqual(self.jobs.claim()["id"], independent[-1])
        self.assertEqual(self.status(parent)["state"], "QUEUED")

    def test_same_checkout_subdirectories_exclude_but_linked_worktree_can_run(self):
        subprocess.run(["git", "init", "-q", str(self.cwd)], check=True)
        git = ["git", "-C", str(self.cwd), "-c", "user.name=Fixture",
               "-c", "user.email=fixture@example.invalid", "-c", "core.hooksPath=/dev/null"]
        subprocess.run([*git, "commit", "--allow-empty", "-qm", "fixture"], check=True)
        linked = self.root / "linked"
        subprocess.run([*git, "worktree", "add", "--detach", "-q", str(linked)], check=True)
        left, right = self.cwd / "left", self.cwd / "right"
        left.mkdir()
        right.mkdir()
        ids = [self.jobs.submit(self.actor, ["true"], str(path), f"checkout-{i}")["job_id"]
               for i, path in enumerate((left, right, linked))]
        self.assertEqual(self.jobs.claim()["id"], ids[0])
        self.assertEqual(self.jobs.claim()["id"], ids[2])
        self.assertIsNone(self.jobs.claim())
        self.assertEqual(self.status(ids[1])["state"], "QUEUED")

    def test_json_in_google_header_is_withheld_even_on_traceback(self):
        # putheader fails locally, before endheaders could open a connection.
        task = """import http.client, json
client = http.client.HTTPConnection("example.invalid")
client.putrequest("GET", "/")
payload = json.dumps({"token": "ya29." + "fixture-local-only"}, indent=2)
client.putheader("Authorization", "Bearer " + payload)
"""
        ident = self.submit([sys.executable, "-c", task], "bad-header")
        run_pending(self.jobs, enabled=lambda: True)
        result = self.jobs.evidence(self.actor, ident, "stderr", 0, 64)
        self.assertEqual((result["state"], result["error"]), ("FAILED", "CREDENTIAL_OUTPUT_BLOCKED"))
        self.assertEqual((self.jobs.logs / ident / "stderr").read_bytes(), b"")
        self.assertTrue(result["log"]["withheld"])
        self.assertFalse(result["log"]["capture_complete"])
        self.assertEqual((result["log"]["text"], result["log"]["bytes_base64"]), ("", ""))

    def test_fragmented_credential_stops_only_its_job_and_never_replays(self):
        task = """import os, time, pathlib
os.write(1, b'{"accessTo')
time.sleep(0.1)
os.write(1, b'ken":"fixture-ephemeral"}')
time.sleep(3)
pathlib.Path("retried").touch()
"""
        argv = [sys.executable, "-c", task]
        ident = self.submit(argv, "fragmented")
        other = self.root / "other"
        other.mkdir()
        healthy = self.jobs.submit(self.actor, ["sh", "-c", "sleep 0.3; echo done"],
                                   str(other), "ordinary")["job_id"]
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["error"], "CREDENTIAL_OUTPUT_BLOCKED")
        self.assertEqual(self.status(ident)["cleanup"], "confirmed")
        self.assertFalse((self.cwd / "retried").exists())
        self.assertEqual(self.submit(argv, "fragmented"), ident)
        self.assertFalse(self.jobs.running())
        self.assertEqual((self.jobs.logs / ident / "stdout").read_bytes(), b"")
        self.assertEqual(self.status(healthy)["state"], "SUCCEEDED")
        self.assertEqual(self.jobs.evidence(self.actor, healthy, "stdout", 0, 10)["log"]["text"], "done\n")

    def test_legacy_log_is_checked_before_pagination_without_rewriting_it(self):
        ident = self.submit(["true"], "legacy")
        run_pending(self.jobs, enabled=lambda: True)
        path = self.jobs.logs / ident / "stderr"
        token = b"fixture-local-only"
        original = b"diagnostic\nAuthorization: Bearer " + token + b"\n"
        path.write_bytes(original)
        for cursor in (0, original.index(b"fixture") + 1):
            page = self.jobs.evidence(self.actor, ident, "stderr", cursor, 3)["log"]
            self.assertTrue(page["withheld"])
            self.assertFalse(page["capture_complete"] or page["has_more"])
            self.assertEqual((page["text"], page["bytes_base64"]), ("", ""))
        self.assertEqual(path.read_bytes(), original)

    def test_guard_keeps_indicators_across_every_split_and_preserves_safe_bytes(self):
        text = "fixture-only"
        value = text.encode()
        header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=")
        payload = base64.urlsafe_b64encode(b'{"fixture":true}').rstrip(b"=")
        for indicator in (b"ya29." + value, json.dumps({"access_token": text}).encode(),
                          b"clientSecret=" + value, b"Authorization: Bearer " + value,
                          b'{"refresh_token":\n"' + value + b'"}', header + b"." + payload + b"."):
            for split in range(1, len(indicator)):
                guard = OutputGuard()
                first = guard.feed(b"x" * 16383 + b" " + indicator[:split])
                second = guard.feed(indicator[split:])
                self.assertTrue(guard.blocked)
                self.assertFalse((first + second).strip(b"x "))
                self.assertEqual(guard.feed(b""), b"")
        guard = OutputGuard()
        chunks = [b"access_token: null\n", b"gcloud auth print-access-token\n",
                  b"Bearer authentication failed\n", b"client_secret = os.getenv(name)\n",
                  b"Authorization: Bearer [redacted]\n", b"\0\xff" * 12000, b""]
        self.assertEqual(b"".join(guard.feed(chunk) for chunk in chunks), b"".join(chunks))
        self.assertFalse(guard.blocked)

    def test_only_complete_masks_are_safe_in_fragmented_job_output(self):
        for prefix, end in ((b"Authorization: Bearer ", b"\n"), (b'{"accessToken":"', b'"}\n'),
                            (b"clientSecret=", b" ")):
            for suffix, blocked in ((b"REDACTED" + end, False), (b"redacted", False),
                                    (b"REDACTED-more", True), (b"redact", True),
                                    (b"REDACTED" + end + prefix + b"fixture-value", True)):
                line = prefix + suffix
                guard = OutputGuard()
                output = b"".join(guard.feed(bytes([byte])) for byte in line) + guard.feed(b"")
                self.assertEqual(guard.blocked, blocked)
                if not blocked:
                    self.assertEqual(output, line)

    def test_delegate_worker_keeps_only_verified_start_fields_and_filters_before_paging(self):
        from project_os_bridge.admin import monitor_snapshot
        web = self.checkout(self.cwd / "front", "Team/Web")
        with self.jobs.transaction() as conn:
            memory_scope.configure_project(conn, self.actor, "Store", ["team/web"])
        launcher = self.root / "luchtar"
        launcher.write_text("""#!/usr/bin/python3 -I
import json, sys
agent = sys.argv[2]
model = sys.argv[4]
print(json.dumps(dict(agent=agent, requested_model=model, requested_effort="medium")))
print(json.dumps(dict(observed_model=model, observed_effort="medium" if agent=="codex" else None,
                      preflight_effort="medium" if agent=="agy" else None)))
print("diagnostic", file=sys.stderr)
print("result")
""")
        launcher.chmod(0o700)
        def submit(agent, model, key, origin):
            argv = ["luchtar", "delegate", agent, "--model", model, "--effort", "medium", "--base", "private-arg"]
            return self.jobs.submit(self.actor, argv, str(web), key, "private-input", origin=origin)["job_id"]
        self.assertEqual(self.jobs.list(self.actor, {"agent": "agy"}, None, 1)["jobs"], [])
        ids = {}
        for agent, model in (("codex", "gpt-test"), ("claude", "claude-test"), ("agy", "gemini-test")):
            ids[agent] = submit(agent, model, agent, "chatgpt")
        with patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"]):
            run_pending(self.jobs, enabled=lambda: True)
        for agent, ident in ids.items():
            status = self.jobs.evidence(self.actor, ident, None, 0, 100)
            self.assertEqual((status["agent"], status["origin"], status["state"], status["cleanup"]),
                             (agent, "chatgpt", "SUCCEEDED", "confirmed"))
            self.assertEqual(status["observed_model"], status["requested_model"])
            self.assertEqual(status["observed_effort"], "medium" if agent == "codex" else None)
            self.assertEqual(status["preflight_effort"], "medium" if agent == "agy" else None)
            self.assertNotIn("private-", json.dumps(status))
            self.assertEqual(self.jobs.evidence(self.actor, ident, "stderr", 0, 4)["log"]["text"], "diag")
            self.assertTrue(self.jobs.evidence(self.actor, ident, "stdout", 0, 5)["log"]["has_more"])
        (web / "report").write_bytes(b"demo")
        ref = Artifacts(self.jobs).register(self.actor, ids["agy"], "report", None)
        self.assertEqual(self.jobs.evidence(self.actor, ids["agy"], None, 0, 10)["artifacts"][0]["sha256"],
                         ref["sha256"])
        for i in range(11):
            submit("agy", "gemini-test", str(i), "chatgpt")
        local = submit("agy", "private-input", "local", "local")
        self.assertIsNone(self.status(local)["requested_model"])
        self.assertEqual(self.jobs.list(self.actor, {"origin": "local"}, None, 1)["jobs"][0]["job_id"], local)
        page = monitor_snapshot(self.root, self.actor, None, agent="agy", origin="chatgpt", project="Store", page=1)
        self.assertEqual((page["total"], len(page["jobs"])), (12, 2))
        self.assertTrue(all(row["project"] == "Store" for row in page["jobs"]))
        shell = self.jobs.submit(self.actor, "echo luchtar delegate codex", str(web), "shell", origin="local")
        self.assertIsNone(shell["agent"])

    def test_exit_signal_pagination_and_git_independent_command(self):
        ident = self.submit([sys.executable, "-c", "import sys; sys.stdout.write('x'*300000); sys.exit(7)"], "one")
        signalled = self.submit("kill -TERM $$", "two")
        first = self.jobs.list(self.actor, None, None, 1)
        self.assertEqual(first["jobs"][0]["job_id"], signalled)
        self.assertEqual(self.jobs.list(self.actor, None, first["next_cursor"], 1)["jobs"][0]["job_id"], ident)
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["exit_code"], 7)
        self.assertEqual(self.status(signalled)["signal"], signal.SIGTERM)
        tail = self.jobs.evidence(self.actor, ident, "stdout", LOG_LIMIT - 2, 10)["log"]
        self.assertEqual((tail["text"], tail["truncated"], tail["has_more"]), ("xx", True, False))
        with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
            self.jobs.get("user_other", ident)

    def test_active_cancel_reaps_detached_descendant_and_preserves_exclusivity(self):
        code = ("import os, pathlib, signal, time; "
                "os.setsid(); signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "pathlib.Path('child').write_text(str(os.getpid())); time.sleep(60)")
        ident = self.submit([sys.executable, "-c", "import subprocess, sys, time; "
                             "subprocess.Popen([sys.executable, '-c', sys.argv[1]]); time.sleep(60)", code], "one")
        next_id = self.submit(["true"], "two")
        enabled = threading.Event()
        enabled.set()
        thread = threading.Thread(target=run_pending, args=(self.jobs,), kwargs={"enabled": enabled.is_set})
        thread.start()
        try:
            self.await_condition(lambda: (self.cwd / "child").is_file())
            pid = int((self.cwd / "child").read_text())
            self.assertEqual(self.status(next_id)["state"], "QUEUED")
            self.assertTrue(self.jobs.cancel(self.actor, ident)["cancellation_requested"])
            self.await_condition(lambda: self.status(ident)["terminal"])
            self.assertEqual(self.status(ident)["state"], "CANCELLED")
            self.assertEqual(self.status(ident)["cleanup"], "confirmed")
            self.assertFalse(Path(f"/proc/{pid}").exists())
        finally:
            enabled.clear()
            thread.join(10)
        self.assertFalse(thread.is_alive())

    def test_worker_loss_reconciles_multiple_owners_without_replaying_effect(self):
        folders = [self.cwd, self.root / "second"]
        ids = [self.jobs.submit(self.actor, "echo launched >> count; sleep 60", str(folder),
                                f"restart-{i}", create_cwd=i == 1)["job_id"] for i, folder in enumerate(folders)]
        code = ("from pathlib import Path; import sys; from project_os_bridge.core import Jobs; "
                "from project_os_bridge.worker import run_pending; "
                "run_pending(Jobs(Path(sys.argv[1])), enabled=lambda: True)")
        worker = subprocess.Popen([sys.executable, "-c", code, str(self.root)], stdin=subprocess.DEVNULL)
        try:
            self.await_condition(lambda: all((folder / "count").is_file() for folder in folders))
            worker.kill()
            worker.wait(timeout=5)
            run_pending(self.jobs, enabled=lambda: True)
            for ident, folder in zip(ids, folders):
                self.assertEqual(self.status(ident)["state"], "INTERRUPTED")
                self.await_condition(lambda: reconcile(self.jobs, self.actor, ident)["cleanup"] == "confirmed")
                self.assertEqual(reconcile(self.jobs, self.actor, ident)["effects"], "verification_required")
                self.assertEqual((folder / "count").read_text(), "launched\n")
            run_pending(self.jobs, enabled=lambda: True)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)

    def test_reconnect_does_not_restore_previous_execution_generation(self):
        from project_os_bridge.admin import marker, withdraw
        from project_os_bridge.authenticated import serve_with_worker
        from project_os_bridge.workos_auth import BROWSER_ACCESS, Verifier

        instance = self.root / "instance"
        state = instance / "state"
        state.mkdir(parents=True, mode=0o700)
        instance.chmod(0o700)
        jobs = Jobs(state)
        verifier = Verifier("https://fixture.authkit.app", "https://api.openai.com/v1/mcp/tunnel_fixture",
                            self.actor, state)
        marker(state, BROWSER_ACCESS, True)
        folders = [self.cwd, self.root / "another"]
        folders[1].mkdir()
        ids = [jobs.submit(self.actor, "touch running; sleep 60", str(folder), f"generation-{i}")["job_id"]
               for i, folder in enumerate(folders)]
        queued = jobs.submit(self.actor, "touch unintended", str(self.cwd), "queued")["job_id"]

        test = self

        class Server:
            started = should_exit = False

            def run(self):
                self.started = True
                test.await_condition(lambda: all((folder / "running").is_file() for folder in folders))
                result = withdraw(instance, Maintenance(instance, test.root), stopping=False)
                test.assertTrue(result["browser_revoked"])
                marker(state, BROWSER_ACCESS, True)
                test.await_condition(lambda: all(jobs.get(test.actor, ident)["terminal"] for ident in ids))
                self.should_exit = True

        serve_with_worker(Server(), jobs, verifier, readiness=lambda: None)
        for ident in ids:
            self.assertEqual((jobs.get(self.actor, ident)["state"], jobs.get(self.actor, ident)["cleanup"]),
                             ("INTERRUPTED", "confirmed"))
        self.assertEqual(jobs.get(self.actor, queued)["state"], "CANCELLED")
        self.assertFalse((self.cwd / "unintended").exists())

    def test_artifact_tamper_or_delivery_failure_preserves_job_result(self):
        ident = self.submit("printf hello > artifact", "one")
        run_pending(self.jobs, enabled=lambda: True)
        source = self.cwd / "artifact"
        blobs = Artifacts(self.jobs)
        result = blobs.register(self.actor, ident, "artifact", None)
        self.assertEqual(result["artifact_id"], blobs.register(self.actor, ident, "artifact", None)["artifact_id"])
        alias = blobs.register(self.actor, ident, "artifact", "other label")
        with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
            self.jobs.list_artifacts("user_other", ident)
        with self.assertRaisesRegex(ValueError, "ARTIFACT_NOT_FOUND"):
            blobs.get("user_other", result["artifact_id"])
        source.write_bytes(b"other")
        self.assertEqual(blobs.get(self.actor, result["artifact_id"])["inline_base64"], "aGVsbG8=")
        blobs.remove(self.actor, result["artifact_id"])
        stored = Path(alias["location"])
        self.assertTrue(stored.exists())
        stored.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_INTEGRITY_ERROR"):
            blobs.get(self.actor, alias["artifact_id"])
        self.assertEqual(self.status(ident)["state"], "SUCCEEDED")
        blobs.remove(self.actor, alias["artifact_id"])
        self.assertFalse(stored.exists())

    def test_artifact_dedup_needs_no_second_copy_and_allows_more_than_32_refs(self):
        ident = self.submit(["true"], "refs")
        (self.cwd / "one").write_bytes(b"1234")
        (self.cwd / "two").write_bytes(b"1234")
        blobs = Artifacts(self.jobs)
        first = blobs.register(self.actor, ident, "one", None)
        with patch("project_os_bridge.artifacts.tempfile.mkstemp", side_effect=OSError(errno.ENOSPC, "fixture")) as stage:
            retry = blobs.register(self.actor, ident, "one", None)
            aliases = [blobs.register(self.actor, ident, "two", f"copy {index}") for index in range(35)]
        stage.assert_not_called()
        self.assertEqual(first["artifact_id"], retry["artifact_id"])
        self.assertEqual(len({first["artifact_id"], *(item["artifact_id"] for item in aliases)}), 36)
        self.assertEqual({item["location"] for item in aliases}, {first["location"]})
        self.assertEqual(base64.b64decode(blobs.get(self.actor, aliases[-1]["artifact_id"])["inline_base64"]), b"1234")
        self.assertEqual(first["sha256"], hashlib.sha256(b"1234").hexdigest())
        self.assertEqual(blobs.get(self.actor, first["artifact_id"], cursor=1, limit=2)["page"]["bytes_base64"], "MjM=")
        with blobs.locked(), self.assertRaisesRegex(ValueError, "ARTIFACT_STORE_BUSY"):
            blobs.register(self.actor, ident, "two", "concurrent")
        self.assertEqual(sorted(p.name for p in blobs.root.iterdir()), [".lock", first["sha256"]])
        Path(first["location"]).write_bytes(b"123x")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_INTEGRITY_ERROR"):
            blobs.register(self.actor, ident, "two", "bad copy")
        refs = self.jobs.evidence(self.actor, ident, None, 0, 1)["artifacts"]
        self.assertEqual(len(refs), 36)

    def test_artifact_io_and_commit_failures_leave_only_complete_references(self):
        ident = self.submit(["true"], "failures")
        source = self.cwd / "source"
        source.write_bytes(b"previous bytes")
        blobs = Artifacts(self.jobs)
        first = blobs.register(self.actor, ident, source.name, None)
        source.write_bytes(b"new bytes")
        target = blobs.root / hashlib.sha256(b"new bytes").hexdigest()
        with patch("project_os_bridge.artifacts.os.fsync", side_effect=OSError(errno.ENOSPC, "fixture")):
            with self.assertRaises(OSError) as failure:
                blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        self.assertFalse(target.exists())
        self.assertFalse(list(blobs.root.glob(".staged-*")))

        fsync = os.fsync

        def fail_directory_sync(fd):
            if target.exists():
                raise OSError(errno.EIO, "fixture")
            return fsync(fd)

        with patch("project_os_bridge.artifacts.os.fsync", side_effect=fail_directory_sync):
            with self.assertRaises(OSError) as failure:
                blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(failure.exception.errno, errno.EIO)
        self.assertEqual(target.read_bytes(), b"new bytes")

        transaction = self.jobs.transaction

        @contextmanager
        def reject_commit(*, write=True):
            with transaction(write=write) as conn:
                yield conn
                if write:
                    conn.set_authorizer(lambda op, arg, *_: sqlite3.SQLITE_DENY
                                        if op == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT" else sqlite3.SQLITE_OK)

        with patch.object(self.jobs, "transaction", reject_commit), self.assertRaises(sqlite3.DatabaseError):
            blobs.register(self.actor, ident, source.name, None)
        refs = self.jobs.evidence(self.actor, ident, None, 0, 1)["artifacts"]
        self.assertEqual([item["artifact_id"] for item in refs], [first["artifact_id"]])
        self.assertEqual(Path(first["location"]).read_bytes(), b"previous bytes")

        # Failure during explicit cleanup leaves the orphan available for a
        # later cleanup or a registration of the same verified bytes.
        with patch.object(Path, "unlink", side_effect=OSError(errno.EIO, "fixture")):
            with self.assertRaises(OSError):
                blobs.remove_orphans()
        self.assertEqual(target.read_bytes(), b"new bytes")
        blobs.remove_orphans()
        self.assertFalse(target.exists())
        self.assertEqual(Path(first["location"]).read_bytes(), b"previous bytes")
        copied = blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(base64.b64decode(copied["inline_base64"]), b"new bytes")

    def test_artifact_source_change_never_publishes_a_reference(self):
        ident = self.submit(["true"], "source-change")
        source = self.cwd / "source"
        source.write_bytes(b"before")
        blobs = Artifacts(self.jobs)
        read_source = blobs.read_source

        def change_source(data, before, authorize, consume):
            if consume.__name__ == "write":
                source.write_bytes(b"edited")
            return read_source(data, before, authorize, consume)

        with patch.object(blobs, "read_source", change_source):
            with self.assertRaisesRegex(ValueError, "ARTIFACT_SOURCE_CHANGED"):
                blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(self.jobs.evidence(self.actor, ident, None, 0, 1)["artifacts"], [])
        self.assertEqual([p.name for p in blobs.root.iterdir()], [".lock"])

    def test_artifact_checks_staged_bytes_before_publishing_reference(self):
        ident = self.submit(["true"], "staged-corruption")
        source = self.cwd / "source"
        source.write_bytes(b"before")
        blobs = Artifacts(self.jobs)
        read_source = blobs.read_source

        def corrupt_copy(data, before, authorize, consume):
            if consume.__name__ == "write":
                return read_source(data, before, authorize, lambda block: consume(b"x" * len(block)))
            return read_source(data, before, authorize, consume)

        with patch.object(blobs, "read_source", corrupt_copy):
            with self.assertRaisesRegex(ValueError, "ARTIFACT_INTEGRITY_ERROR"):
                blobs.register(self.actor, ident, source.name, None)
        self.assertEqual(source.read_bytes(), b"before")
        self.assertEqual(self.jobs.evidence(self.actor, ident, None, 0, 1)["artifacts"], [])
        self.assertEqual([p.name for p in blobs.root.iterdir()], [".lock"])

    def test_long_unicode_report_survives_truncation_and_failed_delivery(self):
        name = "informe técnico 東京.md"
        line = "Evidencia: ./directorio válido/ámbito 🚀\n"
        expected = (line * 8000).encode()
        task = ("import pathlib, sys; name, line = sys.argv[1:]; raw = (line * 8000).encode(); "
                "pathlib.Path(name).write_bytes(raw); sys.stdout.buffer.write(raw)")
        ident = self.submit([sys.executable, "-c", task, name, line], "report")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["state"], "SUCCEEDED")
        blobs = Artifacts(self.jobs)
        report = blobs.register(self.actor, ident, str(self.cwd / name), "evidencia")
        attempt = self.submit(["false"], "delivery-denied-fixture")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(attempt)["exit_code"], 1)
        self.assertEqual(report["sha256"], hashlib.sha256(expected).hexdigest())
        self.assertGreater(len(expected), LOG_LIMIT)
        cursor, log_data, file_data = 0, bytearray(), bytearray()
        while True:
            log = self.jobs.evidence(self.actor, ident, "stdout", cursor, 4093)["log"]
            log_data.extend(base64.b64decode(log["bytes_base64"]))
            self.assertTrue(log["truncated"])
            self.assertFalse(log["capture_complete"])
            if not log["has_more"]:
                break
            cursor = log["next_cursor"]
        self.assertEqual(log_data, expected[:LOG_LIMIT])
        cursor = 0
        while True:
            read = blobs.get(self.actor, report["artifact_id"], cursor=cursor, limit=4093)
            self.assertEqual(read["sha256"], report["sha256"])
            self.assertFalse(read["verified"])
            page = read["page"]
            file_data.extend(base64.b64decode(page["bytes_base64"]))
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual(file_data, expected)
        self.assertTrue(blobs.get(self.actor, report["artifact_id"])["verified"])
        self.assertEqual(self.jobs.submit(self.actor, [sys.executable, "-c", task, name, line],
                                         str(self.cwd), "report")["job_id"], ident)

    def test_same_boot_needs_empty_cgroup_even_if_owner_pid_is_reused(self):
        # Real Linux processes and durable SQLite, with a disposable fixture
        # for the user-systemd cgroup filesystem that CI cannot administer.
        service = Maintenance(self.root, self.root)
        service.state = self.root
        ident = self.submit(
            "echo launched >> count; exec " + shlex.quote(sys.executable) + " -c "
            + shlex.quote("import os, pathlib, time; os.setsid(); pathlib.Path('descendant').write_text(str(os.getpid())); time.sleep(60)"),
            "lost")
        code = ("from pathlib import Path; import sys; from project_os_bridge.core import Jobs; "
                "from project_os_bridge.worker import run_pending; "
                "run_pending(Jobs(Path(sys.argv[1])), enabled=lambda: True)")
        # Adopt the synthetic orphan so the test can reap it even in CI.
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        previous = ctypes.c_int()
        self.assertEqual(prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(prctl, 36, previous.value, 0, 0, 0)
        worker = subprocess.Popen([sys.executable, "-c", code, str(self.root)], stdin=subprocess.DEVNULL)
        self.addCleanup(worker.wait, 5)
        self.addCleanup(lambda: worker.kill() if worker.poll() is None else None)
        self.await_condition(lambda: (self.cwd / "descendant").exists())
        descendant = int((self.cwd / "descendant").read_text())
        descendant_identity = identity(descendant)
        self.assertIsNotNone(descendant_identity)
        saved = json.loads(self.jobs.running()[0]["process"])
        os.kill(saved["pid"], signal.SIGSTOP)
        worker.kill()
        worker.wait(timeout=5)
        os.kill(saved["pid"], signal.SIGKILL)
        os.waitpid(saved["pid"], 0)

        def reap_descendant():
            if identity(descendant) == descendant_identity:
                os.kill(descendant, signal.SIGKILL)
                os.waitpid(descendant, 0)

        self.addCleanup(reap_descendant)
        group = self.root / dispatcher.UNIT
        group.mkdir()
        (self.root / "cgroup.controllers").touch()
        events = group / "cgroup.events"
        events.write_text("populated 1\nfrozen 0\n")
        log_dir = self.jobs.logs / ident
        boundary = log_dir / "boundary.json"
        boundary.write_text(json.dumps({"group": "/" + group.name,
            "device": group.stat().st_dev, "inode": group.stat().st_ino, "root_inode": self.root.stat().st_ino}))
        boundary.chmod(0o600)
        later = self.submit("echo fresh >> count", "after-loss")
        reused = {**saved, "start": saved["start"] + 1}
        with (patch.object(dispatcher, "CGROUP_ROOT", self.root),
              patch.object(dispatcher, "identity", side_effect=lambda pid: reused if pid == saved["pid"] else identity(pid))):
            run_pending(self.jobs, enabled=lambda: True)
            self.assertEqual(self.status(ident)["state"], "INTERRUPTED")
            self.assertFalse(reconcile(self.jobs, self.actor, ident)["owner_observed"])
            self.assertEqual(self.status(later)["state"], "QUEUED")
            with self.assertRaisesRegex(RuntimeError, "unconfirmed cleanup"):
                service.idle_jobs()
            self.assertIsNotNone(identity(descendant))
            reap_descendant()
            events.write_text("populated 0\nfrozen 0\n")
            run_pending(self.jobs, enabled=lambda: True)
            service.idle_jobs()
            status = self.status(ident)
            self.assertEqual((status["state"], status["cleanup"], status["exit_code"], status["effects"]),
                             ("INTERRUPTED", "confirmed", None, "verification_required"))
            self.assertEqual(self.status(later)["state"], "SUCCEEDED")
            self.assertEqual((self.cwd / "count").read_text(), "launched\nfresh\n")

    def test_new_boot_reconciles_previous_generation_without_a_boundary(self):
        ident = self.submit(["false"], "old-boot")
        self.jobs.claim()
        saved = {**identity(os.getpid()), "boot": "old-boot-fixture"}
        self.jobs.attach(ident, saved, str(self.cwd))
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual((self.status(ident)["state"], self.status(ident)["cleanup"]),
                         ("INTERRUPTED", "boot_changed"))

    def test_revocation_during_boundary_capture_keeps_command_unstarted(self):
        ident = self.submit("printf launched > count", "revoked-before-start")
        enabled = threading.Event()
        enabled.set()
        with patch.object(dispatcher, "record_boundary", side_effect=lambda *_: enabled.clear()):
            run_pending(self.jobs, enabled=enabled.is_set)
        self.assertFalse((self.cwd / "count").exists())
        self.assertEqual((self.status(ident)["state"], self.status(ident)["cleanup"]),
                         ("INTERRUPTED", "not_started"))

    def test_checkout_existing_git_worktree_uses_same_runner(self):
        ident = self.submit("git init -q && git status --porcelain && printf dirty > untracked", "one")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.status(ident)["state"], "SUCCEEDED")
        later = self.submit(["git", "status", "--porcelain"], "two")
        run_pending(self.jobs, enabled=lambda: True)
        self.assertEqual(self.jobs.evidence(self.actor, later, "stdout", 0, 100)["log"]["text"], "?? untracked\n")

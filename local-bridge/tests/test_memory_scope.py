"""Scope mistakes must fail before returning or changing notes."""
from contextlib import chdir
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import memory, memory_scope
from project_os_bridge.core import Jobs, check_idle_jobs

WEB = "team/frontend"
API = "team/backend"
OTHER = "team/other"


class MemoryScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.jobs = Jobs(self.root)
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("PROJECT_OS_JOB_EVIDENCE", None)
        self.front = memory.Scope("alice", WEB)
        self.back = memory.Scope("alice", API)
        self.pair = memory.Scope("alice", WEB, API)
        self.peer = memory.Scope("alice", API, WEB)
        self.note = memory.Entry(topic="policy", kind="decision", summary="Formato estable",
                                 expected_version=0, request_key="same")

    def configure(self, op, repo=WEB, target=API):
        with self.jobs.transaction() as conn:
            return memory_scope.configure(conn, "alice", op, repo, target)

    def write(self, scope, **changes):
        return memory.record(self.jobs, scope, self.note.model_copy(update=changes), surface="cli")

    def read(self, scope, **filters):
        return memory.context(self.jobs, scope, **filters)

    def suggest(self, scope, text="Decisión: formato estable"):
        excerpts = memory.Excerpts(fragments=[text], selections=[dict(fragment=0, kind="decision", topic="policy")])
        return memory.suggest(self.jobs, scope, excerpts)

    def denied(self, scope, error):
        before = self.jobs.db.read_bytes()
        for operation in (lambda: self.read(scope), lambda: self.read(scope, version=1),
                          lambda: self.read(scope, search=memory.Search(query="formato", expand=True, depth=3)),
                          lambda: self.suggest(scope), lambda: self.write(scope)):
            with self.assertRaisesRegex(ValueError, error):
                operation()
        self.assertEqual(before, self.jobs.db.read_bytes())

    def checkout(self, name, url):
        path = self.root / name
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "remote", "add", "origin", url], cwd=path, check=True)
        return path

    def test_checkout_overrides_neither_repository_nor_git_environment(self):
        web = self.checkout("web", "git@github.com:Team/Frontend.git")
        back = self.checkout("api", "https://github.com/team/backend.git")
        sub = web / "src"
        sub.mkdir()
        with chdir(sub), patch.dict(os.environ, {"GIT_DIR": str(back / ".git"), "GIT_WORK_TREE": str(back)}):
            self.assertEqual(memory.Scope.terminal("alice", WEB.upper(), None), self.front)
            with self.assertRaisesRegex(ValueError, "MEMORY_REPOSITORY_MISMATCH"):
                memory.Scope.terminal("alice", API, None)
        self.assertEqual(memory_scope.checkout_repository(back), API)
        with self.assertRaisesRegex(ValueError, "MEMORY_CHECKOUT_REQUIRED"):
            memory_scope.checkout_repository(self.root)

    def test_untrusted_or_ambiguous_checkout(self):
        bad = self.checkout("bad", "https://example.org/team/frontend.git")
        with self.assertRaisesRegex(ValueError, "AMBIGUOUS_ORIGIN"):
            memory_scope.checkout_repository(bad)
        for name, key in (("multi", "remote.origin.url"), ("split", "remote.origin.pushurl")):
            root = self.checkout(name, "ssh://git@github.com/team/frontend.git")
            subprocess.run(["git", "config", "--add", key, "https://github.com/team/backend"], cwd=root, check=True)
            with self.assertRaisesRegex(ValueError, "AMBIGUOUS_ORIGIN"):
                memory_scope.checkout_repository(root)

    def register(self, repo=WEB, operation="bind", actor="alice"):
        path = self.root / repo.split("/")[1]
        if not path.exists():
            self.checkout(path.name, "https://github.com/" + repo)
        with chdir(path), self.jobs.transaction() as conn:
            result = memory_scope.configure_project(conn, actor, operation, repo)
        return result.get("project_ref")

    def test_one_session_cannot_switch_even_with_another_valid_reference(self):
        self.write(self.front)
        self.write(self.back)
        self.configure("link")
        web, api = self.register(), self.register(API)
        self.assertEqual(web, self.register())
        self.assertNotEqual(web, api)
        chat = memory_scope.Conversation("alice", "chat", "login")
        for repo, ref in ((WEB, api), (API, web), (API, ""), (WEB, WEB)):
            with self.assertRaisesRegex(ValueError, "MISMATCH|PROJECT_REQUIRED"):
                chat.resolve(self.jobs, repo, ref, lambda: None)
        self.assertEqual(chat.current(self.jobs), "")
        grant = chat.resolve(self.jobs, WEB, web, lambda: None)
        self.assertEqual(chat.resolve(self.jobs, WEB, web, lambda: None), grant)
        scope = memory.Scope("alice", WEB, binding=grant)
        self.assertEqual(self.read(scope)["version"], 1)
        for login in ("login", "renewal"):
            with self.assertRaisesRegex(ValueError, "MISMATCH"):
                memory_scope.Conversation("alice", "chat", login).resolve(self.jobs, API, api, lambda: None)
        self.denied(memory.Scope("alice", API, binding=grant), "MISMATCH")
        self.denied(memory.Scope("alice", API, WEB, binding=grant), "MISMATCH")
        self.denied(memory.Scope("bob", WEB, binding=grant), "PROJECT_REQUIRED")
        with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
            memory_scope.Conversation("bob", "chat", "login").resolve(self.jobs, WEB, web, lambda: None)
        self.assertEqual(chat.current(self.jobs), grant)

    def test_conflicting_first_reads_are_serialized(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        chat = memory_scope.Conversation("alice", "chat", "login")
        projects = [(repo, self.register(repo)) for repo in (WEB, API)]
        barrier = Barrier(2)

        def read(project):
            barrier.wait(timeout=5)
            try:
                return chat.resolve(self.jobs, *project, lambda: None)
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            grants = list(pool.map(read, projects))
        self.assertCountEqual(grants, [chat.current(self.jobs), "MEMORY_REPOSITORY_MISMATCH"])

    def test_revoked_grants_do_not_follow_a_new_registration_or_login(self):
        chat = memory_scope.Conversation("alice", "chat", "first")
        ref = self.register()
        initial = chat.resolve(self.jobs, WEB, ref, lambda: None)
        renewed = memory_scope.Conversation("alice", "chat", "second")
        self.assertEqual(renewed.current(self.jobs), "")
        active = renewed.resolve(self.jobs, WEB, ref, lambda: None)
        self.denied(memory.Scope("alice", WEB, binding=initial), "PROJECT_REQUIRED")
        self.register(operation="unbind")
        replacement = self.register()
        self.assertNotEqual(ref, replacement)
        with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
            renewed.resolve(self.jobs, WEB, ref, lambda: None)
        self.assertNotEqual(renewed.resolve(self.jobs, WEB, replacement, lambda: None), active)
        self.denied(memory.Scope("alice", WEB, binding=active), "PROJECT_REQUIRED")

    def test_legacy_chat_and_early_jobs_cannot_grant_access(self):
        with self.jobs.transaction() as conn:
            conn.execute("CREATE TABLE memory_chats(principal, chat, repository)")
            conn.execute("INSERT INTO memory_chats VALUES (?, ?, ?)", ("alice", "old", WEB))
        chat = memory_scope.Conversation("alice", "old", "login")
        web = self.register()
        early = chat.current(self.jobs)
        self.assertEqual(early, "")
        grant = chat.resolve(self.jobs, WEB, web, lambda: None)
        self.denied(memory.Scope("alice", WEB, binding=early), "PROJECT_REQUIRED")
        back = self.checkout("back", "https://github.com/team/backend")
        with patch.dict(os.environ, {"PROJECT_OS_JOB_EVIDENCE": "job", "LUCHTAR_MEMORY_BINDING": grant}):
            with self.assertRaisesRegex(ValueError, "LOCAL_CONFIRMATION"):
                memory_scope.confirm_project("bind")
            with chdir(back):
                self.denied(memory.Scope.terminal("alice", API, None), "MISMATCH")

    def test_registration_rechecks_the_checkout(self):
        back = self.checkout("back", "https://github.com/team/backend")
        with chdir(back), self.jobs.transaction() as conn:
            with self.assertRaisesRegex(ValueError, "CHECKOUT_CHANGED"):
                memory_scope.configure_project(conn, "alice", "bind", WEB)

    def test_link_and_pairing_are_local_interactive_actions(self):
        web = self.checkout("web", "https://github.com/team/frontend")
        back = self.checkout("api", "https://github.com/team/backend")
        terminal = Mock()
        terminal.isatty.return_value = False
        with chdir(web), patch("sys.stdin", terminal), patch("sys.stderr", terminal):
            with self.assertRaisesRegex(ValueError, "LOCAL_CONFIRMATION"):
                memory_scope.confirm("link", str(back))
            terminal.isatty.return_value = True
            terminal.readline.return_value = "wrong\n"
            with self.assertRaisesRegex(ValueError, "CANCELLED"):
                memory_scope.confirm("link", str(back))
            terminal.readline.return_value = WEB + "\n"
            self.assertEqual(memory_scope.confirm("link", str(back)), (WEB, API))
            self.assertEqual(memory_scope.confirm("unlink", API), (WEB, API))

    def test_pair_has_its_own_versions_idempotency_history_and_suggestions(self):
        self.write(self.front, summary="Interfaz privada")
        self.write(self.back, summary="Servidor privado")
        self.denied(self.pair, "PAIR_NOT_LINKED")
        self.configure("link")
        self.assertEqual(self.read(self.pair)["version"], 0)
        self.assertNotIn("compare", self.suggest(self.pair)["candidates"][0])
        self.write(self.pair)
        self.assertTrue(self.write(self.peer)["reused"])
        self.assertEqual(self.suggest(self.peer)["candidates"][0]["compare"]["version"], 1)
        self.write(self.peer, expected_version=1, request_key="second", summary="Formato nuevo", related=[1])
        result = self.read(self.pair, search=memory.Search(query="nuevo", depth=3, expand=True))
        self.assertEqual((result["repository"], result["shared_with"]), (WEB, API))
        self.assertEqual([x["summary"] for x in result["entries"]], ["Formato nuevo", "Formato estable"])
        self.assertEqual([e["version"] for e in self.read(self.peer, after=0)["entries"]], [1, 2])
        for scope, expected in ((self.front, "Interfaz privada"), (self.back, "Servidor privado")):
            note, = self.read(scope)["entries"]
            self.assertEqual(note["summary"], expected)
            self.assertFalse(self.read(scope, search=memory.Search(query="nuevo", depth=3, expand=True))["entries"])
        self.denied(memory.Scope("bob", WEB, API), "PAIR_NOT_LINKED")
        self.configure("unlink", API, WEB)
        self.denied(self.peer, "PAIR_NOT_LINKED")
        self.denied(self.pair, "PAIR_NOT_LINKED")
        self.configure("link", API, WEB)
        self.assertEqual(self.read(self.pair)["version"], 2)
        check_idle_jobs(self.root)

    def test_pairs_are_not_transitive_and_never_accept_a_private_version(self):
        self.configure("link")
        self.configure("link", API, OTHER)
        self.write(self.front)
        self.write(self.pair)
        third = memory.Scope("alice", API, OTHER)
        self.assertEqual(self.read(self.front)["linked_repositories"], [API])
        self.assertEqual(self.read(self.back)["linked_repositories"], [WEB, OTHER])
        self.assertNotIn("linked_repositories", self.read(memory.Scope("bob", WEB)))
        self.assertNotIn("linked_repositories", self.read(third))
        self.assertEqual(self.read(third)["version"], 0)
        with self.assertRaisesRegex(ValueError, "INVALID_MEMORY_LINK"):
            self.write(third, related=[1])
        self.denied(memory.Scope("alice", WEB, OTHER), "PAIR_NOT_LINKED")
        with self.assertRaisesRegex(ValueError, "DISTINCT_REPOSITORIES"):
            self.configure("link", WEB, WEB.upper())
        with self.assertRaisesRegex(ValueError, "INVALID_REPOSITORY"):
            memory.Scope("alice", API + "|" + WEB)
        with self.assertRaisesRegex(ValueError, "SHARED_SOURCE_AMBIGUOUS"):
            self.write(third, issue=17)

    def test_unlink_during_ranking_blocks_the_response(self):
        self.configure("link")
        self.write(self.pair)

        def revoke(*args, **kwargs):
            self.configure("unlink")
            return "missing", "missing", []

        with patch.object(memory.memory_search, "rank", side_effect=revoke):
            with self.assertRaisesRegex(ValueError, "PAIR_NOT_LINKED"):
                self.read(self.peer, search=memory.Search(query="formato"))

    def test_unbind_during_suggestion_blocks_the_response(self):
        chat = memory_scope.Conversation("alice", "chat", "login")
        grant = chat.resolve(self.jobs, WEB, self.register(), lambda: None)
        scope = memory.Scope("alice", WEB, binding=grant)
        with patch.object(memory, "_review", side_effect=lambda *args: self.register(operation="unbind")):
            with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
                self.suggest(scope)

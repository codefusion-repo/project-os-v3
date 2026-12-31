"""Scope mistakes must fail before returning or changing notes."""
from contextlib import chdir
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import admin, memory, memory_scope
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
        self.ref = self.register()
        self.front = self.scope(WEB)
        self.back = self.scope(API)
        self.note = memory.Entry(topic="policy", kind="decision", summary="Formato estable",
                                 expected_version=0, request_key="same")

    def register(self, repos=(WEB, API), name="Store", actor="alice"):
        with self.jobs.transaction() as conn:
            return memory_scope.configure_project(conn, actor, name, repos).get("project_ref")

    def scope(self, repo, actor="alice"):
        with self.jobs.transaction(write=False) as conn:
            return memory.Scope.resolve(conn, actor, repository=repo)

    def chat(self, reference=None, *, login="login", actor="alice", key="chat"):
        return memory_scope.Conversation(actor, key, login).resolve(self.jobs, reference, lambda: None)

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

    def test_stale_selection_cannot_reactivate_overwrite_or_revoke_a_project(self):
        with self.jobs.transaction(write=False) as conn:
            seen, = memory_scope.project_list(conn, "alice")
        self.register(None)
        before = self.jobs.db.read_bytes()
        change = Mock()
        with patch("sys.stdin") as terminal, patch("sys.stderr"):
            for operation, revision in (("bind", seen["revision"]), ("unbind", seen["revision"]), ("bind", 0)):
                args = SimpleNamespace(operation=operation, name="Store", paths=[], expect_revision=revision)
                with self.assertRaisesRegex(ValueError, "MEMORY_PROJECT_CHANGED"):
                    admin._memory_project(args, self.jobs, "alice", change)
            terminal.readline.assert_not_called()
        change.assert_not_called()
        self.assertEqual(before, self.jobs.db.read_bytes())

    def test_different_origin_after_selection_cannot_import_an_unselected_history(self):
        web = self.checkout("web", "https://github.com/" + WEB)
        seen = memory_scope.checkout_repository(web)
        subprocess.run(["git", "remote", "set-url", "origin", "https://github.com/" + OTHER], cwd=web, check=True)
        args = SimpleNamespace(operation="bind", name="New", paths=[web], expect_revision=0, expect_origin=[seen])
        before = self.jobs.db.read_bytes()
        change = Mock()
        with patch("sys.stdin"), patch("sys.stderr"), self.assertRaisesRegex(ValueError, "MEMORY_CHECKOUT_CHANGED"):
            admin._memory_project(args, self.jobs, "alice", change)
        change.assert_not_called()
        self.assertEqual(before, self.jobs.db.read_bytes())

    def test_job_scope_reports_membership_without_decisions_or_binding(self):
        self.write(self.front)
        access = self.chat(self.ref)
        web = self.checkout("web", "git@github.com:Team/Frontend.git")
        args = SimpleNamespace(operation="scope", repository=None)
        with chdir(web), patch.dict(os.environ, {"PROJECT_OS_JOB_EVIDENCE": "fixture",
                                                 "LUCHTAR_MEMORY_BINDING": access.binding}):
            self.assertEqual(admin.project_memory(args, "alice", self.root),
                             {**access.describe(), "revision": access.revision})
            self.register([WEB])
            with self.assertRaisesRegex(ValueError, "MEMORY_PROJECT_REQUIRED"):
                admin.project_memory(args, "alice", self.root)

    def test_checkout_overrides_neither_repository_nor_git_environment(self):
        web = self.checkout("web", "git@github.com:Team/Frontend.git")
        back = self.checkout("api", "https://github.com/team/backend.git")
        sub = web / "src"
        sub.mkdir()
        with chdir(sub), patch.dict(os.environ, {"GIT_DIR": str(back / ".git"), "GIT_WORK_TREE": str(back)}):
            self.assertEqual(memory.Scope.terminal(self.jobs, "alice", WEB.upper()), self.front)
            with self.assertRaisesRegex(ValueError, "MEMORY_REPOSITORY_MISMATCH"):
                memory.Scope.terminal(self.jobs, "alice", API)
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

    def test_members_share_versions_retries_lookup_and_suggestions(self):
        self.assertEqual(self.front.project_id, self.back.project_id)
        self.assertEqual(self.ref, self.register((API, WEB)))
        self.assertEqual(self.write(self.front)["version"], 1)
        self.assertTrue(self.write(self.back)["reused"])
        self.assertEqual(self.suggest(self.back)["candidates"][0]["compare"]["version"], 1)
        self.write(self.back, expected_version=1, request_key="next", summary="Formato nuevo", related=[1])
        result = self.read(self.front, search=memory.Search(query="nuevo", depth=3, expand=True))
        self.assertEqual((result["project"], result["repositories"]), ("Store", [API, WEB]))
        self.assertEqual([x["summary"] for x in result["entries"]], ["Formato nuevo", "Formato estable"])
        self.assertEqual([e["version"] for e in self.read(self.back, after=0)["entries"]], [1, 2])
        with self.assertRaisesRegex(ValueError, "VERSION_CONFLICT"):
            self.write(self.front, request_key="stale")
        check_idle_jobs(self.root)

    def test_browser_and_three_terminals_share_a_history_but_not_a_second_project(self):
        import io
        browser = self.chat(self.ref)
        front = self.checkout("front", "https://github.com/team/frontend.git")
        back = self.checkout("back", "https://github.com/team/backend.git")
        self.register([OTHER], "Separate")
        other = self.scope(OTHER)
        self.write(other, summary="Hidden elsewhere")
        clients = {"browser": None, "codex": front, "claude": back, "agy": front}

        def call(client, operation, payload=None, **filters):
            if client == "browser":
                if operation == "write":
                    return memory.record(self.jobs, browser, memory.Entry(**payload), surface="mcp")
                if operation == "suggest":
                    return memory.suggest(self.jobs, browser, memory.Excerpts(**payload))
                if "query" in filters:
                    limit = filters.pop("limit", None)
                    filters = {"search": memory.Search(**filters), "limit": limit}
                return self.read(browser, **filters)
            # Interactive and Job-bound sessions use the same terminal adapter.
            env = {} if client == "codex" else {"LUCHTAR_MEMORY_BINDING": browser.binding,
                                                 "PROJECT_OS_JOB_EVIDENCE": "demo"}
            options = dict.fromkeys(("repository", "query", "depth", "max_tokens", "expand",
                                     "after", "topic", "version", "limit"))
            args = SimpleNamespace(operation=operation, **{**options, **filters})
            data = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()))
            with chdir(clients[client]), patch.dict(os.environ, env), data, patch("sys.stdin", data):
                return admin.project_memory(args, "alice", self.root)

        for i, source in enumerate(clients):
            entry = dict(expected_version=i, request_key=source, summary=f"Formato {source}",
                         topic="policy", kind="decision", related=[i] if i else [])
            self.assertEqual(call(source, "write", entry)["version"], i + 1)
            for target in clients:
                with self.subTest(source=source, target=target):
                    self.assertTrue(call(target, "write", entry)["reused"])
                    read = call(target, "read", version=i + 1)
                    self.assertEqual(read["entries"][0]["summary"], entry["summary"])
                    self.assertEqual(call(target, "read", topic="policy")["entries"][0]["version"], i + 1)
                    self.assertEqual(len(call(target, "read", after=i)["entries"]), 1)
                    with self.assertRaisesRegex(ValueError, "VERSION_CONFLICT"):
                        call(target, "write", {**entry, "request_key": "stale"})
        call("browser", "write", dict(expected_version=4, request_key="release", summary="Se permite desplegar",
                                      topic="release", kind="decision"))
        preview = dict(fragments=["No se permite desplegar"],
                       selections=[dict(fragment=0, topic="release", kind="decision")])
        for client in clients:
            result = call(client, "read", query="agy", expand=True, depth=3, limit=5)
            self.assertTrue({1, 2, 3, 4}.issubset(e["version"] for e in result["entries"]))
            self.assertNotIn("Hidden elsewhere", json.dumps(result))
            self.assertEqual(call(client, "suggest", preview)["candidates"][0]["review"], "possible_conflict")
            self.assertEqual(call(client, "read")["version"], 5)
        self.assertEqual(self.read(other)["version"], 1)

    def test_source_tags_are_not_selectors(self):
        with self.assertRaisesRegex(ValueError, "SOURCE_AMBIGUOUS"):
            self.write(self.front, pull_request=17)
        with self.assertRaisesRegex(ValueError, "REPOSITORY_MISMATCH"):
            self.write(self.front, repositories=[OTHER])
        self.write(self.back, repositories=[WEB], issue=17)
        self.assertEqual(self.read(self.front)["entries"][0]["repositories"], [WEB])
        with self.assertRaisesRegex(ValueError, "INVALID_PROJECT_MEMBERS"):
            self.register((API, API.upper()))

    def test_numbered_search_cannot_settle_the_target_of_a_pr(self):
        self.write(self.front, pull_request=17, repositories=[WEB], topic="web")
        self.write(self.back, expected_version=1, request_key="next", pull_request=17,
                   repositories=[API], topic="api")
        page = self.read(self.front, search=memory.Search(query="PR #17"))
        self.assertTrue(page["search"]["needs_verification"])
        self.assertEqual({e["repositories"][0] for e in page["entries"]}, {WEB, API})

    def test_other_project_and_operator_do_not_influence_search_or_suggestions(self):
        self.write(self.front)
        self.register([OTHER], "App")
        self.register(actor="bob")
        for scope in (self.scope(OTHER), self.scope(WEB, "bob")):
            self.assertEqual(self.read(scope)["version"], 0)
            self.assertNotIn("compare", self.suggest(scope)["candidates"][0])
            self.assertEqual(self.read(scope, search=memory.Search(query="formato", expand=True, depth=3))["entries"], [])
            with self.assertRaisesRegex(ValueError, "INVALID_MEMORY_LINK"):
                self.write(scope, related=[1])
            self.write(scope, summary="Independent")
        self.assertEqual(self.read(self.back)["entries"][0]["summary"], "Formato estable")

    def test_one_session_cannot_select_a_different_project(self):
        other = self.register([OTHER], "App")
        for ref in (None, "", WEB, "lp_" + "0" * 32):
            with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
                self.chat(ref)
        first = self.chat(self.ref)
        self.assertEqual(first, self.chat())
        self.assertEqual(first, self.chat(self.ref))
        self.assertNotIn(self.ref, json.dumps(self.read(first)))
        for login in ("login", "new"):
            with self.assertRaisesRegex(ValueError, "PROJECT_MISMATCH"):
                self.chat(other, login=login)
        with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
            self.chat(self.ref, actor="bob")
        self.assertEqual(self.chat(), first)

    def test_conflicting_first_reads_are_serialized(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        refs = [self.ref, self.register([OTHER], "App")]
        barrier = Barrier(2)

        def read(ref):
            barrier.wait(timeout=5)
            try:
                return self.chat(ref).binding
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            grants = list(pool.map(read, refs))
        self.assertCountEqual(grants, [self.chat().binding, "MEMORY_PROJECT_MISMATCH"])

    def test_revision_changes_invalidate_grants_but_preserve_history(self):
        first = self.chat(self.ref)
        self.write(first)
        renewed = self.chat(self.ref, login="second")
        self.denied(first, "PROJECT_REQUIRED")
        self.assertEqual(self.register((WEB, API, OTHER)), self.ref)
        self.denied(renewed, "PROJECT_CHANGED")
        self.assertEqual(self.read(self.scope(OTHER))["version"], 1)
        self.register(None)
        self.denied(self.front, "PROJECT_REQUIRED")
        new = self.register()
        self.assertNotEqual(new, self.ref)
        with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
            self.chat(self.ref)
        self.assertEqual(self.read(self.chat(new))["version"], 1)

    def test_unknown_and_ambiguous_origin_require_a_trusted_binding(self):
        web = self.checkout("front", "https://github.com/" + WEB)
        external = self.checkout("other", "https://github.com/" + OTHER)
        with chdir(external), self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
            memory.Scope.terminal(self.jobs, "alice")
        self.register([WEB, OTHER], "App")
        self.denied(self.front, "AMBIGUOUS_PROJECT")
        with chdir(web), self.assertRaisesRegex(ValueError, "AMBIGUOUS_PROJECT"):
            memory.Scope.terminal(self.jobs, "alice", WEB)
        access = self.chat(self.ref)
        with patch.dict(os.environ, {"PROJECT_OS_JOB_EVIDENCE": "job", "LUCHTAR_MEMORY_BINDING": access.binding}):
            with chdir(web):
                self.assertEqual(memory.Scope.terminal(self.jobs, "alice").project_id, access.project_id)
            with chdir(external), self.assertRaisesRegex(ValueError, "REPOSITORY_MISMATCH"):
                memory.Scope.terminal(self.jobs, "alice")

    def test_legacy_chat_and_early_job_cannot_grant_access(self):
        with self.jobs.transaction() as conn:
            conn.execute("CREATE TABLE memory_chats(principal, chat, repository)")
            conn.execute("INSERT INTO memory_chats VALUES (?, ?, ?)", ("alice", "chat", WEB))
        with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
            self.chat()
        early = memory_scope.Conversation("alice", "chat", "login").current(self.jobs)
        self.chat(self.ref)
        web = self.checkout("front", "https://github.com/" + WEB)
        with patch.dict(os.environ, {"PROJECT_OS_JOB_EVIDENCE": "job", "LUCHTAR_MEMORY_BINDING": early}):
            with chdir(web), self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
                memory.Scope.terminal(self.jobs, "alice")

    def test_legacy_import_keeps_links_excludes_foreign_notes_and_never_duplicates(self):
        pair = API + "|" + WEB
        with self.jobs.transaction() as conn:
            conn.execute(memory._SCHEMA)
            conn.execute("CREATE TABLE memory_pairs(principal, first, second)")
            conn.execute("INSERT INTO memory_pairs VALUES (?,?,?)", ("alice", API, WEB))
            for source in (WEB, API, pair, OTHER, WEB + "|" + OTHER):
                for version in (1, 2):
                    payload = self.note.model_dump(exclude={"request_key"}, exclude_none=True)
                    if version == 2:
                        payload["related"] = [1]
                    conn.execute("INSERT INTO project_memory_v1 VALUES (?,?,?,?,?,?,?,?)",
                                 ("alice", source, version, source, str(version), "cli",
                                  str(version), json.dumps(payload)))
            sources = memory.legacy_sources(conn, "alice", [WEB, API])
            self.assertEqual(sources, {WEB: 2, API: 2, pair: 2})
            self.assertEqual(memory.legacy_sources(conn, "bob", [WEB, API]), {})
            self.assertEqual(memory.import_legacy(conn, "alice", self.front.project_id, sources), 6)
            self.assertFalse(memory.legacy_sources(conn, "alice", [WEB, API]))
            self.assertEqual(conn.execute("SELECT count(*) FROM project_memory_v1").fetchone()[0], 16)
        entries = self.read(self.back, after=0)["entries"]
        for item in entries[3:]:
            self.assertEqual(entries[item["related"][0] - 1]["repositories"], item["repositories"])

    def test_removal_during_ranking_blocks_the_response(self):
        self.write(self.front)

        def revoke(*args, **kwargs):
            self.register([API])
            return "missing", "missing", []

        with patch.object(memory.memory_search, "rank", side_effect=revoke):
            with self.assertRaisesRegex(ValueError, "PROJECT_CHANGED"):
                self.read(self.front, search=memory.Search(query="formato"))

    def test_unbind_during_suggestion_blocks_the_response(self):
        with patch.object(memory, "_review", side_effect=lambda *args: self.register(None)):
            with self.assertRaisesRegex(ValueError, "PROJECT_REQUIRED"):
                self.suggest(self.front)

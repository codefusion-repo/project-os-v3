import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from project_os_bridge import memory
from project_os_bridge.artifacts import Artifacts
from project_os_bridge.core import Jobs, check_idle_jobs, verify_jobs_integrity


class ProjectMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.jobs = Jobs(self.root)
        self.actor = "user_a"
        self.repo = "Owner/Repo"

    def note(self, offset=0, **fields):
        return memory.Entry(**dict({"expected_version": offset, "request_key": f"entry-{offset}",
                                    "topic": "release", "kind": "handoff",
                                    "summary": "Review the draft"}, **fields))

    def record(self, entry, **options):
        return memory.record(self.jobs, self.actor, self.repo, entry, surface="mcp", **options)

    def read(self, **options):
        return memory.context(self.jobs, self.actor, self.repo, **options)

    def test_private_v1_queue_survives_restart_and_replay(self):
        original = self.jobs.db.read_bytes()
        self.assertEqual(self.read()["version"], 0)
        self.assertEqual(self.jobs.db.read_bytes(), original)
        note = self.note(issue=7, pull_request=11, commit="a" * 40)
        self.record(note)
        self.jobs = Jobs(self.root, create=False)
        self.assertEqual(self.record(note), {"version": 1, "reused": True})
        with self.assertRaisesRegex(ValueError, "REQUEST_KEY_CONFLICT"):
            self.record(self.note(summary="Different"))
        with self.jobs.transaction(write=False) as conn:
            verify_jobs_integrity(conn)
        check_idle_jobs(self.root)
        ro = Jobs(self.root, read_only=True)
        self.assertEqual(memory.context(ro, self.actor, "owner/repo")["entries"][0]["issue"], 7)
        for actor, repo in ((self.actor, "Owner/Other"), ("user_b", self.repo)):
            self.assertEqual(memory.context(ro, actor, repo)["entries"], [])
            with self.assertRaisesRegex(ValueError, "UNKNOWN_MEMORY_VERSION"):
                memory.context(ro, actor, repo, version=1)
        with self.assertRaises(PermissionError):
            memory.record(ro, self.actor, self.repo, note, surface="cli")

    def test_topics_and_incremental_pages_preserve_history(self):
        self.record(self.note(kind="blocker"))
        self.record(self.note(1, topic="policy", kind="decision", related=[1]))
        self.record(self.note(2, kind="resolved", summary="Ready", related=[1, 2]))
        snapshot = self.read()
        self.assertEqual([e["version"] for e in snapshot["entries"]], [3, 2])
        self.assertEqual(snapshot["entries"][0]["related"], [1, 2])
        self.assertTrue(self.read(limit=1)["has_more"])
        self.assertEqual(self.read(topic="policy")["entries"][0]["version"], 2)
        self.assertEqual(self.read(topic="other")["entries"], [])
        with self.assertRaises(ValueError):
            self.read(topic="policy", after=1)
        self.assertFalse(self.read(version=1)["entries"][0]["current"])
        page = self.read(after=0, limit=2)
        self.assertEqual([e["version"] for e in page["entries"]], [1, 2])
        self.assertTrue(page["has_more"])
        final = self.read(after=page["next_after"])
        self.assertEqual([e["version"] for e in final["entries"]], [3])
        self.assertFalse(final["has_more"])
        self.assertEqual(self.read(after=final["next_after"])["entries"], [])
        for params in (dict(limit=0), dict(limit=26), dict(after=4), dict(after=-1), dict(after=1, version=2)):
            with self.assertRaises(ValueError):
                self.read(**params)
        for related in ([4], [1, 1]):
            with self.assertRaisesRegex(ValueError, "INVALID_MEMORY_LINK"):
                self.record(self.note(3, related=related))

    def test_competing_agents_and_revocation(self):
        with self.assertRaises(PermissionError):
            self.record(self.note(), authorize=Mock(side_effect=[None, PermissionError()]))
        self.assertEqual(self.read()["version"], 0)

        def write(key):
            try:
                return self.record(self.note(request_key=key))["version"]
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(write, ["browser", "terminal"]), [1, "MEMORY_VERSION_CONFLICT"])
        self.assertEqual(len(self.read(after=0)["entries"]), 1)

    def test_only_owned_evidence_and_live_status(self):
        def submit(key, actor=self.actor):
            return self.jobs.submit(actor, ["true"], str(self.root), key,
                                    "private input", "private label")["job_id"]

        job = submit("local")
        other = submit("different")
        foreign = submit("foreign", "user_b")
        (self.root / "restricted").write_bytes(b"private evidence")
        artifacts = Artifacts(self.jobs)
        artifact = artifacts.register(self.actor, job, "restricted", None)["artifact_id"]
        for fields in (dict(job_id=foreign), dict(artifact_id=artifact),
                       dict(job_id=other, artifact_id=artifact)):
            with self.assertRaises(ValueError):
                self.record(self.note(**fields))
        self.record(self.note(job_id=job, artifact_id=artifact))
        note, = self.read()["entries"]
        self.assertEqual(note["job"]["state"], "QUEUED")
        self.assertEqual(note["artifact"]["size"], len(b"private evidence"))
        for private in (str(self.root), "private", "restricted", "stdout", "input", "label"):
            self.assertNotIn(private, json.dumps(note))
        self.jobs.cancel(self.actor, job)
        artifacts.remove(self.actor, artifact)
        read_again, = self.read(version=1)["entries"]
        self.assertEqual(read_again["job"]["state"], "CANCELLED")
        self.assertFalse(read_again["artifact"]["available"])

    def test_github_observation_is_explicit_bounded_and_not_persisted(self):
        for i in range(6):
            self.record(self.note(i, issue=i + 1, topic=f"issue-{i}"))
        before = self.jobs.db.read_bytes()
        with patch.object(memory, "read_context") as github:
            self.read()
            github.assert_not_called()
            github.return_value = {"complete": False, "issues": {
                6: {"source_url": "https://github.com/owner/repo/issues/6", "complete": True,
                    "issue": {"data": {"state": "closed", "body": "untrusted body"}}},
                5: {"source_url": "https://github.com/owner/repo/issues/5", "complete": False}}}
            result = self.read(refresh_issues=True)["github"]
            self.assertEqual(github.call_args.args, ("owner/repo", [6, 5, 4, 3, 2]))
        self.assertFalse(result["complete"])
        self.assertEqual(result["skipped"], [1])
        self.assertEqual(result["issues"][6]["state"], "closed")
        self.assertFalse(result["issues"][5]["complete"])
        self.assertNotIn("untrusted body", json.dumps(result))
        self.assertEqual(self.jobs.db.read_bytes(), before)

    def test_reject_unstructured_or_sensitive_input(self):
        for data in (dict(secret="hidden"), dict(next_step="x\nlog"), dict(summary=" "),
                     dict(topic="../x"), dict(summary="x" * 481), dict(issue=True), dict(commit="123"),
                     dict(request_key="invalid key"), dict(summary="password=hidden"),
                     dict(summary="Bearer hidden"), dict(summary="/home/private/data"),
                     dict(next_step="https://example.org"), dict(related=[1] * 6)):
            with self.subTest(fields=list(data)), self.assertRaises(ValueError):
                self.note(**data)
        with self.assertRaisesRegex(ValueError, "INVALID_REPOSITORY"):
            memory.record(self.jobs, self.actor, "org/..", self.note(), surface="cli")
        self.assertEqual(self.read()["entries"], [])

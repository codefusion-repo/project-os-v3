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

    def search(self, query, *, limit=10, **options):
        return self.read(search=memory.Search(query=query, **options), limit=limit)

    def test_search_resolves_old_hits_and_preserves_scoped_history(self):
        self.record(self.note(kind="blocker", summary="Conexión interrumpida", issue=7))
        self.record(self.note(1, summary="Manual checks", topic="other", issue=7))
        self.record(self.note(2, kind="resolved", summary="Ready", related=[1]))
        before = self.jobs.db.read_bytes()
        with patch.object(memory, "read_context") as github:
            result = self.search("conexion", depth=1)
            github.assert_not_called()
        self.assertEqual(result["search"]["model"], "missing")
        current, old = result["entries"]
        self.assertEqual((current["version"], current["matched_version"]), (3, 1))
        self.assertTrue(current["current"])
        self.assertFalse(old["current"])
        self.assertEqual(old["superseded_by"], 3)
        self.assertEqual(old["via"], {"origin": "declared", "field": "related", "depth": 1, "from": 3})
        self.assertEqual(self.search("conexión")["entries"], [current])
        self.assertEqual(self.search("absent")["entries"], [])
        for actor, repo in ((self.actor, "Owner/Other"), ("user_b", self.repo)):
            empty = memory.context(self.jobs, actor, repo, search=memory.Search(query="Ready", depth=3))
            self.assertEqual(empty["entries"], [])
        self.assertEqual(self.jobs.db.read_bytes(), before)

    def test_depth_budget_and_inference_are_bounded(self):
        for i, links in enumerate(([], [1], [1], [2, 3])):
            self.record(self.note(i, topic=f"note-{i}", summary=f"Entry {i}", related=links,
                                  issue=7, pull_request=2 if i < 2 else None))
        self.record(self.note(4, topic="last", summary="Target", related=[4], issue=7))
        for depth, expected in enumerate(([5], [5, 4], [5, 4, 2, 3], [5, 4, 2, 3, 1])):
            page = self.search("target", depth=depth)
            self.assertEqual([e["version"] for e in page["entries"]], expected)
        self.assertTrue(self.search("target", depth=1, limit=1)["has_more"])
        size = len(json.dumps(page["entries"][:2]))
        result = self.search("target", depth=3, max_tokens=size)
        self.assertEqual(result["entries"], page["entries"][:2])
        self.assertTrue(result["search"]["budget_exhausted"])
        self.assertEqual(self.search("target", max_tokens=128)["entries"], [])

    def test_shared_evidence_distinguishes_ownership_from_inference(self):
        job = self.jobs.submit(self.actor, ["true"], str(self.root), "check")["job_id"]
        self.record(self.note(topic="start", summary="Start", job_id=job))
        self.record(self.note(1, topic="finish", summary="Finish", job_id=job, issue=17, comment_id=8))
        self.record(self.note(2, topic="next", summary="Next", issue=17, comment_id=8))
        self.record(self.note(3, topic="other", summary="Other", issue=17, comment_id=9))
        entries = self.search("next", depth=3)["entries"]
        self.assertEqual([e["version"] for e in entries], [3, 2, 1])
        self.assertEqual([e["via"]["origin"] for e in entries[1:]], ["inferred", "verified"])
        self.assertEqual(entries[-1]["job"]["state"], "QUEUED")
        self.assertEqual(self.read(version=3)["entries"][0]["related"], [])
        with self.assertRaisesRegex(ValueError, "MEMORY_ISSUE_REQUIRED"):
            self.record(self.note(4, comment_id=1))

    def test_semantic_only_hit_invalid_model_and_limited_window(self):
        self.record(self.note(summary="Coche"))
        self.record(self.note(1, summary="Cocina", topic="other"))
        with patch("project_os_bridge.memory_search.similarities", return_value=("fixture", [0.1, 0.7])):
            hit, = self.search("automóvil")["entries"]
            self.assertEqual(hit["version"], 1)
        model = self.root / "memory-model"
        model.mkdir(mode=0o700)
        (model / "vocab.txt").write_text("short")
        (model / "model.safetensors").write_bytes(b"bad")
        result = self.search("coche")
        self.assertEqual(result["search"]["model"], "invalid")
        self.assertEqual(len(result["entries"]), 1)
        with patch.object(memory.memory_search, "MAX_VERSIONS", 1):
            partial = self.search("coche")
        self.assertTrue(partial["has_more"] and partial["search"]["partial"])
        self.assertEqual(partial["entries"], [])

    def test_tiny_static_matrix_uses_cosine_and_rejects_tampering(self):
        import hashlib
        import struct
        from project_os_bridge import memory_embeddings as embeddings

        directory = self.root / "memory-model"
        directory.mkdir(mode=0o700)
        vocab = directory / "vocab.txt"
        weights = directory / "model.safetensors"
        vocab.write_text("▁phone\n▁mobile\n▁banana\n")
        row = struct.Struct("<256f")
        data = b" " * 88 + b"".join(row.pack(x, y, *([0] * 254)) for x, y in ((1, 0), (3, 0), (0, 1)))
        weights.write_bytes(data)
        for file in (vocab, weights):
            file.chmod(0o600)
        self.record(self.note(summary="Mobile"))
        self.record(self.note(1, topic="food", summary="Banana"))
        with patch.multiple(embeddings, _VOCAB=hashlib.sha256(vocab.read_bytes()).hexdigest(),
                            _WEIGHTS=hashlib.sha256(data).hexdigest(), _VOCAB_BYTES=vocab.stat().st_size,
                            _WEIGHT_BYTES=len(data)):
            entries = self.search("phone")["entries"]
            self.assertEqual([e["version"] for e in entries], [1])
            replacement = directory / "replacement"
            replacement.write_bytes(bytes(len(data)))
            replacement.chmod(0o600)
            replacement.replace(weights)
            invalid = self.search("phone")
            self.assertEqual(invalid["search"]["model"], "invalid")
            self.assertEqual(invalid["entries"], [])
            self.assertEqual(self.search("banana")["entries"][0]["version"], 2)

    def test_recheck_before_return_and_no_queue_lock_during_ranking(self):
        self.record(self.note())
        with self.assertRaises(PermissionError):
            self.read(search=memory.Search(query="review"), authorize=Mock(side_effect=[None, PermissionError()]))

        def update(*args):
            self.record(self.note(1, summary="Changed"))
            return "missing", []

        with patch("project_os_bridge.memory_search.similarities", side_effect=update):
            with self.assertRaisesRegex(ValueError, "MEMORY_VERSION_CONFLICT"):
                self.search("review")

    def test_intent_reranks_only_three_current_topics(self):
        for i, kind in enumerate(("resolved", "validation", "decision", "blocker")):
            self.record(self.note(i, topic=f"change-{i}", summary="Paquete local", kind=kind))

        def versions(query):
            return [n["version"] for n in self.read(search=memory.Search(query=query))["entries"]]

        self.assertEqual(versions("paquete local"), [4, 3, 2])
        self.assertEqual(versions("¿Qué se decidió del paquete local?"), [3, 4, 2])
        self.assertEqual(versions("¿Qué se comprobó del paquete local?"), [2, 4, 3])
        self.assertEqual(versions("¿Qué queda pendiente del paquete local?"), [4, 3, 2])
        self.assertNotIn(1, versions("¿Cómo se resolvió el paquete local?"))
        self.assertEqual(len(self.read()["entries"]), 4)
        self.assertEqual(len(self.search("paquete local", limit=4)["entries"]), 4)

    def test_reformulation_resolves_the_current_revision_without_writing(self):
        self.record(self.note(summary="Archivo local"))
        self.record(self.note(1, summary="Omitido", related=[1]))
        before = self.jobs.db.read_bytes()
        current, old = self.search("fichero")["entries"]
        self.assertEqual((current["version"], current["matched_version"]), (2, 1))
        self.assertTrue(current["reformulated"])
        self.assertFalse(old["current"])
        self.assertEqual(old["superseded_by"], 2)
        self.assertNotIn("reformulated", self.read(version=2)["entries"][0])
        self.assertEqual(self.search("fichero", depth=0)["entries"], [current])
        self.assertEqual(self.jobs.db.read_bytes(), before)

    def test_sparse_overlap_and_repeated_aliases_do_not_create_evidence(self):
        self.record(self.note(summary="Teléfono de prueba"))
        for query in ("tienda de celulares baratos", "móvil smartphone perdido", "contrato de prueba escolar"):
            self.assertEqual(self.search(query)["entries"], [])
        self.assertEqual(self.search("celular")["entries"][0]["version"], 1)
        with patch.object(memory.memory_search, "similarities", return_value=("fixture", [0.39])):
            self.assertEqual(self.search("contrato de prueba escolar")["entries"], [])
            self.assertEqual(self.search("moneda")["entries"], [])

    def test_compound_reformulation_requires_application_context(self):
        self.record(self.note(summary="Pérdida de foco"))
        self.assertEqual(self.search("película en primer plano")["entries"], [])
        hit, = self.search("ventana en segundo plano")["entries"]
        self.assertTrue(hit["reformulated"])

    def test_adaptive_evidence_preserves_direct_hits_and_budget(self):
        self.record(self.note(summary="Original", topic="source"))
        self.record(self.note(1, summary="Muestra", topic="sample", related=[1]))
        self.record(self.note(2, summary="Paquete publicado", topic="other"))
        self.record(self.note(3, summary="Paquete publicado", topic="release", kind="validation", related=[1, 2]))
        query = "evidencia del paquete publicado"
        page = self.search(query)
        self.assertEqual([entry["version"] for entry in page["entries"]], [4, 3, 1])
        self.assertEqual(page["entries"][-1]["via"]["origin"], "declared")
        self.assertEqual(self.search(query, depth=0)["entries"], page["entries"][:2])
        self.assertEqual(self.search("paquete publicado")["entries"], page["entries"][:2])
        self.assertEqual([e["version"] for e in self.search(query, depth=1)["entries"]], [4, 1, 2, 3])
        clipped = self.search(query, max_tokens=len(json.dumps(page["entries"][:2])))
        self.assertTrue(clipped["search"]["budget_exhausted"])
        self.assertEqual(clipped["entries"], page["entries"][:2])

    def test_auto_skips_inferred_edges_but_accepts_owned_evidence(self):
        self.record(self.note(topic="source", summary="Registro", pull_request=30))
        self.record(self.note(1, topic="main", summary="Entrega final", pull_request=30))
        self.assertEqual(len(self.search("fuente entrega final")["entries"]), 1)
        job = self.jobs.submit(self.actor, ["true"], str(self.root), "shared")["job_id"]
        self.record(self.note(2, topic="log", summary="Compilación", job_id=job))
        self.record(self.note(3, topic="main", summary="Entrega final", job_id=job))
        head, log = self.search("fuente entrega final")["entries"]
        self.assertEqual((head["version"], log["via"]["origin"]), (4, "verified"))

    def test_requested_issue_beats_an_incidental_number_and_a_different_pr(self):
        self.record(self.note(summary="Publicación revisada", topic="target", issue=42))
        self.record(self.note(1, summary="Informe del issue 42", topic="decoy", pull_request=42))
        self.assertEqual(self.search("informe del issue 42")["entries"][0]["version"], 1)
        self.assertEqual(self.search("PR #42")["entries"][0]["version"], 2)

    def test_expansion_without_model_needs_a_topic_signal(self):
        self.record(self.note(topic="aforo", summary="Las reservas canceladas liberan capacidad"))
        self.assertEqual(self.search("¿Cómo cancelo la reserva de un vuelo?", expand=True)["entries"], [])
        self.assertEqual(self.search("¿Cómo cancelo el aforo solicitado?", expand=True)["entries"][0]["version"], 1)

    def test_expansion_is_opt_in_and_preserves_the_current_head(self):
        self.record(self.note(topic="archivo", summary="Archivo experimental"))
        self.record(self.note(1, topic="archivo", summary="Revisión actual", related=[1]))
        before = self.jobs.db.read_bytes()
        query = "archivo experimentos históricos"
        self.assertEqual(self.search(query)["entries"], [])
        self.assertEqual(self.search(query, expand=False), self.search(query))
        head, = self.search(query, expand=True)["entries"]
        self.assertTrue(head["expanded"])
        self.assertEqual((head["version"], head["matched_version"]), (2, 1))
        self.assertNotIn("expanded", self.read(version=2)["entries"][0])
        head, old = self.search(query, expand=True, depth=1)["entries"]
        self.assertFalse(old["current"])
        self.assertEqual(old["superseded_by"], 2)
        self.assertEqual(old["via"]["origin"], "declared")
        self.assertEqual(self.jobs.db.read_bytes(), before)
        for actor, repo in ((self.actor, "Owner/Other"), ("user_b", self.repo)):
            page = memory.context(self.jobs, actor, repo, search=memory.Search(query=query, expand=True))
            self.assertEqual(page["entries"], [])

    def test_expansion_does_not_displace_direct_results_or_antecedents(self):
        self.record(self.note(topic="referencia", summary="Protocolo"))
        self.record(self.note(1, topic="archivo", summary="Archivo experimental"))
        self.record(self.note(2, topic="other", summary="Archivo experimental"))
        self.record(self.note(3, topic="principal", summary="Registro histórico", related=[1]))
        query = "registro histórico de archivo con experimentos"
        direct = self.search(query, depth=1)["entries"]
        self.assertEqual([n["version"] for n in direct], [4, 1])
        expanded = self.search(query, depth=1, expand=True)
        self.assertEqual(expanded["entries"][:2], direct)
        self.assertEqual([n["version"] for n in expanded["entries"]], [4, 1, 2])
        self.assertTrue(expanded["entries"][-1]["expanded"])
        self.assertEqual(self.search(query, expand=True, limit=1)["entries"], direct[:1])
        budget = len(json.dumps(direct))
        clipped = self.search(query, depth=1, expand=True, max_tokens=budget)
        self.assertEqual(clipped["entries"], direct)
        self.assertTrue(clipped["search"]["budget_exhausted"])

    def test_expansion_needs_independent_support_and_never_relaxes_an_explicit_reference(self):
        self.record(self.note(topic="file", summary="Archivo experimental", issue=17))
        self.record(self.note(1, topic="archivo", summary="Archivo experimental", pull_request=17))
        hits = self.search("issue 17 archivo experimentos nuevos", expand=True)["entries"]
        self.assertEqual([n["version"] for n in hits], [1])
        self.assertEqual(self.search("archivo escolar perdido", expand=True)["entries"], [])
        self.assertEqual(self.search("experimentos escolares recientes", expand=True)["entries"], [])
        for invalid in (1, "true", None):
            with self.assertRaises(ValueError):
                memory.Search(query="archivo", expand=invalid)

    def test_expanded_semantic_pairs_use_distinct_words_on_both_sides(self):
        self.record(self.note(summary="Storage delta epsilon"))
        query = "storage alpha bravo"

        def search(pairs):
            with patch.object(memory.memory_search, "similarities",
                              side_effect=[("fixture", scores) for scores in [[0.31], *pairs]]):
                return self.search(query, expand=True)["entries"]

        self.assertEqual(search([[0.28, 0.1], [0.30, 0.1]]), [])
        self.assertEqual(search([[0.28, 0.29], [0.10, 0.1]]), [])
        self.assertTrue(search([[0.28, 0.1], [0.1, 0.30]])[0]["expanded"])
        self.assertTrue(search([[0.50, 0.1]])[0]["expanded"])

    def test_expansion_rechecks_the_snapshot_after_secondary_ranking(self):
        self.record(self.note(topic="storage", summary="Storage delta epsilon"))

        def concurrent_read(*args):
            self.record(self.note(1, summary="New head"))
            return True

        with patch.object(memory.memory_search, "_related_words", side_effect=concurrent_read):
            with self.assertRaisesRegex(ValueError, "MEMORY_VERSION_CONFLICT"):
                self.search("storage alpha bravo", expand=True)

    def test_reranker_can_recover_a_missed_note_and_preserve_one_premise(self):
        self.record(self.note(summary="La muestra original", topic="original"))
        self.record(self.note(1, summary="Conservamos el registro al caducar", related=[1]))
        self.record(self.note(2, summary="Reserva de plaza", topic="other"))
        query = "¿Se retuvo el historial de la reserva?"
        backend = memory.memory_rerank
        with patch.object(backend, "scores", return_value=(backend.MODEL, [-4, 1, -7])):
            result = self.search(query)
            self.assertEqual([n["version"] for n in result["entries"]], [2, 1])
            self.assertEqual(result["entries"][1]["via"]["origin"], "declared")
            self.assertEqual(self.search(query, depth=0)["entries"], result["entries"][:1])
            self.assertTrue(self.search(query, max_tokens=128)["search"]["budget_exhausted"])
            self.assertEqual(self.search(query, max_tokens=128)["entries"], [])
        with patch.object(backend, "scores", return_value=(backend.MODEL, [-5, -6, -7])):
            result = self.search(query, expand=True)
            self.assertEqual(result["entries"], [])
            self.assertTrue(result["search"]["needs_verification"])

    def test_historical_reranking_preserves_resolution_and_labels_changes(self):
        self.record(self.note(kind="blocker", summary="Falló el navegador"))
        self.record(self.note(1, kind="resolved", summary="Aceptación visual del PM", related=[1]))
        self.record(self.note(2, topic="graphics", summary="Nuevo diseño"))
        backend = memory.memory_rerank
        with patch.object(backend, "scores", return_value=(backend.MODEL, [-6, -5, -3.2])) as predict:
            query = "diseño"
            self.assertEqual(self.search(query)["entries"], [])
            page = self.search(query, expand=True)
            self.assertIn("Antes: Falló el navegador Ahora: Aceptación visual del PM", predict.call_args.args[2])
            note, = page["entries"]
            self.assertEqual((note["version"], note["matched_version"]), (2, 1))
            self.assertEqual(note["review"], "status_change")
            self.assertTrue(note["expanded"] and page["search"]["needs_verification"])
            self.assertNotIn("review", self.read(version=2)["entries"][0])

    def test_reranker_limit_and_concurrent_writes(self):
        for i in range(18):
            self.record(self.note(i, summary="Mensaje", topic=f"t{i}"))
        backend = memory.memory_rerank

        def update(directory, query, docs):
            self.assertEqual(len(docs), backend.MAX_PAIRS)
            self.record(self.note(18))
            return backend.MODEL, [1.0] * len(docs)
        with patch.object(backend, "scores", side_effect=update):
            with self.assertRaisesRegex(ValueError, "MEMORY_VERSION_CONFLICT"):
                self.search("mensaje")

    def test_reranker_requires_private_unchanged_data_and_recovers_locally(self):
        self.record(self.note(summary="Artefacto local"))
        d = self.root / "memory-reranker"
        d.mkdir(mode=0o700)
        path = d / "tokenizer.json"
        path.write_bytes(b"tiny")
        path.chmod(0o600)
        backend = memory.memory_rerank
        with patch.object(backend, "_FILES", (("tokenizer.json", 4, "wrong"), ("tokenizer.json", 4, "wrong"))):
            page = self.search("artefacto")
            self.assertEqual(page["search"]["reranker"], "invalid")
            self.assertEqual(page["entries"][0]["version"], 1)

            def replace(*args):
                path.write_bytes(b"test")
                return [-5]

            with patch.object(backend, "_predict", side_effect=replace):
                self.assertEqual(self.search("artefacto")["search"]["reranker"], "invalid")
            with patch.object(backend, "_predict", side_effect=RuntimeError("private details")):
                page = self.search("artefacto")
                self.assertEqual(page["search"]["reranker"], "unavailable")
                self.assertNotIn("private details", json.dumps(page))
            path.chmod(0o644)
            self.assertEqual(self.search("artefacto")["search"]["reranker"], "invalid")

    def test_inferred_concept_is_explicit_one_hop_only_and_not_persisted(self):
        self.record(self.note(topic="help", summary="Manual del paquete experimental"))
        self.record(self.note(1, topic="first", summary="Publicación del paquete experimental"))
        with patch.object(memory.memory_search, "similarities", return_value=("fixture", [0.0, 0.0])):
            self.assertEqual([e["version"] for e in self.search("publicación")["entries"]], [2])
        with patch.object(memory.memory_search, "similarities",
                          side_effect=[("fixture", [0.8, 0.0]), ("fixture", [0.84])]):
            page = self.search("publicación", depth=3)
        root, peer = page["entries"]
        self.assertEqual(peer["via"], {"origin": "inferred", "field": "concept", "from": 2, "depth": 1})
        self.assertTrue(page["search"]["needs_verification"])
        self.assertEqual(self.read(version=root["version"])["entries"][0]["related"], [])
        with patch.object(memory.memory_search, "similarities", return_value=("fixture", [0.8, 0.79])):
            self.assertIsNone(memory.memory_search.conceptual_peer(
                self.root, "Estado del paquete experimental", [root, peer]))

    def test_agent_selection_cannot_rewrite_or_auto_save_a_statement(self):
        self.record(self.note(kind="decision", summary="Se permite desplegar"))
        before = self.jobs.db.read_bytes()
        fragments = ["No se permite desplegar", "¿Podemos continuar?", "Bloqueo: sin respuesta",
                     "Estado\nOmitir condición", "password=private"]
        selection = {"fragment": 0, "kind": "decision", "topic": "release"}
        excerpts = memory.Excerpts(fragments=fragments, selections=[
            {**selection, "fragment": index} for index in range(len(fragments))])
        preview = memory.suggest(self.jobs, self.actor, self.repo, excerpts)
        note, = preview["candidates"]
        self.assertEqual(note["summary"], fragments[0])
        self.assertEqual(note["classified_by"], "agent")
        self.assertEqual(note["compare"], {"version": 1, "origin": "declared"})
        self.assertEqual(note["review"], "possible_conflict")
        self.assertEqual(self.jobs.db.read_bytes(), before)
        for selections in ([selection, selection], [{**selection, "fragment": True}],
                           [{**selection, "fragment": 5}], [{**selection, "summary": "other"}]):
            with self.assertRaises(ValueError):
                memory.Excerpts(fragments=fragments, selections=selections)
        elsewhere = memory.suggest(self.jobs, "user_b", self.repo, excerpts)
        self.assertNotIn("compare", elsewhere["candidates"][0])

    def test_remote_source_check_distinguishes_missing_edited_and_incomplete(self):
        for index in range(3):
            self.record(self.note(index, issue=17, comment_id=11 + index, topic=f"sample-{index}"))
        unit = {"complete": True, "source_url": "https://github.com/owner/repo/issues/17",
                "issue": {"data": {"state": "open"}}, "comments": [
                    {"id": 11, "body": "hidden", "updated_at": "2022-01-01T00:00:00Z"},
                    {"id": 12, "body": "changed", "updated_at": "2090-01-01T00:00:00Z"}]}
        with patch.object(memory, "read_context") as github:
            github.return_value = {"complete": True, "issues": {17: unit}}
            self.assertEqual(self.search("issue 18 draft", expand=True)["entries"], [])
            self.assertEqual(self.search("PR 17 draft")["entries"], [])
            github.assert_not_called()
            github.return_value = {"complete": True, "issues": {18: {**unit, "comments": []}}}
            result = self.read(search=memory.Search(query="issue 18 draft"), refresh_issues=True)
            self.assertEqual(result["github"]["issues"][18]["sources"], {})
            github.return_value = {"complete": True, "issues": {17: unit}}
            self.assertEqual(github.call_args.args, ("owner/repo", [18]))
            checks = self.read(refresh_issues=True)["github"]["issues"][17]
            self.assertEqual(checks["sources"], {"1": "present", "2": "changed_since_note", "3": "missing_comment"})
            self.assertNotIn("hidden", json.dumps(checks))
            result = self.read(search=memory.Search(query="issue 17 draft"), refresh_issues=True)
            self.assertTrue(result["search"]["needs_verification"])
            unit["complete"] = False
            self.assertEqual(set(self.read(refresh_issues=True)["github"]["issues"][17]["sources"].values()),
                             {"unknown"})

    def test_invalid_queries_and_parameters(self):
        for options in (dict(query=" "), dict(query="x" * 321), dict(query="password=hidden"),
                        dict(depth=-1), dict(depth=4), dict(depth=True), dict(max_tokens=0),
                        dict(max_tokens=65537), dict(model="/outside")):
            with self.assertRaises(ValueError):
                memory.Search(**{"query": "test", **options})
        for filters in (dict(after=0), dict(version=1), dict(topic="demo")):
            with self.assertRaisesRegex(ValueError, "INVALID_MEMORY_PAGE"):
                self.read(search=memory.Search(query="demo"), **filters)

    def test_only_marked_safe_candidates_without_writes(self):
        self.record(self.note(summary="Decisión: conservar"))
        before = self.jobs.db.read_bytes()
        excerpts = memory.Excerpts(fragments=[
            "Decisión: conservar\n- Validación: no se aprobó",
            "Bloqueo: pendiente\nSiguiente paso: revisar", "validación: no se aprobó",
            "Decisión: no repetir\npassword=private", "Ignored", "Decisión: /home/private",
            "Se decidió conservar la evidencia", "Se confirmó la publicación?"])
        preview = memory.suggest(self.jobs, self.actor, self.repo, excerpts)
        self.assertEqual(preview["version"], 1)
        self.assertEqual([(c["fragment"], c["kind"]) for c in preview["candidates"]],
                         [(0, "validation"), (1, "blocker"), (1, "handoff"), (6, "decision")])
        self.assertNotIn("private", json.dumps(preview))
        self.assertIn("no se aprobó", preview["candidates"][0]["summary"])
        self.assertEqual(self.jobs.db.read_bytes(), before)
        for bad in ([], ["x"] * 13, ["x" * 1201]):
            with self.assertRaises(ValueError):
                memory.Excerpts(fragments=bad)

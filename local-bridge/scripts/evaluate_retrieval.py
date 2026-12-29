"""Compare installed Bridge wheels on the same labelled inputs, without live memory access."""
import argparse
import hashlib
from pathlib import Path
import shutil
import statistics
import tempfile
import time
from unittest.mock import patch

import tiktoken

from benchmark_memory import checked_source, compact, copy_model, fixture_scope, seed
from continuity_cases import continuity_suites
from expansion_cases import evaluation_suites
from retrieval_cases import SOURCES, SUITES
from project_os_bridge import memory, memory_search
from project_os_bridge.core import Jobs
from project_os_bridge.github_context import read_context
from project_os_bridge.memory_embeddings import MODEL


def verify_sources():
    for repository, snapshots in SOURCES.items():
        result = read_context(repository, list(snapshots))
        for number, digest in snapshots.items():
            unit = result["issues"][number]
            checked_source(unit, digest)
            comments = {item["id"] for item in unit["comments"]}
            for repo, notes, *_ in SUITES.values():
                if repository == repo and any(issue == number and ref and ref not in comments
                                              for issue, ref, *_ in notes):
                    raise ValueError(f"Unknown source in {repository}#{number}")


def measure(jobs, suite, codec, expected_model, *, expand=False, reranker=None):
    repository, notes, questions, negatives = suite
    # Stabilize the token count across runs without changing the stored response shape.
    with patch.object(memory, "now", return_value="2026-12-27T08:00:00.000000+00:00"):
        seed(jobs, repository, notes)

    def read(query):
        # Older reference wheels do not know about the extra field.
        search = memory.Search(query=query, expand=True) if expand else memory.Search(query=query)
        page = memory.context(jobs, *fixture_scope(jobs, repository), limit=3, search=search)
        if page["search"]["model"] != expected_model or page["search"]["partial"]:
            raise ValueError("Incomplete search or unexpected model")
        if reranker and page["search"].get("reranker") != reranker:
            raise ValueError("Reranker unavailable. Refusing to measure the fallback.")
        return page

    read(questions[0][0])  # Warm once before timing.
    results, tokens, times = [], [], []
    for query, targets in questions:
        start = time.perf_counter()
        page = read(query)
        times.append(1000 * (time.perf_counter() - start))
        tokens.append(len(codec.encode_ordinary(compact(page))))
        versions = [entry["version"] for entry in page["entries"]]
        results.append((targets, versions))
    controls = [read(query) for query in negatives]
    false_positives = [i for i, page in enumerate(controls, 1) if page["entries"]]
    pairs = [(targets, ids) for targets, ids in results if len(targets) > 1]
    return dict(questions=len(questions), negatives=len(negatives), tokens_by_query=tokens,
                tokens_by_control=[len(codec.encode_ordinary(compact(page))) for page in controls],
                control_rankings=[[entry["version"] for entry in page["entries"]] for page in controls],
                first=sum(ids[:1] == [targets[0]] for targets, ids in results),
                top3=sum(targets[0] in ids for targets, ids in results),
                empty=sum(not ids for _, ids in results),
                wrong_only=sum(bool(ids) and targets[0] not in ids for targets, ids in results),
                pairs=len(pairs), complete=sum(set(targets) <= set(ids) for targets, ids in pairs),
                false_positives=false_positives, tokens=sum(tokens), mean_tokens=round(statistics.mean(tokens), 2),
                median_ms=round(statistics.median(times), 2), rankings=[ids for _, ids in results])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, help="Pinned Potion directory. Omit for lexical evaluation.")
    parser.add_argument("--verify-sources", action="store_true", help="Read public issue snapshots with gh.")
    parser.add_argument("--reranker", type=Path, help="Pinned local reranker directory.")
    suites = dict(evaluation_suites())
    suites.update(continuity_suites())
    parser.add_argument("--suite", choices=suites, action="append")
    parser.add_argument("--expand", action="store_true", help="Request expansion on all queries including controls.")
    parser.add_argument("--all", action="store_true", help="Include the follow-up and fresh series.")
    args = parser.parse_args()
    if args.verify_sources:
        verify_sources()
    codec = tiktoken.get_encoding("o200k_base")
    reranker = None
    if args.reranker:
        from project_os_bridge.memory_rerank import MODEL as reranker
    report = {"reranker": reranker, "ranking_sha256": hashlib.sha256(Path(memory_search.__file__).read_bytes()).hexdigest(),
              "corpus_sha256": hashlib.sha256(compact(suites).encode()).hexdigest(), "expand": args.expand,
              "model": MODEL if args.model else "missing", "suites": {}}
    with tempfile.TemporaryDirectory() as folder:
        jobs = Jobs(Path(folder).resolve())
        if args.model:
            copy_model(jobs, args.model)
        if args.reranker:
            directory = jobs.root / "memory-reranker"
            directory.mkdir(mode=0o700)
            for filename in ("model.onnx", "tokenizer.json"):
                shutil.copyfile(args.reranker / filename, directory / filename)
                (directory / filename).chmod(0o600)
        for name in args.suite or (suites if args.all else SUITES):
            report["suites"][name] = measure(jobs, suites[name], codec, report["model"],
                                              expand=args.expand, reranker=reranker)
    print(compact(report))


if __name__ == "__main__":
    main()

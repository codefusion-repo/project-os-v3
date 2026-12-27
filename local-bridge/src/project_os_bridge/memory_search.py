"""Rank one current note per topic, then follow bounded, attributed edges."""
import json
import math
import re
import unicodedata
from collections import Counter, deque

from .memory_embeddings import similarities

MAX_VERSIONS = 256
_STOP = frozenset("""
a al ante con como cual cuando de del donde el en es esta fue hay la las lo los o para por que
se sin sobre su un una y how in is of on the to was what when where which why with
""".split())


def _fold(word):
    return "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c))


def _words(text):
    return [word for word in re.findall(r"[^\W_]+", text.casefold()) if _fold(word) not in _STOP]


def _term(word):
    folded = _fold(word)
    if len(folded) >= 5 and folded.endswith(("as", "es", "os")):
        return folded[:-1]
    return folded


def _terms(note, words):
    terms = set(map(_term, words + _words(note["topic"])))
    for key in ("issue", "comment_id", "pull_request", "commit"):
        if key in note:
            terms.add(str(note[key]))
    return terms


def rank(directory, query, notes):
    words = _words(query)
    if not words or not notes:
        return "unused", []
    documents = [_words(note["summary"] + " " + note.get("next_step", "")) for note in notes]
    terms = [_terms(note, doc) for note, doc in zip(notes, documents)]
    counts = Counter(term for doc in terms for term in doc)
    weights = {term: math.log1p(len(notes) / (1 + counts[term])) for term in map(_term, words)}
    total = sum(weights.values())
    model, scores = similarities(directory, words, documents)
    hits = []
    for index, doc in enumerate(terms):
        overlap = sum(weight for term, weight in weights.items() if term in doc) / total
        cosine = scores[index] if scores else 0
        # Weak vector similarities alone are not a reason to return a note.
        if overlap or cosine >= 0.35:
            hits.append((overlap + cosine, notes[index]))
    hits.sort(key=lambda pair: pair[0], reverse=True)  # newest first on ties
    return model, _current_hits(notes, hits)


def _current_hits(notes, hits):
    # In a newest-first window every historical hit has its head in the same snapshot.
    heads = {n["topic"]: n for n in notes if n["current"]}
    results = []
    for _, match in hits:
        head = heads.pop(match["topic"], None)
        if head is None:
            continue
        if not match["current"]:
            head = {**head, "matched_version": match["version"]}
        results.append(head)
    return results


def _neighbors(parent, heads, seen, lookup):
    for version in parent["related"]:
        if version not in seen:
            yield lookup(version), "declared", "related"
    if not parent["current"]:
        return
    # Ownership is checked on read. A common GitHub reference is only a hint.
    for field in ("artifact_id", "job_id", "comment_id", "commit", "pull_request"):
        if field not in parent:
            continue
        for peer in heads:
            if peer["version"] in seen or peer.get(field) != parent[field]:
                continue
            if field == "comment_id" and peer["issue"] != parent["issue"]:
                continue
            origin = "verified" if field in ("artifact_id", "job_id") else "inferred"
            yield peer, origin, field
            return


def walk(hits, heads, depth, lookup):
    if not hits:
        return
    root = hits[0]
    yield root
    seen = {root["version"]}
    queue = deque([(root, 0)])
    while queue:
        parent, distance = queue.popleft()
        if distance == depth:
            continue
        for note, origin, field in _neighbors(parent, heads, seen, lookup):
            seen.add(note["version"])
            edge = {"from": parent["version"], "depth": distance + 1, "origin": origin, "field": field}
            yield {**note, "via": edge}
            queue.append((note, distance + 1))
    yield from (note for note in hits if note["version"] not in seen)


def select(candidates, limit, max_tokens, evidence):
    """Keep whole notes and a connected prefix. ASCII JSON bytes upper-bound byte BPE tokens."""
    entries = []
    size = 2
    for note in candidates:
        if len(entries) == limit:
            return entries, True, False
        entry = {**note, **evidence(note)}
        size += len(json.dumps(entry, ensure_ascii=True)) + (2 if entries else 0)
        if size > max_tokens:
            return entries, True, True
        entries.append(entry)
    return entries, False, False

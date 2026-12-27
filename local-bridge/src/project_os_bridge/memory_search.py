"""Rank one current note per topic, then follow bounded, attributed edges."""
import json
import math
import re
import unicodedata
from collections import Counter, deque

from . import memory_rerank
from .memory_embeddings import similarities

MAX_VERSIONS = 256
DEFAULT_HITS = 3
_STOP = frozenset("""
a al ante con como cual cuando de del donde el en es esta fue hay la las lo los o para por que
se sin sobre su un una y si ya tras entre quien cuantas cuantos cuanto cuales cada mismo tan vez
mi nos eran dejo quedo hace estar otro otra did does how in is of on the to was what when where which why with
""".split())


def _fold(word):
    return "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c))


def _words(text):
    return [word for word in re.findall(r"[^\W_]+", text.casefold()) if _fold(word) not in _STOP]


def _term(word):
    folded = _fold(word)
    if len(folded) >= 6 and folded.endswith(("res", "les", "nes")):
        return folded[:-2]
    if len(folded) >= 5 and folded.endswith(("as", "es", "os")):
        return folded[:-1]
    return folded


def _terms(note, words):
    terms = set(map(_term, words + _words(note["topic"])))
    for key in ("issue", "comment_id", "pull_request", "commit"):
        if key in note:
            terms.add(str(note[key]))
    return terms


# The fallback reranks only the best three current topics by intent.
_INTENTS = (
    (r"resolvio|soluciono|solucion|desbloqueo|fixed|resolved", ("resolved",)),
    (r"pendientes?|faltan?|quedan?|bloqueos?|blocked|pending", ("blocker", "handoff")),
    (r"comprobo|verifico|demostrado|evidencia|probo|midio|verified|tested", ("validation", "resolved")),
    (r"decidio|acordo|debo|deben?|permiten?|podemos|eligio|requisitos?|decision|should", ("decision",)),
)

# General vocabulary only. Expand an unmatched word once and never score its aliases twice.
_EQUIVALENTS = (
    "celular telefono movil smartphone phone",
    "personal particular propio",
    "expirar vencer caducar expira vence caduca expiracion vencimiento caducidad",
    "aparato dispositivo device",
    "reserva alquiler lease",
    "asiento butaca",
    "archivo fichero file",
    "inicio arranque startup",
    "fallo error failure",
    "identificador id",
    "comprobacion verificacion validacion",
    "activo activa vivo viva",
    "programada programado planificado planificada",
    "segundo s",
    "milisegundo ms",
    "demora latencia",
    "desconexion desconectar corte",
    "puerto conector",
    "foco foreground",
)


_ALIASES = {word: group.split()[0] for group in _EQUIVALENTS for word in group.split()}


def _preferred_kinds(query):
    folded = _fold(query.casefold())
    for pattern, kinds in _INTENTS:
        if re.search(r"\b(?:" + pattern + r")\b", folded):
            return kinds
    return ()


def _reformulate(query, terms):
    # Retain other constraints. A film title containing "primer plano" is not a focus change.
    if terms & {"aplicacion", "ventana", "app", "proceso", "juego"} and re.search(
            r"\b((primer|segundo) plano|al fondo)\b", query.casefold()):
        return terms | {"foco"}
    return terms


def _identifiers(query):
    words = re.findall(r"[^\W_]+", query)
    return {_term(word.casefold()) for i, word in enumerate(words)
            if word.isdigit() or re.fullmatch(r"[a-fA-F0-9]{40}", word)
            or (len(word) >= 3 and (word.isupper() or (i > 0 and word[0].isupper())))}


def _expand(terms, doc, exact):
    # Repeating two synonyms cannot turn one match into two independent signals.
    available = {_ALIASES[word] for word in doc if word in _ALIASES}
    available.difference_update(_ALIASES.get(word) for word in exact)
    extra = set()
    for term in sorted(terms - exact):
        key = _ALIASES.get(term)
        if key in available:
            extra.add(term)
            available.remove(key)
    return extra


def _admit(matches, size, known, cosine):
    if matches >= 2 or (matches and size <= 2):
        return True
    # A single shared word is weak evidence in a long question. Prefer abstention
    # when neither the rest of the query nor the optional model corroborates it.
    if not matches:
        return cosine >= 0.45
    if known >= 2 and (size <= 3 or (size <= 5 and cosine >= 0.32)):
        return True
    return cosine >= 0.40


def references(query):
    # A numbered issue and a PR are different resources. Plain numbers remain searchable.
    labels = {"issue": "issue", "pr": "pull_request", "pull request": "pull_request"}
    pairs = re.findall(r"\b(issue|pr|pull request)\s*#?(\d+)\b", query.casefold())
    return [(labels[label], int(number)) for label, number in pairs]


def _target_versions(query, notes):
    refs = references(query)
    if not refs:
        return None
    return {note["version"] for note in notes if any(note.get(key) == value for key, value in refs)}


def _candidates(query, wanted, targets, notes, terms, scores):
    identifiers = _identifiers(query)
    counts = Counter(term for doc in terms for term in doc)
    weak = max(len(doc & wanted) for doc in terms) < 2
    rewritten = _reformulate(query, wanted) if weak else wanted
    additions = rewritten - wanted
    known = len(wanted & counts.keys())
    weights = {term: math.log1p(len(notes) / (1 + counts[term])) for term in sorted(rewritten)}
    total = sum(weights.values())
    for index, (note, doc) in enumerate(zip(notes, terms)):
        if targets and note["version"] not in targets:
            continue
        exact = doc & rewritten
        extra = _expand(rewritten, doc, exact) if weak else set()
        matched = exact | extra
        cosine = scores[index] if scores else 0
        identifier = bool(targets or exact & identifiers)
        admitted = bool(identifier or additions & matched or _admit(len(matched), len(rewritten), known, cosine))
        overlap = sum(w for term, w in weights.items() if term in matched) / total
        if extra or additions & matched:
            note = {**note, "reformulated": True}
        yield overlap + cosine + 0.2 * identifier, note, admitted


def _related_words(directory, query, document, use_model):
    """Check independent words beyond the literal match, never the whole sentence twice."""
    if not query or not document:
        return False
    # A second word with a shared stem also works without the optional model.
    stems = {word[:5] for word in document if len(word) >= 5}
    if any(word[:5] in stems for word in query if len(word) >= 5):
        return True
    if not use_model:
        return False

    # A strong pair, or two weaker pairs involving distinct words on both sides.
    pairs = []
    targets = [[word] for word in document[:48]]
    for word in query[:8]:
        _, cosines = similarities(directory, [word], targets)
        for index, score in enumerate(cosines):
            if score >= 0.45:
                return True
            if score >= 0.22:
                if any(other != word and pos != index for other, pos in pairs):
                    return True
                pairs.append((word, index))
    return False


def _unmatched(words, shared):
    distinct = {}
    used = {_ALIASES.get(term, term) for term in shared}
    for word in words:
        term = _term(word)
        key = _ALIASES.get(term, term)
        if len(word) >= 3 and key not in used and term not in {"tiene", "tienen", "puede", "pueden", "hacer"}:
            distinct.setdefault(key, word)
    return list(distinct.values())


def _broaden(directory, words, documents, terms, scores, notes, direct):
    """One bounded, local pass over weak matches. Ownership and head selection stay unchanged."""
    wanted = set(map(_term, words))
    seen = {hit["topic"] for hit in direct}
    stems = {word[:5] for word in wanted if len(word) >= 5}
    candidates = []
    for index, note in enumerate(notes):
        shared = terms[index] & wanted
        if not shared or note["topic"] in seen:
            continue
        # If there is already a direct answer, do not append unrelated prose merely
        # sharing a word. The question must explicitly name the additional topic.
        topic = set(map(_term, _words(note["topic"])))
        named = bool(shared & topic)
        if direct and not named:
            continue
        # Without vectors, two words in the prose can describe an unrelated domain.
        if not scores and not named and not any(word[:5] in stems for word in topic):
            continue
        score = scores[index] if scores else 0
        candidates.append((named, score, index, shared))
    candidates.sort(key=lambda item: item[:2], reverse=True)
    for _, score, index, shared in candidates[:6]:
        query = _unmatched(words, shared)
        document = _unmatched(documents[index], shared)
        if _related_words(directory, query, document, bool(scores) and score >= 0.25):
            yield score, notes[index]


def _passage(note, heads):
    text = (note["summary"] + " " + note.get("next_step", "")).strip()
    if note["current"]:
        return text
    return "Antes: " + text + " Ahora: " + heads[note["topic"]]["summary"]


def _reranked(notes, pool, logits, kinds, targeted, expand):
    """Only the pinned model uses these raw logit cutoffs. They are not probabilities."""
    def strong(logit, admitted):
        return targeted or logit >= -1.5 or (admitted and logit >= -2.5)

    direct, extra = [], []
    # Weak alternatives are useful alongside an answer. They cannot by themselves
    # change a single incidental overlap into a positive result.
    supported = any(strong(logit, admitted)
                    for (_, _, admitted), logit in zip(pool, logits, strict=True))
    for (prior, note, admitted), logit in zip(pool, logits, strict=True):
        # Strong local agreement can rescue a paraphrase. Reserve weaker historical
        # matches for explicit expansion. Do not let the old broadener undo a rejection.
        if strong(logit, admitted):
            bucket = direct
        elif expand and ((supported and logit >= -3) or
                         (logit >= -3.5 and not note["current"]) or
                         (logit >= -2 and prior >= 0.35) or
                         (logit >= -5 and admitted and note["kind"] in kinds and prior >= 0.5)):
            bucket = extra
        else:
            continue
        score = logit + prior + (note["kind"] in kinds) + 0.6 * admitted
        bucket.append((score, note))

    def ordered(rows):
        return _current_hits(notes, sorted(rows, key=lambda row: row[0], reverse=True))

    ranked = ordered(direct)
    if ranked:
        # Near ties and weak matches need a source check, even when a result exists.
        first, root = ranked[0]
        if first < 1 or (len(ranked) > 1 and first - ranked[1][0] < 0.5):
            ranked[0] = (first, {**root, "uncertain": True})
    results = [entry for _, entry in ranked]
    seen = {entry["topic"] for entry in results}
    additions = [entry for _, entry in ordered(extra) if entry["topic"] not in seen]
    results.extend({**entry, "expanded": True} for entry in additions[:DEFAULT_HITS])
    return results


def rank(directory, query, notes, *, expand=False):
    words = _words(query)
    if not words or not notes:  # No inference or data access for empty inputs.
        return "unused", "unused", []
    targets = _target_versions(query, notes)
    if targets is not None and not targets:
        return "unused", "unused", []
    documents = [_words(note["summary"] + " " + note.get("next_step", "")) for note in notes]
    terms = [_terms(note, doc) for note, doc in zip(notes, documents)]
    model, scores = similarities(directory / "memory-model", words, documents)
    candidates = _candidates(query, set(map(_term, words)), targets, notes, terms, scores)
    ranked = sorted(candidates, key=lambda row: row[0], reverse=True)
    kinds = _preferred_kinds(query)
    pool = ranked[:memory_rerank.MAX_PAIRS]
    heads = {note["topic"]: note for note in notes if note["current"]}
    passages = [_passage(note, heads) for _, note, _ in pool]
    reranker, logits = memory_rerank.scores(directory / "memory-reranker", query, passages)
    if logits:
        return model, reranker, _reranked(notes, pool, logits, kinds, bool(targets), expand)

    hits = [(score, note) for score, note, admitted in ranked if admitted]
    current = _current_hits(notes, hits)
    best = current[:DEFAULT_HITS]
    best.sort(key=lambda row: row[0] + 0.25 * (row[1]["kind"] in kinds), reverse=True)
    direct = [entry for _, entry in best + current[DEFAULT_HITS:]]
    if expand and not targets:
        extra = _broaden(directory / "memory-model", words, documents, terms, scores, notes, direct)
        for _, head in _current_hits(notes, extra)[:DEFAULT_HITS]:
            direct.append({**head, "expanded": True})
    return model, reranker, direct


def _current_hits(notes, hits):
    # In a newest-first window every historical hit has its head in the same snapshot.
    heads = {n["topic"]: n for n in notes if n["current"]}
    results = []
    for score, match in hits:
        head = heads.pop(match["topic"], None)
        if head is None:
            continue
        if not match["current"]:
            head = {**head, "matched_version": match["version"]}
            change = change_hint(match, head)
            if change:
                head["review"] = change
        if match.get("reformulated"):
            head = {**head, "reformulated": True}
        results.append((score, head))
    return results


def conceptual_peer(directory, summary, heads):
    """At most one supported hint. A shared issue, semantic tie or lone word is insufficient."""
    words = _words(summary)
    terms = {_term(w) for w in words if len(w) >= 5}
    candidates = []
    for head in heads:
        doc = _words(head["summary"])
        if len(terms & {_term(w) for w in doc}) >= 2:
            candidates.append((head, doc))
    if not candidates:
        return None
    _, scores = similarities(directory, words, [doc for _, doc in candidates])
    if not scores:
        return None
    best = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    if scores[best[0]] < 0.65 or (len(best) > 1 and scores[best[0]] - scores[best[1]] < 0.05):
        return None
    return candidates[best[0]][0]


def change_hint(previous, current):
    """Flag possible reversals for review. Neither polarity nor a kind change proves a conflict."""
    if {previous["kind"], current["kind"]} == {"blocker", "resolved"}:
        return "status_change"
    negation = r"\b(no|nunca|sin|descartad[oa]|prohibid[oa]|not|never|without)\b"
    old, new = [note["summary"].casefold() for note in (previous, current)]
    if bool(re.search(negation, old)) != bool(re.search(negation, new)):
        return "possible_conflict"
    return None


def _neighbors(parent, heads, seen, lookup, concept=None):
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
    if concept and concept["version"] not in seen:
        yield concept, "inferred", "concept"


def _needs_context(query, root):
    kinds = _preferred_kinds(query)
    if root.get("reformulated") or "validation" in kinds or "handoff" in kinds:
        return True
    return bool(re.search(r"\b(antecedentes?|contexto|historial|fuentes?|pruebas?|history|context|evidence)\b",
                          _fold(query.casefold())))


def walk(hits, heads, depth, lookup, *, query="", reranked=False, concept=None):
    if depth is None and reranked and hits and not hits[0].get("expanded") and hits[0]["related"]:
        # Keep one attributed premise next to the current decision. Never follow a
        # speculative link here. Explicit depth=0 still asks for direct evidence only.
        root = hits[0]
        yield root
        version = root["related"][0]
        yield {**lookup(version), "via": {"from": root["version"], "depth": 1,
                                         "origin": "declared", "field": "related"}}
        yield from (hit for hit in hits[1:] if hit["version"] != version)
        return
    # Extra matches follow the entire ordinary result, including its antecedents.
    if not hits or not hits[-1].get("expanded"):
        yield from _walk(hits, heads, depth, lookup, query, concept)
        return
    direct = [hit for hit in hits if not hit.get("expanded")]
    if not direct:
        # Do not expand a speculative result further unless depth was explicit.
        yield from _walk(hits, heads, depth or 0, lookup, query, concept)
        return
    seen = set()
    for entry in _walk(direct, heads, depth, lookup, query, concept):
        seen.add(entry["version"])
        yield entry
    yield from (hit for hit in hits[len(direct):] if hit["version"] not in seen)


def _walk(hits, heads, depth, lookup, query, concept):
    if not hits:
        return
    root = hits[0]
    seen = {root["version"]}
    if depth is None:
        # Keep the original order when the optional reranker is absent.
        yield from hits
        if len(hits) < DEFAULT_HITS and _needs_context(query, root):
            seen.update(note["version"] for note in hits)
            for note, origin, field in _neighbors(root, heads, seen, lookup):
                if origin != "inferred":
                    edge = {"from": root["version"], "depth": 1, "origin": origin, "field": field}
                    yield {**note, "via": edge}
                return
        return
    yield root
    queue = deque([(root, 0)])
    while queue:
        parent, distance = queue.popleft()
        if distance == depth:
            continue
        for note, origin, field in _neighbors(parent, heads, seen, lookup, concept if not distance else None):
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

"""Rank one current note per topic, then follow bounded, attributed edges."""
import json
import math
import re
import unicodedata
from collections import Counter, deque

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


# Prefer evidence of the requested kind only among the best three current topics.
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


def _target_versions(query, notes):
    # A numbered issue and a PR are different resources. Plain numbers remain searchable.
    refs = {("issue" if label == "issue" else "pull_request", int(number))
            for label, number in re.findall(r"\b(issue|pr|pull request)\s*#?(\d+)\b", query.casefold())}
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
        if not (identifier or additions & matched or _admit(len(matched), len(rewritten), known, cosine)):
            continue
        overlap = sum(w for term, w in weights.items() if term in matched) / total
        if extra or additions & matched:
            note = {**note, "reformulated": True}
        yield overlap + cosine + 0.2 * identifier, note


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


def rank(directory, query, notes, *, expand=False):
    words = _words(query)
    if not words or not notes:
        return "unused", []
    documents = [_words(note["summary"] + " " + note.get("next_step", "")) for note in notes]
    terms = [_terms(note, doc) for note, doc in zip(notes, documents)]
    model, scores = similarities(directory, words, documents)
    targets = _target_versions(query, notes)
    candidates = _candidates(query, set(map(_term, words)), targets, notes, terms, scores)
    hits = sorted(candidates, key=lambda row: row[0], reverse=True)
    current = _current_hits(notes, hits)
    kinds = _preferred_kinds(query)
    best = current[:DEFAULT_HITS]
    best.sort(key=lambda row: row[0] + 0.25 * (row[1]["kind"] in kinds), reverse=True)
    direct = [entry for _, entry in best + current[DEFAULT_HITS:]]
    if expand and not targets:
        extra = _broaden(directory, words, documents, terms, scores, notes, direct)
        for _, head in _current_hits(notes, extra)[:DEFAULT_HITS]:
            direct.append({**head, "expanded": True})
    return model, direct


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
        if match.get("reformulated"):
            head = {**head, "reformulated": True}
        results.append((score, head))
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


def _needs_context(query, root):
    kinds = _preferred_kinds(query)
    if root.get("reformulated") or "validation" in kinds or "handoff" in kinds:
        return True
    return bool(re.search(r"\b(antecedentes?|contexto|historial|fuentes?|pruebas?|history|context|evidence)\b",
                          _fold(query.casefold())))


def walk(hits, heads, depth, lookup, *, query=""):
    # Extra matches follow the entire ordinary result, including its antecedents.
    if not hits or not hits[-1].get("expanded"):
        yield from _walk(hits, heads, depth, lookup, query)
        return
    direct = [hit for hit in hits if not hit.get("expanded")]
    if not direct:
        # Do not expand a speculative result further unless depth was explicit.
        yield from _walk(hits, heads, depth or 0, lookup, query)
        return
    seen = set()
    for entry in _walk(direct, heads, depth, lookup, query):
        seen.add(entry["version"])
        yield entry
    yield from (hit for hit in hits[len(direct):] if hit["version"] not in seen)


def _walk(hits, heads, depth, lookup, query):
    if not hits:
        return
    root = hits[0]
    seen = {root["version"]}
    if depth is None:
        # Never displace direct hits or expand an inferred connection automatically.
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

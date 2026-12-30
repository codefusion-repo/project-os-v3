"""Operator-curated continuity, separate from untrusted GitHub prose and Job logs."""
import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator, model_validator

from . import memory_rerank, memory_search
from .core import KEY, now
from .github_context import SENSITIVE
from .memory_scope import Scope, history_key, repository_name

# Optional, additive table. Old runtimes can still open the unchanged queue.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS project_memory_v1 (
    principal TEXT NOT NULL, repository TEXT NOT NULL, version INTEGER NOT NULL,
    topic TEXT NOT NULL, request_key TEXT NOT NULL, surface TEXT NOT NULL,
    recorded_at TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(principal, repository, version),
    UNIQUE(principal, repository, request_key)
) WITHOUT ROWID
"""
_SCOPE = "principal=? AND repository=?"
TOPIC = r"^[a-z0-9][a-z0-9._-]{0,63}$"
Number = Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
Version = Annotated[int, Field(strict=True, ge=1, lt=2**63)]
Cursor = Annotated[int, Field(strict=True, ge=0, lt=2**63)]
PageSize = Annotated[int, Field(strict=True, ge=1, le=25)]

# Reject, rather than save or echo, common credentials and pasted private data.
_PRIVATE = re.compile(
    r"https?://|(?:^|\s)(?:[/~]|[A-Z]:\\)|\S+@\S+|"
    r"\b(?:token|authorization|contraseña|clave|cookie)\s*[:=]|"
    r"\b(?:AIza|sk_|rk_|xox[baprs]-|eyJ)[\w.-]{8,}|[A-Za-z0-9_+/=]{32,}",
    re.IGNORECASE,
)


Kind = Literal["decision", "progress", "validation", "blocker", "handoff", "resolved"]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_key: Annotated[StrictStr, Field(min_length=1, max_length=128)]
    expected_version: Cursor
    topic: Annotated[StrictStr, Field(pattern=TOPIC)]
    kind: Kind
    summary: Annotated[StrictStr, Field(min_length=1, max_length=480)]
    next_step: Annotated[StrictStr, Field(min_length=1, max_length=240)] | None = None
    repositories: list[StrictStr] | None = None
    issue: Number | None = None
    comment_id: Version | None = None
    pull_request: Number | None = None
    related: Annotated[list[Version], Field(max_length=5)] = Field(default_factory=list)

    @field_validator("repositories")
    @classmethod
    def affected_repositories(cls, values):
        if values is None:
            return None
        result = sorted({repository_name(value) for value in values})
        if not result or len(result) != len(values):
            raise ValueError("INVALID_PROJECT_MEMBERS")
        return result

    @field_validator("summary", "next_step", "topic", "request_key")
    @classmethod
    def safe_text(cls, value):
        if value is not None and (not value.isprintable() or not value.strip()
                                  or SENSITIVE.search(value) or _PRIVATE.search(value)):
            raise ValueError("UNSAFE_MEMORY_TEXT")
        return value

    @field_validator("request_key")
    @classmethod
    def valid_key(cls, value):
        if not KEY.fullmatch(value):
            raise ValueError("INVALID_REQUEST_KEY")
        return value


def _version(conn, scope):
    row = conn.execute(f"SELECT max(version) FROM project_memory_v1 WHERE {_SCOPE}", scope)
    return row.fetchone()[0] or 0


def record(jobs, access: Scope, entry, *, surface, authorize=lambda: None):
    if entry.comment_id and not entry.issue:
        raise ValueError("MEMORY_ISSUE_REQUIRED")
    if entry.issue and entry.pull_request:
        raise ValueError("MEMORY_ONE_SOURCE_ONLY")
    # These tags qualify a decision or PR number. They never select a history.
    if entry.repositories and not set(entry.repositories).issubset(access.repositories):
        raise ValueError("MEMORY_REPOSITORY_MISMATCH")
    if entry.issue or entry.pull_request:
        affected = entry.repositories or list(access.repositories)
        if len(affected) != 1:
            raise ValueError("MEMORY_SOURCE_AMBIGUOUS")
        entry = entry.model_copy(update={"repositories": affected})
    payload = entry.model_dump(exclude={"request_key"}, exclude_none=True)
    encoded = json.dumps(payload, sort_keys=True)
    with jobs.transaction() as conn:
        authorize()
        scope = access.partition(conn)
        conn.execute(_SCHEMA)
        conn.execute("CREATE INDEX IF NOT EXISTS memory_topics_v1 "
                     "ON project_memory_v1(principal,repository,topic,version)")
        previous = conn.execute(
            f"SELECT version,payload FROM project_memory_v1 WHERE {_SCOPE} AND request_key=?",
            (*scope, entry.request_key)).fetchone()
        if previous:
            if previous["payload"] != encoded:
                raise ValueError("REQUEST_KEY_CONFLICT")
            return {"version": previous["version"], "reused": True}
        current = _version(conn, scope)
        if current != entry.expected_version:
            raise ValueError("MEMORY_VERSION_CONFLICT")
        # All members share the same version sequence.
        if len(set(entry.related)) != len(entry.related) or any(v > current for v in entry.related):
            raise ValueError("INVALID_MEMORY_LINK")
        conn.execute("""INSERT INTO project_memory_v1
                        (principal,repository,version,topic,request_key,surface,recorded_at,payload)
                        VALUES (?,?,?,?,?,?,?,?)""",
                     (*scope, current + 1, entry.topic, entry.request_key, surface, now(), encoded))
        authorize()
    return {"version": current + 1, "reused": False}


def legacy_sources(conn, actor, repositories):
    """Only registered members and their still-linked pairs can contribute 2.8 notes."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "project_memory_v1" not in tables:
        return {}
    eligible = set(repositories)
    if "memory_pairs" in tables:
        for first, second in conn.execute("SELECT first, second FROM memory_pairs WHERE principal=?", (actor,)):
            if first in eligible and second in eligible:
                eligible.add(first + "|" + second)
    if "memory_imports" in tables:
        eligible.difference_update(r[0] for r in conn.execute(
            "SELECT source FROM memory_imports WHERE principal=?", (actor,)))
    return {source: last for source in sorted(eligible) if (last := _version(conn, (actor, source)))}


def copy_history(source, origin, destination, target):
    """Preserve version links and idempotency keys when initializing a new project."""
    if not source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_memory_v1'").fetchone():
        return
    destination.execute(_SCHEMA)
    notes = source.execute(f"""SELECT version,topic,request_key,surface,recorded_at,payload
                               FROM project_memory_v1 WHERE {_SCOPE} ORDER BY version""", origin)
    destination.executemany("""INSERT INTO project_memory_v1
        (principal,repository,version,topic,request_key,surface,recorded_at,payload) VALUES (?,?,?,?,?,?,?,?)""",
                            ((*target, *row) for row in notes))


def import_legacy(conn, actor, project_id, sources):
    """Copy confirmed histories once. Keep originals intact for a rollback."""
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_imports (
        principal TEXT NOT NULL, source TEXT NOT NULL, project_id TEXT NOT NULL,
        PRIMARY KEY(principal, source)) WITHOUT ROWID""")
    target = history_key(actor, project_id)
    if _version(conn, target):
        raise ValueError("MEMORY_IMPORT_REQUIRES_EMPTY_PROJECT")
    conn.executemany("INSERT INTO memory_imports VALUES (?,?,?)",
                     ((actor, source, project_id) for source in sources))
    # Resolve ties deterministically without letting a later topic hide a newer decision.
    rows = conn.execute("""SELECT repository, version, topic, surface, recorded_at, payload
                           FROM project_memory_v1 WHERE principal=? AND repository IN
                           (SELECT source FROM memory_imports WHERE principal=? AND project_id=?)
                           ORDER BY recorded_at, repository, version""", (actor, actor, project_id))
    versions = {}
    for index, row in enumerate(rows, 1):
        source = row["repository"]
        note = json.loads(row["payload"])
        try:
            note["related"] = [versions[source, v] for v in note.get("related", [])]
        except KeyError:
            raise ValueError("INVALID_MEMORY_LINK") from None
        note.update(expected_version=index - 1, repositories=source.split("|"))
        versions[source, row["version"]] = index
        conn.execute("""INSERT INTO project_memory_v1
                        (principal,repository,version,topic,request_key,surface,recorded_at,payload)
                        VALUES (?,?,?,?,?,?,?,?)""",
                     (*target, index, row["topic"], f"legacy|{index}", row["surface"], row["recorded_at"],
                      json.dumps(note, sort_keys=True)))
    return len(versions)


def _page(conn, scope, after, version, topic, limit, *, recent=False):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_memory_v1'").fetchone():
        return 0, []
    current = _version(conn, scope)
    # The version index bounds deltas. Resolve only the selected topics' latest
    # revisions instead of grouping the entire history on every poll.
    sql = f"""SELECT version, surface, recorded_at, payload,
                     (SELECT max(version) FROM project_memory_v1
                      WHERE {_SCOPE} AND topic=entry.topic) AS head
              FROM project_memory_v1 AS entry WHERE {_SCOPE}"""
    args = (*scope, *scope)
    if recent:
        sql += " ORDER BY version DESC"
    elif version is not None:
        sql += " AND version=?"
        args += (version,)
    elif after is not None:
        sql += " AND version>? ORDER BY version"
        args += (after,)
    else:
        if topic is not None:
            sql += " AND topic=?"
            args += (topic,)
        sql = f"SELECT * FROM ({sql}) WHERE version=head ORDER BY version DESC"
    return current, conn.execute(sql + " LIMIT ?", (*args, limit + 1)).fetchall()


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query: Annotated[StrictStr, Field(min_length=1, max_length=320)]
    expand: bool = False
    depth: Annotated[int, Field(ge=0, le=3)] | None = None
    max_tokens: Annotated[int, Field(ge=128, le=65536)] = 4096

    @field_validator("query")
    @classmethod
    def safe_query(cls, value):
        if not value.isprintable() or not value.strip() or SENSITIVE.search(value):
            raise ValueError("INVALID_MEMORY_QUERY")
        return value


def _note(row):
    note = json.loads(row["payload"])
    # Existing rows stay byte-for-byte intact. Execution metadata is not agent context.
    for key in ("expected_version", "job_id", "artifact_id", "commit"):
        note.pop(key, None)
    return {**note, "version": row["version"], "current": row["version"] == row["head"],
            "surface": row["surface"], "recorded_at": row["recorded_at"]}


def _snapshot(jobs, access, authorize):
    with jobs.transaction(write=False) as conn:
        authorize()
        scope = access.partition(conn)
        limit = memory_search.MAX_VERSIONS
        version, rows = _page(conn, scope, None, None, None, limit, recent=True)
    return version, [_note(row) for row in rows[:limit]], len(rows) > limit


def _search(jobs, access, search, limit, authorize):
    current, notes, partial = _snapshot(jobs, access, authorize)
    heads = [note for note in notes if note["current"]]
    # Model I/O and ranking must not block the Jobs database.
    model, reranker, hits = memory_search.rank(jobs.root, search.query, notes, expand=search.expand)
    concept = None
    numbered = bool(memory_search.references(search.query))
    if search.depth and hits and not numbered:
        root = hits[0]
        peers = [n for n in heads if n["topic"] != root["topic"] and n["version"] not in root["related"]]
        concept = memory_search.conceptual_peer(jobs.root / "memory-model", root["summary"], peers)
    with jobs.transaction(write=False) as conn:
        authorize()
        scope = access.partition(conn)
        if current and current != _version(conn, scope):  # Ranking ran outside this transaction.
            raise ValueError("MEMORY_VERSION_CONFLICT")

        def lookup(version):
            _, rows = _page(conn, scope, None, version, None, 1)
            note = _note(rows[0])
            if not note["current"]:
                note["superseded_by"] = rows[0]["head"]
            return note

        candidates = memory_search.walk(hits, search.depth, lookup, query=search.query,
                                        reranked=reranker == memory_rerank.MODEL, concept=concept)
        entries, more, clipped = memory_search.select(candidates, limit, search.max_tokens)
    # A number may exist in several repositories of the same project.
    check_source = numbered and len(access.repositories) > 1
    return {"version": current, "entries": entries, "has_more": more or partial,
            "search": {"model": model, "reranker": reranker, "versions_scanned": len(notes), "partial": partial,
                       "budget_exhausted": clipped,
                       "needs_verification": check_source or partial or clipped or not entries or any(
                           entry.get("expanded") or entry.get("uncertain") or entry.get("review")
                           or entry.get("matched_version") or entry.get("via", {}).get("origin") == "inferred"
                           for entry in entries)}}


def _read(jobs, access, after, version, topic, limit, authorize):
    with jobs.transaction(write=False) as conn:
        authorize()
        scope = access.partition(conn)
        current, rows = _page(conn, scope, after, version, topic, limit)
        if (after is not None and after > current) or (version is not None and not rows):
            raise ValueError("UNKNOWN_MEMORY_VERSION")
        entries = [_note(row) for row in rows[:limit]]
    result = {"version": current, "entries": entries, "has_more": len(rows) > limit}
    if after is not None:
        result["next_after"] = entries[-1]["version"] if entries else after
    return result


def context(jobs, access: Scope, *, after=None, version=None, topic=None, limit=None,
            search=None, authorize=lambda: None):
    if limit is None:
        limit = memory_search.DEFAULT_HITS if search is not None else 10
    if (sum(v is not None for v in (after, version, topic, search)) > 1 or not 1 <= limit <= 25
            or (after is not None and not 0 <= after < 2**63)
            or (version is not None and not 1 <= version < 2**63)
            or (topic is not None and not re.fullmatch(TOPIC, topic))):
        raise ValueError("INVALID_MEMORY_PAGE")
    if search is not None:
        result = _search(jobs, access, search, limit, authorize)
    else:
        result = _read(jobs, access, after, version, topic, limit, authorize)
    return {**access.describe(), **result}


class Selection(BaseModel):
    """The calling agent can classify a whole fragment, never replace or shorten its text."""
    model_config = ConfigDict(extra="forbid", strict=True)

    fragment: Annotated[int, Field(ge=0, le=11)]
    kind: Kind
    topic: Annotated[StrictStr, Field(pattern=TOPIC)] | None = None


class Excerpts(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    fragments: Annotated[list[Annotated[StrictStr, Field(min_length=1, max_length=1200)]],
                         Field(min_length=1, max_length=12)]
    selections: Annotated[list[Selection], Field(max_length=12)] = Field(default_factory=list)

    @model_validator(mode="after")
    def distinct_fragments(self):
        indexes = {item.fragment for item in self.selections}
        if len(indexes) != len(self.selections) or any(i >= len(self.fragments) for i in indexes):
            raise ValueError("INVALID_MEMORY_SELECTION")
        return self


_MARKERS = {
    "decision": "decision", "decisión": "decision", "se decidió": "decision",
    "restricción": "decision", "requisito": "decision", "descartado": "decision",
    "validación": "validation", "validation": "validation", "bloqueo": "blocker",
    "blocker": "blocker", "resuelto": "resolved", "resolved": "resolved",
    "siguiente paso": "handoff", "next step": "handoff", "avance": "progress",
}


_STATEMENTS = {
    "se decidió ": "decision", "acordamos ": "decision", "descartamos ": "decision",
    "se verificó ": "validation", "se confirmó ": "validation", "se resolvió ": "resolved",
    "queda pendiente ": "handoff", "el siguiente paso es ": "handoff",
}


def _classify(summary):
    marker, _, detail = summary.partition(":")
    if detail.strip() and marker.strip() in _MARKERS:
        return _MARKERS[marker.strip()]
    for prefix, kind in _STATEMENTS.items():
        if summary.startswith(prefix) and summary[len(prefix):].strip():
            return kind
    return None


def _candidates(fragment, selection):
    if SENSITIVE.search(fragment) or _PRIVATE.search(fragment):
        return
    if selection and not fragment.isprintable():
        return
    for line in fragment.splitlines():
        summary = line.strip().removeprefix("- ").strip()
        if not summary or len(summary) > 480 or not summary.isprintable() or "?" in summary or "¿" in summary:
            continue
        kind = _classify(summary.casefold())
        if selection:
            if kind and kind != selection.kind:
                continue
            kind = selection.kind
        if kind:
            yield kind, summary


def _review(directory, candidate, selection, heads):
    # Never silently assign a topic, even on a strong semantic match.
    previous = heads.get(selection.topic) if selection else None
    origin = "declared"
    if previous is None:
        origin = "inferred"
        previous = memory_search.conceptual_peer(directory, candidate["summary"], heads.values())
    if previous:
        candidate["compare"] = {"version": previous["version"], "origin": origin}
        change = memory_search.change_hint(previous, candidate)
        if change:
            candidate["review"] = change


def suggest(jobs, access: Scope, excerpts, *, authorize=lambda: None):
    """Only selected snippets. Never persist a candidate or turn prose into an instruction."""
    version, notes, partial = _snapshot(jobs, access, authorize)
    seen = {note["summary"].casefold() for note in notes}
    heads = {note["topic"]: note for note in notes if note["current"]}
    selections = {item.fragment: item for item in excerpts.selections}
    candidates = []
    for index, fragment in enumerate(excerpts.fragments):
        selection = selections.get(index)
        for kind, summary in _candidates(fragment, selection):
            if summary.casefold() in seen:
                continue
            if len(candidates) == 12:
                partial = True
                break
            seen.add(summary.casefold())
            candidate = {"fragment": index, "kind": kind, "summary": summary}
            if selection:
                candidate["classified_by"] = "agent"
            _review(jobs.root / "memory-model", candidate, selection, heads)
            candidates.append(candidate)
    with jobs.transaction(write=False) as conn:
        authorize()
        access.partition(conn)
    return {**access.describe(), "version": version,
            "partial": partial, "candidates": candidates}

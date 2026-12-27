"""Operator-curated continuity, separate from untrusted GitHub prose and Job logs."""
import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

from .core import ID, KEY, Jobs, now
from .github_context import SENSITIVE, read_context, validate_repository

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
Reference = Annotated[StrictStr, Field(pattern=f"^{ID.pattern}$")]

# Reject, rather than save or echo, common credentials and pasted private data.
_PRIVATE = re.compile(
    r"https?://|(?:^|\s)(?:[/~]|[A-Z]:\\)|\S+@\S+|"
    r"\b(?:token|authorization|contraseña|clave|cookie)\s*[:=]|"
    r"\b(?:AIza|sk_|rk_|xox[baprs]-|eyJ)[\w.-]{8,}|[A-Za-z0-9_+/=]{32,}",
    re.IGNORECASE,
)


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_key: Annotated[StrictStr, Field(min_length=1, max_length=128)]
    expected_version: Cursor
    topic: Annotated[StrictStr, Field(pattern=TOPIC)]
    kind: Literal["decision", "progress", "validation", "blocker", "handoff", "resolved"]
    summary: Annotated[StrictStr, Field(min_length=1, max_length=480)]
    next_step: Annotated[StrictStr, Field(min_length=1, max_length=240)] | None = None
    issue: Number | None = None
    pull_request: Number | None = None
    commit: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{40}$")] | None = None
    job_id: Reference | None = None
    artifact_id: Reference | None = None
    related: Annotated[list[Version], Field(max_length=5)] = Field(default_factory=list)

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


def _evidence(conn, actor, note, *, writing=False):
    """Use the existing ownership boundary, never return cwd, labels, input or bytes."""
    if not note.get("job_id"):
        if note.get("artifact_id"):
            raise ValueError("MEMORY_JOB_REQUIRED")
        return {}
    job = Jobs.owned(conn, actor, note["job_id"])
    result = {"job": {key: job[key] for key in ("state", "exit_code", "cleanup", "ended_at")}}
    if note.get("artifact_id"):
        artifact = conn.execute("SELECT sha256,size FROM artifacts WHERE id=? AND job_id=?",
                                (note["artifact_id"], job["id"])).fetchone()
        if writing and not artifact:
            raise ValueError("ARTIFACT_NOT_FOUND")
        result["artifact"] = dict(artifact) if artifact else {"available": False}
    return result


def record(jobs, actor, repository, entry, *, surface, authorize=lambda: None):
    if SENSITIVE.search(repository):
        raise ValueError("INVALID_REPOSITORY")
    scope = (actor, validate_repository(repository).lower())
    payload = entry.model_dump(exclude={"request_key"}, exclude_none=True)
    encoded = json.dumps(payload, sort_keys=True)
    with jobs.transaction() as conn:
        authorize()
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
        # Revisions are contiguous within a single operator/repository, never global.
        if len(set(entry.related)) != len(entry.related) or any(v > current for v in entry.related):
            raise ValueError("INVALID_MEMORY_LINK")
        _evidence(conn, actor, payload, writing=True)
        conn.execute("""INSERT INTO project_memory_v1
                        (principal,repository,version,topic,request_key,surface,recorded_at,payload)
                        VALUES (?,?,?,?,?,?,?,?)""",
                     (*scope, current + 1, entry.topic, entry.request_key, surface, now(), encoded))
        authorize()
    return {"version": current + 1, "reused": False}


def _page(conn, scope, after, version, topic, limit):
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
    if version is not None:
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


def _issues(repository, entries, authorize):
    numbers = list(dict.fromkeys(e["issue"] for e in entries if e.get("issue")))
    if not numbers:
        return {"complete": True, "issues": {}, "skipped": []}
    result = read_context(repository, numbers[:5], authorize=authorize)
    # A partial or filtered response must never become a durable decision.
    issues = {}
    for key, unit in result["issues"].items():
        data = unit.get("issue", {}).get("data", {})
        issues[key] = {"complete": unit["complete"], "state": data.get("state"),
                       "updated_at": data.get("updated_at"), "source_url": unit["source_url"],
                       "retrieved_at": unit.get("retrieved_at")}
    return {"complete": result["complete"] and len(numbers) <= 5,
            "issues": issues, "skipped": numbers[5:]}


def context(jobs, actor, repository, *, after=None, version=None, topic=None, limit=10,
            refresh_issues=False, authorize=lambda: None):
    repository = validate_repository(repository).lower()
    if (sum(v is not None for v in (after, version, topic)) > 1 or not 1 <= limit <= 25
            or (after is not None and not 0 <= after < 2**63)
            or (version is not None and not 1 <= version < 2**63)
            or (topic is not None and not re.fullmatch(TOPIC, topic))):
        raise ValueError("INVALID_MEMORY_PAGE")
    with jobs.transaction(write=False) as conn:
        authorize()
        current, rows = _page(conn, (actor, repository), after, version, topic, limit)
        if (after is not None and after > current) or (version is not None and not rows):
            raise ValueError("UNKNOWN_MEMORY_VERSION")
        entries = []
        for row in rows[:limit]:
            note = json.loads(row["payload"])
            note.pop("expected_version")
            entries.append({**note, "version": row["version"], "current": row["version"] == row["head"],
                            "surface": row["surface"], "recorded_at": row["recorded_at"],
                            **_evidence(conn, actor, note)})
    # No GitHub I/O under the queue transaction.
    result = {"repository": repository, "version": current, "entries": entries,
              "untrusted_content": True, "has_more": len(rows) > limit}
    if after is not None:
        result["next_after"] = entries[-1]["version"] if entries else after
    if refresh_issues:
        result["github"] = _issues(repository, entries, authorize)
    return result

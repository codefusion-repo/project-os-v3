"""Bounded, non-authoritative metadata for the local and MCP Job views."""
import json
import re

AGENTS = ("codex", "claude", "agy")
ORIGINS = ("local", "chatgpt")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
COLUMNS = ("origin", "agent", "agent_source", "requested_model", "requested_effort",
           "observed_model", "observed_effort", "preflight_effort")


def present(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_context'").fetchone()


def delegation(argv):
    return len(argv) >= 3 and argv[:2] == ["luchtar", "delegate"] and argv[2] in AGENTS


def requested(argv, option):
    values = [arg[len(option) + 1:] if arg.startswith(option + "=") else argv[i + 1]
              for i, arg in enumerate(argv) if arg.startswith(option + "=")
              or (arg == option and i + 1 < len(argv))]
    return values[0] if len(values) == 1 else None


def admit(conn, ident, origin, argv, initiator=None):
    # First write only. Historical v1 databases and read-only monitors need no migration.
    if origin not in ORIGINS:
        raise ValueError("INVALID_JOB_ORIGIN")
    agent = source = model = effort = None
    if delegation(argv):
        source = "delegate"
        agent = argv[2]
        candidate = requested(argv, "--model") or ""
        if re.fullmatch(r"(gpt|o[1-9]|claude|gemini)-[a-z0-9][a-z0-9.-]{0,62}", candidate):
            model = candidate
        level = requested(argv, "--effort")
        if level in EFFORTS:
            effort = level
    elif origin == "local" and initiator in AGENTS:
        agent, source = initiator, "declared"
    conn.execute("""CREATE TABLE IF NOT EXISTS job_context (
        job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
        origin TEXT NOT NULL, agent TEXT, agent_source TEXT, requested_model TEXT, requested_effort TEXT,
        observed_model TEXT, observed_effort TEXT, preflight_effort TEXT)""")
    conn.execute("""INSERT INTO job_context(job_id,origin,agent,agent_source,requested_model,requested_effort)
                    VALUES (?,?,?,?,?,?)""", (ident, origin, agent, source, model, effort))


def record_start(conn, ident, prefix):
    # Never retain the stream, argv, checkout claims or arbitrary fields from a subprocess.
    # Echo only matching values already accepted at admission. This is not identity proof.
    if not prefix or not present(conn):
        return
    row = conn.execute("SELECT agent,requested_model,requested_effort FROM job_context WHERE job_id=?",
                       (ident,)).fetchone()
    if not row or not all(row):
        return
    agent, model, effort = row
    try:
        first, second, _ = prefix.split(b"\n", 2)
        request, observed = json.loads(first), json.loads(second)
        if not isinstance(request, dict) or not isinstance(observed, dict):
            return
    except (ValueError, RecursionError):
        return
    if (request.get("agent") != agent or request.get("requested_model") != model
            or request.get("requested_effort") != effort or observed.get("observed_model") != model):
        return
    actual = effort if observed.get("observed_effort") == effort else None
    prior = effort if agent == "agy" and observed.get("preflight_effort") == effort else None
    conn.execute("UPDATE job_context SET observed_model=?,observed_effort=?,preflight_effort=? WHERE job_id=?",
                 (model, actual, prior, ident))


def join(conn):
    if not present(conn):
        return "", ""
    return ", " + ", ".join("ctx." + key for key in COLUMNS), " LEFT JOIN job_context ctx ON ctx.job_id=jobs.id"

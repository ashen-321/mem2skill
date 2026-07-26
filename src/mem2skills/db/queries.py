"""Reusable query functions for mem2skills.

Shared between CLI and MCP server. All functions take a sqlite3.Connection
and return plain dicts/lists — no ORM, no side effects.
"""

import json
import re
import sqlite3


def search_tool_uses(
    conn: sqlite3.Connection,
    query: str,
    project: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """Full-text search over tool_uses via FTS5.

    Args:
        conn: Database connection
        query: FTS5 search query (e.g. "Read AND python")
        project: Optional project name filter
        limit: Maximum results to return

    Returns:
        List of matching tool use dicts
    """
    if project:
        sql = """
            SELECT tu.tool_use_id, tu.tool_name, tu.input_params, tu.output,
                   tu.success, tu.timestamp, s.project_name, s.session_id
            FROM tool_uses_fts fts
            JOIN tool_uses tu ON fts.rowid = tu.rowid
            JOIN sessions s ON tu.session_id = s.session_id
            WHERE tool_uses_fts MATCH ? AND s.project_name = ?
            ORDER BY fts.rank
            LIMIT ?
        """
        params: tuple[object, ...] = (query, project, limit)
    else:
        sql = """
            SELECT tu.tool_use_id, tu.tool_name, tu.input_params, tu.output,
                   tu.success, tu.timestamp, s.project_name, s.session_id
            FROM tool_uses_fts fts
            JOIN tool_uses tu ON fts.rowid = tu.rowid
            JOIN sessions s ON tu.session_id = s.session_id
            WHERE tool_uses_fts MATCH ?
            ORDER BY fts.rank
            LIMIT ?
        """
        params = (query, limit)

    cursor = conn.execute(sql, params)
    columns = [desc[0] for desc in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def recall_terms(query: str) -> list[str]:
    """Tokenize a free-text query into the terms handed to FTS5 MATCH.

    Exposed separately because impression logging fingerprints the terms that
    were actually searched; a second tokenizer would drift from this one.

    Args:
        query: Free-text query (a raw user prompt is acceptable)

    Returns:
        Lowercased alphanumeric terms of length >= 3, capped at 32
    """
    return re.findall(r"[A-Za-z0-9_]{3,}", query.lower())[:32]


def recall_skills(
    conn: sqlite3.Connection,
    query: str,
    *,
    k: int = 5,
    state: str = "active",
    project: str | None = None,
    as_of: str | None = None,
) -> list[dict]:
    """Rank installed skills against a free-text query via FTS5 BM25.

    The query is a raw user prompt, so it is tokenized to alphanumeric terms
    before it reaches FTS5 MATCH — prompts contain FTS5 operators (`"`, `*`,
    `NEAR`, `:`) that would otherwise raise sqlite3.OperationalError.

    Args:
        conn: Database connection
        query: Free-text query (a raw user prompt is acceptable)
        k: Maximum results to return
        state: Skill lifecycle state to filter on
        project: Optional project name, matched against skills.source_projects
        as_of: Optional ISO date; keeps only skills valid at that point in time

    Returns:
        List of matching skill dicts, best match first
    """
    terms = recall_terms(query)
    match = " OR ".join(terms)
    if not match:
        return []

    sql = """
        SELECT s.skill_id, s.skill_name, s.display_name, s.description,
               s.install_path, s.score, s.state, s.promoted_at
        FROM skills_fts fts
        JOIN skills s ON fts.rowid = s.rowid
        WHERE skills_fts MATCH ? AND s.state = ?
    """
    params: tuple[object, ...] = (match, state)
    if project:
        sql += " AND s.source_projects LIKE ?"
        params += (f'%"{project}"%',)
    if as_of:
        sql += """
            AND (s.valid_from IS NULL OR s.valid_from <= ?)
            AND (s.valid_to IS NULL OR s.valid_to > ?)
        """
        params += (as_of, as_of)
    sql += " ORDER BY fts.rank LIMIT ?"
    params += (k,)

    cursor = conn.execute(sql, params)
    columns = [desc[0] for desc in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def recall_trial_candidates(
    conn: sqlite3.Connection,
    query: str,
    *,
    k: int = 1,
    project: str | None = None,
    max_impressions: int = 3,
) -> list[dict]:
    """Rank *staged* skills as exploration candidates for the recall trial slots.

    Only active skills are recalled, so a staged skill can never accumulate the
    evidence its own promotion requires. Trials break that deadlock by spending a
    small, bounded number of slots on staged candidates: non-trivial patterns that
    have not already been given their chance.

    Args:
        conn: Database connection
        query: Free-text query (a raw user prompt is acceptable)
        k: Maximum candidates to return
        project: Optional project name, matched against skills.source_projects
        max_impressions: A candidate that has already been surfaced this many
            times has had its chance; skip it so trials keep rotating

    Returns:
        Staged skill dicts, best match first
    """
    from mem2skills.core.skill_value import pattern_is_low_value

    terms = recall_terms(query)
    match = " OR ".join(terms)
    if not match or k <= 0:
        return []

    # A database that predates schema v6 has no trial bookkeeping, so it has no
    # trials either; recall must keep working on it untouched.
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recall_impressions'"
    ).fetchone():
        return []

    sql = """
        SELECT s.skill_id, s.skill_name, s.display_name, s.description,
               s.install_path, s.score, s.state, s.promoted_at,
               p.pattern_type, p.tool_sequence, p.metadata
        FROM skills_fts fts
        JOIN skills s ON fts.rowid = s.rowid
        LEFT JOIN patterns p ON p.pattern_id = s.pattern_id
        WHERE skills_fts MATCH ? AND s.state = 'staged' AND s.retired_at IS NULL
          AND (SELECT COUNT(*) FROM recall_impressions ri
               WHERE ri.skill_id = s.skill_id) < ?
    """
    params: tuple[object, ...] = (match, max_impressions)
    if project:
        sql += " AND s.source_projects LIKE ?"
        params += (f'%"{project}"%',)
    sql += " ORDER BY fts.rank LIMIT ?"
    # Over-fetch: triviality is decided in Python, so some rows are dropped below.
    params += (k * 5,)

    cursor = conn.execute(sql, params)
    columns = [desc[0] for desc in cursor.description]
    candidates = []
    for row in cursor.fetchall():
        candidate = dict(zip(columns, row, strict=True))
        pattern_type = candidate.pop("pattern_type", None)
        tool_sequence = candidate.pop("tool_sequence", None)
        raw_metadata = candidate.pop("metadata", None)
        if not pattern_type:
            continue
        try:
            metadata = json.loads(raw_metadata) if raw_metadata else {}
        except ValueError:
            metadata = {}
        if pattern_is_low_value(pattern_type, tool_sequence, metadata):
            continue
        candidates.append(candidate)
        if len(candidates) == k:
            break
    return candidates


def get_sessions_summary(
    conn: sqlite3.Connection,
    project: str | None = None,
    limit: int = 10,
) -> list[dict]:
    """Get recent sessions with basic stats.

    Args:
        conn: Database connection
        project: Optional project name filter
        limit: Maximum results to return

    Returns:
        List of session summary dicts
    """
    if project:
        sql = """
            SELECT session_id, project_name, model, git_branch,
                   start_time, message_count, tool_use_count
            FROM sessions
            WHERE project_name = ?
            ORDER BY start_time DESC
            LIMIT ?
        """
        params: tuple[object, ...] = (project, limit)
    else:
        sql = """
            SELECT session_id, project_name, model, git_branch,
                   start_time, message_count, tool_use_count
            FROM sessions
            ORDER BY start_time DESC
            LIMIT ?
        """
        params = (limit,)

    cursor = conn.execute(sql, params)
    columns = [desc[0] for desc in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def get_top_tools(
    conn: sqlite3.Connection,
    project: str | None = None,
    limit: int = 10,
) -> list[dict]:
    """Get most-used tools by invocation count.

    Args:
        conn: Database connection
        project: Optional project name filter
        limit: Maximum results to return

    Returns:
        List of dicts with tool_name and count
    """
    if project:
        sql = """
            SELECT tu.tool_name, COUNT(*) as count,
                   SUM(CASE WHEN tu.success = 1 THEN 1 ELSE 0 END) as successes
            FROM tool_uses tu
            JOIN sessions s ON tu.session_id = s.session_id
            WHERE s.project_name = ?
            GROUP BY tu.tool_name
            ORDER BY count DESC
            LIMIT ?
        """
        params: tuple[object, ...] = (project, limit)
    else:
        sql = """
            SELECT tool_name, COUNT(*) as count,
                   SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END) as successes
            FROM tool_uses
            GROUP BY tool_name
            ORDER BY count DESC
            LIMIT ?
        """
        params = (limit,)

    cursor = conn.execute(sql, params)
    columns = [desc[0] for desc in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def log_skill_transition(
    conn: sqlite3.Connection,
    *,
    skill_id: str,
    from_state: str,
    to_state: str,
    from_tier: str | None = None,
    to_tier: str | None = None,
    reason: str = "",
) -> None:
    """Append one row to the skill_transitions audit log.

    Shared by the synthesizer (creation/promotion) and the updater (decay,
    merge, retire) so every state change of a skill leaves a trail.
    """
    conn.execute(
        """
        INSERT INTO skill_transitions
            (skill_id, from_state, to_state, from_tier, to_tier, reason)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (skill_id, from_state, to_state, from_tier, to_tier, reason),
    )


# ---------------------------------------------------------------------------
# Skill IR persistence (v0.2 pipeline). Makes skill_ir / verification tables
# live so `m2s abstract|verify|curate` can run DB-backed, not only file-based.
# ---------------------------------------------------------------------------


def upsert_skill_ir(
    conn: sqlite3.Connection,
    *,
    skill_id: str,
    version: int,
    ir_yaml: str,
    ir_hash: str,
    intent_cluster: str = "",
    status: str = "candidate",
) -> None:
    """Insert or replace one skill_ir row (keyed by skill_id+version)."""
    conn.execute(
        """
        INSERT INTO skill_ir (skill_id, version, ir_yaml, ir_hash, intent_cluster, status)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(skill_id, version) DO UPDATE SET
            ir_yaml=excluded.ir_yaml, ir_hash=excluded.ir_hash,
            intent_cluster=excluded.intent_cluster, status=excluded.status,
            updated_at=CURRENT_TIMESTAMP
        """,
        (skill_id, version, ir_yaml, ir_hash, intent_cluster, status),
    )
    conn.commit()


def get_skill_irs(
    conn: sqlite3.Connection, status: str | None = None
) -> list[dict]:
    """Return latest-version skill_ir rows, optionally filtered by status."""
    sql = """
        SELECT skill_id, version, ir_yaml, ir_hash, intent_cluster, status
        FROM skill_ir
    """
    params: tuple[object, ...] = ()
    if status:
        sql += " WHERE status = ?"
        params = (status,)
    sql += " ORDER BY skill_id, version DESC"
    cursor = conn.execute(sql, params)
    columns = [desc[0] for desc in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def set_skill_ir_status(
    conn: sqlite3.Connection, skill_id: str, version: int, status: str
) -> None:
    conn.execute(
        "UPDATE skill_ir SET status=?, updated_at=CURRENT_TIMESTAMP "
        "WHERE skill_id=? AND version=?",
        (status, skill_id, version),
    )
    conn.commit()


def record_verification(
    conn: sqlite3.Connection,
    *,
    skill_id: str,
    version: int,
    stage: str,
    rlvr_pass_rate: float | None = None,
    generalization_gap: float | None = None,
    prover_verifier_score: float | None = None,
    judges: list | None = None,
    proposer_rounds: int | None = None,
) -> None:
    """Persist one Stage-3/4 verification result."""
    conn.execute(
        """
        INSERT INTO verification
            (skill_id, version, stage, rlvr_pass_rate, generalization_gap,
             prover_verifier_score, judges_json, proposer_rounds)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            skill_id, version, stage, rlvr_pass_rate, generalization_gap,
            prover_verifier_score,
            json.dumps(judges) if judges is not None else None,
            proposer_rounds,
        ),
    )
    conn.commit()

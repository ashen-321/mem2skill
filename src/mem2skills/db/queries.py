"""Reusable query functions for mem2skills.

Shared between CLI and MCP server. All functions take a sqlite3.Connection
and return plain dicts/lists — no ORM, no side effects.
"""

import json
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

"""Reusable query functions for mem2skills.

Shared between CLI and MCP server. All functions take a sqlite3.Connection
and return plain dicts/lists — no ORM, no side effects.
"""

import sqlite3
from typing import Optional


def search_tool_uses(
    conn: sqlite3.Connection,
    query: str,
    project: Optional[str] = None,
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
        params = (query, project, limit)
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
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def get_sessions_summary(
    conn: sqlite3.Connection,
    project: Optional[str] = None,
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
        params = (project, limit)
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
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def get_top_tools(
    conn: sqlite3.Connection,
    project: Optional[str] = None,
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
        params = (project, limit)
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
    return [dict(zip(columns, row)) for row in cursor.fetchall()]

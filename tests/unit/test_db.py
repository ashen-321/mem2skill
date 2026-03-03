"""Unit tests for database schema and operations."""

import sqlite3

import pytest

from mem2skills.db import get_database_stats, init_database


@pytest.mark.unit
def test_init_database(test_config):
    """Test database initialization creates all tables."""
    db_path = test_config.get("paths.database")
    conn = init_database(db_path)

    # Verify database file created
    assert db_path.exists()

    # Verify WAL mode enabled
    cursor = conn.execute("PRAGMA journal_mode")
    journal_mode = cursor.fetchone()[0]
    assert journal_mode.upper() == "WAL"

    # Verify foreign keys enabled
    cursor = conn.execute("PRAGMA foreign_keys")
    fk_enabled = cursor.fetchone()[0]
    assert fk_enabled == 1

    # Verify core tables exist
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )
    tables = {row[0] for row in cursor.fetchall()}

    expected_tables = {
        "sessions",
        "messages",
        "tool_uses",
        "patterns",
        "skills",
        "skill_usage",
        "memory_entries",
        "pipeline_runs",
        "processing_log",
        "schema_version",
    }

    assert expected_tables.issubset(tables), f"Missing tables: {expected_tables - tables}"

    # Verify FTS tables exist
    fts_tables = {
        "tool_uses_fts",
        "patterns_fts",
        "memory_entries_fts",
    }
    assert fts_tables.issubset(tables), f"Missing FTS tables: {fts_tables - tables}"

    conn.close()


@pytest.mark.unit
def test_schema_version(db_conn):
    """Test schema version tracking."""
    cursor = db_conn.execute("SELECT version FROM schema_version")
    version = cursor.fetchone()[0]
    assert version == 1


@pytest.mark.unit
def test_insert_session(db_conn, sample_session_data):
    """Test inserting a session."""
    db_conn.execute(
        """
        INSERT INTO sessions (session_id, project_name, file_path, model, git_branch,
                            message_count, tool_use_count)
        VALUES (:session_id, :project_name, :file_path, :model, :git_branch,
                :message_count, :tool_use_count)
        """,
        sample_session_data,
    )
    db_conn.commit()

    # Verify inserted
    cursor = db_conn.execute(
        "SELECT session_id, project_name FROM sessions WHERE session_id = ?",
        (sample_session_data["session_id"],),
    )
    row = cursor.fetchone()
    assert row is not None
    assert row[0] == sample_session_data["session_id"]
    assert row[1] == sample_session_data["project_name"]


@pytest.mark.unit
def test_insert_tool_use(db_conn, sample_session_data, sample_tool_use_data):
    """Test inserting a tool use."""
    # Insert session first (foreign key constraint)
    db_conn.execute(
        """
        INSERT INTO sessions (session_id, project_name, file_path)
        VALUES (:session_id, :project_name, :file_path)
        """,
        sample_session_data,
    )

    # Insert message (foreign key constraint)
    db_conn.execute(
        """
        INSERT INTO messages (message_id, session_id, role, content)
        VALUES (?, ?, ?, ?)
        """,
        (1, sample_session_data["session_id"], "assistant", "Test message"),
    )

    # Insert tool use
    db_conn.execute(
        """
        INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name,
                              input_params, output, success)
        VALUES (:tool_use_id, :session_id, :message_id, :tool_name,
                :input_params, :output, :success)
        """,
        sample_tool_use_data,
    )
    db_conn.commit()

    # Verify inserted
    cursor = db_conn.execute(
        "SELECT tool_name, success FROM tool_uses WHERE tool_use_id = ?",
        (sample_tool_use_data["tool_use_id"],),
    )
    row = cursor.fetchone()
    assert row is not None
    assert row[0] == sample_tool_use_data["tool_name"]
    assert row[1] == 1  # SQLite stores boolean as integer


@pytest.mark.unit
def test_fts_search(db_conn, sample_session_data, sample_tool_use_data):
    """Test full-text search on tool uses."""
    # Insert data
    db_conn.execute(
        "INSERT INTO sessions (session_id, project_name, file_path) VALUES (?, ?, ?)",
        (
            sample_session_data["session_id"],
            sample_session_data["project_name"],
            sample_session_data["file_path"],
        ),
    )
    db_conn.execute(
        "INSERT INTO messages (message_id, session_id, role) VALUES (?, ?, ?)",
        (1, sample_session_data["session_id"], "assistant"),
    )
    db_conn.execute(
        """
        INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name,
                              input_params, output)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            sample_tool_use_data["tool_use_id"],
            sample_tool_use_data["session_id"],
            sample_tool_use_data["message_id"],
            sample_tool_use_data["tool_name"],
            sample_tool_use_data["input_params"],
            sample_tool_use_data["output"],
        ),
    )
    db_conn.commit()

    # Search FTS
    cursor = db_conn.execute(
        """
        SELECT tool_use_id FROM tool_uses_fts
        WHERE tool_uses_fts MATCH 'file_path'
        """
    )
    results = cursor.fetchall()
    assert len(results) == 1
    assert results[0][0] == sample_tool_use_data["tool_use_id"]


@pytest.mark.unit
def test_get_database_stats(db_conn, sample_session_data):
    """Test database statistics retrieval."""
    # Insert some data
    db_conn.execute(
        "INSERT INTO sessions (session_id, project_name, file_path) VALUES (?, ?, ?)",
        (
            sample_session_data["session_id"],
            sample_session_data["project_name"],
            sample_session_data["file_path"],
        ),
    )
    db_conn.commit()

    stats = get_database_stats(db_conn)

    assert "sessions" in stats
    assert stats["sessions"] == 1
    assert "messages" in stats
    assert "tool_uses" in stats
    assert "patterns" in stats
    assert "skills_by_state" in stats


@pytest.mark.unit
def test_foreign_key_cascade(db_conn, sample_session_data):
    """Test foreign key cascades work correctly."""
    # Insert session and message
    db_conn.execute(
        "INSERT INTO sessions (session_id, project_name, file_path) VALUES (?, ?, ?)",
        (
            sample_session_data["session_id"],
            sample_session_data["project_name"],
            sample_session_data["file_path"],
        ),
    )
    db_conn.execute(
        "INSERT INTO messages (message_id, session_id, role) VALUES (?, ?, ?)",
        (1, sample_session_data["session_id"], "user"),
    )
    db_conn.commit()

    # Verify message exists
    cursor = db_conn.execute("SELECT COUNT(*) FROM messages")
    assert cursor.fetchone()[0] == 1

    # Delete session
    db_conn.execute(
        "DELETE FROM sessions WHERE session_id = ?",
        (sample_session_data["session_id"],),
    )
    db_conn.commit()

    # Verify message was cascade deleted
    cursor = db_conn.execute("SELECT COUNT(*) FROM messages")
    assert cursor.fetchone()[0] == 0


@pytest.mark.unit
def test_skill_state_transitions(db_conn, sample_skill_data):
    """Test skill state can be updated."""
    # Insert skill
    db_conn.execute(
        """
        INSERT INTO skills (skill_id, skill_name, state, tier, score)
        VALUES (:skill_id, :skill_name, :state, :tier, :score)
        """,
        sample_skill_data,
    )
    db_conn.commit()

    # Update state
    db_conn.execute(
        "UPDATE skills SET state = 'active', promoted_at = CURRENT_TIMESTAMP WHERE skill_id = ?",
        (sample_skill_data["skill_id"],),
    )
    db_conn.commit()

    # Verify updated
    cursor = db_conn.execute(
        "SELECT state, promoted_at FROM skills WHERE skill_id = ?",
        (sample_skill_data["skill_id"],),
    )
    row = cursor.fetchone()
    assert row[0] == "active"
    assert row[1] is not None  # promoted_at should be set

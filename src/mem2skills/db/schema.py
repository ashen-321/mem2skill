"""SQLite database schema for mem2skills.

This module defines the complete database schema with:
- WAL mode for concurrent access
- FTS5 for full-text search
- Schema versioning for migrations
- Comprehensive indexes for performance
"""

import sqlite3
from pathlib import Path
from typing import Optional

# Schema version for migrations
SCHEMA_VERSION = 1


def init_database(db_path: Path) -> sqlite3.Connection:
    """Initialize database with schema and configuration.

    Args:
        db_path: Path to SQLite database file

    Returns:
        Connected database with schema applied
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)

    # Enable WAL mode for concurrent access
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")

    # Apply schema
    _create_schema(conn)
    _create_indexes(conn)
    _create_fts_tables(conn)

    return conn


def _create_schema(conn: sqlite3.Connection) -> None:
    """Create all tables in the database schema."""

    # Schema version tracking
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Check and set version
    cursor = conn.execute("SELECT version FROM schema_version ORDER BY version DESC LIMIT 1")
    current_version = cursor.fetchone()
    if current_version is None:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))

    # Sessions table - core session metadata
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            project_name TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_offset INTEGER NOT NULL DEFAULT 0,
            model TEXT,
            git_branch TEXT,
            start_time TEXT,
            end_time TEXT,
            message_count INTEGER DEFAULT 0,
            tool_use_count INTEGER DEFAULT 0,
            tokens_input INTEGER DEFAULT 0,
            tokens_output INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Messages table - individual messages within sessions
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            message_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT,
            has_thinking INTEGER DEFAULT 0,
            timestamp TEXT,
            FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
        )
    """)

    # Tool uses table - tool invocations
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tool_uses (
            tool_use_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            tool_name TEXT NOT NULL,
            input_params TEXT,
            output TEXT,
            success INTEGER DEFAULT 1,
            timestamp TEXT,
            FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE,
            FOREIGN KEY (message_id) REFERENCES messages(message_id) ON DELETE CASCADE
        )
    """)

    # Patterns table - discovered patterns from analysis
    conn.execute("""
        CREATE TABLE IF NOT EXISTS patterns (
            pattern_id TEXT PRIMARY KEY,
            pattern_type TEXT NOT NULL,
            description TEXT NOT NULL,
            tool_sequence TEXT,
            context_tags TEXT,
            frequency INTEGER DEFAULT 1,
            score REAL DEFAULT 0.0,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            session_ids TEXT,
            metadata TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Skills table - skill lifecycle tracking
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skills (
            skill_id TEXT PRIMARY KEY,
            skill_name TEXT NOT NULL UNIQUE,
            pattern_id TEXT,
            state TEXT NOT NULL DEFAULT 'staged',
            tier TEXT NOT NULL DEFAULT 'fresh',
            score REAL DEFAULT 0.0,
            install_path TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            promoted_at TEXT,
            last_refreshed TEXT,
            retired_at TEXT,
            FOREIGN KEY (pattern_id) REFERENCES patterns(pattern_id) ON DELETE SET NULL
        )
    """)

    # Skill usage tracking - when skills are invoked
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skill_usage (
            usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            used_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (skill_id) REFERENCES skills(skill_id) ON DELETE CASCADE,
            FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
        )
    """)

    # Memory entries - extracted from MEMORY.md files
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_entries (
            entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_name TEXT NOT NULL,
            file_path TEXT NOT NULL,
            entry_type TEXT NOT NULL,
            content TEXT NOT NULL,
            embedding_vector BLOB,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Pipeline runs - track execution history
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_type TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT,
            sessions_processed INTEGER DEFAULT 0,
            patterns_discovered INTEGER DEFAULT 0,
            skills_created INTEGER DEFAULT 0,
            success INTEGER DEFAULT 1,
            error_message TEXT
        )
    """)

    # Processing log - detailed operation log
    conn.execute("""
        CREATE TABLE IF NOT EXISTS processing_log (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            level TEXT NOT NULL,
            component TEXT NOT NULL,
            message TEXT NOT NULL,
            metadata TEXT,
            logged_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (run_id) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE
        )
    """)

    conn.commit()


def _create_indexes(conn: sqlite3.Connection) -> None:
    """Create indexes for query performance."""

    indexes = [
        # Sessions indexes
        "CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_name)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_time ON sessions(start_time)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_file ON sessions(file_path)",

        # Messages indexes
        "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_role ON messages(role)",

        # Tool uses indexes
        "CREATE INDEX IF NOT EXISTS idx_tool_uses_session ON tool_uses(session_id)",
        "CREATE INDEX IF NOT EXISTS idx_tool_uses_tool ON tool_uses(tool_name)",
        "CREATE INDEX IF NOT EXISTS idx_tool_uses_success ON tool_uses(success)",

        # Patterns indexes
        "CREATE INDEX IF NOT EXISTS idx_patterns_type ON patterns(pattern_type)",
        "CREATE INDEX IF NOT EXISTS idx_patterns_score ON patterns(score)",
        "CREATE INDEX IF NOT EXISTS idx_patterns_last_seen ON patterns(last_seen)",

        # Skills indexes
        "CREATE INDEX IF NOT EXISTS idx_skills_state ON skills(state)",
        "CREATE INDEX IF NOT EXISTS idx_skills_tier ON skills(tier)",
        "CREATE INDEX IF NOT EXISTS idx_skills_score ON skills(score)",
        "CREATE INDEX IF NOT EXISTS idx_skills_name ON skills(skill_name)",

        # Skill usage indexes
        "CREATE INDEX IF NOT EXISTS idx_skill_usage_skill ON skill_usage(skill_id)",
        "CREATE INDEX IF NOT EXISTS idx_skill_usage_session ON skill_usage(session_id)",
        "CREATE INDEX IF NOT EXISTS idx_skill_usage_time ON skill_usage(used_at)",

        # Memory entries indexes
        "CREATE INDEX IF NOT EXISTS idx_memory_project ON memory_entries(project_name)",
        "CREATE INDEX IF NOT EXISTS idx_memory_type ON memory_entries(entry_type)",

        # Pipeline runs indexes
        "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_type ON pipeline_runs(run_type)",
        "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_time ON pipeline_runs(started_at)",

        # Processing log indexes
        "CREATE INDEX IF NOT EXISTS idx_processing_log_run ON processing_log(run_id)",
        "CREATE INDEX IF NOT EXISTS idx_processing_log_level ON processing_log(level)",
    ]

    for index_sql in indexes:
        conn.execute(index_sql)

    conn.commit()


def _create_fts_tables(conn: sqlite3.Connection) -> None:
    """Create FTS5 full-text search tables."""

    # FTS for tool use content
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS tool_uses_fts USING fts5(
            tool_use_id UNINDEXED,
            tool_name,
            input_params,
            output,
            content='tool_uses',
            content_rowid='rowid'
        )
    """)

    # FTS for patterns
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS patterns_fts USING fts5(
            pattern_id UNINDEXED,
            description,
            tool_sequence,
            context_tags,
            content='patterns',
            content_rowid='rowid'
        )
    """)

    # FTS for memory entries
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_entries_fts USING fts5(
            entry_id UNINDEXED,
            content,
            content='memory_entries',
            content_rowid='entry_id'
        )
    """)

    # Triggers to keep FTS in sync with main tables

    # Tool uses FTS triggers
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS tool_uses_fts_insert AFTER INSERT ON tool_uses BEGIN
            INSERT INTO tool_uses_fts(rowid, tool_use_id, tool_name, input_params, output)
            VALUES (new.rowid, new.tool_use_id, new.tool_name, new.input_params, new.output);
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS tool_uses_fts_delete AFTER DELETE ON tool_uses BEGIN
            DELETE FROM tool_uses_fts WHERE rowid = old.rowid;
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS tool_uses_fts_update AFTER UPDATE ON tool_uses BEGIN
            DELETE FROM tool_uses_fts WHERE rowid = old.rowid;
            INSERT INTO tool_uses_fts(rowid, tool_use_id, tool_name, input_params, output)
            VALUES (new.rowid, new.tool_use_id, new.tool_name, new.input_params, new.output);
        END
    """)

    # Patterns FTS triggers
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS patterns_fts_insert AFTER INSERT ON patterns BEGIN
            INSERT INTO patterns_fts(rowid, pattern_id, description, tool_sequence, context_tags)
            VALUES (new.rowid, new.pattern_id, new.description, new.tool_sequence, new.context_tags);
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS patterns_fts_delete AFTER DELETE ON patterns BEGIN
            DELETE FROM patterns_fts WHERE rowid = old.rowid;
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS patterns_fts_update AFTER UPDATE ON patterns BEGIN
            DELETE FROM patterns_fts WHERE rowid = old.rowid;
            INSERT INTO patterns_fts(rowid, pattern_id, description, tool_sequence, context_tags)
            VALUES (new.rowid, new.pattern_id, new.description, new.tool_sequence, new.context_tags);
        END
    """)

    # Memory entries FTS triggers
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS memory_entries_fts_insert AFTER INSERT ON memory_entries BEGIN
            INSERT INTO memory_entries_fts(rowid, entry_id, content)
            VALUES (new.entry_id, new.entry_id, new.content);
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS memory_entries_fts_delete AFTER DELETE ON memory_entries BEGIN
            DELETE FROM memory_entries_fts WHERE rowid = old.entry_id;
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS memory_entries_fts_update AFTER UPDATE ON memory_entries BEGIN
            DELETE FROM memory_entries_fts WHERE rowid = old.entry_id;
            INSERT INTO memory_entries_fts(rowid, entry_id, content)
            VALUES (new.entry_id, new.entry_id, new.content);
        END
    """)

    conn.commit()


def get_database_stats(conn: sqlite3.Connection) -> dict:
    """Get database statistics for status reporting.

    Args:
        conn: Database connection

    Returns:
        Dictionary with counts of key entities
    """
    stats = {}

    # Sessions count
    cursor = conn.execute("SELECT COUNT(*) FROM sessions")
    stats["sessions"] = cursor.fetchone()[0]

    # Messages count
    cursor = conn.execute("SELECT COUNT(*) FROM messages")
    stats["messages"] = cursor.fetchone()[0]

    # Tool uses count
    cursor = conn.execute("SELECT COUNT(*) FROM tool_uses")
    stats["tool_uses"] = cursor.fetchone()[0]

    # Patterns count
    cursor = conn.execute("SELECT COUNT(*) FROM patterns")
    stats["patterns"] = cursor.fetchone()[0]

    # Skills by state
    cursor = conn.execute("SELECT state, COUNT(*) FROM skills GROUP BY state")
    stats["skills_by_state"] = dict(cursor.fetchall())

    # Recent pipeline run
    cursor = conn.execute("""
        SELECT run_type, started_at, completed_at, success
        FROM pipeline_runs
        ORDER BY started_at DESC
        LIMIT 1
    """)
    last_run = cursor.fetchone()
    if last_run:
        stats["last_run"] = {
            "type": last_run[0],
            "started_at": last_run[1],
            "completed_at": last_run[2],
            "success": bool(last_run[3]),
        }

    return stats

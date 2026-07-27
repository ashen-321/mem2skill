"""SQLite database schema for mem2skills.

This module defines the complete database schema with:
- WAL mode for concurrent access
- FTS5 for full-text search
- Schema versioning for migrations
- Comprehensive indexes for performance
"""

import sqlite3
from pathlib import Path

# Schema version for migrations
SCHEMA_VERSION = 7


def _migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Migrate schema from v1 to v2.

    Adds new columns and tables for skill lifecycle engine.
    Each ALTER is wrapped in try/except for idempotency.
    """
    alterations = [
        "ALTER TABLE skills ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE skills ADD COLUMN content_hash TEXT",
        "ALTER TABLE patterns ADD COLUMN name TEXT",
        "ALTER TABLE patterns ADD COLUMN novelty_score REAL DEFAULT 0.0",
        "ALTER TABLE patterns ADD COLUMN source_type TEXT DEFAULT 'session'",
        "ALTER TABLE patterns ADD COLUMN status TEXT DEFAULT 'candidate'",
        "ALTER TABLE memory_entries ADD COLUMN content_hash TEXT",
        "ALTER TABLE memory_entries ADD COLUMN first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
        "ALTER TABLE memory_entries ADD COLUMN last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
    ]

    for sql in alterations:
        try:
            conn.execute(sql)
        except sqlite3.OperationalError:
            pass  # Column already exists

    # New tables (CREATE IF NOT EXISTS is inherently idempotent)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skill_transitions (
            transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_id TEXT NOT NULL,
            from_state TEXT NOT NULL,
            to_state TEXT NOT NULL,
            from_tier TEXT,
            to_tier TEXT,
            reason TEXT,
            transitioned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (skill_id) REFERENCES skills(skill_id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skill_merge_proposals (
            proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_a_id TEXT NOT NULL,
            skill_b_id TEXT NOT NULL,
            similarity REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            resolved_at TEXT,
            FOREIGN KEY (skill_a_id) REFERENCES skills(skill_id) ON DELETE CASCADE,
            FOREIGN KEY (skill_b_id) REFERENCES skills(skill_id) ON DELETE CASCADE
        )
    """)

    # New indexes
    for sql in [
        "CREATE INDEX IF NOT EXISTS idx_skill_transitions_skill ON skill_transitions(skill_id)",
        "CREATE INDEX IF NOT EXISTS idx_skill_transitions_time ON skill_transitions(transitioned_at)",
        "CREATE INDEX IF NOT EXISTS idx_merge_proposals_status ON skill_merge_proposals(status)",
        "CREATE INDEX IF NOT EXISTS idx_memory_content_hash ON memory_entries(content_hash)",
    ]:
        conn.execute(sql)

    # Update version
    conn.execute("INSERT OR IGNORE INTO schema_version (version) VALUES (?)", (2,))
    conn.commit()


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """Migrate schema from v2 to v3.

    Adds tracked_files table, messages.thinking/seq, skills registry columns,
    memory_entries.topic/promoted_to_pattern_id, patterns.signature/memory_entry_ids,
    pipeline_runs status columns, messages_fts, skill_merge_proposals.merged_skill_id.
    """
    alterations = [
        # schema_version.description
        "ALTER TABLE schema_version ADD COLUMN description TEXT",
        # tracked_files is a new table (handled below)
        # messages
        "ALTER TABLE messages ADD COLUMN thinking TEXT",
        "ALTER TABLE messages ADD COLUMN seq INTEGER",
        # skills — registry columns from design §4.6.2
        "ALTER TABLE skills ADD COLUMN display_name TEXT",
        "ALTER TABLE skills ADD COLUMN novelty_score REAL DEFAULT 0.0",
        "ALTER TABLE skills ADD COLUMN source_type TEXT DEFAULT 'session_pattern'",
        "ALTER TABLE skills ADD COLUMN source_projects TEXT DEFAULT '[]'",
        "ALTER TABLE skills ADD COLUMN version INTEGER DEFAULT 1",
        "ALTER TABLE skills ADD COLUMN template_content TEXT",
        "ALTER TABLE skills ADD COLUMN staging_path TEXT",
        "ALTER TABLE skills ADD COLUMN allowed_tools TEXT DEFAULT '[]'",
        "ALTER TABLE skills ADD COLUMN description TEXT",
        "ALTER TABLE skills ADD COLUMN first_seen TEXT",
        "ALTER TABLE skills ADD COLUMN last_seen TEXT",
        # memory_entries
        "ALTER TABLE memory_entries ADD COLUMN topic TEXT",
        "ALTER TABLE memory_entries ADD COLUMN promoted_to_pattern_id TEXT",
        # patterns
        "ALTER TABLE patterns ADD COLUMN signature TEXT",
        "ALTER TABLE patterns ADD COLUMN memory_entry_ids TEXT",
        # pipeline_runs
        "ALTER TABLE pipeline_runs ADD COLUMN status TEXT DEFAULT 'completed'",
        "ALTER TABLE pipeline_runs ADD COLUMN skills_staged INTEGER DEFAULT 0",
        "ALTER TABLE pipeline_runs ADD COLUMN skills_promoted INTEGER DEFAULT 0",
        "ALTER TABLE pipeline_runs ADD COLUMN skills_decayed INTEGER DEFAULT 0",
        # skill_merge_proposals
        "ALTER TABLE skill_merge_proposals ADD COLUMN merged_skill_id TEXT",
    ]

    for sql in alterations:
        try:
            conn.execute(sql)
        except sqlite3.OperationalError:
            pass  # Column already exists

    # New tracked_files table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tracked_files (
            file_path TEXT PRIMARY KEY,
            last_offset INTEGER NOT NULL DEFAULT 0,
            last_mtime REAL NOT NULL,
            last_size INTEGER NOT NULL
        )
    """)

    # Create unique index on patterns.signature (ignore if exists)
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_patterns_signature ON patterns(signature)")
    except sqlite3.OperationalError:
        pass

    # messages_fts virtual table
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            thinking,
            content='messages',
            content_rowid='message_id',
            tokenize='porter'
        )
    """)

    # messages_fts triggers
    for trigger_sql in [
        """CREATE TRIGGER IF NOT EXISTS messages_fts_insert AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content, thinking)
            VALUES (new.message_id, new.content, new.thinking);
        END""",
        """CREATE TRIGGER IF NOT EXISTS messages_fts_delete AFTER DELETE ON messages BEGIN
            DELETE FROM messages_fts WHERE rowid = old.message_id;
        END""",
        """CREATE TRIGGER IF NOT EXISTS messages_fts_update AFTER UPDATE ON messages BEGIN
            DELETE FROM messages_fts WHERE rowid = old.message_id;
            INSERT INTO messages_fts(rowid, content, thinking)
            VALUES (new.message_id, new.content, new.thinking);
        END""",
    ]:
        conn.execute(trigger_sql)

    # New indexes
    for sql in [
        "CREATE INDEX IF NOT EXISTS idx_tracked_files_mtime ON tracked_files(last_mtime)",
        "CREATE INDEX IF NOT EXISTS idx_messages_seq ON messages(session_id, seq)",
    ]:
        conn.execute(sql)

    conn.execute("INSERT OR IGNORE INTO schema_version (version, description) VALUES (?, ?)",
                 (3, "Add tracked_files, messages_fts, registry columns, pattern signature"))
    conn.commit()


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """Migrate schema from v3 to v4 (mem2skills v0.2 — Skill IR pipeline).

    Adds the four tables that back the Stage-2..Stage-5 pipeline:
      - skill_ir            (one row per skill+version)
      - verification        (per-run Stage 3 / Stage 4 results)
      - drift_kpis          (rolling per-window pass-rates)
      - skill_provenance    (episode → skill version mapping)
      - episodes            (Stage-1 EpisodeBundle persistence)

    Additive only: no v3 table is dropped or altered.
    """
    # Episodes — Stage 1 output
    conn.execute("""
        CREATE TABLE IF NOT EXISTS episodes (
            episode_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            project_name TEXT NOT NULL,
            task_intent TEXT NOT NULL DEFAULT '',
            observable_outcome TEXT NOT NULL DEFAULT '',
            success_signal TEXT NOT NULL DEFAULT 'unknown',
            tool_call_count INTEGER NOT NULL DEFAULT 0,
            bundle_json TEXT NOT NULL,
            started_at TEXT,
            ended_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Skill IR records (one row per skill+version)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skill_ir (
            skill_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            ir_yaml TEXT NOT NULL,
            ir_hash TEXT NOT NULL,
            intent_cluster TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK(status IN
                ('candidate','rlvr_passed','admitted','quarantined','retired')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (skill_id, version)
        )
    """)

    # Verification (Stage 3 + Stage 4 outputs)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS verification (
            skill_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            stage TEXT NOT NULL CHECK(stage IN ('rlvr','game')),
            rlvr_pass_rate REAL,
            generalization_gap REAL,
            prover_verifier_score REAL,
            judges_json TEXT,
            proposer_rounds INTEGER,
            ran_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (skill_id, version, stage, ran_at)
        )
    """)

    # Drift KPIs (Stage 5 monitor)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS drift_kpis (
            skill_id TEXT NOT NULL,
            window_started_at TEXT NOT NULL,
            invocations INTEGER NOT NULL DEFAULT 0,
            successes INTEGER NOT NULL DEFAULT 0,
            pass_rate REAL,
            alarm INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (skill_id, window_started_at)
        )
    """)

    # Provenance: episodes → skill version
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skill_provenance (
            skill_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            episode_id TEXT NOT NULL,
            PRIMARY KEY (skill_id, version, episode_id)
        )
    """)

    # Indexes
    for sql in [
        "CREATE INDEX IF NOT EXISTS idx_skill_ir_status ON skill_ir(status)",
        "CREATE INDEX IF NOT EXISTS idx_skill_ir_cluster ON skill_ir(intent_cluster)",
        "CREATE INDEX IF NOT EXISTS idx_episodes_session ON episodes(session_id)",
        "CREATE INDEX IF NOT EXISTS idx_episodes_project ON episodes(project_name)",
        "CREATE INDEX IF NOT EXISTS idx_episodes_signal ON episodes(success_signal)",
        "CREATE INDEX IF NOT EXISTS idx_verification_skill ON verification(skill_id, version)",
        "CREATE INDEX IF NOT EXISTS idx_drift_skill ON drift_kpis(skill_id)",
        "CREATE INDEX IF NOT EXISTS idx_provenance_episode ON skill_provenance(episode_id)",
    ]:
        conn.execute(sql)

    conn.execute(
        "INSERT OR IGNORE INTO schema_version (version, description) VALUES (?, ?)",
        (4, "v0.2 Skill IR pipeline: episodes, skill_ir, verification, drift, provenance"),
    )
    conn.commit()


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Migrate schema from v4 to v5 (skill recall).

    Adds the skills_fts external-content FTS5 index (plus sync triggers) used by
    recall, and the bitemporal validity columns skills.valid_from / valid_to.

    Additive only and safe to call repeatedly: the FTS index is rebuilt from
    scratch and the ALTERs are guarded by a column-existence check.
    """
    # FTS for skills — external content, no data duplication
    fts_existed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'skills_fts'"
    ).fetchone() is not None
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(
            skill_id UNINDEXED,
            skill_name,
            display_name,
            description,
            template_content,
            content='skills',
            content_rowid='rowid'
        )
    """)

    # skills_fts triggers. Deletes use the FTS5 'delete' command rather than a
    # plain DELETE: with content='skills' the row is already gone by the time an
    # AFTER DELETE trigger runs, so FTS5 cannot recover the old terms and later
    # MATCH queries fail with "missing row from content table".
    for trigger_sql in [
        """CREATE TRIGGER IF NOT EXISTS skills_fts_insert AFTER INSERT ON skills BEGIN
            INSERT INTO skills_fts(rowid, skill_id, skill_name, display_name, description, template_content)
            VALUES (new.rowid, new.skill_id, new.skill_name, new.display_name, new.description, new.template_content);
        END""",
        """CREATE TRIGGER IF NOT EXISTS skills_fts_delete AFTER DELETE ON skills BEGIN
            INSERT INTO skills_fts(skills_fts, rowid, skill_id, skill_name, display_name, description, template_content)
            VALUES ('delete', old.rowid, old.skill_id, old.skill_name, old.display_name, old.description, old.template_content);
        END""",
        """CREATE TRIGGER IF NOT EXISTS skills_fts_update AFTER UPDATE ON skills BEGIN
            INSERT INTO skills_fts(skills_fts, rowid, skill_id, skill_name, display_name, description, template_content)
            VALUES ('delete', old.rowid, old.skill_id, old.skill_name, old.display_name, old.description, old.template_content);
            INSERT INTO skills_fts(rowid, skill_id, skill_name, display_name, description, template_content)
            VALUES (new.rowid, new.skill_id, new.skill_name, new.display_name, new.description, new.template_content);
        END""",
    ]:
        conn.execute(trigger_sql)

    # Bitemporal validity columns (set at promotion / retirement)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(skills)").fetchall()}
    for column in ("valid_from", "valid_to"):
        if column not in existing:
            conn.execute(f"ALTER TABLE skills ADD COLUMN {column} TEXT")

    # Backfill: triggers only fire on future writes, so index the rows a v4
    # database already had. Only on first creation — this function is also
    # called unconditionally from init_database(), and rebuilding the index on
    # every open would make each run pay for it. 'delete-all' rather than
    # DELETE FROM skills_fts, which errors when the index is empty but the
    # content table is not — exactly the state of a v4 database being upgraded.
    if not fts_existed:
        conn.execute("INSERT INTO skills_fts(skills_fts) VALUES('delete-all')")
        conn.execute("""
            INSERT INTO skills_fts(rowid, skill_id, skill_name, display_name, description, template_content)
            SELECT rowid, skill_id, skill_name, display_name, description, template_content FROM skills
        """)

    conn.execute(
        "INSERT OR IGNORE INTO schema_version (version, description) VALUES (?, ?)",
        (5, "Skill recall: skills_fts index, skills.valid_from/valid_to"),
    )
    conn.commit()


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    """Migrate schema from v5 to v6 (continual learning feedback loop).

    Adds the recall_impressions log — what recall surfaced, and whether the
    skill was subsequently applied and with what outcome — plus the per-skill
    aggregates those impressions are folded into by `m2s learn`.

    Additive only and safe to call repeatedly: this function is also called
    unconditionally from init_database().
    """
    # Impression log. Deliberately NO foreign key to sessions: an impression is
    # written at prompt time, whereas the session row only appears later, when
    # the Stop hook runs `m2s extract`. session_key is the transcript filename
    # stem, which is exactly how sessions.session_id is derived.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS recall_impressions (
            impression_id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_id TEXT NOT NULL,
            session_key TEXT,
            project_name TEXT,
            query_hash TEXT,
            term_count INTEGER,
            rank INTEGER,
            state_at_recall TEXT,
            rendered INTEGER NOT NULL DEFAULT 1,
            recalled_at TEXT NOT NULL,
            attributed_at TEXT,
            applied INTEGER,
            outcome TEXT,
            UNIQUE (skill_id, session_key, recalled_at)
        )
    """)
    for index_sql in (
        "CREATE INDEX IF NOT EXISTS idx_impressions_pending ON recall_impressions(attributed_at)",
        "CREATE INDEX IF NOT EXISTS idx_impressions_session ON recall_impressions(session_key)",
        "CREATE INDEX IF NOT EXISTS idx_impressions_skill ON recall_impressions(skill_id)",
    ):
        conn.execute(index_sql)

    # Evidence aggregates. Recomputed from recall_impressions rather than
    # incremented, so attribution can be replayed. skills.score is left alone:
    # it stays the synthesis prior.
    existing = {row[1] for row in conn.execute("PRAGMA table_info(skills)").fetchall()}
    for column, declaration in (
        ("use_count", "INTEGER DEFAULT 0"),
        ("last_used", "TEXT"),
        ("success_count", "INTEGER DEFAULT 0"),
        ("fail_count", "INTEGER DEFAULT 0"),
    ):
        if column not in existing:
            conn.execute(f"ALTER TABLE skills ADD COLUMN {column} {declaration}")

    # skill_usage predates any writer and carries no uniqueness guard. Attribution
    # is replayable, so add one — as an index, since the table cannot be altered.
    # Guarded because this migration also runs against partially built databases.
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_usage'"
    ).fetchone():
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_skill_usage_unique "
            "ON skill_usage(skill_id, session_id, used_at)"
        )

    # Narrow the FTS sync trigger. As created in v5 it fires on ANY update to
    # skills, so every evidence-counter write would delete and reinsert five
    # columns of FTS5 content for that row. CREATE TRIGGER IF NOT EXISTS does
    # not replace an existing trigger, hence the explicit drop.
    conn.execute("DROP TRIGGER IF EXISTS skills_fts_update")
    conn.execute("""
        CREATE TRIGGER skills_fts_update
        AFTER UPDATE OF skill_name, display_name, description, template_content ON skills BEGIN
            INSERT INTO skills_fts(skills_fts, rowid, skill_id, skill_name, display_name, description, template_content)
            VALUES ('delete', old.rowid, old.skill_id, old.skill_name, old.display_name, old.description, old.template_content);
            INSERT INTO skills_fts(rowid, skill_id, skill_name, display_name, description, template_content)
            VALUES (new.rowid, new.skill_id, new.skill_name, new.display_name, new.description, new.template_content);
        END
    """)

    conn.execute(
        "INSERT OR IGNORE INTO schema_version (version, description) VALUES (?, ?)",
        (6, "Continual learning: recall_impressions log, skills evidence aggregates"),
    )
    conn.commit()


def _migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    """Migrate schema from v6 to v7 (knowledge-graph audit verdicts).

    Adds `graph_audits`, the record of what the structural checks in
    `core.graph_audit` concluded about each skill: whether its provenance
    subgraph is intact, whether its edges resolve, whether it contradicts a rule
    the user wrote down.

    Only the latest verdict per (skill, check) is kept — UNIQUE is on that pair,
    not on the run — so re-auditing recomputes rather than accumulates, the same
    idempotence rule the evidence aggregates follow. `skill_id = ''` marks a
    corpus-level check, because SQLite treats NULLs as distinct in UNIQUE and
    would let duplicate corpus rows through.

    Additive only and safe to call repeatedly: this function is also called
    unconditionally from init_database().
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS graph_audits (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_at TEXT NOT NULL,
            skill_id TEXT NOT NULL DEFAULT '',
            check_id TEXT NOT NULL,
            verdict TEXT NOT NULL,
            blocking INTEGER NOT NULL DEFAULT 0,
            detail TEXT,
            UNIQUE (skill_id, check_id)
        )
    """)
    for index_sql in (
        "CREATE INDEX IF NOT EXISTS idx_graph_audits_run ON graph_audits(run_at)",
        "CREATE INDEX IF NOT EXISTS idx_graph_audits_verdict ON graph_audits(verdict)",
    ):
        conn.execute(index_sql)

    conn.execute(
        "INSERT OR IGNORE INTO schema_version (version, description) VALUES (?, ?)",
        (7, "Knowledge-graph audit: structural verdicts per skill"),
    )
    conn.commit()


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
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            description TEXT
        )
    """)

    # Check and set version
    cursor = conn.execute("SELECT version FROM schema_version ORDER BY version DESC LIMIT 1")
    current_version = cursor.fetchone()
    if current_version is None:
        conn.execute("INSERT INTO schema_version (version, description) VALUES (?, ?)",
                     (SCHEMA_VERSION, "Initial schema"))
    else:
        cv = current_version[0]
        if cv < 2:
            _migrate_v1_to_v2(conn)
        if cv < 3:
            _migrate_v2_to_v3(conn)
        if cv < 4:
            _migrate_v3_to_v4(conn)
        if cv < 5:
            _migrate_v4_to_v5(conn)
        if cv < 6:
            _migrate_v5_to_v6(conn)
        if cv < 7:
            _migrate_v6_to_v7(conn)

    # File tracking for incremental processing
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tracked_files (
            file_path TEXT PRIMARY KEY,
            last_offset INTEGER NOT NULL DEFAULT 0,
            last_mtime REAL NOT NULL,
            last_size INTEGER NOT NULL
        )
    """)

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
            thinking TEXT,
            has_thinking INTEGER DEFAULT 0,
            seq INTEGER,
            timestamp TEXT,
            FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
        )
    """)

    # Prevent duplicate messages on re-extraction
    # First, deduplicate existing data so the unique index can be created
    try:
        conn.execute("""
            DELETE FROM messages WHERE message_id NOT IN (
                SELECT MIN(message_id) FROM messages
                WHERE seq IS NOT NULL
                GROUP BY session_id, seq
            ) AND seq IS NOT NULL
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_seq
            ON messages(session_id, seq) WHERE seq IS NOT NULL
        """)
    except sqlite3.IntegrityError:
        pass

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
            name TEXT,
            description TEXT NOT NULL,
            signature TEXT UNIQUE,
            tool_sequence TEXT,
            context_tags TEXT,
            frequency INTEGER DEFAULT 1,
            score REAL DEFAULT 0.0,
            novelty_score REAL DEFAULT 0.0,
            source_type TEXT DEFAULT 'session',
            status TEXT DEFAULT 'candidate',
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            session_ids TEXT,
            memory_entry_ids TEXT,
            metadata TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Skills table - skill lifecycle tracking (registry per §4.6.2)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skills (
            skill_id TEXT PRIMARY KEY,
            skill_name TEXT NOT NULL UNIQUE,
            display_name TEXT,
            pattern_id TEXT,
            state TEXT NOT NULL DEFAULT 'staged',
            tier TEXT NOT NULL DEFAULT 'fresh',
            pinned INTEGER NOT NULL DEFAULT 0,
            score REAL DEFAULT 0.0,
            frequency INTEGER DEFAULT 0,
            novelty_score REAL DEFAULT 0.0,
            source_type TEXT DEFAULT 'session_pattern',
            source_projects TEXT DEFAULT '[]',
            version INTEGER DEFAULT 1,
            content_hash TEXT,
            template_content TEXT,
            staging_path TEXT,
            install_path TEXT,
            allowed_tools TEXT DEFAULT '[]',
            description TEXT,
            first_seen TEXT,
            last_seen TEXT,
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
            topic TEXT,
            entry_type TEXT NOT NULL,
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            promoted_to_pattern_id TEXT,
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
            status TEXT NOT NULL DEFAULT 'running',
            sessions_processed INTEGER DEFAULT 0,
            patterns_discovered INTEGER DEFAULT 0,
            skills_created INTEGER DEFAULT 0,
            skills_staged INTEGER DEFAULT 0,
            skills_promoted INTEGER DEFAULT 0,
            skills_decayed INTEGER DEFAULT 0,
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

    # Skill transitions - audit log for lifecycle changes
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skill_transitions (
            transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_id TEXT NOT NULL,
            from_state TEXT NOT NULL,
            to_state TEXT NOT NULL,
            from_tier TEXT,
            to_tier TEXT,
            reason TEXT,
            transitioned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (skill_id) REFERENCES skills(skill_id) ON DELETE CASCADE
        )
    """)

    # Skill merge proposals
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skill_merge_proposals (
            proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_a_id TEXT NOT NULL,
            skill_b_id TEXT NOT NULL,
            similarity REAL NOT NULL,
            merged_skill_id TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            resolved_at TEXT,
            FOREIGN KEY (skill_a_id) REFERENCES skills(skill_id) ON DELETE CASCADE,
            FOREIGN KEY (skill_b_id) REFERENCES skills(skill_id) ON DELETE CASCADE,
            FOREIGN KEY (merged_skill_id) REFERENCES skills(skill_id) ON DELETE SET NULL
        )
    """)

    # v0.2 (schema v4) tables — idempotent, safe on fresh installs.
    _migrate_v3_to_v4(conn)

    # Recall (schema v5): skills_fts + validity columns — idempotent.
    _migrate_v4_to_v5(conn)

    # Continual learning (schema v6): impression log + evidence aggregates — idempotent.
    _migrate_v5_to_v6(conn)

    # Graph audit (schema v7): structural verdicts per skill — idempotent.
    _migrate_v6_to_v7(conn)

    conn.commit()


def _create_indexes(conn: sqlite3.Connection) -> None:
    """Create indexes for query performance."""

    indexes = [
        # Sessions indexes
        "CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_name)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_time ON sessions(start_time)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_file ON sessions(file_path)",

        # Tracked files indexes
        "CREATE INDEX IF NOT EXISTS idx_tracked_files_mtime ON tracked_files(last_mtime)",

        # Messages indexes
        "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_role ON messages(role)",
        "CREATE INDEX IF NOT EXISTS idx_messages_seq ON messages(session_id, seq)",

        # Tool uses indexes
        "CREATE INDEX IF NOT EXISTS idx_tool_uses_session ON tool_uses(session_id)",
        "CREATE INDEX IF NOT EXISTS idx_tool_uses_tool ON tool_uses(tool_name)",
        "CREATE INDEX IF NOT EXISTS idx_tool_uses_success ON tool_uses(success)",

        # Patterns indexes
        "CREATE INDEX IF NOT EXISTS idx_patterns_type ON patterns(pattern_type)",
        "CREATE INDEX IF NOT EXISTS idx_patterns_score ON patterns(score)",
        "CREATE INDEX IF NOT EXISTS idx_patterns_last_seen ON patterns(last_seen)",
        "CREATE INDEX IF NOT EXISTS idx_patterns_status ON patterns(status)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_patterns_signature ON patterns(signature)",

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

        # Skill transitions indexes
        "CREATE INDEX IF NOT EXISTS idx_skill_transitions_skill ON skill_transitions(skill_id)",
        "CREATE INDEX IF NOT EXISTS idx_skill_transitions_time ON skill_transitions(transitioned_at)",

        # Skill merge proposals indexes
        "CREATE INDEX IF NOT EXISTS idx_merge_proposals_status ON skill_merge_proposals(status)",

        # Memory content hash for dedup
        "CREATE INDEX IF NOT EXISTS idx_memory_content_hash ON memory_entries(content_hash)",
    ]

    for index_sql in indexes:
        conn.execute(index_sql)

    conn.commit()


def _create_fts_tables(conn: sqlite3.Connection) -> None:
    """Create FTS5 full-text search tables."""

    # FTS for messages (content + thinking)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            thinking,
            content='messages',
            content_rowid='message_id',
            tokenize='porter'
        )
    """)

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

    # Messages FTS triggers
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS messages_fts_insert AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content, thinking)
            VALUES (new.message_id, new.content, new.thinking);
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS messages_fts_delete AFTER DELETE ON messages BEGIN
            DELETE FROM messages_fts WHERE rowid = old.message_id;
        END
    """)

    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS messages_fts_update AFTER UPDATE ON messages BEGIN
            DELETE FROM messages_fts WHERE rowid = old.message_id;
            INSERT INTO messages_fts(rowid, content, thinking)
            VALUES (new.message_id, new.content, new.thinking);
        END
    """)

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

    # Rebuild FTS indexes to pick up any pre-existing data (e.g. after migration).
    # skills_fts is deliberately absent: _migrate_v4_to_v5 backfills it once on
    # creation and triggers keep it in sync, so rebuilding it here would redo
    # that work on every init_database().
    for fts_table in ("messages_fts", "tool_uses_fts", "patterns_fts", "memory_entries_fts"):
        conn.execute(f"INSERT INTO {fts_table}({fts_table}) VALUES('rebuild')")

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
    cursor = conn.execute("SELECT state, COUNT(*) as cnt FROM skills GROUP BY state")
    stats["skills_by_state"] = {row[0]: row[1] for row in cursor.fetchall()}

    # Skills by tier (active only)
    cursor = conn.execute("SELECT tier, COUNT(*) as cnt FROM skills WHERE state = 'active' GROUP BY tier")
    stats["skills_by_tier"] = {row[0]: row[1] for row in cursor.fetchall()}

    # Pinned count
    cursor = conn.execute("SELECT COUNT(*) FROM skills WHERE pinned = 1")
    stats["pinned_skills"] = cursor.fetchone()[0]

    # Memory entries
    cursor = conn.execute("SELECT COUNT(*) FROM memory_entries")
    stats["memory_entries"] = cursor.fetchone()[0]

    # Pending merge proposals
    cursor = conn.execute("SELECT COUNT(*) FROM skill_merge_proposals WHERE status = 'pending'")
    stats["pending_merges"] = cursor.fetchone()[0]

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

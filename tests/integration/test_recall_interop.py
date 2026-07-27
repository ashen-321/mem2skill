"""Interop tests for the schema v4 -> v5 (skill recall) upgrade.

A v4 database is the state every existing installation is in. These tests build
one from the frozen v4 `skills` DDL, run the normal init entry point over it, and
assert that the recall path works against the *pre-existing* rows -- not just
against rows inserted after the FTS triggers were created -- and that the
pre-recall CLI surface still works on the upgraded file.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from click.testing import CliRunner

from mem2skills.cli import cli
from mem2skills.db.queries import recall_skills
from mem2skills.db.schema import SCHEMA_VERSION, init_database

pytestmark = pytest.mark.integration


# The `skills` DDL as it stood at schema v4: no valid_from / valid_to, no
# skills_fts. Frozen here on purpose -- if src drifts, this fixture must not.
V4_SKILLS_DDL = """
CREATE TABLE skills (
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
    retired_at TEXT
)
"""

PRE_EXISTING_SKILLS = [
    ("sk-1", "pytest-debugging", "Pytest Debugging",
     "Debug failing pytest tests with verbose output and fixtures",
     "Run pytest with -vv and inspect the fixture chain", "active"),
    ("sk-2", "sqlite-migration", "SQLite Migration",
     "Apply an additive sqlite schema migration safely",
     "ALTER TABLE guarded by a PRAGMA table_info check", "active"),
    ("sk-3", "docker-compose-rebuild", "Docker Compose Rebuild",
     "Rebuild docker compose services after a dependency change",
     "docker compose build --no-cache then up -d", "active"),
    ("sk-4", "git-bisect-regression", "Git Bisect Regression",
     "Locate a regression commit with git bisect run",
     "git bisect start then git bisect run pytest", "active"),
    ("sk-5", "retired-pytest-helper", "Retired Pytest Helper",
     "An old pytest helper kept only for history",
     "legacy pytest wrapper", "retired"),
]


@pytest.fixture
def v4_db(tmp_path):
    """A schema-v4-shaped database with a handful of pre-existing skills."""
    db_path = tmp_path / "mem2skills.db"
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            description TEXT
        )
    """)
    conn.execute("INSERT INTO schema_version (version, description) VALUES (4, 'v4 fixture')")
    conn.execute(V4_SKILLS_DDL)
    conn.executemany(
        """INSERT INTO skills
           (skill_id, skill_name, display_name, description, template_content, state,
            promoted_at, source_projects)
           VALUES (?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00', '["alpha"]')""",
        PRE_EXISTING_SKILLS,
    )
    conn.commit()

    # Sanity: the fixture really is pre-v5.
    assert "skills_fts" not in {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()
    }
    columns = {r[1] for r in conn.execute("PRAGMA table_info(skills)").fetchall()}
    assert "valid_from" not in columns and "valid_to" not in columns
    conn.close()
    return db_path


def _schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return int(row[0])


def test_v4_db_upgrades_to_v5_and_backfills_fts(v4_db):
    """init_database on a v4 file reaches the current schema and indexes pre-existing rows."""
    conn = init_database(v4_db)
    try:
        assert _schema_version(conn) == SCHEMA_VERSION

        columns = {r[1] for r in conn.execute("PRAGMA table_info(skills)").fetchall()}
        assert {"valid_from", "valid_to"} <= columns

        indexed = {
            r[0] for r in conn.execute("SELECT skill_id FROM skills_fts").fetchall()
        }
        assert indexed == {s[0] for s in PRE_EXISTING_SKILLS}

        # External-content index must agree with the content table.
        conn.execute("INSERT INTO skills_fts(skills_fts) VALUES('integrity-check')")
    finally:
        conn.close()


def test_recall_returns_pre_existing_skills(v4_db):
    """recall_skills finds rows that predate the FTS triggers."""
    conn = init_database(v4_db)
    try:
        rows = recall_skills(conn, "how do I debug a failing pytest test?", k=5)
        names = [r["skill_name"] for r in rows]
        assert "pytest-debugging" in names
        # state filter defaults to active, so the retired legacy helper is excluded
        assert "retired-pytest-helper" not in names

        rows = recall_skills(conn, "sqlite schema migration", k=5)
        assert rows and rows[0]["skill_name"] == "sqlite-migration"

        # project filter and bitemporal as_of still resolve against backfilled rows
        assert recall_skills(conn, "sqlite migration", project="alpha")
        assert recall_skills(conn, "sqlite migration", project="beta") == []
        assert recall_skills(conn, "sqlite migration", as_of="2026-06-01T00:00:00")
    finally:
        conn.close()


def test_rerunning_migration_is_a_noop(v4_db):
    """Second and third init_database calls must not duplicate FTS rows."""
    conn = init_database(v4_db)
    first = conn.execute("SELECT COUNT(*) FROM skills_fts").fetchone()[0]
    conn.close()

    for _ in range(2):
        conn = init_database(v4_db)
        conn.close()

    conn = sqlite3.connect(v4_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM skills_fts").fetchone()[0] == first
        assert first == len(PRE_EXISTING_SKILLS)
        assert _schema_version(conn) == SCHEMA_VERSION
        # One schema_version row per version, not one per re-run.
        assert conn.execute(
            "SELECT COUNT(*) FROM schema_version WHERE version = 5"
        ).fetchone()[0] == 1
        # Duplicated FTS rows would surface as the same skill twice.
        hits = recall_skills(conn, "pytest debugging", k=5)
        assert hits and len(hits) == len({h["skill_id"] for h in hits})
    finally:
        conn.close()


@pytest.fixture
def upgraded_cli_env(v4_db, tmp_path):
    """Config file pointing at the upgraded v4 database."""
    conn = init_database(v4_db)
    conn.close()

    for name in ("staging", "archive", "projects", "skills"):
        (tmp_path / name).mkdir(exist_ok=True)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.dump({
        "paths": {
            "claude_projects": str(tmp_path / "projects"),
            "claude_skills": str(tmp_path / "skills"),
            "mem2skills_root": str(tmp_path),
            "database": str(v4_db),
            "staging": str(tmp_path / "staging"),
            "archive": str(tmp_path / "archive"),
        },
    }))
    return config_path


@pytest.mark.parametrize("command", ["status", "list", "doctor"])
def test_pre_recall_cli_commands_still_work_on_upgraded_db(upgraded_cli_env, command):
    """Backward compatibility: existing read commands succeed on a v5 database."""
    result = CliRunner().invoke(cli, ["--config", str(upgraded_cli_env), command])
    assert result.exit_code == 0, result.output


def test_doctor_reports_recall_readiness_on_upgraded_db(upgraded_cli_env):
    """doctor sees the backfilled index and the shipped default (recall off)."""
    result = CliRunner().invoke(cli, ["--config", str(upgraded_cli_env), "doctor"])
    assert result.exit_code == 0, result.output
    assert f"Schema version: {SCHEMA_VERSION}" in result.output
    assert f"present, {len(PRE_EXISTING_SKILLS)} indexed rows" in result.output
    assert "recall.enabled:  False" in result.output


def _enable_loop(config_path, **learning):
    data = yaml.safe_load(config_path.read_text())
    data["recall"] = {"enabled": True, "k": 3, "max_tokens": 800}
    data["learning"] = {
        "enabled": True, "holdout_rate": 0.0, "trial_slots": 1,
        "min_sessions": 2, "min_success_rate": 0.2, **learning,
    }
    config_path.write_text(yaml.dump(data))


def _arrange_trial_candidate(db_path, staging_dir):
    """A staged skill with a non-trivial pattern, installable on promotion."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_type, description, tool_sequence, "
        "frequency, score, first_seen, last_seen) VALUES "
        "('p-flake', 'tool_sequence', 'stabilise a flaky run', 'Bash|WebFetch|Edit', "
        "4, 0.6, '2026-01-01T00:00:00', '2026-01-01T00:00:00')"
    )
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, description,
                               pattern_id, state, score, source_projects)
           VALUES ('sk-flake', 'stabilise-flaky-pytest', 'Stabilise Flaky Pytest',
                   'Stabilise a flaky pytest run by pinning the seed',
                   'p-flake', 'staged', 0.6, '["alpha"]')"""
    )
    conn.commit()
    conn.close()

    skill_dir = staging_dir / "stabilise-flaky-pytest"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: stabilise-flaky-pytest\n---\npin the seed\n"
    )


def _record_session(db_path, session_id, tools, base_minutes):
    """A session whose tool trace replays the skill's sequence, successfully."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR IGNORE INTO sessions (session_id, project_name, file_path, start_time) "
        "VALUES (?, 'alpha', ?, '2026-01-01T00:00:00')",
        (session_id, f"/tmp/{session_id}.jsonl"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO messages (message_id, session_id, role) VALUES (1, ?, 'assistant')",
        (session_id,),
    )
    base = datetime.now(timezone.utc) + timedelta(minutes=base_minutes)
    for index, tool in enumerate(tools):
        stamp = (base + timedelta(seconds=30 * index)).isoformat(timespec="seconds")
        conn.execute(
            "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, "
            "input_params, output, success, timestamp) VALUES (?,?,1,?,'','',1,?)",
            (f"{session_id}-{index}", session_id, tool, stamp.replace("+00:00", "Z")),
        )
    conn.commit()
    conn.close()


def test_v4_to_learning_loop_end_to_end(v4_db, tmp_path, upgraded_cli_env):
    """v4 → init → recall → session → learn → evidence promotion, via the CLI."""
    _enable_loop(upgraded_cli_env)
    _arrange_trial_candidate(v4_db, tmp_path / "staging")
    runner = CliRunner()

    # Two sessions, each recalling the staged candidate through the trial slot.
    for index, session in enumerate(("sess-alpha", "sess-beta")):
        recalled = runner.invoke(cli, [
            "--config", str(upgraded_cli_env), "recall",
            "stabilise the flaky pytest run", "--session-key", session,
            "--project", "alpha",
        ])
        assert recalled.exit_code == 0, recalled.output
        assert "_(unverified trial candidate)_" in recalled.output
        _record_session(v4_db, session, ["Bash", "WebFetch", "Edit"], base_minutes=index + 1)

    learned = runner.invoke(cli, ["--config", str(upgraded_cli_env), "learn"])
    assert learned.exit_code == 0, learned.output
    assert "applied (success): 2" in learned.output
    assert "Promoted on evidence: stabilise-flaky-pytest" in learned.output

    conn = sqlite3.connect(v4_db)
    try:
        state, successes, fails, uses = conn.execute(
            "SELECT state, success_count, fail_count, use_count FROM skills "
            "WHERE skill_id = 'sk-flake'"
        ).fetchone()
        assert (state, successes, fails, uses) == ("active", 2, 0, 2)
        # One usage row per confirmed application, and the transition is logged.
        assert conn.execute(
            "SELECT COUNT(*) FROM skill_usage WHERE skill_id = 'sk-flake'"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM skill_transitions "
            "WHERE skill_id = 'sk-flake' AND to_state = 'active'"
        ).fetchone()[0] == 1
        # A promoted skill is reachable by the ordinary exploit path now.
        assert recall_skills(conn, "flaky pytest run")[0]["skill_id"] == "sk-flake"
    finally:
        conn.close()

    # Replaying learn must not inflate anything.
    again = runner.invoke(cli, ["--config", str(upgraded_cli_env), "learn"])
    assert again.exit_code == 0, again.output
    conn = sqlite3.connect(v4_db)
    try:
        assert conn.execute(
            "SELECT success_count, fail_count, use_count FROM skills WHERE skill_id = 'sk-flake'"
        ).fetchone() == (2, 0, 2)
    finally:
        conn.close()


def test_v5_database_that_only_ever_recalled_is_migrated_by_learn(v4_db, upgraded_cli_env):
    """A file that served recall on v5 must be migrated before learn touches it."""
    conn = sqlite3.connect(v4_db)
    conn.execute("DROP TABLE recall_impressions")
    for column in ("use_count", "last_used", "success_count", "fail_count"):
        conn.execute(f"ALTER TABLE skills DROP COLUMN {column}")
    conn.execute("DELETE FROM schema_version WHERE version >= 6")
    conn.commit()
    conn.close()

    _enable_loop(upgraded_cli_env)
    runner = CliRunner()

    # Recall still works on the un-migrated file, and writes no DDL.
    recalled = runner.invoke(cli, [
        "--config", str(upgraded_cli_env), "recall", "debug a failing pytest test",
        "--session-key", "sess-v5",
    ])
    assert recalled.exit_code == 0, recalled.output
    conn = sqlite3.connect(v4_db)
    assert conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'recall_impressions'"
    ).fetchone() is None
    conn.close()

    # learn migrates first, then ingests what recall spooled.
    learned = runner.invoke(cli, ["--config", str(upgraded_cli_env), "learn"])
    assert learned.exit_code == 0, learned.output
    conn = sqlite3.connect(v4_db)
    try:
        assert _schema_version(conn) == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM recall_impressions").fetchone()[0] >= 1
    finally:
        conn.close()

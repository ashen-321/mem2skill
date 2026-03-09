"""Tests for the SkillSynthesizer."""

import sqlite3
from pathlib import Path

import pytest

from mem2skills.core.synthesizer import SkillSynthesizer
from mem2skills.db import init_database


def _insert_pattern(conn, pattern_id, pattern_type="tool_sequence",
                    description="Tool sequence: Read → Grep → Edit",
                    tool_sequence="Read|Grep|Edit", score=0.75, frequency=5):
    """Helper to insert a pattern row."""
    conn.execute(
        """
        INSERT INTO patterns
            (pattern_id, pattern_type, description, tool_sequence,
             context_tags, frequency, score, first_seen, last_seen, created_at)
        VALUES (?, ?, ?, ?, 'proj-a|proj-b', ?, ?, '2025-01-01', '2025-03-01', '2025-01-01')
        """,
        (pattern_id, pattern_type, description, tool_sequence, frequency, score),
    )
    conn.commit()


@pytest.fixture
def synth(test_config, db_conn):
    """Create a SkillSynthesizer wired to temp paths."""
    return SkillSynthesizer(
        db_path=test_config.get("paths.database"),
        staging_dir=test_config.get("paths.staging"),
        skills_dir=test_config.get("paths.claude_skills"),
        config=test_config,
    )


# ---------------------------------------------------------------
# _generate_skill_name
# ---------------------------------------------------------------

class TestGenerateSkillName:
    def test_tool_sequence_with_distinctive_tool(self, synth):
        pattern = {"pattern_type": "tool_sequence", "tool_sequence": "Read|Agent|Edit"}
        assert synth._generate_skill_name(pattern) == "agent-workflow"

    def test_tool_sequence_all_basic(self, synth):
        pattern = {"pattern_type": "tool_sequence", "tool_sequence": "Read|Grep|Edit"}
        # Falls back to joining names since no distinctive tools
        assert synth._generate_skill_name(pattern) == "read-grep-edit"

    def test_error_recovery_with_type(self, synth):
        pattern = {"pattern_type": "error_recovery", "tool_sequence": "Bash|Read|Edit",
                   "metadata": '{"error_type": "test-failure"}'}
        assert synth._generate_skill_name(pattern) == "test-failure-bash-recovery"

    def test_error_recovery_unknown_type(self, synth):
        pattern = {"pattern_type": "error_recovery", "tool_sequence": "Bash|Read|Edit"}
        assert synth._generate_skill_name(pattern) == "bash-error-recovery"

    def test_truncation(self, synth):
        pattern = {"pattern_type": "tool_sequence",
                   "tool_sequence": "Read|Agent|Edit|Bash|WebFetch|Read|NotebookEdit"}
        name = synth._generate_skill_name(pattern)
        assert len(name) <= 30

    def test_empty_tool_sequence(self, synth):
        pattern = {"pattern_type": "tool_sequence", "tool_sequence": ""}
        assert synth._generate_skill_name(pattern) == "unknown-sequence"


# ---------------------------------------------------------------
# synthesize
# ---------------------------------------------------------------

class TestSynthesize:
    def test_creates_staging_files(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-001", score=0.5)
        stats = synth.synthesize()

        staging = test_config.get("paths.staging")
        skill_dirs = list(staging.iterdir())
        assert len(skill_dirs) == 1
        assert (skill_dirs[0] / "SKILL.md").exists()
        assert stats["created"] == 1

    def test_registers_in_db(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-002", score=0.5)
        synth.synthesize()

        row = db_conn.execute(
            "SELECT skill_name, state, pattern_id FROM skills WHERE pattern_id = 'pat-002'"
        ).fetchone()
        assert row is not None
        assert row[1] == "staged"

    def test_auto_promote_high_score(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-003", score=0.85)
        stats = synth.synthesize()

        assert stats["auto_promoted"] == 1

        # Check DB state is active
        row = db_conn.execute(
            "SELECT state, install_path FROM skills WHERE pattern_id = 'pat-003'"
        ).fetchone()
        assert row[0] == "active"
        assert row[1] is not None

        # Check file exists in skills dir
        skills_dir = test_config.get("paths.claude_skills")
        installed = list(skills_dir.rglob("SKILL.md"))
        assert len(installed) == 1

    def test_skip_existing_skills(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-004", score=0.6)

        # First run creates the skill
        stats1 = synth.synthesize()
        assert stats1["created"] == 1

        # Second run skips it (already has a skill)
        stats2 = synth.synthesize()
        assert stats2["created"] == 0

    def test_min_score_filter(self, synth, db_conn):
        _insert_pattern(db_conn, "pat-low", score=0.2)
        _insert_pattern(db_conn, "pat-high", score=0.8)
        stats = synth.synthesize(min_score=0.5)
        assert stats["created"] == 1

    def test_error_recovery_template(self, synth, db_conn, test_config):
        _insert_pattern(
            db_conn, "pat-err",
            pattern_type="error_recovery",
            description="Error recovery: Bash error → Read → Edit",
            tool_sequence="Bash|Read|Edit",
            score=0.6,
        )
        stats = synth.synthesize()
        assert stats["created"] == 1

        staging = test_config.get("paths.staging")
        # Find the skill dir (should contain 'recovery')
        skill_dirs = list(staging.iterdir())
        content = (skill_dirs[0] / "SKILL.md").read_text()
        assert "Diagnostic Reasoning" in content
        assert "Recovery Process" in content
        assert "Self-Learning" in content


# ---------------------------------------------------------------
# promote
# ---------------------------------------------------------------

class TestPromote:
    def test_installs_to_skills_dir(self, synth, db_conn, test_config):
        # Create a staged skill first
        _insert_pattern(db_conn, "pat-005", score=0.5)
        synth.synthesize()

        # Get the skill name from DB
        row = db_conn.execute(
            "SELECT skill_name FROM skills WHERE pattern_id = 'pat-005'"
        ).fetchone()
        skill_name = row[0]

        install_path = synth.promote(skill_name)
        assert Path(install_path).exists()

        # DB should reflect active state
        row = db_conn.execute(
            "SELECT state FROM skills WHERE skill_name = ?", (skill_name,)
        ).fetchone()
        assert row[0] == "active"

    def test_promote_missing_skill_raises(self, synth):
        with pytest.raises(FileNotFoundError):
            synth.promote("nonexistent-skill")

    def test_promote_already_active_raises(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-006", score=0.85)
        synth.synthesize()  # auto-promotes

        row = db_conn.execute(
            "SELECT skill_name FROM skills WHERE pattern_id = 'pat-006'"
        ).fetchone()
        skill_name = row[0]

        with pytest.raises(ValueError, match="not staged"):
            synth.promote(skill_name)

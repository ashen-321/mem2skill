"""Tests for the SkillUpdater lifecycle engine."""

import hashlib
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

from mem2skills.core.updater import SkillUpdater
from mem2skills.db import init_database


@pytest.fixture
def updater(test_config):
    """Create a SkillUpdater wired to temp paths."""
    return SkillUpdater(
        db_path=test_config.get("paths.database"),
        skills_dir=test_config.get("paths.claude_skills"),
        archive_dir=test_config.get("paths.archive"),
        config=test_config,
    )


def _insert_active_skill(conn, skill_id, skill_name, score=0.5, tier="fresh",
                          pinned=0, pattern_id=None, install_path=None,
                          promoted_at=None, last_refreshed=None, content_hash=None):
    """Helper to insert an active skill."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO skills (skill_id, skill_name, pattern_id, state, tier, score,
                           pinned, content_hash, install_path, promoted_at, last_refreshed, created_at)
        VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (skill_id, skill_name, pattern_id, tier, score, pinned, content_hash,
         install_path, promoted_at or now, last_refreshed, now),
    )
    conn.commit()


def _insert_pattern(conn, pattern_id, tool_sequence="Read|Grep|Edit",
                    last_seen=None):
    """Helper to insert a pattern."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO patterns (pattern_id, pattern_type, description, tool_sequence,
                             frequency, score, first_seen, last_seen, created_at)
        VALUES (?, 'tool_sequence', 'test pattern', ?, 5, 0.6, ?, ?, ?)
        """,
        (pattern_id, tool_sequence, now, last_seen or now, now),
    )
    conn.commit()


class TestDecayTiers:
    def test_fresh_within_threshold(self, updater, db_conn):
        now = datetime.now(timezone.utc)
        _insert_active_skill(db_conn, "s1", "skill-fresh", tier="fresh",
                            promoted_at=now.isoformat())
        stats = updater.update()
        row = db_conn.execute("SELECT tier FROM skills WHERE skill_id = 's1'").fetchone()
        assert row[0] == "fresh"

    def test_aging_tier(self, updater, db_conn):
        old = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat()
        _insert_active_skill(db_conn, "s2", "skill-aging", tier="fresh",
                            promoted_at=old)
        updater.update()
        row = db_conn.execute("SELECT tier FROM skills WHERE skill_id = 's2'").fetchone()
        assert row[0] == "aging"

    def test_stale_tier(self, updater, db_conn):
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        _insert_active_skill(db_conn, "s3", "skill-stale", tier="fresh",
                            promoted_at=old)
        updater.update()
        row = db_conn.execute("SELECT tier FROM skills WHERE skill_id = 's3'").fetchone()
        assert row[0] == "stale"

    def test_active_tier(self, updater, db_conn):
        old = (datetime.now(timezone.utc) - timedelta(days=50)).isoformat()
        _insert_active_skill(db_conn, "s4", "skill-active-tier", tier="fresh",
                            promoted_at=old)
        updater.update()
        row = db_conn.execute("SELECT tier FROM skills WHERE skill_id = 's4'").fetchone()
        assert row[0] == "active"


class TestRefresh:
    def test_refresh_from_recent_pattern(self, updater, db_conn):
        recent = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p1", last_seen=recent)
        _insert_active_skill(db_conn, "s1", "skill-refresh", tier="aging",
                            pattern_id="p1",
                            promoted_at=(datetime.now(timezone.utc) - timedelta(days=100)).isoformat())
        stats = updater.update()
        assert stats["refreshed"] == 1
        row = db_conn.execute("SELECT tier FROM skills WHERE skill_id = 's1'").fetchone()
        assert row[0] == "fresh"


class TestAutoRetire:
    def test_retire_stale_low_score(self, updater, db_conn, test_config):
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        # Create installed skill file
        skills_dir = test_config.get("paths.claude_skills")
        skill_dir = skills_dir / "stale-skill"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("# Test")

        _insert_active_skill(db_conn, "s-retire", "stale-skill", score=0.1,
                            tier="stale", install_path=str(skill_file),
                            promoted_at=old)
        stats = updater.update()
        assert stats["auto_retired"] >= 1
        row = db_conn.execute("SELECT state FROM skills WHERE skill_id = 's-retire'").fetchone()
        assert row[0] == "retired"

    def test_pinned_not_retired(self, updater, db_conn):
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        _insert_active_skill(db_conn, "s-pinned", "pinned-skill", score=0.1,
                            tier="stale", pinned=1, promoted_at=old)
        updater.update()
        row = db_conn.execute("SELECT state FROM skills WHERE skill_id = 's-pinned'").fetchone()
        assert row[0] == "active"


class TestPinning:
    def test_user_edit_auto_pins(self, updater, db_conn, test_config):
        skills_dir = test_config.get("paths.claude_skills")
        skill_dir = skills_dir / "edited-skill"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"

        # Write original content and compute hash
        original = "# Original content"
        skill_file.write_text(original)
        original_hash = hashlib.sha256(original.encode()).hexdigest()

        _insert_active_skill(db_conn, "s-edit", "edited-skill",
                            install_path=str(skill_file),
                            content_hash=original_hash)

        # Simulate user edit
        skill_file.write_text("# User-modified content")

        stats = updater.update()
        assert stats["user_edits_detected"] == 1
        row = db_conn.execute("SELECT pinned FROM skills WHERE skill_id = 's-edit'").fetchone()
        assert row[0] == 1


class TestMaxSkills:
    def test_evict_over_limit(self, updater, db_conn, test_config):
        # Set a low limit
        test_config.set("synthesis.max_active_skills", 2)
        updater.max_active = 2

        now = datetime.now(timezone.utc).isoformat()
        for i in range(4):
            _insert_active_skill(db_conn, f"s-max-{i}", f"skill-max-{i}",
                                score=0.1 * (i + 1), promoted_at=now)

        stats = updater.update()
        assert stats["evicted"] == 2

        # The 2 lowest-scoring should be retired
        active = db_conn.execute(
            "SELECT COUNT(*) FROM skills WHERE state = 'active'"
        ).fetchone()[0]
        assert active == 2


class TestMergeDetection:
    def test_similar_skills_proposed(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p-a", tool_sequence="Read|Grep|Edit")
        _insert_pattern(db_conn, "p-b", tool_sequence="Read|Grep|Edit|Write")
        _insert_active_skill(db_conn, "s-a", "skill-a", pattern_id="p-a", promoted_at=now)
        _insert_active_skill(db_conn, "s-b", "skill-b", pattern_id="p-b", promoted_at=now)

        # Lower threshold to catch this pair
        updater.merge_threshold = 0.5

        stats = updater.update()
        assert stats["merge_proposals"] >= 1

    def test_no_duplicate_proposals(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p-c", tool_sequence="Read|Edit")
        _insert_pattern(db_conn, "p-d", tool_sequence="Read|Edit")
        _insert_active_skill(db_conn, "s-c", "skill-c", pattern_id="p-c", promoted_at=now)
        _insert_active_skill(db_conn, "s-d", "skill-d", pattern_id="p-d", promoted_at=now)
        updater.merge_threshold = 0.5

        updater.update()
        updater.update()  # Run twice

        count = db_conn.execute(
            "SELECT COUNT(*) FROM skill_merge_proposals"
        ).fetchone()[0]
        assert count == 1


class TestContextBudget:
    def test_warns_over_budget(self, updater, db_conn, test_config):
        updater.max_description_chars = 50
        skills_dir = test_config.get("paths.claude_skills")
        skill_dir = skills_dir / "big-skill"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("x" * 100)

        now = datetime.now(timezone.utc).isoformat()
        _insert_active_skill(db_conn, "s-big", "big-skill",
                            install_path=str(skill_file), promoted_at=now)

        stats = updater.update()
        assert stats["budget_warning"] is True


class TestTransitionLogging:
    def test_transitions_recorded(self, updater, db_conn):
        old = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat()
        _insert_active_skill(db_conn, "s-log", "skill-log", tier="fresh",
                            promoted_at=old)
        updater.update()
        rows = db_conn.execute(
            "SELECT * FROM skill_transitions WHERE skill_id = 's-log'"
        ).fetchall()
        assert len(rows) >= 1


class TestJaccardSimilarity:
    def test_identical(self):
        assert SkillUpdater._jaccard_similarity(["A", "B"], ["A", "B"]) == 1.0

    def test_disjoint(self):
        assert SkillUpdater._jaccard_similarity(["A"], ["B"]) == 0.0

    def test_partial(self):
        sim = SkillUpdater._jaccard_similarity(["A", "B", "C"], ["B", "C", "D"])
        assert abs(sim - 0.5) < 0.01

    def test_empty(self):
        assert SkillUpdater._jaccard_similarity([], []) == 0.0


class TestRetireSkill:
    def test_retire_by_name(self, updater, db_conn, test_config):
        skills_dir = test_config.get("paths.claude_skills")
        skill_dir = skills_dir / "to-retire"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("# Retire me")

        now = datetime.now(timezone.utc).isoformat()
        _insert_active_skill(db_conn, "s-ret", "to-retire",
                            install_path=str(skill_file), promoted_at=now)

        updater.retire_skill("to-retire")

        row = db_conn.execute("SELECT state FROM skills WHERE skill_id = 's-ret'").fetchone()
        assert row[0] == "retired"

        # Archived file should exist
        archive = test_config.get("paths.archive") / "to-retire" / "SKILL.md"
        assert archive.exists()

    def test_retire_nonexistent_raises(self, updater, db_conn):
        with pytest.raises(ValueError, match="not found"):
            updater.retire_skill("nonexistent")

    def test_retire_already_retired_raises(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        db_conn.execute(
            """
            INSERT INTO skills (skill_id, skill_name, state, tier, score, created_at)
            VALUES ('s-already', 'already-retired', 'retired', 'stale', 0.1, ?)
            """,
            (now,),
        )
        db_conn.commit()
        with pytest.raises(ValueError, match="already retired"):
            updater.retire_skill("already-retired")

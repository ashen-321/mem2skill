"""Tests for the SkillUpdater lifecycle engine."""

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from mem2skills.core.updater import SkillUpdater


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


def _insert_pattern(conn, pattern_id, tool_sequence="Read|Agent|Edit",
                    last_seen=None, pattern_type="tool_sequence",
                    metadata=None):
    """Helper to insert a pattern."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO patterns (pattern_id, pattern_type, description, tool_sequence,
                             frequency, score, first_seen, last_seen, created_at, metadata)
        VALUES (?, ?, 'test pattern', ?, 5, 0.6, ?, ?, ?, ?)
        """,
        (pattern_id, pattern_type, tool_sequence, now, last_seen or now, now, metadata),
    )
    conn.commit()


class TestDecayTiers:
    def test_fresh_within_threshold(self, updater, db_conn):
        now = datetime.now(timezone.utc)
        _insert_active_skill(db_conn, "s1", "skill-fresh", tier="fresh",
                            promoted_at=now.isoformat())
        updater.update()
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


class TestRetireLowValue:
    def test_trivial_command_skill_retired(self, updater, db_conn, test_config):
        """Skills minted from trivial command patterns (ls-cmd era) are
        archived and retired with an audit transition."""
        skills_dir = test_config.get("paths.claude_skills")
        skill_dir = skills_dir / "ls-cmd"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("# ls-cmd")

        _insert_pattern(db_conn, "p-ls", tool_sequence="ls",
                        pattern_type="command_pattern",
                        metadata='{"command": "ls"}')
        _insert_active_skill(db_conn, "s-ls", "ls-cmd", pattern_id="p-ls",
                             score=0.82, install_path=str(skill_file))

        stats = updater.update()
        assert stats["low_value_retired"] == 1

        row = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-ls'"
        ).fetchone()
        assert row[0] == "retired"
        assert not skill_file.exists()  # archived away
        reasons = [r[0] for r in db_conn.execute(
            "SELECT reason FROM skill_transitions WHERE skill_id = 's-ls'"
        ).fetchall()]
        assert any("triviality gate" in r for r in reasons)

    def test_pinned_trivial_skill_untouched(self, updater, db_conn):
        _insert_pattern(db_conn, "p-pin-ls", tool_sequence="ls",
                        pattern_type="command_pattern",
                        metadata='{"command": "ls"}')
        _insert_active_skill(db_conn, "s-pin-ls", "ls-cmd-pinned",
                             pattern_id="p-pin-ls", pinned=1)

        stats = updater.update()
        assert stats["low_value_retired"] == 0
        row = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-pin-ls'"
        ).fetchone()
        assert row[0] == "active"

    def test_orphaned_trivial_skill_retired_via_description(self, updater, db_conn):
        """Skills whose pattern row no longer exists are judged from their
        synthesized description — an all-basic tool sequence is still retired."""
        _insert_active_skill(db_conn, "s-orph", "write-edit-edit")
        db_conn.execute(
            "UPDATE skills SET description = 'Tool sequence: Write → Edit → Edit' "
            "WHERE skill_id = 's-orph'"
        )
        db_conn.commit()

        stats = updater.update()
        assert stats["low_value_retired"] == 1
        row = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-orph'"
        ).fetchone()
        assert row[0] == "retired"

    def test_orphaned_distinctive_skill_untouched(self, updater, db_conn):
        _insert_active_skill(db_conn, "s-orph-hi", "agent-workflow")
        db_conn.execute(
            "UPDATE skills SET description = 'Tool sequence: Read → Agent → Edit' "
            "WHERE skill_id = 's-orph-hi'"
        )
        db_conn.commit()

        stats = updater.update()
        assert stats["low_value_retired"] == 0
        row = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-orph-hi'"
        ).fetchone()
        assert row[0] == "active"

    def test_high_value_skill_untouched(self, updater, db_conn):
        _insert_pattern(db_conn, "p-pyt", tool_sequence="pytest",
                        pattern_type="command_pattern",
                        metadata='{"command": "pytest"}')
        _insert_active_skill(db_conn, "s-pyt", "pytest-cmd", pattern_id="p-pyt")

        stats = updater.update()
        assert stats["low_value_retired"] == 0
        row = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-pyt'"
        ).fetchone()
        assert row[0] == "active"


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


class TestEvidenceProtection:
    """The switch-off invariant: learning must not change any lifecycle decision.

    Evidence is protection only — with the switch on it can spare a stale skill
    that age alone would have retired, and it must never displace an eviction.
    """

    @staticmethod
    def _stale_with_evidence(db_conn, test_config, skill_id, name,
                             successes=10, failures=0):
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        skill_dir = test_config.get("paths.claude_skills") / name
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("# Test")
        _insert_active_skill(db_conn, skill_id, name, score=0.1, tier="stale",
                            install_path=str(skill_file), promoted_at=old)
        db_conn.execute(
            "UPDATE skills SET success_count = ?, fail_count = ?, use_count = ? "
            "WHERE skill_id = ?",
            (successes, failures, successes + failures, skill_id),
        )
        db_conn.commit()

    @staticmethod
    def _updater(test_config):
        return SkillUpdater(
            db_path=test_config.get("paths.database"),
            skills_dir=test_config.get("paths.claude_skills"),
            archive_dir=test_config.get("paths.archive"),
            config=test_config,
        )

    def test_switch_off_retires_despite_evidence(self, db_conn, test_config):
        assert test_config.get("learning.enabled") is False
        self._stale_with_evidence(db_conn, test_config, "s-ev-off", "evidenced-skill")

        stats = self._updater(test_config).update()

        assert stats["auto_retired"] == 1
        state = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-ev-off'"
        ).fetchone()[0]
        assert state == "retired"

    def test_switch_on_protects_high_evidence_skill(self, db_conn, test_config):
        test_config.set("learning.enabled", True)
        self._stale_with_evidence(db_conn, test_config, "s-ev-on", "evidenced-skill")

        stats = self._updater(test_config).update()

        assert stats["auto_retired"] == 0
        state = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-ev-on'"
        ).fetchone()[0]
        assert state == "active"

    def test_switch_on_still_retires_without_evidence(self, db_conn, test_config):
        test_config.set("learning.enabled", True)
        self._stale_with_evidence(db_conn, test_config, "s-ev-none", "unevidenced-skill",
                                  successes=0, failures=0)

        stats = self._updater(test_config).update()

        assert stats["auto_retired"] == 1
        state = db_conn.execute(
            "SELECT state FROM skills WHERE skill_id = 's-ev-none'"
        ).fetchone()[0]
        assert state == "retired"

    def test_switch_on_still_retires_on_weak_evidence(self, db_conn, test_config):
        test_config.set("learning.enabled", True)
        # 1 success / 3 failures: Wilson LB ~0.06, well under the 0.5 bar.
        self._stale_with_evidence(db_conn, test_config, "s-ev-weak", "weak-skill",
                                  successes=1, failures=3)

        assert self._updater(test_config).update()["auto_retired"] == 1

    def test_eviction_order_unchanged_by_evidence(self, db_conn, test_config):
        """Evidence must not reorder ``_enforce_max_skills``.

        Retirement there moves installed files irreversibly, so the loop is not
        allowed to swap which skill goes — only the frozen score decides.
        """
        test_config.set("learning.enabled", True)
        test_config.set("synthesis.max_active_skills", 2)

        now = datetime.now(timezone.utc).isoformat()
        for i in range(4):
            _insert_active_skill(db_conn, f"s-ev-max-{i}", f"skill-ev-max-{i}",
                                score=0.1 * (i + 1), promoted_at=now)
        # Pile evidence onto the two lowest scorers: they must still be evicted.
        db_conn.execute(
            "UPDATE skills SET success_count = 20, fail_count = 0, use_count = 20 "
            "WHERE skill_id IN ('s-ev-max-0', 's-ev-max-1')"
        )
        db_conn.commit()

        stats = self._updater(test_config).update()

        assert stats["evicted"] == 2
        survivors = {
            r[0] for r in db_conn.execute(
                "SELECT skill_id FROM skills WHERE state = 'active'"
            ).fetchall()
        }
        assert survivors == {"s-ev-max-2", "s-ev-max-3"}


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
        _insert_pattern(db_conn, "p-a", tool_sequence="Read|Agent|Edit")
        _insert_pattern(db_conn, "p-b", tool_sequence="Read|Agent|Edit|Write")
        _insert_active_skill(db_conn, "s-a", "skill-a", pattern_id="p-a", promoted_at=now)
        _insert_active_skill(db_conn, "s-b", "skill-b", pattern_id="p-b", promoted_at=now)

        # Lower threshold to catch this pair
        updater.merge_threshold = 0.5

        stats = updater.update()
        assert stats["merge_proposals"] >= 1

    def test_staged_skills_are_considered(self, updater, db_conn):
        """Near-duplicates in staging must be proposed too: the max_active cap
        keeps most skills staged, so an active-only scan finds nothing."""
        _insert_pattern(db_conn, "p-s1", tool_sequence="Agent|Edit")
        _insert_pattern(db_conn, "p-s2", tool_sequence="Agent|Edit")
        db_conn.execute(
            "INSERT INTO skills (skill_id, skill_name, pattern_id, state, tier, "
            "score, pinned, created_at) VALUES "
            "('s-st1', 'staged-1', 'p-s1', 'staged', 'fresh', 0.5, 0, '2025-01-01'),"
            "('s-st2', 'staged-2', 'p-s2', 'staged', 'fresh', 0.5, 0, '2025-01-01')"
        )
        db_conn.commit()
        updater.auto_merge = False

        stats = updater.update()
        assert stats["merge_proposals"] == 1

    def test_no_duplicate_proposals(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p-c", tool_sequence="Agent|Edit")
        _insert_pattern(db_conn, "p-d", tool_sequence="Agent|Edit")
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


class TestClusterProposals:
    def test_two_skills_single_cluster(self):
        proposals = [
            {"skill_a_id": "s1", "skill_b_id": "s2", "similarity": 0.9},
        ]
        clusters = SkillUpdater._cluster_proposals(proposals)
        assert len(clusters) == 1
        assert clusters[0] == {"s1", "s2"}

    def test_chain_forms_single_cluster(self):
        proposals = [
            {"skill_a_id": "s1", "skill_b_id": "s2", "similarity": 0.9},
            {"skill_a_id": "s2", "skill_b_id": "s3", "similarity": 0.85},
            {"skill_a_id": "s3", "skill_b_id": "s4", "similarity": 0.8},
        ]
        clusters = SkillUpdater._cluster_proposals(proposals)
        assert len(clusters) == 1
        assert clusters[0] == {"s1", "s2", "s3", "s4"}

    def test_disjoint_clusters(self):
        proposals = [
            {"skill_a_id": "s1", "skill_b_id": "s2", "similarity": 0.9},
            {"skill_a_id": "s3", "skill_b_id": "s4", "similarity": 0.9},
        ]
        clusters = SkillUpdater._cluster_proposals(proposals)
        assert len(clusters) == 2
        ids = list(clusters)
        assert {"s1", "s2"} in ids
        assert {"s3", "s4"} in ids

    def test_empty_proposals(self):
        clusters = SkillUpdater._cluster_proposals([])
        assert clusters == []


class TestGenerateMergedName:
    def test_distinctive_tools(self):
        name = SkillUpdater._generate_merged_name(
            {"Agent", "WebFetch", "Read", "Edit"},
            {"skill_name": "some-workflow"},
        )
        assert "agent" in name
        assert "webfetch" in name
        assert name.endswith("-workflow")

    def test_basic_tools_only(self):
        name = SkillUpdater._generate_merged_name(
            {"Read", "Grep", "Edit", "Bash"},
            {"skill_name": "read-grep-edit"},
        )
        # Should use capability abstraction
        assert "discovery" in name or "editing" in name or "execution" in name

    def test_error_recovery_suffix(self):
        # With fewer tools so name stays under 30 chars
        name = SkillUpdater._generate_merged_name(
            {"Read", "Edit"},
            {"skill_name": "bash-error-recovery"},
        )
        assert name.endswith("-recovery")

    def test_truncation(self):
        name = SkillUpdater._generate_merged_name(
            {"Agent", "WebFetch", "NotebookEdit", "Read", "Edit"},
            {"skill_name": "big-workflow"},
        )
        assert len(name) <= 30

    def test_empty_tools(self):
        name = SkillUpdater._generate_merged_name(set(), {"skill_name": "x"})
        assert name == "merged-skill"


class TestExecuteMerges:
    def test_merges_two_skills(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p-m1", tool_sequence="Read|Agent|Edit")
        _insert_pattern(db_conn, "p-m2", tool_sequence="Read|Agent|Edit|Write")
        _insert_active_skill(db_conn, "s-m1", "skill-merge-a", pattern_id="p-m1",
                            score=0.6, promoted_at=now)
        _insert_active_skill(db_conn, "s-m2", "skill-merge-b", pattern_id="p-m2",
                            score=0.4, promoted_at=now)
        # Insert a pending merge proposal
        db_conn.execute(
            "INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity) VALUES (?, ?, ?)",
            ("s-m1", "s-m2", 0.9),
        )
        db_conn.commit()

        updater.auto_merge = True
        stats = updater.update()
        assert stats["merged"] >= 1

        # Lower-scoring skill should be retired
        row = db_conn.execute("SELECT state FROM skills WHERE skill_id = 's-m2'").fetchone()
        assert row[0] == "retired"

        # Survivor should still be active with updated name
        row = db_conn.execute("SELECT state, skill_name FROM skills WHERE skill_id = 's-m1'").fetchone()
        assert row[0] == "active"

        # Proposal should be resolved
        prop = db_conn.execute(
            "SELECT status FROM skill_merge_proposals WHERE skill_a_id = 's-m1'"
        ).fetchone()
        assert prop[0] == "merged"

    def test_pinned_skill_survives(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p-pin1", tool_sequence="Agent|Edit")
        _insert_pattern(db_conn, "p-pin2", tool_sequence="Agent|Edit")
        # Higher score but not pinned
        _insert_active_skill(db_conn, "s-pin1", "skill-high", pattern_id="p-pin1",
                            score=0.9, promoted_at=now)
        # Lower score but pinned
        _insert_active_skill(db_conn, "s-pin2", "skill-pinned", pattern_id="p-pin2",
                            score=0.3, pinned=1, promoted_at=now)
        db_conn.execute(
            "INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity) VALUES (?, ?, ?)",
            ("s-pin1", "s-pin2", 1.0),
        )
        db_conn.commit()

        updater.auto_merge = True
        stats = updater.update()
        assert stats["merged"] >= 1

        # Pinned skill should survive (pinned takes priority in sort)
        row = db_conn.execute("SELECT state FROM skills WHERE skill_id = 's-pin2'").fetchone()
        assert row[0] == "active"
        row = db_conn.execute("SELECT state FROM skills WHERE skill_id = 's-pin1'").fetchone()
        assert row[0] == "retired"

    def test_no_merge_when_disabled(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p-no1", tool_sequence="Agent|Edit")
        _insert_pattern(db_conn, "p-no2", tool_sequence="Agent|Edit")
        _insert_active_skill(db_conn, "s-no1", "skill-no1", pattern_id="p-no1",
                            score=0.5, promoted_at=now)
        _insert_active_skill(db_conn, "s-no2", "skill-no2", pattern_id="p-no2",
                            score=0.5, promoted_at=now)
        db_conn.execute(
            "INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity) VALUES (?, ?, ?)",
            ("s-no1", "s-no2", 1.0),
        )
        db_conn.commit()

        updater.auto_merge = False
        stats = updater.update()
        assert stats["merged"] == 0

        # Both should still be active
        for sid in ("s-no1", "s-no2"):
            row = db_conn.execute("SELECT state FROM skills WHERE skill_id = ?", (sid,)).fetchone()
            assert row[0] == "active"

    def test_cluster_merge_three_skills(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        for i in range(3):
            _insert_pattern(db_conn, f"p-c{i}", tool_sequence="Read|Agent|Bash")
            _insert_active_skill(db_conn, f"s-c{i}", f"skill-cluster-{i}",
                                pattern_id=f"p-c{i}", score=0.3 + 0.2 * i,
                                promoted_at=now)
        # Chain proposals: s-c0 <-> s-c1 <-> s-c2
        db_conn.execute(
            "INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity) VALUES (?, ?, ?)",
            ("s-c0", "s-c1", 0.95),
        )
        db_conn.execute(
            "INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity) VALUES (?, ?, ?)",
            ("s-c1", "s-c2", 0.90),
        )
        db_conn.commit()

        updater.auto_merge = True
        stats = updater.update()
        assert stats["merged"] == 2  # 2 skills retired

        # Highest scorer (s-c2, score=0.7) should survive
        row = db_conn.execute("SELECT state FROM skills WHERE skill_id = 's-c2'").fetchone()
        assert row[0] == "active"
        for sid in ("s-c0", "s-c1"):
            row = db_conn.execute("SELECT state FROM skills WHERE skill_id = ?", (sid,)).fetchone()
            assert row[0] == "retired"

    def test_transition_logged_for_merge(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "p-tl1", tool_sequence="Agent|Edit")
        _insert_pattern(db_conn, "p-tl2", tool_sequence="Agent|Edit")
        _insert_active_skill(db_conn, "s-tl1", "skill-tl1", pattern_id="p-tl1",
                            score=0.7, promoted_at=now)
        _insert_active_skill(db_conn, "s-tl2", "skill-tl2", pattern_id="p-tl2",
                            score=0.3, promoted_at=now)
        db_conn.execute(
            "INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity) VALUES (?, ?, ?)",
            ("s-tl1", "s-tl2", 1.0),
        )
        db_conn.commit()

        updater.auto_merge = True
        updater.update()

        # Check transition for retired skill
        rows = db_conn.execute(
            "SELECT reason FROM skill_transitions WHERE skill_id = 's-tl2' AND to_state = 'retired'"
        ).fetchall()
        assert any("merged into" in r[0] for r in rows)

        # Check transition for survivor
        rows = db_conn.execute(
            "SELECT reason FROM skill_transitions WHERE skill_id = 's-tl1'"
        ).fetchall()
        assert any("merge survivor" in r[0] for r in rows)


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


class TestValidTo:
    """Every retirement path must stamp valid_to so `as_of` recall stays honest."""

    @pytest.mark.unit
    def test_manual_retire_sets_valid_to(self, updater, db_conn):
        _insert_active_skill(db_conn, "v-manual", "manual-retire")
        updater.retire_skill("manual-retire")
        state, retired_at, valid_to = db_conn.execute(
            "SELECT state, retired_at, valid_to FROM skills WHERE skill_id = 'v-manual'"
        ).fetchone()
        assert state == "retired"
        assert valid_to is not None and valid_to == retired_at

    @pytest.mark.unit
    def test_low_value_retire_sets_valid_to(self, updater, db_conn):
        _insert_pattern(db_conn, "v-p-ls", tool_sequence="ls",
                        pattern_type="command_pattern", metadata='{"command": "ls"}')
        _insert_active_skill(db_conn, "v-low", "ls-cmd-low", pattern_id="v-p-ls")
        stats = updater.update()
        assert stats["low_value_retired"] == 1
        retired_at, valid_to = db_conn.execute(
            "SELECT retired_at, valid_to FROM skills WHERE skill_id = 'v-low'"
        ).fetchone()
        assert valid_to is not None and valid_to == retired_at

    @pytest.mark.unit
    def test_auto_retire_sets_valid_to(self, updater, db_conn):
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        _insert_active_skill(db_conn, "v-auto", "stale-auto", score=0.1,
                             tier="stale", promoted_at=old)
        stats = updater.update()
        assert stats["auto_retired"] >= 1
        retired_at, valid_to = db_conn.execute(
            "SELECT retired_at, valid_to FROM skills WHERE skill_id = 'v-auto'"
        ).fetchone()
        assert valid_to is not None and valid_to == retired_at

    @pytest.mark.unit
    def test_eviction_sets_valid_to(self, updater, db_conn):
        updater.max_active = 1
        now = datetime.now(timezone.utc).isoformat()
        _insert_active_skill(db_conn, "v-keep", "evict-keep", score=0.9, promoted_at=now)
        _insert_active_skill(db_conn, "v-evict", "evict-drop", score=0.1, promoted_at=now)
        stats = updater.update()
        assert stats["evicted"] == 1
        retired_at, valid_to = db_conn.execute(
            "SELECT retired_at, valid_to FROM skills WHERE skill_id = 'v-evict'"
        ).fetchone()
        assert valid_to is not None and valid_to == retired_at

    @pytest.mark.unit
    def test_merge_retirement_sets_valid_to(self, updater, db_conn):
        now = datetime.now(timezone.utc).isoformat()
        _insert_pattern(db_conn, "v-pm1", tool_sequence="Read|Agent|Edit")
        _insert_pattern(db_conn, "v-pm2", tool_sequence="Read|Agent|Edit|Write")
        _insert_active_skill(db_conn, "v-m1", "merge-keep", pattern_id="v-pm1",
                             score=0.6, promoted_at=now)
        _insert_active_skill(db_conn, "v-m2", "merge-drop", pattern_id="v-pm2",
                             score=0.4, promoted_at=now)
        db_conn.execute(
            "INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity)"
            " VALUES ('v-m1', 'v-m2', 0.9)"
        )
        db_conn.commit()

        updater.auto_merge = True
        stats = updater.update()
        assert stats["merged"] >= 1
        retired_at, valid_to = db_conn.execute(
            "SELECT retired_at, valid_to FROM skills WHERE skill_id = 'v-m2'"
        ).fetchone()
        assert valid_to is not None and valid_to == retired_at
        # Survivor keeps an open validity interval
        assert db_conn.execute(
            "SELECT valid_to FROM skills WHERE skill_id = 'v-m1'"
        ).fetchone()[0] is None

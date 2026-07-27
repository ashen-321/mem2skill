"""Tests for db.queries module."""

import pytest

from mem2skills.core.evidence import has_evidence_columns
from mem2skills.db.queries import (
    get_sessions_summary,
    get_top_tools,
    recall_skills,
    recall_trial_candidates,
    search_tool_uses,
)


def _insert_session(conn, session_id="s1", project="proj"):
    conn.execute(
        "INSERT INTO sessions (session_id, project_name, file_path, start_time) VALUES (?,?,?,?)",
        (session_id, project, f"/tmp/{session_id}.jsonl", "2025-01-01T00:00:00"),
    )
    conn.commit()


def _insert_tool_use(conn, tool_use_id, session_id, tool_name, input_params="", output="", success=1):
    # Need a message row first
    conn.execute(
        "INSERT OR IGNORE INTO messages (message_id, session_id, role) VALUES (?,?,?)",
        (1, session_id, "assistant"),
    )
    conn.execute(
        "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, success) "
        "VALUES (?,?,?,?,?,?,?)",
        (tool_use_id, session_id, 1, tool_name, input_params, output, success),
    )
    conn.commit()


@pytest.mark.unit
class TestSearchToolUses:
    def test_basic_search(self, db_conn):
        _insert_session(db_conn)
        _insert_tool_use(db_conn, "t1", "s1", "Read", '{"file_path": "/tmp/foo.py"}', "contents")
        results = search_tool_uses(db_conn, "Read")
        assert len(results) == 1
        assert results[0]["tool_name"] == "Read"

    def test_search_with_project_filter(self, db_conn):
        _insert_session(db_conn, "s1", "proj-a")
        _insert_session(db_conn, "s2", "proj-b")
        _insert_tool_use(db_conn, "t1", "s1", "Read", "file", "out")
        _insert_tool_use(db_conn, "t2", "s2", "Read", "file", "out")
        results = search_tool_uses(db_conn, "Read", project="proj-a")
        assert len(results) == 1
        assert results[0]["project_name"] == "proj-a"

    def test_empty_results(self, db_conn):
        _insert_session(db_conn)
        results = search_tool_uses(db_conn, "nonexistent_xyz")
        assert results == []


def _insert_skill(
    conn,
    skill_id,
    skill_name,
    description="",
    state="active",
    source_projects='[]',
    valid_from=None,
    valid_to=None,
):
    conn.execute(
        "INSERT INTO skills (skill_id, skill_name, display_name, description, state, "
        "source_projects, valid_from, valid_to) VALUES (?,?,?,?,?,?,?,?)",
        (skill_id, skill_name, skill_name, description, state, source_projects,
         valid_from, valid_to),
    )
    conn.commit()


@pytest.mark.unit
class TestRecallSkills:
    def test_returns_hits(self, db_conn):
        _insert_skill(db_conn, "sk1", "pytest-runner", "run pytest with coverage")
        _insert_skill(db_conn, "sk2", "docker-build", "build docker images")
        results = recall_skills(db_conn, "how do I run pytest here?")
        assert [r["skill_id"] for r in results] == ["sk1"]
        assert results[0]["skill_name"] == "pytest-runner"

    def test_respects_k(self, db_conn):
        for i in range(5):
            _insert_skill(db_conn, f"sk{i}", f"pytest-runner-{i}", "run pytest tests")
        assert len(recall_skills(db_conn, "pytest", k=2)) == 2

    def test_respects_state_filter(self, db_conn):
        _insert_skill(db_conn, "sk1", "pytest-active", "run pytest", state="active")
        _insert_skill(db_conn, "sk2", "pytest-staged", "run pytest", state="staged")
        results = recall_skills(db_conn, "pytest")
        assert [r["skill_id"] for r in results] == ["sk1"]
        staged = recall_skills(db_conn, "pytest", state="staged")
        assert [r["skill_id"] for r in staged] == ["sk2"]

    def test_project_filter(self, db_conn):
        _insert_skill(db_conn, "sk1", "pytest-a", "run pytest", source_projects='["proj-a"]')
        _insert_skill(db_conn, "sk2", "pytest-b", "run pytest", source_projects='["proj-b"]')
        results = recall_skills(db_conn, "pytest", project="proj-a")
        assert [r["skill_id"] for r in results] == ["sk1"]

    def test_empty_query_returns_empty(self, db_conn):
        _insert_skill(db_conn, "sk1", "pytest-runner", "run pytest")
        assert recall_skills(db_conn, "") == []
        assert recall_skills(db_conn, "   ") == []

    def test_punctuation_only_query_returns_empty(self, db_conn):
        _insert_skill(db_conn, "sk1", "pytest-runner", "run pytest")
        assert recall_skills(db_conn, '?? -- "" ** :') == []

    def test_fts_hostile_query_is_sanitized(self, db_conn):
        _insert_skill(db_conn, "sk1", "foo-runner", "handles foo and bar")
        # Unsanitized this raises sqlite3.OperationalError inside FTS5 MATCH.
        results = recall_skills(db_conn, 'foo" OR bar NEAR/')
        assert [r["skill_id"] for r in results] == ["sk1"]

    def test_as_of_excludes_expired_skill(self, db_conn):
        _insert_skill(
            db_conn, "sk1", "pytest-old", "run pytest",
            valid_from="2025-01-01", valid_to="2025-06-01",
        )
        _insert_skill(
            db_conn, "sk2", "pytest-new", "run pytest",
            valid_from="2025-05-01",
        )
        results = recall_skills(db_conn, "pytest", as_of="2025-07-01")
        assert [r["skill_id"] for r in results] == ["sk2"]
        earlier = recall_skills(db_conn, "pytest", as_of="2025-02-01")
        assert [r["skill_id"] for r in earlier] == ["sk1"]


def _set_last_used(conn, skill_id, stamp):
    conn.execute("UPDATE skills SET last_used = ? WHERE skill_id = ?", (stamp, skill_id))
    conn.commit()


@pytest.mark.unit
class TestRecallRecency:
    """The one W5 scoring term that ships: recall.lambda_recency (default 0.0)."""

    def _two_skills(self, conn):
        # sk-old matches the query more often, so BM25 alone ranks it first.
        _insert_skill(conn, "sk-old", "pytest-coverage",
                      "run pytest with coverage over pytest suites")
        _insert_skill(conn, "sk-new", "pytest-runner", "run pytest")
        _set_last_used(conn, "sk-old", "2020-01-01T00:00:00Z")
        _set_last_used(conn, "sk-new", "2099-01-01T00:00:00Z")

    def test_default_is_bm25_only(self, db_conn):
        self._two_skills(db_conn)
        rows = recall_skills(db_conn, "pytest coverage")
        assert [r["skill_id"] for r in rows] == ["sk-old", "sk-new"]
        assert rows == recall_skills(db_conn, "pytest coverage", lambda_recency=0.0)
        # The off path must not leak the recency column into the row dicts.
        assert "recency_ref" not in rows[0]

    def test_positive_weight_promotes_the_fresher_skill(self, db_conn):
        self._two_skills(db_conn)
        rows = recall_skills(db_conn, "pytest coverage", lambda_recency=1.0)
        assert [r["skill_id"] for r in rows] == ["sk-new", "sk-old"]
        assert "recency_ref" not in rows[0]

    def test_weight_too_small_to_overcome_bm25_keeps_order(self, db_conn):
        self._two_skills(db_conn)
        # 1/(1+0) - 1/(1+1) = 0.5, so a 0.3 weight cannot flip adjacent rows.
        rows = recall_skills(db_conn, "pytest coverage", lambda_recency=0.3)
        assert [r["skill_id"] for r in rows] == ["sk-old", "sk-new"]

    def test_equal_ages_tie_break_on_bm25_position(self, db_conn):
        self._two_skills(db_conn)
        _set_last_used(db_conn, "sk-new", "2020-01-01T00:00:00Z")
        rows = recall_skills(db_conn, "pytest coverage", lambda_recency=1.0)
        assert [r["skill_id"] for r in rows] == ["sk-old", "sk-new"]

    def test_zero_half_life_disables_the_term(self, db_conn):
        self._two_skills(db_conn)
        rows = recall_skills(db_conn, "pytest coverage", lambda_recency=1.0, half_life_days=0.0)
        assert [r["skill_id"] for r in rows] == ["sk-old", "sk-new"]

    def test_as_of_is_the_reference_instant(self, db_conn):
        self._two_skills(db_conn)
        # Evaluated in 2019 both skills are undated-old, so BM25 order stands.
        rows = recall_skills(db_conn, "pytest coverage", lambda_recency=1.0,
                             as_of="2019-01-01T00:00:00")
        assert [r["skill_id"] for r in rows] == ["sk-old", "sk-new"]

    def test_k_truncates_after_reranking(self, db_conn):
        self._two_skills(db_conn)
        rows = recall_skills(db_conn, "pytest coverage", k=1, lambda_recency=1.0)
        assert [r["skill_id"] for r in rows] == ["sk-new"]

    def test_off_path_works_without_the_last_used_column(self, db_conn):
        """A pre-v6 database has no skills.last_used; the default must still recall."""
        self._two_skills(db_conn)
        db_conn.execute("ALTER TABLE skills DROP COLUMN last_used")
        db_conn.commit()
        assert [r["skill_id"] for r in recall_skills(db_conn, "pytest coverage")] == [
            "sk-old", "sk-new",
        ]


def _insert_trial_pattern(conn, pattern_id, tool_sequence="Bash|WebFetch|Edit",
                          pattern_type="tool_sequence"):
    conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_type, description, tool_sequence, "
        "frequency, score, first_seen, last_seen) "
        "VALUES (?,?,'p',?,3,0.5,'2026-01-01T00:00:00','2026-01-01T00:00:00')",
        (pattern_id, pattern_type, tool_sequence),
    )
    conn.commit()


def _attach_pattern(conn, skill_id, pattern_id):
    conn.execute("UPDATE skills SET pattern_id = ? WHERE skill_id = ?",
                 (pattern_id, skill_id))
    conn.commit()


@pytest.mark.unit
class TestRecallTrialCandidates:
    """Trials are the only way a staged skill can earn the evidence it needs."""

    def test_ranks_staged_candidates(self, db_conn):
        _insert_trial_pattern(db_conn, "p1")
        _insert_skill(db_conn, "sk1", "pytest-staged", "run pytest", state="staged")
        _attach_pattern(db_conn, "sk1", "p1")
        results = recall_trial_candidates(db_conn, "run pytest", k=1)
        assert [r["skill_id"] for r in results] == ["sk1"]
        assert results[0]["state"] == "staged"

    def test_active_skills_are_not_trials(self, db_conn):
        _insert_trial_pattern(db_conn, "p1")
        _insert_skill(db_conn, "sk1", "pytest-active", "run pytest", state="active")
        _attach_pattern(db_conn, "sk1", "p1")
        assert recall_trial_candidates(db_conn, "run pytest", k=1) == []

    def test_k_zero_returns_empty(self, db_conn):
        _insert_trial_pattern(db_conn, "p1")
        _insert_skill(db_conn, "sk1", "pytest-staged", "run pytest", state="staged")
        _attach_pattern(db_conn, "sk1", "p1")
        assert recall_trial_candidates(db_conn, "run pytest", k=0) == []

    def test_low_value_pattern_never_gets_a_trial(self, db_conn):
        _insert_trial_pattern(db_conn, "p-trivial", tool_sequence="Bash")
        _insert_skill(db_conn, "sk1", "pytest-trivial", "run pytest", state="staged")
        _attach_pattern(db_conn, "sk1", "p-trivial")
        assert recall_trial_candidates(db_conn, "run pytest", k=1) == []

    def test_patternless_skill_is_skipped(self, db_conn):
        _insert_skill(db_conn, "sk1", "pytest-orphan", "run pytest", state="staged")
        assert recall_trial_candidates(db_conn, "run pytest", k=1) == []

    def test_candidate_rotates_out_after_its_chances(self, db_conn):
        _insert_trial_pattern(db_conn, "p1")
        _insert_skill(db_conn, "sk1", "pytest-staged", "run pytest", state="staged")
        _attach_pattern(db_conn, "sk1", "p1")
        for i in range(3):
            db_conn.execute(
                "INSERT INTO recall_impressions (skill_id, session_key, recalled_at) "
                "VALUES ('sk1', ?, ?)",
                (f"sess-{i}", f"2026-01-0{i + 1}T00:00:00+00:00"),
            )
        db_conn.commit()
        assert recall_trial_candidates(db_conn, "run pytest", k=1, max_impressions=3) == []
        assert len(recall_trial_candidates(db_conn, "run pytest", k=1, max_impressions=4)) == 1

    def test_retired_candidate_is_skipped(self, db_conn):
        _insert_trial_pattern(db_conn, "p1")
        _insert_skill(db_conn, "sk1", "pytest-staged", "run pytest", state="staged")
        _attach_pattern(db_conn, "sk1", "p1")
        db_conn.execute(
            "UPDATE skills SET retired_at = '2026-01-01T00:00:00' WHERE skill_id = 'sk1'"
        )
        db_conn.commit()
        assert recall_trial_candidates(db_conn, "run pytest", k=1) == []

    def test_degrades_on_a_database_without_impression_bookkeeping(self, db_conn):
        """A pre-v6 database has no trials; recall over it must keep working."""
        _insert_trial_pattern(db_conn, "p1")
        _insert_skill(db_conn, "sk1", "pytest-staged", "run pytest", state="staged")
        _attach_pattern(db_conn, "sk1", "p1")
        db_conn.execute("DROP TABLE recall_impressions")
        db_conn.commit()

        assert recall_trial_candidates(db_conn, "run pytest", k=1) == []
        # The exploit path is untouched.
        _insert_skill(db_conn, "sk2", "pytest-active", "run pytest", state="active")
        assert [r["skill_id"] for r in recall_skills(db_conn, "run pytest")] == ["sk2"]

    def test_evidence_readers_degrade_without_the_columns(self, db_conn):
        assert has_evidence_columns(db_conn) is True
        db_conn.execute("CREATE TABLE bare (skill_id TEXT)")
        db_conn.execute("DROP TABLE skills")
        db_conn.execute("CREATE TABLE skills (skill_id TEXT, state TEXT)")
        db_conn.commit()
        assert has_evidence_columns(db_conn) is False


@pytest.mark.unit
class TestGetSessionsSummary:
    def test_returns_recent_sessions(self, db_conn):
        _insert_session(db_conn, "s1", "proj")
        _insert_session(db_conn, "s2", "proj")
        results = get_sessions_summary(db_conn, limit=10)
        assert len(results) == 2

    def test_project_filter(self, db_conn):
        _insert_session(db_conn, "s1", "proj-a")
        _insert_session(db_conn, "s2", "proj-b")
        results = get_sessions_summary(db_conn, project="proj-a")
        assert len(results) == 1

    def test_limit(self, db_conn):
        for i in range(5):
            _insert_session(db_conn, f"s{i}", "proj")
        results = get_sessions_summary(db_conn, limit=3)
        assert len(results) == 3


@pytest.mark.unit
class TestGetTopTools:
    def test_counts_tools(self, db_conn):
        _insert_session(db_conn)
        _insert_tool_use(db_conn, "t1", "s1", "Read", "p1", "o1")
        _insert_tool_use(db_conn, "t2", "s1", "Read", "p2", "o2")
        _insert_tool_use(db_conn, "t3", "s1", "Edit", "p3", "o3")
        results = get_top_tools(db_conn, limit=10)
        assert results[0]["tool_name"] == "Read"
        assert results[0]["count"] == 2
        assert results[1]["tool_name"] == "Edit"
        assert results[1]["count"] == 1

    def test_tracks_success_rate(self, db_conn):
        _insert_session(db_conn)
        _insert_tool_use(db_conn, "t1", "s1", "Bash", "cmd", "ok", success=1)
        _insert_tool_use(db_conn, "t2", "s1", "Bash", "cmd", "err", success=0)
        results = get_top_tools(db_conn)
        assert results[0]["count"] == 2
        assert results[0]["successes"] == 1

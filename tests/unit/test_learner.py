"""Tests for the continual-learning loop: spool → attribution → evidence.

The properties asserted here are the ones the loop's honesty rests on: a skill is
only credited when its tool sequence really recurred, skills that cannot be
measured are never punished, holdout impressions never look like applications,
and running `m2s learn` twice cannot inflate anything.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mem2skills.core import impressions
from mem2skills.core.evidence import has_evidence_columns, wilson_lower_bound
from mem2skills.core.learner import SkillLearner, match_bounded_gap


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _insert_pattern(conn, pattern_id="p1", pattern_type="tool_sequence", tool_sequence="Bash|WebFetch|Edit"):
    conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_type, description, tool_sequence, "
        "first_seen, last_seen) VALUES (?,?,?,?,?,?)",
        (pattern_id, pattern_type, "desc", tool_sequence,
         "2025-01-01T00:00:00", "2025-01-01T00:00:00"),
    )
    conn.commit()


def _insert_skill(conn, skill_id="sk1", name="fix-flaky-test", pattern_id="p1", state="staged",
                  score=0.8, source_projects='["proj"]'):
    # Every skill in a real registry carries `source_projects`, and the graph gate
    # reads it as corroboration for the derivation (KG1), so the fixture does too.
    conn.execute(
        "INSERT INTO skills (skill_id, skill_name, display_name, description, pattern_id, "
        "state, score, source_projects) VALUES (?,?,?,?,?,?,?,?)",
        (skill_id, name, name, "stabilise a flaky pytest run", pattern_id, state, score,
         source_projects),
    )
    conn.commit()


def _insert_session(conn, session_id):
    conn.execute(
        "INSERT OR IGNORE INTO sessions (session_id, project_name, file_path, start_time) "
        "VALUES (?,?,?,?)",
        (session_id, "proj", f"/tmp/{session_id}.jsonl", "2025-01-01T00:00:00"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO messages (message_id, session_id, role) VALUES (?,?,?)",
        (1, session_id, "assistant"),
    )
    conn.commit()


def _insert_tools(conn, session_id, tools, base, *, success=1, step=timedelta(minutes=1)):
    """Insert tool_uses in order, `step` apart, starting at `base`."""
    for index, tool in enumerate(tools):
        conn.execute(
            "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, "
            "input_params, output, success, timestamp) VALUES (?,?,?,?,?,?,?,?)",
            (f"{session_id}-{index}", session_id, 1, tool, "", "", success,
             _iso(base + step * index).replace("+00:00", "Z")),
        )
    conn.commit()


def _spool(learner, records):
    impressions.append_impressions(learner.spool, records, max_bytes=1_048_576)


def _impression(skill_id, session_key, recalled_at, *, rendered=1, rank=1, state="staged"):
    return {
        "skill_id": skill_id,
        "session_key": session_key,
        "project_name": "proj",
        "query_hash": "0" * 64,
        "term_count": 3,
        "rank": rank,
        "state_at_recall": state,
        "rendered": rendered,
        "recalled_at": _iso(recalled_at),
    }


@pytest.fixture
def learner(test_config, db_conn):
    test_config.set("learning.enabled", True)
    conn_path = test_config.get("paths.database")
    db_conn.close()  # the learner opens its own writable connection
    return SkillLearner(db_path=conn_path, config=test_config)


@pytest.fixture
def live(test_config, db_conn):
    """A learner plus a still-open connection for arranging fixtures."""
    test_config.set("learning.enabled", True)
    return SkillLearner(db_path=test_config.get("paths.database"), config=test_config), db_conn


@pytest.mark.unit
class TestBoundedGapMatch:
    def test_exact_sequence_matches(self):
        assert match_bounded_gap(["Bash", "Edit"], ["Bash", "Edit"]) == (0, 1)

    def test_gap_within_budget_matches(self):
        # Two unrelated calls between the steps is the documented tolerance.
        assert match_bounded_gap(["Bash", "Edit"], ["Bash", "Read", "Read", "Edit"]) == (0, 3)

    def test_gap_beyond_budget_does_not_match(self):
        assert match_bounded_gap(["Bash", "Edit"], ["Bash", "Read", "Read", "Read", "Edit"]) is None

    def test_out_of_order_does_not_match(self):
        assert match_bounded_gap(["Bash", "Edit"], ["Edit", "Bash"]) is None

    def test_first_viable_start_wins(self):
        assert match_bounded_gap(["Bash", "Edit"], ["Bash", "Bash", "Edit"]) == (0, 2)

    def test_empty_inputs(self):
        assert match_bounded_gap([], ["Bash"]) is None
        assert match_bounded_gap(["Bash"], []) is None


@pytest.mark.unit
class TestWilsonLowerBound:
    def test_no_observations_is_zero(self):
        assert wilson_lower_bound(0, 0) == 0.0

    def test_single_success_does_not_clear_a_real_bar(self):
        # The reason Wilson was chosen over Laplace: one success must not promote.
        assert wilson_lower_bound(1, 0) < 0.5

    def test_monotone_in_successes_and_bounded(self):
        previous = 0.0
        for successes in range(1, 40):
            value = wilson_lower_bound(successes, 0)
            assert value >= previous
            assert value <= 1.0
            previous = value

    def test_failures_lower_the_bound(self):
        assert wilson_lower_bound(4, 1) < wilson_lower_bound(4, 0)


@pytest.mark.unit
class TestSwitchOff:
    def test_learn_is_a_no_op_when_disabled(self, test_config, db_conn):
        test_config.set("learning.enabled", False)
        db_path = test_config.get("paths.database")
        learner = SkillLearner(db_path=db_path, config=test_config)
        _spool(learner, [_impression("sk1", "sess", datetime.now(timezone.utc))])

        stats = learner.learn()

        assert stats["skipped"] == "learning.enabled is false"
        assert stats["ingested"] == 0
        # The spool is left intact: turning the switch on later loses nothing.
        assert learner.spool.exists()
        assert db_conn.execute("SELECT COUNT(*) FROM recall_impressions").fetchone()[0] == 0

    def test_promotion_is_a_no_op_when_disabled(self, test_config):
        test_config.set("learning.enabled", False)
        learner = SkillLearner(db_path=test_config.get("paths.database"), config=test_config)
        assert learner.promote_by_evidence() == []


@pytest.mark.unit
class TestAttribution:
    def test_recurring_sequence_counts_as_applied_success(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1))
        _spool(learner, [_impression("sk1", "sess-a", now)])

        stats = learner.learn()

        assert stats["ingested"] == 1
        assert stats["applied_success"] == 1
        assert conn.execute(
            "SELECT applied, outcome FROM recall_impressions WHERE skill_id='sk1'"
        ).fetchone()[:] == (1, "applied_success")
        assert conn.execute(
            "SELECT use_count, success_count, fail_count FROM skills WHERE skill_id='sk1'"
        ).fetchone()[:] == (1, 1, 0)

    def test_failed_tool_call_in_span_is_applied_failure(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1), success=0)
        _spool(learner, [_impression("sk1", "sess-a", now)])

        stats = learner.learn()

        assert stats["applied_failure"] == 1
        assert conn.execute(
            "SELECT success_count, fail_count FROM skills WHERE skill_id='sk1'"
        ).fetchone()[:] == (0, 1)

    def test_unrelated_tools_are_not_applied(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Glob", "Glob"], now + timedelta(minutes=1))
        _spool(learner, [_impression("sk1", "sess-a", now)])

        stats = learner.learn()

        assert stats["not_applied"] == 1
        assert conn.execute("SELECT COUNT(*) FROM skill_usage").fetchone()[0] == 0

    def test_tool_use_outside_window_is_not_applied(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(hours=5))
        _spool(learner, [_impression("sk1", "sess-a", now)])

        assert learner.learn()["not_applied"] == 1

    def test_pattern_without_tool_sequence_is_unattributable(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_skill(conn, pattern_id=None)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "Edit"], now + timedelta(minutes=1))
        _spool(learner, [_impression("sk1", "sess-a", now)])

        stats = learner.learn()

        # Unmeasurable, so recorded as such rather than counted against the skill.
        assert stats["unattributable"] == 1
        assert conn.execute(
            "SELECT success_count, fail_count FROM skills WHERE skill_id='sk1'"
        ).fetchone()[:] == (0, 0)

    def test_all_basic_tool_sequence_is_unattributable(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn, tool_sequence="Read|Edit")
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Read", "Edit"], now + timedelta(minutes=1))
        _spool(learner, [_impression("sk1", "sess-a", now)])

        # Read|Edit occurs in almost every session; crediting it would be noise.
        assert learner.learn()["unattributable"] == 1

    def test_unextracted_session_waits_then_expires(self, live):
        learner, conn = live
        _insert_pattern(conn)
        _insert_skill(conn)
        recent = datetime.now(timezone.utc) - timedelta(hours=1)
        _spool(learner, [_impression("sk1", "sess-missing", recent)])

        stats = learner.learn()
        assert stats["attributed"] == 0
        assert stats["pending"] == 1

        old = datetime.now(timezone.utc) - timedelta(days=30)
        conn.execute("UPDATE recall_impressions SET recalled_at = ?", (_iso(old),))
        conn.commit()

        stats = learner.learn()
        assert stats["expired"] == 1

    def test_naive_and_zulu_timestamps_are_comparable(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        # Tool rows written by this package are naive `%Y-%m-%dT%H:%M:%S`.
        for index, tool in enumerate(["Bash", "WebFetch", "Edit"]):
            conn.execute(
                "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, "
                "input_params, output, success, timestamp) VALUES (?,?,?,?,?,?,?,?)",
                (f"n{index}", "sess-a", 1, tool, "", "", 1,
                 (now + timedelta(minutes=index + 1)).strftime("%Y-%m-%dT%H:%M:%S")),
            )
        conn.commit()
        _spool(learner, [_impression("sk1", "sess-a", now)])

        assert learner.learn()["applied_success"] == 1

    def test_episode_failure_signal_downgrades_a_clean_span(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1))
        conn.execute(
            "INSERT INTO episodes (episode_id, session_id, project_name, bundle_json, "
            "started_at, success_signal) VALUES (?,?,?,?,?,?)",
            ("e1", "sess-a", "proj", "{}", _iso(now), "failure"),
        )
        conn.commit()
        _spool(learner, [_impression("sk1", "sess-a", now)])

        assert learner.learn()["applied_failure"] == 1

    def test_missing_episodes_do_not_block_attribution(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1))
        _spool(learner, [_impression("sk1", "sess-a", now)])

        # `episodes` is only written by `m2s abstract`; the tool signal stands alone.
        assert conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 0
        assert learner.learn()["applied_success"] == 1


@pytest.mark.unit
class TestHoldout:
    def test_holdout_impression_can_still_be_attributed_but_is_marked(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1))
        _spool(learner, [_impression("sk1", "sess-a", now, rendered=0)])

        learner.learn()

        rendered, outcome = conn.execute(
            "SELECT rendered, outcome FROM recall_impressions WHERE skill_id='sk1'"
        ).fetchone()
        # The control arm is measured the same way; only `rendered` separates them,
        # which is what makes treatment-vs-holdout comparable at all.
        assert rendered == 0
        assert outcome == "applied_success"

    def test_holdout_rows_are_distinguishable_from_treatment(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_session(conn, "sess-b")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1))
        _spool(learner, [
            _impression("sk1", "sess-a", now, rendered=1),
            _impression("sk1", "sess-b", now, rendered=0),
        ])

        learner.learn()

        assert conn.execute(
            "SELECT COUNT(*) FROM recall_impressions WHERE rendered = 0"
        ).fetchone()[0] == 1


@pytest.mark.unit
class TestIdempotency:
    def test_learn_twice_yields_identical_aggregates(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1))
        _spool(learner, [_impression("sk1", "sess-a", now)])

        learner.learn()
        first = conn.execute(
            "SELECT use_count, success_count, fail_count, last_used FROM skills WHERE skill_id='sk1'"
        ).fetchone()[:]
        usage_first = conn.execute("SELECT COUNT(*) FROM skill_usage").fetchone()[0]

        learner.learn()
        second = conn.execute(
            "SELECT use_count, success_count, fail_count, last_used FROM skills WHERE skill_id='sk1'"
        ).fetchone()[:]

        assert first == second
        assert conn.execute("SELECT COUNT(*) FROM skill_usage").fetchone()[0] == usage_first

    def test_replayed_spool_line_does_not_double_count(self, live):
        learner, conn = live
        now = datetime.now(timezone.utc)
        _insert_pattern(conn)
        _insert_skill(conn)
        _insert_session(conn, "sess-a")
        _insert_tools(conn, "sess-a", ["Bash", "WebFetch", "Edit"], now + timedelta(minutes=1))
        record = _impression("sk1", "sess-a", now)

        _spool(learner, [record])
        learner.learn()
        _spool(learner, [record])  # same skill, session and timestamp
        learner.learn()

        assert conn.execute("SELECT COUNT(*) FROM recall_impressions").fetchone()[0] == 1


@pytest.mark.unit
class TestEvidenceGatedPromotion:
    def _arrange_successes(self, learner, conn, sessions):
        _insert_pattern(conn)
        _insert_skill(conn, state="staged")
        # Promotion installs the staged file, so it has to exist on disk.
        staged = Path(learner.config.get("paths.staging")) / "fix-flaky-test"
        staged.mkdir(parents=True, exist_ok=True)
        (staged / "SKILL.md").write_text("---\nname: fix-flaky-test\n---\nbody\n")
        now = datetime.now(timezone.utc)
        records = []
        for index, session in enumerate(sessions):
            _insert_session(conn, session)
            _insert_tools(conn, session, ["Bash", "WebFetch", "Edit"],
                          now + timedelta(minutes=1 + index))
            records.append(_impression("sk1", session, now + timedelta(seconds=index)))
        _spool(learner, records)
        return learner.learn()

    def test_one_session_does_not_promote(self, live):
        learner, conn = live
        stats = self._arrange_successes(learner, conn, ["sess-a"])

        assert stats["applied_success"] == 1
        assert stats["promoted"] == []
        assert conn.execute("SELECT state FROM skills WHERE skill_id='sk1'").fetchone()[0] == "staged"

    def test_enough_distinct_sessions_promotes(self, live, test_config):
        learner, conn = live
        test_config.set("learning.min_sessions", 2)
        test_config.set("learning.min_success_rate", 0.2)
        learner = SkillLearner(db_path=learner.db_path, config=test_config)

        stats = self._arrange_successes(learner, conn, ["sess-a", "sess-b", "sess-c", "sess-d"])

        assert stats["applied_success"] == 4
        assert stats["promoted"] == ["fix-flaky-test"]
        assert conn.execute("SELECT state FROM skills WHERE skill_id='sk1'").fetchone()[0] == "active"
        # Promotion went through the synthesizer's writer, so it is logged.
        assert conn.execute(
            "SELECT COUNT(*) FROM skill_transitions WHERE to_state='active'"
        ).fetchone()[0] == 1

    def test_low_success_rate_blocks_promotion(self, live, test_config):
        learner, conn = live
        test_config.set("learning.min_sessions", 2)
        test_config.set("learning.min_success_rate", 0.99)
        learner = SkillLearner(db_path=learner.db_path, config=test_config)

        stats = self._arrange_successes(learner, conn, ["sess-a", "sess-b"])

        assert stats["promoted"] == []


@pytest.mark.unit
class TestGraphGatedPromotion:
    """The structural veto: evidence that clears Wilson can still be refused."""

    def _learner(self, learner, test_config, **overrides):
        test_config.set("learning.min_sessions", 2)
        test_config.set("learning.min_success_rate", 0.2)
        for key, value in overrides.items():
            test_config.set(key, value)
        return SkillLearner(db_path=learner.db_path, config=test_config)

    def _successes(self, learner, conn, sessions):
        """Stage the skill file and record one successful application per session."""
        staged = Path(learner.config.get("paths.staging")) / "fix-flaky-test"
        staged.mkdir(parents=True, exist_ok=True)
        (staged / "SKILL.md").write_text("---\nname: fix-flaky-test\n---\nbody\n")
        now = datetime.now(timezone.utc)
        records = []
        for index, session in enumerate(sessions):
            _insert_session(conn, session)
            _insert_tools(conn, session, ["Bash", "WebFetch", "Edit"],
                          now + timedelta(minutes=1 + index))
            records.append(_impression("sk1", session, now + timedelta(seconds=index)))
        _spool(learner, records)

    def test_unauditable_provenance_blocks_a_skill_wilson_would_promote(self, live, test_config):
        learner, conn = live
        learner = self._learner(learner, test_config)
        _insert_pattern(conn)
        # The pattern leads to no memory and the skill names no project, so there
        # is nothing a human could walk back to (KG1).
        _insert_skill(conn, source_projects="[]")
        self._successes(learner, conn, ["sess-a", "sess-b", "sess-c", "sess-d"])

        stats = learner.learn()

        assert stats["applied_success"] == 4  # Wilson would have promoted it
        assert stats["promoted"] == []
        assert conn.execute(
            "SELECT state FROM skills WHERE skill_id='sk1'").fetchone()[0] == "staged"
        # The refusal is on record, with the check that made it.
        verdict = conn.execute(
            "SELECT verdict, blocking, detail FROM graph_audits"
            " WHERE skill_id='sk1' AND check_id='KG1'").fetchone()
        assert verdict[0] == "fail" and verdict[1] == 1
        assert "cannot be audited" in verdict[2]

    def test_written_rule_blocks_a_contradicting_skill(self, live, test_config):
        learner, conn = live
        learner = self._learner(learner, test_config)
        _insert_pattern(conn, tool_sequence="Bash|WebFetch|Edit")
        _insert_skill(conn)
        conn.execute(
            "INSERT INTO memory_entries (project_name, file_path, entry_type, content,"
            " content_hash, first_seen, last_seen, promoted_to_pattern_id)"
            " VALUES ('proj', '/tmp/MEMORY.md', 'rule',"
            " 'Never use `WebFetch` in this repo; the proxy strips auth headers.',"
            " 'hash-rule', '2025-01-01', '2025-01-01', 'p1')"
        )
        conn.commit()
        self._successes(learner, conn, ["sess-a", "sess-b", "sess-c", "sess-d"])

        stats = learner.learn()

        assert stats["applied_success"] == 4  # the evidence is there
        assert stats["promoted"] == []        # the rule still wins
        detail = conn.execute(
            "SELECT detail FROM graph_audits WHERE skill_id='sk1' AND check_id='KG3'"
        ).fetchone()[0]
        assert "webfetch" in detail.lower()

    def test_gate_can_be_switched_off(self, live, test_config):
        learner, conn = live
        learner = self._learner(learner, test_config, **{"learning.graph_gate.enabled": False})
        _insert_pattern(conn)
        _insert_skill(conn, source_projects="[]")
        self._successes(learner, conn, ["sess-a", "sess-b"])

        stats = learner.learn()

        assert stats["promoted"] == ["fix-flaky-test"]
        assert conn.execute("SELECT COUNT(*) FROM graph_audits").fetchone()[0] == 0


@pytest.mark.unit
class TestDegradedDatabase:
    def test_v5_database_is_skipped_not_migrated(self, live):
        learner, conn = live
        for column in ("use_count", "last_used", "success_count", "fail_count"):
            conn.execute(f"ALTER TABLE skills DROP COLUMN {column}")
        conn.commit()
        assert not has_evidence_columns(conn)

        stats = learner.learn()

        assert "predates schema v6" in stats["skipped"]


@pytest.mark.unit
class TestDryRun:
    def test_dry_run_reports_without_draining(self, live):
        learner, conn = live
        _spool(learner, [_impression("sk1", "sess-a", datetime.now(timezone.utc))])

        stats = learner.learn(dry_run=True)

        assert stats["ingested"] == 1
        assert learner.spool.exists()
        assert conn.execute("SELECT COUNT(*) FROM recall_impressions").fetchone()[0] == 0


@pytest.mark.unit
class TestSpool:
    def test_fingerprint_is_order_independent_and_not_reversible(self):
        first, count = impressions.query_fingerprint(["pytest", "flaky", "fix"])
        second, _ = impressions.query_fingerprint(["fix", "flaky", "pytest"])
        assert first == second
        assert count == 3
        assert "pytest" not in first

    def test_spool_respects_the_size_cap(self, temp_dir):
        spool = temp_dir / "impressions.jsonl"
        record = _impression("sk1", "sess-a", datetime.now(timezone.utc))
        assert impressions.append_impressions(spool, [record], max_bytes=1_048_576) == 1
        assert impressions.append_impressions(spool, [record], max_bytes=1) == 0

    def test_drain_recovers_an_interrupted_batch(self, temp_dir):
        spool = temp_dir / "impressions.jsonl"
        staged = spool.with_name(spool.name + impressions.PROCESSING_SUFFIX)
        staged.write_text(json.dumps({"skill_id": "old"}) + "\n")
        impressions.append_impressions(
            spool, [_impression("new", "sess-a", datetime.now(timezone.utc))], max_bytes=1_048_576
        )

        records = impressions.drain(spool)

        assert [r["skill_id"] for r in records] == ["old", "new"]
        assert not spool.exists()
        assert not staged.exists()

    def test_drain_skips_malformed_lines(self, temp_dir):
        spool = temp_dir / "impressions.jsonl"
        spool.write_text('{"skill_id": "ok"}\nnot json\n\n')
        assert [r["skill_id"] for r in impressions.drain(spool)] == ["ok"]

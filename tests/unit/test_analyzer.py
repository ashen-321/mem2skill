"""Tests for pattern analyzer."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from mem2skills.core.analyzer import (
    BASIC_TOOLS,
    TRIVIAL_COMMANDS,
    ErrorRecovery,
    PatternAnalyzer,
    ToolSequence,
)
from mem2skills.db.models import PatternType
from mem2skills.db.schema import init_database


@pytest.fixture
def analyzer(temp_dir):
    """Create pattern analyzer with temp database."""
    db_path = temp_dir / "test_analyzer.db"
    conn = init_database(db_path)
    conn.close()

    return PatternAnalyzer(
        db_path=db_path,
        min_frequency=2,  # Low threshold for testing
        min_score=0.3,
        sequence_length=3,
        recency_days=30,
    )


@pytest.fixture
def populated_db(temp_dir):
    """Create database with sample data for testing."""
    db_path = temp_dir / "test_populated.db"
    conn = init_database(db_path)

    # Create sessions
    sessions = [
        ("session1", "project_a", "2024-01-01T10:00:00"),
        ("session2", "project_a", "2024-01-05T10:00:00"),
        ("session3", "project_b", "2024-01-10T10:00:00"),
    ]

    for session_id, project, timestamp in sessions:
        conn.execute(
            """
            INSERT INTO sessions (
                session_id, project_name, file_path, created_at
            ) VALUES (?, ?, ?, ?)
            """,
            (session_id, project, f"/path/{session_id}.jsonl", timestamp)
        )

    # Create messages first (required by foreign key)
    for i, (session_id, _, _) in enumerate(sessions, start=1):
        conn.execute(
            """
            INSERT INTO messages (
                message_id, session_id, role, content, timestamp
            ) VALUES (?, ?, ?, ?, datetime('now'))
            """,
            (i, session_id, "assistant", "test message")
        )

    # Create tool uses for pattern testing
    # Session 1 (message_id=1): Read -> Agent -> Edit sequence (has non-basic tool)
    tool_uses = [
        ("tool1", "session1", 1, "Read", "file1.py", None),
        ("tool2", "session1", 1, "Agent", "research task", "found results"),
        ("tool3", "session1", 1, "Edit", "file1.py", "edited"),
        ("tool4", "session1", 1, "Bash", "pytest", "tests passed"),
    ]

    # Session 2 (message_id=2): Same Read -> Agent -> Edit sequence (should become pattern)
    tool_uses.extend([
        ("tool5", "session2", 2, "Read", "file2.py", None),
        ("tool6", "session2", 2, "Agent", "explore codebase", "found results"),
        ("tool7", "session2", 2, "Edit", "file2.py", "edited"),
    ])

    # Session 2: Error recovery pattern
    tool_uses.extend([
        ("tool8", "session2", 2, "Bash", "npm test", "Error: test failed"),
        ("tool9", "session2", 2, "Read", "test.js", None),
        ("tool10", "session2", 2, "Edit", "test.js", "fixed"),
        ("tool11", "session2", 2, "Bash", "npm test", "tests passed"),
    ])

    # Session 3 (message_id=3): Different pattern
    tool_uses.extend([
        ("tool12", "session3", 3, "Glob", "*.py", "file1.py\nfile2.py"),
        ("tool13", "session3", 3, "Read", "file1.py", None),
        ("tool14", "session3", 3, "Write", "output.txt", "written"),
    ])

    for tool_id, session_id, message_id, tool_name, input_params, output in tool_uses:
        conn.execute(
            """
            INSERT INTO tool_uses (
                tool_use_id, session_id, message_id, tool_name, input_params, output, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (tool_id, session_id, message_id, tool_name, input_params, output)
        )

    conn.commit()
    conn.close()

    return db_path


def test_analyzer_initialization(analyzer):
    """Test analyzer initializes with correct parameters."""
    assert analyzer.min_frequency == 2
    assert analyzer.min_score == 0.3
    assert analyzer.sequence_length == 3
    assert analyzer.recency_days == 30


def test_basic_tools_filter():
    """Test that basic tools set is defined and comprehensive."""
    assert "Read" in BASIC_TOOLS
    assert "Edit" in BASIC_TOOLS
    assert "Bash" in BASIC_TOOLS
    assert "Glob" in BASIC_TOOLS
    assert "Grep" in BASIC_TOOLS
    # Non-basic tools should NOT be in the set
    assert "Agent" not in BASIC_TOOLS
    assert "WebFetch" not in BASIC_TOOLS
    assert "NotebookEdit" not in BASIC_TOOLS


def test_trivial_commands_include_dir():
    """Windows-style directory listing is just as low-value as ls."""
    assert "dir" in TRIVIAL_COMMANDS


def test_extract_sequences(populated_db):
    """Test extracting tool sequences from sessions."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, sequence_length=3)

    with closing(sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        sequences = analyzer._extract_sequences(conn)

    # Should have extracted n-grams, excluding defaults
    assert len(sequences) > 0

    # Check that sequences are ToolSequence objects
    assert all(isinstance(seq, ToolSequence) for seq in sequences)

    # Check that sequences have correct length
    assert all(len(seq.tools) == 3 for seq in sequences)

    # Check that basic-tool-only sequences are filtered out
    for seq in sequences:
        assert not all(t in BASIC_TOOLS for t in seq.tools)


def test_extract_error_recoveries(populated_db):
    """Test extracting error-recovery patterns."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1)

    with closing(sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        recoveries = analyzer._extract_error_recoveries(conn)

    # Should find the Bash error -> Read -> Edit -> Bash recovery
    assert len(recoveries) > 0

    # Check ErrorRecovery structure
    error_rec = recoveries[0]
    assert isinstance(error_rec, ErrorRecovery)
    assert error_rec.error_tool == "Bash"
    assert "Error" in error_rec.error_output or "failed" in error_rec.error_output
    assert len(error_rec.recovery_tools) > 0


def test_compute_isf(populated_db):
    """Test ISF (Inverse Session Frequency) computation."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, sequence_length=3)

    with closing(sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        sequences = analyzer._extract_sequences(conn)
        total_sessions = analyzer._count_sessions(conn)

    isf_weights = analyzer._compute_isf(sequences, total_sessions)

    # ISF should be computed for each unique sequence
    assert len(isf_weights) > 0

    # ISF values should be positive (log of ratio > 0 when N > df)
    for seq, isf in isf_weights.items():
        assert isinstance(seq, tuple)
        assert isf >= 0.0  # log(N/df) >= 0 when N >= df


def test_build_sequence_patterns(populated_db):
    """Test building patterns from tool sequences."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=2, min_score=0.0, sequence_length=3)

    with closing(sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        sequences = analyzer._extract_sequences(conn)
        total_sessions = analyzer._count_sessions(conn)
        isf_weights = analyzer._compute_isf(sequences, total_sessions)

        patterns = analyzer._build_sequence_patterns(sequences, isf_weights, conn)

    # Should have patterns with frequency >= 2
    assert len(patterns) > 0

    # Check pattern structure
    for pattern in patterns:
        assert pattern.pattern_type == PatternType.TOOL_SEQUENCE
        assert pattern.frequency >= analyzer.min_frequency
        assert 0.0 <= pattern.score <= 1.0
        assert pattern.tool_sequence is not None
        assert " → " in pattern.description


def test_build_error_recovery_patterns(populated_db):
    """Test building error-recovery patterns."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, min_score=0.0)

    with closing(sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        recoveries = analyzer._extract_error_recoveries(conn)
        patterns = analyzer._build_error_recovery_patterns(recoveries, conn)

    # Should have error recovery patterns
    assert len(patterns) > 0

    # Check pattern structure
    for pattern in patterns:
        assert pattern.pattern_type == PatternType.ERROR_RECOVERY
        assert "recovery" in pattern.description.lower()
        assert pattern.metadata.get("success_rate") is not None
        assert 0.0 <= pattern.metadata["success_rate"] <= 1.0
        assert "error_type" in pattern.metadata


def test_analyze_full_pipeline(populated_db):
    """Test full analysis pipeline."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, min_score=0.3)

    patterns = analyzer.analyze(include_memory=False)

    # Should discover some patterns
    assert len(patterns) > 0

    # All patterns should meet score threshold
    assert all(p.score >= analyzer.min_score for p in patterns)

    # Patterns should be sorted by score (descending)
    scores = [p.score for p in patterns]
    assert scores == sorted(scores, reverse=True)


def test_analyze_with_frequency_filter(populated_db):
    """Test that frequency filter works."""
    # High frequency threshold
    analyzer = PatternAnalyzer(populated_db, min_frequency=10, min_score=0.0)

    patterns = analyzer.analyze(include_memory=False)

    # Should find no patterns (none meet min_frequency=10)
    assert len(patterns) == 0


def test_analyze_with_score_filter(populated_db):
    """Test that score filter works."""
    # Very high score threshold
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, min_score=0.95)

    patterns = analyzer.analyze(include_memory=False)

    # Should find few or no patterns (most won't score 0.95)
    # (Exact count depends on data, but should be filtered)
    assert all(p.score >= 0.95 for p in patterns)


def test_store_patterns(populated_db):
    """Test storing patterns to database."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, min_score=0.3)

    # Analyze and store
    patterns = analyzer.analyze(include_memory=False)
    stored_count = analyzer.store_patterns(patterns)

    assert stored_count == len(patterns)

    # Verify patterns in database
    with closing(sqlite3.connect(populated_db)) as conn:
        cursor = conn.execute("SELECT COUNT(*) as cnt FROM patterns")
        db_count = cursor.fetchone()[0]

    assert db_count >= stored_count


def test_store_patterns_update_existing(populated_db):
    """Test that storing patterns updates existing ones."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, min_score=0.3)

    # Analyze and store first time
    patterns1 = analyzer.analyze(include_memory=False)
    analyzer.store_patterns(patterns1)

    # Analyze and store again (should update, not duplicate)
    patterns2 = analyzer.analyze(include_memory=False)
    analyzer.store_patterns(patterns2)

    # Count patterns in database
    with closing(sqlite3.connect(populated_db)) as conn:
        cursor = conn.execute("SELECT COUNT(*) as cnt FROM patterns")
        db_count = cursor.fetchone()[0]

    # Should not have doubled the count
    assert db_count == len(patterns1)


def test_composite_scoring_components(populated_db):
    """Test that composite scoring includes all components."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, min_score=0.0, sequence_length=3)

    patterns = analyzer.analyze(include_memory=False)

    # Check that patterns have metadata with scoring components
    for pattern in patterns:
        if pattern.pattern_type == PatternType.TOOL_SEQUENCE:
            assert "isf" in pattern.metadata
            assert "recency" in pattern.metadata
            assert "complexity" in pattern.metadata
            assert "cross_project" in pattern.metadata
        elif pattern.pattern_type == PatternType.ERROR_RECOVERY:
            assert "success_rate" in pattern.metadata
            assert "recency" in pattern.metadata
            assert "cross_project" in pattern.metadata


def test_recency_decay():
    """Test recency decay calculation."""

    recency_days = 30
    now = datetime.now(timezone.utc)

    # Recent: 1 day old — half-life decay (matches analyzer.py line 344)
    recent = now - timedelta(days=1)
    delta_days = (now - recent).days
    recency_score = 0.5 ** (delta_days / recency_days)
    assert recency_score > 0.95  # Should be close to 1.0

    # Old: 60 days old
    old = now - timedelta(days=60)
    delta_days = (now - old).days
    recency_score = 0.5 ** (delta_days / recency_days)
    assert recency_score < 0.3  # Should decay significantly (0.5^2 = 0.25)


def test_cross_project_scoring(populated_db):
    """Test cross-project presence scoring."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, min_score=0.0)

    patterns = analyzer.analyze(include_memory=False)

    # Find patterns that appear in multiple projects
    multi_project = [p for p in patterns if len(p.context_tags) > 1]

    if multi_project:
        # These should have higher cross_project scores
        for pattern in multi_project:
            if "cross_project" in pattern.metadata:
                assert pattern.metadata["cross_project"] > 0.0


def test_empty_database(temp_dir):
    """Test analyzer handles empty database gracefully."""
    db_path = temp_dir / "empty.db"
    conn = init_database(db_path)
    conn.close()

    analyzer = PatternAnalyzer(db_path, min_frequency=1, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    # Should return empty list, not crash
    assert patterns == []


def _create_db_with_file_associations(
    temp_dir, num_sessions=2, projects=None, files=("/src/foo.py", "/src/bar.py")
):
    """Helper to create a DB with Edit tool uses containing file_path in input_params.

    `projects`: per-session project name (cycled). Default puts every session in a
    distinct project so the cross-project filter keeps the pair.
    """
    import json as _json

    db_path = temp_dir / "test_file_assoc.db"
    conn = init_database(db_path)

    now = datetime.now(timezone.utc)

    for i in range(num_sessions):
        session_id = f"file_session_{i}"
        timestamp = (now - timedelta(days=i)).isoformat()
        if projects:
            project = projects[i % len(projects)]
        else:
            project = f"proj_{i}"  # distinct project per session => cross-project
        conn.execute(
            "INSERT INTO sessions (session_id, project_name, file_path, created_at) VALUES (?, ?, ?, ?)",
            (session_id, project, f"/path/{session_id}.jsonl", timestamp),
        )
        msg_id = 1000 + i
        conn.execute(
            "INSERT INTO messages (message_id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, session_id, "assistant", "msg", timestamp),
        )

        for j, fpath in enumerate(files):
            conn.execute(
                "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"fa_{i}_{j}", session_id, msg_id, "Edit", _json.dumps({"file_path": fpath}), "ok", timestamp),
            )

    conn.commit()
    conn.close()
    return db_path


def test_file_association_patterns(temp_dir):
    """Cross-project file pairs produce file_association patterns when enabled."""
    db_path = _create_db_with_file_associations(temp_dir, num_sessions=2)

    analyzer = PatternAnalyzer(
        db_path=db_path, min_frequency=2, min_score=0.0, emit_file_associations=True
    )
    patterns = analyzer.analyze(include_memory=False)

    fa_patterns = [p for p in patterns if p.pattern_type == PatternType.FILE_ASSOCIATION]
    assert len(fa_patterns) >= 1

    p = fa_patterns[0]
    assert p.frequency >= 2
    assert "file_a" in p.metadata
    assert "file_b" in p.metadata
    assert "/src/bar.py" in p.description
    assert "/src/foo.py" in p.description
    assert 0.0 <= p.score <= 1.0
    assert "recency" in p.metadata
    assert "cross_project" in p.metadata


def test_file_association_below_threshold(temp_dir):
    """File pairs appearing only once don't create patterns (min_frequency=2)."""
    db_path = _create_db_with_file_associations(temp_dir, num_sessions=1)

    analyzer = PatternAnalyzer(
        db_path=db_path, min_frequency=2, min_score=0.0, emit_file_associations=True
    )
    patterns = analyzer.analyze(include_memory=False)

    fa_patterns = [p for p in patterns if p.pattern_type == PatternType.FILE_ASSOCIATION]
    assert len(fa_patterns) == 0


def test_file_association_off_by_default(temp_dir):
    """file_association is the lowest-value pattern type — off unless opted in."""
    db_path = _create_db_with_file_associations(temp_dir, num_sessions=3)

    analyzer = PatternAnalyzer(db_path=db_path, min_frequency=2, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    fa_patterns = [p for p in patterns if p.pattern_type == PatternType.FILE_ASSOCIATION]
    assert fa_patterns == []


def test_file_association_same_project_suppressed(temp_dir):
    """Same-project co-edits aren't transferable; require >=2 distinct projects."""
    db_path = _create_db_with_file_associations(
        temp_dir, num_sessions=3, projects=["proj_only"]
    )

    analyzer = PatternAnalyzer(
        db_path=db_path, min_frequency=2, min_score=0.0, emit_file_associations=True
    )
    patterns = analyzer.analyze(include_memory=False)

    fa_patterns = [p for p in patterns if p.pattern_type == PatternType.FILE_ASSOCIATION]
    assert fa_patterns == []


def test_file_association_skips_scratch_files(temp_dir):
    """Test/scratch file pairs carry no transferable signal even cross-project."""
    db_path = _create_db_with_file_associations(
        temp_dir,
        num_sessions=2,
        files=("/proj/tests/test_foo.py", "/proj/tests/conftest.py"),
    )

    analyzer = PatternAnalyzer(
        db_path=db_path, min_frequency=2, min_score=0.0, emit_file_associations=True
    )
    patterns = analyzer.analyze(include_memory=False)

    fa_patterns = [p for p in patterns if p.pattern_type == PatternType.FILE_ASSOCIATION]
    assert fa_patterns == []


def test_command_patterns(temp_dir):
    """Test that recurring Bash commands produce command patterns."""
    import json as _json

    db_path = temp_dir / "test_cmd.db"
    conn = init_database(db_path)

    now = datetime.now(timezone.utc)

    for i in range(3):
        session_id = f"cmd_session_{i}"
        timestamp = (now - timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT INTO sessions (session_id, project_name, file_path, created_at) VALUES (?, ?, ?, ?)",
            (session_id, "proj_b", f"/path/{session_id}.jsonl", timestamp),
        )
        msg_id = 2000 + i
        conn.execute(
            "INSERT INTO messages (message_id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, session_id, "assistant", "msg", timestamp),
        )
        # Same Bash command in each session — uses MODULE_PREFIX form
        # ("pip install …") so it normalises to a 2-token pattern, which is
        # what the analyser now treats as actionable.
        conn.execute(
            "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"cmd_{i}", session_id, msg_id, "Bash", _json.dumps({"command": "pip install pytest"}), "ok", timestamp),
        )

    conn.commit()
    conn.close()

    analyzer = PatternAnalyzer(db_path=db_path, min_frequency=2, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    cmd_patterns = [p for p in patterns if p.pattern_type == PatternType.COMMAND_PATTERN]
    assert len(cmd_patterns) >= 1

    p = cmd_patterns[0]
    assert p.frequency >= 2
    assert "command" in p.metadata
    assert p.metadata["command"] == "pip install"
    assert "Command pattern" in p.description
    assert 0.0 <= p.score <= 1.0
    assert "recency" in p.metadata
    assert "cross_project" in p.metadata


def test_trivial_commands_filtered(temp_dir):
    """Test that trivial shell commands (ls, cat, grep, etc.) are filtered out."""
    import json as _json

    db_path = temp_dir / "test_trivial_cmd.db"
    conn = init_database(db_path)

    now = datetime.now(timezone.utc)

    trivial_cmds = ["ls -la", "cat foo.py", "grep -r pattern .", "find . -name '*.py'", "mkdir -p src"]

    for i in range(3):
        session_id = f"trivial_session_{i}"
        timestamp = (now - timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT INTO sessions (session_id, project_name, file_path, created_at) VALUES (?, ?, ?, ?)",
            (session_id, "proj_t", f"/path/{session_id}.jsonl", timestamp),
        )
        msg_id = 5000 + i
        conn.execute(
            "INSERT INTO messages (message_id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, session_id, "assistant", "msg", timestamp),
        )
        for j, cmd in enumerate(trivial_cmds):
            conn.execute(
                "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"triv_{i}_{j}", session_id, msg_id, "Bash", _json.dumps({"command": cmd}), "ok", timestamp),
            )

    conn.commit()
    conn.close()

    analyzer = PatternAnalyzer(db_path=db_path, min_frequency=2, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    cmd_patterns = [p for p in patterns if p.pattern_type == PatternType.COMMAND_PATTERN]
    # None of the trivial commands should produce patterns
    for p in cmd_patterns:
        base_cmd = p.metadata["command"].split()[0]
        assert base_cmd not in TRIVIAL_COMMANDS, f"Trivial command '{p.metadata['command']}' should be filtered"


def test_single_token_commands_filtered(temp_dir):
    """Unknown single-word commands (e.g. 'tectonic') carry too little
    signal to merit a skill — the generated SKILL.md ends up with empty
    Commands / Reasoning sections. They must be filtered before synthesis.
    (Recognized procedures like 'pytest' survive — see
    test_high_value_commands_survive.)
    """
    import json as _json

    db_path = temp_dir / "test_single_token_cmd.db"
    conn = init_database(db_path)

    now = datetime.now(timezone.utc)

    # 'tectonic' is not in TRIVIAL_COMMANDS and not a MODULE_PREFIX,
    # so it would have slipped through as a single-token pattern before
    # this filter was added.
    for i in range(3):
        session_id = f"single_session_{i}"
        timestamp = (now - timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT INTO sessions (session_id, project_name, file_path, created_at) VALUES (?, ?, ?, ?)",
            (session_id, "proj_s", f"/path/{session_id}.jsonl", timestamp),
        )
        msg_id = 7000 + i
        conn.execute(
            "INSERT INTO messages (message_id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, session_id, "assistant", "msg", timestamp),
        )
        conn.execute(
            "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"st_{i}", session_id, msg_id, "Bash", _json.dumps({"command": "tectonic paper.tex"}), "ok", timestamp),
        )

    conn.commit()
    conn.close()

    analyzer = PatternAnalyzer(db_path=db_path, min_frequency=2, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    cmd_patterns = [p for p in patterns if p.pattern_type == PatternType.COMMAND_PATTERN]
    assert not any(
        p.metadata["command"] == "tectonic" for p in cmd_patterns
    ), "Unknown single-token command 'tectonic' should be filtered"


def test_high_value_commands_survive(temp_dir):
    """Recognized procedures (pytest) and read-only git sub-commands must be
    judged by value, not token count: pytest survives as a single token,
    `git status` is dropped despite being multi-token."""
    import json as _json

    db_path = temp_dir / "test_value_cmd.db"
    conn = init_database(db_path)

    now = datetime.now(timezone.utc)

    for i in range(3):
        session_id = f"value_session_{i}"
        timestamp = (now - timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT INTO sessions (session_id, project_name, file_path, created_at) VALUES (?, ?, ?, ?)",
            (session_id, "proj_v", f"/path/{session_id}.jsonl", timestamp),
        )
        msg_id = 8000 + i
        conn.execute(
            "INSERT INTO messages (message_id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, session_id, "assistant", "msg", timestamp),
        )
        for j, cmd in enumerate(["pytest tests/ -x", "git status", "git log --oneline"]):
            conn.execute(
                "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"val_{i}_{j}", session_id, msg_id, "Bash", _json.dumps({"command": cmd}), "ok", timestamp),
            )

    conn.commit()
    conn.close()

    analyzer = PatternAnalyzer(db_path=db_path, min_frequency=2, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    cmds = {p.metadata["command"] for p in patterns
            if p.pattern_type == PatternType.COMMAND_PATTERN}
    assert "pytest" in cmds, "high-value single-token command should survive"
    assert "git status" not in cmds, "read-only git sub-command should be filtered"
    assert "git log" not in cmds


def test_trivial_command_errors_not_recovery_seeds(temp_dir):
    """A failing trivial command (cat missing-file) must not seed an
    error_recovery pattern; a failing pytest must."""
    import json as _json

    db_path = temp_dir / "test_err_seed.db"
    conn = init_database(db_path)

    now = datetime.now(timezone.utc)

    for i in range(3):
        session_id = f"err_session_{i}"
        timestamp = (now - timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT INTO sessions (session_id, project_name, file_path, created_at) VALUES (?, ?, ?, ?)",
            (session_id, "proj_e", f"/path/{session_id}.jsonl", timestamp),
        )
        msg_id = 9000 + i
        conn.execute(
            "INSERT INTO messages (message_id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, session_id, "assistant", "msg", timestamp),
        )
        rows = [
            # trivial failure followed by "recovery" — must be ignored
            ("Bash", _json.dumps({"command": "cat missing.txt"}),
             "cat: missing.txt: No such file or directory error"),
            ("Glob", _json.dumps({"pattern": "*.txt"}), "found"),
            ("Read", _json.dumps({"file_path": "/repo/found.txt"}), "ok"),
            # high-value failure followed by recovery — must be kept
            ("Bash", _json.dumps({"command": "pytest tests/"}),
             "FAILED tests/test_x.py - AssertionError"),
            ("Edit", _json.dumps({"file_path": "/repo/src/x.py"}), "ok"),
            ("Write", _json.dumps({"file_path": "/repo/src/y.py"}), "ok"),
        ]
        for j, (tool, params, output) in enumerate(rows):
            conn.execute(
                "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"err_{i}_{j}", session_id, msg_id, tool, params, output, timestamp),
            )

    conn.commit()
    conn.close()

    analyzer = PatternAnalyzer(db_path=db_path, min_frequency=2, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    recoveries = [p for p in patterns if p.pattern_type == PatternType.ERROR_RECOVERY]
    # The trivial `cat` failure recovered with Glob|Read|Bash must not appear
    for p in recoveries:
        assert p.tool_sequence != "Bash|Glob|Read|Bash", (
            "trivial-command failure should not seed error_recovery"
        )
    # The pytest failure (test-failure, Edit/Write recovery) must appear
    assert any(
        p.metadata.get("error_type") == "test-failure" for p in recoveries
    ), "pytest failure should seed an error_recovery pattern"


def test_preference_signal_patterns(temp_dir):
    """Test that user preference signals produce preference_signal patterns."""
    db_path = temp_dir / "test_pref.db"
    conn = init_database(db_path)

    now = datetime.now(timezone.utc)

    for i in range(3):
        session_id = f"pref_session_{i}"
        timestamp = (now - timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT INTO sessions (session_id, project_name, file_path, created_at) VALUES (?, ?, ?, ?)",
            (session_id, "proj_c", f"/path/{session_id}.jsonl", timestamp),
        )
        msg_id = 3000 + i
        # User message containing preference signal matching the regex
        conn.execute(
            "INSERT INTO messages (message_id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, session_id, "user", "always use black for formatting", timestamp),
        )

    conn.commit()
    conn.close()

    analyzer = PatternAnalyzer(db_path=db_path, min_frequency=2, min_score=0.0)
    patterns = analyzer.analyze(include_memory=False)

    pref_patterns = [p for p in patterns if p.pattern_type == PatternType.PREFERENCE_SIGNAL]
    assert len(pref_patterns) >= 1

    p = pref_patterns[0]
    assert p.frequency >= 2
    assert "signal" in p.metadata
    assert "always use black for formatting" in p.metadata["signal"]
    assert "Preference signal" in p.description
    assert 0.0 <= p.score <= 1.0
    assert "recency" in p.metadata
    assert "cross_project" in p.metadata

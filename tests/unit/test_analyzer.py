"""Tests for pattern analyzer."""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mem2skills.core.analyzer import (
    BASIC_TOOLS,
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


def test_extract_sequences(populated_db):
    """Test extracting tool sequences from sessions."""
    analyzer = PatternAnalyzer(populated_db, min_frequency=1, sequence_length=3)

    with sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True) as conn:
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

    with sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True) as conn:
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

    with sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True) as conn:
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

    with sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True) as conn:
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

    with sqlite3.connect(f"file:{populated_db}?mode=ro", uri=True) as conn:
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
    with sqlite3.connect(populated_db) as conn:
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
    with sqlite3.connect(populated_db) as conn:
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
    import math

    recency_days = 30
    now = datetime.now(timezone.utc)

    # Recent: 1 day old
    recent = now - timedelta(days=1)
    delta_days = (now - recent).days
    recency_score = math.exp(-delta_days / recency_days)
    assert recency_score > 0.95  # Should be close to 1.0

    # Old: 60 days old
    old = now - timedelta(days=60)
    delta_days = (now - old).days
    recency_score = math.exp(-delta_days / recency_days)
    assert recency_score < 0.2  # Should decay significantly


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

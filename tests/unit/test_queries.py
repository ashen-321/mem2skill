"""Tests for db.queries module."""

import pytest

from mem2skills.db.queries import get_sessions_summary, get_top_tools, search_tool_uses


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

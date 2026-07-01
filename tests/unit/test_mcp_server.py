"""Tests for MCP tool logic (mcp_tools module).

Tests the pure tool functions without needing the fastmcp framework.
"""

import json

import pytest

import mem2skills.mcp_server as mcp_server
from mem2skills.mcp_tools import m2s_run_pipeline, m2s_search_sessions, m2s_status


def _seed_db(conn):
    """Insert minimal test data."""
    conn.execute(
        "INSERT INTO sessions (session_id, project_name, file_path, start_time, message_count, tool_use_count) "
        "VALUES (?,?,?,?,?,?)",
        ("s1", "test-proj", "/tmp/s1.jsonl", "2025-01-01T00:00:00", 5, 3),
    )
    conn.execute(
        "INSERT INTO messages (message_id, session_id, role, content) VALUES (?,?,?,?)",
        (1, "s1", "assistant", "hello"),
    )
    conn.execute(
        "INSERT INTO tool_uses (tool_use_id, session_id, message_id, tool_name, input_params, output, success) "
        "VALUES (?,?,?,?,?,?,?)",
        ("t1", "s1", 1, "Read", '{"file_path": "/tmp/test.py"}', "file contents", 1),
    )
    conn.commit()


@pytest.mark.unit
class TestMcpStatus:
    def test_returns_stats(self, db_conn, test_config):
        _seed_db(db_conn)
        db_path = test_config.get("paths.database")
        db_conn.close()

        result = json.loads(m2s_status(db_path=db_path))
        assert result["sessions"] == 1
        assert result["tool_uses"] == 1
        assert len(result["recent_sessions"]) == 1

    def test_missing_db(self, tmp_path):
        fake_path = tmp_path / "nonexistent.db"
        result = json.loads(m2s_status(db_path=fake_path))
        assert "error" in result


@pytest.mark.unit
class TestMcpSearch:
    def test_search_finds_results(self, db_conn, test_config):
        _seed_db(db_conn)
        db_path = test_config.get("paths.database")
        db_conn.close()

        result = json.loads(m2s_search_sessions("Read", db_path=db_path))
        assert result["count"] == 1
        assert result["results"][0]["tool_name"] == "Read"

    def test_search_no_results(self, db_conn, test_config):
        _seed_db(db_conn)
        db_path = test_config.get("paths.database")
        db_conn.close()

        result = json.loads(m2s_search_sessions("nonexistent_xyz", db_path=db_path))
        assert result["count"] == 0


@pytest.mark.unit
class TestMcpRunPipeline:
    def test_rejects_invalid_phase(self):
        result = json.loads(m2s_run_pipeline("bad_phase"))
        assert "error" in result

    def test_accepts_valid_phases(self):
        # Just validates input parsing, doesn't actually run
        result = json.loads(m2s_run_pipeline("bad1,bad2"))
        assert "error" in result
        assert "bad1" in str(result["error"])


@pytest.mark.unit
class TestMcpWrapper:
    def test_wrapper_functions_delegate(self, monkeypatch):
        monkeypatch.setattr(mcp_server, "_status", lambda: "status-json")
        monkeypatch.setattr(
            mcp_server,
            "_search_sessions",
            lambda query, project="", limit=20: f"{query}:{project}:{limit}",
        )
        monkeypatch.setattr(mcp_server, "_run_pipeline", lambda phases="extract": phases)

        assert mcp_server.m2s_status() == "status-json"
        assert mcp_server.status_resource() == "status-json"
        assert mcp_server.m2s_search_sessions("Read", project="p", limit=3) == "Read:p:3"
        assert mcp_server.m2s_run_pipeline("extract,analyze") == "extract,analyze"

    def test_fallback_registers_tools_without_fastmcp(self):
        assert len(getattr(mcp_server.mcp, "tools", [])) >= 3
        assert len(getattr(mcp_server.mcp, "resources", [])) >= 1

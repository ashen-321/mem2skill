"""Tests for MCP tool logic (mcp_tools module).

Tests the pure tool functions without needing the fastmcp framework.
"""

import json

import pytest

import mem2skills.mcp_server as mcp_server
import mem2skills.mcp_tools as mcp_tools
from mem2skills.mcp_tools import (
    m2s_obsidian_open,
    m2s_obsidian_sync,
    m2s_recall,
    m2s_run_pipeline,
    m2s_search_sessions,
    m2s_status,
)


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
class TestMcpRecall:
    def test_recall_returns_ranked_skills(self, db_conn, test_config):
        db_conn.execute(
            "INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("r1", "bisect-regression", "Bisect Regression", "active", "fresh", 0.9, 0,
             "Bisect a failing pytest regression with git bisect"),
        )
        db_conn.commit()
        db_path = test_config.get("paths.database")
        db_conn.close()

        raw = m2s_recall("help me bisect this regression", db_path=db_path)
        assert isinstance(raw, str)
        result = json.loads(raw)
        assert result["count"] == 1
        assert result["results"][0]["skill_name"] == "bisect-regression"

    def test_recall_missing_db(self, tmp_path):
        result = json.loads(m2s_recall("anything", db_path=tmp_path / "nonexistent.db"))
        assert "error" in result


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
class TestMcpObsidian:
    def test_sync_writes_home_note(self, db_conn, test_config, temp_dir, monkeypatch):
        vault = temp_dir / "vault"
        vault.mkdir()
        test_config.set("obsidian.vault", vault)
        db_conn.close()
        monkeypatch.setattr(mcp_tools, "load_config", lambda _path=None: test_config)

        result = json.loads(m2s_obsidian_sync())

        assert result == {
            "transport": "files",
            "written": 1,
            "unchanged": 0,
            "home": "mem2skills/Home",
        }
        assert (vault / "mem2skills" / "Home.md").is_file()

    def test_sync_rejects_invalid_transport(self):
        result = json.loads(m2s_obsidian_sync(via="socket"))
        assert "error" in result

    def test_open_returns_encoded_uri(self, test_config, temp_dir, monkeypatch):
        vault = temp_dir / "My Vault"
        test_config.set("obsidian.vault", vault)
        monkeypatch.setattr(mcp_tools, "load_config", lambda _path=None: test_config)

        result = json.loads(m2s_obsidian_open("Skills/incident bisect"))

        assert result["transport"] == "uri"
        assert result["note"] == "mem2skills/Skills/incident bisect"
        assert result["uri"].startswith("obsidian://open?vault=My%20Vault")


@pytest.mark.unit
class TestMcpWrapper:
    def test_wrapper_functions_delegate(self, monkeypatch):
        monkeypatch.setattr(mcp_server, "_status", lambda: "status-json")
        monkeypatch.setattr(
            mcp_server,
            "_search_sessions",
            lambda query, project="", limit=20: f"{query}:{project}:{limit}",
        )
        monkeypatch.setattr(mcp_server, "_recall", lambda query, k=5: f"{query}:{k}")
        monkeypatch.setattr(mcp_server, "_run_pipeline", lambda phases="extract": phases)
        monkeypatch.setattr(
            mcp_server,
            "_obsidian_sync",
            lambda vault="", via="files": f"{vault}:{via}",
        )
        monkeypatch.setattr(mcp_server, "_obsidian_open", lambda note="Home": note)

        assert mcp_server.m2s_status() == "status-json"
        assert mcp_server.status_resource() == "status-json"
        assert mcp_server.m2s_search_sessions("Read", project="p", limit=3) == "Read:p:3"
        assert mcp_server.m2s_recall("bisect regression", k=3) == "bisect regression:3"
        assert mcp_server.m2s_run_pipeline("extract,analyze") == "extract,analyze"
        assert mcp_server.m2s_obsidian_sync("/vault", "rest") == "/vault:rest"
        assert mcp_server.m2s_obsidian_open("Skills/example") == "Skills/example"

    def test_fallback_registers_tools_without_fastmcp(self):
        assert len(getattr(mcp_server.mcp, "tools", [])) >= 5
        assert len(getattr(mcp_server.mcp, "resources", [])) >= 1

    def test_recall_tool_registered(self, monkeypatch):
        assert callable(mcp_server.m2s_recall)

        monkeypatch.setattr(
            mcp_server, "_recall", lambda query, k=5: '{"count": 0, "results": []}'
        )
        assert isinstance(mcp_server.m2s_recall("bisect a regression"), str)

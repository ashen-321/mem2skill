"""Tests for the OpenAI Codex rollout front-end parser."""

import json
import sqlite3
from pathlib import Path

from mem2skills.adapters.codex_parser import (
    extract_codex_sessions,
    parse_rollout_file,
)

FIXTURE_DIR = Path(__file__).parent.parent / "fixtures" / "sessions" / "codex"
FIXTURE = (FIXTURE_DIR / "2026" / "07" / "01"
           / "rollout-2026-07-01T00-00-00-fixture0001.jsonl")


def test_parse_rollout_file_shell_calls_map_to_bash():
    sess = parse_rollout_file(FIXTURE)
    bash = [t for t in sess["tool_uses"] if t["tool_name"] == "Bash"]
    assert len(bash) == 2
    assert bash[0]["input_params"]["command"] == "pytest tests/ -x"
    # Exit codes recovered from paired outputs.
    assert bash[0]["success"] is False
    assert bash[1]["success"] is True


def test_parse_rollout_file_apply_patch_maps_to_edit_per_file():
    sess = parse_rollout_file(FIXTURE)
    edits = [t for t in sess["tool_uses"] if t["tool_name"] == "Edit"]
    assert [e["input_params"]["file_path"] for e in edits] == [
        "/codes/fixture-project/src/x.py",
        "/codes/fixture-project/tests/test_x.py",
    ]


def test_parse_rollout_file_messages_and_project():
    sess = parse_rollout_file(FIXTURE)
    assert sess["project_name"] == "-codes-fixture-project"
    roles = [m["role"] for m in sess["messages"]]
    assert roles == ["user", "assistant"]
    assert "run the tests" in sess["messages"][0]["content"]


def test_extract_codex_sessions_persists_rows(tmp_path):
    db_path = tmp_path / "codex.db"
    stats = extract_codex_sessions(FIXTURE_DIR, db_path)
    assert stats == {"sessions": 1, "messages": 2, "tool_uses": 4}

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT tool_name, input_params, success FROM tool_uses ORDER BY rowid"
    ).fetchall()
    assert [r["tool_name"] for r in rows] == ["Bash", "Edit", "Edit", "Bash"]
    assert json.loads(rows[0]["input_params"])["command"] == "pytest tests/ -x"
    assert rows[0]["success"] == 0 and rows[3]["success"] == 1
    session = conn.execute("SELECT project_name FROM sessions").fetchone()
    assert session["project_name"] == "-codes-fixture-project"
    conn.close()

"""Unit tests for the v0.2 episode bridge — including PII redaction.

Regression coverage for the privacy leak where `episode_writer.build_episodes`
serialized EpisodeBundles into the `episodes` table without redaction, leaking
home paths and usernames (e.g. from `ls -la` output) into bundle_json and every
downstream compiled artefact.
"""

import json

import pytest

from mem2skills.core.episode_writer import build_episodes
from mem2skills.privacy.redactor import Redactor


def _seed_session_with_pii(conn):
    """Insert one session whose tool calls contain home paths + a username."""
    conn.execute(
        "INSERT INTO sessions (session_id, project_name, file_path, file_offset, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("s-pii", "-codes-demo", "/tmp/s-pii.jsonl", 0,
         "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )
    # 3 messages so the segmenter keeps the episode (>= 3 tool calls).
    for i in range(3):
        conn.execute(
            "INSERT INTO messages (session_id, role, content, seq) VALUES (?, ?, ?, ?)",
            ("s-pii", "assistant", f"step {i}", i),
        )
    mid = conn.execute(
        "SELECT message_id FROM messages WHERE session_id='s-pii' ORDER BY seq LIMIT 1"
    ).fetchone()[0]
    # Bash `ls -la` output leaks the username twice ("alfred alfred").
    tool_rows = [
        ("Bash", json.dumps({"command": "ls -la /home/alfred/project"}),
         "-rw-r--r--. 1 alfred alfred 379531 May 14 00:00 paper.pdf", 1),
        ("Read", json.dumps({"file_path": "/home/alfred/project/main.py"}),
         "file read: /home/alfred/project/main.py", 1),
        ("Bash", json.dumps({"command": "cat /home/alfred/notes.txt"}),
         "owned by alfred alfred", 1),
    ]
    for tool, params, output, success in tool_rows:
        conn.execute(
            "INSERT INTO tool_uses (session_id, message_id, tool_name, input_params, output, success) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("s-pii", mid, tool, params, output, success),
        )
    conn.commit()


@pytest.mark.unit
class TestEpisodeWriterRedaction:
    def test_bundle_json_has_no_home_path(self, db_conn):
        _seed_session_with_pii(db_conn)
        build_episodes(db_conn, redactor=Redactor())
        rows = db_conn.execute("SELECT bundle_json FROM episodes").fetchall()
        assert rows, "expected at least one episode"
        blob = "\n".join(r[0] for r in rows)
        assert "/home/alfred/" not in blob, "home path leaked into bundle_json"

    def test_bundle_json_has_no_bare_username(self, db_conn):
        _seed_session_with_pii(db_conn)
        build_episodes(db_conn, redactor=Redactor())
        blob = "\n".join(
            r[0] for r in db_conn.execute("SELECT bundle_json FROM episodes").fetchall()
        )
        # "alfred alfred" from `ls -la` must be scrubbed.
        assert "alfred alfred" not in blob
        assert "alfred" not in blob, "username leaked in free text"

    def test_redaction_preserves_structure(self, db_conn):
        """Redaction must not break the bundle round-trip / tool sequence."""
        _seed_session_with_pii(db_conn)
        build_episodes(db_conn, redactor=Redactor())
        row = db_conn.execute("SELECT bundle_json FROM episodes LIMIT 1").fetchone()
        data = json.loads(row[0])
        tools = [tc["tool"] for tc in data["tool_calls"]]
        assert tools == ["Bash", "Read", "Bash"], "tool sequence should survive redaction"

    def test_default_redactor_is_applied(self, db_conn):
        """build_episodes must redact even when no redactor is passed."""
        _seed_session_with_pii(db_conn)
        build_episodes(db_conn)  # no redactor arg -> should default to a real one
        blob = "\n".join(
            r[0] for r in db_conn.execute("SELECT bundle_json FROM episodes").fetchall()
        )
        assert "/home/alfred/" not in blob

"""Unit tests for session extractor."""

import json
from pathlib import Path

import pytest

from mem2skills.core.extractor import SessionExtractor
from mem2skills.privacy.redactor import Redactor


@pytest.mark.unit
class TestSessionExtractor:
    """Tests for session extraction."""

    def test_extract_from_sample_session(self, db_conn, fixtures_dir, temp_dir):
        """Test extracting from sample session file."""
        # Copy fixture to temp directory to simulate projects directory
        source = fixtures_dir / "sessions" / "sample_session.jsonl"
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "session-001.jsonl"

        # Copy file
        dest.write_text(source.read_text())

        # Extract
        extractor = SessionExtractor(db_conn=db_conn, redactor=Redactor())
        stats = extractor.extract_from_directory(projects_dir)

        # Verify stats
        assert stats["sessions_processed"] == 1
        assert stats["messages_extracted"] > 0
        assert stats["tool_uses_extracted"] > 0
        assert stats["errors"] == 0

        # Verify session was stored
        cursor = db_conn.execute("SELECT COUNT(*) FROM sessions")
        assert cursor.fetchone()[0] == 1

        # Verify messages were stored
        cursor = db_conn.execute("SELECT COUNT(*) FROM messages")
        assert cursor.fetchone()[0] > 0

        # Verify tool uses were stored
        cursor = db_conn.execute("SELECT COUNT(*) FROM tool_uses")
        assert cursor.fetchone()[0] > 0

    def test_incremental_processing_skips_unchanged(self, db_conn, fixtures_dir, temp_dir):
        """Test that incremental processing skips unchanged files."""
        # Setup
        source = fixtures_dir / "sessions" / "sample_session.jsonl"
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "session-001.jsonl"
        dest.write_text(source.read_text())

        extractor = SessionExtractor(db_conn=db_conn, incremental=True)

        # First extraction
        stats1 = extractor.extract_from_directory(projects_dir)
        assert stats1["sessions_processed"] == 1

        # Second extraction (should skip)
        stats2 = extractor.extract_from_directory(projects_dir)
        assert stats2["sessions_processed"] == 0
        assert stats2["sessions_skipped"] == 1

    def test_incremental_processing_processes_new_entries(self, db_conn, fixtures_dir, temp_dir):
        """Test that incremental processing handles appended entries."""
        # Setup
        source = fixtures_dir / "sessions" / "sample_session.jsonl"
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "session-001.jsonl"

        # Write first part
        lines = source.read_text().split("\n")
        dest.write_text("\n".join(lines[:5]))

        extractor = SessionExtractor(db_conn=db_conn, incremental=True)

        # First extraction
        stats1 = extractor.extract_from_directory(projects_dir)
        messages_count_1 = stats1["messages_extracted"]

        # Append more entries
        dest.write_text("\n".join(lines))

        # Second extraction
        stats2 = extractor.extract_from_directory(projects_dir)
        assert stats2["sessions_processed"] == 1
        assert stats2["messages_extracted"] > 0

    def test_extract_tool_uses_with_results(self, db_conn, fixtures_dir, temp_dir):
        """Test that tool uses are matched with their results."""
        source = fixtures_dir / "sessions" / "sample_session.jsonl"
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "session-001.jsonl"
        dest.write_text(source.read_text())

        extractor = SessionExtractor(db_conn=db_conn)
        extractor.extract_from_directory(projects_dir)

        # Check that tool uses have outputs
        cursor = db_conn.execute(
            "SELECT tool_name, output FROM tool_uses WHERE output IS NOT NULL"
        )
        results = cursor.fetchall()

        assert len(results) > 0
        # Verify Read tool has output
        read_results = [r for r in results if r[0] == "Read"]
        assert len(read_results) > 0

    def test_secret_redaction_in_extraction(self, db_conn, fixtures_dir, temp_dir):
        """Test that secrets are redacted during extraction."""
        source = fixtures_dir / "sessions" / "session_with_secrets.jsonl"
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "session-002.jsonl"
        dest.write_text(source.read_text())

        # Extract with redaction enabled
        redactor = Redactor(redact_secrets=True)
        extractor = SessionExtractor(db_conn=db_conn, redactor=redactor)
        extractor.extract_from_directory(projects_dir)

        # Check that secrets were redacted
        cursor = db_conn.execute("SELECT output FROM tool_uses")
        outputs = [row[0] for row in cursor.fetchall() if row[0]]

        # Verify no API keys in stored data
        for output in outputs:
            assert "sk-ant-api03" not in output
            assert "secret_password" not in output

    def test_path_anonymization_in_extraction(self, db_conn, fixtures_dir, temp_dir):
        """Test that paths are anonymized during extraction."""
        source = fixtures_dir / "sessions" / "sample_session.jsonl"
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "session-001.jsonl"
        dest.write_text(source.read_text())

        redactor = Redactor(anonymize_paths=True)
        extractor = SessionExtractor(db_conn=db_conn, redactor=redactor)
        extractor.extract_from_directory(projects_dir)

        # Check that paths were anonymized
        cursor = db_conn.execute("SELECT input_params FROM tool_uses")
        inputs = [row[0] for row in cursor.fetchall() if row[0]]

        # Verify no direct usernames in paths
        for input_param in inputs:
            if "file_path" in input_param:
                assert "testuser" not in input_param
                # Should have anonymized version
                if "/home/" in input_param:
                    assert "user-" in input_param

    def test_empty_directory(self, db_conn, temp_dir):
        """Test extracting from empty directory."""
        projects_dir = temp_dir / "empty_projects"
        projects_dir.mkdir(exist_ok=True)

        extractor = SessionExtractor(db_conn=db_conn)
        stats = extractor.extract_from_directory(projects_dir)

        assert stats["sessions_processed"] == 0
        assert stats["errors"] == 0

    def test_nonexistent_directory(self, db_conn, temp_dir):
        """Test extracting from nonexistent directory."""
        projects_dir = temp_dir / "nonexistent"

        extractor = SessionExtractor(db_conn=db_conn)
        stats = extractor.extract_from_directory(projects_dir)

        assert stats["sessions_processed"] == 0

    def test_malformed_jsonl_handling(self, db_conn, temp_dir):
        """Test handling of malformed JSONL."""
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "malformed.jsonl"

        # Write malformed JSONL
        dest.write_text(
            '{"type":"user","message":{"role":"user","content":"test"}}\n'
            '{this is not valid json}\n'
            '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"response"}]}}\n'
        )

        extractor = SessionExtractor(db_conn=db_conn)
        stats = extractor.extract_from_directory(projects_dir)

        # Should process valid entries and skip malformed ones
        assert stats["sessions_processed"] == 1
        assert stats["messages_extracted"] > 0

    def test_two_pass_parsing(self, db_conn, fixtures_dir, temp_dir):
        """Test that two-pass parsing correctly matches tool results."""
        # Create a session with tool use and result
        projects_dir = temp_dir / "projects"
        projects_dir.mkdir(exist_ok=True)
        project_dir = projects_dir / "test-project"
        project_dir.mkdir(exist_ok=True)
        dest = project_dir / "session-001.jsonl"

        # Write entries with tool_use in assistant and tool_result in user
        # (Tests that two-pass correctly maps results from user entries)
        entries = [
            {"type": "user", "message": {"role": "user", "content": "test"}},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "tool_123", "name": "Read", "input": {}}
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tool_123", "content": "file contents"}
                    ],
                },
            },
        ]

        dest.write_text("\n".join(json.dumps(e) for e in entries))

        extractor = SessionExtractor(db_conn=db_conn)
        extractor.extract_from_directory(projects_dir)

        # Verify tool use has its result
        cursor = db_conn.execute("SELECT output FROM tool_uses WHERE tool_use_id = ?", ("tool_123",))
        result = cursor.fetchone()
        assert result is not None
        assert result[0] == "file contents"

"""Pytest fixtures for mem2skills tests.

Provides common test fixtures including in-memory database, config, and sample data.
"""

import sqlite3
import tempfile
from collections.abc import Generator
from pathlib import Path

import pytest

from mem2skills.config import Config
from mem2skills.db import init_database


@pytest.fixture
def temp_dir() -> Generator[Path, None, None]:
    """Provide a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def test_config(temp_dir: Path) -> Config:
    """Provide a test configuration with temporary paths."""
    config = Config()

    # Override paths to use temp directory
    config.set("paths.mem2skills_root", temp_dir)
    config.set("paths.database", temp_dir / "mem2skills.db")
    config.set("paths.staging", temp_dir / "staging")
    config.set("paths.archive", temp_dir / "archive")
    config.set("paths.claude_projects", temp_dir / "projects")
    config.set("paths.claude_skills", temp_dir / "skills")

    # Create directories
    (temp_dir / "staging").mkdir(parents=True, exist_ok=True)
    (temp_dir / "archive").mkdir(parents=True, exist_ok=True)
    (temp_dir / "projects").mkdir(parents=True, exist_ok=True)
    (temp_dir / "skills").mkdir(parents=True, exist_ok=True)

    return config


@pytest.fixture
def db_conn(test_config: Config) -> Generator[sqlite3.Connection, None, None]:
    """Provide an in-memory database connection with schema."""
    db_path = test_config.get("paths.database")
    conn = init_database(db_path)
    yield conn
    conn.close()


@pytest.fixture
def sample_session_data() -> dict:
    """Provide sample session data for testing."""
    return {
        "session_id": "test-session-001",
        "project_name": "test-project",
        "file_path": "/home/user/.claude/projects/test-project/session.jsonl",
        "model": "claude-opus-4-6",
        "git_branch": "main",
        "message_count": 10,
        "tool_use_count": 5,
    }


@pytest.fixture
def sample_tool_use_data() -> dict:
    """Provide sample tool use data for testing."""
    return {
        "tool_use_id": "toolu_001",
        "session_id": "test-session-001",
        "message_id": 1,
        "tool_name": "Read",
        "input_params": '{"file_path": "/path/to/file.py"}',
        "output": "File contents here...",
        "success": True,
    }


@pytest.fixture
def sample_pattern_data() -> dict:
    """Provide sample pattern data for testing."""
    return {
        "pattern_id": "pattern-001",
        "pattern_type": "tool_sequence",
        "description": "Read file, analyze, then edit",
        "tool_sequence": "Read → Grep → Edit",
        "context_tags": "python,refactoring",
        "frequency": 5,
        "score": 0.75,
    }


@pytest.fixture
def sample_skill_data() -> dict:
    """Provide sample skill data for testing."""
    return {
        "skill_id": "skill-001",
        "skill_name": "python-refactoring-workflow",
        "pattern_id": "pattern-001",
        "state": "staged",
        "tier": "fresh",
        "score": 0.75,
    }


@pytest.fixture
def fixtures_dir() -> Path:
    """Provide path to test fixtures directory."""
    return Path(__file__).parent / "fixtures"


@pytest.fixture
def sample_jsonl_path(fixtures_dir: Path) -> Path:
    """Provide path to sample JSONL session file."""
    return fixtures_dir / "sessions" / "sample_session.jsonl"


@pytest.fixture
def sample_memory_path(fixtures_dir: Path) -> Path:
    """Provide path to sample memory file."""
    return fixtures_dir / "memory" / "MEMORY.md"

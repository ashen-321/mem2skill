"""Data models for mem2skills entities.

These dataclasses represent the core domain objects.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class PatternType(Enum):
    """Types of patterns that can be discovered."""
    TOOL_SEQUENCE = "tool_sequence"
    ERROR_RECOVERY = "error_recovery"
    WORKFLOW = "workflow"
    FILE_ASSOCIATION = "file_association"


@dataclass
class Session:
    """Represents an agent session."""

    session_id: str
    project_name: str
    file_path: str
    file_offset: int = 0
    model: Optional[str] = None
    git_branch: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    message_count: int = 0
    tool_use_count: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)


@dataclass
class Message:
    """Represents a message within a session."""

    message_id: Optional[int]
    session_id: str
    role: str
    content: Optional[str]
    has_thinking: bool = False
    timestamp: Optional[datetime] = None


@dataclass
class ToolUse:
    """Represents a tool invocation."""

    tool_use_id: str
    session_id: str
    message_id: int
    tool_name: str
    input_params: Optional[str] = None
    output: Optional[str] = None
    success: bool = True
    timestamp: Optional[datetime] = None


@dataclass
class Pattern:
    """Represents a discovered pattern."""

    pattern_type: PatternType
    description: str
    tool_sequence: Optional[str] = None
    frequency: int = 1
    score: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)
    context_tags: Optional[List[str]] = None
    created_at: datetime = field(default_factory=datetime.now)
    last_seen: datetime = field(default_factory=datetime.now)
    id: Optional[int] = None  # Set by database


@dataclass
class Skill:
    """Represents a skill in its lifecycle."""

    skill_id: str
    skill_name: str
    pattern_id: Optional[str] = None
    state: str = "staged"  # staged, active, retired
    tier: str = "fresh"  # fresh, aging, stale
    score: float = 0.0
    install_path: Optional[str] = None
    created_at: datetime = field(default_factory=datetime.now)
    promoted_at: Optional[datetime] = None
    last_refreshed: Optional[datetime] = None
    retired_at: Optional[datetime] = None


@dataclass
class SkillUsage:
    """Tracks when skills are invoked."""

    usage_id: Optional[int]
    skill_id: str
    session_id: str
    used_at: datetime = field(default_factory=datetime.now)


@dataclass
class MemoryEntry:
    """Represents an entry from auto-memory files."""

    entry_id: Optional[int]
    project_name: str
    file_path: str
    entry_type: str  # rule, pattern, preference, reference
    content: str
    embedding_vector: Optional[bytes] = None
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)


@dataclass
class PipelineRun:
    """Tracks pipeline execution."""

    run_id: Optional[int]
    run_type: str  # extract, analyze, synthesize, update, full
    started_at: datetime = field(default_factory=datetime.now)
    completed_at: Optional[datetime] = None
    sessions_processed: int = 0
    patterns_discovered: int = 0
    skills_created: int = 0
    success: bool = True
    error_message: Optional[str] = None

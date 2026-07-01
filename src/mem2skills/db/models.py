"""Data models for mem2skills entities.

These dataclasses represent the core domain objects.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class PatternType(Enum):
    """Types of patterns that can be discovered."""
    TOOL_SEQUENCE = "tool_sequence"
    ERROR_RECOVERY = "error_recovery"
    WORKFLOW = "workflow"  # Reserved — no builder yet; planned for multi-step workflow detection
    FILE_ASSOCIATION = "file_association"
    COMMAND_PATTERN = "command_pattern"
    PREFERENCE_SIGNAL = "preference_signal"
    MEMORY_KNOWLEDGE = "memory_knowledge"


@dataclass
class Session:
    """Represents an agent session."""

    session_id: str
    project_name: str
    file_path: str
    file_offset: int = 0
    model: str | None = None
    git_branch: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    message_count: int = 0
    tool_use_count: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)


@dataclass
class Message:
    """Represents a message within a session."""

    message_id: int | None
    session_id: str
    role: str
    content: str | None
    thinking: str | None = None
    has_thinking: bool = False
    seq: int | None = None
    timestamp: datetime | None = None


@dataclass
class ToolUse:
    """Represents a tool invocation."""

    tool_use_id: str
    session_id: str
    message_id: int
    tool_name: str
    input_params: str | None = None
    output: str | None = None
    success: bool = True
    timestamp: datetime | None = None


@dataclass
class Pattern:
    """Represents a discovered pattern."""

    pattern_type: PatternType
    description: str
    tool_sequence: str | None = None
    frequency: int = 1
    score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    context_tags: list[str] | None = None
    created_at: datetime = field(default_factory=datetime.now)
    last_seen: datetime = field(default_factory=datetime.now)
    id: int | None = None  # Set by database
    name: str | None = None
    signature: str | None = None
    novelty_score: float = 0.0
    source_type: str = "session"
    status: str = "candidate"
    memory_entry_ids: list[int] | None = None


@dataclass
class Skill:
    """Represents a skill in its lifecycle (registry per §4.6.2)."""

    skill_id: str
    skill_name: str
    display_name: str | None = None
    pattern_id: str | None = None
    state: str = "staged"  # staged, active, retired
    tier: str = "fresh"  # pinned, fresh, active, aging, stale
    pinned: bool = False
    score: float = 0.0
    frequency: int = 0
    novelty_score: float = 0.0
    source_type: str = "session_pattern"  # session_pattern, memory_knowledge, merged, manual
    source_projects: list[str] | None = None
    version: int = 1
    content_hash: str | None = None
    template_content: str | None = None
    staging_path: str | None = None
    install_path: str | None = None
    allowed_tools: list[str] | None = None
    description: str | None = None
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    created_at: datetime = field(default_factory=datetime.now)
    promoted_at: datetime | None = None
    last_refreshed: datetime | None = None
    retired_at: datetime | None = None


@dataclass
class SkillUsage:
    """Tracks when skills are invoked."""

    usage_id: int | None
    skill_id: str
    session_id: str
    used_at: datetime = field(default_factory=datetime.now)


@dataclass
class MemoryEntry:
    """Represents an entry from auto-memory files."""

    entry_id: int | None
    project_name: str
    file_path: str
    entry_type: str  # rule, pattern, preference, reference
    content: str
    topic: str | None = None
    content_hash: str | None = None
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    promoted_to_pattern_id: str | None = None
    embedding_vector: bytes | None = None
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)


@dataclass
class PipelineRun:
    """Tracks pipeline execution."""

    run_id: int | None
    run_type: str  # extract, analyze, synthesize, update, full
    started_at: datetime = field(default_factory=datetime.now)
    completed_at: datetime | None = None
    status: str = "running"  # running, completed, failed
    sessions_processed: int = 0
    patterns_discovered: int = 0
    skills_created: int = 0
    skills_staged: int = 0
    skills_promoted: int = 0
    skills_decayed: int = 0
    success: bool = True
    error_message: str | None = None


@dataclass
class SkillTransition:
    """Audit log entry for skill state/tier changes."""

    transition_id: int | None
    skill_id: str
    from_state: str
    to_state: str
    from_tier: str | None = None
    to_tier: str | None = None
    reason: str | None = None
    transitioned_at: datetime = field(default_factory=datetime.now)


@dataclass
class SkillMergeProposal:
    """Proposal to merge two similar skills."""

    proposal_id: int | None
    skill_a_id: str
    skill_b_id: str
    similarity: float
    merged_skill_id: str | None = None
    status: str = "pending"  # pending, accepted, rejected
    created_at: datetime = field(default_factory=datetime.now)
    resolved_at: datetime | None = None

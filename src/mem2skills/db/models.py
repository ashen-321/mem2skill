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
    thinking: Optional[str] = None
    has_thinking: bool = False
    seq: Optional[int] = None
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
    name: Optional[str] = None
    signature: Optional[str] = None
    novelty_score: float = 0.0
    source_type: str = "session"
    status: str = "candidate"
    memory_entry_ids: Optional[List[int]] = None


@dataclass
class Skill:
    """Represents a skill in its lifecycle (registry per §4.6.2)."""

    skill_id: str
    skill_name: str
    display_name: Optional[str] = None
    pattern_id: Optional[str] = None
    state: str = "staged"  # staged, active, retired
    tier: str = "fresh"  # pinned, fresh, active, aging, stale
    pinned: bool = False
    score: float = 0.0
    frequency: int = 0
    novelty_score: float = 0.0
    source_type: str = "session_pattern"  # session_pattern, memory_knowledge, merged, manual
    source_projects: Optional[List[str]] = None
    version: int = 1
    content_hash: Optional[str] = None
    template_content: Optional[str] = None
    staging_path: Optional[str] = None
    install_path: Optional[str] = None
    allowed_tools: Optional[List[str]] = None
    description: Optional[str] = None
    first_seen: Optional[datetime] = None
    last_seen: Optional[datetime] = None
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
    topic: Optional[str] = None
    content_hash: Optional[str] = None
    first_seen: Optional[datetime] = None
    last_seen: Optional[datetime] = None
    promoted_to_pattern_id: Optional[str] = None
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
    status: str = "running"  # running, completed, failed
    sessions_processed: int = 0
    patterns_discovered: int = 0
    skills_created: int = 0
    skills_staged: int = 0
    skills_promoted: int = 0
    skills_decayed: int = 0
    success: bool = True
    error_message: Optional[str] = None


@dataclass
class SkillTransition:
    """Audit log entry for skill state/tier changes."""

    transition_id: Optional[int]
    skill_id: str
    from_state: str
    to_state: str
    from_tier: Optional[str] = None
    to_tier: Optional[str] = None
    reason: Optional[str] = None
    transitioned_at: datetime = field(default_factory=datetime.now)


@dataclass
class SkillMergeProposal:
    """Proposal to merge two similar skills."""

    proposal_id: Optional[int]
    skill_a_id: str
    skill_b_id: str
    similarity: float
    merged_skill_id: Optional[str] = None
    status: str = "pending"  # pending, accepted, rejected
    created_at: datetime = field(default_factory=datetime.now)
    resolved_at: Optional[datetime] = None

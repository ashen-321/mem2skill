"""EpisodeBundle — output of Stage 1 (Mine).

A goal-bounded slice of a session, redacted, with intent recovered and
success-signal classified.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


# Success-signal hierarchy (DESIGN.md §3.3).
# Higher precedence wins when multiple signals fire.
SUCCESS_SIGNALS = (
    "user_thanks",        # explicit user thanks/correction (highest)
    "tests_passed",
    "exit_zero",
    "no_followup",
    "unknown",            # no observable signal (lowest)
)


@dataclass
class ToolCallRecord:
    """One tool call within an episode, redacted-safe."""

    tool: str
    args: Dict[str, Any] = field(default_factory=dict)
    exit_code: Optional[int] = None
    error: Optional[str] = None
    output_excerpt: Optional[str] = None
    seq: int = 0


@dataclass
class EpisodeBundle:
    """A coherent unit of agent behaviour suitable for skill induction."""

    episode_id: str
    session_id: str
    project_name: str
    task_intent: str
    observable_outcome: str
    success_signal: str
    tool_calls: List[ToolCallRecord] = field(default_factory=list)
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.success_signal not in SUCCESS_SIGNALS:
            raise ValueError(
                f"success_signal {self.success_signal!r} not in {SUCCESS_SIGNALS}"
            )
        if not self.episode_id:
            raise ValueError("episode_id must be non-empty")
        if not self.tool_calls:
            # Per DESIGN.md §3.3: discard episodes with < 3 tool calls,
            # but allow 0 here for graceful round-trip; the segmenter enforces.
            pass

    def signal_rank(self) -> int:
        """Lower rank = stronger success signal."""
        return SUCCESS_SIGNALS.index(self.success_signal)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EpisodeBundle":
        tool_calls = [
            ToolCallRecord(**tc) if isinstance(tc, dict) else tc
            for tc in (data.get("tool_calls") or [])
        ]
        return cls(
            episode_id=data["episode_id"],
            session_id=data["session_id"],
            project_name=data.get("project_name", ""),
            task_intent=data.get("task_intent", ""),
            observable_outcome=data.get("observable_outcome", ""),
            success_signal=data.get("success_signal", "unknown"),
            tool_calls=tool_calls,
            started_at=data.get("started_at"),
            ended_at=data.get("ended_at"),
            metadata=dict(data.get("metadata") or {}),
        )


def is_success(bundle: EpisodeBundle) -> bool:
    """An episode is 'successful' if any positive signal fired."""
    return bundle.success_signal in ("user_thanks", "tests_passed", "exit_zero")


def best_signal(signals: List[str]) -> str:
    """Pick the strongest signal from a list (lowest index in SUCCESS_SIGNALS)."""
    if not signals:
        return "unknown"
    return min(signals, key=lambda s: SUCCESS_SIGNALS.index(s) if s in SUCCESS_SIGNALS else 99)

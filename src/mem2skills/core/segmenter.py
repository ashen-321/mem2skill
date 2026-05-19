"""Episode segmentation for Stage 1 (Mine).

Given an ordered stream of session events (messages + tool uses), produce
goal-bounded EpisodeBundles per DESIGN.md §3.3.

Boundary set B = {explicit user request} ∪ {compaction event} ∪
                {memory-update of type=feedback}

Rules:
  1. Episodes span [b_i, b_{i+1}).
  2. Discard episodes with < min_tool_calls tool calls or no observable outcome.
  3. success_signal priority: user_thanks > tests_passed > exit_zero > no_followup.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

from mem2skills.core.episode import EpisodeBundle, ToolCallRecord, best_signal


# ---- event model ----------------------------------------------------------

@dataclass
class SessionEvent:
    """Unified view of one timeline tick — either a message or a tool use."""

    seq: int
    kind: str                     # "user", "assistant", "tool_use", "tool_result", "memory_feedback", "compaction"
    role: Optional[str] = None
    content: Optional[str] = None
    tool_name: Optional[str] = None
    tool_args: Optional[Dict[str, Any]] = None
    output: Optional[str] = None
    exit_code: Optional[int] = None
    error: Optional[str] = None
    timestamp: Optional[str] = None


# ---- helpers --------------------------------------------------------------

_THANK_RE = re.compile(r"\b(thanks|thank you|perfect|great|awesome|nice work)\b", re.I)
_TESTS_PASS_RE = re.compile(r"\b(tests? pass(ed|ing)?|all tests pass|0 fail|passed in [\d.]+s)\b", re.I)


def _is_boundary(ev: SessionEvent) -> bool:
    """Boundary B per DESIGN.md §3.3."""
    if ev.kind == "compaction":
        return True
    if ev.kind == "memory_feedback":
        return True
    if ev.kind == "user" and ev.content and ev.content.strip():
        # Heuristic: a user message kicks off a new goal unless it's a
        # short ack ("ok", "yes"). 8 chars is a reasonable floor.
        return len(ev.content.strip()) > 8
    return False


def _classify_signal(events: Sequence[SessionEvent]) -> str:
    """Pick the strongest success signal observable in `events`."""
    signals: List[str] = []
    for ev in events:
        if ev.kind == "user" and ev.content and _THANK_RE.search(ev.content):
            signals.append("user_thanks")
        text = ev.content or ev.output or ""
        if ev.kind in ("tool_result", "assistant") and text and _TESTS_PASS_RE.search(text):
            signals.append("tests_passed")
        if ev.kind == "tool_result" and ev.exit_code == 0:
            signals.append("exit_zero")
        if ev.kind == "tool_result" and ev.error:
            # negative signal — do not push success
            pass
    # no_followup if the episode ends with a tool result and no user message after
    if not signals and events and events[-1].kind in ("tool_result", "assistant"):
        signals.append("no_followup")
    return best_signal(signals) if signals else "unknown"


def _intent_from_user_msg(events: Sequence[SessionEvent]) -> str:
    """task_intent = first user message in the window, trimmed to 280 chars."""
    for ev in events:
        if ev.kind == "user" and ev.content:
            return ev.content.strip()[:280]
    return ""


def _outcome_from_tail(events: Sequence[SessionEvent]) -> str:
    """observable_outcome = last assistant message + tool exit summary."""
    last_assistant = ""
    exits: List[str] = []
    for ev in events:
        if ev.kind == "assistant" and ev.content:
            last_assistant = ev.content.strip()[:280]
        if ev.kind == "tool_result" and ev.exit_code is not None:
            exits.append(f"{ev.tool_name or '?'}={ev.exit_code}")
    if not last_assistant and not exits:
        return ""
    return (last_assistant + (" | " + ",".join(exits[-3:]) if exits else "")).strip()


def _tool_calls(events: Sequence[SessionEvent]) -> List[ToolCallRecord]:
    """Pair tool_use with following tool_result; emit ToolCallRecords in order."""
    by_seq = sorted(events, key=lambda e: e.seq)
    records: List[ToolCallRecord] = []
    pending: Dict[int, ToolCallRecord] = {}
    for ev in by_seq:
        if ev.kind == "tool_use":
            rec = ToolCallRecord(
                tool=ev.tool_name or "",
                args=dict(ev.tool_args or {}),
                seq=ev.seq,
            )
            records.append(rec)
            pending[ev.seq] = rec
        elif ev.kind == "tool_result":
            # attach to nearest preceding tool_use for the same tool
            target: Optional[ToolCallRecord] = None
            for s in sorted(pending.keys(), reverse=True):
                if s < ev.seq:
                    target = pending.pop(s)
                    break
            if target is None and records:
                target = records[-1]
            if target is not None:
                target.exit_code = ev.exit_code
                target.error = ev.error
                if ev.output:
                    target.output_excerpt = ev.output[:2000]
    return records


# ---- public API -----------------------------------------------------------

def segment_session(
    session_id: str,
    project_name: str,
    events: Iterable[SessionEvent],
    *,
    min_tool_calls: int = 3,
) -> List[EpisodeBundle]:
    """Slice an ordered event stream into EpisodeBundles."""
    evs = sorted(events, key=lambda e: e.seq)

    # Compute boundary indices (inclusive starts).
    boundaries = [i for i, e in enumerate(evs) if _is_boundary(e)]
    if not boundaries:
        # Whole session is one episode if there are no boundary markers.
        boundaries = [0]
    elif boundaries[0] != 0:
        boundaries = [0] + boundaries

    bundles: List[EpisodeBundle] = []
    for idx, start in enumerate(boundaries):
        end = boundaries[idx + 1] if idx + 1 < len(boundaries) else len(evs)
        window = evs[start:end]
        if not window:
            continue
        calls = _tool_calls(window)
        if len(calls) < min_tool_calls:
            continue
        outcome = _outcome_from_tail(window)
        if not outcome:
            continue
        intent = _intent_from_user_msg(window)
        signal = _classify_signal(window)
        ts_start = next((e.timestamp for e in window if e.timestamp), None)
        ts_end = next((e.timestamp for e in reversed(window) if e.timestamp), None)
        ep_id = _episode_id(session_id, start, end)
        bundles.append(
            EpisodeBundle(
                episode_id=ep_id,
                session_id=session_id,
                project_name=project_name,
                task_intent=intent,
                observable_outcome=outcome,
                success_signal=signal,
                tool_calls=calls,
                started_at=ts_start,
                ended_at=ts_end,
                metadata={"window": [start, end]},
            )
        )
    return bundles


def _episode_id(session_id: str, start: int, end: int) -> str:
    h = hashlib.sha1(f"{session_id}:{start}:{end}".encode("utf-8")).hexdigest()[:16]
    return f"ep-{h}"

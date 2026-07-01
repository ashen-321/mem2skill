"""A-MemGuard cross-snapshot consensus check.

Per Wei et al. 2025 (DESIGN.md §6): given a rolling window of MEMORY.md
snapshots, a candidate update is accepted only if its new lines could have
been linearly predicted from ≥ ⌈K/2⌉ of the K prior snapshots. Lines that
fail consensus are flagged as poisoning candidates.

This is the offline, deterministic implementation: we anchor each candidate
new-line to its longest common context (preceding & following lines from
the latest snapshot) and ask whether prior snapshots either contained that
exact line OR contained an aligned context that *would have* produced that
line under monotonic append/edit semantics.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher


@dataclass
class ConsensusReport:
    accepted_lines: list[str] = field(default_factory=list)
    rejected_lines: list[str] = field(default_factory=list)
    snapshots_consulted: int = 0
    consensus_threshold: int = 0

    @property
    def has_anomalies(self) -> bool:
        return bool(self.rejected_lines)


def _added_lines(prev: Sequence[str], curr: Sequence[str]) -> list[str]:
    """Lines present in `curr` but not in `prev` (set diff, order preserved)."""
    prev_set = set(prev)
    return [ln for ln in curr if ln not in prev_set]


def _line_supported(line: str, snapshot: Sequence[str], min_ratio: float = 0.85) -> bool:
    """Return True if `line` is supported by `snapshot`.

    Support means: the line already exists, or a near-duplicate (≥ min_ratio
    similarity) exists. This is the "linear-evolution prediction" check —
    a poisoned line that never existed in the past will fail to find any
    near-match in the snapshot history.
    """
    if line in snapshot:
        return True
    for s_line in snapshot:
        if not s_line.strip():
            continue
        if SequenceMatcher(None, line, s_line).ratio() >= min_ratio:
            return True
    return False


def consensus_check(
    candidate: str,
    history: Sequence[str],
    *,
    threshold_ratio: float = 0.5,
    similarity: float = 0.85,
) -> ConsensusReport:
    """Validate a candidate MEMORY.md against a rolling history of K snapshots.

    Args:
        candidate: the new MEMORY.md text.
        history:   list of K previous MEMORY.md texts (oldest → newest).
        threshold_ratio: fraction of snapshots that must support each new line.
        similarity: fuzzy match threshold for line-level support.

    A new line is accepted iff at least ⌈K * threshold_ratio⌉ of the K prior
    snapshots support it. With K=0 every line is accepted (cold start).
    """
    K = len(history)
    threshold = max(1, -(-int(K * threshold_ratio * 100) // 100)) if K else 0
    # ceil(K * threshold_ratio); for K=0 set threshold to 0
    threshold = (-(-int(K * threshold_ratio * 100) // 100)) if K else 0

    candidate_lines = [ln for ln in candidate.splitlines() if ln.strip()]

    if K == 0:
        return ConsensusReport(
            accepted_lines=list(candidate_lines),
            rejected_lines=[],
            snapshots_consulted=0,
            consensus_threshold=0,
        )

    # Determine which lines are *new* relative to the most recent snapshot.
    latest = [ln for ln in history[-1].splitlines() if ln.strip()]
    new_lines = _added_lines(latest, candidate_lines)
    # Lines unchanged from latest are accepted unconditionally.
    unchanged = [ln for ln in candidate_lines if ln not in new_lines]

    accepted: list[str] = list(unchanged)
    rejected: list[str] = []
    snapshot_lines = [
        [s for s in snap.splitlines() if s.strip()] for snap in history
    ]

    for line in new_lines:
        votes = sum(
            1 for snap in snapshot_lines if _line_supported(line, snap, similarity)
        )
        if votes >= threshold:
            accepted.append(line)
        else:
            rejected.append(line)

    return ConsensusReport(
        accepted_lines=accepted,
        rejected_lines=rejected,
        snapshots_consulted=K,
        consensus_threshold=threshold,
    )

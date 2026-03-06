"""
Pattern analysis and discovery from session data.

Implements:
- Tool sequence mining with ISF (Inverse Session Frequency) weighting
- Error-recovery pattern detection
- Novelty filtering (exclude default behaviors)
- Composite scoring (frequency, recency, complexity, cross-project)
"""

import json
import math
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from mem2skills.db.models import Pattern, PatternType


@dataclass
class ToolSequence:
    """A sequence of tool invocations."""
    tools: Tuple[str, ...]
    session_id: str
    project: str
    timestamp: datetime

    def __hash__(self) -> int:
        return hash(self.tools)

    def __eq__(self, other) -> bool:
        if not isinstance(other, ToolSequence):
            return False
        return self.tools == other.tools


@dataclass
class ErrorRecovery:
    """An error followed by corrective actions."""
    error_tool: str
    error_output: str
    recovery_tools: Tuple[str, ...]
    session_id: str
    project: str
    timestamp: datetime
    success: bool


# Default behaviors to filter out (novelty filter)
DEFAULT_BEHAVIORS = {
    ("Read",),
    ("Read", "Edit"),
    ("Read", "Write"),
    ("Glob",),
    ("Grep",),
    ("Bash",),
    ("Read", "Read"),
    ("Glob", "Read"),
    ("Grep", "Read"),
}


class PatternAnalyzer:
    """Discovers patterns from session data with ISF weighting."""

    def __init__(
        self,
        db_path: Path,
        min_frequency: int = 3,
        min_score: float = 0.5,
        sequence_length: int = 3,
        recency_days: int = 30,
    ):
        """
        Initialize pattern analyzer.

        Args:
            db_path: Path to SQLite database
            min_frequency: Minimum occurrences for pattern to be considered
            min_score: Minimum composite score threshold
            sequence_length: Length of tool sequences to extract
            recency_days: Days for recency decay calculation
        """
        self.db_path = db_path
        self.min_frequency = min_frequency
        self.min_score = min_score
        self.sequence_length = sequence_length
        self.recency_days = recency_days

    def analyze(self, include_memory: bool = False) -> List[Pattern]:
        """
        Discover patterns from database.

        Args:
            include_memory: Whether to include memory-derived patterns

        Returns:
            List of discovered patterns with scores
        """
        with sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row

            # Extract tool sequences
            sequences = self._extract_sequences(conn)

            # Extract error-recovery patterns
            error_recoveries = self._extract_error_recoveries(conn)

            # Compute ISF weights
            total_sessions = self._count_sessions(conn)
            isf_weights = self._compute_isf(sequences, total_sessions)

            # Build patterns from sequences
            patterns = []
            patterns.extend(self._build_sequence_patterns(sequences, isf_weights, conn))
            patterns.extend(self._build_error_recovery_patterns(error_recoveries, conn))

            # Filter by score
            patterns = [p for p in patterns if p.score >= self.min_score]

            # Sort by score descending
            patterns.sort(key=lambda p: p.score, reverse=True)

            return patterns

    def _extract_sequences(self, conn: sqlite3.Connection) -> List[ToolSequence]:
        """Extract tool sequences from sessions."""
        sequences = []

        query = """
        SELECT
            s.session_id,
            s.project_name as project,
            s.created_at,
            GROUP_CONCAT(t.tool_name, '|') as tools
        FROM sessions s
        JOIN (
            SELECT * FROM tool_uses ORDER BY tool_use_id
        ) t ON t.session_id = s.session_id
        GROUP BY s.session_id
        """

        cursor = conn.execute(query)

        for row in cursor:
            session_id = row["session_id"]
            project = row["project"]
            # Parse timestamp and make timezone-aware
            timestamp = datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc)
            tools = row["tools"].split("|") if row["tools"] else []

            # Extract all n-grams of length sequence_length
            for i in range(len(tools) - self.sequence_length + 1):
                seq = tuple(tools[i:i + self.sequence_length])

                # Apply novelty filter: skip default behaviors and homogeneous sequences
                if seq in DEFAULT_BEHAVIORS:
                    continue
                if len(set(seq)) == 1:
                    continue

                sequences.append(ToolSequence(
                    tools=seq,
                    session_id=session_id,
                    project=project,
                    timestamp=timestamp,
                ))

        return sequences

    def _extract_error_recoveries(self, conn: sqlite3.Connection) -> List[ErrorRecovery]:
        """Extract error-recovery patterns."""
        recoveries = []

        query = """
        SELECT
            s.session_id,
            s.project_name as project,
            t.tool_use_id,
            t.tool_name,
            t.output,
            t.timestamp as created_at
        FROM sessions s
        JOIN tool_uses t ON t.session_id = s.session_id
        WHERE t.output LIKE '%error%'
           OR t.output LIKE '%Error%'
           OR t.output LIKE '%ERROR%'
           OR t.output LIKE '%failed%'
           OR t.output LIKE '%Failed%'
        ORDER BY s.session_id, t.tool_use_id
        """

        cursor = conn.execute(query)
        errors = list(cursor)

        # For each error, look for recovery actions
        for error_row in errors:
            session_id = error_row["session_id"]
            error_tool_id = error_row["tool_use_id"]
            error_tool = error_row["tool_name"]
            error_output = error_row["output"]
            if error_row["created_at"]:
                timestamp = datetime.fromisoformat(error_row["created_at"]).replace(tzinfo=timezone.utc)
            else:
                timestamp = datetime.now(timezone.utc)

            # Get next 3 tool uses after error
            recovery_query = """
            SELECT
                s.project_name as project,
                t.tool_name,
                t.output
            FROM tool_uses t
            JOIN sessions s ON s.session_id = t.session_id
            WHERE t.session_id = ?
              AND t.tool_use_id > ?
            ORDER BY t.tool_use_id
            LIMIT 3
            """

            recovery_cursor = conn.execute(recovery_query, (session_id, error_tool_id))
            recovery_tools_list = []
            success = False
            project = error_row["project"]

            for rec in recovery_cursor:
                project = rec["project"]
                recovery_tools_list.append(rec["tool_name"])

                # Check if recovery was successful (no more errors)
                output = rec["output"] or ""
                if "error" not in output.lower() and "failed" not in output.lower():
                    success = True

            if recovery_tools_list:
                # Skip if recovery is just retrying the same tool
                all_tools = [error_tool] + recovery_tools_list
                if len(set(all_tools)) == 1:
                    continue

                recoveries.append(ErrorRecovery(
                    error_tool=error_tool,
                    error_output=error_output[:200],  # Truncate
                    recovery_tools=tuple(recovery_tools_list),
                    session_id=session_id,
                    project=project,
                    timestamp=timestamp,
                    success=success,
                ))

        return recoveries

    def _count_sessions(self, conn: sqlite3.Connection) -> int:
        """Count total sessions."""
        cursor = conn.execute("SELECT COUNT(*) as cnt FROM sessions")
        return cursor.fetchone()["cnt"]

    def _compute_isf(
        self,
        sequences: List[ToolSequence],
        total_sessions: int
    ) -> Dict[Tuple[str, ...], float]:
        """
        Compute Inverse Session Frequency (ISF) weights.

        ISF(pattern) = log(N / df(pattern))
        where N is total sessions, df is document frequency (sessions containing pattern)
        """
        if total_sessions == 0:
            return {}

        # Count sessions per sequence
        sessions_per_seq: Dict[Tuple[str, ...], Set[str]] = defaultdict(set)
        for seq in sequences:
            sessions_per_seq[seq.tools].add(seq.session_id)

        # Compute ISF
        isf_weights = {}
        for seq_tools, session_ids in sessions_per_seq.items():
            df = len(session_ids)
            isf = math.log(total_sessions / df) if df > 0 else 0.0
            isf_weights[seq_tools] = isf

        return isf_weights

    def _build_sequence_patterns(
        self,
        sequences: List[ToolSequence],
        isf_weights: Dict[Tuple[str, ...], float],
        conn: sqlite3.Connection,
    ) -> List[Pattern]:
        """Build patterns from tool sequences with composite scoring."""
        # Group by sequence
        seq_groups: Dict[Tuple[str, ...], List[ToolSequence]] = defaultdict(list)
        for seq in sequences:
            seq_groups[seq.tools].append(seq)

        patterns = []
        now = datetime.now(timezone.utc)

        # Get max frequency for normalization
        max_freq = max((len(instances) for instances in seq_groups.values()), default=1)

        for seq_tools, instances in seq_groups.items():
            freq = len(instances)

            # Filter by minimum frequency
            if freq < self.min_frequency:
                continue

            # Get ISF weight
            isf = isf_weights.get(seq_tools, 0.0)

            # Compute recency (exponential decay)
            most_recent = max(inst.timestamp for inst in instances)
            delta_days = (now - most_recent).days
            recency = math.exp(-delta_days / self.recency_days)

            # Compute complexity (normalized by max length)
            complexity = len(seq_tools) / self.sequence_length

            # Compute cross-project presence
            projects = {inst.project for inst in instances}
            total_projects = self._count_projects(conn)
            cross_project = len(projects) / max(total_projects, 1)

            # Composite score: 40% frequency, 30% recency, 20% complexity, 10% cross-project
            norm_freq = freq / max_freq
            score = (
                0.4 * norm_freq +
                0.3 * recency +
                0.2 * complexity +
                0.1 * cross_project
            )

            # Build description
            tool_names = " → ".join(seq_tools)
            description = f"Tool sequence: {tool_names}"

            # Build context tags
            context_tags = list(projects)

            patterns.append(Pattern(
                id=None,
                pattern_type=PatternType.TOOL_SEQUENCE,
                description=description,
                tool_sequence="|".join(seq_tools),
                frequency=freq,
                score=score,
                metadata={
                    "isf": isf,
                    "recency": recency,
                    "complexity": complexity,
                    "cross_project": cross_project,
                    "projects": list(projects),
                },
                context_tags=context_tags,
                created_at=now,
                last_seen=most_recent,
            ))

        return patterns

    def _build_error_recovery_patterns(
        self,
        recoveries: List[ErrorRecovery],
        conn: sqlite3.Connection,
    ) -> List[Pattern]:
        """Build patterns from error-recovery sequences."""
        # Group by (error_tool, recovery_tools)
        recovery_groups: Dict[Tuple[str, Tuple[str, ...]], List[ErrorRecovery]] = defaultdict(list)
        for rec in recoveries:
            key = (rec.error_tool, rec.recovery_tools)
            recovery_groups[key].append(rec)

        patterns = []
        now = datetime.now(timezone.utc)

        # Get max frequency
        max_freq = max((len(instances) for instances in recovery_groups.values()), default=1)

        for (error_tool, recovery_tools), instances in recovery_groups.items():
            freq = len(instances)

            # Filter by minimum frequency
            if freq < self.min_frequency:
                continue

            # Compute success rate
            success_count = sum(1 for inst in instances if inst.success)
            success_rate = success_count / freq if freq > 0 else 0.0

            # Compute recency
            most_recent = max(inst.timestamp for inst in instances)
            delta_days = (now - most_recent).days
            recency = math.exp(-delta_days / self.recency_days)

            # Compute cross-project
            projects = {inst.project for inst in instances}
            total_projects = self._count_projects(conn)
            cross_project = len(projects) / max(total_projects, 1)

            # Composite score: emphasize success rate for error recovery
            norm_freq = freq / max_freq
            score = (
                0.3 * norm_freq +
                0.4 * success_rate +  # Higher weight on success
                0.2 * recency +
                0.1 * cross_project
            )

            # Build description
            recovery_str = " → ".join(recovery_tools)
            description = f"Error recovery: {error_tool} error → {recovery_str}"

            # Build tool sequence
            tool_sequence = f"{error_tool}|{'|'.join(recovery_tools)}"

            # Build context tags
            context_tags = list(projects)

            patterns.append(Pattern(
                id=None,
                pattern_type=PatternType.ERROR_RECOVERY,
                description=description,
                tool_sequence=tool_sequence,
                frequency=freq,
                score=score,
                metadata={
                    "success_rate": success_rate,
                    "success_count": success_count,
                    "recency": recency,
                    "cross_project": cross_project,
                    "projects": list(projects),
                },
                context_tags=context_tags,
                created_at=now,
                last_seen=most_recent,
            ))

        return patterns

    def _count_projects(self, conn: sqlite3.Connection) -> int:
        """Count unique projects."""
        cursor = conn.execute("SELECT COUNT(DISTINCT project_name) as cnt FROM sessions")
        return cursor.fetchone()["cnt"]

    def store_patterns(self, patterns: List[Pattern]) -> int:
        """
        Store discovered patterns to database.

        Args:
            patterns: List of patterns to store

        Returns:
            Number of patterns stored
        """
        import hashlib

        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()

            for pattern in patterns:
                # Generate pattern_id from tool_sequence
                pattern_id = hashlib.sha256(pattern.tool_sequence.encode()).hexdigest()[:16]

                # Check if pattern already exists
                existing = cursor.execute(
                    "SELECT pattern_id FROM patterns WHERE pattern_id = ?",
                    (pattern_id,)
                ).fetchone()

                if existing:
                    # Update existing pattern
                    cursor.execute(
                        """
                        UPDATE patterns
                        SET frequency = ?,
                            score = ?,
                            last_seen = ?,
                            updated_at = ?
                        WHERE pattern_id = ?
                        """,
                        (
                            pattern.frequency,
                            pattern.score,
                            pattern.last_seen.isoformat(),
                            datetime.now(timezone.utc).isoformat(),
                            pattern_id,
                        )
                    )
                else:
                    # Insert new pattern
                    cursor.execute(
                        """
                        INSERT INTO patterns (
                            pattern_id,
                            pattern_type,
                            description,
                            tool_sequence,
                            frequency,
                            score,
                            context_tags,
                            metadata,
                            first_seen,
                            last_seen,
                            created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pattern_id,
                            pattern.pattern_type.value,
                            pattern.description,
                            pattern.tool_sequence,
                            pattern.frequency,
                            pattern.score,
                            "|".join(pattern.context_tags) if pattern.context_tags else None,
                            json.dumps(pattern.metadata) if pattern.metadata else None,
                            pattern.created_at.isoformat(),
                            pattern.last_seen.isoformat(),
                            pattern.created_at.isoformat(),
                        )
                    )

            conn.commit()
            return len(patterns)

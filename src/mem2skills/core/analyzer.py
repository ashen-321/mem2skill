"""
Pattern analysis and discovery from session data.

Implements:
- Tool sequence mining with ISF (Inverse Session Frequency) weighting
- Error-recovery pattern detection
- Novelty filtering (exclude default behaviors)
- Composite scoring (frequency, recency, complexity, cross-project)
"""

import hashlib
import json
import math
import re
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


# Tools that are part of basic coding workflow — sequences composed
# entirely of these are not distinctive enough to become skills.
# "Read → Edit → Bash" is what every session does; it's not a skill.
BASIC_TOOLS = {
    "Read", "Edit", "Write", "Bash", "Glob", "Grep",
    "TaskUpdate", "TaskCreate", "TaskGet", "TaskList", "TaskOutput",
    "AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "ToolSearch",
}

# Error classifiers: (compiled regex, label) — first match wins
ERROR_CLASSIFIERS = [
    (re.compile(r"No such file|FileNotFoundError|ENOENT|not found|does not exist", re.I), "file-not-found"),
    (re.compile(r"ModuleNotFoundError|ImportError|Cannot find module|No module named", re.I), "import-error"),
    (re.compile(r"SyntaxError|IndentationError|unexpected token|parse error", re.I), "syntax-error"),
    (re.compile(r"FAILED|AssertionError|test.*fail|pytest.*ERROR", re.I), "test-failure"),
    (re.compile(r"PermissionError|EACCES|permission denied", re.I), "permission-error"),
    (re.compile(r"TypeError|AttributeError|NameError|KeyError", re.I), "type-error"),
    (re.compile(r"ConnectionError|timeout|ECONNREFUSED|ETIMEDOUT", re.I), "connection-error"),
    (re.compile(r"command not found|not recognized|No such command", re.I), "command-not-found"),
    (re.compile(r"merge conflict|CONFLICT|<<<<<<", re.I), "merge-conflict"),
]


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
            patterns.extend(self._build_file_association_patterns(conn))
            patterns.extend(self._build_command_patterns(conn))
            patterns.extend(self._build_preference_signal_patterns(conn))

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

            # Extract n-grams of length sequence_length
            for i in range(len(tools) - self.sequence_length + 1):
                seq = tuple(tools[i:i + self.sequence_length])

                # Filter: skip homogeneous sequences (all same tool)
                if len(set(seq)) == 1:
                    continue

                # Filter: skip sequences composed entirely of basic tools.
                # "Read → Edit → Bash" is just coding, not a distinctive skill.
                if all(t in BASIC_TOOLS for t in seq):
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

    @staticmethod
    def _classify_error(error_output: str) -> str:
        """Classify an error by matching output against known patterns."""
        if not error_output:
            return "unknown"
        for pattern, label in ERROR_CLASSIFIERS:
            if pattern.search(error_output):
                return label
        return "unknown"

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

        for seq_tools, instances in seq_groups.items():
            freq = len(instances)

            # Filter by minimum frequency
            if freq < self.min_frequency:
                continue

            # Get ISF weight
            isf = isf_weights.get(seq_tools, 0.0)

            # Compute recency (half-life decay)
            most_recent = max(inst.timestamp for inst in instances)
            delta_days = (now - most_recent).days
            recency = 0.5 ** (delta_days / self.recency_days)

            # Compute complexity (unique tools / 8)
            complexity = min(1.0, len(set(seq_tools)) / 8)

            # Compute cross-project presence (log-scaled)
            projects = {inst.project for inst in instances}
            cross_project = min(1.0, math.log2(len(projects) + 1) / math.log2(6))

            # Compute success rate from tool results
            success_rate = 1.0  # Default to 1.0 if we can't determine

            # Composite score: 35% frequency, 25% recency, 20% complexity, 10% cross-project, 10% success
            frequency_score = min(1.0, freq / (2 * self.min_frequency))
            score = (
                0.35 * frequency_score +
                0.25 * recency +
                0.20 * complexity +
                0.10 * cross_project +
                0.10 * success_rate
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
                    "frequency_score": frequency_score,
                    "recency": recency,
                    "complexity": complexity,
                    "cross_project": cross_project,
                    "success_rate": success_rate,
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

        for (error_tool, recovery_tools), instances in recovery_groups.items():
            freq = len(instances)

            # Filter by minimum frequency
            if freq < self.min_frequency:
                continue

            # Classify the error type from output samples
            error_types = Counter()
            for inst in instances:
                error_types[self._classify_error(inst.error_output)] += 1
            error_type = error_types.most_common(1)[0][0]

            # Filter: skip generic error recovery with only basic tools
            # "Read error → Read, Bash, Read" teaches nothing unless we
            # know WHAT the error was. Keep only classified errors or
            # those involving non-basic tools.
            all_tools = (error_tool,) + recovery_tools
            if error_type == "unknown" and all(t in BASIC_TOOLS for t in all_tools):
                continue

            # Compute success rate
            success_count = sum(1 for inst in instances if inst.success)
            success_rate = success_count / freq if freq > 0 else 0.0

            # Compute recency (half-life decay)
            most_recent = max(inst.timestamp for inst in instances)
            delta_days = (now - most_recent).days
            recency = 0.5 ** (delta_days / self.recency_days)

            # Compute cross-project (log-scaled)
            projects = {inst.project for inst in instances}
            cross_project = min(1.0, math.log2(len(projects) + 1) / math.log2(6))

            # Composite score: emphasize success rate for error recovery
            frequency_score = min(1.0, freq / (2 * self.min_frequency))
            score = (
                0.3 * frequency_score +
                0.4 * success_rate +  # Higher weight on success
                0.2 * recency +
                0.1 * cross_project
            )

            # Build description using classified error type
            recovery_str = " → ".join(recovery_tools)
            if error_type != "unknown":
                description = f"{error_type} recovery: {error_tool} → {recovery_str}"
            else:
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
                    "error_type": error_type,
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

    def _build_file_association_patterns(
        self,
        conn: sqlite3.Connection,
    ) -> List[Pattern]:
        """Build patterns from files that co-occur in the same session."""
        now = datetime.now(timezone.utc)

        # Query file paths from Edit/Write/Read tool uses
        query = """
        SELECT
            t.session_id,
            s.project_name as project,
            s.created_at,
            t.tool_name,
            t.input_params
        FROM tool_uses t
        JOIN sessions s ON s.session_id = t.session_id
        WHERE t.tool_name IN ('Edit', 'Write', 'Read')
          AND t.input_params IS NOT NULL
        ORDER BY t.session_id
        """

        # Group files by session
        session_files: Dict[str, Set[str]] = defaultdict(set)
        session_meta: Dict[str, Tuple[str, datetime]] = {}

        for row in conn.execute(query):
            session_id = row["session_id"]
            project = row["project"]
            timestamp = datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc)
            session_meta[session_id] = (project, timestamp)

            try:
                params = json.loads(row["input_params"])
                file_path = params.get("file_path") or params.get("path")
                if file_path:
                    session_files[session_id].add(file_path)
            except (json.JSONDecodeError, TypeError):
                continue

        # Find file pairs that co-occur in >= min_frequency sessions
        pair_sessions: Dict[Tuple[str, str], List[str]] = defaultdict(list)
        for session_id, files in session_files.items():
            sorted_files = sorted(files)
            for i in range(len(sorted_files)):
                for j in range(i + 1, len(sorted_files)):
                    pair = (sorted_files[i], sorted_files[j])
                    pair_sessions[pair].append(session_id)

        patterns = []
        for (file_a, file_b), sessions in pair_sessions.items():
            freq = len(sessions)
            if freq < self.min_frequency:
                continue

            projects = {session_meta[s][0] for s in sessions}
            most_recent = max(session_meta[s][1] for s in sessions)
            delta_days = (now - most_recent).days

            frequency_score = min(1.0, freq / (2 * self.min_frequency))
            recency = 0.5 ** (delta_days / self.recency_days)
            cross_project = min(1.0, math.log2(len(projects) + 1) / math.log2(6))

            score = (
                0.4 * frequency_score +
                0.3 * recency +
                0.3 * cross_project
            )

            tool_sequence = f"{file_a}|{file_b}"
            description = f"File association: {file_a} <-> {file_b}"

            patterns.append(Pattern(
                id=None,
                pattern_type=PatternType.FILE_ASSOCIATION,
                description=description,
                tool_sequence=tool_sequence,
                frequency=freq,
                score=score,
                metadata={
                    "file_a": file_a,
                    "file_b": file_b,
                    "frequency_score": frequency_score,
                    "recency": recency,
                    "cross_project": cross_project,
                    "projects": list(projects),
                },
                context_tags=list(projects),
                created_at=now,
                last_seen=most_recent,
            ))

        return patterns

    def _build_command_patterns(
        self,
        conn: sqlite3.Connection,
    ) -> List[Pattern]:
        """Build patterns from Bash command usage."""
        now = datetime.now(timezone.utc)

        query = """
        SELECT
            t.session_id,
            s.project_name as project,
            s.created_at,
            t.input_params
        FROM tool_uses t
        JOIN sessions s ON s.session_id = t.session_id
        WHERE t.tool_name = 'Bash'
          AND t.input_params IS NOT NULL
        """

        # Normalize commands and count
        command_sessions: Dict[str, List[Tuple[str, str, datetime]]] = defaultdict(list)
        MODULE_PREFIXES = {"python", "npm", "pip", "cargo", "go", "docker", "git"}

        for row in conn.execute(query):
            session_id = row["session_id"]
            project = row["project"]
            timestamp = datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc)

            try:
                params = json.loads(row["input_params"])
                command = params.get("command", "").strip()
                if not command:
                    continue
            except (json.JSONDecodeError, TypeError):
                continue

            # Normalize: first word, or first 2 for module commands
            parts = command.split()
            if not parts:
                continue
            if parts[0] in MODULE_PREFIXES and len(parts) >= 2:
                normalized = f"{parts[0]} {parts[1]}"
            else:
                normalized = parts[0]

            command_sessions[normalized].append((session_id, project, timestamp))

        patterns = []
        for cmd, occurrences in command_sessions.items():
            freq = len(occurrences)
            if freq < self.min_frequency:
                continue

            projects = {proj for _, proj, _ in occurrences}
            most_recent = max(ts for _, _, ts in occurrences)
            delta_days = (now - most_recent).days

            frequency_score = min(1.0, freq / (2 * self.min_frequency))
            recency = 0.5 ** (delta_days / self.recency_days)
            cross_project = min(1.0, math.log2(len(projects) + 1) / math.log2(6))

            score = (
                0.4 * frequency_score +
                0.3 * recency +
                0.3 * cross_project
            )

            description = f"Command pattern: {cmd}"

            patterns.append(Pattern(
                id=None,
                pattern_type=PatternType.COMMAND_PATTERN,
                description=description,
                tool_sequence=cmd,
                frequency=freq,
                score=score,
                metadata={
                    "command": cmd,
                    "frequency_score": frequency_score,
                    "recency": recency,
                    "cross_project": cross_project,
                    "projects": list(projects),
                },
                context_tags=list(projects),
                created_at=now,
                last_seen=most_recent,
            ))

        return patterns

    def _build_preference_signal_patterns(
        self,
        conn: sqlite3.Connection,
    ) -> List[Pattern]:
        """Build patterns from user correction/preference signals."""
        now = datetime.now(timezone.utc)

        query = """
        SELECT
            m.content,
            m.session_id,
            s.project_name as project,
            s.created_at
        FROM messages m
        JOIN sessions s ON s.session_id = m.session_id
        WHERE m.role = 'user'
          AND m.content IS NOT NULL
        """

        PREFERENCE_RE = re.compile(
            r"(?:no,?\s+use\s+.+|always\s+.+|never\s+.+|don'?t\s+use\s+.+|instead\s+of\s+.+|use\s+\S+\s+not\s+\S+)",
            re.IGNORECASE,
        )

        signal_sessions: Dict[str, List[Tuple[str, str, datetime, str]]] = defaultdict(list)

        for row in conn.execute(query):
            content = row["content"]
            session_id = row["session_id"]
            project = row["project"]
            timestamp = datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc)

            matches = PREFERENCE_RE.findall(content)
            for match in matches:
                normalized = match.strip().lower()
                signal_sessions[normalized].append((session_id, project, timestamp, content))

        patterns = []
        for signal, occurrences in signal_sessions.items():
            freq = len(occurrences)
            if freq < self.min_frequency:
                continue

            projects = {proj for _, proj, _, _ in occurrences}
            most_recent = max(ts for _, _, ts, _ in occurrences)
            delta_days = (now - most_recent).days

            frequency_score = min(1.0, freq / (2 * self.min_frequency))
            recency = 0.5 ** (delta_days / self.recency_days)
            cross_project = min(1.0, math.log2(len(projects) + 1) / math.log2(6))

            score = (
                0.4 * frequency_score +
                0.3 * recency +
                0.3 * cross_project
            )

            description = f"Preference signal: {signal}"

            patterns.append(Pattern(
                id=None,
                pattern_type=PatternType.PREFERENCE_SIGNAL,
                description=description,
                tool_sequence=signal,
                frequency=freq,
                score=score,
                metadata={
                    "signal": signal,
                    "frequency_score": frequency_score,
                    "recency": recency,
                    "cross_project": cross_project,
                    "projects": list(projects),
                },
                context_tags=list(projects),
                created_at=now,
                last_seen=most_recent,
            ))

        return patterns

    def store_patterns(self, patterns: List[Pattern]) -> int:
        """
        Store discovered patterns to database.

        Args:
            patterns: List of patterns to store

        Returns:
            Number of patterns stored
        """
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()

            for pattern in patterns:
                # Generate pattern_id and signature from tool_sequence
                seq_str = pattern.tool_sequence or pattern.description
                signature = hashlib.sha256(seq_str.encode()).hexdigest()[:16]
                pattern_id = signature

                # Check if pattern already exists (by signature)
                existing = cursor.execute(
                    "SELECT pattern_id FROM patterns WHERE signature = ?",
                    (signature,)
                ).fetchone()

                if existing:
                    # Update existing pattern
                    cursor.execute(
                        """
                        UPDATE patterns
                        SET frequency = ?,
                            score = ?,
                            last_seen = ?,
                            updated_at = ?,
                            metadata = ?
                        WHERE signature = ?
                        """,
                        (
                            pattern.frequency,
                            pattern.score,
                            pattern.last_seen.isoformat(),
                            datetime.now(timezone.utc).isoformat(),
                            json.dumps(pattern.metadata) if pattern.metadata else None,
                            signature,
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
                            signature,
                            tool_sequence,
                            frequency,
                            score,
                            context_tags,
                            metadata,
                            first_seen,
                            last_seen,
                            created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pattern_id,
                            pattern.pattern_type.value,
                            pattern.description,
                            signature,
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

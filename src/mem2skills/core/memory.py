"""Memory discovery pipeline.

Scans project memory directories for MEMORY.md and other memory files,
parses entries, classifies them, and stores with deduplication.
"""

import hashlib
import json
import logging
import math
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Keywords for classifying memory entries
_RULE_KEYWORDS = {"must", "never", "always", "require", "mandatory", "forbidden", "rule"}
_PREFERENCE_KEYWORDS = {"prefer", "use", "default", "favorite", "like", "want", "style"}
_PATTERN_KEYWORDS = {"pattern", "workflow", "sequence", "when", "approach", "technique"}


class MemoryDiscovery:
    """Discovers and stores memory entries from project memory files."""

    def __init__(self, db_conn: sqlite3.Connection):
        self.db_conn = db_conn

    def discover(self, projects_dir: Path) -> dict[str, Any]:
        """Scan project memory directories and store entries.

        Args:
            projects_dir: Path to ~/.claude/projects/

        Returns:
            Stats dict with counts.
        """
        stats = {"files_scanned": 0, "entries_found": 0, "entries_new": 0, "entries_updated": 0, "patterns_promoted": 0}

        if not projects_dir.exists():
            return stats

        # Find all memory files: */memory/*.md and */MEMORY.md
        memory_files: list[tuple[str, Path]] = []
        for project_dir in projects_dir.iterdir():
            if not project_dir.is_dir():
                continue
            project_name = project_dir.name

            # Check MEMORY.md at project root
            mem_file = project_dir / "MEMORY.md"
            if mem_file.is_file():
                memory_files.append((project_name, mem_file))

            # Check memory/ subdirectory
            mem_dir = project_dir / "memory"
            if mem_dir.is_dir():
                for md_file in mem_dir.glob("*.md"):
                    memory_files.append((project_name, md_file))

        for project_name, file_path in memory_files:
            stats["files_scanned"] += 1
            # Derive topic from filename: MEMORY.md -> None, else stem
            topic = None if file_path.name == "MEMORY.md" else file_path.stem
            entries = self._parse_memory_file(file_path)
            for entry_type, content in entries:
                stats["entries_found"] += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:32]
                result = self._deduplicate_and_store(
                    project_name, str(file_path), entry_type, content, content_hash, topic,
                )
                if result == "new":
                    stats["entries_new"] += 1
                elif result == "updated":
                    stats["entries_updated"] += 1

        self.db_conn.commit()

        stats["patterns_promoted"] = self.promote_to_patterns()

        return stats

    def _parse_memory_file(self, path: Path) -> list[tuple[str, str]]:
        """Parse a memory file into (entry_type, content) tuples.

        Splits on ## headings. Each section becomes an entry.
        The first chunk (before any ##) is included if non-trivial.
        """
        text = path.read_text(encoding="utf-8")
        sections = re.split(r'^## ', text, flags=re.MULTILINE)

        entries = []
        for i, section in enumerate(sections):
            content = section.strip()
            if not content or len(content) < 10:
                continue
            # Restore the ## prefix stripped by re.split for non-first sections
            if i > 0:
                content = f"## {content}"

            entry_type = self._classify_entry(content)
            entries.append((entry_type, content))

        return entries

    def _classify_entry(self, text: str) -> str:
        """Classify a memory entry using keyword heuristics.

        Returns one of: rule, pattern, preference, reference
        """
        lower = text.lower()
        words = set(re.findall(r'\b\w+\b', lower))

        rule_score = len(words & _RULE_KEYWORDS)
        pref_score = len(words & _PREFERENCE_KEYWORDS)
        pattern_score = len(words & _PATTERN_KEYWORDS)

        # Priority order for tie-breaking: rule > pattern > preference
        ranked = [
            (rule_score, "rule"),
            (pattern_score, "pattern"),
            (pref_score, "preference"),
        ]
        best_score, best_type = max(ranked, key=lambda x: x[0])
        if best_score == 0:
            return "reference"
        return best_type

    def _deduplicate_and_store(
        self,
        project_name: str,
        file_path: str,
        entry_type: str,
        content: str,
        content_hash: str,
        topic: str | None = None,
    ) -> str:
        """Check for existing entry by content_hash. Update or insert.

        Returns 'new', 'updated', or 'duplicate'.
        """
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

        existing = self.db_conn.execute(
            """
            SELECT entry_id
            FROM memory_entries
            WHERE content_hash = ?
              AND project_name = ?
              AND file_path = ?
              AND COALESCE(topic, '') = COALESCE(?, '')
            """,
            (content_hash, project_name, file_path, topic),
        ).fetchone()

        if existing:
            self.db_conn.execute(
                "UPDATE memory_entries SET last_seen = ?, updated_at = ? WHERE entry_id = ?",
                (now, now, existing[0]),
            )
            return "updated"

        self.db_conn.execute(
            """
            INSERT INTO memory_entries
                (project_name, file_path, topic, entry_type, content, content_hash, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (project_name, file_path, topic, entry_type, content, content_hash, now, now),
        )
        return "new"

    def promote_to_patterns(self) -> int:
        """Promote recurring memory entries to patterns (§4.5.4).

        Groups entries by entry_type and content similarity (exact content_hash dedup).
        Entries appearing across 2+ projects or 2+ times get promoted to patterns.

        Returns:
            Count of newly promoted patterns.
        """
        # Get all un-promoted memory entries
        rows = self.db_conn.execute(
            """
            SELECT entry_id, project_name, entry_type, content, content_hash
            FROM memory_entries
            WHERE promoted_to_pattern_id IS NULL
            """
        ).fetchall()

        if not rows:
            return 0

        # Group by (entry_type, content_hash) to find recurring entries
        groups: dict[tuple[str, str], list[tuple[int, str, str]]] = {}
        for entry_id, project_name, entry_type, content, content_hash in rows:
            key = (entry_type, content_hash)
            if key not in groups:
                groups[key] = []
            groups[key].append((entry_id, project_name, content))

        count = 0
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

        for (entry_type, content_hash), entries in groups.items():
            entry_count = len(entries)
            projects = {proj for _, proj, _ in entries}
            project_count = len(projects)

            # Must appear 2+ times or across 2+ projects
            if entry_count < 2 and project_count < 2:
                continue

            # Score formula from §4.5.4
            freq_score = min(1.0, entry_count / (2 * 2))
            cross_project = min(1.0, math.log2(project_count + 1) / math.log2(6))
            raw_score = 0.3 * freq_score + 0.4 * 1.0 + 0.2 * cross_project + 0.1 * 1.0
            # 1.2x boost for memory-derived patterns (curated knowledge), capped at 1.0
            score = min(1.0, 1.2 * raw_score)

            # Map entry_type to pattern_type
            pattern_type_map = {
                "rule": "workflow",
                "pattern": "workflow",
                "preference": "preference_signal",
                "reference": "memory_knowledge",
            }
            pattern_type = pattern_type_map.get(entry_type, "memory_knowledge")

            # Use first entry's content as description
            description = entries[0][2]
            entry_ids = [eid for eid, _, _ in entries]
            pattern_id = str(uuid.uuid4())
            # Generate a signature for dedup (based on content hash + entry_type)
            signature = hashlib.sha256(f"{entry_type}:{content_hash}".encode()).hexdigest()[:32]

            # Check if this signature already exists
            existing = self.db_conn.execute(
                "SELECT pattern_id FROM patterns WHERE signature = ?",
                (signature,),
            ).fetchone()

            if existing:
                # Already promoted — link entries to the existing pattern
                actual_pattern_id = existing[0]
            else:
                self.db_conn.execute(
                    """
                    INSERT INTO patterns
                        (pattern_id, pattern_type, description, frequency, score,
                         signature, tool_sequence, source_type, status,
                         first_seen, last_seen, memory_entry_ids)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'memory', 'candidate', ?, ?, ?)
                    """,
                    (
                        pattern_id, pattern_type, description, entry_count, score,
                        signature, None,  # no tool_sequence for memory patterns
                        now, now, json.dumps(entry_ids),
                    ),
                )
                actual_pattern_id = pattern_id
                count += 1

            # Update memory_entries to point to the pattern
            for entry_id, _, _ in entries:
                self.db_conn.execute(
                    "UPDATE memory_entries SET promoted_to_pattern_id = ? WHERE entry_id = ?",
                    (actual_pattern_id, entry_id),
                )
            logger.info(
                "Promoted memory entry_type='%s' to pattern %s (count=%d, projects=%d, score=%.2f)",
                entry_type, actual_pattern_id, entry_count, project_count, score,
            )

        self.db_conn.commit()
        return count

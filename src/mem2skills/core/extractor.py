"""Session extraction from JSONL files.

Two-pass parser adapted from DataClaw pattern:
1. First pass: Build tool_result lookup map
2. Second pass: Process entries and attach results to tool calls
"""

import json
import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mem2skills.db.models import Message, Session, ToolUse
from mem2skills.privacy.redactor import Redactor

logger = logging.getLogger(__name__)


class SessionExtractor:
    """Extract session data from JSONL files."""

    def __init__(
        self,
        db_conn: sqlite3.Connection,
        redactor: Redactor | None = None,
        incremental: bool = True,
        batch_size: int = 100,
    ):
        """Initialize extractor.

        Args:
            db_conn: Database connection
            redactor: Privacy redactor (created if None)
            incremental: Skip unchanged files
            batch_size: Batch size for inserts
        """
        self.db_conn = db_conn
        self.redactor = redactor or Redactor()
        self.incremental = incremental
        self.batch_size = batch_size

    def extract_from_directory(
        self,
        projects_dir: Path,
        max_sessions: int | None = None,
        since: str | None = None,
    ) -> dict[str, Any]:
        """Extract sessions from all projects in directory.

        Args:
            projects_dir: Path to Claude projects directory
            max_sessions: Maximum number of sessions to process (None = unlimited)
            since: Only process files modified after this ISO 8601 date string

        Returns:
            Statistics about extraction
        """
        stats = {
            "sessions_processed": 0,
            "sessions_skipped": 0,
            "messages_extracted": 0,
            "tool_uses_extracted": 0,
            "errors": 0,
        }

        if not projects_dir.exists():
            logger.warning(f"Projects directory not found: {projects_dir}")
            return stats

        # Find all JSONL session files
        session_files = list(projects_dir.glob("*/*.jsonl"))
        session_files.extend(projects_dir.glob("*/subagents/*.jsonl"))

        # Filter by modification time if --since specified
        if since:
            from datetime import datetime as dt
            try:
                cutoff = dt.fromisoformat(since).timestamp()
                session_files = [f for f in session_files if f.stat().st_mtime >= cutoff]
            except ValueError:
                logger.warning(f"Invalid --since date format: {since}, ignoring filter")

        logger.info(f"Found {len(session_files)} session files")

        for session_file in session_files:
            if max_sessions and stats["sessions_processed"] >= max_sessions:
                logger.info(f"Reached max_sessions limit ({max_sessions})")
                break

            try:
                if self._should_skip_file(session_file):
                    stats["sessions_skipped"] += 1
                    continue

                file_stats = self._extract_from_file(session_file)
                stats["sessions_processed"] += 1
                stats["messages_extracted"] += file_stats["messages"]
                stats["tool_uses_extracted"] += file_stats["tool_uses"]

            except Exception as e:
                logger.error(f"Error processing {session_file}: {e}", exc_info=True)
                stats["errors"] += 1

        return stats

    def _should_skip_file(self, file_path: Path) -> bool:
        """Check if file should be skipped (incremental mode).

        Uses tracked_files table for mtime/size fast-path checks.

        Args:
            file_path: Path to session file

        Returns:
            True if file should be skipped
        """
        if not self.incremental:
            return False

        file_path_str = str(file_path)
        cursor = self.db_conn.execute(
            "SELECT last_offset, last_mtime, last_size FROM tracked_files WHERE file_path = ?",
            (file_path_str,),
        )
        result = cursor.fetchone()

        if result is None:
            return False  # New file, process it

        stored_offset, stored_mtime, stored_size = result
        stat = file_path.stat()
        current_mtime = stat.st_mtime
        current_size = stat.st_size

        # Fast path: mtime and size both unchanged means no modification.
        # Use epsilon comparison for float mtime to avoid precision issues.
        if abs(current_mtime - stored_mtime) < 0.001 and current_size == stored_size:
            return True

        # Size unchanged and already fully processed — content unchanged
        if current_size == stored_size and stored_offset >= current_size:
            return True

        # Size shrank — reset offset to reprocess
        if current_size < stored_offset:
            logger.warning(
                f"File {file_path.name} shrunk ({current_size} < {stored_offset}), resetting offset"
            )
            self._update_file_offset(file_path_str, 0, current_mtime, current_size)
            return False

        # Size grew — process from last offset
        return False

    def _extract_from_file(self, file_path: Path) -> dict[str, int]:
        """Extract session data from a single JSONL file.

        Args:
            file_path: Path to JSONL file

        Returns:
            Statistics about extraction
        """
        stats = {"messages": 0, "tool_uses": 0}

        # Determine project name and session ID
        project_name = file_path.parent.parent.name if "subagents" in str(file_path) else file_path.parent.name
        session_id = file_path.stem

        logger.debug(f"Processing session {session_id} from project {project_name}")

        # Get starting offset for incremental processing
        start_offset = self._get_file_offset(file_path)

        # Two-pass parsing
        entries = list(self._read_jsonl_from_offset(file_path, start_offset))

        if not entries:
            logger.debug(f"No new entries in {file_path}")
            return stats

        # Pass 1: Build tool_result map
        tool_results = self._build_tool_result_map(entries)

        # Pass 2: Process entries
        session = self._create_or_update_session(file_path, project_name, session_id)
        messages, tool_uses = self._process_entries(entries, session, tool_results)

        # Store in database (messages first to get auto-assigned IDs)
        id_map = self._store_messages(messages)
        for tu in tool_uses:
            tu.message_id = id_map.get(tu.message_id, tu.message_id)
        self._store_tool_uses(tool_uses)

        # Update file offset in tracked_files
        stat = file_path.stat()
        self._update_file_offset(str(file_path), stat.st_size, stat.st_mtime, stat.st_size)

        stats["messages"] = len(messages)
        stats["tool_uses"] = len(tool_uses)

        return stats

    def _read_jsonl_from_offset(self, file_path: Path, offset: int) -> Iterator[dict[str, Any]]:
        """Read JSONL entries starting from offset.

        Args:
            file_path: Path to JSONL file
            offset: Byte offset to start reading

        Yields:
            Parsed JSON entries
        """
        with open(file_path, encoding="utf-8") as f:
            if offset > 0:
                f.seek(offset)
                # If we landed mid-line (file was externally modified, not just
                # appended), skip to the next complete line.
                first_char = f.read(1)
                if first_char and first_char != '{' and first_char != '\n':
                    f.readline()  # discard remainder of partial line
                elif first_char:
                    f.seek(offset)  # rewind — we were at a line boundary

            for line in f:
                line = line.strip()
                if not line:
                    continue

                try:
                    yield json.loads(line)
                except json.JSONDecodeError as e:
                    logger.warning(f"Failed to parse line in {file_path}: {e}")

    def _build_tool_result_map(self, entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Build map of tool_use_id -> result (first pass).

        Args:
            entries: JSONL entries

        Returns:
            Map of tool_use_id to result data
        """
        tool_results = {}

        for entry in entries:
            if entry.get("type") == "user":
                content = entry.get("message", {}).get("content", [])
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            tool_use_id = block.get("tool_use_id")
                            if tool_use_id:
                                raw = block.get("content", "")
                                # Content can be a list of blocks — normalize to string
                                if isinstance(raw, list):
                                    raw = "\n".join(
                                        b.get("text", "") if isinstance(b, dict) else str(b)
                                        for b in raw
                                    )
                                tool_results[tool_use_id] = {
                                    "output": raw,
                                    "success": not block.get("is_error", False),
                                }

        return tool_results

    def _process_entries(
        self,
        entries: list[dict[str, Any]],
        session: Session,
        tool_results: dict[str, dict[str, Any]],
    ) -> tuple[list[Message], list[ToolUse]]:
        """Process JSONL entries into messages and tool uses (second pass).

        Args:
            entries: JSONL entries
            session: Session object
            tool_results: Tool result map from first pass

        Returns:
            Tuple of (messages, tool_uses)
        """
        messages: list[Message] = []
        tool_uses: list[ToolUse] = []
        message_id_counter = 0  # Temporary key; real IDs assigned by AUTOINCREMENT
        seq_counter = 0

        for entry in entries:
            entry_type = entry.get("type")

            if entry_type in ("user", "assistant"):
                raw_msg = entry.get("message", {})
                msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
                role = str(msg.get("role", entry_type))
                content = self._extract_message_content(msg)

                # Redact content
                content = self.redactor.redact(content) or ""

                # Extract thinking text and check for thinking blocks
                msg_content = msg.get("content", [])
                has_thinking = False
                thinking_parts: list[str] = []
                if isinstance(msg_content, list):
                    for b in msg_content:
                        if isinstance(b, dict) and b.get("type") == "thinking":
                            has_thinking = True
                            thinking_text = b.get("thinking", "")
                            if thinking_text:
                                thinking_parts.append(thinking_text)

                thinking = "\n".join(thinking_parts) if thinking_parts else None

                message = Message(
                    message_id=message_id_counter,
                    session_id=session.session_id,
                    role=role,
                    content=content,
                    thinking=thinking,
                    has_thinking=has_thinking,
                    seq=seq_counter,
                    timestamp=entry.get("timestamp"),
                )
                seq_counter += 1

                messages.append(message)

                # Extract tool uses from assistant messages
                if entry_type == "assistant":
                    tool_uses.extend(
                        self._extract_tool_uses_from_message(
                            msg, entry, session.session_id, message_id_counter, tool_results
                        )
                    )

                message_id_counter += 1

        return messages, tool_uses

    def _extract_message_content(self, entry: dict[str, Any]) -> str:
        """Extract text content from message entry.

        Args:
            entry: Message entry

        Returns:
            Concatenated text content
        """
        content_blocks = entry.get("content", [])

        if isinstance(content_blocks, str):
            return content_blocks

        text_parts = []
        for block in content_blocks:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
            elif isinstance(block, str):
                text_parts.append(block)

        return "\n".join(text_parts)

    def _extract_tool_uses_from_message(
        self,
        msg: dict[str, Any],
        entry: dict[str, Any],
        session_id: str,
        message_id: int,
        tool_results: dict[str, dict[str, Any]],
    ) -> list[ToolUse]:
        """Extract tool uses from message content.

        Args:
            msg: The message sub-object (entry["message"])
            entry: The full JSONL entry (for timestamp)
            session_id: Session ID
            message_id: Message ID
            tool_results: Tool result map

        Returns:
            List of ToolUse objects
        """
        tool_uses: list[ToolUse] = []
        content_blocks = msg.get("content", [])

        if not isinstance(content_blocks, list):
            return tool_uses

        for block in content_blocks:
            if not isinstance(block, dict):
                continue

            if block.get("type") == "tool_use":
                tool_use_id = block.get("id")
                tool_name = block.get("name")
                if not isinstance(tool_use_id, str) or not isinstance(tool_name, str):
                    continue
                input_params = json.dumps(block.get("input", {}))

                # Get result from first pass
                result = tool_results.get(tool_use_id, {})
                output = result.get("output")
                success = bool(result.get("success", True))

                # Redact tool use data
                redacted_input, output = self.redactor.redact_tool_use(
                    tool_name, input_params, output
                )

                tool_use = ToolUse(
                    tool_use_id=tool_use_id,
                    session_id=session_id,
                    message_id=message_id,
                    tool_name=tool_name,
                    input_params=redacted_input,
                    output=output,
                    success=success,
                    timestamp=entry.get("timestamp"),
                )

                tool_uses.append(tool_use)

        return tool_uses

    def _create_or_update_session(self, file_path: Path, project_name: str, session_id: str) -> Session:
        """Create or update session record.

        Args:
            file_path: Path to session file
            project_name: Project name
            session_id: Session ID

        Returns:
            Session object
        """
        # Anonymize file path
        file_path_str = self.redactor.anonymize_path(str(file_path))

        cursor = self.db_conn.execute(
            "SELECT * FROM sessions WHERE session_id = ?",
            (session_id,),
        )
        existing = cursor.fetchone()

        if existing:
            # Update existing session
            self.db_conn.execute(
                "UPDATE sessions SET updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
                (session_id,),
            )
            self.db_conn.commit()
        else:
            # Create new session
            self.db_conn.execute(
                """
                INSERT INTO sessions (session_id, project_name, file_path, file_offset)
                VALUES (?, ?, ?, 0)
                """,
                (session_id, project_name, file_path_str),
            )
            self.db_conn.commit()

        return Session(
            session_id=session_id,
            project_name=project_name,
            file_path=file_path_str or "",
        )

    def _store_messages(self, messages: list[Message]) -> dict[int, int]:
        """Store messages in database, letting SQLite assign IDs via AUTOINCREMENT.

        Args:
            messages: List of messages

        Returns:
            Mapping of old (pre-computed) message_id to actual DB-assigned message_id
        """
        id_map: dict[int, int] = {}
        if not messages:
            return id_map

        for m in messages:
            cursor = self.db_conn.execute(
                """
                INSERT OR IGNORE INTO messages (session_id, role, content, thinking, has_thinking, seq, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (m.session_id, m.role, m.content, m.thinking, 1 if m.has_thinking else 0, m.seq, m.timestamp),
            )
            assigned_id = cursor.lastrowid or 0
            # INSERT OR IGNORE returns lastrowid=0 on conflict — look up existing ID
            if assigned_id == 0 and m.seq is not None:
                row = self.db_conn.execute(
                    "SELECT message_id FROM messages WHERE session_id = ? AND seq = ?",
                    (m.session_id, m.seq),
                ).fetchone()
                if row:
                    assigned_id = row[0]
            if m.message_id is not None:
                id_map[m.message_id] = assigned_id

        self.db_conn.commit()
        return id_map

    def _store_tool_uses(self, tool_uses: list[ToolUse]) -> None:
        """Store tool uses in database.

        Args:
            tool_uses: List of tool uses
        """
        if not tool_uses:
            return

        self.db_conn.executemany(
            """
            INSERT OR IGNORE INTO tool_uses (tool_use_id, session_id, message_id, tool_name,
                                 input_params, output, success, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    t.tool_use_id,
                    t.session_id,
                    t.message_id,
                    t.tool_name,
                    t.input_params,
                    t.output,
                    1 if t.success else 0,
                    t.timestamp,
                )
                for t in tool_uses
            ],
        )
        self.db_conn.commit()

    def _get_file_offset(self, file_path: Path) -> int:
        """Get stored file offset for incremental processing.

        Args:
            file_path: Path to session file

        Returns:
            Stored offset in bytes
        """
        cursor = self.db_conn.execute(
            "SELECT last_offset FROM tracked_files WHERE file_path = ?",
            (str(file_path),),
        )
        result = cursor.fetchone()
        return result[0] if result else 0

    def _update_file_offset(
        self, file_path_str: str, offset: int,
        mtime: float | None = None, size: int | None = None,
    ) -> None:
        """Update stored file offset in tracked_files.

        Args:
            file_path_str: File path string
            offset: New offset
            mtime: File modification time (uses 0.0 if None)
            size: File size (uses offset if None)
        """
        self.db_conn.execute(
            """
            INSERT OR REPLACE INTO tracked_files (file_path, last_offset, last_mtime, last_size)
            VALUES (?, ?, ?, ?)
            """,
            (file_path_str, offset, mtime or 0.0, size if size is not None else offset),
        )
        self.db_conn.commit()

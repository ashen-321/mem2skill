"""Skill synthesis from discovered patterns.

Converts high-scoring patterns into SKILL.md files using Jinja2 templates.
Manages staging, registration, and promotion lifecycle.
"""

import hashlib
import json
import logging
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from jinja2 import Environment, FileSystemLoader, PackageLoader

from mem2skills.config import Config

logger = logging.getLogger(__name__)

# Built-in templates directory
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

# Common multi-word command patterns
MODULE_COMMANDS = {"python -m", "python3 -m", "npm run", "npx", "docker compose", "cargo"}


class SkillSynthesizer:
    """Generates SKILL.md files from discovered patterns."""

    def __init__(
        self,
        db_path: Path,
        staging_dir: Path,
        skills_dir: Path,
        config: Config,
    ):
        self.db_path = db_path
        self.staging_dir = staging_dir
        self.skills_dir = skills_dir
        self.auto_promote_threshold = config.get(
            "synthesis.auto_promote_threshold", 0.85
        )
        self.max_active_skills = config.get(
            "synthesis.max_active_skills", 20
        )

        # Set up Jinja2 environment
        template_dir = config.get("synthesis.template_dir")
        if template_dir and Path(template_dir).is_dir():
            loader = FileSystemLoader(str(template_dir))
        else:
            loader = FileSystemLoader(str(_TEMPLATES_DIR))
        self.jinja_env = Environment(loader=loader, keep_trailing_newline=True)

    def synthesize(self, min_score: float = 0.0) -> Dict[str, Any]:
        """Generate SKILL.md files from patterns that don't already have skills.

        Args:
            min_score: Minimum pattern score to consider.

        Returns:
            Stats dict with counts of created, skipped, auto-promoted.
        """
        stats = {"created": 0, "skipped": 0, "auto_promoted": 0, "errors": 0, "preferences_routed": 0}

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row

            # Get patterns without existing skills
            rows = conn.execute(
                """
                SELECT p.pattern_id, p.pattern_type, p.description,
                       p.tool_sequence, p.context_tags, p.frequency, p.score,
                       p.metadata, p.first_seen, p.last_seen, p.source_type
                FROM patterns p
                LEFT JOIN skills s ON s.pattern_id = p.pattern_id
                WHERE s.skill_id IS NULL
                  AND p.score >= ?
                ORDER BY p.score DESC
                """,
                (min_score,),
            ).fetchall()

            for row in rows:
                pattern = dict(row)
                try:
                    # Route preference signals to memory, not skills
                    if pattern["pattern_type"] == "preference_signal":
                        self._route_preferences_to_memory(pattern)
                        stats["preferences_routed"] += 1
                        continue

                    skill_name = self._generate_skill_name(pattern)
                    content = self._render_skill_md(skill_name, pattern)
                    self._write_to_staging(skill_name, content)
                    self._register_skill(conn, skill_name, pattern, content)
                    stats["created"] += 1

                    # Auto-promote high-scoring patterns (with cap guard)
                    if pattern["score"] >= self.auto_promote_threshold:
                        if self._can_promote(conn, pattern["score"]):
                            self._promote_skill(conn, skill_name)
                            stats["auto_promoted"] += 1

                except Exception:
                    logger.exception("Failed to synthesize skill for pattern %s", pattern["pattern_id"])
                    stats["errors"] += 1

            conn.commit()

        return stats

    def promote(self, skill_name: str) -> str:
        """Promote a staged skill to active by installing to skills_dir.

        Args:
            skill_name: Name of the skill to promote.

        Returns:
            Install path.

        Raises:
            FileNotFoundError: If staged skill doesn't exist.
            ValueError: If skill is not in staged state.
        """
        staged_path = self.staging_dir / skill_name / "SKILL.md"
        if not staged_path.exists():
            raise FileNotFoundError(f"Staged skill not found: {staged_path}")

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT state FROM skills WHERE skill_name = ?", (skill_name,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Skill '{skill_name}' not found in database")
            if row["state"] not in ("staged",):
                raise ValueError(
                    f"Skill '{skill_name}' is {row['state']}, not staged"
                )

            install_path = self._promote_skill(conn, skill_name)
            conn.commit()

        return install_path

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _can_promote(self, conn: sqlite3.Connection, new_score: float) -> bool:
        """Check if there's room to promote, or if eviction is justified.

        Returns True if under the cap, or if the new skill's score exceeds
        the lowest non-pinned active skill's score.
        """
        cursor = conn.execute(
            "SELECT COUNT(*) as cnt FROM skills WHERE state = 'active'"
        )
        active_count = cursor.fetchone()["cnt"]
        if active_count < self.max_active_skills:
            return True

        # At cap — only promote if new score > lowest existing score
        lowest = conn.execute(
            "SELECT score FROM skills WHERE state = 'active' AND pinned = 0 ORDER BY score ASC LIMIT 1"
        ).fetchone()
        if lowest is None:
            return False  # All pinned, can't evict
        return new_score > lowest["score"]

    def _generate_skill_name(self, pattern: Dict[str, Any]) -> str:
        """Generate kebab-case skill name from pattern.

        Tool sequence "Read|Grep|Edit" → "read-grep-edit"
        Error recovery "Bash|Read|Edit" → "bash-error-read-edit-recovery"
        File association "/path/foo.py|/path/bar.py" → "foo-bar-coedits"
        Command pattern "pytest" → "pytest-cmd"
        """
        import re as _re

        tool_seq = pattern.get("tool_sequence", "") or ""
        ptype = pattern["pattern_type"]

        if ptype == "error_recovery":
            tools = [t.lower() for t in tool_seq.split("|") if t]
            if tools:
                name = f"{tools[0]}-error-{'-'.join(tools[1:])}-recovery"
            else:
                name = "unknown-error-recovery"
        elif ptype == "file_association":
            # tool_sequence contains file paths — use basenames only
            parts = tool_seq.split("|")
            basenames = []
            for p in parts:
                p = p.strip()
                if p:
                    # Extract filename without extension
                    base = Path(p).stem if "/" in p or "\\" in p else p
                    basenames.append(base.lower())
            name = "-".join(basenames[:3]) + "-coedits" if basenames else "file-coedits"
        elif ptype == "command_pattern":
            # tool_sequence is a command like "pytest" or "npm run"
            cmd = tool_seq.strip().split()[0] if tool_seq.strip() else "unknown"
            name = f"{cmd.lower()}-cmd"
        elif ptype == "preference_signal":
            # Use first few words of the signal
            words = _re.findall(r'[a-z0-9]+', tool_seq.lower())[:3]
            name = "-".join(words) + "-pref" if words else "unknown-pref"
        else:
            tools = [t.lower() for t in tool_seq.split("|") if t]
            name = "-".join(tools) if tools else "unknown-sequence"

        # Sanitize: remove path separators and non-slug characters
        name = _re.sub(r'[^a-z0-9-]', '-', name)
        name = _re.sub(r'-+', '-', name).strip('-')

        # Truncate to 30 chars on a word boundary
        if len(name) > 30:
            name = name[:30].rsplit("-", 1)[0]

        return name or "unknown-pattern"

    def _render_skill_md(self, skill_name: str, pattern: Dict[str, Any]) -> str:
        """Render a SKILL.md from the appropriate Jinja2 template."""
        allowed_tools = self._infer_allowed_tools(pattern)
        tools = (pattern.get("tool_sequence") or "").split("|")
        projects = (pattern.get("context_tags") or "").split("|")
        projects = [p for p in projects if p]

        # Common template variables
        common = dict(
            skill_name=skill_name,
            description=pattern["description"],
            allowed_tools=allowed_tools,
            score=pattern["score"],
            frequency=pattern["frequency"],
            project_count=len(projects),
            projects=projects,
            pattern_id=pattern["pattern_id"],
            last_seen=pattern.get("last_seen", ""),
        )

        ptype = pattern["pattern_type"]

        if ptype == "error_recovery":
            template = self.jinja_env.get_template("error_recovery.md.j2")
            error_tool = tools[0] if tools else "Unknown"
            recovery_tools = tools[1:] if len(tools) > 1 else tools
            return template.render(
                **common,
                error_tool=error_tool,
                recovery_steps=list(enumerate(recovery_tools, 1)),
                success_rate=self._get_metadata_field(pattern, "success_rate", 0.0),
            )
        elif ptype == "command_pattern":
            template = self.jinja_env.get_template("command_reference.md.j2")
            commands = self._get_metadata_field(pattern, "commands", [])
            # commands may be list of strings or list of [cmd, count] pairs
            cmd_pairs = []
            for c in commands:
                if isinstance(c, (list, tuple)) and len(c) >= 2:
                    cmd_pairs.append((c[0], c[1]))
                else:
                    cmd_pairs.append((str(c), 1))
            return template.render(**common, commands=cmd_pairs)
        elif ptype == "file_association":
            template = self.jinja_env.get_template("file_association.md.j2")
            files = self._get_metadata_field(pattern, "files", [])
            return template.render(**common, files=files)
        else:
            template = self.jinja_env.get_template("tool_sequence.md.j2")
            return template.render(
                **common,
                steps=list(enumerate(tools, 1)),
            )

    def _get_metadata_field(self, pattern: Dict[str, Any], field: str, default: Any = None) -> Any:
        """Extract a field from the pattern's stored metadata JSON."""
        raw = pattern.get("metadata")
        if not raw:
            return default
        try:
            meta = json.loads(raw) if isinstance(raw, str) else raw
            return meta.get(field, default)
        except (json.JSONDecodeError, TypeError):
            return default

    def _infer_allowed_tools(self, pattern: Dict[str, Any]) -> List[str]:
        """Extract unique tool names with smart Bash scope parsing."""
        tool_seq = pattern.get("tool_sequence") or ""
        seen = set()
        result = []
        for t in tool_seq.split("|"):
            t = t.strip()
            if not t:
                continue
            if t == "Bash":
                # Try to get scoped Bash permission from metadata
                bash_scope = self._get_bash_scope(pattern)
                tool_entry = f"Bash({bash_scope})" if bash_scope else "Bash"
            else:
                tool_entry = t
            if tool_entry not in seen:
                seen.add(tool_entry)
                result.append(tool_entry)
        return result

    def _get_bash_scope(self, pattern: Dict[str, Any]) -> Optional[str]:
        """Extract Bash scope from pattern metadata commands."""
        commands = self._get_metadata_field(pattern, "commands", [])
        if not commands:
            return None
        # Use first distinctive command
        for cmd in commands:
            scope = self._parse_bash_scope(cmd)
            if scope:
                return scope
        return None

    @staticmethod
    def _parse_bash_scope(cmd: str) -> Optional[str]:
        """Extract scoped Bash permission from a command string."""
        parts = cmd.split()
        if not parts:
            return None
        # Handle module-style: "python -m pytest ..." -> "python -m pytest *"
        if len(parts) >= 3 and f"{parts[0]} {parts[1]}" in MODULE_COMMANDS:
            return f"{parts[0]} {parts[1]} {parts[2]} *"
        if len(parts) >= 2 and f"{parts[0]} {parts[1]}" in MODULE_COMMANDS:
            return f"{parts[0]} {parts[1]} *" if len(parts) == 2 else f"{parts[0]} {parts[1]} {parts[2]} *"
        # Skip overly broad interpreters
        if parts[0] in ("python", "python3", "node", "ruby", "perl", "sh", "bash"):
            return None
        return f"{parts[0]} *"

    def _route_preferences_to_memory(self, pattern: Dict[str, Any]) -> None:
        """Route preference_signal patterns to memory instead of skills.

        Writes to memory/preferences-m2s.md topic file and adds a reference
        line to MEMORY.md if not already present.
        """
        projects = [p for p in (pattern.get("context_tags") or "").split("|") if p]
        if not projects:
            return

        claude_projects_dir = Path("~/.claude/projects").expanduser()
        description = pattern.get("description", "")

        for project in projects:
            project_dir = claude_projects_dir / project
            if not project_dir.is_dir():
                continue

            # Write to memory/preferences-m2s.md
            mem_dir = project_dir / "memory"
            mem_dir.mkdir(parents=True, exist_ok=True)
            pref_file = mem_dir / "preferences-m2s.md"

            entry = f"- {description} (score: {pattern.get('score', 0):.2f})\n"

            # Append if not already present
            existing = pref_file.read_text() if pref_file.exists() else ""
            if description not in existing:
                with open(pref_file, "a") as f:
                    if not existing:
                        f.write("# Auto-detected Preferences (mem2skills)\n\n")
                    f.write(entry)

            # Add reference in MEMORY.md if not present
            memory_md = project_dir / "MEMORY.md"
            mem_content = memory_md.read_text() if memory_md.exists() else ""
            ref_line = "[preferences-m2s](memory/preferences-m2s.md)"
            if ref_line not in mem_content:
                with open(memory_md, "a") as f:
                    if not mem_content:
                        f.write("# Memory\n\n")
                    f.write(f"\n- {ref_line}\n")

    def _write_to_staging(self, skill_name: str, content: str) -> Path:
        """Write SKILL.md to staging directory."""
        skill_dir = self.staging_dir / skill_name
        skill_dir.mkdir(parents=True, exist_ok=True)
        path = skill_dir / "SKILL.md"
        path.write_text(content)
        return path

    def _register_skill(
        self,
        conn: sqlite3.Connection,
        skill_name: str,
        pattern: Dict[str, Any],
        content: str,
    ) -> None:
        """Insert skill record into the skills table."""
        skill_id = hashlib.sha256(pattern["pattern_id"].encode()).hexdigest()[:16]
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        allowed_tools = self._infer_allowed_tools(pattern)
        projects = [p for p in (pattern.get("context_tags") or "").split("|") if p]
        staging_path = str(self.staging_dir / skill_name / "SKILL.md")
        display_name = skill_name.replace("-", " ").title()
        conn.execute(
            """
            INSERT OR IGNORE INTO skills
                (skill_id, skill_name, display_name, pattern_id, state, tier, score,
                 frequency, source_type, source_projects, content_hash, template_content,
                 staging_path, allowed_tools, description, first_seen, last_seen, created_at)
            VALUES (?, ?, ?, ?, 'staged', 'fresh', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                skill_id, skill_name, display_name, pattern["pattern_id"],
                pattern["score"], pattern.get("frequency", 1),
                pattern.get("source_type", "session_pattern"),
                json.dumps(projects),
                content_hash, content, staging_path,
                json.dumps(allowed_tools),
                pattern.get("description", ""),
                pattern.get("first_seen", now),
                pattern.get("last_seen", now),
                now,
            ),
        )

    def _promote_skill(self, conn: sqlite3.Connection, skill_name: str) -> str:
        """Copy skill from staging to skills_dir and update DB state."""
        staged_path = self.staging_dir / skill_name / "SKILL.md"
        install_dir = self.skills_dir / skill_name
        install_dir.mkdir(parents=True, exist_ok=True)
        install_path = install_dir / "SKILL.md"
        shutil.copy2(staged_path, install_path)

        content_hash = hashlib.sha256(install_path.read_bytes()).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            UPDATE skills
            SET state = 'active', install_path = ?, promoted_at = ?, content_hash = ?
            WHERE skill_name = ?
            """,
            (str(install_path), now, content_hash, skill_name),
        )
        return str(install_path)

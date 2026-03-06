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
            "synthesis.auto_promote_threshold", 0.7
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
        stats = {"created": 0, "skipped": 0, "auto_promoted": 0, "errors": 0}

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row

            # Get patterns without existing skills
            rows = conn.execute(
                """
                SELECT p.pattern_id, p.pattern_type, p.description,
                       p.tool_sequence, p.context_tags, p.frequency, p.score,
                       p.metadata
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
                    skill_name = self._generate_skill_name(pattern)
                    content = self._render_skill_md(skill_name, pattern)
                    self._write_to_staging(skill_name, content)
                    self._register_skill(conn, skill_name, pattern, content)
                    stats["created"] += 1

                    # Auto-promote high-scoring patterns
                    if pattern["score"] >= self.auto_promote_threshold:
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

    def _generate_skill_name(self, pattern: Dict[str, Any]) -> str:
        """Generate kebab-case skill name from pattern.

        Tool sequence "Read|Grep|Edit" → "read-grep-edit"
        Error recovery "Bash|Read|Edit" → "bash-error-read-edit-recovery"
        """
        tool_seq = pattern.get("tool_sequence", "") or ""
        tools = [t.lower() for t in tool_seq.split("|") if t]

        if pattern["pattern_type"] == "error_recovery":
            # error_tool is first, recovery tools follow
            if tools:
                name = f"{tools[0]}-error-{'-'.join(tools[1:])}-recovery"
            else:
                name = "unknown-error-recovery"
        else:
            name = "-".join(tools) if tools else "unknown-sequence"

        # Truncate to 30 chars on a word boundary
        if len(name) > 30:
            name = name[:30].rsplit("-", 1)[0]

        return name

    def _render_skill_md(self, skill_name: str, pattern: Dict[str, Any]) -> str:
        """Render a SKILL.md from the appropriate Jinja2 template."""
        allowed_tools = self._infer_allowed_tools(pattern)
        tools = (pattern.get("tool_sequence") or "").split("|")
        projects = (pattern.get("context_tags") or "").split("|")
        projects = [p for p in projects if p]

        if pattern["pattern_type"] == "error_recovery":
            template = self.jinja_env.get_template("error_recovery.md.j2")
            error_tool = tools[0] if tools else "Unknown"
            recovery_tools = tools[1:] if len(tools) > 1 else tools
            return template.render(
                skill_name=skill_name,
                description=pattern["description"],
                allowed_tools=allowed_tools,
                score=pattern["score"],
                frequency=pattern["frequency"],
                error_tool=error_tool,
                recovery_steps=list(enumerate(recovery_tools, 1)),
                success_rate=self._get_metadata_field(pattern, "success_rate", 0.0),
                project_count=len(projects),
                projects=projects,
            )
        else:
            template = self.jinja_env.get_template("tool_sequence.md.j2")
            return template.render(
                skill_name=skill_name,
                description=pattern["description"],
                allowed_tools=allowed_tools,
                score=pattern["score"],
                frequency=pattern["frequency"],
                steps=list(enumerate(tools, 1)),
                project_count=len(projects),
                projects=projects,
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
        """Extract unique tool names from tool_sequence field."""
        tool_seq = pattern.get("tool_sequence") or ""
        seen = set()
        result = []
        for t in tool_seq.split("|"):
            t = t.strip()
            if t and t not in seen:
                seen.add(t)
                result.append(t)
        return result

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
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT OR IGNORE INTO skills
                (skill_id, skill_name, pattern_id, state, tier, score, created_at)
            VALUES (?, ?, ?, 'staged', 'fresh', ?, ?)
            """,
            (skill_id, skill_name, pattern["pattern_id"], pattern["score"], now),
        )

    def _promote_skill(self, conn: sqlite3.Connection, skill_name: str) -> str:
        """Copy skill from staging to skills_dir and update DB state."""
        staged_path = self.staging_dir / skill_name / "SKILL.md"
        install_dir = self.skills_dir / skill_name
        install_dir.mkdir(parents=True, exist_ok=True)
        install_path = install_dir / "SKILL.md"
        shutil.copy2(staged_path, install_path)

        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            UPDATE skills
            SET state = 'active', install_path = ?, promoted_at = ?
            WHERE skill_name = ?
            """,
            (str(install_path), now, skill_name),
        )
        return str(install_path)

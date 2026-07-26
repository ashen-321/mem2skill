"""Skill synthesis from discovered patterns.

Converts high-scoring patterns into SKILL.md files using Jinja2 templates.
Manages staging, registration, and promotion lifecycle.
"""

import hashlib
import json
import logging
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

from mem2skills.config import Config
from mem2skills.core.skill_value import pattern_is_low_value
from mem2skills.db.queries import log_skill_transition

logger = logging.getLogger(__name__)

# Built-in templates directory
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

# Common multi-word command patterns
MODULE_COMMANDS = {"python -m", "python3 -m", "npm run", "docker compose"}

# Semantic mapping: tool name → (action, reasoning, capability, verification)
TOOL_SEMANTICS = {
    "Agent": (
        "Delegate complex subtask to specialized subagent",
        "Break down the problem — identify which aspect requires focused exploration or parallel execution",
        "orchestration",
        "Subagent returned actionable results",
    ),
    "WebFetch": (
        "Retrieve and parse content from a URL",
        "Identify what external information is needed and which source is authoritative",
        "research",
        "Retrieved content is relevant and parseable",
    ),
    "WebSearch": (
        "Search the web for relevant information",
        "Formulate a precise search query targeting the knowledge gap",
        "research",
        "Search results contain actionable information",
    ),
    "NotebookEdit": (
        "Modify or execute Jupyter notebook cells",
        "Determine which cells need changes and what output to expect",
        "analysis",
        "Notebook cells execute without errors",
    ),
    "Read": (
        "Analyze file contents for understanding or context",
        "Identify which files contain the information needed for the next decision",
        "processing",
        "Extracted the required information from the file",
    ),
    "Edit": (
        "Apply targeted modification to existing code",
        "Determine the minimal change needed — avoid unnecessary modifications",
        "processing",
        "Edit applied correctly without breaking surrounding code",
    ),
    "Write": (
        "Create a new file with generated content",
        "Determine the appropriate path, format, and content structure",
        "processing",
        "File created with correct content and permissions",
    ),
    "Bash": (
        "Execute a system command for building, testing, or inspection",
        "Choose the right command and flags — consider side effects",
        "execution",
        "Command completed with expected exit code and output",
    ),
    "Glob": (
        "Search for files matching a pattern",
        "Construct a pattern that captures relevant files without false positives",
        "discovery",
        "Found the expected files",
    ),
    "Grep": (
        "Search file contents for specific patterns",
        "Define a search pattern that precisely targets the code or text needed",
        "discovery",
        "Located relevant matches",
    ),
    "TaskCreate": (
        "Create a tracked background task for parallel execution",
        "Identify independent work items that can run concurrently",
        "orchestration",
        "Task created and running",
    ),
    "TaskGet": (
        "Check status of a background task",
        "Determine if dependent work can proceed based on task state",
        "orchestration",
        "Task status retrieved successfully",
    ),
    "TaskOutput": (
        "Retrieve results from a completed background task",
        "Integrate subtask results into the main workflow",
        "orchestration",
        "Output contains the expected results",
    ),
    "ToolSearch": (
        "Discover available MCP tools and capabilities",
        "Determine which specialized tools might solve the current problem",
        "discovery",
        "Found relevant tools to proceed",
    ),
    "EnterPlanMode": (
        "Switch to planning mode for structured problem decomposition",
        "Complex task requires upfront planning before implementation",
        "reasoning",
        "Plan created with clear steps and success criteria",
    ),
    "ExitPlanMode": (
        "Transition from planning to execution",
        "Plan is complete and ready for implementation",
        "reasoning",
        "Plan approved and execution can begin",
    ),
}

# Error-type-specific diagnostic hints
ERROR_DIAGNOSTICS = {
    "test-failure": "Check if failure is in test logic or production code",
    "import-error": "Verify the module is installed and the import path is correct",
    "syntax-error": "Locate the exact line and character causing the parse failure",
    "file-not-found": "Verify the expected path exists and check for typos or moved files",
    "type-error": "Check variable types and function signatures at the call site",
    "permission-error": "Check file/directory permissions and current user context",
    "connection-error": "Verify the service is running and the endpoint is reachable",
    "command-not-found": "Check if the tool is installed and on PATH",
    "merge-conflict": "Identify conflicting changes and determine the correct resolution",
}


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
        # Default off: skills land in staging and require explicit
        # `m2s promote <name>` confirmation. Set to true in config to
        # restore the legacy auto-install behaviour.
        self.auto_promote_enabled = bool(
            config.get("synthesis.auto_promote", False)
        )
        self.max_active_skills = config.get(
            "synthesis.max_active_skills", 20
        )
        self.max_description_chars = config.get(
            "synthesis.max_description_chars", 16000
        )
        # Near-duplicate suppression uses the same threshold as the updater's
        # post-mint merge pass, so duplicates are never created in the first place.
        self.merge_threshold = config.get(
            "lifecycle.merge_similarity_threshold", 0.8
        )
        self.claude_projects_dir = Path(
            config.get("paths.claude_projects", "~/.claude/projects")
        ).expanduser()

        # Set up Jinja2 environment
        template_dir = config.get("synthesis.template_dir")
        if template_dir and Path(template_dir).is_dir():
            loader = FileSystemLoader(str(template_dir))
        else:
            loader = FileSystemLoader(str(_TEMPLATES_DIR))
        self.jinja_env = Environment(loader=loader, keep_trailing_newline=True)

    def synthesize(self, min_score: float = 0.0) -> dict[str, Any]:
        """Generate SKILL.md files from patterns that don't already have skills.

        Args:
            min_score: Minimum pattern score to consider.

        Returns:
            Stats dict with counts of created, skipped, auto-promoted.
        """
        stats = {"created": 0, "skipped": 0, "auto_promoted": 0, "errors": 0, "preferences_routed": 0}

        with closing(sqlite3.connect(self.db_path)) as conn:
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

                    # Triviality gate — stored patterns may predate the
                    # analyzer's value filters (e.g. legacy `ls`/`git status`
                    # command patterns, same-project file co-edits). Never
                    # mint skills from them.
                    if pattern_is_low_value(
                        pattern["pattern_type"],
                        pattern.get("tool_sequence"),
                        self._parse_metadata(pattern),
                    ):
                        logger.debug(
                            "Skipping low-value pattern %s (%s)",
                            pattern["pattern_id"], pattern["description"],
                        )
                        stats["skipped"] += 1
                        continue

                    # Near-duplicate gate — a pattern covering (almost) the
                    # same tool set as a live skill would only be merged away
                    # later by the updater, so never mint it.
                    if self._is_near_duplicate(conn, pattern):
                        stats["skipped"] += 1
                        continue

                    skill_name = self._dedupe_skill_name(
                        conn, self._generate_skill_name(pattern), pattern["pattern_id"]
                    )
                    content = self._render_skill_md(skill_name, pattern)

                    # Enforce Claude Code's skill description budget
                    if len(content) > self.max_description_chars:
                        logger.warning(
                            "Skill %s exceeds %d char budget (%d chars), truncating",
                            skill_name, self.max_description_chars, len(content),
                        )
                        content = self._truncate_skill_content(content, self.max_description_chars)

                    self._write_to_staging(skill_name, content)
                    if self._register_skill(conn, skill_name, pattern, content):
                        stats["created"] += 1
                    else:
                        stats["skipped"] += 1
                        continue

                    # Auto-promote high-scoring patterns (with cap guard).
                    # Off by default — the user reviews staged skills with
                    # `m2s list` and installs with `m2s promote <name>`.
                    if (
                        self.auto_promote_enabled
                        and pattern["score"] >= self.auto_promote_threshold
                    ):
                        if self._can_promote(conn, pattern["score"]):
                            self._promote_skill(conn, skill_name)
                            stats["auto_promoted"] += 1

                except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
                    logger.exception("Failed to synthesize skill for pattern %s: %s", pattern["pattern_id"], exc)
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

        with closing(sqlite3.connect(self.db_path)) as conn:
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
        return new_score > float(lowest["score"] or 0.0)

    def _is_near_duplicate(self, conn: sqlite3.Connection, pattern: dict[str, Any]) -> bool:
        """True if a non-retired skill already covers this pattern's tool set."""
        from mem2skills.core.updater import SkillUpdater

        tools = [t for t in (pattern.get("tool_sequence") or "").split("|") if t]
        if not tools:
            return False
        rows = conn.execute(
            """
            SELECT s.skill_name, p.tool_sequence
            FROM skills s JOIN patterns p ON p.pattern_id = s.pattern_id
            WHERE s.state != 'retired' AND p.tool_sequence IS NOT NULL
            """
        ).fetchall()
        for row in rows:
            existing = [t for t in row["tool_sequence"].split("|") if t]
            sim = SkillUpdater._jaccard_similarity(tools, existing)
            if sim > self.merge_threshold:
                logger.info(
                    "Skipping near-duplicate pattern %s (similarity=%.2f with '%s')",
                    pattern["pattern_id"], sim, row["skill_name"],
                )
                return True
        return False

    def _generate_skill_name(self, pattern: dict[str, Any]) -> str:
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
            # Use classified error type for meaningful naming
            error_type = self._get_metadata_field(pattern, "error_type", "unknown")
            tools = [t.lower() for t in tool_seq.split("|") if t]
            error_tool = tools[0] if tools else "unknown"
            if error_type != "unknown":
                name = f"{error_type}-{error_tool}-recovery"
            elif tools:
                name = f"{error_tool}-error-recovery"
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
            # For tool sequences, highlight the distinctive (non-basic) tools
            from mem2skills.core.analyzer import BASIC_TOOLS
            tools = [t for t in tool_seq.split("|") if t]
            distinctive = [t.lower() for t in tools if t not in BASIC_TOOLS]
            if distinctive:
                name = "-".join(distinctive) + "-workflow"
            else:
                name = "-".join(t.lower() for t in tools) if tools else "unknown-sequence"

        # Sanitize: remove path separators and non-slug characters
        name = _re.sub(r'[^a-z0-9-]', '-', name)
        name = _re.sub(r'-+', '-', name).strip('-')

        # Truncate to 30 chars on a word boundary
        if len(name) > 30:
            name = name[:30].rsplit("-", 1)[0]

        return name or "unknown-pattern"

    def _dedupe_skill_name(
        self, conn: sqlite3.Connection, base_name: str, pattern_id: str
    ) -> str:
        """Return a skill name that will not overwrite an existing staged skill."""
        candidates = [base_name]
        for n in (4, 6, 8):
            candidates.append(f"{base_name}-{pattern_id[:n].lower()}")
        for candidate in candidates:
            exists = conn.execute(
                "SELECT 1 FROM skills WHERE skill_name = ? LIMIT 1", (candidate,)
            ).fetchone()
            if exists is None and not (self.staging_dir / candidate).exists():
                return candidate

        i = 2
        while True:
            candidate = f"{base_name}-{i}"
            exists = conn.execute(
                "SELECT 1 FROM skills WHERE skill_name = ? LIMIT 1", (candidate,)
            ).fetchone()
            if exists is None and not (self.staging_dir / candidate).exists():
                return candidate
            i += 1

    # ------------------------------------------------------------------
    # Process code / capabilities / reasoning generation
    # ------------------------------------------------------------------

    @staticmethod
    def _generate_process_code(pattern: dict[str, Any]) -> str:
        """Generate a structured process code like WF-A3F2."""
        ptype = pattern["pattern_type"]
        prefix = {"tool_sequence": "WF", "error_recovery": "ER",
                  "command_pattern": "CR", "file_association": "FA",
                  "preference_signal": "PS"}.get(ptype, "SK")
        suffix = pattern["pattern_id"][:4].upper()
        return f"{prefix}-{suffix}"

    @staticmethod
    def _classify_intent(tools: list[str]) -> str:
        """Classify workflow intent from the tools used."""
        tool_set = set(tools)
        if any(t.startswith("mcp__") for t in tool_set):
            return "mcp-integration"
        if "NotebookEdit" in tool_set:
            return "notebook-analysis"
        if {"WebFetch", "WebSearch"} & tool_set:
            return "research-and-integration"
        if "Agent" in tool_set and {"TaskCreate", "TaskGet", "TaskOutput"} & tool_set:
            return "parallel-task-orchestration"
        if "Agent" in tool_set:
            return "subagent-orchestration"
        return "automated-workflow"

    @staticmethod
    def _compute_capabilities(tools: list[str]) -> list[str]:
        """Compute capability tags from tools used."""
        caps = {"reasoning", "self-learning"}
        for tool in tools:
            if tool.startswith("mcp__"):
                caps.add("integration")
            else:
                sem = TOOL_SEMANTICS.get(tool)
                caps.add(sem[2] if sem else "processing")
        return sorted(caps)

    @staticmethod
    def _build_process_steps(tools: list[str]) -> list[dict[str, str]]:
        """Convert tool list to semantic process steps."""
        steps = []
        for i, tool in enumerate(tools, 1):
            if tool.startswith("mcp__"):
                parts = tool.split("__")
                server = parts[1] if len(parts) > 1 else "unknown"
                action_name = parts[-1] if len(parts) > 2 else tool
                sem = (
                    f"Call {server} MCP server: {action_name}",
                    f"Leverage {server} integration for specialized operation",
                    "integration",
                    f"{server} call returned expected results",
                )
            else:
                sem = TOOL_SEMANTICS.get(tool, (
                    f"Use {tool}",
                    f"Apply {tool} for this step",
                    "processing",
                    f"{tool} completed successfully",
                ))
            steps.append({
                "code": f"P{i}",
                "name": sem[0],
                "tool": tool,
                "action": sem[0],
                "reasoning": sem[1],
                "verification": sem[3],
            })
        return steps

    @staticmethod
    def _build_trigger_conditions(tools: list[str], intent: str, pattern: dict[str, Any]) -> list[str]:
        """Generate trigger conditions for when to activate this skill."""
        conditions = []
        tool_set = set(tools)
        if "Agent" in tool_set:
            conditions.append("Task requires delegation to a specialized subagent")
        if {"WebFetch", "WebSearch"} & tool_set:
            conditions.append("External information retrieval is needed")
        if "NotebookEdit" in tool_set:
            conditions.append("Jupyter notebook modification or analysis is required")
        if any(t.startswith("mcp__") for t in tool_set):
            servers = {t.split("__")[1] for t in tool_set if t.startswith("mcp__") and len(t.split("__")) > 1}
            conditions.append(f"Integration with {', '.join(sorted(servers))} service(s) is needed")
        if {"TaskCreate", "TaskGet", "TaskOutput"} & tool_set:
            conditions.append("Multiple independent subtasks can be parallelized")
        desc = pattern.get("description", "")
        if desc:
            conditions.append(f"Workflow matches: {desc}")
        if not conditions:
            conditions.append(f"Task requires: {', '.join(tools)}")
        return conditions

    @staticmethod
    def _build_reasoning_guidelines(tools: list[str], intent: str) -> list[str]:
        """Generate reasoning guidelines for the skill."""
        guidelines = [
            "Assess whether this workflow fits the current task before starting",
            "Verify prerequisites: required files exist, services are available",
        ]
        tool_set = set(tools)
        if "Agent" in tool_set:
            guidelines.append("Define clear success criteria for each subagent before delegation")
        if {"WebFetch", "WebSearch"} & tool_set:
            guidelines.append("Validate external data before integrating into the workflow")
        if intent == "parallel-task-orchestration":
            guidelines.append("Identify dependencies between tasks — only parallelize truly independent work")
        guidelines.append("If any step fails, diagnose before retrying — do not blindly repeat")
        guidelines.append("After completion, verify the end-to-end outcome matches the original goal")
        return guidelines

    @staticmethod
    def _build_verification_checks(tools: list[str]) -> list[str]:
        """Generate verification checklist."""
        checks = ["Primary goal achieved"]
        tool_set = set(tools)
        if {"Edit", "Write"} & tool_set:
            checks.append("Modified files are syntactically valid")
        if "Bash" in tool_set:
            checks.append("All commands exited cleanly (exit code 0)")
        if "Agent" in tool_set:
            checks.append("Subagent results integrated correctly")
        checks.append("No unintended side effects introduced")
        return checks

    @staticmethod
    def _build_diagnostic_steps(error_type: str, error_tool: str) -> list[str]:
        """Generate diagnostic reasoning steps for error recovery."""
        steps = [
            f"Classify the error — confirm this is a {error_type}",
            f"Examine the {error_tool} output for specific error details",
            "Identify the root cause — distinguish between symptom and underlying issue",
        ]
        hint = ERROR_DIAGNOSTICS.get(error_type)
        if hint:
            steps.append(hint)
        steps.append("Assess scope — is this isolated or does it affect multiple components?")
        return steps

    # ------------------------------------------------------------------
    # Skill rendering
    # ------------------------------------------------------------------

    def _render_skill_md(self, skill_name: str, pattern: dict[str, Any]) -> str:
        """Render a SKILL.md from the appropriate Jinja2 template."""
        allowed_tools = self._infer_allowed_tools(pattern)
        tools = [t for t in (pattern.get("tool_sequence") or "").split("|") if t]
        projects = [p for p in (pattern.get("context_tags") or "").split("|") if p]

        process_code = self._generate_process_code(pattern)
        intent = self._classify_intent(tools)
        capabilities = self._compute_capabilities(tools)

        # Common template variables
        common = {
            "skill_name": skill_name,
            "description": pattern["description"],
            "allowed_tools": allowed_tools,
            "score": pattern["score"],
            "frequency": pattern["frequency"],
            "project_count": len(projects),
            "projects": projects,
            "pattern_id": pattern["pattern_id"],
            "last_seen": pattern.get("last_seen", ""),
            "process_code": process_code,
            "intent": intent,
            "capabilities": capabilities,
        }

        ptype = pattern["pattern_type"]

        if ptype == "error_recovery":
            template = self.jinja_env.get_template("error_recovery.md.j2")
            error_tool = tools[0] if tools else "Unknown"
            recovery_tools = tools[1:] if len(tools) > 1 else tools
            error_type = self._get_metadata_field(pattern, "error_type", "unknown")
            success_rate = self._get_metadata_field(pattern, "success_rate", 0.0)
            return template.render(
                **common,
                error_tool=error_tool,
                error_type=error_type,
                recovery_process_steps=self._build_process_steps(recovery_tools),
                diagnostic_steps=self._build_diagnostic_steps(error_type, error_tool),
                verification_checks=["Original operation succeeds on retry",
                                     "No new errors introduced",
                                     "Root cause addressed, not just symptoms"],
                success_rate=success_rate,
            )
        elif ptype == "command_pattern":
            template = self.jinja_env.get_template("command_reference.md.j2")
            commands = self._get_metadata_field(pattern, "commands", [])
            cmd_pairs = []
            for c in commands:
                if isinstance(c, (list, tuple)) and len(c) >= 2:
                    cmd_pairs.append((c[0], c[1]))
                else:
                    cmd_pairs.append((str(c), 1))
            return template.render(
                **common,
                commands=cmd_pairs,
                trigger_conditions=[f"Task involves `{pattern.get('tool_sequence', '')}`",
                                    "Command-line execution is part of the workflow"],
                reasoning_guidelines=["Verify command flags are appropriate for the current context",
                                      "Check for destructive flags before execution",
                                      "Validate output matches expectations after each run"],
            )
        elif ptype == "file_association":
            template = self.jinja_env.get_template("file_association.md.j2")
            files = self._get_metadata_field(pattern, "files", [])
            return template.render(
                **common,
                files=files,
                reasoning_guidelines=["When modifying one file, check if associated files need updates",
                                      "Validate consistency across associated files after changes",
                                      "Consider the dependency direction between files"],
            )
        else:
            template = self.jinja_env.get_template("tool_sequence.md.j2")
            return template.render(
                **common,
                process_steps=self._build_process_steps(tools),
                trigger_conditions=self._build_trigger_conditions(tools, intent, pattern),
                reasoning_guidelines=self._build_reasoning_guidelines(tools, intent),
                verification_checks=self._build_verification_checks(tools),
                success_rate=self._get_metadata_field(pattern, "success_rate", 1.0),
            )

    @staticmethod
    def _parse_metadata(pattern: dict[str, Any]) -> dict[str, Any]:
        """Parse the pattern's stored metadata JSON into a dict."""
        raw = pattern.get("metadata")
        if not raw:
            return {}
        try:
            meta = json.loads(raw) if isinstance(raw, str) else raw
            return meta if isinstance(meta, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}

    def _get_metadata_field(self, pattern: dict[str, Any], field: str, default: Any = None) -> Any:
        """Extract a field from the pattern's stored metadata JSON."""
        meta = self._parse_metadata(pattern)
        return meta.get(field, default) if meta else default

    def _infer_allowed_tools(self, pattern: dict[str, Any]) -> list[str]:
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

    def _get_bash_scope(self, pattern: dict[str, Any]) -> str | None:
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
    def _parse_bash_scope(cmd: str) -> str | None:
        """Extract scoped Bash permission from a command string."""
        parts = cmd.split()
        if not parts:
            return None
        # Handle module-style: "python -m pytest ..." -> "python -m pytest *"
        if len(parts) >= 2 and f"{parts[0]} {parts[1]}" in MODULE_COMMANDS:
            if len(parts) >= 3:
                return f"{parts[0]} {parts[1]} {parts[2]} *"
            return f"{parts[0]} {parts[1]} *"
        # Skip overly broad interpreters
        if parts[0] in ("python", "python3", "node", "ruby", "perl", "sh", "bash"):
            return None
        return f"{parts[0]} *"

    def _route_preferences_to_memory(self, pattern: dict[str, Any]) -> None:
        """Route preference_signal patterns to memory instead of skills.

        Writes to memory/preferences-m2s.md topic file and adds a reference
        line to MEMORY.md if not already present.
        """
        projects = [p for p in (pattern.get("context_tags") or "").split("|") if p]
        if not projects:
            return

        description = pattern.get("description", "")

        for project in projects:
            project_dir = (self.claude_projects_dir / project).resolve()
            # Prevent path traversal outside projects dir
            try:
                project_dir.relative_to(self.claude_projects_dir.resolve())
            except ValueError:
                continue
            if not project_dir.is_dir():
                continue

            try:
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
            except OSError as e:
                logger.warning("Failed to route preference to %s: %s", project, e)

    @staticmethod
    def _truncate_skill_content(content: str, max_chars: int) -> str:
        """Truncate skill content at a section boundary, preserving YAML frontmatter."""
        # Always preserve YAML frontmatter (between --- delimiters)
        frontmatter_end = 0
        if content.startswith("---"):
            second_fence = content.find("---", 3)
            if second_fence != -1:
                frontmatter_end = second_fence + 3
                # If frontmatter alone exceeds budget, return just frontmatter
                if frontmatter_end >= max_chars:
                    return content[:frontmatter_end]

        # Find the last section heading (## ) that fits within the budget
        truncated = content[:max_chars]
        last_heading = truncated.rfind("\n## ")
        if last_heading > frontmatter_end:
            return content[:last_heading].rstrip()

        # No heading found — cut at last paragraph break
        last_blank = truncated.rfind("\n\n")
        if last_blank > frontmatter_end:
            return content[:last_blank].rstrip()

        # Fallback: hard cut (preserves frontmatter at minimum)
        return truncated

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
        pattern: dict[str, Any],
        content: str,
    ) -> bool:
        """Insert skill record into the skills table."""
        skill_id = hashlib.sha256(pattern["pattern_id"].encode()).hexdigest()[:16]
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        allowed_tools = self._infer_allowed_tools(pattern)
        projects = [p for p in (pattern.get("context_tags") or "").split("|") if p]
        staging_path = str(self.staging_dir / skill_name / "SKILL.md")
        display_name = skill_name.replace("-", " ").title()
        cursor = conn.execute(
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
        if cursor.rowcount == 0:
            logger.warning(
                "Skill name '%s' already exists (collision from pattern %s), skipped registration",
                skill_name, pattern["pattern_id"],
            )
            return False
        log_skill_transition(
            conn,
            skill_id=skill_id,
            from_state="new",
            to_state="staged",
            to_tier="fresh",
            reason=f"synthesized from {pattern.get('pattern_type', 'pattern')}",
        )
        return True

    def _promote_skill(self, conn: sqlite3.Connection, skill_name: str) -> str:
        """Copy skill from staging to skills_dir and update DB state."""
        staged_path = self.staging_dir / skill_name / "SKILL.md"
        install_dir = self.skills_dir / skill_name
        install_dir.mkdir(parents=True, exist_ok=True)
        install_path = install_dir / "SKILL.md"
        shutil.copy2(staged_path, install_path)

        content_hash = hashlib.sha256(install_path.read_bytes()).hexdigest()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        row = conn.execute(
            "SELECT skill_id, state, tier FROM skills WHERE skill_name = ?",
            (skill_name,),
        ).fetchone()
        conn.execute(
            """
            UPDATE skills
            SET state = 'active', install_path = ?, promoted_at = ?, content_hash = ?,
                valid_from = ?
            WHERE skill_name = ?
            """,
            (str(install_path), now, content_hash, now, skill_name),
        )
        if row is not None:
            log_skill_transition(
                conn,
                skill_id=row["skill_id"],
                from_state=row["state"],
                to_state="active",
                from_tier=row["tier"],
                to_tier=row["tier"],
                reason="promoted: installed to skills directory",
            )
        return str(install_path)

"""Skill lifecycle engine: decay, refresh, merge, retire.

Manages the full lifecycle of skills after synthesis:
- Detect user edits to installed skills (auto-pin)
- Refresh skills matched by recent patterns
- Compute decay tiers based on time since last refresh
- Auto-retire stale low-scoring skills
- Enforce max active skills limit
- Detect merge candidates via Jaccard similarity
- Check context budget (16K char limit)
"""

import hashlib
import logging
import re
import shutil
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem2skills.config import Config
from mem2skills.core.evidence import has_evidence_columns, wilson_lower_bound
from mem2skills.db.queries import log_skill_transition

logger = logging.getLogger(__name__)


def _utcnow_iso() -> str:
    """Return current UTC time as naive ISO string (no +00:00 suffix).

    SQLite datetime() returns naive strings like '2026-03-11 00:00:00'.
    Using the same format ensures correct comparisons in WHERE clauses.
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


class SkillUpdater:
    """Orchestrates skill lifecycle updates."""

    def __init__(
        self,
        db_path: Path,
        skills_dir: Path,
        archive_dir: Path,
        config: Config,
    ):
        self.db_path = db_path
        self.skills_dir = skills_dir
        self.archive_dir = archive_dir
        self.fresh_days = config.get("lifecycle.fresh_days", 30)
        self.aging_days = config.get("lifecycle.aging_days", 90)
        self.stale_days = config.get("lifecycle.stale_days", 180)
        self.merge_threshold = config.get("lifecycle.merge_similarity_threshold", 0.8)
        self.max_active = config.get("synthesis.max_active_skills", 20)
        self.max_description_chars = config.get("synthesis.max_description_chars", 16000)
        self.auto_merge = config.get("lifecycle.auto_merge", True)
        self.auto_retire_score = config.get("lifecycle.auto_retire_score", 0.3)
        self.learning_enabled = bool(config.get("learning.enabled", False))
        self.min_success_rate = float(config.get("learning.min_success_rate", 0.5))
        self.staging_dir = Path(config.get("paths.staging", "~/.claude/mem2skills/staging")).expanduser()

    def update(self) -> dict[str, Any]:
        """Run full lifecycle update. Returns stats dict."""
        stats = {
            "user_edits_detected": 0,
            "refreshed": 0,
            "tier_changes": 0,
            "low_value_retired": 0,
            "auto_retired": 0,
            "evicted": 0,
            "merge_proposals": 0,
            "merged": 0,
            "budget_warning": False,
            "regeneration_needed": 0,
        }

        self._regeneration_count = 0

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            stats["user_edits_detected"] = self._detect_user_edits(conn)
            stats["low_value_retired"] = self._retire_low_value(conn)
            stats["refreshed"] = self._refresh_skills(conn)
            stats["tier_changes"] = self._compute_decay_tiers(conn)
            stats["auto_retired"] = self._auto_retire(conn)
            stats["evicted"] = self._enforce_max_skills(conn)
            stats["merge_proposals"] = self._detect_merges(conn)
            if self.auto_merge:
                stats["merged"] = self._execute_merges(conn)
            stats["budget_warning"] = self._check_context_budget(conn)
            conn.commit()

        stats["regeneration_needed"] = self._regeneration_count
        return stats

    def retire_skill(self, skill_name: str) -> None:
        """Retire a skill by name: archive the file and update DB."""
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT skill_id, state, tier, install_path FROM skills WHERE skill_name = ?",
                (skill_name,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Skill '{skill_name}' not found")
            if row["state"] == "retired":
                raise ValueError(f"Skill '{skill_name}' is already retired")

            # Archive the installed file if it exists
            if row["install_path"]:
                self._archive_skill_file(row["install_path"], skill_name)

            now = _utcnow_iso()
            self._log_transition(
                conn, row["skill_id"], row["state"], "retired",
                row["tier"], row["tier"], "manual retirement",
            )
            conn.execute(
                "UPDATE skills SET state = 'retired', retired_at = ?, valid_to = ? "
                "WHERE skill_name = ?",
                (now, now, skill_name),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Internal lifecycle steps
    # ------------------------------------------------------------------

    def _detect_user_edits(self, conn: sqlite3.Connection) -> int:
        """Re-hash installed SKILL.md files. Auto-pin if content changed."""
        count = 0
        rows = conn.execute(
            "SELECT skill_id, skill_name, install_path, content_hash, pinned "
            "FROM skills WHERE state = 'active' AND install_path IS NOT NULL"
        ).fetchall()

        for row in rows:
            path = Path(row["install_path"])
            if not path.exists():
                continue
            current_hash = self._hash_file(path)
            stored_hash = row["content_hash"]
            if stored_hash and current_hash != stored_hash:
                # User edited the file — auto-pin
                conn.execute(
                    "UPDATE skills SET pinned = 1, content_hash = ? WHERE skill_id = ?",
                    (current_hash, row["skill_id"]),
                )
                logger.info("Auto-pinned skill '%s' (user edit detected)", row["skill_name"])
                count += 1
        return count

    def _retire_low_value(self, conn: sqlite3.Connection) -> int:
        """Retire unpinned skills whose source pattern is low-value.

        Skills minted before the triviality gates existed (e.g. `ls-cmd`,
        `git-status`-style command skills, same-project file co-edits) are
        archived and retired with an audit trail. Runs after user-edit
        detection so freshly auto-pinned skills are protected.
        """
        import json as _json

        from mem2skills.core.skill_value import pattern_is_low_value

        rows = conn.execute(
            """
            SELECT s.skill_id, s.skill_name, s.state, s.tier, s.install_path,
                   s.description AS skill_description,
                   p.pattern_type, p.tool_sequence, p.metadata
            FROM skills s
            LEFT JOIN patterns p ON p.pattern_id = s.pattern_id
            WHERE s.state IN ('active', 'staged') AND s.pinned = 0
            """
        ).fetchall()

        now = _utcnow_iso()
        count = 0
        for row in rows:
            try:
                meta = _json.loads(row["metadata"]) if row["metadata"] else {}
            except (_json.JSONDecodeError, TypeError):
                meta = {}
            ptype, tool_seq = row["pattern_type"], row["tool_sequence"]
            if ptype is None:
                # Orphaned skill (pattern row gone) — recover type + sequence
                # from the synthesizer's description format so legacy trivial
                # skills can't hide behind a deleted pattern.
                ptype, tool_seq = self._parse_skill_description(row["skill_description"])
                if ptype is None:
                    continue
            if not pattern_is_low_value(ptype, tool_seq, meta):
                continue

            if row["install_path"]:
                self._archive_skill_file(row["install_path"], row["skill_name"])
            self._log_transition(
                conn, row["skill_id"], row["state"], "retired",
                row["tier"], row["tier"],
                "retired: low-value pattern (triviality gate)",
            )
            conn.execute(
                "UPDATE skills SET state = 'retired', retired_at = ?, valid_to = ? "
                "WHERE skill_id = ?",
                (now, now, row["skill_id"]),
            )
            count += 1
            logger.info(
                "Retired low-value skill '%s' (%s)",
                row["skill_name"], ptype,
            )
        return count

    @staticmethod
    def _parse_skill_description(description: str | None) -> tuple[str | None, str | None]:
        """Recover (pattern_type, tool_sequence) from a synthesized skill's
        description (e.g. "Tool sequence: Read → Edit → Bash",
        "Command pattern: ls"). Returns (None, None) when unrecognized."""
        if not description:
            return None, None
        d = description.strip()
        if d.startswith("Tool sequence:"):
            tools = [t.strip() for t in d.split(":", 1)[1].split("→") if t.strip()]
            return "tool_sequence", "|".join(tools)
        if d.startswith("Command pattern:"):
            return "command_pattern", d.split(":", 1)[1].strip()
        return None, None

    def _refresh_skills(self, conn: sqlite3.Connection) -> int:
        """Match recent patterns to existing skills. Bump tier to fresh.

        Also checks if patterns have evolved (tool_sequence changed)
        and flags skills for regeneration.
        """
        now = _utcnow_iso()
        # Find active skills whose pattern was recently seen
        cursor = conn.execute(
            """
            SELECT s.skill_id, s.tier, s.template_content, p.last_seen, p.tool_sequence
            FROM skills s
            JOIN patterns p ON s.pattern_id = p.pattern_id
            WHERE s.state = 'active'
              AND p.last_seen > datetime('now', ? || ' days')
            """,
            (f"-{self.fresh_days}",),
        )
        count = 0
        for row in cursor.fetchall():
            if row["tier"] != "fresh":
                self._log_transition(
                    conn, row["skill_id"], "active", "active",
                    row["tier"], "fresh", "pattern recently seen",
                )
                conn.execute(
                    "UPDATE skills SET tier = 'fresh', last_refreshed = ? WHERE skill_id = ?",
                    (now, row["skill_id"]),
                )
                count += 1
                continue  # just refreshed — skip evolution check

            # Check if pattern has evolved — move back to staged for re-synthesis
            if self._check_pattern_evolved(row["tool_sequence"], row["template_content"]):
                self._log_transition(
                    conn, row["skill_id"], "active", "staged",
                    row["tier"], "fresh", "pattern evolved - moved to staging for regeneration",
                )
                conn.execute(
                    "UPDATE skills SET state = 'staged', tier = 'fresh' WHERE skill_id = ?",
                    (row["skill_id"],),
                )
                self._regeneration_count += 1

        return count

    def _check_pattern_evolved(
        self, pattern_tool_sequence: str | None, template_content: str | None,
    ) -> bool:
        """Check if a pattern's tool_sequence differs from what's in the skill template.

        Args:
            pattern_tool_sequence: Current tool_sequence from patterns table
            template_content: Stored skill template content

        Returns:
            True if the pattern has evolved and skill needs regeneration.
        """
        if not pattern_tool_sequence or not template_content:
            return False

        # Check if the tool sequence appears in the template.
        # Use word-boundary regex to avoid false positives (e.g. "Read" matching "Reading").
        tools = pattern_tool_sequence.split("|")
        for tool in tools:
            tool = tool.strip()
            if tool and not re.search(r'\b' + re.escape(tool) + r'\b', template_content):
                return True
        return False

    def _compute_decay_tiers(self, conn: sqlite3.Connection) -> int:
        """Assign decay tiers based on time since last refresh/promote."""
        rows = conn.execute(
            """
            SELECT skill_id, tier, promoted_at, last_refreshed
            FROM skills WHERE state = 'active'
            """
        ).fetchall()

        now = datetime.now(timezone.utc)
        count = 0
        for row in rows:
            ref_date_str = row["last_refreshed"] or row["promoted_at"]
            if not ref_date_str:
                continue
            ref_date = datetime.fromisoformat(ref_date_str).replace(tzinfo=timezone.utc)
            days_since = (now - ref_date).days

            if days_since < self.fresh_days:
                new_tier = "fresh"
            elif days_since < self.aging_days:
                new_tier = "active"
            elif days_since < self.stale_days:
                new_tier = "aging"
            else:
                new_tier = "stale"

            if new_tier != row["tier"]:
                self._log_transition(
                    conn, row["skill_id"], "active", "active",
                    row["tier"], new_tier, f"decay ({days_since}d since refresh)",
                )
                conn.execute(
                    "UPDATE skills SET tier = ? WHERE skill_id = ?",
                    (new_tier, row["skill_id"]),
                )
                count += 1
        return count

    def _evidence_protected(self, conn: sqlite3.Connection) -> set[str]:
        """Skill ids whose measured outcomes clear the evidence bar.

        Evidence is protection only: it can spare a stale skill from retirement,
        never cause one. Retirement archives installed files irreversibly, so the
        learning loop is not allowed to add new reasons to do it.
        """
        if not self.learning_enabled or not has_evidence_columns(conn):
            return set()
        rows = conn.execute(
            "SELECT skill_id, success_count, fail_count FROM skills "
            "WHERE state = 'active' AND success_count > 0"
        ).fetchall()
        return {
            row["skill_id"]
            for row in rows
            if wilson_lower_bound(row["success_count"] or 0, row["fail_count"] or 0)
            >= self.min_success_rate
        }

    def _auto_retire(self, conn: sqlite3.Connection) -> int:
        """Retire stale skills with low score that aren't pinned."""
        rows = conn.execute(
            """
            SELECT skill_id, skill_name, tier, score, install_path
            FROM skills
            WHERE state = 'active' AND tier = 'stale'
              AND score < ? AND pinned = 0
            """,
            (self.auto_retire_score,),
        ).fetchall()
        protected = self._evidence_protected(conn)

        now = _utcnow_iso()
        count = 0
        for row in rows:
            if row["skill_id"] in protected:
                logger.info("Kept stale skill '%s': recall evidence clears the bar", row["skill_name"])
                continue

            # Archive if installed
            if row["install_path"]:
                self._archive_skill_file(row["install_path"], row["skill_name"])

            self._log_transition(
                conn, row["skill_id"], "active", "retired",
                row["tier"], row["tier"],
                f"auto-retire: stale + score {row['score']:.2f} < {self.auto_retire_score}",
            )
            conn.execute(
                "UPDATE skills SET state = 'retired', retired_at = ?, valid_to = ? "
                "WHERE skill_id = ?",
                (now, now, row["skill_id"]),
            )
            count += 1
            logger.info("Auto-retired skill '%s' (stale, score=%.2f)", row["skill_name"], row["score"])
        return count

    def _enforce_max_skills(self, conn: sqlite3.Connection) -> int:
        """Evict lowest-scoring non-pinned active skills when over limit."""
        cursor = conn.execute(
            "SELECT COUNT(*) as cnt FROM skills WHERE state = 'active'"
        )
        active_count = cursor.fetchone()["cnt"]
        if active_count <= self.max_active:
            return 0

        excess = active_count - self.max_active
        # Get lowest-scoring non-pinned active skills
        rows = conn.execute(
            """
            SELECT skill_id, skill_name, tier, score, install_path
            FROM skills
            WHERE state = 'active' AND pinned = 0
            ORDER BY score ASC
            LIMIT ?
            """,
            (excess,),
        ).fetchall()

        now = _utcnow_iso()
        count = 0
        for row in rows:
            if row["install_path"]:
                self._archive_skill_file(row["install_path"], row["skill_name"])

            self._log_transition(
                conn, row["skill_id"], "active", "retired",
                row["tier"], row["tier"], "evicted: over max_active limit",
            )
            conn.execute(
                "UPDATE skills SET state = 'retired', retired_at = ?, valid_to = ? "
                "WHERE skill_id = ?",
                (now, now, row["skill_id"]),
            )
            count += 1
        return count

    def _detect_merges(self, conn: sqlite3.Connection) -> int:
        """Detect merge candidates via Jaccard similarity on tool sequences.

        Considers staged skills as well as active ones: active skills are
        capped by max_active, so most near-duplicates live in staging and
        would otherwise never be proposed for merging.
        """
        rows = conn.execute(
            """
            SELECT s.skill_id, s.skill_name, p.tool_sequence
            FROM skills s
            JOIN patterns p ON s.pattern_id = p.pattern_id
            WHERE s.state IN ('active', 'staged') AND p.tool_sequence IS NOT NULL
            """
        ).fetchall()

        if len(rows) < 2:
            return 0

        # Parse tool sequences
        skills_seqs: list[tuple[str, str, list[str]]] = []
        for row in rows:
            tools = row["tool_sequence"].split("|")
            skills_seqs.append((row["skill_id"], row["skill_name"], tools))

        count = 0
        for i in range(len(skills_seqs)):
            for j in range(i + 1, len(skills_seqs)):
                sim = self._jaccard_similarity(skills_seqs[i][2], skills_seqs[j][2])
                if sim >= self.merge_threshold:
                    # Check if proposal already exists
                    existing = conn.execute(
                        """
                        SELECT 1 FROM skill_merge_proposals
                        WHERE ((skill_a_id = ? AND skill_b_id = ?)
                           OR  (skill_a_id = ? AND skill_b_id = ?))
                          AND status = 'pending'
                        """,
                        (skills_seqs[i][0], skills_seqs[j][0],
                         skills_seqs[j][0], skills_seqs[i][0]),
                    ).fetchone()
                    if not existing:
                        conn.execute(
                            """
                            INSERT INTO skill_merge_proposals
                                (skill_a_id, skill_b_id, similarity)
                            VALUES (?, ?, ?)
                            """,
                            (skills_seqs[i][0], skills_seqs[j][0], sim),
                        )
                        count += 1
                        logger.info(
                            "Merge proposal: '%s' + '%s' (similarity=%.2f)",
                            skills_seqs[i][1], skills_seqs[j][1], sim,
                        )
        return count

    def _execute_merges(self, conn: sqlite3.Connection) -> int:
        """Execute pending merge proposals: cluster similar skills, keep
        the highest-scoring survivor, retire the rest, and rename the
        survivor to reflect the combined capabilities."""
        # 1. Load all pending proposals
        proposals = conn.execute(
            """
            SELECT proposal_id, skill_a_id, skill_b_id, similarity
            FROM skill_merge_proposals WHERE status = 'pending'
            """
        ).fetchall()
        if not proposals:
            return 0

        # 2. Build connected clusters via union-find
        clusters = self._cluster_proposals(proposals)

        now = _utcnow_iso()
        merged_count = 0

        for cluster_ids in clusters:
            if len(cluster_ids) < 2:
                continue

            # 3. Load skill details for the cluster
            placeholders = ",".join("?" for _ in cluster_ids)
            rows = conn.execute(
                f"""
                SELECT skill_id, skill_name, score, state, tier, pinned,
                       install_path, pattern_id, description, allowed_tools
                FROM skills WHERE skill_id IN ({placeholders})
                """,
                list(cluster_ids),
            ).fetchall()
            if len(rows) < 2:
                continue

            # 4. Pick survivor: highest score, prefer pinned, prefer active
            rows_sorted = sorted(
                rows,
                key=lambda r: (r["pinned"], r["state"] == "active", r["score"]),
                reverse=True,
            )
            survivor = rows_sorted[0]
            retired = rows_sorted[1:]

            # 5. Compute merged name from union of all tool sequences
            all_tools: set[str] = set()
            for row in rows:
                pattern = conn.execute(
                    "SELECT tool_sequence FROM patterns WHERE pattern_id = ?",
                    (row["pattern_id"],),
                ).fetchone()
                if pattern and pattern["tool_sequence"]:
                    all_tools.update(pattern["tool_sequence"].split("|"))
            merged_name = self._generate_merged_name(all_tools, survivor)

            # 6. Update survivor with merged name and boosted score
            max_score = max(r["score"] for r in rows)
            skill_count = len(rows)
            new_desc = f"Merged skill ({skill_count} patterns): {', '.join(sorted(all_tools))}"
            try:
                conn.execute(
                    """
                    UPDATE skills SET skill_name = ?, description = ?, score = ?
                    WHERE skill_id = ?
                    """,
                    (merged_name, new_desc, min(1.0, max_score * 1.05), survivor["skill_id"]),
                )
            except sqlite3.IntegrityError:
                logger.warning(
                    "Merged skill name '%s' collides with existing skill, skipping merge",
                    merged_name,
                )
                continue

            # 6b. Rename the on-disk skill directory and update install_path.
            # install_path is like skills_dir/old_name/SKILL.md
            old_path = survivor["install_path"]
            if old_path:
                old_file = Path(old_path)
                old_dir = old_file.parent  # skills_dir/old_name
                new_dir = old_dir.parent / merged_name  # skills_dir/merged_name
                if old_dir.exists() and not new_dir.exists():
                    old_dir.rename(new_dir)
                    new_install = new_dir / old_file.name  # skills_dir/merged_name/SKILL.md
                    conn.execute(
                        "UPDATE skills SET install_path = ? WHERE skill_id = ?",
                        (str(new_install), survivor["skill_id"]),
                    )

            # 7. Retire the others
            for row in retired:
                if row["install_path"]:
                    self._archive_skill_file(row["install_path"], row["skill_name"])
                self._log_transition(
                    conn, row["skill_id"], row["state"], "retired",
                    row["tier"], row["tier"],
                    f"merged into '{merged_name}'",
                )
                conn.execute(
                    "UPDATE skills SET state = 'retired', retired_at = ?, valid_to = ? "
                    "WHERE skill_id = ?",
                    (now, now, row["skill_id"]),
                )
                merged_count += 1

            self._log_transition(
                conn, survivor["skill_id"], survivor["state"], survivor["state"],
                survivor["tier"], survivor["tier"],
                f"merge survivor: absorbed {len(retired)} skills as '{merged_name}'",
            )

            # 8. Resolve proposals for this cluster
            for proposal in proposals:
                if proposal["skill_a_id"] in cluster_ids and proposal["skill_b_id"] in cluster_ids:
                    conn.execute(
                        """
                        UPDATE skill_merge_proposals
                        SET status = 'merged', resolved_at = ?, merged_skill_id = ?
                        WHERE proposal_id = ?
                        """,
                        (now, survivor["skill_id"], proposal["proposal_id"]),
                    )

            logger.info(
                "Merged %d skills into '%s' (survivor: %s, score=%.2f)",
                len(retired), merged_name, survivor["skill_name"],
                min(1.0, max_score * 1.05),
            )

        return merged_count

    @staticmethod
    def _cluster_proposals(proposals: list[dict[str, Any]]) -> list[set[str]]:
        """Group merge proposals into connected clusters using union-find."""
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            while parent.get(x, x) != x:
                parent[x] = parent.get(parent[x], parent[x])
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for p in proposals:
            union(p["skill_a_id"], p["skill_b_id"])

        groups: dict[str, set[str]] = defaultdict(set)
        all_ids = set()
        for p in proposals:
            all_ids.add(p["skill_a_id"])
            all_ids.add(p["skill_b_id"])
        for sid in all_ids:
            groups[find(sid)].add(sid)

        return list(groups.values())

    @staticmethod
    def _generate_merged_name(all_tools: set[str], survivor: sqlite3.Row) -> str:
        """Generate a name for the merged skill reflecting combined capabilities."""
        from mem2skills.core.analyzer import BASIC_TOOLS

        distinctive = sorted(t.lower() for t in all_tools if t not in BASIC_TOOLS)
        basic_used = sorted(t.lower() for t in all_tools if t in BASIC_TOOLS)

        if distinctive:
            # Name by distinctive tools: "agent-webfetch-workflow"
            name = "-".join(distinctive[:3]) + "-workflow"
        elif len(basic_used) >= 3:
            # All basic tools — abstract by capability
            capabilities = set()
            if {"read", "grep", "glob"} & set(basic_used):
                capabilities.add("discovery")
            if {"edit", "write"} & set(basic_used):
                capabilities.add("editing")
            if "bash" in basic_used:
                capabilities.add("execution")
            if {"taskcreate", "taskupdate", "taskget"} & set(basic_used):
                capabilities.add("orchestration")
            if capabilities:
                name = "-".join(sorted(capabilities)) + "-recovery"
            else:
                name = "-".join(basic_used[:3]) + "-combined"
        else:
            name = "-".join(basic_used[:3]) + "-combined" if basic_used else "merged-skill"

        # Determine if this is error recovery based on survivor name
        survivor_name = survivor["skill_name"] if survivor else ""
        if "error" in survivor_name or "recovery" in survivor_name:
            if not name.endswith("-recovery"):
                name = name.replace("-workflow", "-recovery").replace("-combined", "-recovery")

        # Sanitize
        name = re.sub(r'[^a-z0-9-]', '-', name)
        name = re.sub(r'-+', '-', name).strip('-')
        if len(name) > 30:
            name = name[:30].rsplit("-", 1)[0]

        return name or "merged-skill"

    def _check_context_budget(self, conn: sqlite3.Connection) -> bool:
        """Warn if total skill descriptions exceed context budget.

        Stale-tier skills are excluded since they don't contribute to context.
        """
        rows = conn.execute(
            "SELECT install_path FROM skills WHERE state = 'active' AND tier != 'stale' AND install_path IS NOT NULL"
        ).fetchall()

        total_chars = 0
        for row in rows:
            path = Path(row["install_path"])
            if path.exists():
                total_chars += len(path.read_text())

        if total_chars > self.max_description_chars:
            logger.warning(
                "Context budget exceeded: %d chars > %d limit",
                total_chars, self.max_description_chars,
            )
            return True
        return False

    def _log_transition(
        self,
        conn: sqlite3.Connection,
        skill_id: str,
        from_state: str,
        to_state: str,
        from_tier: str | None,
        to_tier: str | None,
        reason: str,
    ) -> None:
        """Write to skill_transitions audit table."""
        log_skill_transition(
            conn,
            skill_id=skill_id,
            from_state=from_state,
            to_state=to_state,
            from_tier=from_tier,
            to_tier=to_tier,
            reason=reason,
        )

    @staticmethod
    def _jaccard_similarity(seq_a: list[str], seq_b: list[str]) -> float:
        """Compute Jaccard similarity between two tool sequences."""
        set_a = set(seq_a)
        set_b = set(seq_b)
        intersection = len(set_a & set_b)
        union = len(set_a | set_b)
        return intersection / union if union > 0 else 0.0

    def _archive_skill_file(self, install_path: str, skill_name: str) -> None:
        """Archive an installed skill file. Handles missing files and move errors."""
        src = Path(install_path)
        if not src.exists():
            return
        dest = self.archive_dir / skill_name
        try:
            dest.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest / "SKILL.md"))
            if src.parent.exists() and not any(src.parent.iterdir()):
                src.parent.rmdir()
        except OSError as e:
            logger.warning("Failed to archive skill '%s': %s", skill_name, e)

    @staticmethod
    def _hash_file(path: Path) -> str:
        """SHA-256 hash of file contents."""
        return hashlib.sha256(path.read_bytes()).hexdigest()

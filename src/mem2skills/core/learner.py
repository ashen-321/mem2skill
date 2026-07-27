"""Outcome attribution: turn recall impressions into evidence.

Recall spools one impression per surfaced skill (`core.impressions`). This module
folds that spool into `recall_impressions`, decides for each impression whether
the skill was actually *applied* in the session that followed and whether that
application succeeded, and recomputes the `skills` evidence aggregates from those
rows.

Design constraints that shape the code below:

* **Attribution is evidential, not decorative.** A skill counts as applied only
  when its pattern's tool sequence occurs as a bounded-gap subsequence inside the
  attribution window and the sequence contains at least one non-basic tool. A
  plain whole-session subsequence test would credit `Read|Edit` on nearly every
  session.
* **Absence of evidence is recorded, not guessed.** Skills without a usable tool
  sequence (memory patterns, error-recovery signals, file associations) are
  `unattributable` rather than `not_applied`, so they are never punished for being
  unmeasurable.
* **Running twice changes nothing.** Aggregates are recomputed as `COUNT(*)` over
  `recall_impressions`, never incremented, and `skill_usage` rows are keyed by the
  impression's own timestamp.
"""

import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mem2skills.config import Config
from mem2skills.core import impressions
from mem2skills.core.evidence import has_evidence_columns, wilson_lower_bound
from mem2skills.core.skill_value import BASIC_TOOLS

logger = logging.getLogger(__name__)

# Pattern types whose tool_sequence is a list of tool names. Others store file
# paths or command strings, which cannot be matched against tool_uses.
ATTRIBUTABLE_PATTERN_TYPES = ("tool_sequence", "error_recovery")

# Non-matching tool calls tolerated between two consecutive sequence steps.
MAX_GAP = 2


def _parse_ts(value: str | None) -> datetime | None:
    """Parse a timestamp from either of the two formats this database holds.

    Transcript-derived rows are UTC with a `Z` suffix; rows written by this
    package are naive local-free `%Y-%m-%dT%H:%M:%S`. Naive values are read as
    UTC so both sides are comparable.
    """
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00").replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def match_bounded_gap(sequence: list[str], observed: list[str], *, max_gap: int = MAX_GAP) -> tuple[int, int] | None:
    """Find the earliest bounded-gap occurrence of `sequence` in `observed`.

    Args:
        sequence: Tool names from the skill's pattern, in order
        observed: Tool names actually used, in order
        max_gap: Unrelated calls allowed between two consecutive matches

    Returns:
        (start, end) indices into `observed`, or None when there is no match
    """
    if not sequence or not observed:
        return None

    for start in range(len(observed)):
        if observed[start] != sequence[0]:
            continue
        cursor = start
        for tool in sequence[1:]:
            window = range(cursor + 1, min(cursor + 2 + max_gap, len(observed)))
            nxt = next((j for j in window if observed[j] == tool), None)
            if nxt is None:
                cursor = -1
                break
            cursor = nxt
        if cursor >= 0:
            return start, cursor
    return None


class SkillLearner:
    """Folds recall impressions into skill evidence."""

    def __init__(self, db_path: Path, config: Config):
        self.db_path = Path(db_path)
        self.config = config
        self.enabled = bool(config.get("learning.enabled", False))
        self.window = timedelta(minutes=int(config.get("learning.attribution_window_min", 60)))
        self.ttl = timedelta(days=int(config.get("learning.attribution_ttl_days", 7)))
        self.spool = impressions.spool_path(db_path)

    def learn(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Ingest the spool, attribute outcomes, recompute aggregates.

        Args:
            dry_run: Report what is pending without draining or writing

        Returns:
            Stats dict; `skipped` is set when the learning switch is off
        """
        stats: dict[str, Any] = {
            "ingested": 0,
            "attributed": 0,
            "applied_success": 0,
            "applied_failure": 0,
            "not_applied": 0,
            "unattributable": 0,
            "expired": 0,
            "pending": 0,
            "skills_updated": 0,
            "promoted": [],
        }

        if not self.enabled:
            stats["skipped"] = "learning.enabled is false"
            return stats

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")

            if not has_evidence_columns(conn):
                stats["skipped"] = "database predates schema v6; run 'm2s init'"
                return stats

            if dry_run:
                spooled = len(self.spool.read_text(encoding="utf-8").splitlines()) if self.spool.exists() else 0
                stats["ingested"] = spooled
                stats["pending"] = conn.execute(
                    "SELECT COUNT(*) FROM recall_impressions WHERE attributed_at IS NULL"
                ).fetchone()[0]
                return stats

            stats["ingested"] = self._ingest(conn)
            outcomes = self._attribute(conn)
            stats.update(outcomes)
            stats["attributed"] = sum(outcomes.values())
            stats["skills_updated"] = self._recompute_aggregates(conn)
            stats["pending"] = conn.execute(
                "SELECT COUNT(*) FROM recall_impressions WHERE attributed_at IS NULL"
            ).fetchone()[0]
            conn.commit()

        stats["promoted"] = self.promote_by_evidence()
        return stats

    def promote_by_evidence(self) -> list[str]:
        """Promote staged skills whose measured outcomes clear the bar.

        Two statistical conditions, both required: the skill was applied
        successfully in at least `learning.min_sessions` *distinct* sessions (one
        lucky session is not a track record), and the Wilson lower bound on its
        success rate clears `learning.min_success_rate`.

        A skill that clears both is then put to the knowledge graph
        (`core.graph_audit`), which can veto on structural grounds no per-skill
        statistic can see: a derivation that is no longer on record, a severed
        provenance chain, or a rule the user wrote down that this skill breaks.
        The audit runs at most once per call, and only once some skill has
        already cleared the statistical bar, so the common no-op case pays
        nothing for it.

        Returns:
            Names of the skills promoted
        """
        if not self.enabled:
            return []

        from mem2skills.core import graph_audit
        from mem2skills.core.synthesizer import SkillSynthesizer

        # Promotion goes through the synthesizer's single writer so that state
        # transitions keep being logged and the active-skill cap keeps applying.
        synthesizer = SkillSynthesizer(
            db_path=self.db_path,
            staging_dir=Path(self.config.get("paths.staging")),
            skills_dir=Path(self.config.get("paths.claude_skills")),
            config=self.config,
        )
        min_sessions = int(self.config.get("learning.min_sessions", 2))
        min_success_rate = float(self.config.get("learning.min_success_rate", 0.5))
        gate_on = bool(self.config.get("learning.graph_gate.enabled", True))
        folder = str(self.config.get("obsidian.folder", "mem2skills"))
        report: graph_audit.AuditReport | None = None

        promoted: list[str] = []
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            if not has_evidence_columns(conn):
                return []

            rows = conn.execute(
                """
                SELECT s.skill_id, s.skill_name, s.score, s.success_count, s.fail_count,
                       (SELECT COUNT(DISTINCT ri.session_key) FROM recall_impressions ri
                        WHERE ri.skill_id = s.skill_id AND ri.outcome = 'applied_success')
                       AS success_sessions
                FROM skills s
                WHERE s.state = 'staged' AND s.retired_at IS NULL AND s.success_count > 0
                """
            ).fetchall()

            for row in rows:
                if row["success_sessions"] < min_sessions:
                    continue
                if wilson_lower_bound(row["success_count"] or 0, row["fail_count"] or 0) < min_success_rate:
                    continue
                if gate_on:
                    if report is None:
                        report = graph_audit.audit_graph(
                            conn, folder=folder, config=self.config
                        )
                        graph_audit.record(conn, report)
                    veto = report.blocked.get(row["skill_id"])
                    if veto:
                        logger.info(
                            "graph audit blocked promotion of '%s': %s",
                            row["skill_name"], veto,
                        )
                        continue
                if not synthesizer._can_promote(conn, row["score"] or 0.0):
                    continue
                try:
                    synthesizer._promote_skill(conn, row["skill_name"])
                except OSError:
                    logger.warning("could not install skill '%s' on evidence", row["skill_name"])
                    continue
                promoted.append(row["skill_name"])
                logger.info(
                    "Promoted '%s' on evidence: %d successes across %d sessions",
                    row["skill_name"], row["success_count"], row["success_sessions"],
                )
            conn.commit()

        return promoted

    def _ingest(self, conn: sqlite3.Connection) -> int:
        """Drain the spool into `recall_impressions`. Replays are idempotent."""
        records = impressions.drain(self.spool)
        inserted = 0
        for record in records:
            skill_id = record.get("skill_id")
            recalled_at = record.get("recalled_at")
            if not skill_id or not recalled_at:
                continue
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO recall_impressions
                    (skill_id, session_key, project_name, query_hash, term_count,
                     rank, state_at_recall, rendered, recalled_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    skill_id,
                    record.get("session_key"),
                    record.get("project_name"),
                    record.get("query_hash"),
                    record.get("term_count"),
                    record.get("rank"),
                    record.get("state_at_recall"),
                    int(record.get("rendered", 1)),
                    recalled_at,
                ),
            )
            inserted += cursor.rowcount or 0
        return inserted

    def _attribute(self, conn: sqlite3.Connection) -> dict[str, int]:
        """Decide an outcome for every impression still awaiting one."""
        counts = {
            "applied_success": 0,
            "applied_failure": 0,
            "not_applied": 0,
            "unattributable": 0,
            "expired": 0,
        }
        rows = conn.execute(
            """
            SELECT ri.impression_id, ri.skill_id, ri.session_key, ri.recalled_at,
                   p.pattern_type, p.tool_sequence
            FROM recall_impressions ri
            LEFT JOIN skills s ON s.skill_id = ri.skill_id
            LEFT JOIN patterns p ON p.pattern_id = s.pattern_id
            WHERE ri.attributed_at IS NULL
            ORDER BY ri.impression_id
            """
        ).fetchall()

        now = datetime.now(timezone.utc)
        for row in rows:
            recalled_at = _parse_ts(row["recalled_at"])
            sequence = self._attributable_sequence(row["pattern_type"], row["tool_sequence"])

            outcome: str
            if not row["session_key"] or recalled_at is None or sequence is None:
                outcome = "unattributable"
            else:
                matched = self._session_outcome(conn, row["session_key"], recalled_at, sequence)
                if matched is None:
                    # The session has not been extracted yet; wait for it, unless
                    # it has been waiting long enough that it never will be.
                    if now - recalled_at <= self.ttl:
                        continue
                    outcome = "expired"
                else:
                    outcome = matched

            applied = 1 if outcome.startswith("applied") else 0
            conn.execute(
                "UPDATE recall_impressions SET attributed_at = ?, applied = ?, outcome = ? WHERE impression_id = ?",
                (impressions.utc_now(), applied, outcome, row["impression_id"]),
            )
            if applied:
                conn.execute(
                    "INSERT OR IGNORE INTO skill_usage (skill_id, session_id, used_at) VALUES (?, ?, ?)",
                    (row["skill_id"], row["session_key"], row["recalled_at"]),
                )
            counts[outcome] += 1

        return counts

    @staticmethod
    def _attributable_sequence(pattern_type: str | None, tool_sequence: str | None) -> list[str] | None:
        """The tool sequence to look for, or None when the skill is unmeasurable."""
        if pattern_type not in ATTRIBUTABLE_PATTERN_TYPES:
            return None
        tools = [t for t in (tool_sequence or "").split("|") if t]
        if not tools or all(t in BASIC_TOOLS for t in tools):
            return None
        return tools

    def _session_outcome(
        self,
        conn: sqlite3.Connection,
        session_key: str,
        recalled_at: datetime,
        sequence: list[str],
    ) -> str | None:
        """Outcome for one impression, or None when the session has no tool calls yet."""
        rows = conn.execute(
            "SELECT tool_name, success, timestamp FROM tool_uses WHERE session_id = ? ORDER BY message_id",
            (session_key,),
        ).fetchall()
        if not rows:
            return None

        deadline = recalled_at + self.window
        window_rows = []
        for row in rows:
            stamp = _parse_ts(row["timestamp"])
            if stamp is not None and recalled_at <= stamp <= deadline:
                window_rows.append(row)
        if not window_rows:
            return "not_applied"

        span = match_bounded_gap(sequence, [row["tool_name"] for row in window_rows])
        if span is None:
            return "not_applied"

        start, end = span
        failed = any(row["success"] == 0 for row in window_rows[start : end + 1])
        if not failed and self._episode_signal(conn, session_key) == "failure":
            failed = True
        return "applied_failure" if failed else "applied_success"

    @staticmethod
    def _episode_signal(conn: sqlite3.Connection, session_key: str) -> str | None:
        """Episode-level outcome, when `m2s abstract` has run for this session.

        `episodes` is written only by the abstract stage, so this is enrichment
        for the tool-level signal and never the primary source.
        """
        row = conn.execute(
            """
            SELECT success_signal FROM episodes
            WHERE session_id = ? AND success_signal IN ('success', 'failure')
            ORDER BY started_at DESC LIMIT 1
            """,
            (session_key,),
        ).fetchone()
        return row["success_signal"] if row else None

    def _recompute_aggregates(self, conn: sqlite3.Connection) -> int:
        """Rewrite the `skills` evidence columns from `recall_impressions`."""
        cursor = conn.execute(
            """
            UPDATE skills SET
                use_count = (
                    SELECT COUNT(*) FROM recall_impressions ri
                    WHERE ri.skill_id = skills.skill_id AND ri.applied = 1
                ),
                success_count = (
                    SELECT COUNT(*) FROM recall_impressions ri
                    WHERE ri.skill_id = skills.skill_id AND ri.outcome = 'applied_success'
                ),
                fail_count = (
                    SELECT COUNT(*) FROM recall_impressions ri
                    WHERE ri.skill_id = skills.skill_id AND ri.outcome = 'applied_failure'
                ),
                last_used = (
                    SELECT MAX(ri.recalled_at) FROM recall_impressions ri
                    WHERE ri.skill_id = skills.skill_id AND ri.applied = 1
                )
            WHERE skill_id IN (SELECT DISTINCT skill_id FROM recall_impressions)
            """
        )
        return cursor.rowcount or 0

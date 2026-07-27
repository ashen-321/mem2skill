"""Command-line interface for mem2skills.

Entry point: m2s
"""

import logging
import sqlite3
import sys
from pathlib import Path

import click

from mem2skills import __version__
from mem2skills.config import load_config
from mem2skills.db import get_database_stats, init_database

logger = logging.getLogger(__name__)


def _open_db_readonly(db_path: Path) -> sqlite3.Connection:
    """Open database read-only, so a query can never mutate or lock it."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 3000")
    return conn


def _count_rows(conn: sqlite3.Connection, table: str) -> int | None:
    """Row count for a table, or None when the table does not exist."""
    try:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()  # noqa: S608
    except sqlite3.OperationalError:
        return None
    return int(row[0]) if row else 0


def _find_plugin_dir() -> Path | None:
    """Locate the plugin/ directory from the package source."""
    # 1. Editable install: walk up from __file__  (src/mem2skills/cli.py → repo root)
    repo_root = Path(__file__).resolve().parent.parent.parent
    if (repo_root / "pyproject.toml").exists():
        candidate = repo_root / "plugin"
        if candidate.is_dir():
            return candidate

    # 2. importlib.metadata: find source via direct_url.json (editable or VCS installs)
    try:
        from importlib.metadata import distribution
        dist = distribution("mem2skills")
        origin = getattr(dist, "origin", None)
        url = getattr(origin, "url", None)
        if isinstance(url, str):
            import urllib.parse
            if url.startswith("file://"):
                repo_root = Path(urllib.parse.unquote(url.removeprefix("file://")))
                candidate = repo_root / "plugin"
                if candidate.is_dir():
                    return candidate
    except Exception:
        pass

    return None


@click.group()
@click.version_option(version=__version__, prog_name="mem2skills")
@click.option(
    "--config",
    type=click.Path(exists=True, path_type=Path),
    help="Path to configuration file",
)
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose logging")
@click.pass_context
def cli(ctx: click.Context, config: Path | None, verbose: bool) -> None:
    """mem2skills: Continuous learning from agent sessions to dynamic skills.

    Extracts patterns from agent session logs and synthesizes reusable skills.
    """
    # Setup logging
    log_level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    # Load configuration
    ctx.ensure_object(dict)
    ctx.obj["config"] = load_config(config)


@cli.command()
@click.pass_context
def init(ctx: click.Context) -> None:
    """Initialize mem2skills directory structure and database."""
    config = ctx.obj["config"]

    # Create directories
    root = config.get("paths.mem2skills_root")
    staging = config.get("paths.staging")
    archive = config.get("paths.archive")

    for directory in [root, staging, archive]:
        directory.mkdir(parents=True, exist_ok=True)
        click.echo(f"✓ Created {directory}")

    # Initialize database
    db_path = config.get("paths.database")
    conn = init_database(db_path)
    conn.close()
    click.echo(f"✓ Initialized database at {db_path}")

    # Save default config
    config_path = root / "config.yaml"
    if not config_path.exists():
        config.save(config_path)
        click.echo(f"✓ Created config file at {config_path}")

    click.echo("\n✨ mem2skills initialized successfully!")
    click.echo("\nNext steps:")
    click.echo("  1. Run 'm2s extract' to process session logs")
    click.echo("  2. Run 'm2s analyze' to discover patterns")
    click.echo("  3. Run 'm2s synthesize' to generate skills")


@cli.command()
@click.option("--max-sessions", type=int, help="Maximum number of sessions to process")
@click.option("--since", type=str, help="Only process sessions after this date (ISO 8601)")
@click.option("--include-memory/--no-memory", default=None, help="Include memory discovery (default: from config)")
@click.pass_context
def extract(ctx: click.Context, max_sessions: int | None, since: str | None, include_memory: bool | None) -> None:
    """Extract and process agent session logs."""
    from mem2skills.core.extractor import SessionExtractor
    from mem2skills.privacy.redactor import Redactor

    config = ctx.obj["config"]
    click.echo("🔍 Extracting session data...")

    # Get paths from config
    projects_dir = config.get("paths.claude_projects")
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    # Create redactor with config settings
    redactor = Redactor(
        entropy_threshold=config.get("privacy.entropy_threshold", 3.5),
        anonymize_paths=config.get("privacy.anonymize_paths", True),
        redact_secrets=config.get("privacy.redact_secrets", True),
        project_roots=config.get("privacy.project_roots", []),
    )

    # Initialize extractor
    conn = init_database(db_path)
    extractor = SessionExtractor(
        db_conn=conn,
        redactor=redactor,
        incremental=config.get("extraction.incremental", True),
        batch_size=config.get("extraction.batch_size", 100),
    )

    try:
        # Extract sessions
        stats = extractor.extract_from_directory(
            projects_dir,
            max_sessions=max_sessions,
            since=since,
        )

        # Display results
        click.echo(f"Processed {stats['sessions_processed']} sessions")
        click.echo(f"  - Skipped {stats['sessions_skipped']} unchanged files")
        click.echo(f"  - Extracted {stats['messages_extracted']} messages")
        click.echo(f"  - Extracted {stats['tool_uses_extracted']} tool uses")

        if stats["errors"] > 0:
            click.echo(f"Encountered {stats['errors']} errors", err=True)

        # v0.2 Stage 1 bridge: segment sessions into the episodes table that
        # `m2s abstract` reads from. Always runs (even when extraction was a
        # no-op) so previously-extracted sessions become available to Stage 2.
        from mem2skills.core.episode_writer import build_episodes

        ep_stats = build_episodes(conn, redactor=redactor)
        click.echo(
            f"  - Episodes: {ep_stats['episodes_written']} bundled "
            f"from {ep_stats['sessions_seen']} sessions"
        )

        # Memory discovery (configurable via --include-memory or config)
        run_memory = include_memory if include_memory is not None else config.get("analysis.include_memory", False)
        if run_memory:
            from mem2skills.core.memory import MemoryDiscovery
            memory = MemoryDiscovery(conn)
            mem_stats = memory.discover(projects_dir)
            if mem_stats["entries_new"] > 0 or mem_stats["entries_updated"] > 0:
                click.echo(f"  - Memory: {mem_stats['entries_new']} new, {mem_stats['entries_updated']} updated entries")

    finally:
        conn.close()


@cli.command()
@click.option("--include-memory", is_flag=True, help="Include memory file analysis")
@click.option("--min-score", type=float, help="Minimum pattern score")
@click.option("--pattern-type", type=str, help="Filter by pattern type")
@click.pass_context
def analyze(ctx: click.Context, include_memory: bool, min_score: float | None, pattern_type: str | None) -> None:
    """Analyze sessions and discover patterns."""
    from mem2skills.core.analyzer import PatternAnalyzer

    config = ctx.obj["config"]
    click.echo("🔬 Analyzing patterns...")

    # Get paths
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' and 'm2s extract' first.")
        sys.exit(1)

    # Create analyzer with config settings
    analyzer = PatternAnalyzer(
        db_path=db_path,
        min_frequency=config.get("analysis.min_frequency", 2),
        min_score=config.get("analysis.min_score", 0.3),
        sequence_length=config.get("analysis.sequence_length", 3),
        recency_days=config.get("analysis.recency_days", 30),
        emit_file_associations=config.get("analysis.emit_file_associations", False),
    )

    # Discover patterns
    try:
        patterns = analyzer.analyze(include_memory=include_memory)

        if not patterns:
            click.echo("⚠ No patterns discovered (none met minimum frequency or score)")
            return

        # Apply CLI filters
        if min_score is not None:
            patterns = [p for p in patterns if p.score >= min_score]
        if pattern_type:
            patterns = [p for p in patterns if p.pattern_type.value == pattern_type]

        # Store patterns
        stored = analyzer.store_patterns(patterns)

        # Display summary
        click.echo(f"\n✓ Discovered {len(patterns)} patterns")
        click.echo(f"✓ Stored {stored} patterns to database")

        # Show top patterns
        click.echo("\n📊 Top Patterns:")
        for i, pattern in enumerate(patterns[:5], 1):
            click.echo(f"\n{i}. {pattern.description}")
            click.echo(f"   Score: {pattern.score:.3f} | Frequency: {pattern.frequency}")
            click.echo(f"   Type: {pattern.pattern_type.value}")
            if pattern.context_tags:
                click.echo(f"   Projects: {', '.join(pattern.context_tags[:3])}")

        if len(patterns) > 5:
            click.echo(f"\n... and {len(patterns) - 5} more patterns")

    except Exception as e:
        click.echo(f"✗ Analysis failed: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--min-score", type=float, default=0.0, help="Minimum pattern score to synthesize")
@click.pass_context
def synthesize(ctx: click.Context, min_score: float) -> None:
    """Generate SKILL.md files from patterns."""
    from mem2skills.core.synthesizer import SkillSynthesizer

    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' and 'm2s extract' first.")
        sys.exit(1)

    click.echo("⚗️  Synthesizing skills...")

    synthesizer = SkillSynthesizer(
        db_path=db_path,
        staging_dir=config.get("paths.staging"),
        skills_dir=config.get("paths.claude_skills"),
        config=config,
    )

    stats = synthesizer.synthesize(min_score=min_score)

    click.echo(f"✓ Created {stats['created']} skills in staging")
    if stats["auto_promoted"]:
        click.echo(f"✓ Auto-promoted {stats['auto_promoted']} high-scoring skills")
    if stats["skipped"]:
        click.echo(f"  Skipped {stats['skipped']} (already have skills)")
    if stats["errors"]:
        click.echo(f"⚠ {stats['errors']} errors during synthesis", err=True)
    if stats["created"] and not stats["auto_promoted"]:
        click.echo(
            "  Review with `m2s list` and install with "
            "`m2s promote <name>` (auto-promotion is off by default; "
            "set synthesis.auto_promote: true in config to re-enable)."
        )


@cli.command()
@click.argument("skill_name")
@click.pass_context
def promote(ctx: click.Context, skill_name: str) -> None:
    """Promote a staged skill to active."""
    from mem2skills.core.synthesizer import SkillSynthesizer

    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    click.echo(f"📦 Promoting skill: {skill_name}")

    synthesizer = SkillSynthesizer(
        db_path=db_path,
        staging_dir=config.get("paths.staging"),
        skills_dir=config.get("paths.claude_skills"),
        config=config,
    )

    try:
        install_path = synthesizer.promote(skill_name)
        click.echo(f"✓ Installed to {install_path}")
    except (FileNotFoundError, ValueError) as e:
        click.echo(f"✗ {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--dry-run", is_flag=True, help="Report pending evidence without writing")
@click.pass_context
def learn(ctx: click.Context, dry_run: bool) -> None:
    """Attribute recall outcomes and update skill evidence.

    No-ops with exit 0 when learning.enabled is false, so it is safe to chain
    after every extract.
    """
    from mem2skills.core.learner import SkillLearner
    from mem2skills.db.schema import init_database

    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path or not Path(db_path).exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    if not config.get("learning.enabled", False):
        click.echo("Learning is disabled (learning.enabled: false).")
        return

    # A database that only ever served recall may still be on schema v5.
    init_database(db_path).close()

    stats = SkillLearner(db_path=db_path, config=config).learn(dry_run=dry_run)

    if stats.get("skipped"):
        click.echo(f"Skipped: {stats['skipped']}")
        return

    if dry_run:
        click.echo(f"  Spooled impressions: {stats['ingested']}")
        click.echo(f"  Awaiting attribution: {stats['pending']}")
        return

    click.echo("🧠 Learning from recall outcomes...")
    click.echo(f"  Impressions ingested: {stats['ingested']}")
    click.echo(f"  Attributed: {stats['attributed']}")
    click.echo(f"    applied (success): {stats['applied_success']}")
    click.echo(f"    applied (failure): {stats['applied_failure']}")
    click.echo(f"    not applied: {stats['not_applied']}")
    click.echo(f"    unattributable: {stats['unattributable']}")
    click.echo(f"    expired: {stats['expired']}")
    click.echo(f"  Awaiting attribution: {stats['pending']}")
    click.echo(f"  Skills with evidence updated: {stats['skills_updated']}")
    if stats["promoted"]:
        click.echo(f"  Promoted on evidence: {', '.join(stats['promoted'])}")


@cli.command()
@click.argument("skill_name")
@click.pass_context
def retire(ctx: click.Context, skill_name: str) -> None:
    """Retire an active skill and archive it."""
    from mem2skills.core.updater import SkillUpdater

    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    click.echo(f"📦 Retiring skill: {skill_name}")

    updater = SkillUpdater(
        db_path=db_path,
        skills_dir=config.get("paths.claude_skills"),
        archive_dir=config.get("paths.archive"),
        config=config,
    )

    try:
        updater.retire_skill(skill_name)
        click.echo(f"Retired '{skill_name}'")
    except ValueError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.pass_context
def update(ctx: click.Context) -> None:
    """Update skill lifecycle (decay, refresh, merge)."""
    from mem2skills.core.updater import SkillUpdater

    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    click.echo("🔄 Updating skill lifecycle...")

    updater = SkillUpdater(
        db_path=db_path,
        skills_dir=config.get("paths.claude_skills"),
        archive_dir=config.get("paths.archive"),
        config=config,
    )

    stats = updater.update()

    click.echo(f"  User edits detected: {stats['user_edits_detected']}")
    click.echo(f"  Low-value retired: {stats.get('low_value_retired', 0)}")
    click.echo(f"  Skills refreshed: {stats['refreshed']}")
    click.echo(f"  Tier changes: {stats['tier_changes']}")
    click.echo(f"  Auto-retired: {stats['auto_retired']}")
    click.echo(f"  Evicted (over limit): {stats['evicted']}")
    click.echo(f"  Merge proposals: {stats['merge_proposals']}")
    if stats.get("merged", 0):
        click.echo(f"  Skills merged: {stats['merged']}")
    if stats["budget_warning"]:
        click.echo("  WARNING: Context budget exceeded! Consider retiring some skills.")


@cli.command()
@click.option("--patterns", is_flag=True, help="Show discovered patterns")
@click.option("--stale", is_flag=True, help="Show stale skills")
@click.pass_context
def status(ctx: click.Context, patterns: bool, stale: bool) -> None:
    """Show system status and statistics."""
    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    conn = _open_db_readonly(db_path)
    try:
        stats = get_database_stats(conn)
    finally:
        conn.close()

    # Display stats
    click.echo("📊 mem2skills Status\n")
    click.echo(f"Sessions processed: {stats['sessions']}")
    click.echo(f"Messages extracted: {stats['messages']}")
    click.echo(f"Tool uses recorded: {stats['tool_uses']}")
    click.echo(f"Patterns discovered: {stats['patterns']}")

    skills_by_state = stats.get("skills_by_state", {})
    click.echo("\nSkills:")
    click.echo(f"  Staged: {skills_by_state.get('staged', 0)}")
    click.echo(f"  Active: {skills_by_state.get('active', 0)}")
    click.echo(f"  Retired: {skills_by_state.get('retired', 0)}")
    click.echo(f"  Pinned: {stats.get('pinned_skills', 0)}")

    skills_by_tier = stats.get("skills_by_tier", {})
    if skills_by_tier:
        click.echo("\nActive skill tiers:")
        for tier in ("fresh", "active", "aging", "stale"):
            count = skills_by_tier.get(tier, 0)
            if count:
                click.echo(f"  {tier}: {count}")

    click.echo(f"\nMemory entries: {stats.get('memory_entries', 0)}")
    pending = stats.get("pending_merges", 0)
    if pending:
        click.echo(f"Pending merge proposals: {pending}")

    if stats.get("last_run"):
        last_run = stats["last_run"]
        status_emoji = "✓" if last_run["success"] else "✗"
        click.echo(f"\nLast run: {status_emoji} {last_run['type']} at {last_run['started_at']}")

    if stats["sessions"] == 0:
        click.echo("\n💡 No sessions processed yet. Run 'm2s extract' to get started.")


@cli.command()
@click.pass_context
def doctor(ctx: click.Context) -> None:
    """Corpus health: schema version, pipeline reach, skill states, recall readiness."""
    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    # Read-only throughout: this is the instrumentation every gate re-runs, so it
    # must never perturb the corpus it measures.
    conn = _open_db_readonly(db_path)
    try:
        click.echo("🩺 mem2skills Doctor\n")
        click.echo(f"Database: {db_path}")

        version_row = conn.execute(
            "SELECT version, applied_at FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if version_row:
            click.echo(f"Schema version: {version_row['version']} "
                       f"(applied {version_row['applied_at']})")
        else:
            click.echo("Schema version: unknown")

        click.echo("\nPipeline reach:")
        for table in ("sessions", "patterns", "episodes", "skill_ir", "skills"):
            count = _count_rows(conn, table)
            click.echo(f"  {table:<10} {'missing' if count is None else count}")

        click.echo("\nSkills by state:")
        states = conn.execute(
            "SELECT state, COUNT(*) AS n FROM skills GROUP BY state ORDER BY state"
        ).fetchall()
        if states:
            for row in states:
                click.echo(f"  {(row['state'] or 'unknown'):<10} {row['n']}")
        else:
            click.echo("  (no skills)")

        click.echo("\nRecall readiness:")
        fts_rows = _count_rows(conn, "skills_fts")
        if fts_rows is None:
            click.echo("  skills_fts:      missing (schema v5 migration not applied)")
        else:
            click.echo(f"  skills_fts:      present, {fts_rows} indexed rows")
        click.echo(f"  recall.enabled:  {bool(config.get('recall.enabled', False))}")
        click.echo(f"  recall.k:        {config.get('recall.k', 5)}")
        click.echo(f"  recall.max_tokens: {config.get('recall.max_tokens', 800)}")

        click.echo("\nLearning readiness:")
        click.echo(f"  learning.enabled: {bool(config.get('learning.enabled', False))}")
        from mem2skills.core import impressions
        from mem2skills.core.evidence import has_evidence_columns

        spool = impressions.spool_path(db_path)
        spool_bytes = spool.stat().st_size if spool.exists() else 0
        click.echo(f"  evidence columns: {'present' if has_evidence_columns(conn) else 'missing (run m2s init)'}")
        click.echo(f"  impression spool: {spool_bytes} bytes")
        if _count_rows(conn, "recall_impressions") is None:
            click.echo("  recall_impressions: missing (schema v6 migration not applied)")
        else:
            tallies = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(attributed_at IS NULL) AS pending,
                       SUM(applied = 1) AS applied,
                       SUM(rendered = 0) AS holdout,
                       SUM(state_at_recall != 'active') AS trials
                FROM recall_impressions
                """
            ).fetchone()
            click.echo(f"  impressions:      {tallies['total']} "
                       f"({tallies['pending'] or 0} awaiting attribution)")
            click.echo(f"  applications:     {tallies['applied'] or 0}")
            click.echo(f"  holdout / trials: {tallies['holdout'] or 0} / {tallies['trials'] or 0}")
    finally:
        conn.close()


@cli.command()
@click.argument("query")
@click.option("--k", type=int, default=None, help="Maximum skills to return (default: recall.k)")
@click.option("--format", "output_format", type=click.Choice(["text", "json"]), default="text",
              help="text renders a context block; json emits the raw ranked rows")
@click.option("--session-key", default=None,
              help="Session identity for impression logging (transcript filename stem)")
@click.option("--project", default=None, help="Project name recorded on impressions")
@click.pass_context
def recall(
    ctx: click.Context,
    query: str,
    k: int | None,
    output_format: str,
    session_key: str | None,
    project: str | None,
) -> None:
    """Retrieve active skills relevant to QUERY.

    Invoked from the UserPromptSubmit hook on every prompt, so it stays silent
    and exits 0 when recall is disabled, the database is absent, or nothing
    matches. It never fails a turn.
    """
    try:
        import json
        import random

        from mem2skills.core.curator import render_context
        from mem2skills.db.queries import recall_skills, recall_terms, recall_trial_candidates

        config = ctx.obj["config"]
        if not config.get("recall.enabled", False):
            return

        db_path = config.get("paths.database")
        if not db_path or not Path(db_path).exists():
            return

        learning = bool(config.get("learning.enabled", False))
        limit = k if k is not None else int(config.get("recall.k", 5))
        # With learning on, the tail of the budget explores staged candidates.
        # They are appended last, so the render budget drops the trial before it
        # drops anything that earned its place.
        trial_slots = min(int(config.get("learning.trial_slots", 1)), limit - 1) if learning else 0
        conn = _open_db_readonly(db_path)
        try:
            rows = recall_skills(
                conn,
                query,
                k=limit - trial_slots,
                state="active",
                lambda_recency=float(config.get("recall.lambda_recency", 0.0)),
                half_life_days=float(config.get("recall.half_life_days", 14.0)),
            )
            if trial_slots > 0:
                rows += recall_trial_candidates(conn, query, k=trial_slots)
        finally:
            conn.close()

        if not rows:
            return

        rendered = True
        if learning:
            from mem2skills.core import impressions

            # Holdout arm: the impression is logged, but nothing is injected, so
            # attribution can separate usefulness from mere suggestibility.
            rendered = random.random() >= float(config.get("learning.holdout_rate", 0.1))
            query_hash, term_count = impressions.query_fingerprint(recall_terms(query))
            recalled_at = impressions.utc_now()
            impressions.append_impressions(
                impressions.spool_path(db_path),
                [
                    {
                        "skill_id": row["skill_id"],
                        "session_key": session_key,
                        "project_name": project,
                        "query_hash": query_hash,
                        "term_count": term_count,
                        "rank": position,
                        "state_at_recall": row["state"],
                        "rendered": int(rendered),
                        "recalled_at": recalled_at,
                    }
                    for position, row in enumerate(rows, start=1)
                ],
                max_bytes=int(config.get("learning.spool_max_bytes", 1048576)),
            )

        if not rendered:
            return

        if output_format == "json":
            click.echo(json.dumps(rows, default=str))
            return

        text = render_context(rows, max_tokens=int(config.get("recall.max_tokens", 800)))
        if text:
            click.echo(text, nl=False)
    except Exception:  # noqa: BLE001 - runs on every prompt; must never block a turn
        logger.debug("recall failed", exc_info=True)


@cli.command("list")
@click.option("--all", "list_all", is_flag=True, help="List all skills (including retired)")
@click.pass_context
def list_skills(ctx: click.Context, list_all: bool) -> None:
    """List skills with state, tier, score, and pinned status."""
    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    conn = _open_db_readonly(db_path)

    if list_all:
        rows = conn.execute(
            "SELECT skill_name, state, tier, score, pinned FROM skills ORDER BY score DESC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT skill_name, state, tier, score, pinned FROM skills WHERE state != ? ORDER BY score DESC",
            ("retired",),
        ).fetchall()
    conn.close()

    if not rows:
        click.echo("No skills found.")
        return

    # Table header
    click.echo(f"{'Name':<30} {'State':<10} {'Tier':<8} {'Score':<7} {'Pinned'}")
    click.echo("-" * 65)
    for row in rows:
        pin = "yes" if row["pinned"] else ""
        score = row['score'] or 0.0
        click.echo(f"{row['skill_name']:<30} {row['state']:<10} {row['tier']:<8} {score:<7.2f} {pin}")


@cli.command()
@click.argument("skill_name")
@click.pass_context
def pin(ctx: click.Context, skill_name: str) -> None:
    """Pin a skill to prevent auto-retirement."""
    config = ctx.obj["config"]
    db_path = config.get("paths.database")
    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    cur = conn.execute("UPDATE skills SET pinned = 1 WHERE skill_name = ?", (skill_name,))
    conn.commit()
    if cur.rowcount == 0:
        click.echo(f"Skill '{skill_name}' not found.", err=True)
        conn.close()
        sys.exit(1)
    conn.close()
    click.echo(f"Pinned '{skill_name}'")


@cli.command()
@click.argument("skill_name")
@click.pass_context
def unpin(ctx: click.Context, skill_name: str) -> None:
    """Unpin a skill to allow auto-retirement."""
    config = ctx.obj["config"]
    db_path = config.get("paths.database")
    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    cur = conn.execute("UPDATE skills SET pinned = 0 WHERE skill_name = ?", (skill_name,))
    conn.commit()
    if cur.rowcount == 0:
        click.echo(f"Skill '{skill_name}' not found.", err=True)
        conn.close()
        sys.exit(1)
    conn.close()
    click.echo(f"Unpinned '{skill_name}'")


@cli.command()
@click.pass_context
def review(ctx: click.Context) -> None:
    """Show staged skills and pending merge proposals for review."""
    config = ctx.obj["config"]
    db_path = config.get("paths.database")
    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    conn = _open_db_readonly(db_path)

    # Staged skills
    staged = conn.execute(
        "SELECT skill_name, score FROM skills WHERE state = 'staged' ORDER BY score DESC"
    ).fetchall()

    if staged:
        click.echo("Staged Skills:")
        for row in staged:
            click.echo(f"  {row['skill_name']} (score: {row['score']:.2f})")
        click.echo("\nUse 'm2s promote <name>' to install a staged skill.")
    else:
        click.echo("No staged skills.")

    # Merge proposals
    proposals = conn.execute(
        """
        SELECT sa.skill_name as name_a, sb.skill_name as name_b, mp.similarity
        FROM skill_merge_proposals mp
        JOIN skills sa ON mp.skill_a_id = sa.skill_id
        JOIN skills sb ON mp.skill_b_id = sb.skill_id
        WHERE mp.status = 'pending'
        ORDER BY mp.similarity DESC
        """
    ).fetchall()

    if proposals:
        click.echo("\nPending Merge Proposals:")
        for row in proposals:
            click.echo(f"  {row['name_a']} + {row['name_b']} (similarity: {row['similarity']:.2f})")
    conn.close()


@cli.command()
@click.option(
    "--target",
    type=click.Choice(["claude-code", "cursor", "copilot", "windsurf", "aider", "all"]),
    default="all",
    help="Target platform for export",
)
@click.option("--dry-run", is_flag=True, help="Preview export without writing files")
@click.pass_context
def export(ctx: click.Context, target: str, dry_run: bool) -> None:
    """Export skills to other agent frameworks."""
    click.echo(f"📤 Exporting skills to {target}...")

    # TODO: Implement export logic (Phase 6)
    click.echo("⚠ Export not yet implemented (Phase 6)")


@cli.command("install-plugin")
@click.option("--source", type=click.Path(exists=True, path_type=Path), default=None,
              help="Path to mem2skills repo root (auto-detected from install location)")
@click.pass_context
def install_plugin(ctx: click.Context, source: Path | None) -> None:
    """Install mem2skills as a Claude Code plugin via marketplace."""
    import shutil
    import subprocess

    # Find the marketplace directory (sibling of plugin/)
    plugin_dir = source or _find_plugin_dir()
    if plugin_dir is None or not plugin_dir.is_dir():
        click.echo("✗ Plugin directory not found.", err=True)
        click.echo("  Pass --source /path/to/mem2skills/plugin explicitly.", err=True)
        sys.exit(1)

    # Marketplace manifest lives inside plugin/ (.claude-plugin/marketplace.json)
    marketplace_dir = plugin_dir
    if not (marketplace_dir / ".claude-plugin" / "marketplace.json").is_file():
        click.echo(f"✗ Marketplace manifest not found at {marketplace_dir}", err=True)
        sys.exit(1)

    if not shutil.which("claude"):
        click.echo("✗ 'claude' CLI not found on PATH.", err=True)
        click.echo("  Install Claude Code first: https://docs.anthropic.com/en/docs/claude-code", err=True)
        sys.exit(1)

    # Step 1: Add local marketplace
    click.echo(f"Adding marketplace from {marketplace_dir}...")
    result = subprocess.run(
        ["claude", "plugin", "marketplace", "add", str(marketplace_dir)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        # May already be added — check if it's a real error
        stderr = result.stderr.strip()
        if stderr and "already" not in stderr.lower():
            click.echo(f"✗ Failed to add marketplace: {stderr}", err=True)
            sys.exit(1)
    click.echo("✓ Marketplace registered")

    # Step 2: Install plugin from marketplace
    click.echo("Installing mem2skills plugin...")
    result = subprocess.run(
        ["claude", "plugin", "install", "mem2skills"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip()
        if stderr and "already" not in stderr.lower():
            click.echo(f"✗ Failed to install plugin: {stderr}", err=True)
            click.echo(f"  stdout: {result.stdout.strip()}", err=True)
            sys.exit(1)
    click.echo("✓ Plugin installed")

    # Clean up old symlink if it exists
    old_symlink = Path.home() / ".claude" / "plugins" / "mem2skills"
    if old_symlink.is_symlink():
        old_symlink.unlink()
        click.echo("✓ Removed old symlink")

    click.echo("\nPlugin installed. Restart Claude Code to pick up the new plugin.")


@cli.command()
@click.argument("skill_name")
@click.pass_context
def diff(ctx: click.Context, skill_name: str) -> None:
    """Show differences between staged and installed version of a skill."""
    import difflib

    config = ctx.obj["config"]
    staging_dir = config.get("paths.staging")
    skills_dir = config.get("paths.claude_skills")

    staged = staging_dir / skill_name / "SKILL.md"
    installed = skills_dir / skill_name / "SKILL.md"

    if not staged.exists():
        click.echo(f"No staged version of '{skill_name}'.", err=True)
        sys.exit(1)

    staged_text = staged.read_text().splitlines(keepends=True)

    if installed.exists():
        installed_text = installed.read_text().splitlines(keepends=True)
    else:
        installed_text = []

    diff_lines = difflib.unified_diff(
        installed_text, staged_text,
        fromfile=f"installed/{skill_name}/SKILL.md",
        tofile=f"staged/{skill_name}/SKILL.md",
    )
    diff_output = "".join(diff_lines)
    if diff_output:
        click.echo(diff_output)
    else:
        click.echo("No differences.")


@cli.command("config")
@click.option("--show", is_flag=True, help="Show current configuration")
@click.option("--set", "set_key", nargs=2, type=str, help="Set a config key value pair")
@click.pass_context
def config_cmd(ctx: click.Context, show: bool, set_key: tuple[str, str] | None) -> None:
    """Show or modify configuration."""
    config = ctx.obj["config"]

    if show:
        # Convert paths to strings for display
        import copy as _copy

        import yaml  # type: ignore[import-untyped]
        config_copy = _copy.deepcopy(config.config)
        for key, value in config_copy.get("paths", {}).items():
            if hasattr(value, '__fspath__'):
                config_copy["paths"][key] = str(value)
        click.echo(yaml.dump(config_copy, default_flow_style=False))
    elif set_key:
        key, value = set_key
        # Path keys get expanded first (before bool/number coercion)
        if key.startswith("paths."):
            value = Path(value).expanduser().resolve()
        elif value.lower() in ("true", "false"):
            value = value.lower() == "true"
        else:
            try:
                value = int(value)
            except ValueError:
                try:
                    value = float(value)
                except ValueError:
                    pass
        config.set(key, value)
        root = config.get("paths.mem2skills_root")
        config_path = root / "config.yaml" if hasattr(root, '__truediv__') else None
        if config_path:
            config.save(config_path)
            click.echo(f"Set {key} = {value}")
        else:
            click.echo(f"Set {key} = {value} (in-memory only)")
    else:
        click.echo("Use --show to display config or --set KEY VALUE to modify.")


@cli.command()
@click.option("--dry-run", is_flag=True, help="Preview what would happen without making changes")
@click.option("--v2", is_flag=True,
              help="Run the v0.2 Skill IR pipeline (abstract → verify → curate) "
                   "after extract, instead of the legacy synthesize → update path.")
@click.option("--enable-game/--no-game", default=False,
              help="With --v2, enable Stage 4 (adversarial game) during verify.")
@click.pass_context
def run(ctx: click.Context, dry_run: bool, v2: bool, enable_game: bool) -> None:
    """Run full pipeline.

    Default (legacy): extract → analyze → synthesize → update → learn.
    With --v2: extract → abstract → verify → curate (Skill IR pipeline).
    """
    click.echo("🚀 Running full mem2skills pipeline...\n")

    if dry_run:
        click.echo("DRY RUN - no changes will be made")
        # Still run extract and analyze but skip synthesize/update
        ctx.invoke(extract)
        click.echo()
        ctx.invoke(analyze)
        click.echo("\nDry run complete. Run without --dry-run to apply changes.")
        return

    # Extract is shared by both pipelines.
    ctx.invoke(extract)
    click.echo()

    if v2:
        # v0.2 Skill IR pipeline (DB-backed end to end).
        ctx.invoke(abstract)
        click.echo()
        ctx.invoke(verify, enable_game=enable_game)
        click.echo()
        ctx.invoke(curate)
        click.echo("\n✨ v0.2 pipeline complete! Compile with `m2s compile`.")
        return

    # Legacy pipeline.
    ctx.invoke(analyze)
    click.echo()
    ctx.invoke(synthesize)
    click.echo()
    ctx.invoke(update)
    click.echo()
    # No-ops when learning.enabled is false.
    ctx.invoke(learn)

    click.echo("\n✨ Pipeline complete!")


# ---------------------------------------------------------------------------
# v0.2 subcommands (Skill IR pipeline). The legacy commands above remain the
# stable contract; these add the new five-stage path on top without altering
# existing behaviour.
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--min-cluster-size", type=int, default=2,
              help="Minimum episodes per cluster (cold-start floor; DESIGN.md §9.7)")
@click.option("--out", type=click.Path(path_type=Path), default=None,
              help="Write candidate IRs to this directory (YAML).")
@click.pass_context
def abstract(ctx: click.Context, min_cluster_size: int, out: Path | None) -> None:
    """Stage 2: anti-unify episode clusters into candidate Skill IRs."""
    from mem2skills.core.abstractor import abstract_cluster, abstract_memory_pattern
    from mem2skills.core.episode import EpisodeBundle

    config = ctx.obj["config"]
    min_cluster_value = float(config.get("abstract.min_cluster_value", 0.55))
    db_path = config.get("paths.database")
    conn = _open_db_readonly(db_path)
    rows = conn.execute(
        "SELECT bundle_json FROM episodes"
    ).fetchall()
    memory_rows = conn.execute(
        """
        SELECT pattern_id, description, frequency, score, memory_entry_ids
        FROM patterns
        WHERE source_type = 'memory'
          AND status = 'candidate'
          AND score >= ?
        ORDER BY score DESC
        """,
        (min_cluster_value,),
    ).fetchall()
    conn.close()

    if not rows and not memory_rows:
        click.echo("No episodes or memory patterns found. Run `m2s extract --include-memory` first.")
        return

    # Group by intent_cluster heuristic (project + first 3 tokens of intent)
    import json
    bundles: list[EpisodeBundle] = []
    for (raw,) in rows:
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            continue
        bundles.append(EpisodeBundle.from_dict(data))

    clusters: dict[str, list[EpisodeBundle]] = {}
    for b in bundles:
        key = " ".join((b.task_intent or "").lower().split()[:3])
        clusters.setdefault(key, []).append(b)

    irs = []
    for key, members in clusters.items():
        if len(members) < min_cluster_size:
            continue
        ir = abstract_cluster(
            members,
            cluster_id=key,
            prefer_program_form=bool(config.get("abstract.prefer_program_form", True)),
            min_cluster_value=min_cluster_value,
        )
        if ir is not None:
            irs.append(ir)

    memory_irs = []
    for row in memory_rows:
        try:
            entry_ids = json.loads(row["memory_entry_ids"] or "[]")
        except json.JSONDecodeError:
            entry_ids = []
        memory_irs.append(
            abstract_memory_pattern(
                pattern_id=row["pattern_id"],
                description=row["description"],
                memory_entry_ids=[str(e) for e in entry_ids],
                score=float(row["score"] or 0.0),
                frequency=int(row["frequency"] or 1),
            )
        )
    irs.extend(memory_irs)
    click.echo(
        f"Induced {len(irs)} candidate Skill IRs from "
        f"{len(bundles)} episodes and {len(memory_rows)} memory patterns."
    )

    # Persist candidates to the skill_ir table (source of truth) so verify/curate
    # can run DB-backed. --out remains an additional YAML export.
    from mem2skills.db.queries import upsert_skill_ir

    wconn = init_database(db_path)
    try:
        for ir in irs:
            upsert_skill_ir(
                wconn,
                skill_id=ir.name,
                version=1,
                ir_yaml=ir.to_yaml(),
                ir_hash=ir.hash(),
                intent_cluster=ir.metadata.get("intent_cluster", ""),
                status="candidate",
            )
    finally:
        wconn.close()
    if irs:
        click.echo(f"Persisted {len(irs)} candidate IRs to skill_ir.")

    if out:
        out.mkdir(parents=True, exist_ok=True)
        for ir in irs:
            (out / f"{ir.name}.yaml").write_text(ir.to_yaml())
        click.echo(f"Wrote {len(irs)} IR files to {out}")


@cli.command()
@click.option("--ir-dir", type=click.Path(exists=True, path_type=Path), default=None,
              help="Directory of candidate Skill IR YAML files. Omit to read skill_ir from the DB.")
@click.option("--out", type=click.Path(path_type=Path), default=None,
              help="Directory for verified IRs (optional alongside DB persistence).")
@click.option("--enable-game/--no-game", default=False, help="Enable Stage 4 (game).")
@click.pass_context
def verify(ctx: click.Context, ir_dir: Path | None, out: Path | None, enable_game: bool) -> None:
    """Stages 3 & 4: RLVR + (optional) game verification.

    DB-backed by default: reads `candidate` skill_ir rows, persists results to
    the verification table, and transitions status to `rlvr_passed`. Pass
    --ir-dir to operate on YAML files instead.
    """
    from mem2skills.core.skill_ir import SkillIR
    from mem2skills.core.verifier_game import GameConfig, build_panel_from_config, verify_game
    from mem2skills.core.verifier_rlvr import RLVRConfig, passes, verify_rlvr
    from mem2skills.db.queries import (
        get_skill_irs,
        record_verification,
        upsert_skill_ir,
    )

    config = ctx.obj["config"]
    db_path = config.get("paths.database")
    rlvr_cfg = RLVRConfig(
        group_size=int(config.get("verifier.rlvr.group_size", 8)),
        pass_threshold=float(config.get("verifier.rlvr.pass_threshold", 0.70)),
        gap_threshold=float(config.get("verifier.rlvr.gap_threshold", 0.15)),
    )
    game_cfg = GameConfig(
        proposer_rounds_max=int(config.get("verifier.game.proposer_rounds_max", 20)),
        epsilon_equilibrium=float(config.get("verifier.game.epsilon_equilibrium", 0.05)),
        admit_threshold=float(config.get("verifier.game.admit_threshold", 0.80)),
        refine_threshold=float(config.get("verifier.game.refine_threshold", 0.60)),
        sgs_guard=bool(config.get("verifier.game.sgs_guard", True)),
        escalation_margin=float(config.get("verifier.game.escalation_margin", 0.08)),
        max_prompt_chars=int(config.get("verifier.game.max_prompt_chars", 1200)),
        mantle_endpoint=config.get("verifier.game.mantle_endpoint"),
        mantle_api_key_env=str(config.get("verifier.game.mantle_api_key_env", "MANTLE_API_KEY")),
    )
    game_panel = build_panel_from_config(config.get("verifier.game.judges"), config=game_cfg)

    if out:
        out.mkdir(parents=True, exist_ok=True)

    # Source IRs from --ir-dir (file mode) or the DB (default).
    if ir_dir:
        items = [(p.stem, 1, SkillIR.from_yaml(p.read_text()), p.name)
                 for p in sorted(ir_dir.glob("*.yaml"))]
        wconn = None
    else:
        wconn = init_database(db_path)
        rows = get_skill_irs(wconn, status="candidate")
        items = [(r["skill_id"], r["version"], SkillIR.from_yaml(r["ir_yaml"]),
                  f"{r['skill_id']}.yaml") for r in rows]
        if not items:
            click.echo("No candidate IRs in skill_ir. Run `m2s abstract` first.")
            wconn.close()
            return

    n_in = 0
    n_pass = 0
    try:
        for skill_id, version, ir, fname in items:
            n_in += 1
            ir = verify_rlvr(ir, config=rlvr_cfg)
            if enable_game:
                ir = verify_game(ir, config=game_cfg, panel=game_panel)
            if out:
                (out / fname).write_text(ir.to_yaml())
            if wconn is not None:
                v = ir.verification
                next_status = "rlvr_passed" if passes(ir, rlvr_cfg) else "candidate"
                upsert_skill_ir(
                    wconn,
                    skill_id=skill_id,
                    version=version,
                    ir_yaml=ir.to_yaml(),
                    ir_hash=ir.hash(),
                    intent_cluster=ir.metadata.get("intent_cluster", ""),
                    status=next_status,
                )
                record_verification(
                    wconn, skill_id=skill_id, version=version, stage="rlvr",
                    rlvr_pass_rate=v.rlvr_pass_rate,
                    generalization_gap=v.generalization_gap,
                )
                if enable_game:
                    record_verification(
                        wconn, skill_id=skill_id, version=version, stage="game",
                        prover_verifier_score=v.prover_verifier_score,
                        judges=[jr.__dict__ for jr in v.judges],
                    )
            if passes(ir, rlvr_cfg):
                n_pass += 1
    finally:
        if wconn is not None:
            wconn.close()
    click.echo(f"Verified {n_in} IRs; {n_pass} passed RLVR threshold.")


@cli.command()
@click.option("--ir-dir", type=click.Path(exists=True, path_type=Path), default=None,
              help="Directory of verified Skill IR YAML files. Omit to read rlvr_passed skill_ir from the DB.")
@click.option("--out", type=click.Path(path_type=Path), default=None,
              help="Directory for curated IRs (optional alongside DB persistence).")
@click.option("--k", type=int, default=20, help="Maximum active skills.")
@click.pass_context
def curate(ctx: click.Context, ir_dir: Path | None, out: Path | None, k: int) -> None:
    """Stage 5: MMR + cluster-dedupe curation.

    DB-backed by default: curates `rlvr_passed` skill_ir rows and promotes the
    selected set to `admitted`. Pass --ir-dir to operate on YAML files instead.
    """
    from mem2skills.core.curator import curate as _curate
    from mem2skills.core.skill_ir import SkillIR
    from mem2skills.core.verifier_rlvr import RLVRConfig, passes
    from mem2skills.db.queries import get_skill_irs, set_skill_ir_status

    config = ctx.obj["config"]
    db_path = config.get("paths.database")
    rlvr_cfg = RLVRConfig(
        pass_threshold=float(config.get("verifier.rlvr.pass_threshold", 0.70)),
        gap_threshold=float(config.get("verifier.rlvr.gap_threshold", 0.15)),
    )

    if ir_dir:
        raw_pool = [SkillIR.from_yaml(p.read_text()) for p in sorted(ir_dir.glob("*.yaml"))]
        pool = [
            ir for ir in raw_pool
            if ir.verification.rlvr_pass_rate is None or passes(ir, rlvr_cfg)
        ]
        skipped = len(raw_pool) - len(pool)
        if not pool:
            click.echo(f"No IRs passed RLVR threshold in {ir_dir}; skipped {skipped}.")
            return
        if skipped:
            click.echo(f"Skipped {skipped} IRs that failed RLVR threshold.")
        wconn = None
    else:
        wconn = init_database(db_path)
        rows = get_skill_irs(wconn, status="rlvr_passed")
        pool = [SkillIR.from_yaml(r["ir_yaml"]) for r in rows]
        if not pool:
            click.echo("No rlvr_passed IRs in skill_ir. Run `m2s verify` first.")
            wconn.close()
            return

    selected = _curate(pool, k=k)

    try:
        if out:
            out.mkdir(parents=True, exist_ok=True)
            for ir in selected:
                (out / f"{ir.name}.yaml").write_text(ir.to_yaml())
        if wconn is not None:
            for ir in selected:
                set_skill_ir_status(wconn, ir.name, 1, "admitted")
    finally:
        if wconn is not None:
            wconn.close()
    click.echo(f"Curated {len(selected)}/{len(pool)} skills into {'DB (admitted)' if not ir_dir else str(out)}")


@cli.command(name="compile")
@click.option("--ir-dir", type=click.Path(exists=True, path_type=Path), required=True)
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--framework",
              type=click.Choice(["claude_code", "mcp", "langgraph", "crewai", "letta",
                                 "obsidian", "all"]),
              default="claude_code")
@click.pass_context
def compile_cmd(ctx: click.Context, ir_dir: Path, out: Path, framework: str) -> None:
    """Phase 6: emit framework-native artefacts from Skill IRs."""
    from mem2skills.adapters import claude_code, crewai, langgraph, letta, mcp, obsidian
    from mem2skills.core.skill_ir import SkillIR
    from mem2skills.core.verifier_rlvr import RLVRConfig, passes

    targets = {
        "claude_code": claude_code, "mcp": mcp, "langgraph": langgraph,
        "crewai": crewai, "letta": letta, "obsidian": obsidian,
    }
    chosen = list(targets.values()) if framework == "all" else [targets[framework]]
    config = ctx.obj["config"]
    rlvr_cfg = RLVRConfig(
        pass_threshold=float(config.get("verifier.rlvr.pass_threshold", 0.70)),
        gap_threshold=float(config.get("verifier.rlvr.gap_threshold", 0.15)),
    )

    out.mkdir(parents=True, exist_ok=True)
    n = 0
    skipped = 0
    for p in sorted(ir_dir.glob("*.yaml")):
        ir = SkillIR.from_yaml(p.read_text())
        if ir.verification.rlvr_pass_rate is not None and not passes(ir, rlvr_cfg):
            skipped += 1
            continue
        for mod in chosen:
            art = mod.compile(ir)
            target = out / mod.FRAMEWORK / art.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(art.content)
            # Companion files (e.g. scripts/run.sh for program-form skills).
            for rel, payload in getattr(art, "extra_files", {}).items():
                companion = target.parent / rel
                companion.parent.mkdir(parents=True, exist_ok=True)
                companion.write_text(payload)
            n += 1
    click.echo(f"Compiled {n} artefacts to {out}")
    if skipped:
        click.echo(f"Skipped {skipped} IRs that failed RLVR threshold.")


@cli.group()
def skill() -> None:
    """Skill IR-level operations."""


@skill.command("show")
@click.argument("ir_path", type=click.Path(exists=True, path_type=Path))
def skill_show(ir_path: Path) -> None:
    """Show a Skill IR file (or every *.yaml in a directory) with validation."""
    from mem2skills.core.skill_ir import SkillIR

    if ir_path.is_dir():
        paths = sorted(ir_path.glob("*.yaml"))
        if not paths:
            click.echo(f"No *.yaml files in {ir_path}.")
            return
    else:
        paths = [ir_path]

    for i, p in enumerate(paths):
        if i > 0:
            click.echo("---")
        ir = SkillIR.from_yaml(p.read_text())
        click.echo(ir.to_yaml())
        click.echo(f"# hash: {ir.hash()}")


@skill.command("validate")
@click.argument("ir_path", type=click.Path(exists=True, path_type=Path))
def skill_validate(ir_path: Path) -> None:
    """Validate a Skill IR YAML against the schema."""
    from mem2skills.core.skill_ir import SkillIR, SkillIRValidationError
    try:
        SkillIR.from_yaml(ir_path.read_text())
    except SkillIRValidationError as e:
        click.echo(f"INVALID: {e}", err=True)
        ctx = click.get_current_context()
        ctx.exit(1)
    click.echo("OK")


def _derive_ir_status(ir) -> str:  # type: ignore[no-untyped-def]
    """Derive lifecycle status from the IR's verification field.

    Mirrors the v0.2 state machine: candidate → rlvr_passed → admitted.
    The IR YAML itself does not store status; it is computed from
    verification thresholds (DESIGN.md §4.2/§4.3).
    """
    v = ir.verification
    if v.prover_verifier_score is not None and v.prover_verifier_score >= 0.8:
        return "admitted"
    if (
        v.rlvr_pass_rate is not None
        and v.rlvr_pass_rate >= 0.70
        and v.generalization_gap is not None
        and v.generalization_gap <= 0.15
    ):
        return "rlvr_passed"
    return "candidate"


@skill.command("list")
@click.option(
    "--ir-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Directory of Skill IR YAML files (default: paths.staging from config).",
)
@click.option(
    "--status",
    type=click.Choice(["candidate", "rlvr_passed", "admitted", "all"]),
    default="all",
    help="Filter by derived lifecycle status.",
)
@click.pass_context
def skill_list(ctx: click.Context, ir_dir: Path | None, status: str) -> None:
    """List Skill IR YAML files with derived lifecycle status."""
    from mem2skills.core.skill_ir import SkillIR, SkillIRValidationError

    if ir_dir is None:
        config = ctx.obj["config"]
        ir_dir = Path(config.get("paths.staging")).expanduser()
    if not ir_dir.exists():
        click.echo(f"No IR directory at {ir_dir}. Run `m2s abstract --out {ir_dir}` first.")
        return

    yaml_paths = sorted(ir_dir.glob("*.yaml"))
    if not yaml_paths:
        click.echo(
            f"No Skill IR YAML files in {ir_dir}.\n"
            f"  v0.2 IRs are produced by `m2s abstract --out {ir_dir}` "
            f"(this dir may already contain v0.1 SKILL.md folders — those "
            f"are listed by `m2s list`, not `m2s skill list`)."
        )
        return

    rows: list[tuple[str, str, str]] = []
    for p in yaml_paths:
        try:
            ir = SkillIR.from_yaml(p.read_text())
        except SkillIRValidationError as e:
            if status == "all":
                rows.append((p.stem, "invalid", str(e)[:60]))
            continue
        st = _derive_ir_status(ir)
        if status != "all" and st != status:
            continue
        rows.append((ir.name, st, ir.description[:60]))

    if not rows:
        click.echo(f"No skills matched (dir={ir_dir}, status={status}).")
        return

    name_w = max(len(r[0]) for r in rows)
    click.echo(f"{'NAME'.ljust(name_w)}  STATUS        DESCRIPTION")
    click.echo(f"{'-' * name_w}  ------------  -----------")
    for name, st, desc in rows:
        click.echo(f"{name.ljust(name_w)}  {st.ljust(12)}  {desc}")


@cli.group()
def obsidian() -> None:
    """Obsidian vault integration (knowledge-graph export)."""


def _obsidian_rest_client(config):  # type: ignore[no-untyped-def]
    """Build an ObsidianRestClient from config; None if no API key is set."""
    import os

    from mem2skills.adapters.obsidian import ObsidianRestClient

    api_key_env = config.get("obsidian.rest_api.api_key_env", "OBSIDIAN_API_KEY")
    api_key = os.environ.get(api_key_env, "")
    if not api_key:
        return None
    return ObsidianRestClient(
        base_url=config.get("obsidian.rest_api.base_url", "http://127.0.0.1:27123"),
        api_key=api_key,
        verify_tls=bool(config.get("obsidian.rest_api.verify_tls", False)),
    )


@obsidian.command("sync")
@click.option("--vault", type=click.Path(path_type=Path), default=None,
              help="Vault root directory (default: obsidian.vault from config).")
@click.option("--via", type=click.Choice(["files", "rest"]), default="files",
              help="Transport: direct file writes, or Local REST API of a running instance.")
@click.pass_context
def obsidian_sync(ctx: click.Context, vault: Path | None, via: str) -> None:
    """Export memories, patterns, and skills into an Obsidian vault as a note graph."""
    from mem2skills.adapters.obsidian import ObsidianRestError, ObsidianVaultExporter
    from mem2skills.privacy.redactor import Redactor

    config = ctx.obj["config"]
    db_path = config.get("paths.database")
    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.", err=True)
        sys.exit(1)

    redactor = Redactor(
        entropy_threshold=config.get("privacy.entropy_threshold", 3.5),
        anonymize_paths=config.get("privacy.anonymize_paths", True),
        redact_secrets=config.get("privacy.redact_secrets", True),
        project_roots=config.get("privacy.project_roots", []),
    )
    conn = _open_db_readonly(db_path)
    try:
        exporter = ObsidianVaultExporter(
            conn, redactor, folder=config.get("obsidian.folder", "mem2skills")
        )
        if via == "rest":
            client = _obsidian_rest_client(config)
            if client is None:
                env = config.get("obsidian.rest_api.api_key_env", "OBSIDIAN_API_KEY")
                click.echo(f"✗ No API key in ${env}. Enable the 'Local REST API' plugin "
                           f"in Obsidian and export its key.", err=True)
                sys.exit(1)
            try:
                stats = exporter.sync_to_rest(client)
            except ObsidianRestError as e:
                click.echo(f"✗ {e}", err=True)
                sys.exit(1)
        else:
            vault_root = vault or config.get("obsidian.vault")
            if not vault_root:
                click.echo("✗ No vault path. Pass --vault or set obsidian.vault in config.",
                           err=True)
                sys.exit(1)
            vault_root = Path(str(vault_root)).expanduser()
            if not vault_root.is_dir():
                click.echo(f"✗ Vault directory not found: {vault_root}", err=True)
                sys.exit(1)
            stats = exporter.sync_to_files(vault_root)
        click.echo(f"✓ Synced {stats.written} notes ({stats.unchanged} unchanged) via {via}")
        click.echo(f"  Open '{config.get('obsidian.folder', 'mem2skills')}/Home' in Obsidian "
                   f"to browse the graph.")
    finally:
        conn.close()


@obsidian.command("open")
@click.argument("note", default="Home")
@click.pass_context
def obsidian_open(ctx: click.Context, note: str) -> None:
    """Open a synced note in the running Obsidian app (REST API, URI fallback)."""
    from mem2skills.adapters.obsidian import ObsidianRestError, obsidian_open_uri

    config = ctx.obj["config"]
    folder = config.get("obsidian.folder", "mem2skills")
    note_path = note if note.startswith(f"{folder}/") else f"{folder}/{note}"

    client = _obsidian_rest_client(config)
    if client is not None:
        try:
            client.open_note(f"{note_path}.md")
            click.echo(f"✓ Opened {note_path} in Obsidian")
            return
        except ObsidianRestError as e:
            click.echo(f"⚠ REST open failed ({e}); falling back to obsidian:// URI.")

    vault_root = config.get("obsidian.vault")
    vault_name = Path(str(vault_root)).expanduser().name if vault_root else ""
    if not vault_name:
        click.echo("✗ Cannot build obsidian:// URI: set obsidian.vault in config.", err=True)
        sys.exit(1)
    uri = obsidian_open_uri(vault_name, note_path)
    click.echo(f"Open this URI (or run: xdg-open '{uri}'):\n  {uri}")


@cli.group()
def graph() -> None:
    """Knowledge-graph assurance checks over the exported note graph."""


@graph.command("audit")
@click.option("--json", "as_json", is_flag=True, help="Emit the full report as JSON.")
@click.option("--record/--no-record", default=False,
              help="Persist verdicts to graph_audits (replaces the previous run).")
@click.pass_context
def graph_audit_cmd(ctx: click.Context, as_json: bool, record: bool) -> None:
    """Audit skill provenance structurally (KG1-KG5).

    Runs the same checks that veto autonomous promotion, so the manual
    `m2s promote` path can consult them too.
    """
    import json as json_mod

    from mem2skills.core import graph_audit as ga

    config = ctx.obj["config"]
    db_path = config.get("paths.database")
    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.", err=True)
        sys.exit(1)

    folder = config.get("obsidian.folder", "mem2skills")
    conn = sqlite3.connect(db_path) if record else _open_db_readonly(db_path)
    conn.row_factory = sqlite3.Row
    try:
        report = ga.audit_graph(conn, folder=folder, config=config)
        if record:
            ga.record(conn, report)
    finally:
        conn.close()

    if as_json:
        click.echo(json_mod.dumps({
            "summary": report.summary,
            "blocked": report.blocked,
            "results": [vars(r) for r in report.results],
        }, indent=2))
        return

    click.echo(f"Graph audit: {report.summary['notes']} notes, "
               f"{report.summary['skills_audited']} skill(s) audited")
    click.echo(f"{'CHECK':<6} {'MODE':<9} {'TITLE':<30} PASS  FAIL  ADVISORY")
    click.echo(f"{'-' * 6} {'-' * 9} {'-' * 30} ----  ----  --------")
    for check_id, info in report.summary["checks"].items():
        mode = "blocking" if info["blocking"] else "advisory"
        click.echo(f"{check_id:<6} {mode:<9} {info['title']:<30} "
                   f"{info['pass']:>4}  {info['fail']:>4}  {info['advisory']:>8}")
    if report.blocked:
        click.echo(f"\n✗ {len(report.blocked)} skill(s) would be refused promotion:")
        for skill_id, reason in sorted(report.blocked.items()):
            click.echo(f"  {skill_id}: {reason}")
    else:
        click.echo("\n✓ No skill is blocked on structural grounds.")
    corpus = [r for r in report.results if not r.skill_id and r.verdict == "fail"]
    for result in corpus:
        click.echo(f"⚠ {result.check_id} ({ga.CHECK_TITLES[result.check_id]}): {result.detail}")
    if record:
        click.echo(f"\nRecorded {len(report.results)} verdict(s) in graph_audits.")


if __name__ == "__main__":
    cli()
